"""選ばれたテーマから短編小説を生成する。

theme は str（旧来通り）または dict（メタ付きの新形式）を受け取る。
dict の場合は theme_type / character / setting / season_motif などをプロンプトに反映する。
"""

from __future__ import annotations

from typing import Any

import anthropic

from .config import get_config, load_prompt


# 「言葉のあや」を自然に織り込ませるための指示ブロック。
# 毎回ではなく、メタ情報に `wordplay=True` が立っているスロットだけに注入する
# （割当は run_batch.py / run_daily.py 側で週1〜2本程度になるよう制御する）。
_WORDPLAY_HINT = (
    "今回は、物語のどこかに **「言葉のあや」「言葉遊び」「少し珍しいけれど身近な言葉」** を"
    "1つだけ、さりげなく忍ばせてください。\n"
    "  - 言葉遊びを物語の主役にしないこと。あくまで会話・小道具・生活用語・言い間違いの中に自然に出す程度\n"
    "  - 例のイメージ: 「缶熟（缶詰のように関係が熟す）」のような知る人ぞ知る身近な言葉／同音異義語／"
    "聞き間違い／ことわざ・慣用句の言い換え／最初と最後で意味が半歩ずれる言葉\n"
    "  - 雑学・トリビアの解説にしない。語源や意味を説明しすぎない\n"
    "  - コメディに寄せすぎない。これまで通りの静かで余韻のあるトーンを保つ\n"
    "  - 読者が「この言葉、ちょっといいな」「意味が少し深まったな」と感じる程度に留める\n"
    "  - 物語の中心は引き続き、日常の風景・会話・記憶のひっかかり・小さな感情の揺れに置く\n"
    "  - うまく自然に入らないと感じたら、無理に入れず通常どおり書いてよい"
)


_TONE_HINTS: dict[str, str] = {
    "quiet_daily": "静かな日常。余韻と切なさを軸に、間と情景で見せる。湿りすぎない",
    "cheerful_daily": "元気な日常。明るめのテンポと前向きな気配。押し付けがましくしない",
    "romance": "恋愛系。関係の質感を見せる。ベタな告白展開や二択の結末は避ける",
    "serious": "シリアス。深刻なテーマを正面から扱う。湿った美文調にしない、無理に救わない",
    "suspenseful": "ハラハラ系。日常の中の小さな緊張や時間制限。事件や暴力には触れない",
    "slightly_strange": "少し不思議。日常に紛れた違和感。仕組みは説明せず、余白として残す",
    "dialogue_focused": "会話劇。地の文を最小限にし、噛み合いとズレで関係を見せる",
    "gag_light": "ギャグ寄り。クスッと笑える軽さ。下品にせず、最後は少し優しく着地させる",
    "ensemble": "群像劇。視点を2〜3人に切替えて短く重ね、最後に小さく交差させる",
    "mystery_light": "ちょいミステリ。日常の小さな謎。事件性は最小限、種明かしを押し付けない",
    # article_planner（テーマ計画）が使う温度感ベースの tone 語彙。
    "very_quiet": "静かな日常。余韻と静けさを軸に、間と情景で見せる。湿りすぎない",
    "warm": "温かい日常。人の優しさや小さな思いやりを、押し付けずやわらかく描く",
    "humorous": "ユーモア寄り。クスッと笑える軽さ。下品にせず、最後は少し優しく着地させる",
    "bittersweet": "ほろ苦い。切なさと小さな救いを同居させる。湿った美文調にしない",
    "hopeful": "前向き。読後に小さな希望が残る。説教臭く・教訓臭くしない",
    "nostalgic": "郷愁。記憶や過去の手触りを丁寧に。感傷に溺れすぎない",
    "lively": "賑やかで生き生き。会話や動きのテンポを上げる。うるさくしすぎない",
}

# 「静かな日常」に分類され、追加の温度指示を入れない tone。
_QUIET_TONES = ("quiet_daily", "very_quiet")


def _theme_meta_block(meta: dict[str, Any]) -> str:
    """テーマのメタ情報をプロンプトに埋め込む文字列にする。"""
    label_map = {
        "theme_type": "テーマtype",
        "character": "登場人物属性",
        "setting": "舞台",
        "season_motif": "軸となる季節モチーフ",
        "tone": "今回のトーン",
    }
    lines: list[str] = []
    for key, label in label_map.items():
        v = meta.get(key)
        if not v:
            continue
        if key == "tone":
            hint = _TONE_HINTS.get(v, "")
            lines.append(f"- {label}: {v}" + (f" — {hint}" if hint else ""))
        else:
            lines.append(f"- {label}: {v}")

    if not lines:
        return ""

    header = "テーマのメタ情報（執筆の指針として参考にする。語彙・視点・舞台描写を合わせる）:"
    extra = ""
    tone = meta.get("tone")
    if tone and tone not in _QUIET_TONES:
        extra = (
            "\n\n**重要**: 今回は『静かな日常短編』ではありません。上記トーンの温度・テンポ・距離感を"
            "全体に通してください。静かで余韻だけの着地に流されないこと。"
        )
    return header + "\n" + "\n".join(lines) + extra


def write_fiction(
    client: anthropic.Anthropic,
    model: str,
    theme: str | dict[str, Any],
) -> str:
    config = get_config()
    prompt = load_prompt("fiction_writer")

    if isinstance(theme, dict):
        theme_text = theme.get("theme", "")
        theme_meta_section = _theme_meta_block(theme)
        wordplay = bool(theme.get("wordplay"))
    else:
        theme_text = theme
        theme_meta_section = ""
        wordplay = False

    if wordplay:
        block = "【今回の追加指示：言葉のあや】\n" + _WORDPLAY_HINT
        theme_meta_section = f"{theme_meta_section}\n\n{block}".strip() if theme_meta_section else block

    user_content = prompt["user"].format(
        theme=theme_text,
        theme_meta_section=theme_meta_section,
        min_chars=config["fiction_min_chars"],
        max_chars=config["fiction_max_chars"],
    )

    response = client.messages.create(
        model=model,
        max_tokens=4096,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )
    return response.content[0].text.strip()
