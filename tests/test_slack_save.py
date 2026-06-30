"""`/note save`（実保存・dry-run）の挙動テスト。

note やブラウザには触れず、save_jobs_to_note を差し替えて
「note に渡る本文」を捕まえて検証する。
pytest が無くても `python tests/test_slack_save.py` で実行できる。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.publish_drafts_to_note as pub
from src import slack_commands as sc

# 過去の固定日付（実データと衝突しないよう、テスト専用の日付を使う）
TEST_DATE = "1999-12-31"
DRAFT_TEXT = (
    "<!-- date: 1999-12-31 -->\n"
    "<!-- theme: テスト用テーマ -->\n"
    "<!-- tone: dialogue_focused -->\n"
    "<!-- titles: 【短編小説】テスト / 【短編小説】予備 -->\n"
    "# 【短編小説】テスト\n"
    "\n"
    "外は雨だった。彼は手を止めた。\n"
    "\n"
    "「あの、すみません」\n"
    "\n"
    "「なに」\n"
)


def _write_draft():
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    path = sc.DRAFTS_DIR / f"{TEST_DATE}.md"
    path.write_text(DRAFT_TEXT, encoding="utf-8")
    return path


def _cleanup(path: Path):
    if path.exists():
        path.unlink()


def test_save_passes_clean_body_to_note():
    path = _write_draft()
    captured = {}

    def fake_save_jobs_to_note(jobs, headless=False, log=None):
        captured["jobs"] = jobs
        return [{"date": jobs[0]["date"], "note_status": "saved",
                 "draft_url": "https://editor.note.com/notes/xxx/edit/"}]

    orig = pub.save_jobs_to_note
    pub.save_jobs_to_note = fake_save_jobs_to_note
    try:
        msg = sc.handle_save(TEST_DATE)
    finally:
        pub.save_jobs_to_note = orig
        _cleanup(path)

    body = captured["jobs"][0]["body"]
    # note に渡る本文にメタデータコメントが含まれない
    assert "<!--" not in body and "-->" not in body
    # 本文冒頭が <!-- date: で始まらない
    assert not body.lstrip().startswith("<!--")
    assert body.lstrip().startswith("外は雨")
    # 段落が空行で分かれている
    assert "\n\n" in body
    # 保存成功メッセージが返る（既存挙動を維持）
    assert "保存しました" in msg


def test_dry_run_reports_clean_metrics():
    path = _write_draft()
    try:
        msg = sc.handle_save(f"{TEST_DATE} --dry-run")
    finally:
        _cleanup(path)

    assert "dry-run" in msg
    assert "metadata stripped: yes" in msg
    assert "paragraph count:" in msg
    assert "raw body length:" in msg
    assert "cleaned body length:" in msg
    assert "body preview" in msg
    # プレビュー本文にメタデータが出ない
    assert "<!--" not in msg
    # 実保存していないことを明示
    assert "実保存は未実行" in msg


class _FakeEditor:
    def __init__(self, events):
        self.events = events

    def click(self, timeout=None):
        self.events.append(("click",))

    def press(self, key):
        self.events.append(("press", key))

    def type(self, text, delay=None):
        self.events.append(("type", text))


class _FakePageMin:
    def wait_for_timeout(self, ms):
        pass


def test_type_body_double_enter_between_paragraphs():
    # 段落間（\n\n）は Enter を2回、段落内の改行（\n）は Shift+Enter で入力する
    events: list = []
    pub.type_body(_FakePageMin(), _FakeEditor(events), "一段落目。\n二行目。\n\n二段落目。")
    keys = [e[1] for e in events if e[0] == "press"]
    # Enter が2回連続する箇所がある（段落間の空段落）
    assert any(keys[i] == "Enter" and keys[i + 1] == "Enter" for i in range(len(keys) - 1))
    # 段落内の単一改行は Shift+Enter
    assert "Shift+Enter" in keys
    # 本文テキストが入力されている
    typed = "".join(e[1] for e in events if e[0] == "type")
    assert "一段落目。" in typed and "二行目。" in typed and "二段落目。" in typed


def test_save_rejects_bad_date():
    # 既存挙動：日付形式が不正なら保存に進まない
    msg = sc.handle_save("not-a-date")
    assert "日付の形式" in msg


def test_save_reports_missing_draft():
    # 既存挙動：draft が無ければ案内を返す
    msg = sc.handle_save("2000-01-01")
    assert "下書きが見つかりません" in msg


def test_dispatch_routes_save_and_keeps_other_subcommands():
    # plan/draft/status のルーティングを壊していない
    assert "save" in sc.ALLOWED
    assert set(("plan", "draft", "save", "status")) <= set(sc.ALLOWED)
    # status は引数なしでも落ちない（既存挙動）
    out = sc.dispatch("status")
    assert isinstance(out, str) and out


def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
