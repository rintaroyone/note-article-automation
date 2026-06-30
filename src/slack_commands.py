"""Slack の `/note` スラッシュコマンドの実処理。

Web層（src/slack_bot.py）から `dispatch(text)` が呼ばれ、4つのサブコマンド
（plan / draft / save / status）を実行して Slack に返す Markdown 文字列を返す。

設計メモ:
- 実行できるサブコマンドはホワイトリスト（ALLOWED）に限定する。削除系は持たない。
- note への「公開」は行わない。下書き保存まで。
- 例外・トレースバックや秘密情報を Slack にそのまま出さない。詳細は logs/ に書き、
  Slack には短い汎用メッセージとログ参照だけ返す（redact_secrets も併用）。
- 重い処理（LLM生成・ブラウザ操作）は Web層がバックグラウンドで呼ぶ前提。
"""

from __future__ import annotations

import logging
import os
import random
import re
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 予約投稿のタイムゾーンは日本標準時（JST, UTC+9）で固定。
JST = timezone(timedelta(hours=9))
DEFAULT_SCHEDULE_TIME = "06:30"  # 時刻未指定時のデフォルト投稿時刻（朝6:30）

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import anthropic

from src.config import get_config
from src.article_planner import (
    generate_plan,
    save_plan,
    load_plan_entry,
    check_plan_diversity,
    format_category_distribution,
)
from src.fiction_writer import write_fiction
from src.title_generator import generate_titles, add_title_prefix
from src.fiction_editor import edit_fiction
from src.checker import check_fiction
from src.note_body import (
    strip_draft_metadata,
    format_story_paragraphs,
    prepare_body_for_note,
)
from src import image_prompt as image_prompt_mod
from src import header_image as header_image_mod
from src import hashtags as hashtags_mod

# ── パス定義 ──
DRAFTS_DIR = ROOT_DIR / "drafts"
PLANS_DIR = ROOT_DIR / "data" / "plans"
LOGS_DIR = ROOT_DIR / "logs"
IMAGES_DIR = ROOT_DIR / "output" / "images"
# 見出し画像「プロンプト」(.txt) の保存先。実画像 output/images/*.png とは別物。
IMAGE_PROMPTS_DIR = ROOT_DIR / "output" / "image_prompts"
SESSION_DIR = ROOT_DIR / "data" / "note_session"  # note ログインセッションの保存先
STATUS_PATH = ROOT_DIR / "data" / "article_status.json"

# ── 実行を許可するサブコマンド（ホワイトリスト） ──
ALLOWED = ("plan", "draft", "save", "status", "image", "generate-image", "schedule",
           "full", "autopilot")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# ── ロガー（logs/slack_bot.log に追記） ──
LOGS_DIR.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("note_slack_bot")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _fh = logging.FileHandler(LOGS_DIR / "slack_bot.log", encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(_fh)


# ───────────────────────── 秘密情報のマスキング ─────────────────────────

_SECRET_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "SLACK_BOT_TOKEN",
    "SLACK_SIGNING_SECRET",
    "OPENAI_API_KEY",
    "NEWSAPI_KEY",
)

# よくあるトークン/キーの形をパターンでも落とす（環境変数に載っていない値の保険）。
_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|cookie|password)\s*[=:]\s*\S+"),
]


def redact_secrets(text: str) -> str:
    """Slack に出す前に、秘密情報になりうる文字列をマスクする。"""
    if not text:
        return text
    redacted = text
    for key in _SECRET_ENV_KEYS:
        val = os.environ.get(key)
        if val and len(val) >= 6:
            redacted = redacted.replace(val, "***REDACTED***")
    for pat in _SECRET_PATTERNS:
        redacted = pat.sub("***REDACTED***", redacted)
    return redacted


# ───────────────────────── ステータス台帳 ─────────────────────────

def _load_ledger() -> dict[str, Any]:
    if not STATUS_PATH.exists():
        return {}
    try:
        import json

        return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_ledger(ledger: dict[str, Any]) -> None:
    import json

    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def update_status(target_date: str, status: str, **extra: Any) -> None:
    """日付ごとのステータスを台帳に記録する。"""
    ledger = _load_ledger()
    entry = ledger.get(target_date, {})
    entry["status"] = status
    entry["updated_at"] = datetime.now().isoformat(timespec="seconds")
    for k, v in extra.items():
        entry[k] = v
    ledger[target_date] = entry
    _save_ledger(ledger)


# ───────────────────────── ヘルパ ─────────────────────────

def _client_model() -> tuple[anthropic.Anthropic, str]:
    config = get_config()
    return anthropic.Anthropic(api_key=config["api_key"]), config["model"]


def _valid_date(s: str) -> bool:
    if not DATE_RE.match(s):
        return False
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _char_count(body: str) -> int:
    return len(body.replace("\n", "").replace(" ", "").replace("　", ""))


def _fail(target_date: str | None, context: str, exc: Exception) -> str:
    """例外を logs に詳細記録し、Slack 向けの安全な短文を返す。"""
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    logger.error("%s failed (date=%s): %s", context, target_date, redact_secrets(detail))
    if target_date:
        update_status(target_date, "error", last_error=redact_secrets(str(exc))[:200])
    return (
        f"⚠️ {context} に失敗しました。詳細は `logs/slack_bot.log` を確認してください。\n"
        f"（エラー概要: {redact_secrets(str(exc))[:120]}）"
    )


# ───────────────────────── /note plan ─────────────────────────

def _parse_plan_args(arg: str) -> tuple[date, int, bool]:
    """`/note plan` の引数を解析する。

    対応: `14days` / `14`（日数）、`YYYY-MM-DD`（開始日。省略時は今日）、
    `--force` / `--force-plan`（既存プランの再生成を許可）。
    返り値: (start_date, days, force)
    """
    force = False
    start = date.today()
    days = 14
    for tok in (arg or "").strip().split():
        if tok in ("--force", "--force-plan"):
            force = True
        elif _valid_date(tok):
            start = date.fromisoformat(tok)
        else:
            m = re.match(r"^(\d+)", tok)
            if m:
                days = int(m.group(1))
    days = max(1, min(days, 31))  # 安全のため上限を設ける
    return start, days, force


def _plan_title(entry: dict[str, Any]) -> str:
    """プランエントリの表示用タイトル（接頭辞は付けない）。"""
    if entry.get("title_hint"):
        return entry["title_hint"]
    if entry.get("title_candidates"):
        return entry["title_candidates"][0]
    return (entry.get("theme") or "")[:20]


def _plan_summary_lines(plan: list[dict[str, Any]]) -> list[str]:
    """カテゴリ分布サマリーと多様性警告の表示行を作る。"""
    lines = ["", "*カテゴリ分布:*", format_category_distribution(plan)]
    warnings = check_plan_diversity(plan)
    if warnings:
        lines.append("")
        lines.append("⚠️ *theme diversity warning:*")
        for w in warnings:
            lines.append(f"- {w}")
    return lines


def handle_plan(arg: str) -> str:
    start, days, force = _parse_plan_args(arg)

    # 既存プランは勝手に上書きしない（--force / --force-plan のときだけ再生成）。
    plan_path = PLANS_DIR / f"{start.isoformat()}_{days}days.json"
    if plan_path.exists() and not force:
        return (
            f"⚠️ 既に同じプランがあります（`{plan_path.relative_to(ROOT_DIR)}`）。\n"
            f"勝手に上書きはしません。再生成するには "
            f"`/note plan {start.isoformat()} {days}days --force` を実行してください。"
        )

    try:
        client, model = _client_model()
        plan = generate_plan(client, model, start, days)
        path = save_plan(get_config()["data_dir"], start, days, plan)
    except Exception as e:
        return _fail(None, "プラン生成", e)

    for entry in plan:
        # 既に先のステータスがある日は上書きしない（planned は最下位）
        ledger = _load_ledger()
        cur = ledger.get(entry["date"], {}).get("status")
        if cur in (None, "planned"):
            update_status(entry["date"], "planned", theme=entry.get("theme", ""))

    logger.info("plan generated: %s (%d days) -> %s", start.isoformat(), days, path)

    lines = [
        f"✅ *{days}日分のテーマ計画を作成しました* （{start.isoformat()} 〜）",
        f"保存先: `{path.relative_to(ROOT_DIR)}`",
        "",
    ]
    for e in plan[:days]:
        title = _plan_title(e)
        cat = f" *{e['category']}*" if e.get("category") else ""
        tone = f" _{e['tone']}_" if e.get("tone") else ""
        lines.append(f"• {e['date']}{cat}{tone} — {title}")
        if e.get("short_summary"):
            lines.append(f"    {e['short_summary']}")
    lines += _plan_summary_lines(plan)
    lines.append("")
    lines.append("各日の本文は `/note draft YYYY-MM-DD` で生成できます。")
    return "\n".join(lines)


# ───────────────────────── /note draft ─────────────────────────

def handle_draft(arg: str) -> str:
    target = (arg or "").strip()
    if not _valid_date(target):
        return "⚠️ 日付の形式が正しくありません。`/note draft YYYY-MM-DD` の形で指定してください。"

    entry = load_plan_entry(get_config()["data_dir"], target)
    if entry is None:
        return (
            f"⚠️ {target} のプランが見つかりません。\n"
            f"先に `/note plan 14days` でテーマ計画を作成してください。"
        )

    try:
        client, model = _client_model()
        config = get_config()

        # プランのエントリから執筆メタ情報を組み立てる
        meta: dict[str, Any] = {"theme": entry.get("theme", "")}
        if entry.get("theme_type"):
            meta["theme_type"] = entry["theme_type"]
        if entry.get("tone"):
            meta["tone"] = entry["tone"]
        if entry.get("seasonality"):
            meta["season_motif"] = entry["seasonality"]

        # 「言葉のあや」を、たまに（WORDPLAY_PROB 既定0.2）自然に忍ばせる
        wordplay_prob = float(os.getenv("WORDPLAY_PROB", "0.2"))
        if random.random() < wordplay_prob:
            meta["wordplay"] = True

        # 本文生成 → タイトル → 推敲 → チェック
        body = write_fiction(client, model, meta)
        titles = generate_titles(client, model, body)
        if titles:
            selected_title = titles[0]
        elif entry.get("title_candidates"):
            selected_title = add_title_prefix(entry["title_candidates"][0])
        else:
            selected_title = add_title_prefix("無題")

        revised = edit_fiction(client, model, body)
        warnings = check_fiction(
            revised, config["fiction_min_chars"], config["fiction_max_chars"]
        )

        # draft 本文も読みやすい段落に整えて保存する（メタデータは管理用に残す）
        revised = format_story_paragraphs(revised)

        DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
        draft_path = DRAFTS_DIR / f"{target}.md"
        meta_lines = [
            f"<!-- date: {target} -->",
            f"<!-- theme: {entry.get('theme', '')} -->",
            f"<!-- tone: {entry.get('tone', '')} -->",
            f"<!-- titles: {' / '.join(titles)} -->",
            "",
        ]
        draft_path.write_text(
            "\n".join(meta_lines) + f"# {selected_title}\n\n{revised}",
            encoding="utf-8",
        )
    except Exception as e:
        return _fail(target, "下書き生成", e)

    cc = _char_count(revised)
    update_status(
        target, "drafted", title=selected_title, char_count=cc,
        draft_path=str(draft_path.relative_to(ROOT_DIR)),
    )
    logger.info("draft generated: %s '%s' (%d chars)", target, selected_title, cc)

    opening = revised.strip().replace("\n\n", "\n")[:140]
    parts = [
        f"📝 *下書きを生成しました* — {target}",
        f"*{selected_title}*",
        "",
        f"> {opening}…",
        "",
        f"文字数: 約{cc}字",
        f"保存先: `{draft_path.relative_to(ROOT_DIR)}`",
    ]
    if warnings:
        parts.append("⚠️ チェック: " + " / ".join(warnings))
    parts.append("`/note save " + target + "` で note 下書きに保存できます。")
    return "\n".join(parts)


# ───────────────────────── /note save ─────────────────────────

def _dry_run_save(target: str, draft_path: Path) -> str:
    """note には一切アクセスせず、保存対象の下書きだけを点検して結果を返す。

    `/note save YYYY-MM-DD --dry-run` 用。ブラウザ起動も保存も行わない。
    """
    try:
        # 実保存と同じ parse_markdown を使い、実際に送られる本文と一致させる。
        from scripts.publish_drafts_to_note import parse_markdown

        title, raw_body = parse_markdown(draft_path.read_text(encoding="utf-8"))
    except Exception as e:
        return _fail(target, "dry-run 点検", e)

    # 実保存とまったく同じ整形を通した「note に入る本文」を作る
    cleaned_body = prepare_body_for_note(raw_body)

    metadata_stripped = "<!--" in raw_body
    paragraph_count = len([p for p in cleaned_body.split("\n\n") if p.strip()])
    double_newlines = cleaned_body.count("\n\n")
    # 段落区切り（\n\n）が見えるよう、改行をエスケープしたプレビューを出す
    preview = cleaned_body.strip()[:200].replace("\n", "\\n")
    if len(cleaned_body.strip()) > 200:
        preview += "…"

    session_found = SESSION_DIR.exists()
    image_found = (IMAGES_DIR / f"{target}.png").exists()

    logger.info(
        "dry-run save: %s title=%r raw=%d cleaned=%d stripped=%s paras=%d "
        "session=%s image=%s",
        target, title, len(raw_body), len(cleaned_body), metadata_stripped,
        paragraph_count, session_found, image_found,
    )

    def mark(ok: bool) -> str:
        return "found ✅" if ok else "missing ⚠️"

    lines = [
        "🧪 *dry-run* — note には保存していません（点検のみ）",
        "",
        f"• 対象日付: `{target}`",
        f"• title: *{title or '（タイトルなし）'}*",
        f"• raw body length: {len(raw_body)}",
        f"• cleaned body length: {len(cleaned_body)}",
        f"• metadata stripped: {'yes' if metadata_stripped else 'no'}",
        f"• paragraph count: {paragraph_count}",
        f"• double newlines (\\n\\n): {double_newlines}",
        f"• draft path: `drafts/{target}.md`",
        f"• note session: {mark(session_found)}",
        f"• image: {mark(image_found)}",
        "",
        "*body preview*",
        f"> {preview}",
        "",
        f"実保存は未実行です。問題なければ `/note save {target}` で保存してください。",
    ]
    return "\n".join(lines)


def handle_save(arg: str) -> str:
    # `--dry-run` を取り除いてから日付を取り出す（順序はどちらでも可）。
    dry_run = False
    rest: list[str] = []
    for tok in (arg or "").strip().split():
        if tok == "--dry-run":
            dry_run = True
        else:
            rest.append(tok)
    target = rest[0] if rest else ""

    if not _valid_date(target):
        return "⚠️ 日付の形式が正しくありません。`/note save YYYY-MM-DD` の形で指定してください。"

    draft_path = DRAFTS_DIR / f"{target}.md"
    if not draft_path.exists():
        return (
            f"⚠️ {target} の下書きが見つかりません（`drafts/{target}.md`）。\n"
            f"先に `/note draft {target}` を実行してください。"
        )

    if dry_run:
        return _dry_run_save(target, draft_path)

    try:
        # note 保存ロジックは既存スクリプトを再利用（セレクタを一箇所に集約）
        from scripts.publish_drafts_to_note import parse_markdown, save_jobs_to_note

        title, body = parse_markdown(draft_path.read_text(encoding="utf-8"))
        # note 投入用にメタデータ除去＋段落整形（save_jobs_to_note でも再度通すが冪等）
        body = prepare_body_for_note(body)
        if not title or not body:
            return f"⚠️ {target} の下書きにタイトルか本文がありません。"

        headless = os.getenv("HEADLESS") == "1"
        job = {"date": target, "title": title, "body": body, "path": str(draft_path)}

        # 見出し画像: output/images/<date>.png があるときだけ image_path を渡す。
        # 無ければ従来通り本文のみ保存（save 側で no_image 扱い）。
        image_file = IMAGES_DIR / f"{target}.png"
        if image_file.exists():
            job["image_path"] = str(image_file)
            logger.info("note save will include header image: %s (%s)", target, image_file.name)

        # 画像アップロードの詳細ログは logs/slack_bot.log へ（秘密情報は redact）。
        # 本文（body）・見出し画像（image）両方の詳細ログを logs/slack_bot.log へ。
        def _save_log(m: str) -> None:
            logger.info("note save: %s", redact_secrets(str(m)))

        results = save_jobs_to_note([job], headless=headless, log=_save_log)
    except ImportError:
        return (
            "⚠️ playwright が未インストールのため note 保存をスキップしました。\n"
            "`pip install playwright && playwright install chromium` を実行してください。"
        )
    except Exception as e:
        return _fail(target, "note下書き保存", e)

    rec = results[0] if results else {"note_status": "failed"}
    status = rec.get("note_status")
    url = rec.get("draft_url")
    image_status = rec.get("image_status", "no_image")

    if status in ("saved", "saved_unverified"):
        update_status(
            target, "saved_to_note", title=title, draft_url=url,
            note_status=status, image_status=image_status,
        )
        logger.info(
            "saved to note: %s '%s' [%s] image=%s %s",
            target, title, status, image_status, url,
        )
        note = "" if status == "saved" else "（タイトル照合は未確認）"
        msg = f"✅ note に下書き保存しました{note} — {target}\n*{title}*"
        if url:
            msg += f"\n{url}"
        if image_status == "uploaded":
            msg += "\n🖼️ 見出し画像も登録しました。"
        elif image_status == "upload_failed":
            # 本文は保存済み。要件8: 画像だけ失敗したことを明示する。
            logger.warning("note header image upload failed (body saved): %s", target)
            msg += (
                "\n⚠️ 本文は保存済みですが、見出し画像のアップロードに失敗しました"
                "（詳細は `logs/slack_bot.log`）。"
            )
        return msg

    if status == "logged_out":
        update_status(target, "error", note_status="logged_out")
        logger.warning("note login expired during save: %s", target)
        return (
            "⚠️ note のログインセッションが切れています。\n"
            "`python scripts/save_note_session.py` で再ログインしてください。"
        )

    # failed
    detail = redact_secrets(str(rec.get("note_error", "原因不明")))
    logger.error("note save failed: %s detail=%s", target, detail)
    update_status(target, "error", note_status="failed")
    return (
        f"⚠️ {target} の note 下書き保存に失敗しました。\n"
        f"詳細は `logs/slack_bot.log` を確認してください。"
    )


# ───────────────────────── /note schedule ─────────────────────────

def _parse_schedule_args(arg: str) -> tuple[str, str, bool, bool, bool]:
    """`YYYY-MM-DD [HH:MM] [--dry-run|--prepare|--debug]` を分解。

    返り値: (date, time, dry_run, prepare, debug)
    """
    dry_run = prepare = debug = False
    rest: list[str] = []
    for tok in (arg or "").strip().split():
        if tok == "--dry-run":
            dry_run = True
        elif tok == "--prepare":
            prepare = True
        elif tok == "--debug":
            debug = True
        else:
            rest.append(tok)
    target = rest[0] if rest else ""
    clock = rest[1] if len(rest) > 1 else DEFAULT_SCHEDULE_TIME
    return target, clock, dry_run, prepare, debug


def _build_schedule_tags(target: str) -> tuple[list[str], str]:
    """drafts/<date>.md の本文からタグ一覧を組み立て、(tags, title) を返す。"""
    from scripts.publish_drafts_to_note import parse_markdown

    raw = (DRAFTS_DIR / f"{target}.md").read_text(encoding="utf-8")
    file_title, _ = parse_markdown(raw)
    body = prepare_body_for_note(raw)
    title = _load_ledger().get(target, {}).get("title") or file_title
    tags = hashtags_mod.build_tags(body, title)
    return tags, title


def handle_schedule(arg: str) -> str:
    target, clock, dry_run, prepare, debug = _parse_schedule_args(arg)

    if not _valid_date(target):
        return "⚠️ 日付の形式が正しくありません。`/note schedule YYYY-MM-DD [HH:MM]` の形で指定してください。"
    if not TIME_RE.match(clock):
        return f"⚠️ 時刻の形式が正しくありません（`{clock}`）。`HH:MM`（例 06:30）で指定してください。"

    draft_path = DRAFTS_DIR / f"{target}.md"
    if not draft_path.exists():
        return (
            f"⚠️ {target} の下書きが見つかりません（`drafts/{target}.md`）。\n"
            f"先に `/note draft {target}` を実行してください。"
        )

    # 予約には note 下書き URL が必要。/note save 成功時に台帳へ記録済みのものを使う。
    draft_url = _load_ledger().get(target, {}).get("draft_url")
    if not draft_url:
        return (
            f"⚠️ {target} の note 下書き URL が台帳にありません。\n"
            f"先に `/note save {target}` で note に下書き保存してください。"
        )

    hh, mm = (int(x) for x in clock.split(":"))
    run_at = datetime(*(int(p) for p in target.split("-")), hh, mm, tzinfo=JST)
    run_at_str = f"{target} {hh:02d}:{mm:02d}"

    try:
        tags, title = _build_schedule_tags(target)
    except Exception as e:
        return _fail(target, "予約タグ生成", e)

    tag_line = hashtags_mod.format_tags(tags)
    logger.info(
        "schedule request: %s run_at=%s prepare=%s dry_run=%s debug=%s tags=%s url=%s",
        target, run_at_str, prepare, dry_run, debug, tag_line, draft_url,
    )

    if dry_run:
        return "\n".join([
            "🧪 *dry-run* — note にはアクセスしていません（点検のみ）",
            "",
            f"• 対象日付: `{target}`",
            f"• title: *{title}*",
            f"• note URL: {draft_url}",
            f"• 予約日時: *{run_at_str}*（日本標準時）",
            f"• 設定予定タグ: {tag_line}",
            "",
            f"実際の予約設定は未実行です。`/note schedule {target} {clock}` で設定できます。",
        ])

    try:
        from scripts.publish_drafts_to_note import schedule_post_to_note

        headless = os.getenv("HEADLESS") == "1"

        def _sched_log(m: str) -> None:
            logger.info("note schedule: %s", redact_secrets(str(m)))

        rec = schedule_post_to_note(
            draft_url, title, tags, run_at,
            headless=headless, finalize=not prepare, log=_sched_log,
            date_label=target, debug=debug,
        )
    except ImportError:
        return (
            "⚠️ playwright が未インストールのため予約設定をスキップしました。\n"
            "`pip install playwright && playwright install chromium` を実行してください。"
        )
    except Exception as e:
        return _fail(target, "note予約投稿設定", e)

    status = rec.get("schedule_status")
    tags_failed = rec.get("tags_failed") or []
    warn = ""
    if tags_failed:
        warn = "\n⚠️ 登録できなかったタグ: " + " ".join(f"#{t}" for t in tags_failed)

    # --debug 実行時は、結果ステータスに関わらず診断サマリを返す（押下はしていてもいなくても）。
    if debug:
        # debug でも台帳は更新する（/note full や /note status が結果を追えるように）。
        if status == "scheduled":
            update_status(target, "scheduled_to_note", title=title, draft_url=draft_url,
                          scheduled_at=run_at_str, tags=tags)
        elif status == "prepared":
            update_status(target, "schedule_prepared", title=title, draft_url=draft_url,
                          scheduled_at=run_at_str, tags=tags)
        elif status == "schedule_uncertain":
            update_status(target, "error", note_status="schedule_uncertain")
        ok = status in ("scheduled", "prepared")
        head = "🧪 schedule debug completed" if ok else "🧪 schedule debug failed"
        return "\n".join([
            head,
            f"debug: {rec.get('debug_dir', '(未保存)')}",
            f"status: {status}",
            f"current step: {rec.get('step', '(不明)')}",
            f"datetime_verified: {str(bool(rec.get('datetime_confirmed'))).lower()}",
            f"reservation_button_found: {str(bool(rec.get('reservation_button_found'))).lower()}",
            f"final_clicked: {str(bool(rec.get('final_clicked'))).lower()}",
            f"reservation_confirmed: {str(bool(rec.get('reservation_confirmed'))).lower()}",
            f"reservation_signal: {rec.get('reservation_signal', '')}",
        ]) + warn

    if status == "scheduled":
        update_status(
            target, "scheduled_to_note", title=title, draft_url=draft_url,
            scheduled_at=run_at_str, tags=tags,
        )
        logger.info("note scheduled: %s run_at=%s", target, run_at_str)
        return "\n".join([
            f"✅ 予約投稿を設定しました — {run_at_str}",
            f"*{title}*",
            draft_url,
            f"Tags: {tag_line}",
        ]) + warn

    if status == "prepared":
        update_status(target, "schedule_prepared", title=title, draft_url=draft_url,
                      scheduled_at=run_at_str, tags=tags)
        logger.info("note schedule prepared (not finalized): %s run_at=%s", target, run_at_str)
        return "\n".join([
            f"📝 予約投稿設定画面まで準備しました。最終予約投稿は未実行です — {run_at_str}",
            f"*{title}*",
            draft_url,
            f"Tags: {tag_line}",
            "",
            "内容を確認のうえ、手動で上部の「予約投稿」を押すか、`--prepare` なしで再実行してください。",
        ]) + warn

    if status == "logged_out":
        update_status(target, "error", note_status="logged_out")
        logger.warning("note login expired during schedule: %s", target)
        return (
            "⚠️ note のログインセッションが切れています。\n"
            "`python scripts/save_note_session.py` で再ログインしてください。"
        )

    if status == "datetime_unconfirmed":
        logger.warning("note schedule datetime unconfirmed (not posted): %s", target)
        update_status(target, "error", note_status="schedule_unconfirmed")
        return (
            f"⚠️ 予約日時を確認できないため、最終確定しませんでした（記事は下書きのまま）— {target}\n"
            f"詳細は `logs/slack_bot.log` を確認してください。"
        )

    if status == "reservation_button_missing":
        logger.warning("note reservation button missing (not posted): %s", target)
        update_status(target, "error", note_status="reservation_button_missing")
        return (
            f"⚠️ 「予約投稿」ボタンが見つからないため、最終確定しませんでした（記事は下書きのまま）— {target}\n"
            f"詳細は `logs/slack_bot.log` を確認してください。"
        )

    if status == "schedule_uncertain":
        # 予約投稿ボタンは押下済み。完了確認は取れていないが、再実行＝二重操作の恐れがあるため
        # failed ではなく uncertain として扱い、note 上での確認を促す。
        logger.warning(
            "note schedule clicked but completion unconfirmed (uncertain): %s", target,
        )
        update_status(target, "error", note_status="schedule_uncertain")
        return (
            f"⚠️ 予約投稿ボタンは押しましたが、完了確認が取れませんでした。"
            f"note上で状態を確認してください — {target}"
        )

    # failed
    logger.error("note schedule failed: %s status=%s", target, status)
    update_status(target, "error", note_status="schedule_failed")
    return (
        f"⚠️ {target} の予約投稿設定に失敗しました（記事は下書きのまま）。\n"
        f"詳細は `logs/slack_bot.log` を確認してください。"
    )


# ───────────────────────── /note full（統合パイプライン） ─────────────────────────

# パイプラインのステップ順（失敗時に以降を skipped にするため）
_FULL_STEPS = ("plan", "draft", "image_prompt", "image_generation", "save", "schedule")


def _plan_exists(target: str) -> bool:
    """対象日のテーマ計画が存在するか（内容が空でないか）。"""
    try:
        entry = load_plan_entry(get_config()["data_dir"], target)
    except Exception:  # noqa: BLE001
        return False
    return bool(entry) and bool(entry.get("theme") or entry.get("title_candidates"))


def _ensure_plan_for_date(target: str, force: bool = False) -> str:
    """対象日の plan を保証する。既存なら 'reused'、自動生成できたら 'generated'、失敗は 'failed'。

    force=True（--force-plan）のときは既存があっても再生成する。
    /note plan の下層関数（generate_plan/save_plan）を直接呼ぶ（Slack handler は呼ばない）。
    """
    logger.info("full step plan started: %s (force_plan=%s)", target, force)
    before = _plan_exists(target)
    logger.info("plan exists before %s", str(before).lower())
    if before and not force:
        logger.info("full step plan reused")
        return "reused"

    logger.info("plan auto-generation started")
    try:
        client, model = _client_model()
        start = date.fromisoformat(target)
        plan = generate_plan(client, model, start, 1)
        save_plan(get_config()["data_dir"], start, 1, plan)
        # 自動生成した日の台帳を planned に（既存ステータスは _effective_status 側で優先される）
        for entry in plan or []:
            d = entry.get("date")
            if d and not _load_ledger().get(d, {}).get("status"):
                update_status(d, "planned", theme=entry.get("theme", ""))
        logger.info("plan auto-generation succeeded")
    except Exception as e:  # noqa: BLE001
        detail = "".join(traceback.format_exception(type(e), e, e.__traceback__))
        logger.error("full step plan failed: %s", redact_secrets(detail))
        return "failed"

    after = _plan_exists(target)
    logger.info("plan exists after %s", str(after).lower())
    if not after:
        logger.error("full step plan failed: plan still missing after generation")
        return "failed"
    logger.info("full step plan succeeded")
    return "generated"


def _ensure_plans_for_dates(dates: list[str], force: bool = False) -> None:
    """範囲実行の前段: 不足している日だけ plan を補完する（既存は再利用・上書きしない）。

    force=True（--force-plan）のときは、既存があっても全日を再生成する。
    """
    logger.info("full range plan check started (force_plan=%s)", force)
    targets = list(dates) if force else [d for d in dates if not _plan_exists(d)]
    logger.info("plan targets: %s", targets)
    if not targets:
        return
    logger.info("plan auto-generation for range started")
    ok_all = True
    for d in targets:
        if _ensure_plan_for_date(d, force=force) == "failed":
            ok_all = False
    logger.info("plan auto-generation for range %s", "succeeded" if ok_all else "failed")


# 1回の範囲実行で許す最大本数（誤操作防止）
MAX_FULL_RANGE = 14


def _parse_full_args(arg: str) -> dict:
    """`/note full` の引数を解析する。

    対応: `YYYY-MM-DD`、`+HH:MM`、`Ndays`/`Nweeks`、`to YYYY-MM-DD`、
    `--dry-run/--prepare/--force/--force-plan/--debug/--stop-on-error`。
    返り値 dict: {error, dates[list], clock, dry_run, prepare, force, force_plan, debug, stop_on_error}
    error が None でなければ、それを Slack に返す（dates は無視）。
    """
    out = {"error": None, "dates": [], "clock": DEFAULT_SCHEDULE_TIME,
           "dry_run": False, "prepare": False, "force": False, "force_plan": False,
           "debug": False, "stop_on_error": False}
    pos: list[str] = []
    for tok in (arg or "").strip().split():
        if tok == "--dry-run":
            out["dry_run"] = True
        elif tok == "--prepare":
            out["prepare"] = True
        elif tok == "--force":
            out["force"] = True
        elif tok == "--force-plan":
            out["force_plan"] = True
        elif tok == "--debug":
            out["debug"] = True
        elif tok == "--stop-on-error":
            out["stop_on_error"] = True
        else:
            pos.append(tok)

    if not pos or not _valid_date(pos[0]):
        out["error"] = ("⚠️ 日付の形式が正しくありません。"
                        "`/note full YYYY-MM-DD [HH:MM]` の形で指定してください。")
        return out
    start = pos[0]

    end = None
    count = None
    i = 1
    while i < len(pos):
        t = pos[i]
        if t == "to" and i + 1 < len(pos):
            end = pos[i + 1]
            i += 2
            continue
        if TIME_RE.match(t):
            out["clock"] = t
            i += 1
            continue
        m = re.match(r"^(\d+)(day|days|week|weeks)?$", t)
        if m:
            n = int(m.group(1))
            count = n * 7 if (m.group(2) or "").startswith("week") else n
            i += 1
            continue
        out["error"] = f"⚠️ 解釈できない引数です: `{t}`"
        return out

    if not TIME_RE.match(out["clock"]):
        out["error"] = f"⚠️ 時刻の形式が正しくありません（`{out['clock']}`）。`HH:MM`（例 06:30）で指定してください。"
        return out

    # 日付リストの決定（to が優先）
    try:
        start_d = date.fromisoformat(start)
        if end is not None:
            if not _valid_date(end):
                out["error"] = f"⚠️ 終了日の形式が正しくありません（`{end}`）。"
                return out
            end_d = date.fromisoformat(end)
            if end_d < start_d:
                out["error"] = "⚠️ 終了日が開始日より前です。"
                return out
            ndays = (end_d - start_d).days + 1
        else:
            ndays = count if count is not None else 1
    except ValueError:
        out["error"] = "⚠️ 日付が不正です。"
        return out

    if ndays < 1:
        out["error"] = "⚠️ 日数は1以上で指定してください。"
        return out
    if ndays > MAX_FULL_RANGE:
        out["error"] = (f"⚠️ 一度に実行できるのは最大 {MAX_FULL_RANGE} 本までです"
                        f"（指定: {ndays} 本）。期間を分けて実行してください。")
        return out

    out["dates"] = [(start_d + timedelta(days=k)).isoformat() for k in range(ndays)]
    return out


def _full_run_at_str(target: str, clock: str) -> str:
    return f"{target} {clock}"


def _full_mark_skipped(result: dict, failed_step: str) -> dict:
    """失敗ステップ以降を skipped として埋め、結果を確定する。"""
    done = {s["name"] for s in result["steps"]}
    idx = _FULL_STEPS.index(failed_step)
    for name in _FULL_STEPS[idx + 1:]:
        if name not in done:
            result["steps"].append({"name": name, "status": "skipped", "message": "", "output": "", "error": ""})
    result["failed_step"] = failed_step
    result["ok"] = False
    logger.info("full pipeline completed: %s ok=False failed_step=%s", result["date"], failed_step)
    return result


def _full_dry_run_steps(target: str, clock: str, force: bool, prepare: bool) -> list[dict]:
    """--dry-run 用: 各ステップが「再生成」か「既存再利用」かと、対象ファイル有無を返す。"""
    led = _load_ledger().get(target, {})
    checks = [
        ("draft", DRAFTS_DIR / f"{target}.md"),
        ("image_prompt", IMAGE_PROMPTS_DIR / f"{target}.txt"),
        ("image_generation", IMAGES_DIR / f"{target}.png"),
    ]
    steps = []
    for name, path in checks:
        exists = path.exists()
        plan = "regenerate" if force or not exists else "reuse"
        steps.append({"name": name, "status": f"will {plan}",
                      "message": f"exists={exists}", "output": str(path.relative_to(ROOT_DIR)), "error": ""})
    has_url = bool(led.get("draft_url"))
    steps.append({"name": "save", "status": "will reuse url" if (has_url and not force) else "will save",
                  "message": f"draft_url={'yes' if has_url else 'no'}", "output": led.get("draft_url", ""), "error": ""})
    steps.append({"name": "schedule",
                  "status": "will prepare" if prepare else "will reserve",
                  "message": f"run_at={target} {clock} JST", "output": "", "error": ""})
    return steps


def run_full_pipeline(target: str, clock: str, *, force: bool = False, prepare: bool = False,
                      dry_run: bool = False, debug: bool = False, force_plan: bool = False) -> dict:
    """draft→image→generate-image→save→schedule を順に実行する統合パイプライン。

    既存の各 handler を再利用し、成果物（drafts/ image_prompts/ images/ と台帳の draft_url）が
    既にあれば再利用する（--force のときだけ再生成）。各ステップ成功時のみ次へ進む。
    返り値は構造化した dict（steps / ok / failed_step / title / draft_url / image_status / tags）。
    """
    run_at_str = _full_run_at_str(target, clock)
    result: dict = {
        "date": target, "run_at": run_at_str, "clock": clock,
        "prepare": prepare, "force": force, "dry_run": dry_run,
        "steps": [], "ok": False, "failed_step": None,
        "title": None, "draft_url": None, "image_status": None, "tags": [],
    }
    logger.info(
        "full pipeline started: %s run_at=%s force=%s prepare=%s dry_run=%s debug=%s",
        target, run_at_str, force, prepare, dry_run, debug,
    )

    if dry_run:
        result["steps"] = _full_dry_run_steps(target, clock, force, prepare)
        result["ok"] = True
        led = _load_ledger().get(target, {})
        result["title"] = led.get("title")
        result["draft_url"] = led.get("draft_url")
        logger.info("full pipeline completed (dry-run): %s", target)
        return result

    def add(name, status, output="", error=""):
        result["steps"].append({"name": name, "status": status, "message": "", "output": output, "error": error})
        logger.info("full step %s %s", name,
                    "succeeded" if status in ("ok", "skipped(reuse)", "reused", "prepared") else status)

    draft_path = DRAFTS_DIR / f"{target}.md"
    prompt_path = IMAGE_PROMPTS_DIR / f"{target}.txt"
    image_path = IMAGES_DIR / f"{target}.png"

    # 0) plan（無ければ自動生成。--force-plan のときは既存でも再生成）
    plan_status = _ensure_plan_for_date(target, force=force_plan)
    if plan_status == "failed":
        add("plan", "failed", error="plan auto-generation failed")
        return _full_mark_skipped(result, "plan")
    add("plan", "reused" if plan_status == "reused" else "ok")

    # 1) draft
    logger.info("full step draft started")
    if draft_path.exists() and not force:
        add("draft", "skipped(reuse)", output=f"drafts/{target}.md")
    else:
        handle_draft(target)
        if not draft_path.exists():
            add("draft", "failed", error="draft file not created")
            return _full_mark_skipped(result, "draft")
        add("draft", "ok", output=f"drafts/{target}.md")
    result["title"] = _load_ledger().get(target, {}).get("title")

    # 2) image prompt
    logger.info("full step image_prompt started")
    if prompt_path.exists() and not force:
        add("image_prompt", "skipped(reuse)", output=f"output/image_prompts/{target}.txt")
    else:
        handle_image(target)
        if not prompt_path.exists():
            add("image_prompt", "failed", error="image prompt not created")
            return _full_mark_skipped(result, "image_prompt")
        add("image_prompt", "ok", output=f"output/image_prompts/{target}.txt")

    # 3) image generation
    logger.info("full step image_generation started")
    if image_path.exists() and not force:
        add("image_generation", "skipped(reuse)", output=f"output/images/{target}.png")
    else:
        handle_generate_image(f"{target} --force" if force else target)
        if not image_path.exists():
            add("image_generation", "failed", error="image not generated")
            return _full_mark_skipped(result, "image_generation")
        add("image_generation", "ok", output=f"output/images/{target}.png")

    # 4) save（本文＋見出し画像）
    logger.info("full step save started")
    led = _load_ledger().get(target, {})
    if led.get("draft_url") and not force:
        result["draft_url"] = led.get("draft_url")
        result["image_status"] = led.get("image_status")
        add("save", "skipped(reuse)", output=led.get("draft_url", ""))
    else:
        handle_save(target)
        led = _load_ledger().get(target, {})
        result["draft_url"] = led.get("draft_url")
        result["image_status"] = led.get("image_status")
        if led.get("status") != "saved_to_note" or not led.get("draft_url"):
            add("save", "failed", error="note save failed")
            return _full_mark_skipped(result, "save")
        # 安全制約: 見出し画像があるのにアップロード失敗なら schedule へ進まない
        if image_path.exists() and led.get("image_status") != "uploaded":
            add("save", "failed", output=led.get("draft_url", ""),
                error="header image upload failed (body saved)")
            return _full_mark_skipped(result, "save")
        add("save", "ok", output=led.get("draft_url", ""))

    # 5) schedule
    logger.info("full step schedule started")
    flags = f"{target} {clock}"
    if prepare:
        flags += " --prepare"
    if debug:
        flags += " --debug"
    handle_schedule(flags)
    led = _load_ledger().get(target, {})
    result["tags"] = led.get("tags", []) or []
    st = led.get("status")
    if st == "scheduled_to_note":
        add("schedule", "ok", output=run_at_str)
        result["ok"] = True
    elif st == "schedule_prepared":
        add("schedule", "prepared", output=run_at_str)
        result["ok"] = True
    elif led.get("note_status") == "schedule_uncertain":
        # 予約投稿ボタンは押したが完了確認が取れなかった。二重操作を避けるため、
        # ここで止める（範囲実行でも次の日付へ進む前に確実に止まる）。
        add("schedule", "uncertain", output=run_at_str,
            error="reservation clicked but completion unconfirmed")
        return _full_mark_skipped(result, "schedule")
    else:
        add("schedule", "failed", error=led.get("note_status", "schedule failed"))
        return _full_mark_skipped(result, "schedule")

    logger.info("full pipeline completed: %s ok=%s", target, result["ok"])
    return result


_FULL_STATUS_MARK = {
    "ok": "✅", "skipped(reuse)": "♻️", "reused": "reused", "prepared": "🟡",
    "uncertain": "⚠️", "skipped": "⏭️", "failed": "❌",
}
_FULL_STEP_LABEL = {
    "plan": "plan", "draft": "draft", "image_prompt": "image prompt",
    "image_generation": "image generation", "save": "note save", "schedule": "schedule",
}


def _format_full_result(result: dict) -> str:
    """run_full_pipeline の結果を Slack 向けメッセージに整形する。"""
    target = result["date"]
    if result["dry_run"]:
        lines = [f"🧪 *dry-run* — /note full {target}（API・note アクセスはしません）", ""]
        for s in result["steps"]:
            extra = f" — {s['message']}" if s.get("message") else ""
            out = f" `{s['output']}`" if s.get("output") else ""
            lines.append(f"• {_FULL_STEP_LABEL.get(s['name'], s['name'])}: {s['status']}{extra}{out}")
        lines.append("")
        lines.append(f"予約予定: *{result['run_at']}*（日本標準時）")
        lines.append(f"実行は `/note full {target}` で開始できます。")
        return "\n".join(lines)

    step_lines = []
    for s in result["steps"]:
        mark = _FULL_STATUS_MARK.get(s["status"], s["status"])
        step_lines.append(f"{_FULL_STEP_LABEL.get(s['name'], s['name'])}: {mark}")

    if result["ok"]:
        tag_line = hashtags_mod.format_tags(result.get("tags") or [])
        head = "✅ */note full 完了*"
        if result["prepare"]:
            head = "🟡 */note full 完了（schedule は prepare のみ・最終投稿は未実行）*"
        body = [
            head,
            f"日付: {target}",
            f"タイトル: {result.get('title') or '（不明）'}",
        ]
        if result.get("draft_url"):
            body.append(f"note: {result['draft_url']}")
        body.append(f"画像: {result.get('image_status') or '(なし)'}")
        body.append(f"予約日時: {result['run_at']} JST")
        if tag_line:
            body.append(f"タグ: {tag_line}")
        body.append("")
        body.extend(step_lines)
        return "\n".join(body)

    # 失敗
    failed = result.get("failed_step")
    lines = [f"⚠️ */note full failed at {_FULL_STEP_LABEL.get(failed, failed)}*", f"日付: {target}", ""]
    lines.extend(step_lines)
    lines.append("")
    sched_step = next((s for s in result["steps"] if s["name"] == "schedule"), None)
    if failed == "plan":
        lines.append("reason: 対象日のplanを自動生成できませんでした")
        lines.append("次に試すこと: `/note plan 14days`")
    elif failed == "schedule" and sched_step and sched_step["status"] == "uncertain":
        lines.append(
            "⚠️ 予約投稿ボタンは押しましたが、完了確認が取れませんでした。"
            f"note上で状態を確認してください — {target}"
        )
        lines.append("再実行は二重操作になりうるため、まず note 側の状態を確認してください。")
    else:
        lines.append("ログを確認してください: `logs/slack_bot.log`")
    return "\n".join(lines)


def _full_dry_run_report(dates: list[str], clock: str, force: bool) -> str:
    """--dry-run: 対象日付・本数・予約時刻・各日の既存成果物状態を返す（API/note 非接触）。"""
    led_all = _load_ledger()
    lines = [
        "🧪 */note full dry-run*",
        f"対象: {dates[0]}〜{dates[-1]}（{len(dates)}本）",
        f"予約時刻: 各日 {clock} JST（日本標準時）",
        f"再生成: {'する（--force / plan は既存優先）' if force else 'しない（既存は再利用）'}",
        "実行予定ステップ: plan → draft → image → generate-image → save → schedule",
        "（plan が無い日は自動生成します。dry-run では生成しません）",
        "",
    ]
    for d in dates:
        led = led_all.get(d, {})
        plan = "planあり" if _plan_exists(d) else "planなし"
        draft = "draftあり" if (DRAFTS_DIR / f"{d}.md").exists() else "draftなし"
        img = "imageあり" if (IMAGES_DIR / f"{d}.png").exists() else "imageなし"
        url = "note URLあり" if led.get("draft_url") else "note URLなし"
        sched = "schedule済" if led.get("status") == "scheduled_to_note" else "schedule未"
        lines.append(f"{d}: {plan} / {draft} / {img} / {url} / {sched}")
    lines.append("")
    lines.append("実行は `--dry-run` を外して再実行してください。")
    return "\n".join(lines)


def _format_full_range_summary(results: list[dict], dates: list[str], clock: str,
                               stopped: bool) -> str:
    """範囲実行の最終サマリーを整形する。"""
    succ = [r for r in results if r.get("ok")]
    fail = [r for r in results if not r.get("ok")]
    head = "✅ */note full 完了*" if not fail else "⚠️ */note full 完了（一部失敗）*"
    lines = [
        head,
        f"対象: {dates[0]}〜{dates[-1]}（{len(dates)}本）",
        f"成功: {len(succ)} / 失敗: {len(fail)}",
        f"予約時刻: 各日 {clock} JST",
    ]
    if stopped:
        lines.append("（--stop-on-error により途中で停止しました）")
    if fail:
        lines.append("失敗:")
        for r in fail:
            step = _FULL_STEP_LABEL.get(r.get("failed_step"), r.get("failed_step"))
            err = ""
            for s in r.get("steps", []):
                if s["name"] == r.get("failed_step") and s.get("error"):
                    err = f" {s['error']}"
                    break
            lines.append(f"- {r['date']}: failed at {step}{err}")
    if succ:
        lines.append("")
        lines.append("予約済み:")
        for r in succ[:5]:
            lines.append(f"- {r['date']}: {r.get('draft_url') or '(URL不明)'}")
        if len(succ) > 5:
            lines.append(f"… 他 {len(succ) - 5} 件（詳細は `logs/slack_bot.log`）")
    return "\n".join(lines)


def handle_full(arg: str) -> str:
    parsed = _parse_full_args(arg)
    if parsed["error"]:
        return parsed["error"]

    dates = parsed["dates"]
    clock = parsed["clock"]
    dry_run, prepare = parsed["dry_run"], parsed["prepare"]
    force, debug, stop_on_error = parsed["force"], parsed["debug"], parsed["stop_on_error"]
    force_plan = parsed["force_plan"]

    # 範囲実行では --prepare を禁止（各記事で公開設定画面に止めると後続に影響するため）
    if len(dates) > 1 and prepare:
        return ("⚠️ 範囲実行では `--prepare` は未対応です。"
                "単日で確認するか、`--dry-run` を使用してください。")

    # dry-run は単日・範囲とも API/note に触れずに点検
    if dry_run:
        return _full_dry_run_report(dates, clock, force)

    # 単日: 詳細レポート
    if len(dates) == 1:
        try:
            result = run_full_pipeline(
                dates[0], clock, force=force, prepare=prepare, dry_run=False, debug=debug,
                force_plan=force_plan,
            )
        except Exception as e:
            return _fail(dates[0], "/note full", e)
        return _format_full_result(result)

    # 範囲: 日付順に逐次実行（並列はしない）
    logger.info("full range started: %s〜%s (%d本)", dates[0], dates[-1], len(dates))
    # 先に不足日の plan をまとめて補完（既存は再利用・上書きしない）。各日の plan step は reuse になる。
    try:
        _ensure_plans_for_dates(dates, force=force_plan)
    except Exception as e:  # noqa: BLE001  個別日の plan step 側でも再試行されるため握り潰す
        logger.error("range plan pre-pass error: %s", redact_secrets(str(e)))
    results: list[dict] = []
    fails = 0
    stopped = False
    for idx, d in enumerate(dates, 1):
        logger.info("full item started: %s", d)
        try:
            r = run_full_pipeline(d, clock, force=force, prepare=False, dry_run=False, debug=debug)
        except Exception as e:
            logger.error("full pipeline crashed: %s %s", d, redact_secrets(str(e)))
            r = {"date": d, "ok": False, "failed_step": "save", "steps": [], "run_at": f"{d} {clock}"}
        if not r.get("ok"):
            fails += 1
            # 失敗ステップ・理由を台帳に記録
            err = ""
            for s in r.get("steps", []):
                if s["name"] == r.get("failed_step"):
                    err = s.get("error", "")
                    break
            update_status(d, "error", failed_step=r.get("failed_step"),
                          error_message=redact_secrets(err)[:200])
        logger.info("full item completed: %s ok=%s", d, r.get("ok"))
        logger.info("進捗: %d/%d 完了, %d件失敗", idx, len(dates), fails)
        results.append(r)
        if not r.get("ok") and stop_on_error:
            stopped = True
            break
    logger.info("full range completed: success=%d fail=%d", len(dates) - fails, fails)
    return _format_full_range_summary(results, dates, clock, stopped)


# ───────────────────────── /note image ─────────────────────────

def handle_image(arg: str) -> str:
    """drafts/<date>.md から note 見出し画像用の画像生成プロンプトを作る。

    画像生成・note アクセスはしない。output/image_prompts/<date>.txt を作るだけ。
    `--force` は受け付けるが、プロンプトは常に再生成するため挙動は変わらない（互換用）。
    """
    # `--force` を取り除いてから日付を取り出す（順序はどちらでも可）。
    rest = [tok for tok in (arg or "").strip().split() if tok != "--force"]
    target = rest[0] if rest else ""
    if not _valid_date(target):
        return "⚠️ 日付の形式が正しくありません。`/note image YYYY-MM-DD` の形で指定してください。"

    draft_path = DRAFTS_DIR / f"{target}.md"
    if not draft_path.exists():
        return (
            f"⚠️ {target} の下書きが見つかりません（`drafts/{target}.md`）。\n"
            f"先に `/note draft {target}` を実行してください。"
        )

    try:
        # タイトルは既存ロジックで抽出し、本文はメタデータ・タイトル行を除いて使う
        from scripts.publish_drafts_to_note import parse_markdown

        raw = draft_path.read_text(encoding="utf-8")
        title, _ = parse_markdown(raw)
        body = prepare_body_for_note(raw)
        if not body:
            return f"⚠️ {target} の下書きに本文がありません。"

        client, model = _client_model()
        prompt_text = image_prompt_mod.generate_image_prompt(client, model, title, body)

        out_path = IMAGE_PROMPTS_DIR / f"{target}.txt"
        image_prompt_mod.save_image_prompt(prompt_text, out_path)
    except Exception as e:
        return _fail(target, "画像プロンプト生成", e)

    update_status(
        target, "image_prompt_ready",
        image_prompt_path=str(out_path.relative_to(ROOT_DIR)),
    )
    logger.info("image prompt generated: %s (%d chars)", target, len(prompt_text))

    return "\n".join([
        f"🎨 *画像プロンプトを生成しました* — {target}",
        f"（画像生成はまだ行っていません / note にもアクセスしていません）",
        "",
        prompt_text,
        "",
        f"保存先: `{out_path.relative_to(ROOT_DIR)}`",
    ])


# ───────────────────────── /note generate-image ─────────────────────────

def handle_generate_image(arg: str) -> str:
    """output/image_prompts/<date>.txt から note 見出し用の実画像を生成する。

    画像生成のみ。note へのアクセス・下書き保存・投稿予約は一切しない。
    出力は output/images/<date>.png の1枚だけ。
    """
    # `--force` を取り除いてから日付を取り出す（順序はどちらでも可）。
    force = False
    rest: list[str] = []
    for tok in (arg or "").strip().split():
        if tok == "--force":
            force = True
        else:
            rest.append(tok)
    target = rest[0] if rest else ""

    if not _valid_date(target):
        return "⚠️ 日付の形式が正しくありません。`/note generate-image YYYY-MM-DD` の形で指定してください。"

    prompt_path = IMAGE_PROMPTS_DIR / f"{target}.txt"
    if not prompt_path.exists():
        return (
            f"⚠️ {target} の画像プロンプトが見つかりません（`output/image_prompts/{target}.txt`）。\n"
            f"先に `/note image {target}` を実行してください。"
        )

    image_path = IMAGES_DIR / f"{target}.png"
    if image_path.exists() and not force:
        return (
            f"⚠️ {target} の画像は既にあります（`output/images/{target}.png`）。\n"
            f"上書きするには `/note generate-image {target} --force` を実行してください。"
        )

    try:
        prompt_text = prompt_path.read_text(encoding="utf-8").strip()
        if not prompt_text:
            return f"⚠️ {target} の画像プロンプトが空です。`/note image {target}` をやり直してください。"

        # OpenAI 画像生成API（横長 1536x1024）。既存の generate_header_image を再利用。
        header_image_mod.generate_header_image(prompt_text, image_path)
    except Exception as e:
        return _fail(target, "画像生成", e)

    update_status(
        target, "image_ready",
        image_path=str(image_path.relative_to(ROOT_DIR)),
    )
    logger.info("image generated: %s -> %s", target, image_path.relative_to(ROOT_DIR))

    preview = prompt_text[:120] + ("…" if len(prompt_text) > 120 else "")
    return "\n".join([
        f"🖼️ *見出し画像を生成しました* — {target}",
        "（note へのアクセス・下書き保存はしていません）",
        "",
        f"保存先: `output/images/{target}.png`",
        "",
        "*使用プロンプト（冒頭）*",
        f"> {preview}",
        "",
        f"`/note status` ではこの日付が image_ready になります。",
    ])


# ───────────────────────── /note status ─────────────────────────

def _collect_dates() -> list[str]:
    dates: set[str] = set()
    if PLANS_DIR.exists():
        import json

        for f in PLANS_DIR.glob("*_*days.json"):
            try:
                payload = json.loads(f.read_text(encoding="utf-8"))
                for e in payload.get("plan", []):
                    if e.get("date"):
                        dates.add(e["date"])
            except Exception:
                continue
    if DRAFTS_DIR.exists():
        for f in DRAFTS_DIR.glob("*.md"):
            if _valid_date(f.stem):
                dates.add(f.stem)
    dates.update(d for d in _load_ledger().keys() if _valid_date(d))
    return sorted(dates)


def _effective_status(target: str, ledger: dict[str, Any]) -> str:
    led = ledger.get(target, {})
    led_status = led.get("status")

    if led_status == "error":
        return "error"
    if led_status == "scheduled_to_note":
        return "scheduled_to_note"
    if led_status == "saved_to_note":
        return "saved_to_note"

    # 実画像 PNG が出力済みのときだけ image_ready とみなす。
    # （image_prompts/*.txt は「プロンプト」段階なので image_ready にはしない）
    if (IMAGES_DIR / f"{target}.png").exists():
        return "image_ready"
    # 見出し画像のプロンプト(.txt)だけ出来ている段階
    if (IMAGE_PROMPTS_DIR / f"{target}.txt").exists():
        return "image_prompt_ready"
    if (DRAFTS_DIR / f"{target}.md").exists():
        return "drafted"
    if led_status == "planned" or _in_plan(target):
        return "planned"
    return led_status or "unknown"


def _in_plan(target: str) -> bool:
    return load_plan_entry(get_config()["data_dir"], target) is not None


_STATUS_EMOJI = {
    "planned": "🗓️",
    "drafted": "📝",
    "reviewed": "🔎",
    "image_prompt_ready": "🎨",
    "image_ready": "🖼️",
    "saved_to_note": "✅",
    "scheduled_to_note": "📅",
    "error": "⚠️",
    "unknown": "❔",
}


def handle_status(arg: str = "") -> str:
    ledger = _load_ledger()
    dates = _collect_dates()
    if not dates:
        return "まだ記事がありません。`/note plan 14days` から始めてください。"

    lines = ["📊 *記事ステータス一覧*", ""]
    counts: dict[str, int] = {}
    for d in dates:
        st = _effective_status(d, ledger)
        counts[st] = counts.get(st, 0) + 1
        emoji = _STATUS_EMOJI.get(st, "❔")
        title = ledger.get(d, {}).get("title", "")
        suffix = f" — {title}" if title else ""
        lines.append(f"{emoji} `{d}` *{st}*{suffix}")

    summary = " / ".join(f"{k}:{v}" for k, v in counts.items())
    lines.append("")
    lines.append(f"_合計 {len(dates)} 件_  ({summary})")
    return "\n".join(lines)


# ───────────────────────── ディスパッチ ─────────────────────────

_HANDLERS = {
    "plan": handle_plan,
    "draft": handle_draft,
    "save": handle_save,
    "schedule": handle_schedule,
    "full": handle_full,
    "autopilot": handle_full,  # /note full の別名
    "image": handle_image,
    "generate-image": handle_generate_image,
    "status": handle_status,
}


def dispatch(text: str) -> str:
    """`/note <sub> <arg...>` の text を受け取り、結果メッセージを返す。"""
    tokens = (text or "").strip().split()
    if not tokens:
        return _help_text()
    sub = tokens[0].lower()
    arg = " ".join(tokens[1:])

    if sub in ("help", "-h", "--help"):
        return _help_text()
    if sub not in ALLOWED:
        logger.warning("rejected non-whitelisted subcommand: %r", sub)
        return f"⚠️ `{sub}` は許可されていないコマンドです。\n" + _help_text()

    try:
        return _HANDLERS[sub](arg)
    except Exception as e:  # ハンドラ内で拾えなかった保険
        return _fail(None, f"コマンド {sub}", e)


def ack_message(text: str) -> str:
    """Slack への即時 ack 文言を返す（重い `full`/`autopilot` だけ専用メッセージ）。"""
    tokens = (text or "").strip().split()
    sub = tokens[0].lower() if tokens else ""
    if sub in ("full", "autopilot"):
        try:
            parsed = _parse_full_args(" ".join(tokens[1:]))
            dates = parsed.get("dates") or []
        except Exception:  # noqa: BLE001
            dates = []
        if len(dates) > 1:
            return (f"🚀 /note full を開始しました。対象: {dates[0]}〜{dates[-1]}"
                    f"（{len(dates)}本）。テーマ計画〜予約投稿まで実行します。")
        if dates:
            return f"🚀 {dates[0]} のテーマ計画〜予約投稿を開始しました。完了まで数分かかります。"
        return "🚀 /note full を開始しました。完了まで時間がかかります。"
    return "🛠️ 受け付けました。処理して結果を返信します…"


def _help_text() -> str:
    return (
        "*使えるコマンド*\n"
        "• `/note full YYYY-MM-DD [HH:MM]` — 1日分の記事生成から予約投稿まで実行\n"
        "• `/note full YYYY-MM-DD 14days [HH:MM]` — 指定日から14日分を一括実行\n"
        "• `/note full YYYY-MM-DD to YYYY-MM-DD [HH:MM]` — 指定範囲を一括実行（最大14本。`--dry-run/--force/--force-plan/--stop-on-error`）\n"
        "• `/note plan 14days` — 今日以降のテーマ計画を生成（既存があれば上書きせず、再生成は `--force`）\n"
        "• `/note plan YYYY-MM-DD 14days --force` — 開始日を指定してテーマ計画を再生成\n"
        "• `/note draft YYYY-MM-DD` — その日の本文を生成（drafts/ に保存）\n"
        "• `/note save YYYY-MM-DD` — note に下書き保存（公開はしません）\n"
        "• `/note save YYYY-MM-DD --dry-run` — 保存せず対象下書きを点検\n"
        "• `/note schedule YYYY-MM-DD [HH:MM]` — タグを付けて予約投稿（既定 06:30 JST・即時公開しません）\n"
        "• `/note schedule YYYY-MM-DD --dry-run` — 予約対象・タグ・予約日時だけ確認\n"
        "• `/note schedule YYYY-MM-DD --prepare` — タグと予約日時まで入力し最終ボタンは押さない\n"
        "• `/note schedule YYYY-MM-DD --debug` — 各ステップのスクショ/HTML/詳細ログを保存（まず `--prepare --debug` 推奨）\n"
        "• `/note image YYYY-MM-DD` — 見出し画像用の画像生成プロンプトを作成\n"
        "• `/note generate-image YYYY-MM-DD` — プロンプトから実画像を生成（note保存はしません）\n"
        "• `/note status` — 各記事の状態を一覧表示"
    )
