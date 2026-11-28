#!/usr/bin/env python3
"""Terminal client.

  python cli.py                         # in-process, uses .env (mock LLM + mock MCP by default)
  python cli.py --ws ws://localhost:8000/ws   # talk to the running server (same protocol iOS will use)

Commands:  /confirm  /reset  /draft  /partial <text>  /interrupt  /quit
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

    async def handle(self, ev: dict):
        t, ms = ev.get("type"), ev.get("t_ms")
        stamp = f"{C['dim']}[{ms:>5}ms]{C['x']} " if ms is not None else ""
        if t == "speech":
            tag = "💬" if ev["kind"] == "filler" else "🔊"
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
            print(f"{stamp}✅ {C['g']}CONFIRMED {ev['confirmation_number']}{C['x']}")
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
        from app.factory import make_mcp
        from app.llm import make_llm
        from app.orchestrator import VoiceSession

        cfg = load_config()
        llm = make_llm(cfg)
        session = VoiceSession(llm, await make_mcp(cfg), printer.handle, cfg)
        print(f"{C['dim']}llm={cfg.llm_mode} mcp={cfg.mcp_mode}{C['x']}")

        async def send(msg):
            await session.handle_message(msg)

        async def close():
            await session.close()
            if hasattr(llm, "close"):
                await llm.close()

    await send({"type": "hello", "client_context": {"locale": "en-DE", "city": "Garching"}})
    print(f"{C['b']}Sixt voice CLI.{C['x']} Say something like: "
          f"{C['c']}I need an SUV from Munich Airport to Salzburg this Friday for a ski weekend{C['x']}\n")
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
