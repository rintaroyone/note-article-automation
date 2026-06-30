#!/usr/bin/env python3
"""選択されたテーマから短編小説の初稿を生成する。

使い方:
    python scripts/generate_story.py
    python scripts/generate_story.py --theme "テーマ文字列"
    python scripts/generate_story.py --wordplay   # 「言葉のあや」を必ず1つ忍ばせる

入力:
    data/themes/YYYY-MM-DD.json の selected_theme（--theme 未指定時）

出力:
    data/drafts/YYYY-MM-DD_draft.md  — 初稿（タイトル候補 + 本文）
    標準出力にも表示

備考:
    --wordplay 未指定時も、WORDPLAY_PROB（既定0.2）の確率で言葉遊びが入る。
"""

import json
import os
import random
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic
from src.config import get_config
from src.fiction_writer import write_fiction
from src.title_generator import generate_titles


def get_theme() -> str:
    """テーマを取得する。--theme 引数があればそれを、なければ当日ファイルから読む。"""
    if "--theme" in sys.argv:
        idx = sys.argv.index("--theme")
        return sys.argv[idx + 1]

    config = get_config()
    today = date.today().isoformat()
    themes_path = config["data_dir"] / "themes" / f"{today}.json"
    if not themes_path.exists():
        print("エラー: テーマが未選択です。pick_theme.py を先に実行してください", file=sys.stderr)
        sys.exit(1)

    data = json.loads(themes_path.read_text(encoding="utf-8"))
    if "selected_theme" not in data:
        print("エラー: テーマが未選択です。pick_theme.py を先に実行してください", file=sys.stderr)
        sys.exit(1)

    return data["selected_theme"]


def main() -> Path:
    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    model = config["model"]
    theme = get_theme()

    print(f"テーマ: {theme}")

    # 「言葉のあや」を入れるか決める（--wordplay で強制、未指定でも WORDPLAY_PROB で発火）
    wordplay = "--wordplay" in sys.argv or random.random() < float(
        os.getenv("WORDPLAY_PROB", "0.2")
    )
    if wordplay:
        print("言葉のあや: この回は言葉遊びを自然に1つ忍ばせます")

    # 本文生成
    print("小説を執筆中...")
    body = write_fiction(client, model, {"theme": theme, "wordplay": wordplay})

    # タイトル候補生成
    print("タイトル候補を生成中...")
    titles = generate_titles(client, model, body)

    # 初稿保存（タイトル候補をメタ情報として先頭に付ける）
    today = date.today().isoformat()
    drafts_dir = config["data_dir"] / "drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_dir / f"{today}_draft.md"

    # メタ情報コメント + 本文
    meta_lines = [
        f"<!-- theme: {theme} -->",
        f"<!-- titles: {' / '.join(titles)} -->",
        f"<!-- date: {today} -->",
        "",
    ]
    # 自動モードでは1番目のタイトルを使用
    selected_title = titles[0] if titles else "無題"
    draft_content = "\n".join(meta_lines) + f"# {selected_title}\n\n{body}"

    draft_path.write_text(draft_content, encoding="utf-8")

    # タイトル候補もテーマファイルに追記
    themes_path = config["data_dir"] / "themes" / f"{today}.json"
    if themes_path.exists():
        themes_data = json.loads(themes_path.read_text(encoding="utf-8"))
        themes_data["title_candidates"] = titles
        themes_data["selected_title"] = selected_title
        themes_path.write_text(json.dumps(themes_data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nタイ���ル候補:")
    for i, t in enumerate(titles, 1):
        print(f"  {i}. {t}")
    print(f"\n初稿保存先: {draft_path}")

    return draft_path


if __name__ == "__main__":
    main()
