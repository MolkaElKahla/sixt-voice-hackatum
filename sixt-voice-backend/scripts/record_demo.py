"""Drive the REAL web app through the whole Hey SIXT journey, assert every stage, take the screenshots, and
(optionally) record the video.

  live    part 1 on `/`: the real booking assistant (real LLM, real SIXT stage MCP offers, real weather/route), a
          deliberate click on Confirm, then the real confirmed booking carries into `/trip`.
  demo    the deterministic simulated journey at `/trip?demo=1` (no LLM, no network needed except for the car photo).
  both    live booking, then continues into the journey with that booking (default).

Speech recognition is replaced by typing into the composer (the same path as a speech final). Headless Chrome has
no audio output, so the video is silent and uses the app's own captions. Waits for the model are shown as a
labelled time-lapse. Everything after the booking is a labelled simulation in the app itself.

    # server for the live part (sunny override makes the convertible suggestion reproducible):
    WEATHER_OVERRIDE=sunny CONTEXT_MODE=live VOICE_ENGINE=browser python -m uvicorn app.server:app --port 8001
    python scripts/record_demo.py --url http://127.0.0.1:8001 --out demo-assets --mode both --record
    python scripts/record_demo.py --url http://127.0.0.1:8001 --out demo-assets --mode demo   # deterministic, offline-safe
Video encoding needs ffmpeg or `pip install imageio-ffmpeg`.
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

PLANS = "I'm going to Italy next weekend with my boyfriend and my dog. I only drive BMW, something comfortable."
PICKUP = ("Munich Airport, Friday the 4th of December at 10 in the morning, back on Sunday the 6th at 4 in the afternoon. "
          "We're driving to Florence.")
PICK = "Let's go with the BMW 520 Touring."
CHOOSE = "Oh, the convertible sounds lovely actually. Let's take that one, with cross-border and unlimited kilometres."

TITLES = {
    "plans": ("01", "She understands the trip", "One natural sentence. No forms."),
    "route": ("02", "She checks the road for you", "Real fleet, real route, real weather."),
    "choose": ("03", "A car for this trip, with the price in the open", "Choice, extras and total, all explicit."),
    "review": ("04", "You review. You confirm.", "Nothing is booked until you tap Confirm."),
    "journey": ("05", "The journey continues", "From confirmation to return, in one place."),
    "checkin": ("06", "Digital check-in", "Simulated documents. Nothing is uploaded or verified."),
    "inspect": ("07", "Guided pickup inspection", "Tap the shutter. The next angle follows. Simulated analysis."),
    "branch": ("08", "Find your SIXT branch", "Route from your location, or a labelled demo route."),
    "ar": ("09", "She walks you to the car", "AR guidance. Parking spot and plate are simulated demo data."),
    "key": ("10", "Your phone is the key", "Simulated digital key. Not connected to SIXT vehicles."),
    "companion": ("11", "She looks after the trip", "Simulated traffic and weather moments."),
    "return": ("12", "Guided return inspection", "Pickup vs return, pre-existing vs new. Simulated."),
    "done": ("13", "Journey complete", "Everything in one place."),
}

OVERLAY_JS = r"""
(t) => {
  let el = document.getElementById('demo-chapter');
  if (!el) {
    el = document.createElement('div'); el.id = 'demo-chapter';
    el.style.cssText = 'position:fixed;left:28px;top:84px;z-index:99999;display:flex;gap:14px;align-items:center;padding:12px 22px 12px 16px;'
      + 'border-radius:16px;background:rgba(10,10,12,.88);border:1px solid rgba(255,255,255,.14);backdrop-filter:blur(14px);'
      + 'font-family:Manrope,DM Sans,sans-serif;color:#fff;opacity:0;transition:opacity .45s,transform .45s;pointer-events:none;transform:translateY(-8px);max-width:420px';
    document.body.appendChild(el);
  }
  const ov = document.querySelector('.jx-ov.on');
  el.style.top = ov ? 'auto' : '84px';
  el.style.bottom = ov ? (document.getElementById('jxAr') && document.getElementById('ar').classList.contains('on') ? '170px' : '26px') : 'auto';
  if (!t) { el.style.opacity = 0; return; }
  el.innerHTML = '<span style="font-weight:800;color:#ff5f00;font-size:20px;letter-spacing:.06em">' + t[0] + '</span>'
    + '<span><b style="font-size:16px;display:block;letter-spacing:-.01em">' + t[1] + '</b><span style="font-size:12.5px;color:#aeaab6">' + t[2] + '</span></span>';
  el.style.opacity = 1; el.style.transform = 'none';
}
"""
LAPSE_JS = r"""
(f) => {
  let el = document.getElementById('demo-lapse');
  if (!el) {
    el = document.createElement('div'); el.id = 'demo-lapse';
    el.style.cssText = 'position:fixed;right:28px;bottom:120px;z-index:99999;padding:9px 16px;border-radius:999px;background:rgba(10,10,12,.88);'
      + 'border:1px solid rgba(255,153,93,.5);color:#ffc29f;font:800 12px Manrope,sans-serif;letter-spacing:.12em;text-transform:uppercase;pointer-events:none;transition:opacity .3s';
    document.body.appendChild(el);
  }
  el.textContent = '⏩ Time-lapse ' + f + '×'; el.style.opacity = f > 1 ? 1 : 0;
}
"""
ERR_JS = r"""
window.__errors = window.__errors || [];
addEventListener('error', (e) => window.__errors.push(String(e.message)));
addEventListener('unhandledrejection', (e) => window.__errors.push('unhandled: ' + String(e.reason)));
const __ce = console.error; console.error = (...a) => { window.__errors.push('console.error: ' + a.map(String).join(' ')); __ce.apply(console, a); };
"""

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


class Recorder:
    def __init__(self, cdp: CDP, enabled: bool):
        self.cdp, self.enabled, self.factor = cdp, enabled, 1.0
        self.frames: list[tuple[float, Path, float]] = []
        self.dir = Path(tempfile.mkdtemp(prefix="hey-sixt-frames-"))
        self._task: asyncio.Task | None = None
        self._stop = False

    async def _loop(self) -> None:
        n = 0
        while not self._stop:
            t = time.time()
            try:
                r = await self.cdp.call("Page.captureScreenshot", format="jpeg", quality=90)
                f = self.dir / f"f{n:06d}.jpg"
                f.write_bytes(base64.b64decode(r["result"]["data"]))
                self.frames.append((t, f, self.factor))
                n += 1
            except Exception:  # noqa: BLE001  navigation in progress
                await asyncio.sleep(0.15)
            await asyncio.sleep(max(0.0, 0.09 - (time.time() - t)))

    def start(self) -> None:
        if self.enabled and not self._task:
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
        lines = []
        for (t0, f, fac), nxt in zip(self.frames, self.frames[1:] + [(self.frames[-1][0] + 1.0, None, 1.0)]):
            lines += [f"file '{f.as_posix()}'", f"duration {max(0.03, min((nxt[0] - t0) / fac, 2.5)):.3f}"]
        lines.append(f"file '{self.frames[-1][1].as_posix()}'")
        listing = self.dir / "frames.txt"
        listing.write_text("\n".join(lines), encoding="utf-8")
        cmd = [ff, "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf",
               f"scale={W}:{H}:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "19",
               "-movflags", "+faststart", str(mp4)]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True


class Ctx:
    def __init__(self, cdp: CDP, base: str, out: Path, rec: Recorder, pace: float):
        self.cdp, self.base, self.out, self.rec, self.pace = cdp, base, out, rec, pace
        self.log: list = []

    async def shot(self, name: str) -> None:
        r = await self.cdp.call("Page.captureScreenshot", format="png")
        (self.out / name).write_bytes(base64.b64decode(r["result"]["data"]))
        print(f"  saved {name}")

    async def chapter(self, key: str | None) -> None:
        await self.cdp.js(f"({OVERLAY_JS})({json.dumps(TITLES.get(key)) if key else 'null'}); true")

    async def lapse(self, factor: float) -> None:
        self.rec.factor = factor
        await self.cdp.js(f"({LAPSE_JS})({factor}); true")

    async def until(self, expr: str, timeout: float = 30.0) -> bool:
        return await self.cdp.until(expr, timeout, 0.15)

    async def click(self, sel: str) -> None:
        ok = await self.cdp.js(f"(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return false; e.click(); return true; }})()")
        if not ok:
            raise RuntimeError(f"nothing to click: {sel}")

    async def state(self, expr: str):
        return await self.cdp.js(f"HeySIXT.state.{expr}")

    async def collect_errors(self, label: str) -> list:
        try:
            errs = await self.cdp.js("window.__errors || []") or []
        except Exception:  # noqa: BLE001
            errs = []
        self.log.append({"step": f"console_errors:{label}", "errors": errs})
        return errs


async def goto(ctx: Ctx, url: str, ready: str, timeout: float = 40) -> bool:
    await ctx.cdp.call("Page.navigate", url=url)
    await asyncio.sleep(0.8)
    return await ctx.until(ready, timeout)


async def type_and_send(ctx: Ctx, text: str) -> None:
    cdp = ctx.cdp
    await cdp.js("input.focus(); input.value=''; true")
    step = 3
    for i in range(0, len(text), step):
        await cdp.js(f"input.value = {json.dumps(text[: i + step])}; input.dispatchEvent(new Event('input')); true")
        await asyncio.sleep(ctx.pace)
    await asyncio.sleep(0.4)
    await cdp.js("form.requestSubmit(); true")


async def say(ctx: Ctx, label: str, text: str) -> list[str]:
    t0 = time.time()
    await type_and_send(ctx, text)
    await ctx.lapse(4)
    ok = await idle(ctx.cdp, 170)
    await ctx.lapse(1)
    said = await spoken_in(ctx.cdp) or []
    ctx.log.append({"step": label, "customer": text, "assistant": said, "seconds": round(time.time() - t0, 1), "completed": ok})
    print(f"\n[{label}] CUSTOMER: {text}\n   SIXT ({time.time() - t0:.1f}s): {' '.join(said)}")
    return said


# ---------------------------------------------------------------------------------------------- part 1: live booking
async def part_live(ctx: Ctx) -> bool:
    cdp = ctx.cdp
    ready = "typeof onEvent === 'function' && document.getElementById('conn').textContent === 'Live'"
    check("booking page loads and connects", await goto(ctx, ctx.base + "/", ready))
    await cdp.js("localStorage.removeItem('sixt-session-id'); true")
    await goto(ctx, ctx.base + "/", ready)
    await cdp.js(INSTRUMENT)
    await cdp.js("micOn = true; sessionActive = true; true")  # speech recognition is simulated through typing
    ctx.rec.start()
    await asyncio.sleep(2.0)
    await ctx.shot("booking-empty.png")

    await ctx.chapter("plans")
    a = await say(ctx, "plans", PLANS)
    check("assistant answered the first message", bool(a))
    await asyncio.sleep(1.0)
    await say(ctx, "pickup", PICKUP)
    await ctx.chapter("route")
    check("vehicle cards are shown", await ctx.until("document.querySelectorAll('#cars .car-card').length > 0", 60))
    await asyncio.sleep(3.0)
    await ctx.shot("vehicle-recommendation.png")
    await asyncio.sleep(1.0)

    await ctx.chapter("choose")
    await say(ctx, "pick", PICK)
    await asyncio.sleep(1.0)
    await say(ctx, "choose", CHOOSE)
    title = (await cdp.js("(selectedOffer && selectedOffer.title) || ''")) or ""
    if "onvertible" not in title:
        # the model did not switch the car: the customer can always pick the card themselves (a real UI action)
        print("  convertible not selected by voice; picking it from its card")
        ctx.log.append({"step": "ui_pick_convertible", "reason": "assistant did not switch vehicles", "selected_before": title})
        await cdp.js("""(() => { const c = [...document.querySelectorAll('#cars .car-card')].find(x => /convertible/i.test(x.textContent));
          if (c) c.querySelector('.car-pick').click(); })()""")
        await ctx.lapse(4)
        await ctx.until("selectedOffer && /onvertible/i.test(selectedOffer.title || '')", 90)
        await asyncio.sleep(1.0)
        await idle(cdp, 120)
        await ctx.lapse(1)
    await ctx.until("!!bookingSummary", 120)
    await asyncio.sleep(1.5)
    sel = await cdp.js("(selectedOffer && selectedOffer.title) || ''")
    check("a convertible is the selected vehicle", "onvertible" in (sel or ""), sel)
    await ctx.chapter("review")
    await cdp.js("document.querySelector('.ticket').scrollIntoView({block:'start'}); true")
    await asyncio.sleep(1.2)
    await cdp.js("window.scrollBy(0, 260); true")
    await asyncio.sleep(2.0)
    await ctx.shot("booking.png")
    await asyncio.sleep(1.5)

    enabled = await ctx.until("!document.getElementById('confirm').disabled", 40)
    check("Confirm becomes available only after the summary", enabled)
    if not enabled:
        return False
    await cdp.js("document.getElementById('confirm').scrollIntoView({block:'center'}); true")
    await asyncio.sleep(1.0)
    await ctx.click("#confirm")  # the one deliberate click
    confirmed = await ctx.until("draft && draft.status === 'confirmed'", 120)
    check("booking confirmed through the real confirm path", confirmed)
    ctx.log.append({"step": "confirmed", "confirmation_number": await cdp.js("draft.confirmation_number"),
                    "simulated": await cdp.js("(__events.find(e => e.type==='confirmed')||{}).simulated")})
    check("clear transition to My journey is offered",
          await ctx.until("!!document.querySelector('#moment .moment-yes[href=\"/trip\"]')", 20))
    await asyncio.sleep(3.0)
    await ctx.shot("booking-confirmed.png")
    errs = await ctx.collect_errors("booking")
    check("no console errors on the booking page", not errs, "; ".join(errs[:3]))
    await ctx.chapter("journey")
    await asyncio.sleep(1.2)
    return confirmed


# ---------------------------------------------------------------------------------------------- part 2: the journey
async def sign(ctx: Ctx) -> None:
    await ctx.until("document.getElementById('agree').classList.contains('on')", 15)
    await asyncio.sleep(1.0)
    await ctx.cdp.js("""(() => { const c = document.getElementById('sig'), r = c.getBoundingClientRect();
      const ev = (t, x, y) => c.dispatchEvent(new PointerEvent(t, {clientX: r.left + x, clientY: r.top + y, pointerId: 1, bubbles: true}));
      c.setPointerCapture = () => {}; ev('pointerdown', 30, 80);
      for (let i = 0; i < 40; i++) ev('pointermove', 30 + i * 9, 70 + Math.sin(i / 3) * 34);
      ev('pointerup', 400, 70); })()""")
    await asyncio.sleep(1.0)


async def shoot_all(ctx: Ctx, total: int, shot_at: dict[int, str]) -> None:
    for i in range(total):
        await ctx.until("!document.getElementById('jxiS').disabled", 20)
        await asyncio.sleep(0.9)
        await ctx.click("#jxiS")
        if i in shot_at:
            await ctx.until("!!document.querySelector('#jxiR.on')", 10)
            await asyncio.sleep(0.5)
            await ctx.shot(shot_at[i])
        if i < total - 1:
            await ctx.until(f"document.getElementById('jxiC').textContent.startsWith('{i + 2} /')", 20)


async def part_journey(ctx: Ctx, live: bool) -> None:
    cdp = ctx.cdp
    url = ctx.base + ("/trip" if live else "/trip?demo=1&reset=1")
    ready = "!!window.HeySIXT && !!document.querySelector('#jxNext')" + \
        (" && typeof liveJourney === 'object' && !!liveJourney && !!liveJourney.pickup" if live else "")
    check("journey dashboard loads", await goto(ctx, url, ready, 60))
    ctx.rec.start()
    await ctx.chapter("journey")
    await asyncio.sleep(3.5)
    steps = await cdp.js("HeySIXT.steps()")
    check("reservation is the first completed step", bool(steps) and steps[0][1] is True and not any(s[1] for s in steps[1:]), str(steps))
    check("journey uses " + ("the real confirmed booking" if live else "the demo reservation"),
          bool(await cdp.js("D.status === 'confirmed' && !!D.confirmation")))
    await ctx.shot("journey-dashboard.png")
    await asyncio.sleep(1.5)

    # --- check-in: licence -> ID -> agreement, no Next buttons
    await ctx.chapter("checkin")
    await ctx.click("#jxGo")
    await ctx.until("document.getElementById('jxDoc').classList.contains('on')", 10)
    await asyncio.sleep(1.4)
    await ctx.click("#jxUseDemo")
    await ctx.until("HeySIXT.state.lic === 1", 30)
    check("licence processed (simulated)", await ctx.state("lic") == 1)
    await ctx.until("document.getElementById('jxDoc').classList.contains('on') && !!document.getElementById('jxUseDemo')", 15)
    await asyncio.sleep(1.2)
    check("identity document opens automatically after the licence",
          await cdp.js("document.getElementById('jxDocT').textContent === 'Identity document'"))
    await ctx.click("#jxUseDemo")
    await ctx.until("document.querySelectorAll('#jxFields .jx-field.filled').length >= 3", 15)
    await ctx.shot("checkin.png")
    await ctx.until("HeySIXT.state.id === 1", 30)
    check("identity processed (simulated)", await ctx.state("id") == 1)
    await ctx.until("document.getElementById('agree').classList.contains('on')", 15)
    check("agreement opens automatically after the identity document",
          await cdp.js("document.getElementById('agree').classList.contains('on')"))
    await sign(ctx)
    await ctx.click("#signOk")
    await ctx.until("HeySIXT.steps()[1][1] === true", 15)
    check("check-in completes and the tracker updates", await cdp.js("HeySIXT.steps()[1][1] === true"))
    await ctx.until("document.getElementById('v-hand').classList.contains('on')", 15)
    check("app moves on to the inspection by itself", await cdp.js("document.getElementById('v-hand').classList.contains('on')"))

    # --- pickup inspection: only the shutter, no Next
    await ctx.chapter("inspect")
    await asyncio.sleep(2.0)
    await ctx.click("#jxStartI")
    await ctx.until("document.getElementById('jxInsp').classList.contains('on')", 10)
    await shoot_all(ctx, 10, {1: "inspection.png"})
    await ctx.until("document.getElementById('jxiRep').classList.contains('on')", 20)
    await asyncio.sleep(1.6)
    check("pickup inspection report is produced", await cdp.js("document.querySelectorAll('#jxiRep .jx-thumb').length === 10"))
    await ctx.shot("inspection-report.png")
    await asyncio.sleep(1.5)
    await ctx.click("#jxiDone")
    await ctx.until("HeySIXT.steps()[2][1] === true && document.getElementById('v-find').classList.contains('on')", 15)
    check("pickup inspection recorded and journey moves to the branch", await cdp.js("HeySIXT.steps()[2][1] === true"))

    # --- branch route
    await ctx.chapter("branch")
    await asyncio.sleep(1.6)
    await ctx.click("#jxShare")
    await ctx.until("HeySIXT.steps()[3][1] === true", 30)
    check("branch route is shown (live or labelled demo route)",
          await cdp.js("HeySIXT.steps()[3][1] === true && !!document.querySelector('#jxRoute .jx-steps')"))
    ctx.log.append({"step": "route_source", "source": await cdp.js("(HeySIXT.state.loc.route || {}).source")})
    await asyncio.sleep(3.2)
    await ctx.shot("find-car.png")

    # --- AR: the distance falls by itself, arrival moves on to the key
    await ctx.chapter("ar")
    await ctx.click("#jxToAR")
    await ctx.until("document.getElementById('ar').classList.contains('on')", 5)
    await ctx.chapter("ar")
    d_seen: list[str] = []
    t0 = time.time()
    shot_ar = False
    while time.time() - t0 < 25 and not await cdp.js("document.getElementById('jxAr').classList.contains('arrived')"):
        d = await cdp.js("document.getElementById('jxArDist').textContent")
        if d and (not d_seen or d_seen[-1] != d):
            d_seen.append(d)
        if not shot_ar and d and d.endswith(" m") and d[:-2].strip().isdigit() and 20 <= int(d[:-2]) <= 34:
            await ctx.shot("ar-navigation.png")
            shot_ar = True
        await asyncio.sleep(0.2)
    nums = [int(x[:-2]) for x in d_seen if x.endswith(" m") and x[:-2].isdigit()]
    check("AR distance falls automatically from 140 m", bool(nums) and nums[0] >= 120 and nums == sorted(nums, reverse=True), str(d_seen[:6]))
    await ctx.until("document.getElementById('v-key').classList.contains('on')", 15)
    check("AR arrival moves to the digital key automatically",
          bool(await cdp.js("document.getElementById('v-key').classList.contains('on')")) and await ctx.state("ar") == 1)

    # --- digital key
    await ctx.chapter("key")
    await asyncio.sleep(2.0)
    await ctx.click("#jxUnlock")
    await ctx.until("document.querySelectorAll('#jxKs li.done').length >= 3", 15)
    await ctx.shot("digital-key.png")
    await ctx.until("HeySIXT.state.unlock === 1", 20)
    check("digital key unlocks (simulated) and the timeline updates", await cdp.js("HeySIXT.steps()[5][1] === true"))
    await ctx.until("document.getElementById('v-trip').classList.contains('on')", 15)
    await ctx.chapter("companion")
    await asyncio.sleep(3.2)
    check("each companion notification is recorded once", await cdp.js("Object.keys(HeySIXT.state.notes).length >= 2"))
    await ctx.shot("journey-companion.png")
    await asyncio.sleep(1.2)

    # --- return
    await ctx.chapter("return")
    await cdp.js("HeySIXT.show('ret'); true")
    await asyncio.sleep(2.6)
    check("return reminder arrives once", bool(await cdp.js("!!HeySIXT.state.notes.ret")))
    await ctx.click("#jxRetBtn")
    await ctx.until("document.getElementById('jxInsp').classList.contains('on')", 10)
    await shoot_all(ctx, 12, {2: "return-inspection.png"})
    await ctx.until("document.getElementById('jxiRep').classList.contains('on')", 20)
    await asyncio.sleep(1.6)
    check("return report separates pre-existing from new simulated damage",
          bool(await cdp.js("document.querySelectorAll('#jxiRep .jx-tag.pre').length >= 2 && document.querySelectorAll('#jxiRep .jx-tag.new').length >= 1")))
    await ctx.shot("return.png")
    await asyncio.sleep(2.0)
    await ctx.click("#jxiDone")
    await ctx.until("document.getElementById('v-done').classList.contains('on')", 15)
    check("journey completes on the final screen", bool(await cdp.js("HeySIXT.steps().every(s => s[1])")))
    await ctx.chapter("done")
    await asyncio.sleep(4.0)
    await ctx.shot("journey-complete.png")
    await asyncio.sleep(2.5)
    await ctx.chapter(None)
    errs = await ctx.collect_errors("journey")
    check("no console errors on the journey page", not errs, "; ".join(errs[:3]))

    # --- reset
    await ctx.click("#jxReplay")
    await asyncio.sleep(1.0)
    await ctx.until("!!window.HeySIXT && HeySIXT.steps().filter(s => s[1]).length === 1", 20)
    check("reset returns the journey to its starting state", bool(await cdp.js("HeySIXT.steps().filter(s => s[1]).length === 1")))


async def run(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    chrome = args.chrome or next((c for c in CHROMES if Path(c).exists()), None)
    if not chrome:
        sys.exit("no Chrome/Edge found; pass --chrome")
    tmp = Path(tempfile.mkdtemp(prefix="hey-sixt-chrome-"))
    browser = subprocess.Popen(
        [chrome, "--headless=new", f"--remote-debugging-port={DEBUG_PORT}", "--use-fake-ui-for-media-stream",
         "--use-fake-device-for-media-stream", f"--user-data-dir={tmp}", "--no-first-run", "--hide-scrollbars",
         "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required", f"--window-size={W},{H}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rc = 0
    try:
        page = None
        async with httpx.AsyncClient() as http:
            for _ in range(60):
                try:
                    page = next(p for p in (await http.get(f"http://127.0.0.1:{DEBUG_PORT}/json/list")).json() if p.get("type") == "page")
                    break
                except (httpx.HTTPError, StopIteration, ValueError):
                    await asyncio.sleep(0.5)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            cdp = CDP(ws)
            reader = asyncio.create_task(cdp.reader())
            rec = Recorder(cdp, args.record)
            ctx = Ctx(cdp, args.url.rstrip("/"), out, rec, args.pace)
            try:
                await cdp.call("Runtime.enable")
                await cdp.call("Page.enable")
                await cdp.call("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=1, mobile=False)
                await cdp.call("Page.addScriptToEvaluateOnNewDocument", source=ERR_JS)
                if args.geo != "none":
                    # recording uses a browser location override (central Munich) so the live route path can be shown
                    await cdp.call("Emulation.setGeolocationOverride", latitude=48.1374, longitude=11.5755, accuracy=25)
                    r = await cdp.call("Browser.grantPermissions", permissions=["geolocation"])
                    if "error" in r:
                        print("  (could not grant geolocation to the page; the labelled demo route will be used)")
                live_ok = False
                if args.mode in ("live", "both"):
                    live_ok = await part_live(ctx)
                    if args.mode == "both" and not live_ok:
                        print("  live booking did not complete: continuing with the deterministic demo journey")
                await part_journey(ctx, live=live_ok)
            finally:
                await rec.stop()
                reader.cancel()
            (out / "journey-transcript.json").write_text(json.dumps(ctx.log, indent=2, ensure_ascii=False), encoding="utf-8")
            failed = [c for c in CHECKS if not c[1]]
            print(f"\n  checks: {len(CHECKS) - len(failed)} passed, {len(failed)} failed")
            rc = 1 if failed else 0
            if args.record:
                ok = rec.encode(out / "hey-sixt-demo.mp4")
                print("  video:", "hey-sixt-demo.mp4" if ok else "not produced")
    finally:
        browser.kill()
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8001")
    ap.add_argument("--out", default="demo-assets")
    ap.add_argument("--chrome")
    ap.add_argument("--mode", choices=["live", "demo", "both"], default="both")
    ap.add_argument("--geo", choices=["munich", "none"], default="munich")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--pace", type=float, default=0.045, help="seconds per typed 3-character step")
    sys.exit(asyncio.run(run(ap.parse_args())))
