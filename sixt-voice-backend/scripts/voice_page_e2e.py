"""Browser check of the speech path in web/app.js (VOICE_ENGINE=browser with server neural TTS).

Real server (scripted LLM, mock SIXT, no gateway key), real page in headless Chrome, real Edge neural audio from
/v1/tts. Checks: server voice is used, one clip at a time, barge-in stops audio at once and nothing of the old turn
plays afterwards, and a failing /v1/tts degrades to the browser voice instead of silence.

    .venv/Scripts/python.exe scripts/voice_page_e2e.py [--chrome PATH]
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
spec.loader.exec_module(e2e)

PORT, DEBUG_PORT = 8794, 9344
RESULTS: list[tuple[str, bool, str]] = []

INSTRUMENT = r"""
(() => {
  window.__events = []; const orig = onEvent; onEvent = (ev) => { window.__events.push(ev); return orig(ev); };
  window.__ttsReq = [];
  const of = window.fetch;
  window.fetch = (url, opts) => {
    if (String(url).includes('/v1/tts')) {
      try { window.__ttsReq.push(JSON.parse(opts.body)); } catch (_) {}
      if (window.__failTts) return Promise.resolve(new Response('nope', { status: 502 }));
    }
    return of(url, opts);
  };
  window.__playing = 0; window.__maxPlaying = 0; window.__clips = 0;
  const op = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    if (!this.__w) {
      this.__w = true;
      this.addEventListener('playing', () => { this.__on = true; window.__clips++; window.__playing++; window.__maxPlaying = Math.max(window.__maxPlaying, window.__playing); });
      const stop = () => { if (this.__on) { this.__on = false; window.__playing--; } };
      this.addEventListener('pause', stop); this.addEventListener('ended', stop);
    }
    window.__el = this;
    return op.call(this);
  };
  window.__browserSpeak = 0;
  const os = window.speechSynthesis.speak.bind(window.speechSynthesis);
  window.speechSynthesis.speak = (u) => { window.__browserSpeak++; return os(u); };
  window.__errors = []; addEventListener('error', (e) => window.__errors.push(String(e.message)));
  return true;
})()
"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


async def idle(cdp, timeout=60):
    return await cdp.until("currentTurn !== null && __events.some(e => e.type==='turn_done' && e.turn_id===currentTurn)"
                           " && !playing && speechBuf.size===0", timeout)


async def scenario(cdp) -> None:
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    check("page loads and connects", await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 30))
    await cdp.js(INSTRUMENT)
    await cdp.js("voiceReady.then(() => true)")
    check("page learned the voice config from /v1/voice/config", await cdp.js("voiceEngine === 'browser' && ttsProvider === 'edge'"),
          await cdp.js("voiceEngine + '/' + ttsProvider"))

    print("\n server neural voice:")
    await cdp.js("input.value = 'I need a BMW for two people, travelling to Italy with my dog.'; form.requestSubmit(); true")
    check("assistant audio starts playing", await cdp.until("__clips > 0", 60, 0.1))
    check("turn completes and the queue drains", await idle(cdp, 90))
    n_sent = await cdp.js("__events.filter(e => e.type==='speech' && e.turn_id===currentTurn).length")
    n_req = await cdp.js("__ttsReq.length")
    check("every spoken sentence was synthesised by the server (one /v1/tts request each)", n_req >= n_sent > 0, f"sentences={n_sent} requests={n_req}")
    check("requests carry the conversation language", await cdp.js("__ttsReq.every(r => r.language === 'en')"))
    check("browser speechSynthesis was NOT used while the server voice worked", await cdp.js("__browserSpeak === 0"))
    check("never two audio clips at once", await cdp.js("__maxPlaying <= 1"), str(await cdp.js("__maxPlaying")))

    print("\n barge-in:")
    await cdp.js("__clips = 0; input.value = 'Pickup at Munich Airport, this Friday at 10 am until Sunday at 6 pm.'; form.requestSubmit(); true")
    started = await cdp.until("playing === true && __playing === 1", 60, 0.05)
    check("playback of the next answer starts", started, await cdp.js(
        "JSON.stringify({playing, audio: __playing, clips: __clips, speech: __events.filter(e => e.type==='speech').slice(-3).map(e => e.text)})"))
    turn = await cdp.js("currentTurn")
    # the customer starts talking: microphone on and verified speech energy (what the page's own VAD would report)
    await cdp.js("micOn = true; sessionActive = true; vad.speaking = true; vad.confirmedAt = Date.now(); true")
    await cdp.js("onInterim('wait I want an automatic'); true")
    check("barge-in stops playback immediately", await cdp.js("playing === false && speechBuf.size === 0 && __el.paused === true"))
    await asyncio.sleep(1.5)
    check("no audio resumes after the interruption", await cdp.js("__el.paused === true && playing === false && speechBuf.size === 0"))
    await cdp.js("onFinal('Wait, I want an automatic transmission.'); true")
    check("correction turn completes", await idle(cdp, 90))
    check("still never two clips at once", await cdp.js("__maxPlaying <= 1"))
    del turn

    print("\n server voice fails (502): the browser voice takes over, never silence:")
    await cdp.js("window.__failTts = true; __browserSpeak = 0; input.value = 'Yes, take the BMW 520 Touring.'; form.requestSubmit(); true")
    check("turn completes with the fallback voice", await idle(cdp, 90))
    check("browser speechSynthesis spoke the sentences", await cdp.js("__browserSpeak > 0"), str(await cdp.js("__browserSpeak")))
    errs = await cdp.js("__errors")
    exc = [e for e in cdp.events if e.get("method") == "Runtime.exceptionThrown"]
    check("no JavaScript errors", not errs and not exc, str(errs or [e["params"]["exceptionDetails"].get("text") for e in exc])[:300])


async def main(chrome: str) -> int:
    import socket
    for port in (PORT, DEBUG_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is in use; refusing to test against it")
                return 2
    tmp = Path(tempfile.mkdtemp(prefix="sixt-voicepage-"))
    env = {**os.environ, "LLM_MODE": "mock", "MCP_MODE": "mock", "CONTEXT_MODE": "offline", "VOICE_ENGINE": "browser",
           "TTS_PROVIDER": "edge", "MOCK_LATENCY": "0.2", "STORE_PATH": str(tmp / "v.db"), "PYTHONIOENCODING": "utf-8"}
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
                                        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "about:blank"],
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
