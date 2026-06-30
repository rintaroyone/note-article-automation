"""Slack スラッシュコマンドを受ける FastAPI アプリ（Note Article の司令塔）。

エンドポイント:
    GET  /health        — 死活監視
    POST /slack/commands — Slack の `/note ...` スラッシュコマンド受信口

処理の流れ:
    1. Slack 署名（v0=HMAC-SHA256）を検証。タイムスタンプが古い（>5分）リクエストは拒否（リプレイ対策）
    2. `/note` 以外のコマンドは拒否（コマンド単位のホワイトリスト）
    3. 3秒以内に ack（即時応答）を返す
    4. 実処理（LLM生成・ブラウザ操作など重い処理）はバックグラウンドスレッドで実行し、
       結果は Slack の response_url に遅延ポストする

秘密情報（APIキー・cookie等）は Slack に出さない。詳細は logs/slack_bot.log。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response

from src.slack_commands import ack_message, dispatch, logger, redact_secrets

load_dotenv()

# このボットが受け付けるスラッシュコマンド名（ホワイトリスト）
ALLOWED_COMMAND = "/note"
# 署名検証で許容する時刻ズレ（秒）
MAX_SKEW_SECONDS = 60 * 5


# ───────────────────────── 署名検証 ─────────────────────────

def verify_signature(signing_secret: str, timestamp: str, raw_body: bytes, signature: str) -> bool:
    """Slack の署名（X-Slack-Signature）を検証する。"""
    if not signing_secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > MAX_SKEW_SECONDS:
        return False  # リプレイ攻撃対策

    base = b"v0:" + timestamp.encode() + b":" + raw_body
    digest = hmac.new(signing_secret.encode(), base, hashlib.sha256).hexdigest()
    expected = "v0=" + digest
    return hmac.compare_digest(expected, signature)


# ───────────────────────── response_url への遅延ポスト ─────────────────────────

def post_response(response_url: str, text: str, in_channel: bool = False) -> None:
    """Slack の response_url に結果メッセージをポストする。"""
    payload = {
        "response_type": "in_channel" if in_channel else "ephemeral",
        "text": redact_secrets(text),
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        response_url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as e:
        logger.error("post_response failed: %s", redact_secrets(str(e)))


def _run_and_reply(text: str, response_url: str) -> None:
    """バックグラウンドで dispatch を実行し、結果を Slack に返す。"""
    try:
        result = dispatch(text)
    except Exception as e:  # 念のための最終防衛線
        logger.error("dispatch crashed: %s", redact_secrets(str(e)))
        result = "⚠️ 処理中にエラーが発生しました。`logs/slack_bot.log` を確認してください。"
    post_response(response_url, result)


# ───────────────────────── FastAPI アプリ ─────────────────────────

def create_app() -> FastAPI:
    app = FastAPI(title="Note Article Slack Bot")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/slack/commands")
    async def slack_commands(request: Request) -> Response:
        signing_secret = os.environ.get("SLACK_SIGNING_SECRET", "")
        raw_body = await request.body()
        timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
        signature = request.headers.get("X-Slack-Signature", "")

        if not verify_signature(signing_secret, timestamp, raw_body, signature):
            logger.warning("signature verification failed")
            return Response(status_code=401, content="invalid signature")

        form = {k: v[0] for k, v in parse_qs(raw_body.decode("utf-8")).items()}
        command = form.get("command", "")
        text = form.get("text", "")
        response_url = form.get("response_url", "")

        # コマンド単位のホワイトリスト
        if command != ALLOWED_COMMAND:
            logger.warning("rejected command: %r", command)
            return _ack(f"⚠️ `{command}` は対応していません。`/note` を使ってください。")

        logger.info("received: %s %s", command, text)

        # 重い処理はバックグラウンドへ。3秒以内に ack を返す。
        if response_url:
            threading.Thread(
                target=_run_and_reply, args=(text, response_url), daemon=True
            ).start()
            return _ack(ack_message(text))

        # response_url が無い（手動テスト等）場合は同期実行して返す
        return _ack(dispatch(text))

    return app


def _ack(text: str) -> Response:
    body = json.dumps({"response_type": "ephemeral", "text": redact_secrets(text)})
    return Response(content=body, media_type="application/json")


# uvicorn から `src.slack_bot:app` で参照できるよう、モジュール属性として公開
app = create_app()
