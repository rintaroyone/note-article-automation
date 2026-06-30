#!/usr/bin/env python3
"""画像プロンプトJSONから見出し画像（横長PNG）を生成して保存する。

使い方:
    python scripts/generate_header_image.py data/image_prompts/2026-04-15.json
    python scripts/generate_header_image.py data/image_prompts/2026-04-15.json --out output/images/2026-04-15.png
    python scripts/generate_header_image.py output/2026-04-15.md     # 直接 mdから（プロンプトも作る）
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic

from src.config import get_config
from src.header_image import (
    generate_header_prompt,
    save_header_prompt,
    generate_header_image,
    parse_markdown,
)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        sys.exit(1)

    input_path = Path(sys.argv[1]).resolve()
    if not input_path.exists():
        print(f"エラー: ファイルがありません: {input_path}", file=sys.stderr)
        sys.exit(1)

    out_path: Path | None = None
    for i, arg in enumerate(sys.argv):
        if arg == "--out" and i + 1 < len(sys.argv):
            out_path = Path(sys.argv[i + 1]).resolve()

    config = get_config()

    if input_path.suffix == ".md":
        client = anthropic.Anthropic(api_key=config["api_key"])
        title, body = parse_markdown(input_path)
        print(f"プロンプト生成中: {input_path.name}（{title}）")
        prompt_data = generate_header_prompt(client, config["model"], title, body)
        prompt_json_path = config["data_dir"] / "image_prompts" / f"{input_path.stem}.json"
        save_header_prompt(prompt_data, prompt_json_path, source_md=input_path)
        print(f"プロンプト保存: {prompt_json_path}")
        stem = input_path.stem
    else:
        prompt_data = json.loads(input_path.read_text(encoding="utf-8"))
        stem = input_path.stem

    if out_path is None:
        out_path = config["output_dir"] / "images" / f"{stem}.png"

    size = config["image_size"]
    image_model = config["image_model"]
    prompt_text = prompt_data["prompt_en"]

    print(f"画像生成中: {image_model} / {size}")
    generate_header_image(prompt_text, out_path, size=size, model=image_model)
    print(f"保存: {out_path}")


if __name__ == "__main__":
    main()
