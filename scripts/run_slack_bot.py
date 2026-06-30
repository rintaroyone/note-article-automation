#!/usr/bin/env python3
"""Slack ボット（FastAPI）をローカル起動する。

使い方:
    python scripts/run_slack_bot.py            # 既定ポート 3000 で起動
    PORT=8000 python scripts/run_slack_bot.py  # ポート指定

別ターミナルで ngrok を起動して Slack に公開する:
    ngrok http 3000
    → 払い出された https URL + "/slack/commands" を
      Slack App の Slash Command の Request URL に設定する

必要な環境変数（.env）:
    SLACK_SIGNING_SECRET, SLACK_BOT_TOKEN, ANTHROPIC_API_KEY
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

load_dotenv()


def main() -> None:
    import uvicorn

    if not os.environ.get("SLACK_SIGNING_SECRET"):
        print(
            "⚠ SLACK_SIGNING_SECRET が未設定です。署名検証に失敗し、全リクエストが 401 になります。\n"
            "  .env に SLACK_SIGNING_SECRET を設定してください（.env.example 参照）。",
            file=sys.stderr,
        )

    port = int(os.getenv("PORT", "3000"))
    host = os.getenv("HOST", "0.0.0.0")
    print(f"Note Article Slack Bot を起動します → http://{host}:{port}")
    print("  Slash Command Request URL: <ngrok等の公開URL>/slack/commands")
    uvicorn.run("src.slack_bot:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
