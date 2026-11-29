import json

from app.context_budget import estimate_tokens, fit_context, messages_tokens, shrink, split_exchanges


def big_offers(n=40):
    return json.dumps({"offers": [{"offer_id": f"OFF-{i}", "model": "BMW X" + str(i), "description": "x" * 400,
                                   "total_price": 100 + i} for i in range(n)]})


def exchange(i, tool_content=None):
    msgs = [{"role": "user", "content": f"question {i}"}]
    if tool_content is not None:
        msgs += [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "search_vehicles", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{i}", "name": "search_vehicles", "content": tool_content},
        ]
    msgs.append({"role": "assistant", "content": f"answer {i}"})
    return msgs


def history(n, tool_every=1, offers=40):
    h = []
    for i in range(n):
        h += exchange(i, big_offers(offers) if i % tool_every == 0 else None)
    return h


def fit(h, budget=6000, keep=7, **kw):
    return fit_context("SYSTEM", h, budget=budget, reserve_output=500, keep_exchanges=keep, **kw)


def test_short_history_is_untouched():
    h = [m for i in range(3) for m in exchange(i)]
    msgs, stats = fit(h, budget=24000)
    assert msgs[1:] == h
    assert not stats["compacted"]


def test_budget_is_enforced_and_old_turns_summarised():
    h = history(30)
    assert messages_tokens(h) > 20000
    msgs, stats = fit(h, budget=6000)
    assert stats["tokens"] <= stats["limit"] and not stats["over_budget"]
    assert msgs[0]["content"] == "SYSTEM"
    assert msgs[1]["role"] == "system" and "Conversation memory" in msgs[1]["content"]
    assert msgs[-1] == {"role": "assistant", "content": "answer 29"}
    assert {"role": "user", "content": "question 29"} in msgs  # the current turn stays verbatim


def test_history_not_mutated():
    h = history(20)
    snapshot = json.dumps(h)
    fit(h)
    assert json.dumps(h) == snapshot


def test_tool_calls_stay_paired_with_results():
    msgs, _ = fit(history(30), budget=5000)
    for i, m in enumerate(msgs):
        if m.get("tool_calls"):
            ids = {tc["id"] for tc in m["tool_calls"]}
            following = {x["tool_call_id"] for x in msgs[i + 1:] if x.get("role") == "tool"}
            assert ids <= following
        if m.get("role") == "tool":
            assert any(p.get("tool_calls") and any(tc["id"] == m["tool_call_id"] for tc in p["tool_calls"])
                       for p in msgs[:i])


def test_booking_facts_survive_summarisation():
    h = exchange(0)
    h += [
        {"role": "user", "content": "book it"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "cb", "type": "function", "function": {"name": "ConfirmBooking", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "cb", "name": "ConfirmBooking", "content": json.dumps({
            "reservation_number": "RES-778899", "booking_id": "BK-4242", "agreed_total_price": 412.5,
            "currency": "EUR", "protection": {"package": "Full Cover Plus", "price": 29.9},
            "consent": {"terms_accepted": True}, "notes": "n" * 3000})},
        {"role": "assistant", "content": "Booked."},
    ]
    h += history(25)
    msgs, stats = fit(h, budget=4000, keep=3)
    memory = msgs[1]["content"]
    for must in ("RES-778899", "BK-4242", "412.5", "Full Cover Plus", "terms_accepted=True"):
        assert must in memory, must
    assert not stats["over_budget"]


def test_ledger_survives_extreme_pressure():
    h = history(60)
    assert h[2]["role"] == "tool"
    h[2]["content"] = json.dumps({"booking_id": "BK-PINNED", "offers": [{"offer_id": str(i)} for i in range(500)]})
    msgs, _ = fit(h, budget=2500, keep=2)
    assert "BK-PINNED" in msgs[1]["content"]


def test_window_is_verbatim_when_it_fits():
    h = history(4, offers=8)
    msgs, stats = fit(h, budget=24000)
    assert msgs[1:] == h and not stats["compacted"]


def test_recent_old_tool_results_shrunk_but_latest_kept():
    h = history(4, offers=8)
    msgs, _ = fit(h, budget=4500)
    tools = [m for m in msgs if m.get("role") == "tool"]
    assert len(tools[0]["content"]) < len(h[2]["content"])          # earlier exchange shrunk
    assert tools[-1]["content"] == h[-2]["content"]                  # latest exchange verbatim


def test_tool_schema_tokens_reduce_the_limit():
    h = history(10)
    _, a = fit(h, budget=9000)
    _, b = fit(h, budget=9000, extra_tokens=3000)
    assert b["limit"] == a["limit"] - 3000


def test_shrink_keeps_protected_scalars():
    out = shrink({"booking_id": "B" * 150, "blurb": "z" * 500, "items": list(range(10))})
    assert out["booking_id"] == "B" * 150
    assert len(out["blurb"]) <= 60
    assert out["items"][-1] == "…+7 more"


def test_split_exchanges_and_estimate():
    g = split_exchanges([{"role": "assistant", "content": "[proactive x] hi"}] + exchange(0) + exchange(1))
    assert len(g) == 3 and g[1][0]["role"] == "user"
    assert estimate_tokens("") == 0 and estimate_tokens("a" * 33) == 10
