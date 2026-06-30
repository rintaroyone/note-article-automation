"""`/note full`（統合パイプライン）の挙動テスト。

各ステップ handler（draft/image/generate-image/save/schedule）を Fake に差し替え、
ルーティング・順序・ゲーティング・再利用/force・dry-run・prepare・最終返信を検証する。
API・note・ブラウザには一切触れない。`python tests/test_slack_full.py` で実行可。
"""

from __future__ import annotations

import sys
from datetime import date as _date, timedelta as _td
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import slack_commands as sc
from src import hashtags as hashtags_mod

TEST_DATE = "2030-06-21"
DRAFT_URL = "https://editor.note.com/notes/full/edit/"


def _paths():
    return (
        sc.DRAFTS_DIR / f"{TEST_DATE}.md",
        sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt",
        sc.IMAGES_DIR / f"{TEST_DATE}.png",
    )


def _cleanup(dates=(TEST_DATE,)):
    led = sc._load_ledger()
    for d in dates:
        for p in (sc.DRAFTS_DIR / f"{d}.md", sc.IMAGE_PROMPTS_DIR / f"{d}.txt",
                  sc.IMAGES_DIR / f"{d}.png"):
            if p.exists():
                p.unlink()
        led.pop(d, None)
    sc._save_ledger(led)


def _date_of(arg):
    return (arg or "").split()[0]


class _Fakes:
    """既存 handler を置き換える日付汎用の Fake 群（実 handler と同じく成果物/台帳を作る）。

    fail_at + fail_date で特定日の特定ステップを失敗させられる（fail_date=None は全日）。
    """

    def __init__(self, *, fail_at=None, fail_date=None, tags=None, image_status="uploaded",
                 schedule_status="scheduled_to_note", no_plans=False, plan_raise=False):
        self.calls = []
        self.fail_at = fail_at
        self.fail_date = fail_date
        self.tags = tags or list(hashtags_mod.REQUIRED_TAGS) + ["雨の日"]
        self.image_status = image_status
        self.schedule_status = schedule_status
        self._all_plans = not no_plans   # 既定は全日 plan あり（reused）
        self._plan_raise = plan_raise
        self.plans = set()               # 自動生成で plan ができた日
        self._orig = {}

    def _should_fail(self, step, d):
        return self.fail_at == step and (self.fail_date is None or self.fail_date == d)

    # ── /note plan の下層関数の Fake ──
    def load_plan_entry(self, data_dir, target):
        if self._all_plans or target in self.plans:
            return {"theme": "テーマ", "title_candidates": [f"【短編小説】{target}"]}
        return None

    def client_model(self):
        return (object(), "fake-model")

    def generate_plan(self, client, model, start, days):
        self.calls.append(("plan_gen", start.isoformat(), days))
        if self._plan_raise:
            raise RuntimeError("plan generation boom")
        return [{"date": (start + _td(k)).isoformat(), "theme": "テーマ"} for k in range(days)]

    def save_plan(self, data_dir, start, days, plan):
        for k in range(days):
            self.plans.add((start + _td(k)).isoformat())
        return ROOT / "data" / "plans" / "fake.json"

    def draft(self, arg):
        d = _date_of(arg)
        self.calls.append("draft")
        if self._should_fail("draft", d):
            return "⚠️ 失敗"
        sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
        (sc.DRAFTS_DIR / f"{d}.md").write_text(f"# 【短編小説】{d}\n\n本文。", encoding="utf-8")
        sc.update_status(d, "drafted", title=f"【短編小説】{d}")
        return "ok"

    def image(self, arg):
        d = _date_of(arg)
        self.calls.append("image")
        if self._should_fail("image_prompt", d):
            return "⚠️ 失敗"
        sc.IMAGE_PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
        (sc.IMAGE_PROMPTS_DIR / f"{d}.txt").write_text("prompt", encoding="utf-8")
        sc.update_status(d, "image_prompt_ready")
        return "ok"

    def generate_image(self, arg):
        d = _date_of(arg)
        self.calls.append(("generate_image", arg))
        if self._should_fail("image_generation", d):
            return "⚠️ 失敗"
        sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        (sc.IMAGES_DIR / f"{d}.png").write_bytes(b"\x89PNG\r\n\x1a\n-x")
        sc.update_status(d, "image_ready")
        return "ok"

    def save(self, arg):
        d = _date_of(arg)
        self.calls.append("save")
        if self._should_fail("save", d):
            sc.update_status(d, "error", note_status="failed")
            return "⚠️ 失敗"
        sc.update_status(d, "saved_to_note", title=f"【短編小説】{d}",
                         draft_url=DRAFT_URL, note_status="saved", image_status=self.image_status)
        return "ok"

    def schedule(self, arg):
        d = _date_of(arg)
        self.calls.append(("schedule", arg))
        st = self.schedule_status
        if self._should_fail("schedule", d):
            st = "schedule_failed"
        if st == "scheduled_to_note":
            sc.update_status(d, "scheduled_to_note", title=f"【短編小説】{d}",
                             draft_url=DRAFT_URL, scheduled_at=arg, tags=self.tags)
        elif st == "schedule_prepared":
            sc.update_status(d, "schedule_prepared", draft_url=DRAFT_URL, tags=self.tags)
        else:
            sc.update_status(d, "error", note_status=st)
        return "ok"

    def __enter__(self):
        self._orig = {
            "handle_draft": sc.handle_draft, "handle_image": sc.handle_image,
            "handle_generate_image": sc.handle_generate_image,
            "handle_save": sc.handle_save, "handle_schedule": sc.handle_schedule,
            "load_plan_entry": sc.load_plan_entry, "generate_plan": sc.generate_plan,
            "save_plan": sc.save_plan, "_client_model": sc._client_model,
        }
        sc.handle_draft = self.draft
        sc.handle_image = self.image
        sc.handle_generate_image = self.generate_image
        sc.handle_save = self.save
        sc.handle_schedule = self.schedule
        sc.load_plan_entry = self.load_plan_entry
        sc.generate_plan = self.generate_plan
        sc.save_plan = self.save_plan
        sc._client_model = self.client_model
        return self

    def __exit__(self, *exc):
        for k, v in self._orig.items():
            setattr(sc, k, v)


# ───────────────────────── ルーティング・引数 ─────────────────────────

def test_full_in_allowed_and_handlers():
    assert "full" in sc.ALLOWED and "autopilot" in sc.ALLOWED
    assert sc._HANDLERS["full"] is sc.handle_full
    assert sc._HANDLERS["autopilot"] is sc.handle_full
    # 既存サブコマンドを壊していない
    assert set(("plan", "draft", "save", "schedule", "image", "generate-image", "status")) <= set(sc.ALLOWED)


def test_parse_single_default_time():
    p = sc._parse_full_args("2030-06-21")
    assert p["error"] is None and p["dates"] == ["2030-06-21"] and p["clock"] == "06:30"


def test_parse_single_explicit_time():
    p = sc._parse_full_args("2030-06-21 07:00")
    assert p["dates"] == ["2030-06-21"] and p["clock"] == "07:00"


def test_parse_ndays():
    p = sc._parse_full_args("2026-06-21 14days")
    assert len(p["dates"]) == 14
    assert p["dates"][0] == "2026-06-21" and p["dates"][-1] == "2026-07-04"
    assert p["clock"] == "06:30"


def test_parse_ndays_with_time():
    p = sc._parse_full_args("2026-06-21 14days 07:00")
    assert len(p["dates"]) == 14 and p["clock"] == "07:00"


def test_parse_nweeks():
    p = sc._parse_full_args("2026-06-21 2weeks")
    assert len(p["dates"]) == 14


def test_parse_to_range():
    p = sc._parse_full_args("2026-06-21 to 2026-07-04")
    assert len(p["dates"]) == 14
    assert p["dates"][0] == "2026-06-21" and p["dates"][-1] == "2026-07-04"


def test_parse_to_range_with_time():
    p = sc._parse_full_args("2026-06-21 to 2026-07-04 07:00")
    assert len(p["dates"]) == 14 and p["clock"] == "07:00"


def test_parse_max_14_ok():
    assert sc._parse_full_args("2026-06-21 14days")["error"] is None


def test_parse_over_14_errors():
    p = sc._parse_full_args("2026-06-21 15days")
    assert p["error"] and "最大" in p["error"]
    p2 = sc._parse_full_args("2026-06-21 to 2026-07-10")  # 20本
    assert p2["error"] and "最大" in p2["error"]


def test_parse_bad_date_errors():
    assert sc._parse_full_args("nope")["error"]


def test_parse_bad_time_errors():
    assert sc._parse_full_args("2026-06-21 99:99")["error"]


def test_parse_end_before_start_errors():
    assert sc._parse_full_args("2026-06-21 to 2026-06-20")["error"]


def test_full_rejects_bad_date():
    assert "日付の形式" in sc.handle_full("nope")


def test_full_range_prepare_forbidden():
    msg = sc.handle_full("2026-06-21 7days --prepare")
    assert "範囲実行では" in msg and "--prepare" in msg


# ───────────────────────── dry-run ─────────────────────────

def test_full_dry_run_calls_no_handlers():
    with _Fakes() as f:
        try:
            msg = sc.handle_full(f"{TEST_DATE} --dry-run")
        finally:
            _cleanup()
    assert f.calls == []                    # どの handler も呼ばない
    assert "dry-run" in msg
    assert "06:30" in msg and "日本標準時" in msg


def test_full_dry_run_does_not_generate_plan():
    # plan が無い日でも dry-run では生成しない（plan状態だけ表示）
    with _Fakes(no_plans=True) as f:
        try:
            msg = sc.handle_full(f"{TEST_DATE} --dry-run")
        finally:
            _cleanup()
    assert not any(isinstance(c, tuple) and c[0] == "plan_gen" for c in f.calls)
    assert f"{TEST_DATE}: planなし" in msg


# ───────────────────────── plan ステップ ─────────────────────────

def test_full_plan_reused_when_exists():
    with _Fakes() as f:  # 既定: plan あり
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    assert not any(isinstance(c, tuple) and c[0] == "plan_gen" for c in f.calls)
    assert "plan: reused" in msg


def test_full_plan_autogenerated_when_missing_then_proceeds():
    with _Fakes(no_plans=True) as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    # plan 自動生成が呼ばれ、その後 draft 以降へ進む
    assert any(isinstance(c, tuple) and c[0] == "plan_gen" for c in f.calls)
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    assert names.index("plan_gen") < names.index("draft")
    assert "/note full 完了" in msg
    assert "plan: ✅" in msg


def test_full_plan_failure_skips_everything():
    with _Fakes(no_plans=True, plan_raise=True) as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    assert "draft" not in names              # plan 失敗で draft 以降は実行されない
    assert "failed at plan" in msg
    assert "reason:" in msg and "/note plan 14days" in msg
    assert "draft: ⏭️" in msg


# ───────────────────────── 正常系（順序・成功返信） ─────────────────────────

def test_full_runs_all_steps_in_order_and_succeeds():
    with _Fakes() as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    # draft→image→generate_image→save→schedule の順で呼ばれる
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    assert names == ["draft", "image", "generate_image", "save", "schedule"]
    # 成功返信にタイトル・URL・予約日時・タグが含まれる
    assert "/note full 完了" in msg
    assert f"タイトル: 【短編小説】{TEST_DATE}" in msg
    assert DRAFT_URL in msg
    assert "2030-06-21 06:30 JST" in msg
    assert "#短編小説" in msg
    assert "画像: uploaded" in msg


def test_full_save_after_image_and_schedule_after_save():
    with _Fakes() as f:
        try:
            sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    assert names.index("generate_image") < names.index("save") < names.index("schedule")


# ───────────────────────── 途中失敗で停止 ─────────────────────────

def test_full_stops_when_image_generation_fails():
    with _Fakes(fail_at="image_generation") as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    # image 生成で失敗 → save / schedule は呼ばれない
    assert "save" not in names
    assert all(not (isinstance(c, tuple) and c[0] == "schedule") for c in f.calls)
    assert "failed at image generation" in msg
    assert "note save: ⏭️" in msg or "note save: skipped" in msg.replace("⏭️", "skipped")


def test_full_schedule_failure_marks_failed():
    with _Fakes(schedule_status="reservation_button_missing") as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    assert "failed at schedule" in msg


def test_full_schedule_uncertain_surfaces_check_note():
    """schedule step が uncertain（押下したが完了未確認）でも完了確認待ちの結果を反映する。"""
    with _Fakes(schedule_status="schedule_uncertain") as f:
        try:
            msg = sc.handle_full(TEST_DATE)
            led = sc._load_ledger().get(TEST_DATE, {})
        finally:
            _cleanup()
    assert "failed at schedule" in msg
    assert "schedule: ⚠️" in msg
    assert "予約投稿ボタンは押しましたが、完了確認が取れませんでした" in msg
    # uncertain は二重操作回避のため error/schedule_uncertain として残す
    assert led.get("note_status") == "schedule_uncertain"


def test_full_image_upload_failure_blocks_schedule():
    # 本文は保存できたが見出し画像アップロード失敗 → schedule に進まない（安全制約）
    with _Fakes(image_status="upload_failed") as f:
        try:
            msg = sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    assert all(not (isinstance(c, tuple) and c[0] == "schedule") for c in f.calls)
    assert "failed at note save" in msg


# ───────────────────────── prepare / force ─────────────────────────

def test_full_prepare_passes_prepare_to_schedule():
    with _Fakes(schedule_status="schedule_prepared") as f:
        try:
            msg = sc.handle_full(f"{TEST_DATE} --prepare")
        finally:
            _cleanup()
    sched_arg = next(c[1] for c in f.calls if isinstance(c, tuple) and c[0] == "schedule")
    assert "--prepare" in sched_arg
    assert "prepare" in msg or "prepared" in msg.lower() or "最終投稿は未実行" in msg


def test_full_reuses_existing_artifacts_without_force():
    # 既存の draft/prompt/image/draft_url があれば再生成しない
    d, p, i = _paths()
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    sc.IMAGE_PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
    sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    d.write_text("# 既存\n\n本文", encoding="utf-8")
    p.write_text("prompt", encoding="utf-8")
    i.write_bytes(b"\x89PNG\r\n\x1a\n")
    sc.update_status(TEST_DATE, "saved_to_note", title="既存", draft_url=DRAFT_URL,
                     note_status="saved", image_status="uploaded")
    with _Fakes() as f:
        try:
            sc.handle_full(TEST_DATE)
        finally:
            _cleanup()
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    # draft/image/generate_image/save は再実行されず、schedule だけ動く
    assert "draft" not in names
    assert "image" not in names
    assert "generate_image" not in names
    assert "save" not in names
    assert any(isinstance(c, tuple) and c[0] == "schedule" for c in f.calls)


def test_full_force_regenerates_artifacts():
    d, p, i = _paths()
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    d.write_text("# 既存\n\n本文", encoding="utf-8")
    sc.update_status(TEST_DATE, "saved_to_note", draft_url=DRAFT_URL, note_status="saved",
                     image_status="uploaded")
    with _Fakes() as f:
        try:
            sc.handle_full(f"{TEST_DATE} --force")
        finally:
            _cleanup()
    names = [c[0] if isinstance(c, tuple) else c for c in f.calls]
    # --force なら既存があっても draft/image/generate_image/save を再実行
    assert names[:4] == ["draft", "image", "generate_image", "save"]
    # generate-image には --force が渡る
    gi_arg = next(c[1] for c in f.calls if isinstance(c, tuple) and c[0] == "generate_image")
    assert "--force" in gi_arg


# ───────────────────────── 範囲実行 ─────────────────────────

RANGE_START = "2030-07-01"
RANGE_DATES = [(_date.fromisoformat(RANGE_START) + _td(days=i)).isoformat() for i in range(3)]


def _names(calls):
    return [c[0] if isinstance(c, tuple) else c for c in calls]


def test_full_range_dry_run_no_calls():
    with _Fakes() as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days --dry-run")
        finally:
            _cleanup(RANGE_DATES)
    assert f.calls == []
    assert "dry-run" in msg
    assert "（3本）" in msg
    for d in RANGE_DATES:
        assert d in msg            # 各日付の状態行


def test_full_range_runs_each_date_sequentially():
    with _Fakes() as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    # 3日とも schedule まで実行
    sched_dates = [c[1].split()[0] for c in f.calls if isinstance(c, tuple) and c[0] == "schedule"]
    assert sched_dates == RANGE_DATES        # 日付順に逐次
    assert "成功: 3 / 失敗: 0" in msg


def test_full_range_continues_after_failure():
    mid = RANGE_DATES[1]
    with _Fakes(fail_at="image_generation", fail_date=mid) as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    # 失敗日があっても次へ進む → 成功2 / 失敗1
    assert "成功: 2 / 失敗: 1" in msg
    assert f"{mid}: failed at image generation" in msg
    # 失敗日は schedule に進まない、他日は進む
    sched_dates = [c[1].split()[0] for c in f.calls if isinstance(c, tuple) and c[0] == "schedule"]
    assert mid not in sched_dates
    assert RANGE_DATES[0] in sched_dates and RANGE_DATES[2] in sched_dates


def test_full_range_stop_on_error_halts():
    first = RANGE_DATES[0]
    with _Fakes(fail_at="image_generation", fail_date=first) as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days --stop-on-error")
        finally:
            _cleanup(RANGE_DATES)
    # 最初の失敗で停止 → 後続日付は一切実行されない
    assert "途中で停止" in msg
    later = {c for c in _names(f.calls)}
    sched_dates = [c[1].split()[0] for c in f.calls if isinstance(c, tuple) and c[0] == "schedule"]
    assert sched_dates == []                 # どの日も schedule 未到達
    # 2日目以降の draft も呼ばれない（最初の日で止まる）
    assert _names(f.calls).count("draft") == 1


def test_full_range_image_upload_failure_blocks_schedule():
    with _Fakes(image_status="upload_failed") as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    # 全日、画像アップロード失敗で save 止まり → schedule 未実行
    assert all(not (isinstance(c, tuple) and c[0] == "schedule") for c in f.calls)
    assert "成功: 0 / 失敗: 3" in msg


def test_full_range_schedule_failure_marks_only_that_day():
    bad = RANGE_DATES[2]
    with _Fakes(fail_at="schedule", fail_date=bad) as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    assert "成功: 2 / 失敗: 1" in msg
    assert f"{bad}: failed at schedule" in msg


def test_full_range_schedule_uncertain_processed_in_order():
    """範囲実行で予約完了が確認できない（uncertain）日も、逐次・1件ずつ確認後に次へ進む。"""
    with _Fakes(schedule_status="schedule_uncertain") as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    # 各日 schedule まで到達し、日付順に逐次実行されている（1件ずつ完了確認後に次へ）
    sched_dates = [c[1].split()[0] for c in f.calls if isinstance(c, tuple) and c[0] == "schedule"]
    assert sched_dates == RANGE_DATES
    # uncertain は失敗扱いで集計し、完了未確認の理由を出す
    assert "成功: 0 / 失敗: 3" in msg
    assert "reservation clicked but completion unconfirmed" in msg


def test_full_range_fills_missing_plans_then_runs():
    # plan が無い範囲 → 不足日だけ plan 補完してから各日の pipeline へ進む
    with _Fakes(no_plans=True) as f:
        try:
            msg = sc.handle_full(f"{RANGE_START} 3days")
        finally:
            _cleanup(RANGE_DATES)
    plan_gen_dates = sorted({c[1] for c in f.calls if isinstance(c, tuple) and c[0] == "plan_gen"})
    assert plan_gen_dates == RANGE_DATES     # 3日とも補完された
    assert "成功: 3 / 失敗: 0" in msg


def test_full_range_records_failed_step_in_status():
    mid = RANGE_DATES[1]
    with _Fakes(fail_at="image_generation", fail_date=mid):
        try:
            sc.handle_full(f"{RANGE_START} 3days")
            led = sc._load_ledger().get(mid, {})
            assert led.get("status") == "error"
            assert led.get("failed_step") == "image_generation"
        finally:
            _cleanup(RANGE_DATES)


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
