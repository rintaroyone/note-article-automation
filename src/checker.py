"""文体・文字数・禁止表現のチェック。"""

import re

FORBIDDEN_ENDINGS = [
    r"のかもしれない。$",
    r"のかもしれません。$",
]

FORBIDDEN_PATTERNS = [
    r"大切なことに気づ",
    r"本当に大切なもの",
    r"温かい気持ちにな",
    r"心が温かくな",
    r"人生とは",
    r"本当の意味で",
]

FORBIDDEN_LAST_PARAGRAPH_START = [
    "それでも、",
    "それでも——",
]


def check_fiction(text: str, min_chars: int, max_chars: int) -> list[str]:
    """チェック結果のリストを返す。空なら問題なし。"""
    warnings = []

    # 文字数チェック（空白・改行除く）
    body = text.replace("\n", "").replace(" ", "").replace("　", "")
    char_count = len(body)
    if char_count < min_chars:
        warnings.append(f"文字数不足: {char_count}字（最低{min_chars}字）")
    if char_count > max_chars:
        warnings.append(f"文字数超過: {char_count}字（最大{max_chars}字）")

    # 禁止表現チェック
    lines = text.strip().splitlines()
    last_line = ""
    for line in reversed(lines):
        if line.strip():
            last_line = line.strip()
            break

    for pattern in FORBIDDEN_ENDINGS:
        if re.search(pattern, last_line):
            warnings.append(f"禁止表現（末尾）: {last_line[:30]}...")

    for pattern in FORBIDDEN_PATTERNS:
        if re.search(pattern, text):
            match = re.search(pattern, text)
            warnings.append(f"禁止表現: 「{match.group()}」を含む箇所あり")

    # 最終段落の開始チェック
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if paragraphs:
        last_para = paragraphs[-1]
        for start in FORBIDDEN_LAST_PARAGRAPH_START:
            if last_para.startswith(start):
                warnings.append(f"禁止表現（最終段落冒頭）: 「{start}」で始まっています")

    return warnings
