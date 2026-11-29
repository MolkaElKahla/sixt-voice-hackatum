"""Drive the real web app through the ONE demo journey and (optionally) record it.

The journey: an Italian holiday described naturally -> trip understood -> sunny-weather convertible with a
transparent price -> booking review and confirmation -> simulated flight delay handled with consent -> arrival
and finding the car. Everything runs through the real server and the real web/app.js in headless Chrome. Speech
recognition is replaced by typing into the composer (the same path as the speech final), nothing is faked in
the app. Headless Chrome has no audio output, so the video is silent and uses the app's own captions.

    # server for the demo (sunny override makes the convertible scenario reproducible):
    WEATHER_OVERRIDE=sunny CONTEXT_MODE=live VOICE_ENGINE=browser python -m uvicorn app.server:app --port 8001
    python scripts/record_demo.py --url http://127.0.0.1:8001 --out demo-assets            # screenshots + transcript
    python scripts/record_demo.py --url http://127.0.0.1:8001 --out demo-assets --record   # + MP4 (needs imageio-ffmpeg)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import websockets

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_e2e import CHROMES, INSTRUMENT, CDP, idle, spoken_in  # noqa: E402

DEBUG_PORT = 9355
W, H = 1920, 1080

JOURNEY = {
    "plans": "I'm going to Italy next weekend with my boyfriend and my dog. I only drive BMW, something comfortable.",
    "pickup": "Munich Airport, Friday the 4th of December at 10 in the morning, back on Sunday the 6th at 6 in the evening. We're driving to Florence.",
    "pick": "Let's go with the BMW 520 Touring.",
    "choose": "Oh, the convertible sounds lovely actually. Let's take that one, with cross-border and unlimited kilometres.",
}

TITLES = {
    "plans": ("01", "She understands the trip", "One natural sentence. No forms."),
    "route": ("02", "She checks the road for you", "Real route and weather, then a recommendation."),
    "choose": ("03", "A car for this trip, with the price in the open", "Choice, extras and total, all explicit."),
    "review": ("04", "You review. You confirm.", "Nothing is booked until you tap Confirm."),
    "delay": ("05", "She looks after the journey", "Simulated flight delay. Your booking changes only if you say yes."),
    "arrive": ("06", "She walks you to the car", "Parking spot and plate are simulated demo data."),
}

TITLE_JS = r"""
(t) => {
  let el = document.getElementById('demo-chapter');
  if (!el) {
    el = document.createElement('div'); el.id = 'demo-chapter';
    el.style.cssText = 'position:fixed;left:50%;bottom:34px;transform:translateX(-50%) translateY(12px);z-index:99999;'
      + 'display:flex;gap:16px;align-items:center;padding:14px 26px 14px 18px;border-radius:999px;'
      + 'background:rgba(12,12,14,.86);border:1px solid rgba(255,255,255,.12);backdrop-filter:blur(14px);'
      + 'font-family:Manrope,DM Sans,sans-serif;color:#fff;opacity:0;transition:opacity .45s,transform .45s;pointer-events:none';
    document.body.appendChild(el);
  }
  if (!t) { el.style.opacity = 0; el.style.transform = 'translateX(-50%) translateY(12px)'; return; }
  el.innerHTML = '<span style="font-weight:800;color:#ff5f00;font-size:18px;letter-spacing:.08em">' + t[0] + '</span>'
    + '<span><b style="font-size:18px;display:block;letter-spacing:-.01em">' + t[1] + '</b>'
    + '<span style="font-size:13px;color:#a8a8b3">' + t[2] + '</span></span>';
  el.style.opacity = 1; el.style.transform = 'translateX(-50%) translateY(0)';
}
"""


class Recorder:
    def __init__(self, cdp: CDP, out: Path, enabled: bool):
        self.cdp, self.out, self.enabled = cdp, out, enabled
        self.frames: list[tuple[float, Path]] = []
        self.dir = Path(tempfile.mkdtemp(prefix="sixt-frames-"))
        self._task: asyncio.Task | None = None
        self._stop = False

    async def _loop(self) -> None:
        n = 0
        while not self._stop:
            t = time.time()
            try:
                r = await self.cdp.call("Page.captureScreenshot", format="jpeg", quality=88)
                f = self.dir / f"f{n:06d}.jpg"
                f.write_bytes(base64.b64decode(r["result"]["data"]))
                self.frames.append((t, f))
                n += 1
            except Exception:  # noqa: BLE001  navigation in progress
                await asyncio.sleep(0.2)
            await asyncio.sleep(max(0.0, 0.1 - (time.time() - t)))

    def start(self) -> None:
        if self.enabled:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop = True
        if self._task:
            await self._task

    def encode(self, mp4: Path) -> bool:
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except ImportError:
            ff = shutil.which("ffmpeg")
        if not ff or len(self.frames) < 20:
            print("  no ffmpeg available (pip install imageio-ffmpeg): MP4 not produced")
            return False
        listing = self.dir / "frames.txt"
        lines = []
        for (t0, f), nxt in zip(self.frames, self.frames[1:] + [(self.frames[-1][0] + 1.0, None)]):
            lines += [f"file '{f.as_posix()}'", f"duration {max(0.04, min(nxt[0] - t0, 3.0)):.3f}"]
        lines.append(f"file '{self.frames[-1][1].as_posix()}'")
        listing.write_text("\n".join(lines), encoding="utf-8")
        cmd = [ff, "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf",
               f"scale={W}:{H}:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "18",
               "-movflags", "+faststart", str(mp4)]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True


async def shot(cdp: CDP, path: Path) -> None:
    r = await cdp.call("Page.captureScreenshot", format="png")
    path.write_bytes(base64.b64decode(r["result"]["data"]))
    print(f"  saved {path.name}")


async def chapter(cdp: CDP, key: str | None) -> None:
    await cdp.js(f"({TITLE_JS})({json.dumps(TITLES.get(key)) if key else 'null'}); true")


async def type_and_send(cdp: CDP, text: str, pace: float) -> None:
    await cdp.js("input.focus(); input.value=''; true")
    step = 3
    for i in range(0, len(text), step):
        await cdp.js(f"input.value = {json.dumps(text[: i + step])}; input.dispatchEvent(new Event('input')); true")
        await asyncio.sleep(pace)
    await asyncio.sleep(0.4)
    await cdp.js("form.requestSubmit(); true")


async def say(cdp: CDP, label: str, text: str, pace: float, log: list) -> list[str]:
    t0 = time.time()
    await type_and_send(cdp, text, pace)
    ok = await idle(cdp, 150)
    said = await spoken_in(cdp) or []
    log.append({"step": label, "customer": text, "assistant": said, "seconds": round(time.time() - t0, 1), "completed": ok})
    print(f"\n[{label}] CUSTOMER: {text}\n   SIXT ({time.time() - t0:.1f}s): {' '.join(said)}")
    return said


async def journey(cdp: CDP, base: str, out: Path, rec: Recorder, pace: float) -> list:
    log: list = []
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=1, mobile=False)
    await cdp.call("Log.enable")
    await cdp.call("Page.navigate", url=base + "/")
    assert await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 40), \
        "page did not connect"
    await cdp.js("localStorage.removeItem('sixt-session-id'); true")
    await cdp.call("Page.navigate", url=base + "/")
    await cdp.until("typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'", 40)
    await cdp.js(INSTRUMENT)
    await cdp.js("micOn = true; sessionActive = true; true")  # speech recognition is simulated through typing
    rec.start()
    await asyncio.sleep(2.5)
    await shot(cdp, out / "booking-experience-empty.png")

    await chapter(cdp, "plans")
    await say(cdp, "plans", JOURNEY["plans"], pace, log)
    await asyncio.sleep(1.2)
    await say(cdp, "pickup", JOURNEY["pickup"], pace, log)
    await chapter(cdp, "route")
    await cdp.until("document.querySelectorAll('#cars .car, #cars article, #cars [data-offer]').length > 0", 40)
    await asyncio.sleep(2.5)
    await shot(cdp, out / "vehicle-recommendation.png")
    await asyncio.sleep(1.0)

    await chapter(cdp, "choose")
    await say(cdp, "pick", JOURNEY["pick"], pace, log)
    await asyncio.sleep(1.2)
    await shot(cdp, out / "convertible-suggestion.png")
    await say(cdp, "choose", JOURNEY["choose"], pace, log)
    await cdp.until("!!bookingSummary", 90)
    await asyncio.sleep(2.0)
    await chapter(cdp, "review")
    await shot(cdp, out / "booking-experience.png")
    await asyncio.sleep(2.0)

    can_confirm = await cdp.until("!document.getElementById('confirm').disabled", 30)
    log.append({"step": "review", "confirm_enabled": can_confirm})
    if can_confirm:
        await cdp.js("document.getElementById('confirm').click(); true")
        await cdp.until("draft && draft.status === 'confirmed'", 90)
        await asyncio.sleep(3.0)
        await shot(cdp, out / "booking-confirmed.png")
        log.append({"step": "confirmed", "confirmation_number": await cdp.js("draft.confirmation_number")})
        await idle(cdp, 60)

        await chapter(cdp, "delay")
        before = await cdp.js("__events.filter(e => e.type==='speech').length")
        await cdp.js("send({type:'advance', to:'flight_delayed'}); true")
        await cdp.until(f"__events.filter(e => e.type==='speech').length > {before}", 60)
        await asyncio.sleep(4.5)
        log.append({"step": "flight_delayed", "assistant": await cdp.js(
            "__events.filter(e => e.type==='notification').slice(-1).map(e => e.speak)")})
        await shot(cdp, out / "flight-delay.png")
        await idle(cdp, 60)
        has_card = await cdp.until("!!document.querySelector('#moment .moment-yes[data-say]')", 10)
        log.append({"step": "consent_card_visible", "visible": has_card})
        t0 = time.time()
        await asyncio.sleep(1.5)
        if has_card:
            before = await cdp.js("__events.filter(e => e.type==='turn_done').length")
            await cdp.js("document.querySelector('#moment .moment-yes').click(); true")
            await cdp.until(f"__events.filter(e => e.type==='turn_done').length > {before}", 150)
            await idle(cdp, 150)
        else:
            await say(cdp, "delay-yes", "Yes, please move it.", pace, log)
        said = await spoken_in(cdp) or []
        log.append({"step": "delay-yes", "assistant": said, "seconds": round(time.time() - t0, 1)})
        print(f"\n[delay-yes via consent card] SIXT: {' '.join(said)}")
        await asyncio.sleep(1.5)

        await chapter(cdp, "arrive")
        before = await cdp.js("__events.filter(e => e.type==='speech').length")
        await cdp.js("send({type:'advance', to:'arrived'}); true")
        await cdp.until(f"__events.filter(e => e.type==='speech').length > {before}", 60)
        await asyncio.sleep(4.5)
        log.append({"step": "arrived", "assistant": await cdp.js(
            "__events.filter(e => e.type==='notification').slice(-1).map(e => e.speak)")})
        await idle(cdp, 60)
        await chapter(cdp, None)

        await cdp.call("Page.navigate", url=base + "/trip")
        await asyncio.sleep(5)
        await chapter(cdp, "arrive")
        await shot(cdp, out / "journey-dashboard.png")
        await cdp.js("document.querySelector('#nav button[data-v=\"find\"]')?.click(); true")
        await asyncio.sleep(2.0)
        await shot(cdp, out / "find-car.png")
        await cdp.js("document.getElementById('openAR')?.click(); true")
        await asyncio.sleep(1.5)
        await cdp.js("document.getElementById('arSim')?.click(); true")
        await asyncio.sleep(5)
        await shot(cdp, out / "ar-navigation.png")
        await asyncio.sleep(3)
        await chapter(cdp, None)
    errors = await cdp.js("window.__errors || []")
    log.append({"step": "console_errors", "errors": errors})
    return log


async def main(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    chrome = args.chrome or next((c for c in CHROMES if Path(c).exists()), None)
    if not chrome:
        sys.exit("no Chrome/Edge found; pass --chrome")
    tmp = Path(tempfile.mkdtemp(prefix="sixt-demo-chrome-"))
    browser = subprocess.Popen(
        [chrome, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}", "--use-fake-ui-for-media-stream",
         "--use-fake-device-for-media-stream", f"--user-data-dir={tmp}", "--no-first-run", "--hide-scrollbars",
         "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required", f"--window-size={W},{H}",
         "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        async with httpx.AsyncClient() as http:
            for _ in range(60):
                try:
                    page = next(p for p in (await http.get(f"http://127.0.0.1:{DEBUG_PORT}/json/list")).json()
                                if p.get("type") == "page")
                    break
                except (httpx.HTTPError, StopIteration, ValueError):
                    await asyncio.sleep(0.5)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = CDP(ws)
            reader = asyncio.create_task(cdp.reader())
            rec = Recorder(cdp, out, args.record)
            try:
                log = await journey(cdp, args.url.rstrip("/"), out, rec, args.pace)
            finally:
                await rec.stop()
                reader.cancel()
            (out / "journey-transcript.json").write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
            if args.record:
                ok = rec.encode(out / "sixt-journey-os-demo.mp4")
                print("  video:", "sixt-journey-os-demo.mp4" if ok else "not produced")
    finally:
        browser.kill()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8001")
    ap.add_argument("--out", default="demo-assets")
    ap.add_argument("--chrome")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--pace", type=float, default=0.04, help="seconds per typed 3-character step")
    sys.exit(asyncio.run(main(ap.parse_args())))
