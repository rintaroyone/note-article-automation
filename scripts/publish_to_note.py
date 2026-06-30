#!/usr/bin/env python3
"""Playwright を使って note の新規記事画面に下書きを保存する。

使い方:
    python scripts/publish_to_note.py
    python scripts/publish_to_note.py --file output/2026-04-05.md
    python scripts/publish_to_note.py --dry-run   # ブラウザを開かず確認のみ

前提:
    - Playwright がインストール済み (pip install playwright && playwright install chromium)
    - note にブラウザでログイン済みのセッションがあること
    - セッション情報は data/note_session/ に保存・復元する

注意:
    - note の UI は変更される可能性がある。セレクタが合わない場合はコメントを参考に修正する
    - 公開は行わない。下書き保存のみ
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_config

# note の URL（2026-06 時点。エディタは editor.note.com に移行済み）
NOTE_NEW_ARTICLE_URL = "https://editor.note.com/new"

# セッション保存先
SESSION_DIR = Path(__file__).resolve().parent.parent / "data" / "note_session"
SESSION_FILE = SESSION_DIR / "session.json"


def get_output_path() -> Path:
    if "--file" in sys.argv:
        idx = sys.argv.index("--file")
        return Path(sys.argv[idx + 1])

    config = get_config()
    today = date.today().isoformat()
    return config["output_dir"] / f"{today}.md"


def parse_markdown(text: str) -> tuple[str, str]:
    """Markdownからタイトルと本文を分離する。"""
    title = ""
    body_lines = []
    for line in text.splitlines():
        if not title and line.startswith("# "):
            title = line[2:].strip()
        else:
            body_lines.append(line)
    body = "\n".join(body_lines).strip()
    return title, body


def dry_run(title: str, body: str) -> None:
    """ブラウザを開かず、投入予定の内容を確認する。"""
    char_count = len(body.replace("\n", "").replace(" ", "").replace("　", ""))
    print("\n=== dry-run: note に投入予定の内容 ===")
    print(f"タイトル: {title}")
    print(f"本文文字数: 約{char_count}字")
    print(f"本文冒頭: {body[:100]}...")
    print("=== dry-run 完了（ブラウザは起動しません） ===\n")


def publish(title: str, body: str) -> None:
    """Playwright で note の新規記事画面に入力し、下書き保存する。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("エラー: playwright がインストールされていません", file=sys.stderr)
        print("  pip install playwright && playwright install chromium", file=sys.stderr)
        sys.exit(1)

    SESSION_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        # セッション情報があればそれを使ってブラウザを起動
        # なければ新規コンテキストを作成（初回はログインが必要）
        if SESSION_FILE.exists():
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(SESSION_DIR / "browser_data"),
                headless=False,
                slow_mo=500,
            )
            print("保存済みセッションを使用")
        else:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(SESSION_DIR / "browser_data"),
                headless=False,
                slow_mo=500,
            )
            print("新規セッション: note にログインしてください")

        page = context.pages[0] if context.pages else context.new_page()

        # note の新規記事画面を開く
        print(f"note の新規記事画面を開いています...")
        page.goto(NOTE_NEW_ARTICLE_URL, wait_until="networkidle")

        # ログイン状態の確認
        # note はログインしていない場合、ログインページにリダイレクトされる
        if "login" in page.url:
            print("\nnote にログインしていません。")
            print("ブラウザでログインしてから Enter を押してください...")
            input("(ログイン完了後に Enter): ")
            page.goto(NOTE_NEW_ARTICLE_URL, wait_until="networkidle")

        # タイトル入力
        # note の記事エディタのタイトル入力欄
        # ※ UI変更時はここのセレクタを修正する
        print("タイトルを入力中...")
        title_selector = 'textarea[placeholder="記事タイトル"], textarea[placeholder*="タイトル"], [data-placeholder*="タイトル"]'
        try:
            page.wait_for_selector(title_selector, timeout=10000)
            page.fill(title_selector, title)
        except Exception:
            # セレクタが合わない場合のフォールバック
            # note のエディタは変更が多いため、手動確認用にスクショを残す
            print("⚠ タイトル入力欄が見つかりません。セレクタの確認が必要です")
            page.screenshot(path=str(SESSION_DIR / "error_title.png"))

        # 本文入力
        # note の記事エディタの本文入力欄
        # ※ UI変更時はここのセレクタを修正する
        print("本文を入力中...")
        body_selector = '.ProseMirror[contenteditable="true"], [contenteditable="true"]'
        try:
            page.wait_for_selector(body_selector, timeout=10000)
            editor = page.locator(body_selector).first

            # 本文を段落ごとに入力（改行を反映するため）
            paragraphs = body.split("\n\n")
            for i, para in enumerate(paragraphs):
                if i > 0:
                    editor.press("Enter")
                    editor.press("Enter")
                # 段落内の改行
                lines = para.split("\n")
                for j, line in enumerate(lines):
                    if j > 0:
                        editor.press("Shift+Enter")
                    editor.type(line, delay=10)

        except Exception:
            print("⚠ 本文入力欄が見つかりません。セレクタの確認が必要です")
            page.screenshot(path=str(SESSION_DIR / "error_body.png"))

        # 下書き保存
        # note では入力内容が自動保存される場合があるが、
        # 明示的に下書き保存ボタンを押す
        # ※ UI変更時はここのセレクタを修正する
        print("下書き保存中...")
        try:
            # 少し待って入力が反映されるのを確認
            page.wait_for_timeout(2000)

            # 下書き保存ボタンを探す
            save_selector = 'button:has-text("下書き保存"), button:has-text("保存")'
            save_button = page.locator(save_selector).first
            if save_button.is_visible():
                save_button.click()
                page.wait_for_timeout(3000)
                print("✓ 下書き保存完了")
            else:
                # 自動保存の場合はボタンがない可能性がある
                print("下書き保存ボタンが見つかりません（自動保存されている可能性あり）")
                page.screenshot(path=str(SESSION_DIR / "after_input.png"))

        except Exception as e:
            print(f"⚠ 下書き保存中にエラー: {e}")
            page.screenshot(path=str(SESSION_DIR / "error_save.png"))

        # セッション状態を記録
        SESSION_FILE.write_text(
            json.dumps({"last_used": date.today().isoformat()}, indent=2),
            encoding="utf-8",
        )

        print("\nブラウザを閉じるには Enter を押してください...")
        input()
        context.close()


def main():
    output_path = get_output_path()
    if not output_path.exists():
        print(f"エラー: {output_path} が見つかりません", file=sys.stderr)
        sys.exit(1)

    text = output_path.read_text(encoding="utf-8")
    title, body = parse_markdown(text)

    if not title:
        print("エラー: タイトルが取得できません", file=sys.stderr)
        sys.exit(1)

    print(f"タイトル: {title}")
    print(f"本文文字数: 約{len(body.replace(chr(10), ''))}字")
    print(f"ファイル: {output_path}")

    if "--dry-run" in sys.argv:
        dry_run(title, body)
    else:
        publish(title, body)


if __name__ == "__main__":
    main()
