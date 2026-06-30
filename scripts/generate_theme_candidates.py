#!/usr/bin/env python3
"""テーマ���補を生成し、data/themes/YYYY-MM-DD.json に保存する。

使い方:
    python scripts/generate_theme_candidates.py

出力:
    data/themes/YYYY-MM-DD.json  — テーマ候補のリスト
    標準出力にも候補を表示する
"""

import json
import sys
from datetime import date
from pathlib import Path

# プロジェクトルートをパスに追加
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic
from src.config import get_config
from src.theme_picker import generate_themes


def main() -> Path:
    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])

    themes = generate_themes(client, config["model"])
    if not themes:
        print("エラー: テーマの生成に失敗しました", file=sys.stderr)
        sys.exit(1)

    # 保存
    today = date.today().isoformat()
    themes_dir = config["data_dir"] / "themes"
    themes_dir.mkdir(parents=True, exist_ok=True)
    output_path = themes_dir / f"{today}.json"
    output_path.write_text(
        json.dumps({"date": today, "themes": themes}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 表示
    print(f"\nテーマ候補 ({today}):")
    for i, theme in enumerate(themes, 1):
        print(f"  {i}. {theme}")
    print(f"\n保存先: {output_path}")

    return output_path


if __name__ == "__main__":
    main()
