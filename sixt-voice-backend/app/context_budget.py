"""Token-aware conversation context for the LLM.

The old rule ("last 48 messages") limited message *count*, so a handful of large tool results
(vehicle lists, quotes, raw MCP responses) could still blow the context window. This module builds the
message list for each LLM call against a *token* budget instead:

* the latest N exchanges (user turn + everything the assistant did in answer) stay verbatim while they fit;
  only when the budget is exceeded are bulky tool results from earlier exchanges shrunk;
* older exchanges collapse into one compact memory note;
* facts that must never be lost (booking/offer/reservation ids, prices, protection, extras, consent,
  agreed totals, driver/pickup/return details) are kept in a pinned ledger inside that note, and the
  ledger is the last thing dropped;
* if the result still exceeds the budget, keep-window and tool results shrink step by step.

It is a pure *view*: ``VoiceSession.history`` is never modified, so persistence and barge-in rollback
(which index into it) are unaffected. TripState stays the authoritative source of booking facts; it is
rendered into the system prompt on every call, which is why the system prompt is never compacted.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

# ~3.3 characters per token is deliberately pessimistic for JSON/tool output (typical English prose is ~4),
# so the budget errs on the side of compacting too early rather than overflowing.
CHARS_PER_TOKEN = 3.3
MSG_OVERHEAD = 4

# Keys whose values are booking evidence. Scalars under them survive every compaction step.
PROTECTED_KEY = re.compile(
    r"(?:^|_)(?:id|ids|uid|ref|reference|number|code|token)$"
    r"|price|total|amount|currency|fee|deposit|insurance|protection|package|extra|addon|add_on|consent|agreed|"
    r"confirm|terms|booking|reservation|driver|pickup|return|dropoff|drop_off|date|vehicle|offer|plate|"
    r"mileage|status|cancel",
    re.I,
)

LEDGER_MAX_ITEMS = 60
STR_CAP, STR_CAP_PROTECTED = 60, 200
LIST_CAP, LIST_CAP_PROTECTED = 3, 8
MAX_DEPTH = 4
RECENT_TOOL_TOKENS = 700      # tool results of earlier (non-latest) kept exchanges are shrunk above this
USER_NOTE_CAP, ASSISTANT_NOTE_CAP = 240, 240
CONSENT_NOTE_CAP = 420        # "[customer tapped Confirm] ..." style consent lines are kept nearly whole


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def message_tokens(m: dict) -> int:
    n = MSG_OVERHEAD + estimate_tokens(m.get("content") if isinstance(m.get("content"), str) else "")
    for tc in m.get("tool_calls") or []:
        fn = tc.get("function") or {}
        n += estimate_tokens(fn.get("name") or "") + estimate_tokens(fn.get("arguments") or "")
    return n


def messages_tokens(messages: list[dict]) -> int:
    return sum(message_tokens(m) for m in messages)


# --------------------------------------------------------------------------- shrinking tool output
def _clip(s: str, cap: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


def shrink(obj: Any, *, protected: bool = False, depth: int = 0, tight: bool = False) -> Any:
    """Structure-preserving shrink: long strings clipped, long lists cut, deep nesting summarised.
    Scalars under PROTECTED_KEY keys get roomier caps so ids, prices and consent survive."""
    str_cap = (STR_CAP_PROTECTED if protected else STR_CAP) // (2 if tight else 1)
    list_cap = (LIST_CAP_PROTECTED if protected else LIST_CAP) - (1 if tight and not protected else 0)
    if isinstance(obj, str):
        return _clip(obj, str_cap)
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    if depth >= MAX_DEPTH:
        return "…" if not protected else _clip(json.dumps(obj, ensure_ascii=False, default=str), str_cap)
    if isinstance(obj, list):
        out = [shrink(x, protected=protected, depth=depth + 1, tight=tight) for x in obj[:list_cap]]
        if len(obj) > list_cap:
            out.append(f"…+{len(obj) - list_cap} more")
        return out
    if isinstance(obj, dict):
        return {
            k: shrink(v, protected=protected or bool(PROTECTED_KEY.search(str(k))), depth=depth + 1, tight=tight)
            for k, v in obj.items()
        }
    return _clip(str(obj), str_cap)


def shrink_tool_content(content: str, *, tight: bool = False) -> str:
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return _clip(content or "", 400 if tight else 800)
    return json.dumps(shrink(data, tight=tight), ensure_ascii=False, default=str, separators=(",", ":"))


def _collect_facts(obj: Any, out: dict[str, Any], key: str = "", protected: bool = False, depth: int = 0) -> None:
    """Flatten protected scalars (last value wins) into the pinned ledger."""
    if depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _collect_facts(v, out, str(k), protected or bool(PROTECTED_KEY.search(str(k))), depth + 1)
    elif isinstance(obj, list):
        for v in obj[:8]:
            _collect_facts(v, out, key, protected, depth + 1)
    elif protected and key and obj not in (None, "", [], {}):
        out[key] = _clip(str(obj), STR_CAP_PROTECTED) if isinstance(obj, str) else obj


# --------------------------------------------------------------------------- exchanges
def split_exchanges(history: list[dict]) -> list[list[dict]]:
    """Group history so each group starts at a user message. Anything before the first user
    message (e.g. a proactive note) forms its own leading group."""
    groups: list[list[dict]] = []
    for m in history:
        if m.get("role") == "user" or not groups:
            groups.append([])
        groups[-1].append(m)
    return groups


def _text(m: dict) -> str:
    c = m.get("content")
    return c if isinstance(c, str) else ""


def _digest_exchange(group: list[dict], ledger: dict[str, Any], *, with_tools: bool) -> str:
    lines: list[str] = []
    for m in group:
        role, text = m.get("role"), _text(m)
        if role == "user" and text:
            cap = CONSENT_NOTE_CAP if text.lstrip().startswith("[") else USER_NOTE_CAP
            lines.append(f"Customer: {_clip(text.split(chr(10) + '[speech recognition')[0], cap)}")
        elif role == "assistant":
            if text:
                cap = CONSENT_NOTE_CAP if text.lstrip().startswith("[") else ASSISTANT_NOTE_CAP
                lines.append(f"You: {_clip(text, cap)}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if with_tools:
                    lines.append(f"  call {fn.get('name')}({_clip(fn.get('arguments') or '', 120)})")
        elif role == "tool":
            try:
                _collect_facts(json.loads(text), ledger)
            except (TypeError, ValueError):
                pass
            if with_tools:
                lines.append(f"  → {m.get('name')}: {shrink_tool_content(text, tight=True)}")
    return "\n".join(lines)


def build_memory_note(older: list[list[dict]], *, max_tokens: int) -> str:
    """One compact note for all older exchanges. Tool detail is dropped oldest-first under pressure;
    the pinned ledger of booking facts is never dropped."""
    if not older:
        return ""
    ledger: dict[str, Any] = {}
    full = [_digest_exchange(g, ledger, with_tools=True) for g in older]
    head = (
        "[Conversation memory — earlier exchanges, summarised to save space. TripState/BOOKING STATE in the "
        "system prompt is authoritative; use this only for context.]\n"
    )
    pinned = ""
    if ledger:
        items = list(ledger.items())[-LEDGER_MAX_ITEMS:]
        pinned = "Pinned booking facts (never contradict): " + "; ".join(f"{k}={v}" for k, v in items) + "\n"

    def render(blocks: list[str], omitted: int) -> str:
        body = "\n".join(b for b in blocks if b)
        om = f"({omitted} earlier exchanges omitted)\n" if omitted else ""
        return head + pinned + om + body

    note = render(full, 0)
    if estimate_tokens(note) <= max_tokens:
        return note
    # pressure 1: drop tool detail (the ledger still carries the facts that matter)
    thin_ledger: dict[str, Any] = {}
    thin = [_digest_exchange(g, thin_ledger, with_tools=False) for g in older]
    note = render(thin, 0)
    if estimate_tokens(note) <= max_tokens:
        return note
    # pressure 2: drop the oldest exchanges entirely
    omitted = 0
    while thin and estimate_tokens(render(thin, omitted)) > max_tokens:
        thin.pop(0)
        omitted += 1
    return render(thin, omitted)


# --------------------------------------------------------------------------- the fit
def fit_context(
    system_prompt: str,
    history: list[dict],
    *,
    budget: int,
    reserve_output: int,
    keep_exchanges: int = 7,
    extra_tokens: int = 0,
) -> tuple[list[dict], dict]:
    """Return (messages, stats). ``history`` must already have stale tool results masked.
    ``extra_tokens`` accounts for the tool schemas sent alongside the messages."""
    limit = max(500, budget - reserve_output - extra_tokens)
    sys_msg = {"role": "system", "content": system_prompt}
    sys_tokens = message_tokens(sys_msg)
    groups = split_exchanges(history)
    raw_tokens = sys_tokens + messages_tokens(history)

    def build(keep: int, *, recent_cap: int | None, latest_cap: int | None, tight: bool) -> list[dict]:
        keep = max(1, keep)
        older, recent = groups[:-keep], groups[-keep:]
        out = [sys_msg]
        note_budget = max(400, min(3000, (limit - sys_tokens) // 5))
        if older:
            out.append({"role": "system", "content": build_memory_note(older, max_tokens=note_budget)})
        for gi, g in enumerate(recent):
            is_latest = gi == len(recent) - 1
            cap = latest_cap if is_latest else recent_cap
            for m in g:
                if m.get("role") == "tool" and cap is not None and message_tokens(m) > cap:
                    m = {**m, "content": shrink_tool_content(_text(m), tight=tight)}
                out.append(m)
        return out

    steps = [
        # (keep, recent_cap, latest_cap, tight)
        (keep_exchanges, None, None, False),                    # window verbatim: all that is needed when it fits
        (keep_exchanges, RECENT_TOOL_TOKENS, None, False),      # then shrink bulky tool output of earlier turns
        (keep_exchanges, RECENT_TOOL_TOKENS, 2500, False),
    ]
    steps += [(k, 350, 1500, True) for k in range(keep_exchanges - 1, 1, -1)]
    steps += [(2, 200, 800, True), (1, 200, 600, True)]

    chosen: tuple[int, list[dict]] | None = None
    for i, (keep, rc, lc, tight) in enumerate(steps):
        msgs = build(keep, recent_cap=rc, latest_cap=lc, tight=tight)
        total = messages_tokens(msgs)
        chosen = (i, msgs)
        if total <= limit:
            break
    assert chosen is not None
    step_idx, msgs = chosen
    total = messages_tokens(msgs)
    stats = {
        "tokens": total,
        "raw_tokens": raw_tokens,
        "limit": limit,
        "compacted": total < raw_tokens,
        "over_budget": total > limit,
        "exchanges_total": len(groups),
        "step": step_idx,
    }
    return msgs, stats
