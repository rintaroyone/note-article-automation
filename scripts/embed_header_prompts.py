#!/usr/bin/env python3
"""指定日付範囲の output/*.md について見出し画像プロンプトを生成する。

使い方:
    python scripts/embed_header_prompts.py --start 2026-06-06 --end 2026-06-19

サイドカー JSON を data/image_prompts/{date}.json に保存する（本文 .md は変更しない）。
note 下書きへは本文だけが送られるため、メタ情報を .md に埋め込まない方が安全。
画像生成自体は行わず、プロンプト（en）と日本語ノートを残すのみ。
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic

from src.config import get_config
from src.header_image import generate_header_prompt, parse_markdown, save_header_prompt


def main() -> int:
    start = None
    end = None
    for i, arg in enumerate(sys.argv):
        if arg == "--start" and i + 1 < len(sys.argv):
            start = date.fromisoformat(sys.argv[i + 1])
        elif arg.startswith("--start="):
            start = date.fromisoformat(arg.split("=", 1)[1])
        elif arg == "--end" and i + 1 < len(sys.argv):
            end = date.fromisoformat(sys.argv[i + 1])
        elif arg.startswith("--end="):
            end = date.fromisoformat(arg.split("=", 1)[1])

    if not start or not end:
        print(__doc__, file=sys.stderr)
        return 1

    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    output_dir: Path = config["output_dir"]
    image_dir: Path = config["data_dir"] / "image_prompts"
    image_dir.mkdir(parents=True, exist_ok=True)

    dates: list[date] = []
    d = start
    while d <= end:
        dates.append(d)
        d += timedelta(days=1)

    results: list[dict] = []
    for d in dates:
        md_path = output_dir / f"{d.isoformat()}.md"
        if not md_path.exists():
            print(f"⚠ {d}: ファイルなし、スキップ")
            results.append({"date": d.isoformat(), "status": "missing"})
            continue

        json_path = image_dir / f"{d.isoformat()}.json"
        if json_path.exists():
            print(f"✓ {d}: 既存 JSON あり、スキップ")
            results.append({"date": d.isoformat(), "status": "skipped"})
            continue

        title, body = parse_markdown(md_path)
        if not title or not body:
            print(f"⚠ {d}: タイトル/本文が空、スキップ")
            results.append({"date": d.isoformat(), "status": "invalid"})
            continue

        print(f"  生成中: {d} 「{title}」")
        try:
            data = generate_header_prompt(client, config["model"], title, body)
        except Exception as e:
            print(f"  ✗ プロンプト生成失敗: {e}")
            results.append({"date": d.isoformat(), "status": "failed", "error": str(e)})
            continue

        save_header_prompt(data, json_path, source_md=md_path)
        motifs = ", ".join(data.get("motifs", [])[:5])
        print(f"  ✓ {d}: モチーフ={motifs}")
        results.append(
            {
                "date": d.isoformat(),
                "status": "generated",
                "motifs": data.get("motifs", []),
                "json_path": str(json_path),
            }
        )

    ok = sum(1 for r in results if r["status"] == "generated")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    failed = sum(1 for r in results if r["status"] in ("failed", "missing", "invalid"))
    print()
    print(f"完了: generated={ok} skipped={skipped} failed={failed} / total={len(results)}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
