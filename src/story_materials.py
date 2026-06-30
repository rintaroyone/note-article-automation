"""短編生成のための素材辞書ローダー。

`data/story_materials/` 配下のJSONを読み込み、theme-pickerに渡すサンプルを返す。
履歴と組み合わせて、同じテーマtype・人物・舞台・季節モチーフが連続しないように
候補スロットの当たりを付けるためのヘルパーも提供する。
"""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any


_FILES = {
    "theme_types": "theme_types.json",
    "concrete_themes": "concrete_themes.json",
    "characters": "characters.json",
    "settings": "settings.json",
    "seasonal_events": "seasonal_events.json",
    "emotion_shifts": "emotion_shifts.json",
    "turn_patterns": "turn_patterns.json",
    "motifs": "motifs.json",
    "tones": "tones.json",
}


def _materials_dir(data_dir: Path) -> Path:
    return data_dir / "story_materials"


def load_materials(data_dir: Path) -> dict[str, Any]:
    """素材辞書を全て読み込む。ファイルが無くても空dictで返す。"""
    base = _materials_dir(data_dir)
    out: dict[str, Any] = {}
    for key, name in _FILES.items():
        path = base / name
        if path.exists():
            out[key] = json.loads(path.read_text(encoding="utf-8"))
        else:
            out[key] = {}
    return out


def _items(materials: dict[str, Any], key: str, sub: str | None = None) -> list[dict[str, Any]]:
    block = materials.get(key, {})
    if sub:
        return block.get(sub, []) or []
    # listを直接返すケース（motifs）
    if isinstance(block, list):
        return block
    # トップレベルが {"types":[...]} のように1キー入れ子の場合
    for k in ("types", "themes", "characters", "settings", "shifts", "patterns", "motifs", "tones"):
        if k in block and isinstance(block[k], list):
            return block[k]
    return []


def recent_meta(history: list[Any], n: int = 7) -> dict[str, list[str]]:
    """履歴の直近n件から、theme_type/character/setting/season_motifの分布を集計する。

    history の要素はdict（新形式）または str（旧形式）。strは集計対象外。
    """
    recent = history[-n:]
    keys = ("theme_type", "character", "setting", "season_motif")
    out: dict[str, list[str]] = {k: [] for k in keys}
    for entry in recent:
        if not isinstance(entry, dict):
            continue
        for k in keys:
            v = entry.get(k)
            if v:
                out[k].append(v)
    return out


def avoid_values(meta: dict[str, list[str]], threshold: int = 2) -> dict[str, list[str]]:
    """直近で threshold 回以上出ているメタ値を『今回避けたい候補』として返す。"""
    out: dict[str, list[str]] = {}
    for k, values in meta.items():
        counts = Counter(values)
        out[k] = [v for v, c in counts.items() if c >= threshold]
    return out


def _label_of(item: dict[str, Any]) -> str:
    return item.get("label") or item.get("title") or item.get("id") or ""


def _exclude(items: list[dict[str, Any]], avoid_ids: list[str]) -> list[dict[str, Any]]:
    if not avoid_ids:
        return items
    filtered = [it for it in items if it.get("id") not in avoid_ids]
    return filtered or items  # 全部除外されたら元に戻す


def sample_palette(
    materials: dict[str, Any],
    avoid: dict[str, list[str]] | None = None,
    today: date | None = None,
    *,
    sample_size: int = 4,
    seed: int | None = None,
) -> dict[str, Any]:
    """テーマ候補生成用に、各スロットからいくつかピックアップしたパレットを返す。

    LLMにはこの『パレット』を渡して、その中から組み合わせさせる。
    全カタログを毎回渡すとプロンプトが長くなり、傾向も似るので、
    日替わりのサンプルでバリエーションを稼ぐ。
    """
    rng = random.Random(seed)
    avoid = avoid or {}
    today = today or date.today()
    month_key = str(today.month)

    types = _exclude(_items(materials, "theme_types"), avoid.get("theme_type", []))
    chars = _exclude(_items(materials, "characters"), avoid.get("character", []))
    settings = _exclude(_items(materials, "settings"), avoid.get("setting", []))
    concrete = _items(materials, "concrete_themes")
    emotions = _items(materials, "emotion_shifts")
    turns = _items(materials, "turn_patterns")
    motifs = _items(materials, "motifs")

    season_events = []
    seasonal_block = materials.get("seasonal_events", {}).get("events", {})
    if isinstance(seasonal_block, dict):
        season_events = seasonal_block.get(month_key, [])

    def pick(items: list, k: int) -> list:
        if not items:
            return []
        return rng.sample(items, k=min(k, len(items)))

    return {
        "theme_types": pick(types, sample_size),
        "characters": pick(chars, sample_size + 1),
        "settings": pick(settings, sample_size + 2),
        "concrete_themes": pick(concrete, sample_size),
        "emotion_shifts": pick(emotions, sample_size),
        "turn_patterns": pick(turns, sample_size),
        "motifs": pick(motifs, sample_size + 2),
        "season_events": season_events[: sample_size + 1],
    }


def palette_to_prompt(palette: dict[str, Any]) -> str:
    """sample_palette()の結果を、プロンプト埋め込み用テキストにする。"""

    def line(item: dict[str, Any]) -> str:
        label = _label_of(item)
        # 各種ヒントがあれば短く付ける
        hint = (
            item.get("summary")
            or item.get("hint")
            or item.get("tension_hint")
            or item.get("voice_hint")
            or item.get("atmosphere")
            or ""
        )
        return f"  - {label}" + (f" — {hint}" if hint else "")

    parts: list[str] = []

    if palette.get("theme_types"):
        parts.append("【テーマtype（今回の方向性として1つ選ぶ）】")
        parts += [line(x) for x in palette["theme_types"]]

    if palette.get("concrete_themes"):
        parts.append("\n【現実の具体テーマ候補（concrete_topic を選んだとき特に有効）】")
        parts += [line(x) for x in palette["concrete_themes"]]

    if palette.get("characters"):
        parts.append("\n【登場人物属性（社会人だけに偏らないこと）】")
        parts += [line(x) for x in palette["characters"]]

    if palette.get("settings"):
        parts.append("\n【舞台候補】")
        parts += [line(x) for x in palette["settings"]]

    if palette.get("season_events"):
        parts.append("\n【今月の行事・節目】")
        parts += [line(x) for x in palette["season_events"]]

    if palette.get("emotion_shifts"):
        parts.append("\n【感情の揺れ候補】")
        parts += [line(x) for x in palette["emotion_shifts"]]

    if palette.get("turn_patterns"):
        parts.append("\n【転換パターン候補】")
        parts += [line(x) for x in palette["turn_patterns"]]

    if palette.get("motifs"):
        parts.append("\n【小物・モチーフ候補】")
        parts += [f"  - {m}" for m in palette["motifs"]]

    return "\n".join(parts)


def load_tones(data_dir: Path) -> list[dict[str, Any]]:
    """トーン辞書を読み込む。tones.json が無ければ空リストを返す。"""
    materials = load_materials(data_dir)
    return _items(materials, "tones")


def tones_by_id(data_dir: Path) -> dict[str, dict[str, Any]]:
    """idでトーンを引けるようにdict化する。"""
    return {t["id"]: t for t in load_tones(data_dir) if t.get("id")}


def tone_buckets(data_dir: Path) -> dict[str, list[str]]:
    """bucket名 → そのbucketに属する tone id のリスト。"""
    buckets: dict[str, list[str]] = {}
    for t in load_tones(data_dir):
        b = t.get("bucket")
        tid = t.get("id")
        if not b or not tid:
            continue
        buckets.setdefault(b, []).append(tid)
    return buckets


def avoid_to_prompt(avoid: dict[str, list[str]], history: list[Any]) -> str:
    """直近で連続しているメタ値を、避けるべきリストとしてプロンプトに渡す形にする。"""
    lines = []

    label_map = {
        "theme_type": "テーマtype",
        "character": "登場人物属性",
        "setting": "舞台",
        "season_motif": "季節モチーフ",
    }
    for k, label in label_map.items():
        if avoid.get(k):
            lines.append(f"- {label}: 直近で連続しているので今回は避ける → {', '.join(avoid[k])}")

    # 直近のテーマ文も提示（旧形式の文字列・新形式のdict両対応）
    recent_theme_lines: list[str] = []
    for entry in history[-10:]:
        if isinstance(entry, str):
            recent_theme_lines.append(f"- {entry}")
        elif isinstance(entry, dict):
            t = entry.get("theme")
            if t:
                recent_theme_lines.append(f"- {t}")

    out = []
    if lines:
        out.append("【偏り回避メモ】")
        out.extend(lines)
    if recent_theme_lines:
        out.append("\n【直近のテーマ（場所・人物・関係性が被らないように）】")
        out.extend(recent_theme_lines)
    return "\n".join(out)
