"""Score saved transcripts (bench_results/conversations/<run>/transcripts.json) with the personality rubric.

    python scripts/judge_transcripts.py bench_results/conversations/<run> --judge claude-opus-5.5,azure/gpt-6.2-sol

Lets an older run be compared with a newer one under the SAME rubric and judges (fallback models are off, so a judge
that errors is reported, never silently replaced).
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("voice_regression", ROOT / "scripts" / "voice_regression.py")
vr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vr)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--judge", required=True)
    ap.add_argument("--only", default="", help="comma-separated conversation-name prefixes, e.g. G,H,I")
    a = ap.parse_args()
    data = json.loads((a.run / "transcripts.json").read_text(encoding="utf-8"))
    cfg = dataclasses.replace(vr.load_config(), llm_fallback_models=[])
    llm = vr.make_llm(cfg)
    judges = [j.strip() for j in a.judge.split(",") if j.strip()]
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    scores, out = [], {}
    try:
        for entry in data["transcripts"]:
            if only and not any(entry["conv"].startswith(p) for p in only):
                continue
            per = {j: await vr.judge_transcript(llm, j, entry) for j in judges}
            vals = [v.get("overall") for v in per.values() if isinstance(v.get("overall"), (int, float))]
            mean = round(sum(vals) / len(vals), 2) if vals else None
            out[entry["conv"]] = {"judges": per, "overall": mean}
            if mean is not None:
                scores.append(mean)
            print(f"  {entry['conv']:44s} {mean}  " + ", ".join(f"{k}={v.get('overall')}" for k, v in per.items()))
    finally:
        await llm.close()
    if scores:
        print(f"mean overall: {sum(scores) / len(scores):.2f} / 5 over {len(scores)} conversations")
    (a.run / "rejudged.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
