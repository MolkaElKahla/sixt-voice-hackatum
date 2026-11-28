"""Credentialed, reproducible EN/DE/FR cloud-TTS comparison.

Run from the backend directory:
    python scripts/tts_provider_bench.py

No credential is ever printed. Set only the provider variables you want to
measure; unconfigured providers are reported explicitly instead of simulated.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.tts_providers import measure_all, providers_from_env


SAMPLES = {
    "en": "Your BMW is available in Munich. The total is 82 euros and 81 cents, payable at pickup.",
    "de": "Ihr BMW ist in München verfügbar. Der Gesamtpreis beträgt 82 Euro und 81 Cent, zahlbar bei der Abholung.",
    "fr": "Votre BMW est disponible à Munich. Le total est de 82 euros et 81 centimes, à payer à la prise en charge.",
}


def row(value):
    return asdict(value) if is_dataclass(value) else value


def markdown(rows: list[dict]) -> str:
    lines = ["# Cloud TTS probe", "", "| Provider | Language | TTFB ms | Total ms | Audio bytes | Status |", "|---|---:|---:|---:|---:|---|"]
    for item in rows:
        lines.append("| {provider} | {language} | {ttfb} | {total} | {bytes_} | {status} |".format(
            provider=item["provider"], language=item["language"], ttfb=item.get("ttfb_ms", "—"),
            total=item.get("total_ms", "—"), bytes_=item.get("bytes_received", "—"),
            status=item.get("status", "ok"),
        ))
    lines += ["", "Naturalness and pronunciation are intentionally scored by a blinded human listening panel; "
              "latency and returned bytes above are captured automatically."]
    return "\n".join(lines) + "\n"


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", action="append", choices=["openai", "elevenlabs", "azure"],
                        help="Repeat to test a subset")
    parser.add_argument("--output-dir", default="bench_results")
    args = parser.parse_args()
    providers = providers_from_env()
    if args.provider:
        providers = [provider for provider in providers if provider.name in args.provider]
    raw = await measure_all(SAMPLES, providers)
    rows = [row(item) for item in raw]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"tts_provider_probe_{stamp}.json"
    md_path = output_dir / f"tts_provider_probe_{stamp}.md"
    json_path.write_text(json.dumps({"samples": SAMPLES, "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(markdown(rows), encoding="utf-8")
    print(markdown(rows))
    print(f"Wrote {json_path} and {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
