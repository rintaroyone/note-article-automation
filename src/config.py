import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent


def get_config() -> dict:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise SystemExit(
            "エラー: ANTHROPIC_API_KEY が設定されていません。\n"
            "  1. cp .env.example .env\n"
            "  2. .env を編集して API キーを設定してください"
        )
    return {
        "api_key": api_key,
        "model": os.getenv("MODEL", "claude-sonnet-4-6"),
        "fiction_min_chars": int(os.getenv("FICTION_MIN_CHARS", "1000")),
        "fiction_max_chars": int(os.getenv("FICTION_MAX_CHARS", "1500")),
        "theme_count": int(os.getenv("THEME_COUNT", "5")),
        "title_count": int(os.getenv("TITLE_COUNT", "3")),
        "output_dir": ROOT_DIR / os.getenv("OUTPUT_DIR", "output"),
        "prompts_dir": ROOT_DIR / "prompts",
        "data_dir": ROOT_DIR / "data",
        "image_model": os.getenv("IMAGE_MODEL", "gpt-image-1"),
        "image_size": os.getenv("IMAGE_SIZE", "1536x1024"),
        "newsapi_key": os.environ.get("NEWSAPI_KEY") or None,
        "newsapi_country": os.getenv("NEWSAPI_COUNTRY", "jp"),
    }


def load_prompt(name: str) -> dict[str, str]:
    """prompts/<name>.md を読み込み、## system と ## user に分割して返す。"""
    config = get_config()
    path = config["prompts_dir"] / f"{name}.md"
    text = path.read_text(encoding="utf-8")

    sections = {}
    current_key = None
    lines = []

    for line in text.splitlines():
        if line.startswith("## "):
            if current_key:
                sections[current_key] = "\n".join(lines).strip()
            current_key = line[3:].strip().lower()
            lines = []
        else:
            lines.append(line)

    if current_key:
        sections[current_key] = "\n".join(lines).strip()

    return sections
