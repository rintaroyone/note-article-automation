"""見出し画像のプロンプト生成と画像生成。

- generate_header_prompt(): Claude を使って本文から画像プロンプトを作る
- generate_header_image(): 画像プロンプトから OpenAI gpt-image-1 で画像を生成する
  画像生成部分は差し替えやすいように関数単位で分離している。
"""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime
from pathlib import Path

import anthropic

from .config import load_prompt


def generate_header_prompt(
    client: anthropic.Anthropic,
    model: str,
    title: str,
    body: str,
) -> dict:
    """本文から見出し画像用プロンプトを生成して dict で返す。"""
    prompt = load_prompt("header_image_prompt")
    user_content = prompt["user"].format(title=title, body=body)

    response = client.messages.create(
        model=model,
        max_tokens=1024,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )

    text = response.content[0].text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:].strip()

    data = json.loads(text)
    required = ["prompt_en", "style_notes_ja", "motifs", "palette", "time_of_day", "composition"]
    for key in required:
        if key not in data:
            raise ValueError(f"画像プロンプトに必須キーがありません: {key}")
    return data


def save_header_prompt(
    data: dict,
    output_path: Path,
    source_md: Path | None = None,
) -> Path:
    """画像プロンプトを JSON で保存する。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    record = dict(data)
    record["generated_at"] = datetime.now().isoformat(timespec="seconds")
    if source_md:
        record["source_md"] = str(source_md)
    output_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_path


def generate_header_image(
    prompt_text: str,
    output_path: Path,
    size: str = "1536x1024",
    model: str = "gpt-image-1",
) -> Path:
    """OpenAI の画像生成APIで横長画像を生成し、PNGで保存する。"""
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY が未設定です。.env に OPENAI_API_KEY=... を追加してください。"
        )

    try:
        from openai import OpenAI
    except ImportError as e:
        raise RuntimeError(
            "openai パッケージが未インストールです: pip install openai"
        ) from e

    client = OpenAI(api_key=api_key)
    result = client.images.generate(
        model=model,
        prompt=prompt_text,
        size=size,
        n=1,
    )

    b64 = result.data[0].b64_json
    if not b64:
        raise RuntimeError("画像生成APIから画像データが返りませんでした")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(base64.b64decode(b64))
    return output_path


def parse_markdown(md_path: Path) -> tuple[str, str]:
    """output/YYYY-MM-DD.md からタイトルと本文を取り出す。"""
    text = md_path.read_text(encoding="utf-8")
    title = ""
    body_lines: list[str] = []
    for line in text.splitlines():
        if not title and line.startswith("# "):
            title = line[2:].strip()
        else:
            body_lines.append(line)
    return title, "\n".join(body_lines).strip()
