"""テーマ計画（/note plan）の多様性チェックと Slack 表示のテスト。

Anthropic API・note には触れず、generate_plan / save_plan / _client_model を
差し替えて、category・分布サマリー・多様性警告・既存plan保護（--force）を検証する。
pytest が無くても `python tests/test_plan_diversity.py` で実行できる。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import slack_commands as sc
from src import article_planner as ap


# ───────────────────────── check_plan_diversity（純粋関数） ─────────────────────────

def _entry(date, category="family", tone="warm", motif="タオル", theme="", seasonality=""):
    return {
        "date": date,
        "title_hint": f"{motif}の話",
        "category": category,
        "theme": theme or f"{category}の小さな話",
        "motif": motif,
        "tone": tone,
        "seasonality": seasonality,
        "avoid": [],
        "title_candidates": [f"{motif}の話"],
        "short_summary": "方向性メモ。",
    }


def test_consecutive_category_warns():
    plan = [
        _entry("2026-07-01", category="family", tone="warm", motif="タオル"),
        _entry("2026-07-02", category="family", tone="lively", motif="食卓"),  # 連続category
        _entry("2026-07-03", category="work", tone="hopeful", motif="名刺"),
    ]
    warnings = ap.check_plan_diversity(plan)
    assert any(w.startswith("repeated category: family") for w in warnings), warnings


def test_consecutive_tone_warns():
    plan = [
        _entry("2026-07-01", category="family", tone="warm", motif="タオル"),
        _entry("2026-07-02", category="work", tone="warm", motif="名刺"),  # 連続tone
    ]
    warnings = ap.check_plan_diversity(plan)
    assert any(w.startswith("repeated tone: warm") for w in warnings), warnings


def test_rain_over_cap_warns():
    # 雨・梅雨系が上限(2)を超える → 警告
    plan = []
    cats = ["family", "work", "food", "school", "sports"]
    for i in range(5):
        plan.append(_entry(f"2026-07-0{i + 1}", category=cats[i], tone="warm",
                            motif=f"傘{i}", theme="雨上がりの帰り道", seasonality="梅雨"))
    warnings = ap.check_plan_diversity(plan)
    assert any("rain/梅雨 related themes" in w for w in warnings), warnings
    # 件数表記（例: 5/5）が入っている
    assert any("rain/梅雨 related themes: 5/5" in w for w in warnings), warnings


def test_rain_within_cap_no_warn():
    plan = [
        _entry("2026-07-01", category="family", tone="warm", motif="タオル"),
        _entry("2026-07-02", category="work", tone="lively", motif="傘", theme="雨上がりの道"),
        _entry("2026-07-03", category="food", tone="hopeful", motif="氷"),
    ]
    warnings = ap.check_plan_diversity(plan)
    assert not any("rain/梅雨" in w for w in warnings), warnings


def test_tanabata_over_cap_warns():
    plan = []
    cats = ["family", "work", "food"]
    for i in range(3):
        plan.append(_entry(f"2026-07-0{i + 1}", category=cats[i], tone="warm",
                            motif=f"短冊{i}", theme="七夕の夜", seasonality="七夕"))
    warnings = ap.check_plan_diversity(plan)
    assert any("七夕/短冊 related themes" in w for w in warnings), warnings


def test_motif_repeat_detected():
    # 直近3日以内に同じ主要モチーフ → 検出
    plan = [
        _entry("2026-07-01", category="family", tone="warm", motif="タオル"),
        _entry("2026-07-02", category="work", tone="lively", motif="名刺"),
        _entry("2026-07-03", category="food", tone="hopeful", motif="タオル"),  # 3日以内に再登場
    ]
    warnings = ap.check_plan_diversity(plan)
    assert any("repeated motif" in w and "タオル" in w for w in warnings), warnings


def test_motif_repeat_outside_window_ok():
    # 4日以上空けば motif 重複としては警告しない
    plan = [
        _entry("2026-07-01", category="family", tone="warm", motif="タオル"),
        _entry("2026-07-02", category="work", tone="lively", motif="名刺"),
        _entry("2026-07-03", category="food", tone="hopeful", motif="氷"),
        _entry("2026-07-04", category="school", tone="nostalgic", motif="鞄"),
        _entry("2026-07-05", category="sports", tone="bittersweet", motif="タオル"),  # 4日後
    ]
    warnings = ap.check_plan_diversity(plan)
    assert not any("repeated motif" in w for w in warnings), warnings


def test_clean_plan_no_warnings():
    cats = ["family", "work", "food", "school", "sports", "travel", "friendship"]
    tones = ["warm", "lively", "humorous", "bittersweet", "hopeful", "nostalgic", "very_quiet"]
    motifs = ["タオル", "名刺", "氷菓", "鞄", "ボール", "切符", "コーヒー"]
    plan = [_entry(f"2026-07-0{i + 1}", category=cats[i], tone=tones[i], motif=motifs[i])
            for i in range(7)]
    assert ap.check_plan_diversity(plan) == []


# ───────────────────────── category 分布 ─────────────────────────

def test_category_distribution_format():
    cats = ["family", "family", "work", "food"]
    plan = [_entry(f"2026-07-0{i + 1}", category=cats[i], motif=f"m{i}") for i in range(4)]
    dist = ap.format_category_distribution(plan)
    assert "family 2" in dist
    assert "work 1" in dist
    assert "food 1" in dist
    # 多い順に並ぶ（family が先頭）
    assert dist.split("/")[0].strip().startswith("family")


# ───────────────────────── handle_plan（Slack 表示・force保護） ─────────────────────────

PLAN_DATE = "2099-01-01"
PLAN_DAYS = 14
PLAN_PATH = sc.PLANS_DIR / f"{PLAN_DATE}_{PLAN_DAYS}days.json"

_FAKE_PLAN = [
    _entry("2099-01-01", category="family", tone="warm", motif="タオル"),
    _entry("2099-01-02", category="work", tone="lively", motif="名刺"),
    _entry("2099-01-03", category="food", tone="humorous", motif="氷菓"),
]


def _cleanup_ledger():
    ledger = sc._load_ledger()
    changed = False
    for e in _FAKE_PLAN:
        if e["date"] in ledger:
            del ledger[e["date"]]
            changed = True
    if changed:
        sc._save_ledger(ledger)


class _PlanFakes:
    """generate_plan / save_plan / _client_model を差し替える簡易コンテキスト。"""

    def __init__(self, plan):
        self.plan = plan
        self.gen_calls = 0

    def generate_plan(self, client, model, start, days):
        self.gen_calls += 1
        return self.plan

    def save_plan(self, data_dir, start, days, plan):
        return ROOT / "data" / "plans" / "fake.json"

    def __enter__(self):
        self._orig = (sc.generate_plan, sc.save_plan, sc._client_model)
        sc.generate_plan = self.generate_plan
        sc.save_plan = self.save_plan
        sc._client_model = lambda: (object(), "fake-model")
        return self

    def __exit__(self, *exc):
        sc.generate_plan, sc.save_plan, sc._client_model = self._orig
        _cleanup_ledger()


def test_plan_display_includes_category_and_distribution():
    if PLAN_PATH.exists():
        PLAN_PATH.unlink()
    with _PlanFakes(_FAKE_PLAN) as f:
        msg = sc.handle_plan(f"{PLAN_DATE} {PLAN_DAYS}days --force")
    # 各日の行に category が出ている
    assert "family" in msg and "work" in msg and "food" in msg
    # 分布サマリー
    assert "カテゴリ分布:" in msg
    assert "family 1" in msg or "family" in msg.split("カテゴリ分布:")[1]
    assert f.gen_calls == 1


def test_plan_display_shows_diversity_warning():
    # category 連続のプランを返すと警告セクションが出る
    bad = [
        _entry("2099-01-01", category="family", tone="warm", motif="タオル"),
        _entry("2099-01-02", category="family", tone="warm", motif="食卓"),
    ]
    if PLAN_PATH.exists():
        PLAN_PATH.unlink()
    with _PlanFakes(bad):
        msg = sc.handle_plan(f"{PLAN_DATE} {PLAN_DAYS}days --force")
    assert "theme diversity warning" in msg
    assert "repeated category: family" in msg


def test_plan_not_overwritten_without_force():
    # 既存 plan ファイルがあるとき --force なしでは生成しない（上書きしない）
    sc.PLANS_DIR.mkdir(parents=True, exist_ok=True)
    PLAN_PATH.write_text('{"plan": []}', encoding="utf-8")
    try:
        with _PlanFakes(_FAKE_PLAN) as f:
            msg = sc.handle_plan(f"{PLAN_DATE} {PLAN_DAYS}days")
        assert "既に同じプラン" in msg
        assert "--force" in msg
        assert f.gen_calls == 0          # 生成は呼ばれていない
    finally:
        if PLAN_PATH.exists():
            PLAN_PATH.unlink()


def test_plan_force_regenerates_existing():
    # 既存 plan があっても --force なら再生成する
    sc.PLANS_DIR.mkdir(parents=True, exist_ok=True)
    PLAN_PATH.write_text('{"plan": []}', encoding="utf-8")
    try:
        with _PlanFakes(_FAKE_PLAN) as f:
            msg = sc.handle_plan(f"{PLAN_DATE} {PLAN_DAYS}days --force")
        assert "テーマ計画を作成しました" in msg
        assert f.gen_calls == 1
    finally:
        if PLAN_PATH.exists():
            PLAN_PATH.unlink()


def test_plan_force_plan_alias_accepted():
    # --force-plan も再生成フラグとして受け付ける
    if PLAN_PATH.exists():
        PLAN_PATH.unlink()
    sc.PLANS_DIR.mkdir(parents=True, exist_ok=True)
    PLAN_PATH.write_text('{"plan": []}', encoding="utf-8")
    try:
        with _PlanFakes(_FAKE_PLAN) as f:
            msg = sc.handle_plan(f"{PLAN_DATE} {PLAN_DAYS}days --force-plan")
        assert "テーマ計画を作成しました" in msg
        assert f.gen_calls == 1
    finally:
        if PLAN_PATH.exists():
            PLAN_PATH.unlink()


def test_full_parses_force_plan_flag():
    # /note full が --force-plan を解釈する
    p = sc._parse_full_args("2099-01-01 14days --force-plan")
    assert p["error"] is None
    assert p["force_plan"] is True
    # 通常の --force とは独立
    assert p["force"] is False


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
