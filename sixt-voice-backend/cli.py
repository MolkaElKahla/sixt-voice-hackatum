#!/usr/bin/env python3
"""Terminal client.

  python cli.py                         # in-process, uses .env
  python cli.py --ws ws://localhost:8000/ws   # talk to the running server (same protocol iOS uses)
  python cli.py --session <id>          # resume a journey

Commands:
  /confirm               tap Confirm (exact total from the summary)
  /accept <id>           accept a recommendation   /decline <id>   decline it
  /advance <moment>      demo clock: day_before | flight_delayed | arrived | on_trip | return_eve | returned
  /trip  /draft  /recs   show trip state / legacy card / last recommendations
  /partial <text>        partial transcript (speculative prefetch)
  /interrupt  /reset  /quit
Anything else is sent as if it were the final speech transcript.
"""
import argparse
import asyncio
import json
import sys

C = {"dim": "\033[2m", "b": "\033[1m", "g": "\033[32m", "y": "\033[33m", "c": "\033[36m", "r": "\033[31m", "x": "\033[0m"}


class Printer:
    def __init__(self, verbose=False):
        self.verbose = verbose
        self.done = asyncio.Event()
        self.done.set()
        self.last_draft: dict = {}
        self.last_trip: dict = {}
        self.last_recs: list = []
        self.session_id = None

    async def handle(self, ev: dict):
        t, ms = ev.get("type"), ev.get("t_ms")
        stamp = f"{C['dim']}[{ms:>5}ms]{C['x']} " if ms is not None else ""
        if t == "speech":
            tag = {"filler": "💬", "notification": "📣"}.get(ev["kind"], "🔊")
            col = C["dim"] if ev["kind"] == "filler" else C["g"]
            print(f"{stamp}{tag} {col}{ev['text']}{C['x']}")
        elif t == "tool_call":
            print(f"{stamp}🔧 {C['y']}{ev['name']}({json.dumps(ev['args'], ensure_ascii=False)}){C['x']}")
        elif t == "tool_result":
            s = json.dumps(ev["result"], ensure_ascii=False)
            print(f"{stamp}   {C['dim']}→ {s[:170]}{'…' if len(s) > 170 else ''}{C['x']}")
        elif t == "draft":
            self.last_draft = ev["draft"]
            card = {k: v for k, v in ev["draft"].items() if k not in ("quote",)}
            print(f"{stamp}📋 {C['c']}{json.dumps(card, ensure_ascii=False)}{C['x']}")
            if ev["draft"].get("quote"):
                print(f"      {C['c']}quote: {ev['draft']['quote']}{C['x']}")
        elif t == "assistant_delta" and self.verbose:
            print(ev["text"], end="", flush=True)
        elif t == "turn_done":
            m = ev["metrics"]
            print(f"{stamp}⏱  {C['dim']}first_token={m['first_token_ms']}ms first_speech={m['first_speech_ms']}ms "
                  f"total={m.get('total_ms')}ms steps={m['llm_steps']} prefetch_hits={m['prefetch_hits']}{C['x']}")
            if self.last_draft.get("status") == "awaiting_confirmation":
                print(f"   {C['b']}👉 booking draft ready. Type /confirm to simulate tapping the Confirm button.{C['x']}")
            self.done.set()
        elif t == "confirmed":
            sim = " (simulated fallback)" if ev.get("simulated") else ""
            print(f"{stamp}✅ {C['g']}CONFIRMED {ev['confirmation_number']} {ev.get('total', '')}{sim}{C['x']}")
            if ev.get("note"):
                print(f"      {C['dim']}{ev['note']}{C['x']}")
        elif t == "ready":
            self.session_id = ev.get("session_id")
            print(f"{C['dim']}session {self.session_id}{C['x']}")
        elif t == "trip":
            self.last_trip = ev["trip"]
        elif t == "offers":
            for o in ev["offers"]:
                print(f"      🚗 {C['c']}{o['title']} [{o['bucket']}] {o['seats']}p/{o['bags']}b "
                      f"{o['total']} {o['currency']}  {'; '.join(o.get('reasons', []))}{C['x']}")
        elif t == "context":
            for h in ev["context"].get("hints", []):
                print(f"      🌍 {C['dim']}{h}{C['x']}")
        elif t == "recommendations":
            self.last_recs = ev["recommendations"]
            for r in ev["recommendations"]:
                cost = f"{r['cost_delta']:+.2f} EUR" if isinstance(r.get("cost_delta"), (int, float)) else ""
                print(f"      💡 {C['y']}{r['id']}{C['x']}: {r['title']} {cost} ({r['confidence']}, {r['source']})")
        elif t == "booking_summary":
            sm = ev["summary"]
            print(f"{stamp}🧾 {C['b']}{sm['vehicle_title']}: {sm['total_display']}{C['x']}  "
                  f"mileage={sm.get('mileage')} protection={sm.get('protection')} extras={sm.get('add_ons')}")
            for line in sm.get("lines", []):
                print(f"      {C['dim']}{line['label']}: {line['amount']}{C['x']}")
        elif t == "notification":
            print(f"{stamp}🔔 {C['b']}{ev['title']}{C['x']}" + (" (simulated data)" if ev.get("simulated") else ""))
        elif t == "interrupted":
            print(f"{stamp}✋ {C['r']}interrupted{C['x']}")
            self.done.set()
        elif t == "error":
            print(f"{stamp}❌ {C['r']}{ev['message']}{C['x']}")
        elif t == "state" and self.verbose:
            print(f"{stamp}{C['dim']}state={ev['state']}{C['x']}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", help="ws://host:port/ws to use the server instead of in-process")
    ap.add_argument("--session", help="resume this session id")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    printer = Printer(args.verbose)

    if args.ws:
        import websockets

        conn = await websockets.connect(args.ws)

        async def reader():
            async for raw in conn:
                await printer.handle(json.loads(raw))

        reader_task = asyncio.create_task(reader())

        async def send(msg):
            await conn.send(json.dumps(msg))

        async def close():
            reader_task.cancel()
            await conn.close()
    else:
        sys.path.insert(0, ".")
        from app.config import load_config
        from app.llm import make_llm
        from app.sessions import SessionManager
        from app.store import Store

        cfg = load_config()
        llm = make_llm(cfg)
        mgr = SessionManager(cfg, llm, Store(cfg.store_path))
        session = await mgr.get_or_create(args.session)
        session.subscribe(printer.handle)
        override = f" weather_override={cfg.weather_override}" if cfg.weather_override else ""
        print(f"{C['dim']}llm={cfg.llm_mode} sixt={cfg.mcp_mode} context={cfg.context_mode}{override}{C['x']}")

        async def send(msg):
            await session.handle_message(msg)

        async def close():
            await mgr.close_all()
            if hasattr(llm, "close"):
                await llm.close()

    await send({"type": "hello", "session_id": args.session,
                "client_context": {"locale": "en-DE", "city": "Garching"}})
    print(f"{C['b']}SIXT Journey OS CLI.{C['x']} Say something like: "
          f"{C['c']}I'm going to Italy this weekend with my boyfriend and my dog. I only drive BMW. Find me something comfortable.{C['x']}\n")
    while True:
        try:
            line = (await asyncio.to_thread(input, f"{C['b']}you> {C['x']}")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line == "/quit":
            break
        if line == "/confirm":
            await send({"type": "confirm"})
            await asyncio.sleep(1.2)
        elif line == "/reset":
            await send({"type": "reset"})
        elif line == "/interrupt":
            await send({"type": "interrupt"})
        elif line == "/draft":
            print(json.dumps(printer.last_draft, indent=2, ensure_ascii=False))
        elif line == "/trip":
            print(json.dumps(printer.last_trip, indent=2, ensure_ascii=False))
        elif line == "/recs":
            print(json.dumps(printer.last_recs, indent=2, ensure_ascii=False))
        elif line.startswith(("/accept ", "/decline ")):
            cmd, rid = line.split(" ", 1)
            await send({"type": "accept_recommendation" if cmd == "/accept" else "decline_recommendation",
                        "id": rid.strip()})
            print(f"{C['dim']}({cmd[1:]}: {rid.strip()}){C['x']}")
        elif line.startswith("/advance "):
            await send({"type": "advance", "to": line.split(" ", 1)[1].strip()})
            await asyncio.sleep(1.5)
        elif line.startswith("/partial "):
            await send({"type": "partial", "text": line[9:]})
            print(f"{C['dim']}(partial transcript sent: speculative prefetch only){C['x']}")
        else:
            printer.done.clear()
            await send({"type": "user_text", "text": line})
            try:
                await asyncio.wait_for(printer.done.wait(), timeout=90)
            except asyncio.TimeoutError:
                print(f"{C['r']}timeout waiting for turn_done{C['x']}")
    await close()


if __name__ == "__main__":
    asyncio.run(main())
