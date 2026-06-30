"""テーマ候補を生成し、過去履歴との重複・偏りを避ける。

履歴は新旧2形式に対応する:
- 旧: list[str]            ... テーマ文だけを並べたもの
- 新: list[dict]           ... {"theme": ..., "theme_type": ..., "character": ...,
                                "setting": ..., "season_motif": ..., "date": ...}
"""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import anthropic

from .config import get_config, load_prompt
from .story_materials import (
    avoid_to_prompt,
    avoid_values,
    load_materials,
    load_tones,
    palette_to_prompt,
    recent_meta,
    sample_palette,
    tones_by_id,
)


HISTORY_LIMIT = 30


def _load_history(data_dir: Path) -> list[Any]:
    history_path = data_dir / "theme_history.json"
    if history_path.exists():
        return json.loads(history_path.read_text(encoding="utf-8"))
    return []


def _save_history(data_dir: Path, history: list[Any]) -> None:
    history_path = data_dir / "theme_history.json"
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def add_to_history(
    data_dir: Path,
    theme: str | dict[str, Any],
) -> None:
    """テーマ履歴に追加する。文字列でもメタ付きdictでも受け取れる。"""
    history = _load_history(data_dir)
    if isinstance(theme, str):
        entry: dict[str, Any] = {"theme": theme, "date": date.today().isoformat()}
    else:
        entry = dict(theme)
        entry.setdefault("date", date.today().isoformat())
    history.append(entry)
    _save_history(data_dir, history[-HISTORY_LIMIT:])


def _get_seasonal_context(data_dir: Path) -> str:
    """現在の月に基づいて季節情報をプロンプトに渡す文字列を生成する。"""
    today = date.today()
    month = str(today.month)
    day = today.day

    motifs_path = data_dir / "seasonal_motifs.json"
    if not motifs_path.exists():
        return ""

    motifs = json.loads(motifs_path.read_text(encoding="utf-8"))
    current = motifs.get(month)
    if not current:
        return ""

    if day <= 10:
        period = "上旬"
    elif day <= 20:
        period = "中旬"
    else:
        period = "下旬"

    lines = [
        f"今日は{today.month}月{today.day}日（{current['month_name']}{period}・{current['season']}）です。",
        "",
        f"この時期のモチーフ例: {', '.join(current['motifs'][:6])}",
        f"生活の変化: {', '.join(current['life_changes'][:4])}",
        f"感情の揺れ: {', '.join(current['emotions'][:4])}",
        f"五感のヒント — 温度: {current['senses']['temperature']} / 匂い: {current['senses']['smells']} / 音: {current['senses']['sounds']}",
        "",
        "季節要素は強制ではありませんが、この時期ならではの生活感や空気感をテーマに反映してください。",
        "単に季節ワードを入れるだけでなく、その時期の感情や生活の動きにつなげてください。",
    ]
    return "\n".join(lines)


_THEME_LINE_RE = re.compile(r"^\s*(?:\d+|[①-⑳])\s*[\.．、)]\s*(.+)")
_META_RE = re.compile(r"\[meta:\s*(\{[^{}]*\})\s*\]")
# 行頭が ## 候補N、### N、**候補N** のような見出しでも候補開始と認識する
_HEADING_RE = re.compile(
    r"^\s*(?:#+\s*候補\s*[\d①-⑳]+|\*+\s*候補\s*[\d①-⑳]+)",
)


def _parse_strict_lines(text: str) -> list[dict[str, Any]]:
    """『1. 本文 [meta:{...}]』形式の厳密パース。"""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        m = _THEME_LINE_RE.match(line)
        if not m:
            continue
        body = m.group(1).strip()
        meta: dict[str, Any] = {}
        meta_match = _META_RE.search(body)
        if meta_match:
            try:
                meta = json.loads(meta_match.group(1))
            except json.JSONDecodeError:
                meta = {}
            body = body[: meta_match.start()].strip()
        body = body.rstrip(" ・*").strip()
        if body:
            out.append({"theme": body, **meta})
    return out


def _strip_label(text: str) -> str:
    """行頭の『**XXX**:』『XXX:』『- XXX:』を削る。"""
    text = re.sub(r"^[\s\-\*]*\*\*[^*]+\*\*\s*[:：]\s*", "", text)
    text = re.sub(r"^[\s\-\*]+", "", text)
    return text.strip()


def _parse_block_format(text: str) -> list[dict[str, Any]]:
    """複数行の見出しブロック形式（## 候補① ... 物語の種：... など）からの救済パース。

    各候補ブロックを抜き出し、『物語の種』段落を本文として採用する。
    メタ情報は『テーマtype』『登場人物』『舞台』『季節』のラベルから推定する。
    """
    blocks: list[list[str]] = []
    current: list[str] = []

    for raw in text.splitlines():
        line = raw.rstrip()
        if _HEADING_RE.match(line):
            if current:
                blocks.append(current)
            current = []
            continue
        if line.startswith("---") and current:
            blocks.append(current)
            current = []
            continue
        current.append(line)
    if current:
        blocks.append(current)

    label_keys = {
        "テーマtype": "theme_type",
        "テーマタイプ": "theme_type",
        "登場人物": "character",
        "舞台": "setting",
        "季節": "season_motif",
    }
    type_to_id = {
        "現実の具体テーマ": "concrete_topic",
        "日常の小さな観察": "small_observation",
        "日常の観察": "small_observation",
        "関係の静かなずれ": "relationship_quiet",
        "関係のずれ": "relationship_quiet",
        "節目・通過点": "transition_moment",
        "節目": "transition_moment",
        "見知らぬ他人とのすれ違い": "stranger_encounter",
        "すれ違い": "stranger_encounter",
        "物を中心にした話": "object_centered",
        "世代間のずれ": "generation_gap",
        "世代差": "generation_gap",
    }

    out: list[dict[str, Any]] = []
    for block in blocks:
        meta: dict[str, Any] = {}
        body_paragraph = ""
        capture_seed = False
        seed_lines: list[str] = []

        for raw in block:
            stripped = raw.strip()
            if not stripped:
                if capture_seed and seed_lines:
                    capture_seed = False
                continue

            label_match = re.match(r"^[\s\-\*]*\*?\*?([^:：*]+)\*?\*?\s*[:：]\s*(.*)", stripped)
            if label_match:
                key = label_match.group(1).strip()
                val = label_match.group(2).strip()
                if "物語の種" in key:
                    capture_seed = True
                    if val:
                        seed_lines.append(val)
                    continue
                else:
                    capture_seed = False
                if key in label_keys:
                    short = val.split("（")[0].split("(")[0].strip()
                    short = short.split("、")[0].strip()
                    if label_keys[key] == "theme_type":
                        meta["theme_type"] = type_to_id.get(short, short)
                    else:
                        meta[label_keys[key]] = short
                continue

            if capture_seed:
                seed_lines.append(_strip_label(stripped))

        body_paragraph = "".join(seed_lines).strip()
        body_paragraph = re.sub(r"\s+", " ", body_paragraph)
        if not body_paragraph:
            # 物語の種が取れなければ、ブロック内の最も長いテキスト行を採用する
            text_lines = [_strip_label(l.strip()) for l in block if l.strip()]
            text_lines = [l for l in text_lines if not re.match(r"^[*\-#:：]", l)]
            if text_lines:
                body_paragraph = max(text_lines, key=len)

        if body_paragraph:
            out.append({"theme": body_paragraph, **meta})
    return out


def _parse_themes(text: str) -> list[dict[str, Any]]:
    """LLM出力からテーマ候補（dict）のリストを取り出す。

    1) まず厳密フォーマット (`1. 本文 [meta:{...}]`) を試す
    2) 取れなければブロック形式（`## 候補① ...`）からの救済パースを試す
    """
    strict = _parse_strict_lines(text)
    if strict:
        return strict
    return _parse_block_format(text)


def _build_prefer_section(
    prefer_theme_type: str | None,
    avoid_theme_type: str | None,
    prefer_tone: str | None,
    tone_def: dict[str, Any] | None,
) -> str:
    """『候補1番目はこのtype/toneで』『このtypeは避けて』をプロンプトに渡す節を作る。"""
    lines: list[str] = []
    if prefer_theme_type:
        lines.append(
            f"今回の最優先テーマtype: **{prefer_theme_type}**"
            f" — **候補1番目（おすすめ）は必ず `theme_type = \"{prefer_theme_type}\"` で書いてください。**"
        )
        if prefer_theme_type == "concrete_topic":
            lines.append(
                "concrete_topic を選ぶ場合は、素材パレットにある『現実の具体テーマ候補』から1つ題材を選び、"
                "それを論じるのではなく、人物の関係や生活に落として小説として書ける形にしてください。"
            )
    if avoid_theme_type:
        lines.append(
            f"避けたいテーマtype: 候補1番目には `theme_type = \"{avoid_theme_type}\"` を使わないでください。"
        )
    if prefer_tone:
        label = tone_def.get("label") if tone_def else prefer_tone
        summary = tone_def.get("summary") if tone_def else ""
        guideline = tone_def.get("guideline") if tone_def else ""
        lines.append(
            f"今回の最優先トーン: **{prefer_tone}**（{label}）"
            f" — **候補1番目は必ず `tone = \"{prefer_tone}\"` で書いてください。**"
        )
        if summary:
            lines.append(f"  トーンの方向性: {summary}")
        if guideline:
            lines.append(f"  注意: {guideline}")
        if prefer_tone != "quiet_daily":
            lines.append(
                "  『静かな日常』寄りに引き戻さないこと。このトーンならではの温度・テンポ・距離感を出してください。"
            )
    if not lines:
        return ""
    return "【今回の最優先・回避】\n" + "\n".join(f"- {l}" for l in lines)


def _build_current_topic_section(current_topic: dict[str, Any] | None) -> str:
    """時事ネタを theme-picker に渡すときの節を作る。

    候補1番目だけにこのトピックを織り込ませる。題材の解説や論評ではなく、
    人物の関係・会話・記憶・空気感のきっかけとして使うことを強調する。
    """
    if not current_topic:
        return ""

    headline = current_topic.get("headline") or ""
    summary = current_topic.get("summary") or ""
    usage_mode = current_topic.get("usage_mode") or "background"
    hint = current_topic.get("fiction_hint") or ""

    mode_guideline = {
        "main": "1編の主題として、トピックそのものを軸に短編を組み立てる。ただしニュース解説にはしない",
        "background": "舞台や設定の一部として置く。物語の中心にはしない。背景の小道具・時代感として効かせる",
        "conversation": "登場人物が話題に出すきっかけとして使う。雑談や家族の会話の中で短く触れる程度でよい",
        "gag": "クスッと笑える素材として軽く扱う。シュール寄りでよいが、嘲笑や皮肉にしない",
    }.get(usage_mode, "舞台や会話のきっかけとして自然に織り込む")

    lines = [
        f"今回のニュース素材: 「{headline}」",
    ]
    if summary:
        lines.append(f"  概要: {summary}")
    if hint:
        lines.append(f"  落としどころのヒント: {hint}")
    lines.append(f"  使い方（usage_mode={usage_mode}）: {mode_guideline}")
    lines.append(
        "  **候補1番目は必ずこのニュースを織り込んだテーマにしてください。"
        "ただしニュース解説・論評にはせず、人間関係・会話・記憶・空気感のきっかけとして自然に使うこと。**"
    )

    return "【時事ネタ素材（候補1番目に織り込む）】\n" + "\n".join(f"- {l}" for l in lines)


def _select_top(
    candidates: list[dict[str, Any]],
    prefer_theme_type: str | None,
    avoid_theme_type: str | None,
    prefer_tone: str | None = None,
) -> list[dict[str, Any]]:
    """prefer/avoid を満たす候補が候補1番目に来るよう、候補リストを並べ替える。

    優先順位は theme_type > tone。両方を満たす候補があればそれを採用、
    なければ theme_type だけ満たす候補を採用、最終的にどれも満たさなければ先頭のまま。
    """
    if not candidates:
        return candidates

    def type_ok(cand: dict[str, Any]) -> bool:
        t = cand.get("theme_type")
        if prefer_theme_type and t != prefer_theme_type:
            return False
        if avoid_theme_type and t == avoid_theme_type:
            return False
        return True

    def tone_ok(cand: dict[str, Any]) -> bool:
        if not prefer_tone:
            return True
        return cand.get("tone") == prefer_tone

    def both_ok(cand: dict[str, Any]) -> bool:
        return type_ok(cand) and tone_ok(cand)

    if both_ok(candidates[0]):
        return candidates

    for i, cand in enumerate(candidates[1:], 1):
        if both_ok(cand):
            return [cand] + candidates[:i] + candidates[i + 1 :]

    # tone は妥協してでも theme_type だけは満たす候補を先頭に
    for i, cand in enumerate(candidates):
        if type_ok(cand):
            if i == 0:
                return candidates
            return [candidates[i]] + candidates[:i] + candidates[i + 1 :]
    return candidates


def generate_themes(
    client: anthropic.Anthropic,
    model: str,
    *,
    return_meta: bool = False,
    prefer_theme_type: str | None = None,
    avoid_theme_type: str | None = None,
    prefer_tone: str | None = None,
    current_topic: dict[str, Any] | None = None,
) -> list[Any]:
    """テーマ候補を生成する。

    return_meta=False (デフォルト): list[str] を返す（既存呼び出し互換）
    return_meta=True: list[dict] を返す。各dictは theme, theme_type, character,
                     setting, season_motif, tone などのメタ情報を含む。
    prefer_theme_type: 候補1番目をこのtypeで書かせる（例: 'concrete_topic'）。
                       LLMが従わなければ、後段で候補リストから合致するものを先頭に並べ替える。
    avoid_theme_type:  候補1番目にこのtypeを使わせない。
    prefer_tone: 候補1番目をこのトーン（例: 'cheerful_daily', 'gag_light'）で書かせる。
                 7本一括生成時に run_batch.py が事前割当して渡す。1本生成では None でよい。
    current_topic: NewsAPI から取得した時事ネタの dict（src/news_topics.py 参照）。
                   渡されたときは候補1番目にそのトピックを織り込ませる。
    """
    config = get_config()
    prompt = load_prompt("theme_picker")

    history = _load_history(config["data_dir"])
    materials = load_materials(config["data_dir"])
    tone_index = tones_by_id(config["data_dir"])

    meta_distribution = recent_meta(history, n=7)
    avoid = avoid_values(meta_distribution, threshold=2)

    palette = sample_palette(materials, avoid=avoid)
    palette_text = palette_to_prompt(palette)
    avoid_text = avoid_to_prompt(avoid, history)
    seasonal_context = _get_seasonal_context(config["data_dir"])
    tone_def = tone_index.get(prefer_tone) if prefer_tone else None
    prefer_section = _build_prefer_section(
        prefer_theme_type, avoid_theme_type, prefer_tone, tone_def,
    )
    current_topic_section = _build_current_topic_section(current_topic)

    user_content = prompt["user"].format(
        theme_count=config["theme_count"],
        seasonal_context=seasonal_context,
        palette_section=palette_text,
        history_section=avoid_text,
        prefer_section=prefer_section,
        current_topic_section=current_topic_section,
    )

    response = client.messages.create(
        model=model,
        max_tokens=2048,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )

    text = response.content[0].text
    themes_meta = _parse_themes(text)[: config["theme_count"]]
    themes_meta = _select_top(themes_meta, prefer_theme_type, avoid_theme_type, prefer_tone)

    # prefer_tone が指定されたとき、採用候補に tone が無ければ補完する。
    # （LLM がメタに tone を書き忘れても、配分意図を後段で参照できるようにする）
    if prefer_tone and themes_meta:
        themes_meta[0].setdefault("tone", prefer_tone)

    # current_topic を採用1件に紐付けておく（履歴にも残せるよう）
    if current_topic and themes_meta:
        themes_meta[0]["current_topic_id"] = current_topic.get("id")
        themes_meta[0].setdefault("current_topic_headline", current_topic.get("headline"))

    if return_meta:
        return themes_meta
    return [t["theme"] for t in themes_meta]
