"""Browser check of the landing screen layout and that its controls still work (headless Chrome, scripted LLM).

    .venv/Scripts/python.exe scripts/landing_e2e.py [--chrome PATH] [--shots DIR]

Layout (1920x1080): the four retired texts are gone, headline and intro are upper-left, the text input is horizontally
centred (<= 850 px), the language selector sits directly beneath it, nothing overlaps, no scrollbars. It then
checks the voice orb, Enter-to-send, language switching + persistence, the Trip details drawer and that the BMW
headlights follow the real speech state. Also checks 1440x900, 1366x768, 768x1024 and 390x844.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("browser_e2e", ROOT / "scripts" / "browser_e2e.py")
e2e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e2e)

PORT, DEBUG_PORT = 8796, 9346
RESULTS: list[tuple[str, bool, str]] = []
RETIRED = ["YOUR PERSONAL MOBILITY ASSISTANT", "Ready when you are", "ONE CONVERSATION. THE WHOLE JOURNEY.",
           "Built for the next generation of mobility."]

GEOM = r"""(() => {
  const R = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect();
    return {x: b.x, y: b.y, r: b.right, b: b.bottom, w: b.width, h: b.height, cx: b.x + b.width / 2}; };
  const visibleText = () => { let t = ''; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) { const e = w.currentNode.parentElement; if (!e) continue; const b = e.getBoundingClientRect(), cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || b.width <= 2 || b.height <= 2 || +cs.opacity === 0) continue; t += w.currentNode.textContent + ' | '; } return t; };
  const d = document.documentElement;
  return {vw: innerWidth, vh: innerHeight, vscroll: d.scrollHeight > innerHeight + 1, hscroll: d.scrollWidth > innerWidth + 1,
    h1: R('#hero-title'), intro: R('.hero-intro'), composer: R('#composer .composer-field'), label: R('.language-picker > span'),
    select: R('#language'), dock: R('.voice-control-dock'), halo: R('.voice-halo'), text: visibleText(),
    trip: R('#trip-brief-toggle'), stage: R('.stage'), overline: (() => { const e = document.querySelector('.hero-copy .overline'); if (!e) return null; const rg = document.createRange(); rg.selectNodeContents(e);
      const b = rg.getBoundingClientRect(); return {x: b.x, y: b.y, r: b.right, b: b.bottom, w: b.width, h: b.height, cx: b.x + b.width / 2}; })(),  // the text itself, not its full-width box
    topbar: R('.topbar'), ins: R('#ins-toggle'), insPanel: R('#inspector'),
    brand: R('.brand'), tabs: R('.tabs'), conn: R('#conn'), plabel: R('.product-label'), divider: R('.topbar-divider'),
    connDot: getComputedStyle(document.getElementById('conn'), '::before').display,
    connTitle: document.getElementById('conn').getAttribute('title'),
    tabLinks: [...document.querySelectorAll('.tabs .tab')].map(a => ({t: a.textContent.trim(), href: a.getAttribute('href'), cur: a.getAttribute('aria-current')})),
    tripInStage: !!document.querySelector('.stage > #trip-brief-toggle'), tripCount: document.querySelectorAll('#trip-brief-toggle').length,
    drawerCount: document.querySelectorAll('#trip-brief').length, tripInTopbar: !!document.querySelector('.topbar #trip-brief-toggle'),
    tripPos: getComputedStyle(document.getElementById('trip-brief-toggle')).position,
    insDisplay: [...document.querySelectorAll('#ins-toggle, #inspector')].map(e => getComputedStyle(e).display)};
})()"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


def hit(a, b) -> bool:
    return bool(a and b and a["x"] < b["r"] and b["x"] < a["r"] and a["y"] < b["b"] and b["y"] < a["b"])


async def geometry(cdp, w, h, shots: Path | None, tag: str):
    await cdp.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=w < 700)
    await asyncio.sleep(0.7)
    g = await cdp.js(GEOM)
    if shots:
        shot = await cdp.call("Page.captureScreenshot", format="png")
        (shots / f"landing_{tag}.png").write_bytes(base64.b64decode(shot["result"]["data"]))
    return g


async def scenario(cdp, shots: Path | None) -> None:
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Page.addScriptToEvaluateOnNewDocument", source="localStorage.removeItem('sixt-language');")
    await cdp.call("Emulation.setDeviceMetricsOverride", width=1920, height=1080, deviceScaleFactor=1, mobile=False)
    await cdp.call("Emulation.setFocusEmulationEnabled", enabled=True)  # headless windows are never "focused" otherwise
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    check("page loads and connects", await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 30))
    await cdp.js("window.__sent = []; const os = send; send = (o) => { window.__sent.push(o); return os(o); }; true")

    print("\n 1920 x 1080 layout:")
    g = await geometry(cdp, 1920, 1080, shots, "1920x1080")
    for t in RETIRED:
        check(f"'{t}' is gone", t.lower() not in g["text"].lower())
    check("headline and supporting sentence are kept", "Your journey." in g["text"] and "Your voice." in g["text"]
          and "Tell us where life is taking you. We’ll find the right car, shape the details and guide you all the way." in g["text"])
    check("headline is in the upper-left quadrant", g["h1"]["x"] < 960 and g["h1"]["r"] < 960 and g["h1"]["b"] < 540, str(g["h1"]))
    c = g["composer"]
    check("text input is horizontally centred", abs(c["cx"] - 960) <= 1, f"cx={c['cx']}")
    check("text input is at most 850 px wide", c["w"] <= 850.5, f"w={c['w']}")
    check("input sits under the voice visual", c["y"] > g["halo"]["b"], f"input.y={c['y']} halo.bottom={g['halo']['b']}")
    check("language label and dropdown are centred", abs(g["label"]["cx"] - 960) <= 1 and abs(g["select"]["cx"] - 960) <= 1)
    check("language selector is directly beneath the input", g["label"]["y"] >= c["b"] and g["label"]["y"] - c["b"] < 40 and g["select"]["y"] > g["label"]["b"],
          f"gap={g['label']['y'] - c['b']}")
    check("label reads CONVERSATION LANGUAGE", await cdp.js("getComputedStyle(document.querySelector('.language-picker > span')).textTransform === 'uppercase' && "
                                                            "document.querySelector('.language-picker > span').textContent.trim().toLowerCase() === 'conversation language'"))
    check("nothing overlaps (headline, intro, input, language, dock, halo)",
          not any(hit(g[a], g[b]) for a, b in (("h1", "composer"), ("intro", "composer"), ("composer", "dock"), ("select", "dock"),
                                               ("label", "dock"), ("intro", "halo"), ("halo", "composer"), ("h1", "halo"))))
    check("no scrollbars", not g["vscroll"] and not g["hscroll"], f"v={g['vscroll']} h={g['hscroll']}")

    print("\n header: LIVE is gone, Discover / My journey took its place:")
    check("no LIVE text or green dot is visible", "live" not in g["text"].lower().replace("deliver", "") and g["connDot"] == "none"
          and g["conn"]["w"] <= 2 and g["conn"]["h"] <= 2, f"dot={g['connDot']} conn={g['conn']}")
    check("no tooltip is left on it", not g["connTitle"])
    check("the page still reports its connection internally (app.js untouched)", await cdp.js("document.getElementById('conn').textContent.trim() === 'Live'"))
    tb, br = g["tabs"], g["brand"]
    check("Discover and My journey sit at the far right, flush with the hero frame's right edge", abs(tb["r"] - g["stage"]["r"]) <= 2, f"tabs.right={tb['r']} stage.right={g['stage']['r']}")
    check("the nav is one group on one row (both buttons side by side)", await cdp.js(
        "(() => { const t = [...document.querySelectorAll('.tabs .tab')].map(a => a.getBoundingClientRect()); return t.length === 2 && Math.abs(t[0].y - t[1].y) < 2 && t[1].x > t[0].x; })()"))
    check("no awkward gap: the nav is vertically centred on the logo row", abs((tb["y"] + tb["h"] / 2) - (br["y"] + br["h"] / 2)) <= 12,
          f"nav centre {tb['y'] + tb['h'] / 2:.0f} logo centre {br['y'] + br['h'] / 2:.0f}")
    check("logo is still in its original position (flush with the hero frame's left edge)", abs(br["x"] - g["stage"]["x"]) <= 2 and br["y"] < 40, str(br))
    check("nothing overlaps the nav (logo, divider, product label)", not any(hit(tb, g[k]) for k in ("brand", "divider", "plabel")))
    check("both links keep their targets and the active state", g["tabLinks"] == [{"t": "Discover", "href": "/", "cur": "page"}, {"t": "My journey", "href": "/trip", "cur": None}], str(g["tabLinks"]))

    print("\n Inspector is invisible, its logic is not:")
    check("Inspector button and panel are display:none", g["insDisplay"] and all(d == "none" for d in g["insDisplay"]), str(g["insDisplay"]))
    check("no 'Inspector' text anywhere on screen", "inspector" not in g["text"].lower())
    await cdp.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'i', bubbles: true})); window.dispatchEvent(new KeyboardEvent('keydown', {key: 'i'})); true")
    await asyncio.sleep(0.3)
    gi = await cdp.js(GEOM)
    check("pressing 'i' does not bring it back", all(d == "none" for d in gi["insDisplay"]) and "inspector" not in gi["text"].lower())
    await cdp.js("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'i'})); true")  # toggle the hidden panel back off
    check("nothing is drawn in the old bottom-right corner except the voice dock",
          await cdp.js("(() => { const out = []; for (const [x, y] of [[1900, 1060], [1890, 1040], [1880, 1070]]) { const el = document.elementFromPoint(x, y); out.push(el && el.closest('.voice-control-dock') ? 'dock' : (el ? el.tagName + '#' + el.id : 'none')); } "
                       "return !out.some(v => /ins|inspector/i.test(v)); })()"))

    print("\n Trip details sits inside the hero container, upper-right:")
    t, st = g["trip"], g["stage"]
    check("it is a child of the hero container (not the header)", g["tripInStage"] and not g["tripInTopbar"])
    check("positioned relative to the hero container", g["tripPos"] == "absolute")
    check("exactly one button and one drawer (nothing duplicated)", g["tripCount"] == 1 and g["drawerCount"] == 1)
    check("inside the container's border box", t["x"] > st["x"] and t["r"] < st["r"] and t["y"] > st["y"] and t["b"] < st["b"])
    check("upper-right: comfortable padding from the top and right borders", st["r"] - t["r"] >= 24 and t["y"] - st["y"] >= 24 and t["cx"] > st["x"] + st["w"] * 0.8 and t["y"] < st["y"] + 120,
          f"right gap={st['r'] - t['r']:.0f} top gap={t['y'] - st['y']:.0f}")
    check("aligned with the upper-left content row", abs((t["y"] + t["h"] / 2) - (g["overline"]["y"] + g["overline"]["h"] / 2)) <= 14,
          f"button centre {t['y'] + t['h'] / 2:.0f} vs overline centre {g['overline']['y'] + g['overline']['h'] / 2:.0f}")
    check("does not overlap the headline, intro or voice visual", not any(hit(t, g[k]) for k in ("h1", "intro", "halo", "overline")))
    check("header no longer carries it (the header still ends with the live indicator)", not any(hit(t, g["topbar"]) for _ in [0]))

    print("\n controls still work:")
    await cdp.js("document.getElementById('orb').click(); true")
    check("voice orb switches the microphone on", await cdp.until("micOn === true", 20))
    await cdp.js("document.getElementById('orb').click(); true")
    check("and off again", await cdp.until("micOn === false", 10))

    await cdp.js("(() => { const i = document.getElementById('utterance'); i.focus(); i.value = 'A BMW for a weekend in Italy'; return true; })()")
    await asyncio.sleep(0.5)
    focus = await cdp.js("(() => { const f = document.querySelector('.composer-field'); return getComputedStyle(f).borderTopColor; })()")
    check("input shows the orange focus state", "255, 95, 0" in focus, focus)
    await cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r")
    await cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
    check("Enter submits the message", await cdp.until("__sent.some(m => m.type === 'user_text' && m.text.includes('BMW'))", 10))

    await cdp.js("(() => { const s = document.getElementById('language'); s.value = 'de'; s.dispatchEvent(new Event('change')); return true; })()")
    check("language switches", await cdp.until("conversationLanguage === 'de'", 10))
    check("language is persisted", (await cdp.js("localStorage.getItem('sixt-language')")) == "de")
    opts = await cdp.js("[...document.querySelectorAll('#language option')].map(o => o.value).join(',')")
    check("all language options are preserved", opts == "en,de,fr", opts)
    await cdp.js("(() => { const s = document.getElementById('language'); s.value = 'en'; s.dispatchEvent(new Event('change')); return true; })()")

    await cdp.js("document.getElementById('trip-brief-toggle').click(); true")
    check("Trip details drawer opens", await cdp.until("!document.getElementById('trip-brief').hidden && "
                                                      "document.getElementById('trip-brief-toggle').getAttribute('aria-expanded') === 'true'", 10))
    if shots:
        shot = await cdp.call("Page.captureScreenshot", format="png")
        (shots / "landing_drawer_open.png").write_bytes(base64.b64decode(shot["result"]["data"]))
    await cdp.js("document.getElementById('ticket-close').click(); true")
    check("and closes again", await cdp.until("document.getElementById('trip-brief').hidden", 10))

    print("\n the original drawer still does the whole booking job:")
    await cdp.js("window.__events = []; const oe = onEvent; onEvent = (ev) => { window.__events.push(ev); return oe(ev); }; true")

    async def say(text, timeout=120):
        await cdp.js(f"(() => {{ const i = document.getElementById('utterance'); i.value = {json.dumps(text)}; document.getElementById('composer').requestSubmit(); return true; }})()")
        return await cdp.until("currentTurn !== null && __events.some(e => e.type === 'turn_done' && e.turn_id === currentTurn) && !playing && speechBuf.size === 0", timeout)

    check("booking conversation, turn 1", await say("I need a BMW for two people, travelling to Italy with my dog."))
    check("booking conversation, turn 2", await say("Pickup at Munich Airport, this Friday at 10 am until Sunday at 6 pm."))
    check("booking conversation, turn 3 (vehicle chosen)", await say("Yes, please reserve the BMW 520 Touring."))
    await cdp.js("document.getElementById('trip-brief-toggle').click(); true")
    check("drawer opens from the relocated button", await cdp.until("!document.getElementById('trip-brief').hidden", 10))
    body = await cdp.js("document.getElementById('card-body').innerText")
    check("drawer shows the booking details (route, dates)", "Munich" in body and "Pickup" in body and "Return" in body, body[:160])
    check("drawer shows the vehicle and pricing", "BMW" in body and any(c in body for c in ("EUR", "€", "Total")), body[:200])
    check("a booking field can be edited from the drawer", await cdp.js(
        "(() => { const b = document.querySelector('#card-body .field-edit'); if (!b) return false; b.click(); "
        "return document.getElementById('utterance').value.startsWith('Change the'); })()"))
    check("original Confirm button is enabled once a SIXT summary awaits confirmation",
          await cdp.until("document.getElementById('confirm').disabled === false", 40))
    await cdp.js("document.getElementById('utterance').value = ''; true")
    await cdp.js("document.getElementById('confirm').click(); true")
    check("confirmation works from the drawer", await cdp.until("__events.some(e => e.type === 'confirmed')", 40))
    check("drawer reflects the confirmed state", await cdp.until("document.getElementById('pill').textContent.trim() === 'Booked'", 15))
    check("'Start a new journey' is on screen and unobstructed after a booking (not buried below the fold)", await cdp.js(
        "(() => { const r = document.getElementById('reset'), b = r.getBoundingClientRect(), t = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);"
        " return b.top >= 0 && b.bottom <= innerHeight && (t === r || r.contains(t)); })()"))
    await cdp.js("document.getElementById('reset').click(); true")
    check("clicking it clears the finished booking so a new one can start", await cdp.until(
        "document.getElementById('pill').textContent.trim() !== 'Booked' && !!document.querySelector('#card-body .empty-state') && document.getElementById('confirm').disabled", 15))
    await cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
    await cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
    check("Escape closes the drawer", await cdp.until("document.getElementById('trip-brief').hidden", 10))
    await cdp.js("document.getElementById('trip-brief-toggle').click(); true")
    await cdp.js("document.getElementById('trip-brief-backdrop').click(); true")
    check("a click on the backdrop closes it too", await cdp.until("document.getElementById('trip-brief').hidden", 10))
    check("Inspector log still recorded the conversation (diagnostics intact, just not shown)",
          await cdp.js("document.getElementById('ins-log').children.length > 5"))

    print("\n headlights follow the real speech state:")
    anim = lambda: cdp.js("getComputedStyle(document.querySelector('.headlight-glow-left')).animationName")  # noqa: E731
    op = lambda: cdp.js("+getComputedStyle(document.querySelector('.headlight-glow-left')).opacity")  # noqa: E731
    await cdp.js("setPhase('asleep'); true")
    await asyncio.sleep(0.8)
    idle, idle_op = await anim(), await op()
    await cdp.js("setPhase('speaking'); true")
    await asyncio.sleep(0.5)
    speaking = await anim()
    if shots:
        shot = await cdp.call("Page.captureScreenshot", format="png")
        (shots / "landing_speaking.png").write_bytes(base64.b64decode(shot["result"]["data"]))
    await cdp.js("setPhase('thinking'); true")
    await asyncio.sleep(0.8)
    thinking, thinking_op = await anim(), await op()
    check("idle: lights calm", idle in ("none", ""), idle)
    check("speaking: lights animate", speaking not in ("none", ""), speaking)
    check("thinking: lights glow brighter than idle (steady, no pulse)", thinking in ("none", "") and thinking_op > idle_op + 0.05,
          f"idle={idle_op} thinking={thinking_op}")
    await cdp.js("setPhase('asleep'); true")

    print("\n responsive (fresh page, no booking in progress):")
    await cdp.js("localStorage.clear(); true")
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 30)
    await asyncio.sleep(1.2)
    for w, h in ((1440, 900), (1366, 768), (1280, 720), (1024, 768), (768, 1024), (390, 844)):
        g = await geometry(cdp, w, h, shots, f"{w}x{h}")
        pairs = (("h1", "composer"), ("intro", "composer"), ("composer", "dock"), ("select", "dock"), ("label", "dock"))
        ok = (abs(g["composer"]["cx"] - w / 2) <= 1 and abs(g["select"]["cx"] - w / 2) <= 1 and g["composer"]["r"] <= w
              and g["select"]["b"] <= h and not any(hit(g[a], g[b]) for a, b in pairs)
              and not any(t.lower() in g["text"].lower() for t in RETIRED) and not g["hscroll"])
        tr, stg = g["trip"], g["stage"]
        check(f"{w}x{h}: Trip details is inside the hero box, upper-right, clear of the headline",
              g["tripInStage"] and tr["x"] > stg["x"] and tr["r"] < stg["r"] and tr["y"] >= stg["y"] + 12 and tr["y"] < stg["y"] + 140
              and not any(hit(tr, g[k]) for k in ("h1", "intro", "overline")), f"btn={tr} stage={stg}")
        check(f"{w}x{h}: no Inspector visible", all(d == "none" for d in g["insDisplay"]))
        tb, br = g["tabs"], g["brand"]
        check(f"{w}x{h}: header has no LIVE; nav is at the far right of the hero frame, one row with the logo, no overlap",
              "live" not in g["text"].lower().replace("deliver", "") and g["conn"]["w"] <= 2 and abs(tb["r"] - g["stage"]["r"]) <= (10 if w <= 600 else 2)
              and abs((tb["y"] + tb["h"] / 2) - (br["y"] + br["h"] / 2)) <= 14
              and not any(hit(tb, g[k]) for k in ("brand", "divider", "plabel") if g[k] and g[k]["w"] > 0), f"tabs={tb} brand={br} stage.r={g['stage']['r']}")
        check(f"{w}x{h}: centred, inside the viewport, language visible, no overlaps, retired texts gone", ok,
              json.dumps({k: g[k] for k in ("composer", "select")})[:200])
        if w >= 1366:
            check(f"{w}x{h}: no vertical scrollbar", not g["vscroll"])
    print("\n navigation still works:")
    await cdp.call("Emulation.setDeviceMetricsOverride", width=1920, height=1080, deviceScaleFactor=1, mobile=False)
    await cdp.js('document.querySelectorAll(".tabs .tab")[1].click(); true')  # My journey
    check("My journey opens the journey page", await cdp.until("location.pathname === '/trip'", 15))
    await cdp.until("document.readyState === 'complete'", 15)
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    await cdp.until('document.getElementById("conn") && document.querySelectorAll(".tabs .tab").length === 2', 20)
    await cdp.js('document.querySelectorAll(".tabs .tab")[0].click(); true')  # Discover
    check("Discover returns to the landing page", await cdp.until("location.pathname === '/' && !!document.getElementById('hero-title')", 15))
    errs = [e for e in cdp.events if e.get("method") == "Runtime.exceptionThrown"]
    check("no JavaScript errors", not errs, str([(e["params"]["exceptionDetails"].get("text"), (e["params"]["exceptionDetails"].get("exception") or {}).get("description", "")[:160], e["params"]["exceptionDetails"].get("url")) for e in errs])[:600])


async def main(chrome: str, shots: Path | None) -> int:
    import socket
    for port in (PORT, DEBUG_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is in use; refusing to test against it")
                return 2
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="sixt-landing-"))
    env = {**os.environ, "LLM_MODE": "mock", "MCP_MODE": "mock", "CONTEXT_MODE": "offline", "VOICE_ENGINE": "browser",
           "TTS_PROVIDER": "browser", "STORE_PATH": str(tmp / "l.db"), "PYTHONIOENCODING": "utf-8"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server:app", "--port", str(PORT)], cwd=ROOT, env=env,
                              stdout=open(tmp / "server.log", "wb"), stderr=subprocess.STDOUT)
    browser = None
    try:
        async with httpx.AsyncClient() as http:
            for _ in range(60):
                try:
                    if (await http.get(f"http://127.0.0.1:{PORT}/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
            browser = subprocess.Popen([chrome, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}", f"--user-data-dir={tmp / 'c'}",
                                        "--no-first-run", "--no-default-browser-check", "--use-fake-ui-for-media-stream",
                                        "--use-fake-device-for-media-stream", "--window-size=1920,1080", "about:blank"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            page = None
            for _ in range(60):
                try:
                    page = next(p for p in (await http.get(f"http://127.0.0.1:{DEBUG_PORT}/json/list")).json() if p.get("type") == "page")
                    break
                except (httpx.HTTPError, StopIteration, ValueError):
                    await asyncio.sleep(0.5)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = e2e.CDP(ws)
            reader = asyncio.create_task(cdp.reader())
            try:
                await scenario(cdp, shots)
            finally:
                reader.cancel()
    finally:
        if browser:
            browser.kill()
        server.kill()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n {len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome", default=next((c for c in e2e.CHROMES if Path(c).exists()), "chrome"))
    ap.add_argument("--shots", type=Path, default=None, help="directory for screenshots")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.chrome, a.shots)))
