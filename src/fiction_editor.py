"""生成された小説を校正・調整する。"""

import anthropic

from .config import get_config, load_prompt


def edit_fiction(client: anthropic.Anthropic, model: str, draft: str) -> str:
    config = get_config()
    prompt = load_prompt("fiction_editor")

    user_content = prompt["user"].format(
        draft=draft,
        min_chars=config["fiction_min_chars"],
        max_chars=config["fiction_max_chars"],
    )

    response = client.messages.create(
        model=model,
        max_tokens=4096,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )
    return response.content[0].text.strip()
