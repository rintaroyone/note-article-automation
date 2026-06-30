"""note 見出し画像用の「画像生成プロンプト」を本文から作る。

`/note image YYYY-MM-DD`（src/slack_commands.py の handle_image）から使う。

方針:
- 出力は画像生成AIにそのまま投げられる **1段落の日本語プロンプト**。
- 既存の src/header_image.py（英語JSONプロンプト / data/image_prompts/*.json）とは
  別系統。こちらは output/image_prompts/*.txt に日本語1段落で保存する。
- ここでは画像生成・note アクセスは一切行わない。プロンプト文字列を作るだけ。
"""

from __future__ import annotations

import re
from pathlib import Path

import anthropic

from .config import load_prompt

# 生成プロンプトに必ず含めたいトーン要素（モデル出力のブレに対する保険）
# 顔は「描かない」ではなく「大きく描かない」（横顔の一部・後ろ姿などは可）方針に合わせる。
REQUIRED_PHRASES = ("横長", "顔は大きく描かない", "文字なし", "ロゴなし")


def _to_single_paragraph(text: str) -> str:
    """箇条書き・前置き・改行を落として、1段落の文章に整える。"""
    text = text.strip()
    # コードブロックや引用符の殻を剥がす
    if text.startswith("```"):
        text = text.strip("`")
        if text[:4].lower() == "json":
            text = text[4:]
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # 箇条書き記号や見出し記号を除去
        line = re.sub(r"^[-*・●>#]+\s*", "", line)
        lines.append(line)
    # 1段落に連結（日本語なので空白は入れない）
    return re.sub(r"\s+", "", "".join(lines)).strip()


def _ensure_constraints(prompt: str) -> str:
    """必須トーン要素が抜けていたら末尾に補う（保険）。"""
    missing = [p for p in REQUIRED_PHRASES if p not in prompt]
    if not missing:
        return prompt
    tail = "、".join(missing)
    if prompt and prompt[-1] not in "。.":
        prompt += "。"
    return f"{prompt}{tail}。"


def generate_image_prompt(
    client: anthropic.Anthropic,
    model: str,
    title: str,
    body: str,
) -> str:
    """本文から、1段落の日本語の画像生成プロンプトを作って返す。"""
    prompt = load_prompt("image_prompt")
    user_content = prompt["user"].format(title=title, body=body)

    response = client.messages.create(
        model=model,
        max_tokens=1024,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )

    text = response.content[0].text
    return _ensure_constraints(_to_single_paragraph(text))


def save_image_prompt(prompt_text: str, output_path: Path) -> Path:
    """画像生成プロンプトを .txt として保存する（ディレクトリは自動作成）。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(prompt_text.strip() + "\n", encoding="utf-8")
    return output_path
