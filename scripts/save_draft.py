#!/usr/bin/env python3
"""推敲済み原稿を最終出力として保存し、履歴を記録する。

使い方:
    python scripts/save_draft.py
    python scripts/save_draft.py --file data/drafts/2026-04-05_revised.md

入力:
    data/drafts/YYYY-MM-DD_revised.md（--file 未指定時は当日分）

出力:
    output/YYYY-MM-DD.md         — 最終Markdown（noteに貼れる形式）
    data/history/YYYY-MM-DD.json — メタ情報（テーマ、タイトル、文字数、ステータス等）
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_config
from src.theme_picker import add_to_history


def get_revised_path() -> Path:
    if "--file" in sys.argv:
        idx = sys.argv.index("--file")
        return Path(sys.argv[idx + 1])

    config = get_config()
    today = date.today().isoformat()
    return config["data_dir"] / "drafts" / f"{today}_revised.md"


def extract_meta(text: str) -> dict:
    meta = {}
    for match in re.finditer(r"<!--\s*(\w+):\s*(.+?)\s*-->", text):
        meta[match.group(1)] = match.group(2)
    return meta


def extract_clean_content(text: str) -> str:
    """メタ情報コメントを除いた本文（タイトル含む）を返す。"""
    lines = []
    for line in text.splitlines():
        if line.strip().startswith("<!--"):
            continue
        lines.append(line)
    # 先頭の空行を除去
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines)


def main() -> Path:
    config = get_config()
    today = date.today().isoformat()

    revised_path = get_revised_path()
    if not revised_path.exists():
        print(f"エラー: {revised_path} が見つかりません", file=sys.stderr)
        sys.exit(1)

    raw = revised_path.read_text(encoding="utf-8")
    meta = extract_meta(raw)
    clean = extract_clean_content(raw)

    # タイトルを抽出
    title = "無題"
    for line in clean.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break

    # 本文のみの文字数
    body_only = re.sub(r"^# .+\n*", "", clean, count=1).strip()
    char_count = len(body_only.replace("\n", "").replace(" ", "").replace("　", ""))

    # 最終出力保存
    output_dir = config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{today}.md"
    output_path.write_text(clean, encoding="utf-8")

    # 履歴保存
    history_dir = config["data_dir"] / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    history_path = history_dir / f"{today}.json"

    history_data = {
        "date": today,
        "title": title,
        "theme": meta.get("theme", ""),
        "char_count": char_count,
        "status": "saved",
        "output_path": str(output_path),
        "draft_path": str(revised_path),
    }
    history_path.write_text(
        json.dumps(history_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # テーマ履歴に追加（重複チェック用）
    if meta.get("theme"):
        add_to_history(config["data_dir"], meta["theme"])

    print(f"\n最終出力: {output_path}")
    print(f"履歴: {history_path}")
    print(f"タイトル: {title}")
    print(f"文字数: 約{char_count}字")

    return output_path


if __name__ == "__main__":
    main()
