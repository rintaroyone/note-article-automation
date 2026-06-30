#!/usr/bin/env python3
"""初稿を推敲し、文体チェックを行う。

使い方:
    python scripts/revise_story.py
    python scripts/revise_story.py --file data/drafts/2026-04-05_draft.md

入力:
    data/drafts/YYYY-MM-DD_draft.md（--file 未指定時は当日分）

出力:
    data/drafts/YYYY-MM-DD_revised.md  — 推敲済み原稿
    チェック結果を標準出力に表示
"""

import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic
from src.config import get_config
from src.fiction_editor import edit_fiction
from src.checker import check_fiction


def get_draft_path() -> Path:
    if "--file" in sys.argv:
        idx = sys.argv.index("--file")
        return Path(sys.argv[idx + 1])

    config = get_config()
    today = date.today().isoformat()
    return config["data_dir"] / "drafts" / f"{today}_draft.md"


def extract_body(text: str) -> str:
    """メタ情報コメントとタイトル行を除いた本文を取り出す。"""
    lines = text.splitlines()
    body_lines = []
    past_header = False
    for line in lines:
        # HTMLコメントをスキップ
        if line.strip().startswith("<!--"):
            continue
        # タイトル行（# で始まる最初の行）をスキップ
        if not past_header and line.startswith("# "):
            past_header = True
            continue
        if past_header or line.strip():
            past_header = True
            body_lines.append(line)
    return "\n".join(body_lines).strip()


def extract_meta(text: str) -> dict:
    """メタ情報コメントを抽出する。"""
    meta = {}
    for match in re.finditer(r"<!--\s*(\w+):\s*(.+?)\s*-->", text):
        meta[match.group(1)] = match.group(2)
    return meta


def extract_title(text: str) -> str:
    """タイトル行を抽出する。"""
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return "無題"


def main() -> Path:
    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    model = config["model"]

    draft_path = get_draft_path()
    if not draft_path.exists():
        print(f"エラー: {draft_path} が見つかりません", file=sys.stderr)
        sys.exit(1)

    raw = draft_path.read_text(encoding="utf-8")
    meta = extract_meta(raw)
    title = extract_title(raw)
    body = extract_body(raw)

    # 推敲
    print("推敲中...")
    revised_body = edit_fiction(client, model, body)

    # チェック
    print("文体・文字数チェック中...")
    warnings = check_fiction(revised_body, config["fiction_min_chars"], config["fiction_max_chars"])

    if warnings:
        print("\n⚠ チェック結果:")
        for w in warnings:
            print(f"  - {w}")
    else:
        print("\n✓ チェック問題なし")

    # 推敲済みファイル保存
    today = date.today().isoformat()
    revised_path = draft_path.parent / f"{today}_revised.md"

    meta_lines = []
    for key, val in meta.items():
        meta_lines.append(f"<!-- {key}: {val} -->")
    meta_lines.append(f"<!-- status: revised -->")
    meta_lines.append("")

    revised_content = "\n".join(meta_lines) + f"# {title}\n\n{revised_body}"
    revised_path.write_text(revised_content, encoding="utf-8")

    char_count = len(revised_body.replace("\n", "").replace(" ", "").replace("　", ""))
    print(f"\n本文文字数: 約{char_count}字")
    print(f"推敲済み保存先: {revised_path}")

    return revised_path


if __name__ == "__main__":
    main()
