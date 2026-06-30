"""note 予約投稿時に付けるハッシュタグの組み立て。

- 必須タグ（REQUIRED_TAGS）は毎回必ず付ける。
- 本文・タイトルの内容から、舞台・季節・関係性などに合う追加タグを1〜2個選ぶ。
  追加タグはキーワードベースの決定論的な選定にしている（毎日運用での再現性を重視。
  将来 LLM 生成に差し替えたくなったら suggest_extra_tags を置き換える）。

タグは「#」を付けない素の文字列で扱い、表示時に format_tags() で「#」を付ける。
"""

from __future__ import annotations

# すべての短編に必ず付ける必須タグ（順序は表示順）
REQUIRED_TAGS: tuple[str, ...] = (
    "短編小説",
    "小説",
    "創作",
    "ショートストーリー",
    "朝に読む小説",
)

# (本文に含まれるキーワード, 付けるタグ)。上にあるものほど優先。
# 具体的・誤爆しにくいものを上に、一般的な語を下に置く。
_KEYWORD_TAGS: tuple[tuple[str, str], ...] = (
    # 行事
    ("父の日", "父の日"),
    ("母の日", "母の日"),
    ("クリスマス", "クリスマス"),
    ("誕生日", "誕生日"),
    ("お正月", "正月"),
    ("正月", "正月"),
    # 季節・天気
    ("梅雨", "梅雨"),
    ("台風", "台風"),
    ("花見", "桜"),
    ("桜", "桜"),
    ("紅葉", "紅葉"),
    ("雪", "雪"),
    ("夕立", "雨の日"),
    ("雨", "雨の日"),
    # 場所・舞台
    ("商店街", "商店街"),
    ("中華料理", "中華料理屋"),
    ("中華", "中華料理屋"),
    ("喫茶店", "喫茶店"),
    ("珈琲", "喫茶店"),
    ("コーヒー", "喫茶店"),
    ("図書館", "図書館"),
    ("教室", "学校"),
    ("学校", "学校"),
    ("銭湯", "銭湯"),
    ("病院", "病院"),
    ("公園", "公園"),
    ("厨房", "料理"),
    ("台所", "料理"),
    ("電車", "電車"),
    ("駅", "駅"),
    ("海辺", "海"),
    # 関係・テーマ
    ("祖母", "祖母"),
    ("祖父", "祖父"),
    ("夫婦", "夫婦"),
    ("家族", "家族"),
    ("恋", "恋愛"),
    ("職場", "仕事"),
    ("仕事", "仕事"),
)


def suggest_extra_tags(body: str, title: str = "", max_tags: int = 2) -> list[str]:
    """本文・タイトルの内容に合う追加タグを最大 max_tags 個返す（必須タグは除く）。

    キーワードの優先順に走査し、重複しないタグを拾う。見つからなければ空リスト。
    """
    text = f"{title}\n{body}"
    required = set(REQUIRED_TAGS)
    chosen: list[str] = []
    for keyword, tag in _KEYWORD_TAGS:
        if len(chosen) >= max_tags:
            break
        if tag in required or tag in chosen:
            continue
        if keyword in text:
            chosen.append(tag)
    return chosen


def build_tags(body: str, title: str = "", max_extra: int = 2) -> list[str]:
    """必須タグ＋内容に応じた追加タグ（最大 max_extra 個）の一覧を返す。"""
    return list(REQUIRED_TAGS) + suggest_extra_tags(body, title, max_extra)


def format_tags(tags: list[str]) -> str:
    """タグ一覧を `#a #b #c` 形式の表示用文字列にする。"""
    return " ".join(f"#{t.lstrip('#')}" for t in tags)
