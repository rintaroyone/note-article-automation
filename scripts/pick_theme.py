#!/usr/bin/env python3
"""テーマ候補から1つを選ぶ。

使い方:
    python scripts/pick_theme.py                    # 対話モード
    python scripts/pick_theme.py --auto             # 自動で1番目を選択
    python scripts/pick_theme.py --index 3          # 3番目を選択

入力:
    data/themes/YYYY-MM-DD.json  — 当日のテーマ候補

出力:
    選択されたテーマ文字列を標準出力に表示
    data/themes/YYYY-MM-DD.json に selected フィールドを追記
"""

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_config


def load_today_themes() -> tuple[Path, dict]:
    config = get_config()
    today = date.today().isoformat()
    path = config["data_dir"] / "themes" / f"{today}.json"
    if not path.exists():
        print(f"エラー: {path} が見つかりません。先に generate_theme_candidates.py を実行してください", file=sys.stderr)
        sys.exit(1)
    return path, json.loads(path.read_text(encoding="utf-8"))


def main() -> str:
    path, data = load_today_themes()
    themes = data["themes"]

    # 選択方法の決定
    if "--auto" in sys.argv:
        choice = 1
    elif "--index" in sys.argv:
        idx = sys.argv.index("--index")
        choice = int(sys.argv[idx + 1])
    else:
        print("\nテ���マ候補:")
        for i, theme in enumerate(themes, 1):
            print(f"  {i}. {theme}")
        choice = int(input("\nどのテーマで書きますか？ (1-{}): ".format(len(themes))))

    if choice < 1 or choice > len(themes):
        print(f"エラー: 1〜{len(themes)} の範囲で選んでください", file=sys.stderr)
        sys.exit(1)

    selected = themes[choice - 1]

    # 選択結果をファイルに記録
    data["selected_index"] = choice
    data["selected_theme"] = selected
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n選択: {selected}")
    return selected


if __name__ == "__main__":
    main()
