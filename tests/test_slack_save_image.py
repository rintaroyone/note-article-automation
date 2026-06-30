"""`/note save YYYY-MM-DD` の見出し画像連携テスト。

note やブラウザには触れず、save_jobs_to_note を差し替えて
「image_path が保存処理へ渡るか」「画像成否が Slack 返信に出るか」を検証する。
pytest が無くても `python tests/test_slack_save_image.py` で実行できる。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.publish_drafts_to_note as pub
from src import slack_commands as sc

TEST_DATE = "1998-11-30"
DRAFT_TEXT = (
    "<!-- date: 1998-11-30 -->\n"
    "<!-- tone: dialogue_focused -->\n"
    "# 【短編小説】テスト\n"
    "\n"
    "外は雨だった。彼は手を止めた。\n"
    "\n"
    "「あの、すみません」\n"
)
DUMMY_PNG = b"\x89PNG\r\n\x1a\n-dummy-header-image"


def _write_draft() -> Path:
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    path = sc.DRAFTS_DIR / f"{TEST_DATE}.md"
    path.write_text(DRAFT_TEXT, encoding="utf-8")
    return path


def _write_image() -> Path:
    sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    path = sc.IMAGES_DIR / f"{TEST_DATE}.png"
    path.write_bytes(DUMMY_PNG)
    return path


def _cleanup(*paths: Path) -> None:
    for p in paths:
        if p and p.exists():
            p.unlink()
    ledger = sc._load_ledger()
    if TEST_DATE in ledger:
        del ledger[TEST_DATE]
        sc._save_ledger(ledger)


def _patch_save(return_rec):
    """save_jobs_to_note を捕獲版に差し替える。captured と元関数を返す。"""
    captured: dict = {}

    def fake(jobs, headless=False, log=None):
        captured["jobs"] = jobs
        captured["log"] = log
        return [dict(return_rec, date=jobs[0]["date"])]

    orig = pub.save_jobs_to_note
    pub.save_jobs_to_note = fake
    return captured, orig


def test_save_with_image_passes_image_path():
    draft = _write_draft()
    image = _write_image()
    captured, orig = _patch_save(
        {"note_status": "saved", "draft_url": "https://editor.note.com/x", "image_status": "uploaded"}
    )
    try:
        msg = sc.handle_save(TEST_DATE)
    finally:
        pub.save_jobs_to_note = orig
        _cleanup(draft, image)

    job = captured["jobs"][0]
    # 画像ありのとき image_path が保存処理へ渡る
    assert job.get("image_path", "").endswith(f"{TEST_DATE}.png")
    # ログ callback も渡している（詳細ログを logs/ に流すため）
    assert callable(captured["log"])
    # Slack 返信に画像登録が出る
    assert "見出し画像も登録しました" in msg
    assert "保存しました" in msg


def test_save_without_image_omits_image_path():
    draft = _write_draft()
    # 画像は作らない
    captured, orig = _patch_save(
        {"note_status": "saved", "draft_url": None, "image_status": "no_image"}
    )
    try:
        msg = sc.handle_save(TEST_DATE)
    finally:
        pub.save_jobs_to_note = orig
        _cleanup(draft)

    job = captured["jobs"][0]
    # 画像なしのとき image_path は渡さない（従来どおり本文のみ）
    assert "image_path" not in job
    # 画像の行は出ない
    assert "見出し画像" not in msg
    assert "保存しました" in msg


def test_save_image_upload_failure_message():
    draft = _write_draft()
    image = _write_image()
    captured, orig = _patch_save(
        {"note_status": "saved", "draft_url": None, "image_status": "upload_failed"}
    )
    try:
        msg = sc.handle_save(TEST_DATE)
    finally:
        pub.save_jobs_to_note = orig
        _cleanup(draft, image)

    # 本文は保存済み・画像だけ失敗、を Slack に短く返す（要件8）
    assert "本文は保存済み" in msg
    assert "見出し画像のアップロードに失敗" in msg
    assert "logs/slack_bot.log" in msg


def test_dry_run_does_not_call_save_or_upload():
    draft = _write_draft()
    image = _write_image()  # 画像があっても dry-run ではアップロードしない

    called = {"save": False}

    def fake(jobs, headless=False, log=None):
        called["save"] = True
        return [{"note_status": "saved", "image_status": "uploaded"}]

    orig = pub.save_jobs_to_note
    pub.save_jobs_to_note = fake
    try:
        msg = sc.handle_save(f"{TEST_DATE} --dry-run")
    finally:
        pub.save_jobs_to_note = orig
        _cleanup(draft, image)

    # dry-run では保存処理（=画像アップロード経路）を一切呼ばない
    assert called["save"] is False
    assert "dry-run" in msg
    # 既存挙動: image の found/missing 表示は維持
    assert "image:" in msg and "found" in msg


def test_upload_header_image_missing_file_returns_false():
    # 画像ファイルが無ければ False（ブラウザ不要・page は使われない）
    missing = sc.IMAGES_DIR / "0000-00-00.png"
    logs: list[str] = []
    ok = pub.upload_header_image(page=None, image_path=missing, log=logs.append)
    assert ok is False
    assert any("スキップ" in m for m in logs)


# ───────── upload_header_image をブラウザ無しで検証する最小 Fake Page ─────────
#
# 実際の Playwright は使わず、upload_header_image が触る API だけを再現する。
# フロー: アイコンをクリック → メニュー → 「画像をアップロード」→ file chooser →
#   位置調整モーダル → 右下「保存」→ モーダルが閉じ → 見出し画像(img)が反映。
# dialog_mode で「保存後に画像が反映される/されない」を切り替えてテストする。


class _FakeElement:
    def __init__(self, *, attrs=None, text="", box=None, visible=True,
                 on_click=None, on_set_files=None):
        self._attrs = attrs or {}
        self._text = text
        self._box = box
        self._visible = visible
        self._on_click = on_click
        self._on_set_files = on_set_files

    def is_visible(self):
        return self._visible() if callable(self._visible) else self._visible

    def get_attribute(self, name):
        return self._attrs.get(name)

    def inner_text(self):
        return self._text

    def bounding_box(self):
        return self._box

    def click(self, timeout=None):
        if self._on_click:
            self._on_click()

    def set_input_files(self, path):
        if self._on_set_files:
            self._on_set_files(path)


class _FakeLocator:
    def __init__(self, elements):
        self._els = list(elements)

    @property
    def first(self):
        return self

    def nth(self, i):
        return _FakeLocator([self._els[i]]) if i < len(self._els) else _FakeLocator([])

    def count(self):
        return len(self._els)

    def _el(self):
        return self._els[0]

    # .first / .nth(0) 経由で単一要素として使われる前提のデリゲート
    def is_visible(self):
        return self._el().is_visible()

    def get_attribute(self, name):
        return self._el().get_attribute(name)

    def inner_text(self):
        return self._el().inner_text()

    def bounding_box(self):
        return self._el().bounding_box()

    def click(self, timeout=None):
        self._el().click(timeout=timeout)

    def set_input_files(self, path):
        self._el().set_input_files(path)


class _FakeFileChooser:
    def __init__(self, page):
        self._page = page

    def set_files(self, path):
        self._page._file_set(path, kind="chooser")


class _FakeChooserCtx:
    def __init__(self, page):
        self._page = page

    def __enter__(self):
        self.value = _FakeFileChooser(self._page)
        return self

    def __exit__(self, *exc):
        return False


class _FakeMouse:
    def __init__(self, sink):
        self._sink = sink

    def move(self, x, y):
        self._sink["hovered"] = (x, y)


class _FakeKeyboard:
    def __init__(self, sink):
        self._sink = sink

    def press(self, key):
        self._sink.setdefault("keys", []).append(key)


TITLE_SEL = pub.TITLE_SELECTOR
ICON_SEL = pub.HEADER_IMAGE_ICON_SELECTOR


class _FakePage:
    """シナリオを dict 設定で受け取り、必要な locator/evaluate だけ返す最小 Page。

    dialog_mode:
      "save_ok"       — 保存後しばらく「3つのドット」ローディング → 消えて img 反映
      "save_no_image" — 保存後ローディングが終わらない（反映失敗 → timeout）
      "none"          — モーダルが出ない（input fallback の入口確認用）

    loading_polls: save_ok のとき、ローディングが何ポーリング続いてから完了するか。
    """

    def __init__(self, *, sink, icon_elements, has_input=False,
                 dialog_mode="save_ok", loading_polls=2):
        self.sink = sink
        self.mouse = _FakeMouse(sink)
        self.keyboard = _FakeKeyboard(sink)
        self._icon_elements = icon_elements
        self._has_input = has_input
        self._dialog_mode = dialog_mode
        self._loading_polls = loading_polls

    # ── ファイルがセットされたとき: モーダルを開く（モードに応じて） ──
    def _file_set(self, path, kind):
        self.sink["chooser_files" if kind == "chooser" else "input_files"] = path
        if self._dialog_mode in ("save_ok", "save_no_image"):
            self.sink["dialog_open"] = True

    def _on_dialog_save(self):
        self.sink["dialog_open"] = False  # モーダルが閉じる
        # 保存直後は「3つのドット」ローディングが出る
        self.sink["loading"] = True
        self.sink["img_base"] = self.sink.get("img", 0)
        if self._dialog_mode == "save_ok":
            self.sink["loading_remaining"] = self._loading_polls
        else:  # save_no_image: ローディングが終わらない
            self.sink["loading_remaining"] = 10 ** 9

    def wait_for_timeout(self, ms):
        pass

    def screenshot(self, path=None):
        self.sink.setdefault("screenshots", []).append(path)

    def content(self):
        return "<html></html>"

    def expect_file_chooser(self, timeout=None):
        self.sink["chooser_requested"] = True
        return _FakeChooserCtx(self)

    def evaluate(self, js):
        # ポーリングのたびにローディング残量を減らし、0 で完了＝画像反映
        s = self.sink
        rem = s.get("loading_remaining", 0)
        if rem > 0:
            rem -= 1
            s["loading_remaining"] = rem
            if rem == 0:
                s["loading"] = False
                if self._dialog_mode == "save_ok":
                    s["img"] = s.get("img_base", 0) + 1
        img = s.get("img", 0)
        return {
            "loading": bool(s.get("loading", False)),
            "imgCount": img,
            "hasSrc": img > 0,
            "naturalWidth": 1280 if img > 0 else 0,
            "naturalHeight": 670 if img > 0 else 0,
            "visibleImg": img > 0,
        }

    def locator(self, sel):
        if sel == TITLE_SEL:
            return _FakeLocator([_FakeElement(box={"x": 100, "y": 200, "width": 400, "height": 40})])
        if "has(svg)" in sel or "has(img)" in sel:
            return _FakeLocator(self._icon_elements)
        if "画像をアップロード" in sel:
            visible = self.sink.get("menu_open", False)
            return _FakeLocator([_FakeElement(text="画像をアップロード", visible=visible)])
        if "保存" in sel:  # CROP_DIALOG_SAVE_SELECTORS（必ず dialog scope）
            if self.sink.get("dialog_open"):
                return _FakeLocator([_FakeElement(
                    text="保存", box={"x": 520, "y": 430},
                    on_click=self._on_dialog_save)])
            return _FakeLocator([])
        if sel.startswith("input"):
            if self._has_input:
                return _FakeLocator([_FakeElement(
                    on_set_files=lambda p: self._file_set(p, kind="input"))])
            return _FakeLocator([])
        if any(m in sel for m in ('[role="dialog"]', "ReactModal", "ImageEditor", "imageEditor")):
            # トリミング/位置調整モーダル本体
            return _FakeLocator([_FakeElement(visible=bool(self.sink.get("dialog_open")))]) \
                if self.sink.get("dialog_open") else _FakeLocator([])
        if sel in ("figure img", "img"):
            return _FakeLocator([_FakeElement() for _ in range(self.sink.get("img", 0))])
        return _FakeLocator([])


def _make_image() -> Path:
    sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    p = sc.IMAGES_DIR / "2002-02-02.png"
    p.write_bytes(DUMMY_PNG)
    return p


def _icon_button(open_menu):
    return _FakeElement(
        attrs={"aria-label": "見出し画像を追加"},
        text="",
        box={"x": 110, "y": 165, "width": 32, "height": 32},
        on_click=open_menu,
    )


def test_upload_via_icon_menu_filechooser_and_dialog_save():
    img = _make_image()
    sink: dict = {"menu_open": False, "img": 0}
    page = _FakePage(sink=sink, icon_elements=[_icon_button(
        lambda: sink.__setitem__("menu_open", True))], dialog_mode="save_ok")
    logs: list[str] = []
    try:
        ok = pub.upload_header_image(page, img, log=logs.append, date_label="2002-02-02")
    finally:
        if img.exists():
            img.unlink()

    blob = "\n".join(logs)
    assert ok is True
    # アイコン→メニュー→file chooser→set_files→位置調整モーダル→保存→ローディング→反映
    assert sink.get("menu_open") is True
    assert sink.get("chooser_requested") is True
    assert sink.get("chooser_files") == str(img)
    assert sink.get("dialog_open") is False  # モーダルは閉じている
    assert sink.get("loading") is False      # 3つのドットが消えている
    assert sink.get("img") == 1              # 見出し画像が反映された
    # 期待ログ（要件5/7）が出ている
    for phrase in (
        "hover 実行", "メニュー項目 found", "file chooser opened", "file set completed",
        "crop/position dialog detected", "dialog save button found",
        "dialog save button clicked", "waiting for dialog to close", "dialog closed",
        "waiting for header image upload to finish", "wait elapsed seconds",
        "loading indicator found", "visible header image found", "candidate img count",
        "header image natural size if available", "header image upload completed",
        "upload_header_image returning True",
    ):
        assert phrase in blob, f"missing log: {phrase}"


def test_upload_waits_while_loading_then_succeeds():
    # 保存直後はローディングが数ポーリング続く。その間は完了扱いせず、消えてから True。
    img = _make_image()
    sink: dict = {"menu_open": False, "img": 0}
    page = _FakePage(sink=sink, icon_elements=[_icon_button(
        lambda: sink.__setitem__("menu_open", True))], dialog_mode="save_ok",
        loading_polls=3)
    logs: list[str] = []
    try:
        ok = pub.upload_header_image(page, img, log=logs.append, date_label="2002-02-02")
    finally:
        if img.exists():
            img.unlink()

    blob = "\n".join(logs)
    assert ok is True
    # ローディング中（true）の観測ログがあり、最終的に completed まで到達している
    assert "loading indicator found true" in blob
    assert "header image upload completed" in blob
    assert "header image upload timeout" not in blob
    # 完了は loading が消えた後（completed が timeout より前・かつ img 反映後）
    assert sink.get("img") == 1


def test_upload_loading_never_finishes_times_out():
    img = _make_image()
    sink: dict = {"menu_open": False, "img": 0}
    # モーダル保存は押せるが、ローディングが終わらない → timeout で False
    page = _FakePage(sink=sink, icon_elements=[_icon_button(
        lambda: sink.__setitem__("menu_open", True))], dialog_mode="save_no_image")
    logs: list[str] = []
    try:
        ok = pub.upload_header_image(page, img, log=logs.append, date_label="2002-02-02")
    finally:
        if img.exists():
            img.unlink()

    blob = "\n".join(logs)
    assert ok is False
    # 保存は押したが、ローディングが消えず timeout → False。3つのドット中は True を返さない
    assert "dialog save button clicked" in blob
    assert "header image upload timeout" in blob
    assert "header image upload completed" not in blob
    assert "upload_header_image returning False" in blob
    # timeout 時に image_ready_timeout の debug が保存される（要件7）
    assert any("image_ready_timeout" in str(p) for p in sink.get("screenshots", []))


def test_upload_via_input_file_fallback():
    img = _make_image()
    sink: dict = {"menu_open": False, "img": 0}
    # アイコン候補ゼロ → メニュー到達できず input[type=file] フォールバック → モーダル保存
    page = _FakePage(sink=sink, icon_elements=[], has_input=True, dialog_mode="save_ok")
    logs: list[str] = []
    try:
        ok = pub.upload_header_image(page, img, log=logs.append, date_label="2002-02-02")
    finally:
        if img.exists():
            img.unlink()

    blob = "\n".join(logs)
    assert ok is True
    # file chooser は使わず、input に set_input_files で渡り、モーダル保存まで進む
    assert sink.get("chooser_requested") is not True
    assert sink.get("input_files") == str(img)
    assert sink.get("img") == 1
    assert "input fallback" in blob
    assert "dialog save button clicked" in blob
    # アイコンが見つからなかった時点で debug screenshot を保存している
    assert sink.get("screenshots")
    assert "debug screenshot 保存" in blob


def test_upload_no_entry_returns_false_and_dumps_debug():
    img = _make_image()
    sink: dict = {"menu_open": False, "img": 0}
    page = _FakePage(sink=sink, icon_elements=[], has_input=False)
    logs: list[str] = []
    try:
        ok = pub.upload_header_image(page, img, log=logs.append, date_label="2002-02-02")
    finally:
        if img.exists():
            img.unlink()

    assert ok is False
    # アップロード口が無ければ False、かつデバッグ採取（スクショ）が走る
    assert sink.get("screenshots")
    assert "見つからなかった" in "\n".join(logs)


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
