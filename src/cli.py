"""CLI: テーマ選択 → 執筆 → タイトル生成 → 校正 → チェック → 保存"""

import os
import random
import sys
from datetime import date
from pathlib import Path

import anthropic
from rich.console import Console
from rich.panel import Panel
from rich.prompt import IntPrompt

from .config import get_config
from .theme_picker import generate_themes, add_to_history
from .fiction_writer import write_fiction
from .title_generator import generate_titles
from .fiction_editor import edit_fiction
from .checker import check_fiction

console = Console()


def run(auto: bool = False) -> Path:
    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    model = config["model"]

    # ── 1. テーマ候補生成 ──
    console.print("\n[bold cyan]1. テーマ候補を生成中...[/]")
    themes_meta = generate_themes(client, model, return_meta=True)

    if not themes_meta:
        console.print("[red]テーマの生成に失敗しました。[/]")
        sys.exit(1)

    console.print()
    for i, t in enumerate(themes_meta, 1):
        tags = " / ".join(
            f"{k}={t[k]}" for k in ("theme_type", "character", "setting") if t.get(k)
        )
        suffix = f"  [dim][{tags}][/]" if tags else ""
        console.print(f"  [bold]{i}.[/] {t['theme']}{suffix}")
    console.print()

    if auto:
        choice = 1
        console.print(f"[dim]自動モード: テーマ {choice} を選択[/]")
    else:
        choice = IntPrompt.ask(
            "どのテーマで書きますか？",
            choices=[str(i) for i in range(1, len(themes_meta) + 1)],
        )

    selected_meta = themes_meta[choice - 1]
    selected_theme = selected_meta["theme"]
    console.print(f"\n[bold green]→ テーマ決定:[/] {selected_theme}\n")

    # 「言葉のあや」を、たまに（約2割の確率で）自然に忍ばせる。
    # WORDPLAY_PROB=0 で無効化、=1 で必ず有効にできる。
    if random.random() < float(os.getenv("WORDPLAY_PROB", "0.2")):
        selected_meta["wordplay"] = True
        console.print("[dim]言葉のあや: この回は言葉遊びを自然に1つ忍ばせます[/]")

    # ── 2. 執筆 ──
    console.print("[bold cyan]2. 小説を執筆中...[/]")
    draft = write_fiction(client, model, selected_meta)

    # ── 3. 校正 ──
    console.print("[bold cyan]3. 校正中...[/]")
    edited = edit_fiction(client, model, draft)

    # ── 4. チェック ──
    console.print("[bold cyan]4. 文体・文字数チェック中...[/]")
    warnings = check_fiction(edited, config["fiction_min_chars"], config["fiction_max_chars"])
    if warnings:
        console.print("[yellow]⚠ チェック結果:[/]")
        for w in warnings:
            console.print(f"  [yellow]- {w}[/]")
        console.print("[dim]（校正済みのためそのまま保存します）[/]")
    else:
        console.print("  [green]✓ 問題なし[/]")

    # ── 5. タイトル生成 ──
    console.print("\n[bold cyan]5. タイトル候補を生成中...[/]")
    titles = generate_titles(client, model, edited)

    console.print()
    for i, title in enumerate(titles, 1):
        console.print(f"  [bold]{i}.[/] {title}")
    console.print()

    if auto:
        title_choice = 1
        console.print(f"[dim]自動モード: タイトル {title_choice} を選択[/]")
    else:
        title_choice = IntPrompt.ask(
            "どのタイトルにしますか？",
            choices=[str(i) for i in range(1, len(titles) + 1)],
        )

    selected_title = titles[title_choice - 1]

    # ── 6. 組み立て・保存 ──
    final_md = f"# {selected_title}\n\n{edited}"

    output_dir = Path(config["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{date.today().isoformat()}.md"
    output_path = output_dir / filename
    output_path.write_text(final_md, encoding="utf-8")

    # テーマ履歴に追加（メタ情報込みで保存し、偏り回避に使えるようにする）
    add_to_history(config["data_dir"], selected_meta)

    # 結果表示
    console.print(Panel(final_md, title="完成", border_style="green", width=80))

    body_chars = len(edited.replace("\n", "").replace(" ", "").replace("　", ""))
    console.print(f"\n[bold green]保存先:[/] {output_path}")
    console.print(f"[dim]テーマ: {selected_theme}[/]")
    console.print(f"[dim]タイトル: {selected_title}[/]")
    console.print(f"[dim]本文文字数: 約{body_chars}字[/]\n")

    return output_path


def main():
    auto = "--auto" in sys.argv
    run(auto=auto)


if __name__ == "__main__":
    main()
