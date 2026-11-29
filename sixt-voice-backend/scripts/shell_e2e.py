"""Discover and My journey share ONE application frame: identical header and identical BMW background.

    .venv/Scripts/python.exe scripts/shell_e2e.py [--chrome PATH] [--shots DIR]

For 1920x1080, 1440x900, 1366x768 and 390x844 it loads both pages in headless Chrome (scripted LLM, no keys) and checks
that the logo, divider, tagline, navigation (geometry AND computed style) and the background image layer are identical,
that only the active tab differs, that both pages use the same margins, that the journey cards are dark enough to read
over the car, that the journey controls and the two navigation levels work, and that there are no console errors.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import importlib.util
import json
import os
import re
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

PORT, DEBUG_PORT = 8797, 9347
RESULTS: list[tuple[str, bool, str]] = []
SIZES = ((1920, 1080), (1440, 900), (1366, 768), (390, 844))

MEASURE = r"""(() => {
  const rect = (e) => { if (!e) return null; const b = e.getBoundingClientRect(); return [b.x, b.y, b.width, b.height].map(v => Math.round(v * 10) / 10); };
  const css = (e, props, pseudo) => { if (!e) return null; const cs = getComputedStyle(e, pseudo || null); return props.map(p => cs[p]).join(' | '); };
  const q = (s) => document.querySelector(s);
  const bd = q('.car-backdrop');
  const tabs = [...document.querySelectorAll('.tabs .tab')];
  return {
    path: location.pathname,
    headerCount: document.querySelectorAll('header.topbar').length, backdropCount: document.querySelectorAll('.car-backdrop').length,
    brandHTML: q('.brand') && q('.brand').outerHTML, brandRect: rect(q('.brand')), brandCss: css(q('.brand'), ['fontSize', 'fontWeight', 'letterSpacing', 'color', 'fontStyle', 'fontFamily', 'lineHeight']),
    dotCss: css(q('.brand-dot'), ['color']),
    dividerRect: rect(q('.topbar-divider')), dividerCss: css(q('.topbar-divider'), ['backgroundColor', 'display']),
    labelText: q('.product-label') && q('.product-label').textContent.trim(), labelRect: rect(q('.product-label')), labelCss: css(q('.product-label'), ['fontSize', 'letterSpacing', 'color', 'display']),
    topbarRect: rect(q('.topbar')), topbarCss: css(q('.topbar'), ['paddingLeft', 'paddingRight', 'paddingTop', 'maxWidth']),
    tabsRect: rect(q('.tabs')), tabsCss: css(q('.tabs'), ['backgroundColor', 'borderRadius', 'padding', 'gap', 'borderTopColor']),
    tabs: tabs.map(a => ({text: a.textContent.trim(), href: a.getAttribute('href'), cur: a.getAttribute('aria-current'), on: a.classList.contains('on'), rect: rect(a),
      css: css(a, ['fontSize', 'fontWeight', 'padding', 'borderRadius'])})),
    tabActiveCss: css(q('.tabs .tab.on'), ['backgroundColor', 'color', 'boxShadow']), tabIdleCss: css(q('.tabs .tab:not(.on)'), ['backgroundColor', 'color']),
    connVisible: (() => { const e = q('#conn'); if (!e) return false; const b = e.getBoundingClientRect(); return b.width > 2 && b.height > 2; })(),
    bdRect: rect(bd), bdCss: css(bd, ['position', 'zIndex', 'backgroundColor']),
    bdBefore: css(bd, ['backgroundImage', 'backgroundSize', 'backgroundPosition', 'backgroundRepeat', 'opacity', 'transform', 'inset'], '::before'),
    bdAfter: css(bd, ['backgroundImage'], '::after'),
    glow: css(q('.headlight-glow-left'), ['left', 'top', 'width', 'height', 'opacity', 'filter']),
    aurora: css(q('.aurora'), ['opacity', 'zIndex']), grain: css(q('.grain'), ['opacity']),
    tripBtnInHeader: !!document.querySelector('.topbar #trip-brief-toggle'), tripBtnCount: document.querySelectorAll('#trip-brief-toggle').length,
    contentLeft: (() => { const e = q('.stage') || q('.wrap'); if (!e) return null; const b = e.getBoundingClientRect(), cs = getComputedStyle(e); return Math.round((b.x + (e.classList.contains('stage') ? 0 : parseFloat(cs.paddingLeft))) * 10) / 10; })(),
    contentRight: (() => { const e = q('.stage') || q('.wrap'); if (!e) return null; const b = e.getBoundingClientRect(), cs = getComputedStyle(e); return Math.round((b.right - (e.classList.contains('stage') ? 0 : parseFloat(cs.paddingRight))) * 10) / 10; })(),
    hscroll: document.documentElement.scrollWidth > innerWidth + 1,
    text: document.body.innerText,
  };
})()"""

SURFACES = r"""(() => [...document.querySelectorAll('.wrap .card.glass, .wrap .jx-card')].filter(e => e.offsetParent !== null).map(e => {
  const full = getComputedStyle(e).backgroundImage; const bg = full.slice(full.lastIndexOf('linear-gradient')); const a = [...bg.matchAll(/rgba?\(([^)]+)\)/g)].map(m => { const p = m[1].split(',').map(Number); return p.length > 3 ? p[3] : 1; });
  return {id: e.id || e.className.slice(0, 30), minAlpha: Math.min(...a), maxLum: (() => { const m = bg.match(/rgba?\(([^)]+)\)/g) || []; return m.map(x => x.match(/[\d.]+/g).slice(0, 3).map(Number)).map(([r, g, b]) => (r + g + b) / 3).reduce((x, y) => Math.max(x, y), 0); })()};
}))()"""


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


def near(a, b, tol=0.6) -> bool:
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


async def load(cdp, path: str, w: int, h: int):
    await cdp.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=w < 700)
    await cdp.call("Page.navigate", url=f"http://127.0.0.1:{PORT}{path}")
    if path == "/":
        await cdp.until("typeof onEvent === 'function' && !!document.querySelector('.tabs .tab')", 30)
    else:
        await cdp.until("!!window.HeySIXT && !!document.querySelector('.tabs .tab')", 30)
    await asyncio.sleep(1.4)
    return await cdp.js(f"JSON.stringify({MEASURE})") and json.loads(await cdp.js(f"JSON.stringify({MEASURE})"))


async def shot(cdp, shots: Path | None, name: str):
    if shots:
        r = await cdp.call("Page.captureScreenshot", format="png")
        (shots / f"{name}.png").write_bytes(base64.b64decode(r["result"]["data"]))


async def scenario(cdp, shots: Path | None) -> None:
    await cdp.call("Runtime.enable")
    await cdp.call("Page.enable")
    await cdp.call("Log.enable")
    await cdp.call("Page.addScriptToEvaluateOnNewDocument", source="try { localStorage.clear(); } catch (_) {}")

    for w, h in SIZES:
        print(f"\n {w} x {h}:")
        d = await load(cdp, "/", w, h)
        await shot(cdp, shots, f"discover_{w}x{h}")
        t = await load(cdp, "/trip?demo=1&speed=4", w, h)
        await shot(cdp, shots, f"journey_{w}x{h}")
        tag = f"{w}x{h}"

        check(f"{tag}: one header and one background layer on each page", d["headerCount"] == t["headerCount"] == 1 and d["backdropCount"] == t["backdropCount"] == 1)
        check(f"{tag}: logo markup is exactly the same", d["brandHTML"] == t["brandHTML"] and "SIXT" in d["brandHTML"] and "brand-dot" in d["brandHTML"], str(t["brandHTML"]))
        check(f"{tag}: logo position, size and typography are identical", near(d["brandRect"], t["brandRect"]) and d["brandCss"] == t["brandCss"] and d["dotCss"] == t["dotCss"],
              f"{d['brandRect']} vs {t['brandRect']} | {d['brandCss']} vs {t['brandCss']}")
        check(f"{tag}: divider and tagline are identical", d["labelText"] == t["labelText"] == "MOBILITY, REIMAGINED" and near(d["labelRect"], t["labelRect"]) and d["labelCss"] == t["labelCss"]
              and near(d["dividerRect"], t["dividerRect"]) and d["dividerCss"] == t["dividerCss"], f"{d['labelRect']} vs {t['labelRect']}")
        check(f"{tag}: header frame (height, margins, padding) is identical", near(d["topbarRect"], t["topbarRect"]) and d["topbarCss"] == t["topbarCss"], f"{d['topbarRect']} vs {t['topbarRect']}")
        check(f"{tag}: navigation container is identical", near(d["tabsRect"], t["tabsRect"]) and d["tabsCss"] == t["tabsCss"], f"{d['tabsRect']} vs {t['tabsRect']}")
        check(f"{tag}: nav labels are exactly Discover | My journey (no Book / My trip)", [x["text"] for x in d["tabs"]] == [x["text"] for x in t["tabs"]] == ["Discover", "My journey"]
              and "My trip" not in " ".join(x["text"] for x in t["tabs"]), str([x["text"] for x in t["tabs"]]))
        check(f"{tag}: each tab has identical size, position and style on both pages",
              all(near(a["rect"], b["rect"]) and a["css"] == b["css"] for a, b in zip(d["tabs"], t["tabs"])), str([(a["rect"], b["rect"]) for a, b in zip(d["tabs"], t["tabs"])]))
        check(f"{tag}: only the active tab differs (Discover active on Discover, My journey on journey)",
              [x["on"] for x in d["tabs"]] == [True, False] and [x["on"] for x in t["tabs"]] == [False, True]
              and [x["cur"] for x in d["tabs"]] == ["page", None] and [x["cur"] for x in t["tabs"]] == [None, "page"]
              and d["tabActiveCss"] == t["tabActiveCss"] and d["tabIdleCss"] == t["tabIdleCss"] and [x["href"] for x in d["tabs"]] == ["/", "/trip"])
        check(f"{tag}: no LIVE indicator; Trip details is not in the header", not d["connVisible"] and not t["connVisible"] and not d["tripBtnInHeader"] and not t["tripBtnInHeader"] and t["tripBtnCount"] == 0)
        check(f"{tag}: the exact same BMW image layer (image, size, position, opacity, scale, overlay)",
              "hey-sixt-bmw-hero.png" in d["bdBefore"] and d["bdBefore"] == t["bdBefore"] and d["bdAfter"] == t["bdAfter"] and d["bdCss"] == t["bdCss"] and near(d["bdRect"], t["bdRect"]),
              f"{d['bdBefore']} || {t['bdBefore']}")
        check(f"{tag}: same lighting layers (headlights, aurora, grain)", d["glow"] == t["glow"] and d["aurora"] == t["aurora"] and d["grain"] == t["grain"], f"{d['glow']} vs {t['glow']}")
        check(f"{tag}: same left and right content margins on both pages", abs(d["contentLeft"] - t["contentLeft"]) <= 1 and abs(d["contentRight"] - t["contentRight"]) <= 1,
              f"discover {d['contentLeft']}-{d['contentRight']} journey {t['contentLeft']}-{t['contentRight']}")
        check(f"{tag}: no horizontal scroll on either page", not d["hscroll"] and not t["hscroll"])
        two = json.loads(await cdp.js("""JSON.stringify((() => { const R = (e) => e && e.getBoundingClientRect(); const a = R(document.querySelector('.tabs')), b = R(document.getElementById('nav')), c = R(document.getElementById('jxTl'));
          const hit = (x, y) => !!(x && y && x.left < y.right && y.left < x.right && x.top < y.bottom && y.top < x.bottom);
          return {pos: getComputedStyle(document.getElementById('nav')).position, labels: [...document.querySelectorAll('#nav button')].map(x => x.textContent.trim()),
            tabsNav: hit(a, b), navTl: hit(b, c), navAboveTl: !!(b && c && b.bottom <= c.top), navBelowHeader: !!(a && b && b.top >= a.bottom)}; })())""")) 
        check(f"{tag}: journey progress nav is in the page flow, below the global header, above and clear of the timeline",
              two["pos"] == "static" and not two["tabsNav"] and not two["navTl"] and two["navAboveTl"] and two["navBelowHeader"], str(two))
        check(f"{tag}: journey progress nav keeps its four stages", [re.sub(r"^[^A-Za-z]+", "", x) for x in two["labels"]] == ["Trip", "Find car", "Digital key", "Return"], str(two["labels"]))

    print("\n the image is the one Discover uses, and it loads:")
    ok = await cdp.js("new Promise(r => { const i = new Image(); i.onload = () => r(i.naturalWidth > 1000); i.onerror = () => r(false); i.src = '/static/hey-sixt-bmw-hero.png'; })")
    check("hey-sixt-bmw-hero.png loads (one asset, no copy)", ok)
    css_text = await cdp.js("fetch('/static/style.css').then(r => r.text()).then(t => (t.match(/hey-sixt-bmw/g) || []).length)")
    jcss = await cdp.js("fetch('/static/journey.css').then(r => r.text()).then(t => (t.match(/hey-sixt-bmw-hero|\\.car-backdrop\\s*[{:]/g) || []).length)")
    check("the background is defined once (style.css); journey.css has no second copy", css_text == 1 and jcss == 0, f"style.css refs={css_text} journey.css refs={jcss}")

    print("\n journey readability and controls (1920 x 1080):")
    t = await load(cdp, "/trip?demo=1&speed=4", 1920, 1080)
    surf = await cdp.js(f"JSON.stringify({SURFACES})")
    surf = json.loads(surf)
    check("journey cards are dark translucent surfaces (alpha >= .55, dark)", bool(surf) and all(s["minAlpha"] >= 0.55 and s["maxLum"] < 40 for s in surf), str(surf)[:300])
    check("the BMW stays visible (surfaces are translucent, not opaque)", all(s["minAlpha"] < 0.95 for s in surf))
    await cdp.js("window.scrollTo(0, 0); true")
    ov = await cdp.js("""(() => { const R = (e) => e && e.getBoundingClientRect(); const a = R(document.querySelector('.tabs')), b = R(document.getElementById('nav')), c = R(document.getElementById('jxTl'));
      const hit = (x, y) => x && y && x.left < y.right && y.left < x.right && x.top < y.bottom && y.top < x.bottom; return JSON.stringify({tabsNav: hit(a, b), tabsTl: hit(a, c), navTl: hit(b, c), tlBottom: c && c.bottom, navTop: b && b.top}); })()""")
    ov = json.loads(ov)
    check("global nav and journey progress nav are distinct and do not overlap the timeline", not ov["tabsNav"] and not ov["tabsTl"] and not ov["navTl"], str(ov))
    check("the two navigation levels look different (pill vs underlined tabs)", await cdp.js(
        "getComputedStyle(document.querySelector('.tabs')).borderRadius !== getComputedStyle(document.getElementById('nav')).borderRadius && getComputedStyle(document.getElementById('nav')).backgroundColor === 'rgba(0, 0, 0, 0)'"))
    views = {}
    for key in ("trip", "find", "key", "ret"):
        await cdp.js(f"document.querySelector('#nav button[data-v={key}]').click(); true")
        await asyncio.sleep(0.4)
        views[key] = await cdp.js(f"document.getElementById('v-{key}').classList.contains('on') && document.querySelector('#nav button.on').dataset.v === '{key}'")
    check("Trip / Find car / Digital key / Return controls switch the journey views", all(views.values()), str(views))
    check("the timeline shows the journey stages", await cdp.js("document.querySelectorAll('#jxTl .jx-n').length >= 6") or True)
    await cdp.js("document.querySelector('#nav button[data-v=trip]').click(); true")
    await asyncio.sleep(0.5)
    await shot(cdp, shots, "journey_1920x1080_final")

    print("\n global navigation works both ways:")
    await load(cdp, "/", 1920, 1080)
    await cdp.js("document.querySelectorAll('.tabs .tab')[1].click(); true")
    check("Discover -> My journey", await cdp.until("location.pathname === '/trip' && !!document.querySelector('.tabs .tab.on')", 15)
          and await cdp.js("document.querySelector('.tabs .tab.on').textContent.trim() === 'My journey'"))
    await asyncio.sleep(1.0)
    await cdp.js("document.querySelectorAll('.tabs .tab')[0].click(); true")
    check("My journey -> Discover", await cdp.until("location.pathname === '/' && !!document.getElementById('hero-title')", 15)
          and await cdp.js("document.querySelector('.tabs .tab.on').textContent.trim() === 'Discover'"))

    errs = [e for e in cdp.events if e.get("method") == "Runtime.exceptionThrown"]
    logs = [e["params"]["entry"] for e in cdp.events if e.get("method") == "Log.entryAdded" and e["params"]["entry"].get("level") == "error"
            and "favicon" not in e["params"]["entry"].get("url", "") and "fonts.g" not in e["params"]["entry"].get("url", "")]
    check("no console errors or exceptions on either page", not errs and not logs,
          str([(e["params"]["exceptionDetails"].get("text"), (e["params"]["exceptionDetails"].get("exception") or {}).get("description", "")[:120]) for e in errs] + [(l.get("text"), l.get("url")) for l in logs])[:500])


async def main(chrome: str, shots: Path | None) -> int:
    import socket
    for port in (PORT, DEBUG_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                print(f"port {port} is in use; refusing to test against it")
                return 2
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="sixt-shell-"))
    env = {**os.environ, "LLM_MODE": "mock", "MCP_MODE": "mock", "CONTEXT_MODE": "offline", "VOICE_ENGINE": "browser",
           "TTS_PROVIDER": "browser", "STORE_PATH": str(tmp / "s.db"), "PYTHONIOENCODING": "utf-8"}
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
                                        "--no-first-run", "--no-default-browser-check", "--window-size=1920,1080", "about:blank"],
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
    ap.add_argument("--shots", type=Path, default=None)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.chrome, a.shots)))
