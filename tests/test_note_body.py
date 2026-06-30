"""note 本文クレンジング・段落整形のテスト。

pytest があれば `pytest tests/test_note_body.py`、無くても
`python tests/test_note_body.py` で実行できる（依存なしの assert ベース）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.note_body import (
    strip_draft_metadata,
    format_story_paragraphs,
    prepare_body_for_note,
)

# drafts/2026-06-20.md と同じ構造（メタ＋タイトル＋整形済み本文）の縮小版
DRAFT_BODY_WITH_META = (
    "<!-- date: 2026-06-20 -->\n"
    "<!-- theme: 雨の日の厨房 -->\n"
    "<!-- tone: dialogue_focused -->\n"
    "<!-- titles: 【短編小説】フライパンを煮る / 【短編小説】重曹と、雨 -->\n"
    "\n"
    "外が光った、と思った瞬間に雷が鳴って、雨が倍になった。\n"
    "\n"
    "厨房の換気扇がうなるように回っている。窓はない。それだけ。\n"
    "\n"
    "「あの、山岸さん」\n"
    "\n"
    "振り返ると、田沼が焦げ付いたフライパンを持って立っていた。\n"
    "\n"
    "「なに」\n"
)


def test_strip_removes_html_comments():
    out = strip_draft_metadata(DRAFT_BODY_WITH_META)
    assert "<!--" not in out and "-->" not in out
    assert "date:" not in out and "tone:" not in out and "titles:" not in out
    # 本文は残る
    assert "外が光った" in out


def test_body_does_not_start_with_metadata_comment():
    out = prepare_body_for_note(DRAFT_BODY_WITH_META)
    assert not out.lstrip().startswith("<!--")
    assert out.lstrip().startswith("外が光った")


def test_blank_line_between_paragraphs():
    out = prepare_body_for_note(DRAFT_BODY_WITH_META)
    # 段落区切りは空行（\n\n）で表現されていること
    assert "\n\n" in out
    # 3 連続以上の改行（空行が 2 つ以上）は残さない
    assert "\n\n\n" not in out
    paras = [p for p in out.split("\n\n") if p.strip()]
    assert len(paras) >= 4


def test_dense_block_is_split_into_readable_paragraphs():
    # 空行が一切ない 1 ブロック → 文・会話で読みやすく割られる
    dense = (
        "外は雨だった。彼は皿を洗う手を止めた。"
        "「あの、すみません」「なに」「これ、どうすればいいですか」"
        "彼はしばらく考えた。"
    )
    out = format_story_paragraphs(dense)
    paras = [p for p in out.split("\n\n") if p.strip()]
    # 1 段落に詰まっていない
    assert len(paras) >= 3
    # 会話文が独立した段落として改行されている
    assert any(p.startswith("「") for p in paras)
    # 段落間に空行
    assert "\n\n" in out


def test_already_formatted_text_is_preserved():
    # すでに段落分けされた本文は構造を保つ（作者の意図を壊さない）
    formatted = (
        "厨房の換気扇がうなるように回っている。皿を洗う手を止めないまま、"
        "山岸は外の音を聞いていた。窓はない。排水溝を水が流れていく音と、"
        "換気扇と、雨。それだけ。\n\n"
        "「あの、山岸さん」\n\n"
        "振り返ると、田沼が立っていた。"
    )
    out = format_story_paragraphs(formatted)
    before = [p for p in formatted.split("\n\n") if p.strip()]
    after = [p for p in out.split("\n\n") if p.strip()]
    # 5 文の地の文段落も勝手に割らない（段落数が変わらない）
    assert len(after) == len(before) == 3


def test_prepare_body_is_idempotent():
    once = prepare_body_for_note(DRAFT_BODY_WITH_META)
    twice = prepare_body_for_note(once)
    assert once == twice


def test_stray_markdown_heading_removed_from_note_body():
    # 万一 body に見出し行が紛れても note 本文には残さない
    text = "# 【短編小説】タイトル\n\n本文の一行目。"
    out = prepare_body_for_note(text)
    assert "タイトル" not in out.splitlines()[0] if out.splitlines() else True
    assert not out.startswith("#")
    assert "本文の一行目" in out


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
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
