"""`/note image YYYY-MM-DD`（見出し画像プロンプト生成）の挙動テスト。

Anthropic API・画像生成・note には触れず、generate_image_prompt を差し替えて
ルーティング・保存・ステータス連携・必須トーン要素を検証する。
pytest が無くても `python tests/test_slack_image.py` で実行できる。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import slack_commands as sc
from src import image_prompt as image_prompt_mod

TEST_DATE = "1999-11-30"
DRAFT_TEXT = (
    "<!-- date: 1999-11-30 -->\n"
    "<!-- theme: 雨の日の厨房 -->\n"
    "<!-- tone: dialogue_focused -->\n"
    "<!-- titles: 【短編小説】テスト画像 -->\n"
    "# 【短編小説】テスト画像\n"
    "\n"
    "外は雨だった。彼は皿を洗う手を止めた。\n"
    "\n"
    "「あの、すみません」\n"
)

# テスト用に generate_image_prompt が返す擬似プロンプト（必須要素入り）
FAKE_PROMPT = (
    "雨の日の小さな厨房、横長構図。湯気の立つフライパンと濡れた布巾、積まれた白い皿。"
    "人物の顔は描かない。手元と足元、淡い光、外の雨の気配。少し切ない静かな余韻、"
    "写実とイラストの中間に少しアニメ風のやわらかさ。余白多め、文字なし、ロゴなし。"
)


def _write_draft():
    sc.DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    path = sc.DRAFTS_DIR / f"{TEST_DATE}.md"
    path.write_text(DRAFT_TEXT, encoding="utf-8")
    return path


def _cleanup():
    for p in (
        sc.DRAFTS_DIR / f"{TEST_DATE}.md",
        sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt",
    ):
        if p.exists():
            p.unlink()
    # ステータス台帳からテスト日付を除去
    ledger = sc._load_ledger()
    if TEST_DATE in ledger:
        del ledger[TEST_DATE]
        sc._save_ledger(ledger)


class _FakeMessages:
    def __init__(self, text):
        self._text = text

    def create(self, **kwargs):
        class _Block:
            def __init__(self, t):
                self.text = t

        class _Resp:
            def __init__(self, t):
                self.content = [_Block(t)]

        return _Resp(self._text)


class _FakeClient:
    def __init__(self, text):
        self.messages = _FakeMessages(text)


def _patch_generation(fake_text=FAKE_PROMPT):
    """_client_model と generate_image_prompt を本物そっくりに差し替える。"""
    sc._client_model = lambda: (_FakeClient(fake_text), "fake-model")


def test_image_command_is_routed():
    assert "image" in sc.ALLOWED
    assert "image" in sc._HANDLERS


def test_image_rejects_bad_date():
    msg = sc.handle_image("not-a-date")
    assert "日付の形式" in msg


def test_image_missing_draft():
    # draft が無ければ案内を返す（生成に進まない）
    msg = sc.handle_image("2000-02-02")
    assert "下書きが見つかりません" in msg


def test_image_generates_and_saves_prompt():
    _write_draft()
    orig_client = sc._client_model
    _patch_generation()
    try:
        msg = sc.dispatch(f"image {TEST_DATE}")
        out_path = sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt"
        assert out_path.exists(), "プロンプトが output/image_prompts に保存されていない"
        saved = out_path.read_text(encoding="utf-8")
        # 必須トーン要素
        for phrase in ("横長構図", "人物の顔は描かない", "文字なし", "ロゴなし"):
            assert phrase in saved, f"必須要素が欠けている: {phrase}"
        # Slack 応答にプロンプト全文と保存パスが含まれる
        assert "横長構図" in msg
        assert "output/image_prompts" in msg
        # 画像生成・note 未実行の明示
        assert "まだ" in msg
    finally:
        sc._client_model = orig_client
        _cleanup()


def test_status_reflects_image_prompt_ready():
    _write_draft()
    orig_client = sc._client_model
    _patch_generation()
    try:
        sc.handle_image(TEST_DATE)
        # _effective_status がファイル存在から image_prompt_ready を返す
        ledger = sc._load_ledger()
        assert sc._effective_status(TEST_DATE, ledger) == "image_prompt_ready"
        # /note status の一覧にも反映される
        status_out = sc.handle_status("")
        assert "image_prompt_ready" in status_out
        # 台帳にも記録されている
        assert ledger.get(TEST_DATE, {}).get("status") == "image_prompt_ready"
    finally:
        sc._client_model = orig_client
        _cleanup()


def test_required_phrases_enforced_even_if_model_omits():
    # モデルが必須要素を落としても _ensure_constraints が補う
    text = "雨の厨房の静かな情景。淡い光と濡れた布巾。"
    out = image_prompt_mod._ensure_constraints(image_prompt_mod._to_single_paragraph(text))
    for phrase in image_prompt_mod.REQUIRED_PHRASES:
        assert phrase in out


def test_prompt_is_single_paragraph():
    # 箇条書き・改行を渡しても1段落に整形される
    messy = "- 雨の厨房\n- 横長構図\n\n人物の顔は描かない、文字なし、ロゴなし"
    out = image_prompt_mod._to_single_paragraph(messy)
    assert "\n" not in out
    assert not out.startswith("-")


def test_existing_subcommands_intact():
    # plan/draft/save/status を壊していない
    assert set(("plan", "draft", "save", "status", "image")) <= set(sc.ALLOWED)
    assert "save" in sc._HANDLERS and "status" in sc._HANDLERS
    # 既存の image_ready ステータス（実画像）の概念は残っている
    assert "image_ready" in sc._STATUS_EMOJI
    assert "image_prompt_ready" in sc._STATUS_EMOJI
    out = sc.dispatch("status")
    assert isinstance(out, str) and out


def test_image_prompt_template_reflects_new_taste():
    # prompts/image_prompt.md（/note image・/note full 共通）に新しい明るめテイストが入っている
    from src.config import load_prompt

    p = load_prompt("image_prompt")
    blob = (p.get("system", "") + "\n" + p.get("user", ""))
    # 新しい共通スタイル文の要素
    for kw in ("明るく温かい", "写実とイラストの中間", "やわらかな自然光",
               "読者が開きたくなる", "横長", "文字なし", "ロゴなし"):
        assert kw in blob, f"image prompt template missing taste keyword: {kw}"
    # 暗すぎない 指示が含まれる
    assert "暗すぎない" in blob
    # 顔アップを避ける指示が含まれる（顔は大きく描かない／顔のアップ）
    assert "大きく描かない" in blob
    assert "顔のアップ" in blob
    # 避けたい方向（避けること）も明記されている
    assert "避けること" in blob
    # 必須トーン要素の保険は維持
    assert image_prompt_mod.REQUIRED_PHRASES


def test_image_required_phrases_match_new_policy():
    # 保険フレーズが新方針（顔は大きく描かない・文字/ロゴなし・横長）に更新されている
    assert "横長" in image_prompt_mod.REQUIRED_PHRASES
    assert "顔は大きく描かない" in image_prompt_mod.REQUIRED_PHRASES
    assert "文字なし" in image_prompt_mod.REQUIRED_PHRASES
    assert "ロゴなし" in image_prompt_mod.REQUIRED_PHRASES


def test_image_and_full_share_same_common_style():
    # /note image と /note full は同じ共通スタイル（load_prompt("image_prompt")）を使う。
    # full の image_prompt ステップは handle_image を呼ぶ実装になっている。
    import inspect

    from src.config import load_prompt

    blob = "\n".join(load_prompt("image_prompt").values())
    assert "明るく温かい" in blob
    # run_full_pipeline が image プロンプト生成に handle_image を使っている
    src_full = inspect.getsource(sc.run_full_pipeline)
    assert "handle_image(target)" in src_full


def test_image_accepts_force_flag():
    # `/note image YYYY-MM-DD --force` がエラーにならず日付として解釈される
    _write_draft()
    orig_client = sc._client_model
    _patch_generation()
    try:
        msg = sc.handle_image(f"{TEST_DATE} --force")
        assert "日付の形式" not in msg
        assert (sc.IMAGE_PROMPTS_DIR / f"{TEST_DATE}.txt").exists()
    finally:
        sc._client_model = orig_client
        _cleanup()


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
