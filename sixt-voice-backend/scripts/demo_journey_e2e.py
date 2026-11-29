"""Browser check of the shortened demo journey (/trip?demo=1): no check-in, no inspections, AR starts by itself,
arrival opens the digital key, return, personal thank-you.

Starts uvicorn with the scripted (offline) LLM and headless Chrome; no gateway or API key is used.

    .venv/Scripts/python.exe scripts/demo_journey_e2e.py [--chrome PATH]
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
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
spec.loader.exec_module(e2e)  # reuse the small DevTools client

PORT, DEBUG_PORT = 8792, 9342
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


async def scenario(cdp) -> None:
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Page.addScriptToEvaluateOnNewDocument", source="window.__errors=[];addEventListener('error',e=>window.__errors.push(String(e.message)));"
                   "localStorage.clear();")
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/trip?demo=1&speed=4")
    check("demo journey loads", await cdp.until("!!window.HeySIXT && window.HeySIXT.demo === true", 30))

    steps = await cdp.js("window.HeySIXT.steps().map(s => s[0]).join(',')")
    check("timeline is exactly: book, find branch, AR, key, return, complete", steps == "book,loc,ar,key,ret,fin", steps)
    nav = await cdp.js("[...document.querySelectorAll('#nav button')].filter(b => b.offsetParent !== null).map(b => b.textContent.trim()).join(' | ')")
    print("   visible nav:", nav)
    check("no check-in or inspection tab is visible", not any(w in nav.lower() for w in ("check-in", "check in", "inspect", "document", "licen")), nav)
    check("check-in and handover views are hidden", await cdp.js(
        "['v-check','v-hand'].every(id => { const e = document.getElementById(id); return !e || getComputedStyle(e).display === 'none'; })"))
    check("no signature or document-upload dialog can appear", await cdp.js(
        "['agree','hand'].every(id => { const e = document.getElementById(id); return !e || getComputedStyle(e).display === 'none'; })"))
    visible = await cdp.js("document.body.innerText.toLowerCase()")
    for word in ("driving licence upload", "upload your", "sign and accept", "damage report", "pickup inspection", "return inspection"):
        check(f"page never mentions '{word}'", word not in visible)

    check("dashboard shows the reservation as confirmed", await cdp.js("document.getElementById('pillStatus') && /Booked|confirmed/i.test(document.getElementById('pillStatus').textContent)"))
    check("proactive weather/traffic reminder appears by itself", await cdp.until("!!window.HeySIXT.state.notes.pre", 15))
    feed = await cdp.js("(document.getElementById('jxFeed') || {}).innerText || ''")
    check("the reminder mentions traffic or weather", any(w in feed.lower() for w in ("traffic", "rain", "weather")), feed[:120])

    await cdp.js("document.querySelector('#nav button[data-v=find]').click(); true")
    check("find-car view opens", await cdp.js("document.getElementById('v-find').classList.contains('on')"))
    await cdp.js("window.__arSeen = false; new MutationObserver(() => { if (document.getElementById('ar').classList.contains('on')) window.__arSeen = true; })"
                 ".observe(document.getElementById('ar'), {attributes: true}); true")
    await cdp.js("document.getElementById('jxDemoRoute').click(); true")  # a headless browser has no location prompt
    check("route to the SIXT branch is shown", await cdp.until("!!window.HeySIXT.state.loc && !!document.querySelector('#jxRoute svg')", 15))
    check("simulated parking assignment is shown", await cdp.until("document.getElementById('jxParkInfo').innerText.includes('Spot')", 10))
    check("AR guidance starts by itself (no Next tap)", await cdp.until("window.__arSeen === true", 25))
    check("the AR overlay has the orange guidance arrow", await cdp.js("!!document.querySelector('#jxArrow svg')"))
    check("arrival opens the digital key automatically", await cdp.until("window.HeySIXT.state.ar === 1 && document.getElementById('v-key').classList.contains('on')", 30))
    check("digital key shows the assigned spot", await cdp.js("document.getElementById('jxIds').innerText.includes('Spot')"))

    await cdp.js("document.getElementById('jxUnlock').click(); true")
    check("simulated key connection runs and the car unlocks", await cdp.until("window.HeySIXT.state.unlock === 1", 30))
    check("companion trip view opens after unlock", await cdp.until("document.getElementById('v-trip').classList.contains('on')", 15))
    check("during-trip companion message is posted", await cdp.until("!!window.HeySIXT.state.notes.trip", 10))

    await cdp.js("document.querySelector('#nav button[data-v=ret]').click(); true")
    ret = await cdp.js("document.getElementById('jxPlan').innerText")
    check("return details are shown", "Return by" in ret and "Leave around" in ret, ret[:120])
    await cdp.js("document.getElementById('jxRetBtn').click(); true")
    check("return completes and the journey finishes", await cdp.until("document.getElementById('v-done').classList.contains('on')", 10))
    done = await cdp.js("document.getElementById('v-done').innerText")
    check("a personal thank-you is shown", "Thank you for letting me look after your trip" in done, done[:160])
    check("all six steps are done", await cdp.js("window.HeySIXT.steps().every(s => s[1])"))
    errs = await cdp.js("window.__errors")
    exc = [e for e in cdp.events if e.get("method") == "Runtime.exceptionThrown"]
    check("no JavaScript errors", not errs and not exc, str(errs or [e["params"]["exceptionDetails"].get("text") for e in exc])[:300])


async def main(chrome: str) -> int:
    import socket
    for port in (PORT, DEBUG_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is in use; refusing to test against it")
                return 2
    tmp = Path(tempfile.mkdtemp(prefix="sixt-journey-"))
    env = {**os.environ, "LLM_MODE": "mock", "MCP_MODE": "mock", "CONTEXT_MODE": "offline", "VOICE_ENGINE": "browser",
           "STORE_PATH": str(tmp / "j.db"), "PYTHONIOENCODING": "utf-8"}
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
            browser = subprocess.Popen([chrome, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}", f"--user-data-dir={tmp / 'chrome'}",
                                        "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
                                        "--window-size=1280,900", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                await scenario(cdp)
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
    sys.exit(asyncio.run(main(ap.parse_args().chrome)))
