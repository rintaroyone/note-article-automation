#!/usr/bin/env python3
"""保存済み小説ファイルから見出し画像用プロンプトを生成し、JSONで保存する。

使い方:
    python scripts/generate_header_prompt.py output/2026-04-15.md
    python scripts/generate_header_prompt.py output/2026-04-15.md --out data/image_prompts/2026-04-15.json
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic

from src.config import get_config
from src.header_image import generate_header_prompt, save_header_prompt, parse_markdown


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        sys.exit(1)

    md_path = Path(sys.argv[1]).resolve()
    if not md_path.exists():
        print(f"エラー: ファイルがありません: {md_path}", file=sys.stderr)
        sys.exit(1)

    out_path: Path | None = None
    for i, arg in enumerate(sys.argv):
        if arg == "--out" and i + 1 < len(sys.argv):
            out_path = Path(sys.argv[i + 1]).resolve()

    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])

    title, body = parse_markdown(md_path)
    if not title or not body:
        print(f"エラー: タイトルか本文が空です: {md_path}", file=sys.stderr)
        sys.exit(1)

    print(f"プロンプト生成中: {md_path.name}（{title}）")
    data = generate_header_prompt(client, config["model"], title, body)

    if out_path is None:
        out_path = config["data_dir"] / "image_prompts" / f"{md_path.stem}.json"

    save_header_prompt(data, out_path, source_md=md_path)
    print(f"保存: {out_path}")
    print(f"  モチーフ: {', '.join(data['motifs'])}")
    print(f"  色調: {', '.join(data['palette'])}")


if __name__ == "__main__":
    main()
