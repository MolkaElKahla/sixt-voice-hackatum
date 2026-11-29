"""Browser-to-backend end-to-end check: real server, real web/app.js in headless Chrome, real LLM + TTS.

Starts uvicorn (SIXT mocked, offline context, throwaway store) and headless Chrome, then drives the page
through the DevTools protocol. Speech recognition is simulated by calling the page's own onInterim/onFinal
handlers (exactly what the /stt socket calls), so the whole client pipeline runs: turn identity, dedupe,
echo filter, barge-in, TTS playback queue.

    .venv/Scripts/python.exe scripts/browser_e2e.py [--chrome PATH]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parent.parent
PORT, DEBUG_PORT = 8791, 9341
CHROMES = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
           "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
RESULTS: list[tuple[str, bool, str]] = []

INSTRUMENT = r"""
(() => {
  window.__events = [];
  const orig = onEvent;
  onEvent = (ev) => { window.__events.push(ev); return orig(ev); };
  window.__sent = [];
  const origSend = send;
  send = (obj) => { window.__sent.push(obj); return origSend(obj); };
  window.__tts = [];
  const origFetch = window.fetch;
  window.fetch = (url, opts) => {
    if (String(url).includes('/tts')) { try { window.__tts.push(JSON.parse(opts.body)); } catch (_) {} }
    return origFetch(url, opts);
  };
  window.__playing = 0; window.__maxPlaying = 0;
  const origPlay = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    if (!this.__wired) {
      this.__wired = true;
      this.addEventListener('playing', () => { window.__playing++; window.__maxPlaying = Math.max(window.__maxPlaying, window.__playing); });
      const stop = () => { if (this.__on) { this.__on = false; window.__playing--; } };
      this.addEventListener('playing', () => { this.__on = true; });
      this.addEventListener('pause', stop); this.addEventListener('ended', stop);
    }
    return origPlay.call(this);
  };
  window.__errors = [];
  window.addEventListener('error', (e) => window.__errors.push(String(e.message)));
  return true;
})()
"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


class CDP:
    def __init__(self, ws):
        self.ws, self.i, self.pending, self.events = ws, 0, {}, []

    async def reader(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                self.pending.pop(msg["id"]).set_result(msg)
            else:
                self.events.append(msg)

    async def call(self, method, **params):
        self.i += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.i] = fut
        await self.ws.send(json.dumps({"id": self.i, "method": method, "params": params}))
        return await asyncio.wait_for(fut, 60)

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        res = r.get("result", {})
        if res.get("exceptionDetails"):
            raise RuntimeError(f"JS error in {expr[:60]}: {res['exceptionDetails'].get('text')}")
        return res.get("result", {}).get("value")

    async def until(self, expr, timeout=60.0, every=0.2):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if await self.js(expr):
                return True
            await asyncio.sleep(every)
        return False


async def idle(cdp, timeout=90):
    """The current turn finished on the server and the browser finished speaking it."""
    return await cdp.until("currentTurn !== null && __events.some(e => e.type==='turn_done' && e.turn_id===currentTurn)"
                           " && !playing && speechBuf.size===0", timeout)


async def spoken_in(cdp, turn_expr="currentTurn"):
    return await cdp.js(f"__events.filter(e => e.type==='speech' && e.turn_id===({turn_expr})).map(e => e.text)")


WS_TAP = r"""
window.__wsIn = [];
const _WS = window.WebSocket;
window.WebSocket = function (url, protocols) {
  const sock = protocols ? new _WS(url, protocols) : new _WS(url);
  if (String(url).endsWith('/ws')) sock.addEventListener('message', (m) => { try { window.__wsIn.push(JSON.parse(m.data)); } catch (_) {} });
  return sock;
};
window.WebSocket.prototype = _WS.prototype;
Object.assign(window.WebSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 });
"""


async def scenario(cdp):
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Page.addScriptToEvaluateOnNewDocument", source=WS_TAP)
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}/")
    ok = await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 30)
    check("page loads and connects", ok)
    await cdp.js(INSTRUMENT)
    await cdp.until("__events.length >= 0", 2)

    print("\n voice switch (fake microphone device):")
    await cdp.js("orb.click(); true")
    on = await cdp.until("micOn === true && !!micStream && sttSocket !== null", 20)
    check("tap 1: microphone + STT socket start", on)
    await cdp.js("window.__track = micStream && micStream.getTracks()[0]; window.__stt = sttSocket; true")
    await cdp.js("orb.click(); true")
    off = await cdp.until("micOn === false && micStream === null && sttSocket === null && micCtx === null", 10)
    check("tap 2: mic track stopped, STT socket and audio graph closed",
          off and await cdp.js("__track && __track.readyState === 'ended' && __stt.readyState >= 2"))
    # From here on speech recognition is simulated by calling the page's own handlers.
    await cdp.js("micOn = true; sessionActive = true; true")

    got_weather = await cdp.until("__wsIn.some(e => e.type === 'munich_weather')", 15)
    w = await cdp.js("(__wsIn.find(e => e.type === 'munich_weather') || {}).weather")
    print("   backend Munich weather:", w)
    check("real current Munich weather pushed by the backend", got_weather and w and w.get("source") == "open-meteo", str(w))
    check("UI weather follows the backend value", await cdp.js(
        "document.getElementById('cars-wrap').dataset.weather !== undefined && !document.getElementById('munich-weather').hidden"))

    print("\n turn 1 (typed):")
    await cdp.js("input.value = 'I need a BMW for two people, travelling to Italy with my dog.'; form.requestSubmit(); true")
    check("turn 1 completes and is spoken", await idle(cdp))
    said = await spoken_in(cdp)
    print("   SIXT:", " ".join(said or []))
    check("assistant spoke", bool(said))
    card = await cdp.js("cardBody.innerText")
    check("trip brief shows no invented pickup", "Pickup branch" not in (card or "") and "Pickup time" not in (card or ""), card)
    check("TTS requests were English", await cdp.js("__tts.length > 0 && __tts.every(r => r.lang === 'en')"))

    print("\n turn 2 (voice final, committed twice by STT):")
    starts_before = await cdp.js("__events.filter(e => e.type==='turn_started').length")
    llm_text = "Pickup at Munich Airport, this Friday at 10 am until Sunday at 6 pm."
    await cdp.js(f"onFinal({json.dumps(llm_text)}); onFinal({json.dumps(llm_text)}); true")
    check("turn 2 completes", await idle(cdp, 120))
    starts = await cdp.js("__events.filter(e => e.type==='turn_started').length")
    sent = await cdp.js(f"__sent.filter(m => m.type==='user_text' && m.text==={json.dumps(llm_text)}).length")
    check("duplicate final -> one user_text sent, one turn", sent == 1 and starts - starts_before == 1, f"sent={sent} turns={starts - starts_before}")
    said = await spoken_in(cdp)
    print("   SIXT:", " ".join(said or []))

    print("\n echo of our own voice:")
    if said:
        await cdp.js(f"lastPlaybackEnd = Date.now(); onFinal({json.dumps(said[-1])}); true")
        await asyncio.sleep(0.5)
        echoed = await cdp.js(f"__sent.filter(m => m.type==='user_text' && m.text==={json.dumps(said[-1])}).length")
        check("assistant's own sentence heard back is not a user turn", echoed == 0)

    print("\n turn 3 + barge-in during playback:")
    await cdp.js("input.value = 'What would you recommend for us, and why?'; form.requestSubmit(); true")
    got_audio = await cdp.until("playing === true", 60, 0.05)
    check("playback started", got_audio)
    barged_turn = await cdp.js("currentTurn")
    await cdp.js("onInterim('wait I want an automatic'); true")
    stopped = await cdp.js("playing === false && speechBuf.size === 0")
    check("barge-in stops playback immediately", stopped)
    sent_int = await cdp.js("__sent.some(m => m.type==='interrupt')")
    check("interrupt sent to server", sent_int)
    await cdp.js("onFinal('Wait, I want an automatic.'); true")
    check("correction turn completes", await idle(cdp, 120))
    late = await cdp.js(f"(() => {{ const i = __events.findIndex(e => e.type==='interrupted' && e.turn_id==={barged_turn});"
                        f" return i < 0 ? -1 : __events.slice(i+1).filter(e => e.type==='speech' && e.turn_id==={barged_turn}).length; }})()")
    check("server acknowledged the interruption", late is not None and late >= 0, f"late={late}")
    check("no speech of the interrupted turn after interruption", late in (0, -1) or late == 0, f"late={late}")
    said = await spoken_in(cdp)
    print("   SIXT:", " ".join(said or []))
    check("automatic stored in the trip", "automatic" in ((await cdp.js("JSON.stringify(draft)")) or ""))
    check("never two audio clips at once", (await cdp.js("__maxPlaying")) <= 1, str(await cdp.js("__maxPlaying")))

    print("\n select a vehicle:")
    await cdp.js("input.value = 'Yes, please reserve the BMW 520 Touring.'; form.requestSubmit(); true")
    check("selection turn completes", await idle(cdp, 120))
    print("   SIXT:", " ".join(await spoken_in(cdp) or []))
    sel = await cdp.js("(draft.selected_offer || {}).title || null")
    hero = await cdp.until("(() => { const s = document.querySelector('.selected-vehicle-scene');"
                           " return s && !s.hidden && s.classList.contains('drive-in'); })()", 10)
    hero_title = await cdp.js("(document.querySelector('.selected-vehicle-title') || {}).textContent || ''")
    check("selected offer comes from the backend trip state", bool(sel), str(sel))
    check("that exact vehicle drives into the hero stage", hero and bool(sel) and hero_title in sel, f"hero={hero_title!r} sel={sel!r}")

    print("\n checkout categories:")
    cats = await cdp.until("['.mileage-category','.protection-category','.addons-category'].every(c => document.querySelector(c))", 30)
    check("mileage, protection and add-ons are separate categories", cats)
    if cats:
        async def configure(action_js, field):
            n0 = await cdp.js("__events.filter(e => e.type==='booking_summary').length")
            m0 = await cdp.js("__sent.filter(m => m.type==='configure_booking').length")
            chosen = await cdp.js(action_js)
            ok = await cdp.until(f"__sent.filter(m => m.type==='configure_booking').length > {m0}", 5)
            msg = await cdp.js("__sent.filter(m => m.type==='configure_booking').slice(-1)[0]")
            got = await cdp.until(f"__events.filter(e => e.type==='booking_summary').length > {n0} || "
                                  f"__events.slice(-3).some(e => e.type==='error')", 30)
            summ = await cdp.js("(__events.filter(e => e.type==='booking_summary').slice(-1)[0] || {}).summary")
            shown = await cdp.js("(document.querySelector('.checkout-total strong') || {}).textContent || ''")
            sent_value = msg.get(field) if field != "addons" else (chosen in (msg.get("addons") or []) or chosen in (msg.get("remove_addons") or []))
            check(f"{field}: UI sent the chosen SIXT id ({chosen})", ok and (sent_value is True or sent_value == chosen), json.dumps(msg)[:200])
            check(f"{field}: backend returned an exact SIXT total that the UI shows",
                  got and bool(summ) and summ.get("total_display") == shown, f"summary={summ and summ.get('total_display')} shown={shown!r}")
            return summ

        await configure("(() => { const s = [...document.querySelectorAll('.mileage-category select')][0];"
                        " const o = [...s.options].find(o => o.value && o.value !== s.value) || s.options[s.options.length-1];"
                        " s.value = o.value; s.dispatchEvent(new Event('change')); return o.value; })()", "mileage")
        await cdp.until("!configurationPending", 10)
        await configure("(() => { const r = [...document.querySelectorAll('input[name=sixt-protection]')].find(r => !r.checked && !r.disabled);"
                        " r.click(); return r.value; })()", "protection")
        await cdp.until("!configurationPending", 10)
        await configure("(() => { const l = document.querySelector('.addon-choice'); l.querySelector('input').click();"
                        " return l.dataset.addonName; })()", "addons")
        await cdp.until("!configurationPending", 10)

        print("\n confirm (explicit customer action only):")
        never_auto = await cdp.js("!__events.some(e => e.type==='confirmed')")
        check("nothing confirmed before the customer taps Confirm", never_auto)
        ready = await cdp.until("confirmBtn.disabled === false", 15)
        check("Confirm enabled only once a SIXT summary is awaiting confirmation", ready and await cdp.js("draft.status === 'awaiting_confirmation' || bookingSummary !== null"))
        await cdp.js("confirmBtn.click(); true")
        conf = await cdp.until("__events.some(e => e.type==='confirmed')", 30)
        check("confirmed only after the server's confirmed event", conf and await cdp.js("pill.textContent === 'Booked'"))

    print("\n weather states (contract: window.SIXTWeatherUI.set):")
    for mode in ("rain", "snow", "fog", "sun", "neutral"):
        await cdp.js(f"window.SIXTWeatherUI.set({{condition: '{mode}', location: 'Munich'}}); true")
        await asyncio.sleep(0.2)
        state = await cdp.js("document.getElementById('cars-wrap').dataset.weather")
        anim = await cdp.js("(() => { const el = document.querySelector('.selected-vehicle-runway') || document.querySelector('.car-img');"
                            " return el ? getComputedStyle(el, '::before').animationName : 'no-element'; })()")
        effect = anim not in ("none", "no-element")
        check(f"{mode}: applied to cars + selected-vehicle stage", state == mode and (effect if mode != "neutral" else not effect), f"state={state} anim={anim}")
    await cdp.js("window.dispatchEvent(new CustomEvent('sixt:munich-weather', {detail: {condition: 'snow', location: 'Munich'}})); true")
    check("sixt:munich-weather event works", (await cdp.js("document.getElementById('cars-wrap').dataset.weather")) == "snow")
    await cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
    anim = await cdp.js("(() => { const el = document.querySelector('.selected-vehicle-runway') || document.querySelector('.car-img');"
                        " return el ? getComputedStyle(el, '::before').animationName : 'no-element'; })()")
    check("prefers-reduced-motion turns the weather animation off", anim == "none", anim)
    await cdp.call("Emulation.setEmulatedMedia", features=[])
    await cdp.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
    await asyncio.sleep(0.5)
    overflow = await cdp.js("document.documentElement.scrollWidth - window.innerWidth")
    check("mobile 390 px: no horizontal overflow", overflow <= 1, f"overflow={overflow}px")
    await cdp.call("Emulation.clearDeviceMetricsOverride")

    print("\n reset + German:")
    await cdp.js("resetBtn.click(); true")
    await asyncio.sleep(0.5)
    await cdp.js("__tts.length = 0; input.value = 'Ich brauche ein Auto für das Wochenende in München.'; form.requestSubmit(); true")
    check("German turn completes", await idle(cdp, 120))
    said = await spoken_in(cdp)
    print("   SIXT:", " ".join(said or []))
    check("server switched to German", await cdp.js("conversationLanguage === 'de'"))
    check("German speech + German TTS", await cdp.js(
        "__events.filter(e=>e.type==='speech'&&e.turn_id===currentTurn).every(e=>e.conversation_language==='de')"
        " && __tts.length>0 && __tts.every(r=>r.lang==='de')"))
    check("detected language not persisted as the user's choice",
          (await cdp.js("localStorage.getItem('sixt-language')")) in (None, "en"))
    errs = await cdp.js("__errors")
    exc = [e for e in cdp.events if e.get("method") == "Runtime.exceptionThrown"]
    check("no JavaScript errors", not errs and not exc, json.dumps(errs or [e["params"]["exceptionDetails"].get("text") for e in exc])[:300])


async def main(chrome: str) -> int:
    import socket
    for port in (PORT, DEBUG_PORT):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is already in use by another process; refusing to test against it")
                return 2
    tmp = Path(tempfile.mkdtemp(prefix="sixt-e2e-"))
    env = {**os.environ, "MCP_MODE": "mock", "CONTEXT_MODE": "live", "STORE_PATH": str(tmp / "e2e.db"),
           "MOCK_LATENCY": "0.3", "PYTHONIOENCODING": "utf-8"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server:app", "--port", str(PORT)],
                              cwd=ROOT, env=env, stdout=open(tmp / "server.log", "wb"), stderr=subprocess.STDOUT)
    browser = None
    try:
        async with httpx.AsyncClient() as http:
            for _ in range(60):
                if server.poll() is not None:
                    raise SystemExit(f"server exited early, see {tmp / 'server.log'}")
                try:
                    if (await http.get(f"http://127.0.0.1:{PORT}/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
            browser = subprocess.Popen([chrome, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}",
                                        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                        f"--user-data-dir={tmp / 'chrome'}", "--no-first-run",
                                        "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
                                        "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            page = None
            for _ in range(60):
                try:
                    pages = (await http.get(f"http://127.0.0.1:{DEBUG_PORT}/json/list")).json()
                    page = next(p for p in pages if p.get("type") == "page")
                    break
                except (httpx.HTTPError, StopIteration, ValueError):
                    await asyncio.sleep(0.5)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = CDP(ws)
            reader = asyncio.create_task(cdp.reader())
            try:
                await scenario(cdp)
            finally:
                reader.cancel()
    finally:
        if browser:
            browser.kill()
        server.kill()
        print(f"\n server log: {tmp / 'server.log'}")
    failed = [r for r in RESULTS if not r[1]]
    print(f" {len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome", default=next((c for c in CHROMES if Path(c).exists()), "chrome"))
    sys.exit(asyncio.run(main(ap.parse_args().chrome)))
