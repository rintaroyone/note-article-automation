"""note 本文用の本文クレンジング・段落整形。

draft（drafts/YYYY-MM-DD.md）には管理用の HTML コメント（date/theme/tone/titles）を
残してよいが、note へ投入する本文には絶対に含めない。ここで一括して落とす。
あわせて、densely 詰まった本文を読みやすい段落に分ける。

依存を持たない純粋関数だけを置く（slack_commands.py からも、スタンドアロンの
scripts/publish_drafts_to_note.py からも import できるようにするため）。

公開・保存・ネットワークには一切触れない。文字列を受けて文字列を返すだけ。
"""

from __future__ import annotations

import re

# <!-- ... --> 形式のコメント（複数行にまたがっても可）
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
# 文末記号（地の文）
_SENTENCE_ENDERS = "。！？"
# 開き / 閉じ括弧
_OPEN_QUOTES = "「『（("
_CLOSE_QUOTES = "」』）)"


def strip_draft_metadata(text: str) -> str:
    """本文から `<!-- ... -->` のメタデータコメントを取り除く。

    date/theme/tone/titles などの管理用コメントは draft に残してよいが、
    note 本文には含めないため、ここで全て除去する。コメント除去で空いた
    行頭の余分な空行もならす。
    """
    if not text:
        return ""
    cleaned = _COMMENT_RE.sub("", text)
    # コメントが消えて残った連続する空行を 1 つにまとめ、前後の空白を落とす
    cleaned = re.sub(r"\n[ \t]*\n[ \t]*(\n[ \t]*)+", "\n\n", cleaned)
    return cleaned.strip()


def _split_sentences(block: str) -> list[str]:
    """1 ブロックを文・会話単位に分割する。括弧内の句点では切らない。"""
    sentences: list[str] = []
    buf = ""
    depth = 0
    for ch in block:
        buf += ch
        if ch in _OPEN_QUOTES:
            depth += 1
        elif ch in _CLOSE_QUOTES:
            depth = max(0, depth - 1)
            if depth == 0:  # 会話の閉じ括弧 → ここで一区切り
                sentences.append(buf.strip())
                buf = ""
        elif ch in _SENTENCE_ENDERS and depth == 0:
            sentences.append(buf.strip())
            buf = ""
    if buf.strip():
        sentences.append(buf.strip())
    return [s for s in sentences if s]


def _is_dialogue(sentence: str) -> bool:
    return sentence[:1] in "「『"


def _split_dense_block(block: str, max_sentences: int) -> list[str]:
    """段落分けされていない 1 ブロックを、読みやすい段落のリストに分ける。

    - 会話文（「で始まる）は会話ごとに 1 段落
    - 地の文は max_sentences 文ずつのまとまりに分ける
    """
    paragraphs: list[str] = []
    buf: list[str] = []
    for s in _split_sentences(block):
        if _is_dialogue(s):
            if buf:
                paragraphs.append("".join(buf))
                buf = []
            paragraphs.append(s)
        else:
            buf.append(s)
            if len(buf) >= max_sentences:
                paragraphs.append("".join(buf))
                buf = []
    if buf:
        paragraphs.append("".join(buf))
    return [p for p in paragraphs if p]


def format_story_paragraphs(text: str, max_sentences: int = 4) -> str:
    """本文を読みやすい段落に整え、段落間に空行を 1 つだけ入れて返す。

    方針:
    - すでに空行で段落分けされている本文は、作者（モデル）の意図を尊重して
      その段落構造を保ち、空行だけ正規化する。
    - 1 ブロックに詰まっている本文だけ、文・会話単位で段落に割る。

    この方針により、整形済みの本文に対しては冪等に振る舞う。
    """
    text = (text or "").strip()
    if not text:
        return ""

    blocks = [b.strip() for b in re.split(r"\n[ \t]*\n", text) if b.strip()]

    if len(blocks) >= 2:
        # すでに段落分けされている → 構造を尊重し、空行だけ揃える
        return "\n\n".join(blocks)

    # 1 ブロックに詰まっている → 読みやすく分割する
    return "\n\n".join(_split_dense_block(blocks[0], max_sentences))


def prepare_body_for_note(text: str) -> str:
    """note へ投入する直前の本文を作る。

    1) メタデータコメントを除去（note 本文に絶対に残さない）
    2) 読みやすい段落に整形（段落間は空行 1 つ）

    タイトル抽出は呼び出し側の既存ロジック（parse_markdown）に任せる前提だが、
    万一 `# 見出し` 行が残っていても note 本文に重複させないよう取り除く。
    """
    cleaned = strip_draft_metadata(text)
    # 念のため、本文に紛れ込んだ Markdown 見出し行（# タイトル）を落とす
    cleaned = "\n".join(
        line for line in cleaned.splitlines() if not line.lstrip().startswith("# ")
    ).strip()
    return format_story_paragraphs(cleaned)
