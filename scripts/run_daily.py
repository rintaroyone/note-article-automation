#!/usr/bin/env python3
"""毎朝の小説生成パイプラインを一括実行する。

使い方:
    python scripts/run_daily.py              # 対話モード
    python scripts/run_daily.py --auto       # 全自動（テーマ・タイトル自動選択）
    python scripts/run_daily.py --auto --publish        # 全自動 + note下書き保存
    python scripts/run_daily.py --auto --publish --dry-run  # 全自動 + note確認のみ

実行順序:
    1. テーマ候補生成
    2. テーマ選定
    3. 小説初稿生成
    4. 推敲
    5. Markdown保存
    6. 見出し画像プロンプト生成
    7. 見出し画像生成（OPENAI_API_KEY 設定時のみ）
    8. note下書き保存（--publish 指定時のみ）
    9. 実行履歴保存

オプション:
    --no-image    見出し画像ステップを丸ごとスキップ
"""

import json
import os
import random
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic
from src.config import get_config
from src.theme_picker import generate_themes, add_to_history
from src.fiction_writer import write_fiction
from src.title_generator import generate_titles
from src.fiction_editor import edit_fiction
from src.checker import check_fiction
from src.header_image import (
    generate_header_prompt,
    save_header_prompt,
    generate_header_image,
)


def run(auto: bool = False, publish: bool = False, dry_run: bool = False, skip_image: bool = False):
    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    model = config["model"]
    today = date.today().isoformat()

    print(f"\n{'='*50}")
    print(f"  Note Fiction Bot — {today}")
    print(f"{'='*50}\n")

    start_time = time.time()

    # ── 1. テーマ候補生成 ──
    print("[1/6] テーマ候補を生成中...")
    themes_meta = generate_themes(client, model, return_meta=True)
    if not themes_meta:
        print("エラー: テーマの生成に失敗しました", file=sys.stderr)
        sys.exit(1)

    themes = [t["theme"] for t in themes_meta]
    for i, t in enumerate(themes_meta, 1):
        tags = " / ".join(
            f"{k}={t[k]}" for k in ("theme_type", "character", "setting") if t.get(k)
        )
        print(f"  {i}. {t['theme']}" + (f"   [{tags}]" if tags else ""))

    # テーマ候補を保存（旧互換のためthemesは文字列配列も残す）
    themes_dir = config["data_dir"] / "themes"
    themes_dir.mkdir(parents=True, exist_ok=True)
    themes_data = {"date": today, "themes": themes, "themes_meta": themes_meta}
    (themes_dir / f"{today}.json").write_text(
        json.dumps(themes_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ── 2. テーマ選定 ──
    if auto:
        choice = 1
        print(f"\n[2/6] 自動選択: テーマ {choice}")
    else:
        choice = int(input(f"\n[2/6] どのテーマで書きますか？ (1-{len(themes)}): "))
        if choice < 1 or choice > len(themes):
            print("エラー: 範囲外の選択です", file=sys.stderr)
            sys.exit(1)

    selected_meta = themes_meta[choice - 1]
    selected_theme = selected_meta["theme"]
    print(f"  → {selected_theme}")

    # 「言葉のあや」を、たまに（週1〜2本相当 ≒ 約2割の確率で）自然に忍ばせる。
    # WORDPLAY_PROB=0 で無効化、=1 で必ず有効にできる。
    wordplay_prob = float(os.getenv("WORDPLAY_PROB", "0.2"))
    if random.random() < wordplay_prob:
        selected_meta["wordplay"] = True
        print("  言葉のあや: この回は言葉遊びを自然に1つ忍ばせます")

    themes_data["selected_index"] = choice
    themes_data["selected_theme"] = selected_theme
    themes_data["selected_theme_meta"] = selected_meta

    # ── 3. 小説初稿生成 ──
    print("\n[3/6] 小説を執筆中...")
    draft_body = write_fiction(client, model, selected_meta)

    # タイトル候補
    print("  タイトル候補を生成中...")
    titles = generate_titles(client, model, draft_body)
    for i, t in enumerate(titles, 1):
        print(f"    {i}. {t}")

    if auto:
        selected_title = titles[0] if titles else "無題"
        print(f"  → 自動選択: {selected_title}")
    else:
        title_choice = int(input(f"  どのタイトルにしますか？ (1-{len(titles)}): "))
        selected_title = titles[title_choice - 1]

    themes_data["title_candidates"] = titles
    themes_data["selected_title"] = selected_title
    (themes_dir / f"{today}.json").write_text(
        json.dumps(themes_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 初稿保存
    drafts_dir = config["data_dir"] / "drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_dir / f"{today}_draft.md"
    draft_meta = [
        f"<!-- theme: {selected_theme} -->",
        f"<!-- titles: {' / '.join(titles)} -->",
        f"<!-- date: {today} -->",
        "",
    ]
    draft_path.write_text(
        "\n".join(draft_meta) + f"# {selected_title}\n\n{draft_body}",
        encoding="utf-8",
    )

    # ── 4. 推敲 ──
    print("\n[4/6] 推敲中...")
    revised_body = edit_fiction(client, model, draft_body)

    # チェック
    warnings = check_fiction(revised_body, config["fiction_min_chars"], config["fiction_max_chars"])
    if warnings:
        print("  ⚠ チェック結果:")
        for w in warnings:
            print(f"    - {w}")
    else:
        print("  ✓ チェック問題なし")

    # 推敲済み保存
    revised_path = drafts_dir / f"{today}_revised.md"
    revised_meta = draft_meta + ["<!-- status: revised -->", ""]
    revised_path.write_text(
        "\n".join(revised_meta) + f"# {selected_title}\n\n{revised_body}",
        encoding="utf-8",
    )

    # ── 5. 最終保存 ──
    print("\n[5/9] 最終出力を保存中...")
    output_dir = config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{today}.md"
    final_content = f"# {selected_title}\n\n{revised_body}"
    output_path.write_text(final_content, encoding="utf-8")

    # テーマ履歴に追加（メタ情報込みで保存し、偏り回避に使えるようにする）
    add_to_history(config["data_dir"], selected_meta)

    char_count = len(revised_body.replace("\n", "").replace(" ", "").replace("　", ""))
    print(f"  保存先: {output_path}")
    print(f"  文字数: 約{char_count}字")

    # ── 6. 見出し画像プロンプト生成 & 7. 画像生成 ──
    image_prompt_path: Path | None = None
    image_path: Path | None = None
    image_prompt_data: dict | None = None
    if skip_image:
        print("\n[6-7/9] 見出し画像: スキップ（--no-image）")
    else:
        print("\n[6/9] 見出し画像プロンプトを生成中...")
        try:
            image_prompt_data = generate_header_prompt(
                client, model, selected_title, revised_body
            )
            image_prompt_path = (
                config["data_dir"] / "image_prompts" / f"{today}.json"
            )
            save_header_prompt(
                image_prompt_data, image_prompt_path, source_md=output_path
            )
            print(f"  保存: {image_prompt_path}")
            print(f"  モチーフ: {', '.join(image_prompt_data['motifs'])}")
        except Exception as e:
            print(f"  ⚠ プロンプト生成失敗: {e}")

        print("\n[7/9] 見出し画像を生成中...")
        if image_prompt_data is None:
            print("  スキップ: プロンプトがありません")
        else:
            try:
                image_path = config["output_dir"] / "images" / f"{today}.png"
                generate_header_image(
                    image_prompt_data["prompt_en"],
                    image_path,
                    size=config["image_size"],
                    model=config["image_model"],
                )
                print(f"  保存: {image_path}")
            except RuntimeError as e:
                print(f"  ⚠ スキップ: {e}")
                image_path = None
            except Exception as e:
                print(f"  ⚠ 画像生成失敗: {e}")
                image_path = None

    # ── 8. note 下書き保存 ──
    if publish:
        print("\n[8/9] note に下書き保存中...")
        if dry_run:
            print(f"  [dry-run] タイトル: {selected_title}")
            print(f"  [dry-run] 本文文字数: 約{char_count}字")
            print(f"  [dry-run] ブラウザは起動しません")
        else:
            # publish_to_note のロジックを呼ぶ
            try:
                from scripts.publish_to_note import publish as do_publish, parse_markdown
                do_publish(selected_title, revised_body)
            except ImportError:
                print("  ⚠ playwright が未インストールです。スキップします")
                print("    pip install playwright && playwright install chromium")
    else:
        print("\n[8/9] note 下書き保存: スキップ（--publish で有効化）")

    # ── 9. 実行履歴保存 ──
    elapsed = round(time.time() - start_time, 1)
    history_dir = config["data_dir"] / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    history_path = history_dir / f"{today}.json"

    history_record = {
        "date": today,
        "title": selected_title,
        "theme": selected_theme,
        "theme_candidates": themes,
        "title_candidates": titles,
        "char_count": char_count,
        "warnings": warnings,
        "status": "published_draft" if (publish and not dry_run) else "saved",
        "output_path": str(output_path),
        "draft_path": str(draft_path),
        "revised_path": str(revised_path),
        "image_prompt_path": str(image_prompt_path) if image_prompt_path else None,
        "image_path": str(image_path) if image_path else None,
        "elapsed_seconds": elapsed,
        "auto_mode": auto,
    }
    history_path.write_text(
        json.dumps(history_record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # ── 完了 ──
    print(f"\n{'='*50}")
    print(f"  完了: {selected_title}")
    print(f"  テーマ: {selected_theme}")
    print(f"  文字数: 約{char_count}字")
    print(f"  所要時間: {elapsed}秒")
    print(f"  出力: {output_path}")
    print(f"{'='*50}\n")


def main():
    auto = "--auto" in sys.argv
    publish = "--publish" in sys.argv
    dry_run = "--dry-run" in sys.argv
    skip_image = "--no-image" in sys.argv
    run(auto=auto, publish=publish, dry_run=dry_run, skip_image=skip_image)


if __name__ == "__main__":
    main()
