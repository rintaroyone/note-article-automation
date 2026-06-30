"""小説本文からタイトル候補を生成する。

採用順:
    `run_batch.py` / `run_daily.py` は返り値の先頭 (`titles[0]`) を採用する。
    したがってプロンプト側で **1番目に『本文の具体語が入った最推奨案』を置く**
    ルールを徹底している（prompts/title_generator.md 参照）。
    具体語入りの案 + やや文学寄りの案を混ぜて出すが、最終採用は具体語入りを優先する方針。

タイトル接頭辞:
    note記事のタイトルは必ず `【短編小説】` を先頭に付けて出力する。
    モデルには接頭辞抜きの文学的なタイトルだけを生成させ、本モジュールが
    最終出力時に prefix を付与する（`add_title_prefix()`）。文字数の目安や
    「抽象語のみを避ける」等のルールは prefix を含めずに考えるためのもの。
"""

import anthropic

from .config import get_config, load_prompt

TITLE_PREFIX = "【短編小説】"


def add_title_prefix(title: str) -> str:
    """タイトル先頭に `【短編小説】` を付ける（既に付いていれば二重付与しない）。"""
    title = title.strip()
    if title.startswith(TITLE_PREFIX):
        return title
    return f"{TITLE_PREFIX}{title}"


def generate_titles(client: anthropic.Anthropic, model: str, fiction_body: str) -> list[str]:
    config = get_config()
    prompt = load_prompt("title_generator")

    user_content = prompt["user"].format(
        title_count=config["title_count"],
        fiction_body=fiction_body,
    )

    response = client.messages.create(
        model=model,
        max_tokens=512,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )

    text = response.content[0].text
    titles = []
    for line in text.strip().splitlines():
        line = line.strip()
        if line and line[0].isdigit():
            raw = line.split(".", 1)[1].strip()
            titles.append(add_title_prefix(raw))
    return titles
