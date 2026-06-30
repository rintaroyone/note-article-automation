"""`/note generate-image YYYY-MM-DD`（実画像生成）の挙動テスト。

OpenAI 画像生成APIには触れず、generate_header_image を差し替えて
ルーティング・入力検証・保存・上書き制御・ステータス連携を検証する。
pytest が無くても `python tests/test_slack_generate_image.py` で実行できる。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import slack_commands as sc

TEST_DATE = "1997-10-20"
PROMPT_TEXT = (
    "雨の厨房の静かな情景、横長構図。人物の顔は描かない。淡い光、余白多め、"
    "写実とイラストの中間に少しアニメ風のやわらかさ。文字なし、ロゴなし。"
)
DUMMY_PNG = b"\x89PNG\r\n\x1a\n-dummy-generated"
PREEXISTING_PNG = b"\x89PNG\r\n\x1a\n-preexisting"


def _write_prompt():
    sc.IMAGE_PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
    (sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt").write_text(PROMPT_TEXT, encoding="utf-8")


def _cleanup():
    for p in (
        sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt",
        sc.IMAGES_DIR / f"{TEST_DATE}.png",
    ):
        if p.exists():
            p.unlink()
    ledger = sc._load_ledger()
    if TEST_DATE in ledger:
        del ledger[TEST_DATE]
        sc._save_ledger(ledger)


def _fake_generator(calls):
    """generate_header_image の代役。呼ばれたら DUMMY_PNG を書き出す。"""
    def _gen(prompt_text, output_path, *args, **kwargs):
        calls.append(prompt_text)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(DUMMY_PNG)
        return output_path
    return _gen


def test_generate_image_is_routed():
    assert "generate-image" in sc.ALLOWED
    assert "generate-image" in sc._HANDLERS


def test_generate_image_rejects_bad_date():
    msg = sc.handle_generate_image("not-a-date")
    assert "日付の形式" in msg


def test_generate_image_requires_prompt_file():
    _cleanup()  # プロンプト不在を保証
    msg = sc.handle_generate_image("2000-03-03")
    assert "画像プロンプトが見つかりません" in msg
    assert "/note image" in msg


def test_generate_image_creates_png():
    _write_prompt()
    calls = []
    orig = sc.header_image_mod.generate_header_image
    sc.header_image_mod.generate_header_image = _fake_generator(calls)
    try:
        msg = sc.dispatch(f"generate-image {TEST_DATE}")
        png = sc.IMAGES_DIR / f"{TEST_DATE}.png"
        assert png.exists(), "output/images に PNG が保存されていない"
        assert png.read_bytes() == DUMMY_PNG
        assert len(calls) == 1
        # プロンプト全体が API に渡っている
        assert "横長構図" in calls[0]
        # Slack 応答に保存パス・プレビュー・image_ready の案内
        assert "output/images" in msg
        assert "横長構図" in msg
        assert "image_ready" in msg
    finally:
        sc.header_image_mod.generate_header_image = orig
        _cleanup()


def test_generate_image_does_not_overwrite_existing():
    _write_prompt()
    sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    png = sc.IMAGES_DIR / f"{TEST_DATE}.png"
    png.write_bytes(PREEXISTING_PNG)
    calls = []
    orig = sc.header_image_mod.generate_header_image
    sc.header_image_mod.generate_header_image = _fake_generator(calls)
    try:
        msg = sc.handle_generate_image(TEST_DATE)
        assert "既にあります" in msg
        assert "--force" in msg
        # 生成関数は呼ばれず、ファイルも元のまま
        assert len(calls) == 0
        assert png.read_bytes() == PREEXISTING_PNG
    finally:
        sc.header_image_mod.generate_header_image = orig
        _cleanup()


def test_generate_image_force_overwrites():
    _write_prompt()
    sc.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    png = sc.IMAGES_DIR / f"{TEST_DATE}.png"
    png.write_bytes(PREEXISTING_PNG)
    calls = []
    orig = sc.header_image_mod.generate_header_image
    sc.header_image_mod.generate_header_image = _fake_generator(calls)
    try:
        msg = sc.handle_generate_image(f"{TEST_DATE} --force")
        assert len(calls) == 1
        assert png.read_bytes() == DUMMY_PNG  # 上書きされた
        assert "生成しました" in msg
    finally:
        sc.header_image_mod.generate_header_image = orig
        _cleanup()


def test_status_returns_image_ready_after_generation():
    _write_prompt()
    orig = sc.header_image_mod.generate_header_image
    sc.header_image_mod.generate_header_image = _fake_generator([])
    try:
        sc.handle_generate_image(TEST_DATE)
        ledger = sc._load_ledger()
        # PNG が存在するので image_prompt_ready より image_ready が優先される
        assert sc._effective_status(TEST_DATE, ledger) == "image_ready"
        assert ledger.get(TEST_DATE, {}).get("status") == "image_ready"
        status_out = sc.handle_status("")
        assert "image_ready" in status_out
    finally:
        sc.header_image_mod.generate_header_image = orig
        _cleanup()


def test_existing_subcommands_intact():
    expected = ("plan", "draft", "save", "status", "image", "generate-image")
    assert set(expected) <= set(sc.ALLOWED)
    for sub in expected:
        assert sub in sc._HANDLERS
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
