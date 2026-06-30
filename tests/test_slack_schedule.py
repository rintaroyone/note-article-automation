"""`/note schedule`（予約投稿）の挙動テスト。

note やブラウザには触れず、schedule_post_to_note / _drive_schedule を差し替え・
Fake page で検証する。pytest 無しでも `python tests/test_slack_schedule.py` で実行可。
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.publish_drafts_to_note as pub
from src import slack_commands as sc
from src import hashtags as hashtags_mod

TEST_DATE = "2031-06-20"
DRAFT_TEXT = (
    "<!-- date: 2031-06-20 -->\n"
    "<!-- tone: quiet_daily -->\n"
    "# 【短編小説】フライパンを煮る\n"
    "\n"
    "雨の日だった。中華料理屋の厨房で、祖母がフライパンを火にかけた。\n"
    "\n"
    "「焦げるよ」と私は言った。\n"
)
DRAFT_URL = "https://editor.note.com/notes/abcdef/edit/"


def _write_draft() -> Path:
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    p = sc.DRAFTS_DIR / f"{TEST_DATE}.md"
    p.write_text(DRAFT_TEXT, encoding="utf-8")
    return p


def _set_ledger_url(url=DRAFT_URL):
    ledger = sc._load_ledger()
    ledger[TEST_DATE] = {"status": "saved_to_note", "title": "【短編小説】フライパンを煮る",
                         "draft_url": url}
    sc._save_ledger(ledger)


def _cleanup(*paths: Path):
    for p in paths:
        if p and p.exists():
            p.unlink()
    ledger = sc._load_ledger()
    if TEST_DATE in ledger:
        del ledger[TEST_DATE]
        sc._save_ledger(ledger)


# ───────────────────────── hashtags（純粋関数） ─────────────────────────

def test_required_tags_always_present():
    tags = hashtags_mod.build_tags("特に手がかりのない無地の文章。", "無題")
    for req in hashtags_mod.REQUIRED_TAGS:
        assert req in tags


def test_extra_tags_from_content_one_or_two():
    extra = hashtags_mod.suggest_extra_tags("雨の日の商店街を歩いた。", "")
    assert 1 <= len(extra) <= 2
    assert "雨の日" in extra or "商店街" in extra
    # 必須タグと重複しない
    assert not (set(extra) & set(hashtags_mod.REQUIRED_TAGS))


def test_format_tags_prefixes_hash():
    out = hashtags_mod.format_tags(["短編小説", "雨の日"])
    assert out == "#短編小説 #雨の日"


# ───────────────────────── Slack ルーティング・引数 ─────────────────────────

def test_schedule_in_allowed_and_handlers():
    assert "schedule" in sc.ALLOWED
    assert "schedule" in sc._HANDLERS
    # 既存サブコマンドを壊していない
    assert set(("plan", "draft", "save", "image", "generate-image", "status")) <= set(sc.ALLOWED)


def test_parse_defaults_to_0630():
    target, clock, dry, prep, debug = sc._parse_schedule_args("2031-06-20")
    assert (target, clock, dry, prep, debug) == ("2031-06-20", "06:30", False, False, False)


def test_parse_explicit_time_and_flags():
    assert sc._parse_schedule_args("2031-06-20 07:15")[1] == "07:15"
    assert sc._parse_schedule_args("2031-06-20 --dry-run")[2] is True
    assert sc._parse_schedule_args("2031-06-20 06:30 --prepare")[3] is True


def test_parse_accepts_debug_with_prepare():
    target, clock, dry, prep, debug = sc._parse_schedule_args("2031-06-20 06:30 --prepare --debug")
    assert (target, clock) == ("2031-06-20", "06:30")
    assert prep is True and debug is True and dry is False
    # --debug 単体も受け取れる
    assert sc._parse_schedule_args("2031-06-20 --debug")[4] is True


def test_schedule_rejects_bad_date():
    assert "日付の形式" in sc.handle_schedule("not-a-date")


def test_schedule_rejects_bad_time():
    draft = _write_draft()
    _set_ledger_url()
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} 99:99")
    finally:
        _cleanup(draft)
    assert "時刻の形式" in msg


def test_schedule_requires_draft_url():
    draft = _write_draft()
    # 台帳に draft_url を入れない
    try:
        msg = sc.handle_schedule(TEST_DATE)
    finally:
        _cleanup(draft)
    assert "note 下書き URL" in msg and "/note save" in msg


def test_dry_run_does_not_access_note():
    draft = _write_draft()
    _set_ledger_url()
    called = {"sched": False}

    def fake(*a, **k):
        called["sched"] = True
        return {"schedule_status": "scheduled"}

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} --dry-run")
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert called["sched"] is False           # note にアクセスしない
    assert "dry-run" in msg
    assert "06:30" in msg                      # 既定時刻
    assert "日本標準時" in msg
    # 必須タグと内容由来タグが提示される
    assert "#短編小説" in msg
    assert ("#雨の日" in msg) or ("#中華料理屋" in msg)


def test_schedule_success_message_and_passes_args():
    draft = _write_draft()
    _set_ledger_url()
    captured = {}

    def fake(draft_url, title, tags, run_at, **k):
        captured.update(url=draft_url, title=title, tags=list(tags),
                        run_at=run_at, finalize=k.get("finalize"))
        return {"schedule_status": "scheduled", "tags_failed": []}

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} 06:30")
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert captured["url"] == DRAFT_URL
    assert captured["finalize"] is True
    assert isinstance(captured["run_at"], datetime)
    assert captured["run_at"].hour == 6 and captured["run_at"].minute == 30
    # 必須タグが渡っている
    for req in hashtags_mod.REQUIRED_TAGS:
        assert req in captured["tags"]
    # Slack 返信
    assert "予約投稿を設定しました" in msg
    assert f"{TEST_DATE} 06:30" in msg
    assert "Tags: #短編小説" in msg


def test_prepare_passes_finalize_false():
    draft = _write_draft()
    _set_ledger_url()
    captured = {}

    def fake(draft_url, title, tags, run_at, **k):
        captured["finalize"] = k.get("finalize")
        return {"schedule_status": "prepared", "tags_failed": []}

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} --prepare")
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert captured["finalize"] is False
    assert "予約投稿設定画面まで準備しました" in msg
    assert "最終予約投稿は未実行です" in msg


def test_schedule_unconfirmed_returns_safe_message():
    draft = _write_draft()
    _set_ledger_url()

    def fake(*a, **k):
        return {"schedule_status": "datetime_unconfirmed", "tags_failed": []}

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(TEST_DATE)
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert "下書きのまま" in msg
    assert "logs/slack_bot.log" in msg


def test_schedule_uncertain_returns_check_note_message():
    """ボタンは押したが完了確認が取れない → uncertain（再実行＝二重操作の警告）。"""
    draft = _write_draft()
    _set_ledger_url()

    def fake(*a, **k):
        return {"schedule_status": "schedule_uncertain", "tags_failed": [],
                "final_clicked": True}

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(TEST_DATE)
        led = sc._load_ledger().get(TEST_DATE, {})
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert "予約投稿ボタンは押しましたが、完了確認が取れませんでした" in msg
    assert "note上で状態を確認してください" in msg
    assert TEST_DATE in msg
    # 単純な failed ではなく uncertain として台帳に残す
    assert led.get("note_status") == "schedule_uncertain"


def test_debug_flag_passed_and_summary_returned():
    draft = _write_draft()
    _set_ledger_url()
    captured = {}

    def fake(draft_url, title, tags, run_at, **k):
        captured["debug"] = k.get("debug")
        captured["finalize"] = k.get("finalize")
        return {
            "schedule_status": "prepared", "tags_failed": [],
            "debug_dir": "data/note_session/schedule_debug/2031-06-20",
            "step": "find_reservation_button",
            "datetime_confirmed": True, "reservation_button_found": True,
            "final_clicked": False,
        }

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} 06:30 --prepare --debug")
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert captured["debug"] is True
    assert captured["finalize"] is False        # --prepare
    assert "schedule debug completed" in msg
    assert "data/note_session/schedule_debug/2031-06-20" in msg
    assert "datetime_verified: true" in msg
    assert "reservation_button_found: true" in msg
    assert "final_clicked: false" in msg


def test_debug_reservation_missing_reason_in_reply():
    draft = _write_draft()
    _set_ledger_url()

    def fake(draft_url, title, tags, run_at, **k):
        return {
            "schedule_status": "reservation_button_missing", "tags_failed": [],
            "debug_dir": "data/note_session/schedule_debug/2031-06-20",
            "step": "find_reservation_button",
            "datetime_confirmed": True, "reservation_button_found": False,
            "final_clicked": False,
        }

    orig = pub.schedule_post_to_note
    pub.schedule_post_to_note = fake
    try:
        msg = sc.handle_schedule(f"{TEST_DATE} 06:30 --debug")
    finally:
        pub.schedule_post_to_note = orig
        _cleanup(draft)

    assert "schedule debug failed" in msg
    assert "reservation_button_found: false" in msg
    assert "final_clicked: false" in msg
    # 失敗ステップ（理由）が分かる
    assert "find_reservation_button" in msg
    assert "reservation_button_missing" in msg


# ───────── _drive_schedule を Fake page で検証（最終ボタンの安全制約） ─────────


class _SLocator:
    def __init__(self, page, kind):
        self._page = page
        self._kind = kind

    @property
    def first(self):
        return self

    def nth(self, i):
        return self

    def count(self):
        return 1 if self._page._present(self._kind) else 0

    def is_visible(self):
        return self._page._present(self._kind)

    def inner_text(self):
        return ""

    def get_attribute(self, name):
        return None

    def bounding_box(self):
        return {"x": 500, "y": 400}

    def click(self, timeout=None):
        self._page._on_click(self._kind)

    def fill(self, value):
        self._page.sink.setdefault("filled", {})[self._kind] = value

    def type(self, text, delay=None):
        if self._kind == "hashtag":
            self._page.sink.setdefault("entered_tags", []).append(text)

    def select_option(self, label=None, **k):
        self._page.sink["time_selected"] = label

    def scroll_into_view_if_needed(self, timeout=None):
        pass


class _SchedKeyboard:
    def __init__(self, sink):
        self._sink = sink

    def press(self, key):
        self._sink.setdefault("keys", []).append(key)


class _SchedMouse:
    def __init__(self, sink):
        self._sink = sink

    def move(self, x, y):
        self._sink["hovered"] = (x, y)

    def click(self, x, y):
        self._sink.setdefault("mouse_clicks", []).append((x, y))
        # 座標クリックは「現在の探索文脈」のセル選択として扱う
        ctx = self._sink.get("_ctx")
        if ctx == "day":
            self._sink["day_selected"] = True
            self._sink["day_clicked"] = True
        elif ctx == "time":
            self._sink["time_selected_ok"] = True
            self._sink["time_clicked"] = True


class _SchedPage:
    """予約投稿フロー用の Fake page。実 UI（公開設定→詳細設定→日時の設定→カレンダー）を模す。

    day_present / time_present … react-datepicker のセルが存在するか（0件シナリオ）。
    day_select_after … 日付クリック後、selected になるまでのポーリング回数（待機の検証）。
    day_select_signal … "class"/"aria"/"highlighted"（どの形で selected を示すか）。
    time_scroll_needed … 06:30 が見つかるまでに必要なスクロール回数。
    time_click_method … "direct"/"parent"（マーク済み time をどう押せるか）。
    """

    def __init__(self, *, sink, confirm_text, url="https://editor.note.com/notes/x/edit/",
                 has_hashtag=True, start_month=(2031, 6), has_reservation_button=True,
                 day_present=True, day_select_after=0, day_select_signal="class",
                 day_outside_dup=False,
                 time_present=True, time_scroll_needed=0, time_click_method="direct",
                 confirmable=True,
                 reservation_completion="message",
                 completion_url="https://note.com/test_user/n/nABCDEF12345",
                 pre_confirm="予約投稿 2031年6月19日 20:30 タイムゾーン：日本標準時"):
        self.sink = sink
        self._confirm = confirm_text          # 日付・時刻ともに選べたときの成功確認テキスト
        self._pre_confirm = pre_confirm        # まだ選んでいないときの確認テキスト（前日など）
        self._confirmable = confirmable        # False なら何をしても confirm_text を返す（未確定の模擬）
        self._url = url
        self._has_hashtag = has_hashtag
        self._has_reservation = has_reservation_button
        self._day_present = day_present
        self._day_select_after = day_select_after
        self._day_select_signal = day_select_signal
        self._day_outside_dup = day_outside_dup
        self._time_present = time_present
        self._time_scroll_needed = time_scroll_needed
        self._time_click_method = time_click_method
        # 予約投稿ボタン押下後の完了シグナルの出し方:
        #   "message" … 完了トースト「予約投稿しました」を表示
        #   "url"     … editor から記事ページへ URL 遷移
        #   "none"    … 何も起きない（完了確認できず → uncertain）
        self._reservation_completion = reservation_completion
        self._completion_url = completion_url
        self.keyboard = _SchedKeyboard(sink)
        self.mouse = _SchedMouse(sink)
        sink["cal_year"], sink["cal_month"] = start_month
        sink["day_pending"] = day_select_after

    def _confirmation(self):
        """選択状態に応じた下部確認表示テキストを返す。"""
        if not self._confirmable:
            return self._confirm
        if self.sink.get("day_selected") and self.sink.get("time_selected_ok"):
            return self._confirm                       # 日付＋時刻＋JST
        if self.sink.get("day_selected"):
            return self._confirm.replace(" 06:30", "")  # 日付＋JST（時刻まだ）
        return self._pre_confirm

    def _present(self, kind):
        present = {"proceed", "datetime_setting", "cal_next", "cal_prev"}
        if self._has_hashtag:
            present.add("hashtag")
        if self._has_reservation:
            present.add("reservation")
        if self._day_present:
            present.add("day_react")
        if self.sink.get("time_marked"):
            present.update({"time_marked", "time_parent"})
        return kind in present

    def _on_click(self, kind):
        if kind == "reservation":
            self.sink.setdefault("clicks", []).append("reservation")
            self.sink["reservation_clicked"] = True
            # URL 完了モードでは押下で記事ページへ遷移する
            if self._reservation_completion == "url":
                self._url = self._completion_url
            return
        if kind == "datetime_setting":
            self.sink.setdefault("clicks", []).append(kind)
            self.sink["picker_open"] = True
            return
        if kind == "cal_next":
            self.sink.setdefault("clicks", []).append(kind)
            self._shift_month(+1)
            return
        if kind == "cal_prev":
            self.sink.setdefault("clicks", []).append(kind)
            self._shift_month(-1)
            return
        if kind == "day_react":  # react-datepicker の日付セルを直接クリック
            self.sink.setdefault("clicks", []).append("day_react")
            self.sink["day_click_count"] = self.sink.get("day_click_count", 0) + 1
            self.sink["day_clicked"] = True
            return
        if kind in ("time_marked", "time_parent"):
            want = "direct" if kind == "time_marked" else "parent"
            if self._time_click_method != want:
                raise RuntimeError("timeout")
            self.sink.setdefault("clicks", []).append("time")
            self.sink["time_clicked"] = True
            self.sink["time_selected_ok"] = True
            return
        self.sink.setdefault("clicks", []).append(kind)

    def _shift_month(self, delta):
        y, m = self.sink["cal_year"], self.sink["cal_month"] + delta
        while m > 12:
            m -= 12; y += 1
        while m < 1:
            m += 12; y -= 1
        self.sink["cal_year"], self.sink["cal_month"] = y, m

    @property
    def url(self):
        return self._url

    def goto(self, url, wait_until=None, timeout=None):
        self.sink["goto"] = url

    def wait_for_timeout(self, ms):
        self.sink.setdefault("timeouts", []).append(ms)

    def wait_for_load_state(self, state=None, timeout=None):
        self.sink["load_state_waited"] = state
        self.sink.setdefault("load_states", []).append(state)

    def get_by_placeholder(self, text):
        kind = "hashtag" if ("ハッシュタグ" in text and self._has_hashtag) else "none"
        return _SLocator(self, kind)

    def get_by_role(self, role, name=None):
        if role == "button" and name and "予約投稿" in name and self._has_reservation:
            return _SLocator(self, "reservation")
        return _SLocator(self, "none")

    def screenshot(self, path=None):
        self.sink.setdefault("screenshots", []).append(path)

    def content(self):
        return "<html></html>"

    def title(self):
        return "公開設定 | note"

    def _react_day_state(self):
        """react 日付セルの選択状態。クリック済みかつ pending 消化後に selected になる。"""
        self.sink["_ctx"] = "day"
        if self.sink.get("day_click_count", 0) and not self.sink.get("day_selected"):
            p = self.sink.get("day_pending", 0)
            if p > 0:
                self.sink["day_pending"] = p - 1
            if self.sink.get("day_pending", 0) <= 0:
                self.sink["day_selected"] = True
        selected = bool(self.sink.get("day_selected"))
        cls = "react-datepicker__day react-datepicker__day--020"
        aria = "false"
        if selected:
            if self._day_select_signal == "class":
                cls += " react-datepicker__day--selected"; aria = "true"
            elif self._day_select_signal == "aria":
                aria = "true"
            elif self._day_select_signal == "highlighted":
                cls += " react-datepicker__day--highlighted"
        # 翌月のはみ出し（outside-month）セルが同じ日番号で並ぶケースを模す。
        # count=2/inMonth=1 → outside-month を除外して当月分だけを選んだ状態。
        count = 2 if self._day_outside_dup else 1
        in_month = 1
        return {"selected": selected, "cls": cls, "aria": aria,
                "label": "Choose 2031年6月20日土曜日", "count": count, "inMonth": in_month}

    def _react_time_find(self, value):
        self.sink["_ctx"] = "time"
        ready = bool(self.sink.get("day_selected")) and self._time_present
        scrolled_enough = self.sink.get("time_scrolls_done", 0) >= self._time_scroll_needed
        found = ready and scrolled_enough and value in ("06:30", "6:30")
        if found:
            self.sink["time_marked"] = True
        return {"containerFound": ready, "count": 48 if ready else 0,
                "first10": ["05:00", "05:30", "06:00", "06:30", "07:00"] if ready else [],
                "found": found, "box": [400, 300, 60, 20] if found else None}

    def evaluate(self, js, arg=None):
        # NOTE_* マーカーを先に判定（"scrollTop" は "scrollTo" を部分一致で含むため順序重要）
        if "NOTE_CAL_MONTH_TEXT" in js:
            # react-datepicker ヘッダにスコープした年月テキスト（ピッカー表示中のみ）
            if self.sink.get("picker_open"):
                return f"{self.sink['cal_month']}月 {self.sink['cal_year']}"
            return ""
        if "NOTE_CAL_GEOMETRY" in js:
            return {"found": True, "weekday": [40, 180, 280, 30], "month": [40, 140, 120, 24],
                    "timezone": [40, 520, 200, 20], "container": [40, 130, 300, 420],
                    "containerText": "2031年6月 日 月 火 水 木 金 土 … タイムゾーン：日本標準時"}
        if "NOTE_REACT_DAY_STATE" in js:
            return self._react_day_state()
        if "NOTE_REACT_TIME_FIND" in js:
            return self._react_time_find(str(arg))
        if "NOTE_REACT_TIME_SCROLL" in js:
            self.sink["time_scrolls_done"] = self.sink.get("time_scrolls_done", 0) + 1
            return self.sink["time_scrolls_done"] * 200
        if "NOTE_REACT_TIME_SELECTED" in js:
            return ("react-datepicker__time-list-item react-datepicker__time-list-item--selected"
                    if self.sink.get("time_selected_ok") else "react-datepicker__time-list-item")
        if "scrollTo" in js or "scrollBy" in js:
            return None
        if "reservation" in js or "schedule" in js or "publish" in js:
            return self._confirmation()
        parts = ["ハッシュタグを追加する", "詳細設定", "予約投稿", "日時の設定", "投稿する"]
        parts += self.sink.get("entered_tags", [])
        if self.sink.get("picker_open"):
            parts += ["日 月 火 水 木 金 土", "日時設定をキャンセル", "タイムゾーン：日本標準時"]
            parts.append(f"{self.sink['cal_month']}月 {self.sink['cal_year']}")
        # 予約投稿ボタン押下後、message モードでは完了トーストを body テキストに出す
        if self.sink.get("reservation_clicked") and self._reservation_completion == "message":
            parts.append("予約投稿しました")
        return " ".join(parts)

    def locator(self, sel):
        if '[data-note-pick="time"]' in sel:
            return _SLocator(self, "time_parent" if "xpath" in sel else "time_marked")
        if "react-datepicker__day--" in sel:        # 日付セル（react-datepicker）
            return _SLocator(self, "day_react")
        if "公開に進む" in sel:
            return _SLocator(self, "proceed")
        if "日時の設定" in sel:
            return _SLocator(self, "datetime_setting")
        if "予約投稿" in sel:                          # 上部の最終ボタン
            return _SLocator(self, "reservation")
        low = sel.lower()
        # react-datepicker 専用ナビ（最優先）/ aria-label / 日本語のいずれでも拾う
        if ("react-datepicker__navigation--next" in sel
                or "next month" in low
                or ("aria-label" in sel and any(t in sel for t in ("次", "翌", "next")))):
            return _SLocator(self, "cal_next")
        if ("react-datepicker__navigation--previous" in sel
                or "previous month" in low
                or ("aria-label" in sel and any(t in sel for t in ("前", "prev", "previous")))):
            return _SLocator(self, "cal_prev")
        if "ハッシュタグ" in sel or "タグ" in sel:
            return _SLocator(self, "hashtag")
        return _SLocator(self, "none")


def _run_at():
    return datetime(2031, 6, 20, 6, 30)


def _confirm_ok():
    return "予約投稿 2031年6月20日 06:30 タイムゾーン：日本標準時"


def test_drive_navigates_forward_when_calendar_before_target():
    sink: dict = {}
    # 表示月が対象（2031-06）より前（2031-03）→ 右矢印で前進
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), start_month=(2031, 3))
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert sink.get("clicks", []).count("cal_next") == 3  # 3月→6月
    assert "cal_prev" not in sink.get("clicks", [])
    assert "navigating month: next" in blob
    assert "target month reached" in blob
    assert sink.get("day_clicked") and sink.get("time_clicked")
    assert "reservation" in sink.get("clicks", [])


def test_drive_navigates_backward_when_calendar_after_target():
    sink: dict = {}
    # 表示月が対象より後（2031-09）→ 左矢印で後退
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), start_month=(2031, 9))
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    assert rec["schedule_status"] == "scheduled"
    assert sink.get("clicks", []).count("cal_prev") == 3  # 9月→6月
    assert "cal_next" not in sink.get("clicks", [])
    assert "navigating month: previous" in "\n".join(logs)


# ───────── 月またぎ（7月の予約が6月表示で失敗していた件）の回帰テスト ─────────


def test_drive_navigates_to_next_month_then_selects_day():
    """target が翌月（6月表示→7月2日）: Next Month を押してから日付を選ぶ。"""
    sink: dict = {}
    page = _SchedPage(
        sink=sink, start_month=(2026, 6),
        confirm_text="予約投稿 2026年7月2日 06:30 タイムゾーン：日本標準時",
        pre_confirm="予約投稿 2026年6月30日 06:30 タイムゾーン：日本標準時",
    )
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              datetime(2026, 7, 2, 6, 30), finalize=True,
                              log=logs.append, date_label="2026-07-02")
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert rec["datetime_confirmed"] is True
    # 6月→7月へ「次の月」を1回。前の月は押していない。
    assert sink.get("clicks", []).count("cal_next") == 1
    assert "cal_prev" not in sink.get("clicks", [])
    # 月移動 → 到達 → 日付選択の順序がログから追える
    assert "target month: 2026-07" in blob
    assert "calendar current month text before navigation: 2026年6月" in blob
    assert "month navigation: next" in blob
    assert "calendar current month text after navigation: 2026年7月" in blob
    assert "target month reached true" in blob
    # 到達してから日付・時刻を選び、確認できたので予約投稿を押した
    assert sink.get("day_clicked") is True and sink.get("time_clicked") is True
    assert "schedule datetime verified true" in blob
    assert "reservation" in sink.get("clicks", [])


def test_day_selector_excludes_outside_and_disabled():
    """対象日セレクタが outside-month / disabled / aria-disabled を必ず除外する。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    pub._click_calendar_day(page, datetime(2026, 7, 2, 6, 30), logs.append)
    blob = "\n".join(logs)
    sel_line = next(l for l in logs if l.startswith("day selector used:"))
    assert ":not(.react-datepicker__day--outside-month)" in sel_line
    assert ":not(.react-datepicker__day--disabled)" in sel_line
    assert ':not([aria-disabled="true"])' in sel_line
    # 7月2日 → 3桁ゼロ埋め 002 を対象にしている
    assert ".react-datepicker__day--002" in sel_line


def test_outside_month_excluded_logged_true_when_dup_present():
    """6月表示の末尾に並ぶ翌月 002（outside-month）がある場合、除外したとログする。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_outside_dup=True)
    logs: list[str] = []
    pub._click_calendar_day(page, datetime(2026, 6, 2, 6, 30), logs.append)
    blob = "\n".join(logs)
    assert "outside-month excluded true" in blob
    assert "day class before click" in blob
    assert "day class after click" in blob


def test_outside_month_excluded_logged_false_when_single_cell():
    """7月表示で当月分の 002 だけのとき（はみ出し無し）は excluded false。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_outside_dup=False)
    logs: list[str] = []
    pub._click_calendar_day(page, datetime(2026, 7, 2, 6, 30), logs.append)
    assert "outside-month excluded false" in "\n".join(logs)


def test_read_calendar_month_prefers_scoped_header_over_confirmation():
    """ヘッダにスコープして読むので、確認表示の年月（6月）と取り違えない。"""
    sink: dict = {}
    # ピッカー表示中: ヘッダは7月。確認表示には別の年月が混じっていても影響しない。
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), start_month=(2026, 7))
    sink["picker_open"] = True
    assert pub._read_calendar_month(page) == (2026, 7)


def test_navigate_does_not_advance_day_click_until_target_reached():
    """対象年月に到達できない場合、日付クリック・予約投稿に進まない。"""
    sink: dict = {}
    # 2030-06 開始で 2026-07 へは 24 回（previous）では戻れない
    page = _SchedPage(sink=sink, confirm_text="予約投稿 2026年7月2日 06:30 タイムゾーン：日本標準時",
                      start_month=(2030, 6))
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              datetime(2026, 7, 2, 6, 30), finalize=True,
                              log=logs.append, date_label="2026-07-02")
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "failed"
    assert "target month reached false" in blob
    assert "reservation" not in sink.get("clicks", [])   # 予約投稿は押さない
    assert sink.get("day_clicked") is not True            # 日付クリックにも進まない


def test_calc_calendar_cell_2026_06_20():
    # 2026年6月1日は月曜（日曜始まりで index 1）→ 20日は row=2, col=6
    fw, row, col = pub._calc_calendar_cell(datetime(2026, 6, 20, 6, 30))
    assert (fw, row, col) == (1, 2, 6)


def test_calc_calendar_cell_sunday_is_col0():
    # 2026年6月7日は日曜 → col=0（日曜始まりの先頭列）
    _fw, _row, col = pub._calc_calendar_cell(datetime(2026, 6, 7, 6, 30))
    assert col == 0


def test_drive_day_dom_empty_uses_coordinate_fallback():
    # react 日付セルが無い → 曜日行の座標から計算して mouse.click する
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_present=False)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert "react day cell が見つからない" in blob
    assert "weekday row bounding box" in blob
    assert "target day calculation: first_weekday=" in blob
    assert "coordinate click x,y" in blob
    assert "target day clicked method: coordinate" in blob
    assert sink.get("mouse_clicks")            # 座標クリックされた
    assert sink.get("day_selected") is True


def test_drive_clicks_day_time_and_reservation_when_confirmed():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert rec["datetime_confirmed"] is True
    assert sink.get("day_clicked") is True
    assert sink.get("time_clicked") is True
    assert "reservation" in sink.get("clicks", [])
    assert "post" not in sink.get("clicks", [])
    # 強化ログ（要件9）
    for phrase in (
        "公開に進む clicked", "publish settings screen ready", "hashtag input selector used",
        "datetime setting button clicked", "calendar/time picker opened",
        "target month reached",
        "react day selector used", "day selected wait started", "day selected wait success",
        "target day class after wait", "target day aria-selected after wait",
        "target day clicked method: dom", "target day selected true",
        "time list container found true", "time list item count", "time list first 10 items",
        "time list visible range text", "target time found true",
        "target time clicked method: locator", "target time class after click",
        "confirmation after time click",
        "datetime confirmation text", "timezone confirmation text",
        "schedule datetime verified true", "final reservation button expected: 予約投稿",
        "reservation button found true", "reservation button clicked", "schedule success",
    ):
        assert phrase in blob, f"missing log: {phrase}"


def test_drive_day_selected_by_class():
    # .react-datepicker__day--020.react-datepicker__day--selected で選択成功判定
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_select_signal="class")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert "react-datepicker__day--selected" in blob
    assert "day selected wait success" in blob


def test_drive_day_selected_by_aria():
    # .react-datepicker__day--020[aria-selected="true"] で選択成功判定
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_select_signal="aria")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert "target day aria-selected after wait: true" in blob


def test_drive_day_waits_until_selected():
    # クリック直後は未 selected、数ポーリング後に selected → 早すぎる判定をしない
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), day_select_after=2)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert "day selected wait started" in blob
    assert "day selected wait success" in blob
    assert sink.get("day_selected") is True


def test_drive_time_scrolls_until_found():
    # 06:30 が初期表示外 → .react-datepicker__time-list をスクロールして発見・クリック
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), time_scroll_needed=2)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert "time list scrolled" in blob
    assert sink.get("time_scrolls_done", 0) >= 2
    assert sink.get("time_clicked") is True


def test_drive_skips_when_only_immediate_post_button_present():
    # 上部に「予約投稿」が無く「投稿する」しか無い → 押さない（reservation_button_missing）
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), has_reservation_button=False)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "reservation_button_missing"
    assert "reservation" not in sink.get("clicks", [])
    assert "post" not in sink.get("clicks", [])
    assert "reservation button found false" in blob
    assert "skipped because reservation button not found" in blob
    assert any("schedule_failed" in str(p) for p in sink.get("screenshots", []))


def test_drive_fails_when_target_month_unreachable():
    sink: dict = {}
    # 対象年月が遠すぎて 24 回では到達できない（2099 開始 → 2031 へ戻れない）
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), start_month=(2099, 6))
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    assert rec["schedule_status"] == "failed"
    assert "reservation" not in sink.get("clicks", [])  # 最終ボタンは押さない
    assert "到達できず" in "\n".join(logs)


def test_drive_uses_hashtag_placeholder_and_spaces_in_log():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    pub._drive_schedule(page, DRAFT_URL, "T", ["短編小説", "小説", "雨の日"],
                        _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert 'get_by_placeholder("ハッシュタグを追加する")' in blob
    assert "tag input success: #短編小説" in blob
    assert "#短編小説 #小説 #雨の日" in blob
    assert "#短編小説#小説" not in blob          # 連結されていない
    assert sink.get("keys", []).count("Enter") == 3


def test_drive_hashtag_field_missing_does_not_crash():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), has_hashtag=False)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", ["短編小説"],
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert "ハッシュタグ入力欄が見つからない" in blob
    assert rec["schedule_status"] == "scheduled"


def test_drive_skips_reservation_when_datetime_not_confirmed():
    sink: dict = {}
    # 確認表示に日付が出ない → 確定しない（予約投稿ボタンがあっても押さない）
    page = _SchedPage(sink=sink, confirm_text="予約投稿 日時を選択してください 日本標準時",
                      confirmable=False)
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "datetime_unconfirmed"
    assert rec["datetime_confirmed"] is False
    assert "reservation" not in sink.get("clicks", [])
    assert "schedule datetime verified false" in blob
    assert "skipped because datetime unconfirmed" in blob
    assert any("schedule_failed" in str(p) for p in sink.get("screenshots", []))


def test_drive_prepare_never_clicks_reservation_even_if_confirmed():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=False, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "prepared"
    assert rec["datetime_confirmed"] is True            # 確認は取れている
    assert "reservation button found true" in blob       # ボタン表示は確認した
    assert "reservation" not in sink.get("clicks", [])   # それでも押さない
    assert "skipped because prepare" in blob


def test_drive_logged_out_when_login_url():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text="", url="https://note.com/login")
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=lambda m: None, date_label=TEST_DATE)
    assert rec["schedule_status"] == "logged_out"
    assert "reservation" not in sink.get("clicks", [])


# ───────── 予約投稿ボタン押下後の完了確認待ち（本タスク） ─────────


def test_drive_success_when_completion_message_appears():
    """完了トースト『予約投稿しました』を待ってから success にする。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="message")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert rec["final_clicked"] is True
    assert rec["reservation_confirmed"] is True
    assert rec["reservation_signal"].startswith("message:予約投稿しました")
    # 要件6のログが揃っている
    assert "final reservation button clicked" in blob
    assert "waiting for reservation completion" in blob
    assert "url before reservation click:" in blob
    assert "url after reservation click:" in blob
    assert "page text after reservation click preview:" in blob
    assert "reservation completion signal: message:予約投稿しました" in blob
    assert "reservation completion confirmed true" in blob
    assert f"note scheduled: {TEST_DATE} run_at=" in blob


def test_drive_success_when_url_changes():
    """editor から記事ページへ URL 遷移したら success にする。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="url")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "scheduled"
    assert rec["reservation_confirmed"] is True
    assert rec["reservation_signal"].startswith("url_left_editor:")
    assert "reservation completion confirmed true" in blob


def test_drive_uncertain_when_completion_not_confirmed():
    """60秒以内に完了確認が取れなければ uncertain（failed ではない）。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="none")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "schedule_uncertain"
    assert rec["final_clicked"] is True               # ボタンは押している
    assert rec["reservation_confirmed"] is False
    assert "reservation" in sink.get("clicks", [])
    assert "reservation completion confirmed false" in blob
    assert "reservation completion wait timeout" in blob
    assert "reservation clicked but completion unconfirmed" in blob
    assert "possible note-side pending state" in blob


def test_drive_does_not_finish_before_completion_wait():
    """押下直後に閉じない＝完了待機を経てから判定が出る（順序を検証）。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="message")
    logs: list[str] = []
    pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                        _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    # クリック → 完了待機 → 確定の順にログが並ぶ（押下直後に終了していない）
    i_click = logs.index("final reservation button clicked")
    i_wait = logs.index("waiting for reservation completion")
    i_done = logs.index("reservation completion confirmed true")
    assert i_click < i_wait < i_done
    # networkidle を先に試している
    assert sink.get("load_state_waited") == "networkidle"


def test_drive_prepare_does_not_click_or_wait():
    """--prepare では予約投稿ボタンを押さず、完了待機もしない。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=False, log=logs.append, date_label=TEST_DATE)
    blob = "\n".join(logs)
    assert rec["schedule_status"] == "prepared"
    assert rec["final_clicked"] is False
    assert "reservation" not in sink.get("clicks", [])
    assert "final reservation button clicked" not in blob
    assert "waiting for reservation completion" not in blob
    assert sink.get("load_state_waited") is None


# ───────── 押下直後の固定待機・close 順序（本タスクの中心） ─────────


def test_drive_post_click_safety_wait_runs_before_completion_wait():
    """通常実行: クリック → 10秒固定待機 → 完了待機 の順に進む（押下直後に閉じない）。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="message")
    logs: list[str] = []
    pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                        _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    # 要件4・要件1のログが揃い、かつ順序が正しい
    for phrase in ("final reservation button clicked",
                   "post-click safety wait started: 10s",
                   "post-click safety wait finished",
                   "waiting for reservation completion",
                   "reservation completion wait started",
                   "reservation completion wait finished"):
        assert phrase in logs, f"missing log: {phrase}"
    i_click = logs.index("final reservation button clicked")
    i_safe_start = logs.index("post-click safety wait started: 10s")
    i_safe_end = logs.index("post-click safety wait finished")
    i_wait = logs.index("waiting for reservation completion")
    i_wait_done = logs.index("reservation completion wait finished")
    assert i_click < i_safe_start < i_safe_end < i_wait < i_wait_done
    # 実際に 10 秒相当（POST_CLICK_SAFETY_WAIT_MS）の待機が呼ばれている
    assert pub.POST_CLICK_SAFETY_WAIT_MS in sink.get("timeouts", [])


def test_drive_post_click_safety_wait_runs_even_when_uncertain():
    """完了検知が失敗（uncertain）でも、固定待機・完了待機を通ってから判定する。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), reservation_completion="none")
    logs: list[str] = []
    rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                              _run_at(), finalize=True, log=logs.append, date_label=TEST_DATE)
    assert rec["schedule_status"] == "schedule_uncertain"
    assert "post-click safety wait started: 10s" in logs
    assert "post-click safety wait finished" in logs
    assert pub.POST_CLICK_SAFETY_WAIT_MS in sink.get("timeouts", [])
    # 固定待機 → 完了待機 → 未確定判定 の順
    assert (logs.index("post-click safety wait finished")
            < logs.index("waiting for reservation completion")
            < logs.index("reservation completion confirmed false"))


def test_drive_prepare_does_not_run_post_click_safety_wait():
    """--prepare では押下せず、固定待機（10秒）も完了待機も呼ばない。"""
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                        _run_at(), finalize=False, log=logs.append, date_label=TEST_DATE)
    assert "post-click safety wait started: 10s" not in logs
    assert pub.POST_CLICK_SAFETY_WAIT_MS not in sink.get("timeouts", [])
    assert "reservation" not in sink.get("clicks", [])


# ───────── wrapper(schedule_post_to_note) の close 順序 ─────────


class _PWPage:
    """schedule_post_to_note の close 順序検証用の最小 page。"""

    def __init__(self, order):
        self._order = order

    def wait_for_timeout(self, ms):
        pass

    def screenshot(self, path=None):
        pass

    @property
    def url(self):
        return ""

    def content(self):
        return "<html></html>"

    def title(self):
        return "公開設定 | note"

    def evaluate(self, js, arg=None):
        return ""


class _PWCtx:
    def __init__(self, order):
        self._order = order
        self.pages = [_PWPage(order)]

    def new_page(self):
        return self.pages[0]

    def close(self):
        self._order.append("ctx_closed")


class _PWChromium:
    def __init__(self, order):
        self._order = order

    def launch_persistent_context(self, **k):
        return _PWCtx(self._order)


class _PW:
    def __init__(self, order):
        self.chromium = _PWChromium(order)


class _FakeSyncPW:
    def __init__(self, order):
        self._order = order

    def __enter__(self):
        return _PW(self._order)

    def __exit__(self, *a):
        return False


def _run_wrapper_with_fake_pw(drive_impl, *, finalize=True, debug=False):
    """schedule_post_to_note を Fake playwright + 差し替えた _drive_schedule で実行。

    返り値 (rec, order, logs)。order は drive 呼び出しと ctx.close の実行順。
    """
    import playwright.sync_api as pw

    order: list[str] = []
    logs: list[str] = []

    def fake_drive(page, *a, **k):
        order.append("drive_called")
        rec = drive_impl(page, *a, **k)
        order.append("drive_returned")
        return rec

    orig_drive = pub._drive_schedule
    orig_pw = pw.sync_playwright
    pub._drive_schedule = fake_drive
    pw.sync_playwright = lambda: _FakeSyncPW(order)
    try:
        rec = pub.schedule_post_to_note(
            DRAFT_URL, "T", ["短編小説"], _run_at(),
            headless=True, finalize=finalize, log=logs.append,
            date_label=TEST_DATE, debug=debug,
        )
    finally:
        pub._drive_schedule = orig_drive
        pw.sync_playwright = orig_pw
    return rec, order, logs


def test_wrapper_closes_only_after_drive_returns():
    """ctx.close は _drive_schedule（=完了待機を含む）が返った後にのみ呼ばれる。"""
    rec, order, logs = _run_wrapper_with_fake_pw(
        lambda page, *a, **k: {"schedule_status": "scheduled", "tags_failed": []}
    )
    assert rec["schedule_status"] == "scheduled"
    assert order == ["drive_called", "drive_returned", "ctx_closed"]
    blob = "\n".join(logs)
    assert "closing browser after reservation wait" in blob
    assert "closing browser from finally" in blob
    # close 系ログは drive 完了後（待機の後）に出る
    assert order.index("drive_returned") < order.index("ctx_closed")


def test_wrapper_closes_in_finally_even_when_drive_raises():
    """_drive_schedule が例外でも close は finally で行われ、その後に例外が伝播する。"""
    import playwright.sync_api as pw

    order: list[str] = []
    logs: list[str] = []

    def boom(page, *a, **k):
        order.append("drive_called")
        raise RuntimeError("drive failed")

    orig_drive = pub._drive_schedule
    orig_pw = pw.sync_playwright
    pub._drive_schedule = boom
    pw.sync_playwright = lambda: _FakeSyncPW(order)
    raised = False
    try:
        pub.schedule_post_to_note(DRAFT_URL, "T", ["短編小説"], _run_at(),
                                  headless=True, log=logs.append, date_label=TEST_DATE)
    except RuntimeError:
        raised = True
    finally:
        pub._drive_schedule = orig_drive
        pw.sync_playwright = orig_pw

    assert raised is True
    # drive 呼び出しの後に close が走る（押下より前に閉じない構造を保つ）
    assert order == ["drive_called", "ctx_closed"]
    assert "closing browser from finally" in "\n".join(logs)


def test_wrapper_uncertain_still_closes_after_drive():
    """schedule_uncertain でも close は drive 完了後（押下・待機の後）に行われる。"""
    rec, order, logs = _run_wrapper_with_fake_pw(
        lambda page, *a, **k: {"schedule_status": "schedule_uncertain",
                               "final_clicked": True, "tags_failed": []}
    )
    assert rec["schedule_status"] == "schedule_uncertain"
    assert order == ["drive_called", "drive_returned", "ctx_closed"]
    assert "closing browser after reservation wait" in "\n".join(logs)


def test_wrapper_prepare_closes_after_drive_without_reservation():
    """--prepare でも順序は drive → close。押下系ログは出ない。"""
    rec, order, logs = _run_wrapper_with_fake_pw(
        lambda page, *a, **k: {"schedule_status": "prepared", "tags_failed": []},
        finalize=False,
    )
    assert rec["schedule_status"] == "prepared"
    assert order == ["drive_called", "drive_returned", "ctx_closed"]


def _cleanup_debug_dir():
    d = pub.SCHEDULE_DEBUG_DIR / TEST_DATE
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def test_drive_debug_saves_each_step():
    sink: dict = {}
    # time_scroll_needed=1 にして 07b_after_time_scroll も必ず保存させる
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok(), time_scroll_needed=1)
    logs: list[str] = []
    try:
        rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                                  _run_at(), finalize=True, log=logs.append,
                                  date_label=TEST_DATE, debug=True)
        shots = " ".join(str(p) for p in sink.get("screenshots", []))
        # 各ステップのスクショが保存されている（要件10）
        for step in ("01_open_draft", "02_after_click_publish", "03_publish_settings_ready",
                     "04_after_tags", "05_after_click_datetime_setting",
                     "06a_before_date_search", "06b_after_react_date_click",
                     "06c_after_day_selected_wait",
                     "07a_before_time_search", "07b_after_time_scroll", "07c_after_time_click",
                     "08_datetime_confirmation", "09_final_button_search",
                     "before_reservation_click", "after_reservation_click",
                     "immediately_after_reservation_click", "after_post_click_10s_wait",
                     "after_reservation_wait", "after_reservation_completion_wait"):
            assert step in shots, f"missing debug screenshot: {step}"
        assert rec["schedule_status"] == "scheduled"
        assert rec.get("debug_dir", "").endswith(f"schedule_debug/{TEST_DATE}")
        # 診断ログ（上部ボタン一覧・基本情報）が出ている
        blob = "\n".join(logs)
        assert "予約投稿 button count" in blob
        assert "投稿する button count" in blob
        assert "current URL" in blob and "page title" in blob
    finally:
        _cleanup_debug_dir()


def test_drive_prepare_debug_saves_steps_but_no_reservation_click():
    sink: dict = {}
    page = _SchedPage(sink=sink, confirm_text=_confirm_ok())
    logs: list[str] = []
    try:
        rec = pub._drive_schedule(page, DRAFT_URL, "T", hashtags_mod.REQUIRED_TAGS,
                                  _run_at(), finalize=False, log=logs.append,
                                  date_label=TEST_DATE, debug=True)
        shots = " ".join(str(p) for p in sink.get("screenshots", []))
        assert rec["schedule_status"] == "prepared"
        assert "reservation" not in sink.get("clicks", [])     # 最終ボタンは押さない
        # 09 までは保存されるが、押下系（before/after/wait）は保存されない
        assert "09_final_button_search" in shots
        assert "before_reservation_click" not in shots
        assert "after_reservation_click" not in shots
        assert "immediately_after_reservation_click" not in shots
        assert "after_post_click_10s_wait" not in shots
        assert "after_reservation_wait" not in shots
        assert "after_reservation_completion_wait" not in shots
        # --prepare では押下後の固定待機にも完了待機にも入らない
        blob = "\n".join(logs)
        assert "post-click safety wait started: 10s" not in blob
        assert "waiting for reservation completion" not in blob
    finally:
        _cleanup_debug_dir()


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
