"""指定日数分の記事テーマ計画（プラン）を生成する。

theme-picker の思想（日常寄り・トーンを散らす・連日で似すぎない）に合わせつつ、
1回のLLM呼び出しで N 日分のプランをまとめて作る。各日について
date / theme / theme_type / tone / seasonality / title_candidates / short_summary
を持つ dict を返す。

Slack の `/note plan 14days` から呼ばれるが、依存は src 内に閉じており単体でも使える。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import anthropic

from .config import get_config, load_prompt
from .theme_picker import _get_seasonal_context, _load_history


def _recent_history_section(data_dir: Path, n: int = 12) -> str:
    """直近の既出テーマを「避けたい傾向」としてプロンプトに渡す短い文字列にする。"""
    history = _load_history(data_dir)
    themes: list[str] = []
    for item in reversed(history):
        if isinstance(item, dict):
            t = item.get("theme")
        else:
            t = str(item)
        if t:
            themes.append(t)
        if len(themes) >= n:
            break
    if not themes:
        return "（履歴なし）"
    return "\n".join(f"- {t}" for t in themes)


def _extract_json_array(text: str) -> list[dict[str, Any]]:
    """モデル出力から JSON 配列を取り出してパースする。コードフェンス等にも耐える。"""
    s = text.strip()
    if s.startswith("```"):
        # ```json ... ``` を剥がす
        s = s.split("```", 2)[1] if s.count("```") >= 2 else s
        if s.lstrip().lower().startswith("json"):
            s = s.lstrip()[4:]
    start = s.find("[")
    end = s.rfind("]")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("プラン応答にJSON配列が見つかりませんでした")
    return json.loads(s[start : end + 1])


def generate_plan(
    client: anthropic.Anthropic,
    model: str,
    start_date: date,
    days: int,
) -> list[dict[str, Any]]:
    """start_date から days 日分のプランを生成して返す。"""
    config = get_config()
    prompt = load_prompt("article_planner")

    seasonal_context = _get_seasonal_context(config["data_dir"])
    history_section = _recent_history_section(config["data_dir"])

    user_content = prompt["user"].format(
        days=days,
        start_date=start_date.isoformat(),
        seasonal_context=seasonal_context or "（特になし）",
        history_section=history_section,
    )

    response = client.messages.create(
        model=model,
        max_tokens=4096,
        system=prompt["system"],
        messages=[{"role": "user", "content": user_content}],
    )
    raw = response.content[0].text
    entries = _extract_json_array(raw)

    # 日付はモデル任せにせず、開始日から連番で確定させる（ズレ防止）。
    plan: list[dict[str, Any]] = []
    for i in range(days):
        d = (start_date + timedelta(days=i)).isoformat()
        src = entries[i] if i < len(entries) else {}
        tc = src.get("title_candidates") or []
        if isinstance(tc, str):
            tc = [tc]
        tc = [str(t).strip() for t in tc if str(t).strip()]
        avoid = src.get("avoid") or []
        if isinstance(avoid, str):
            avoid = [avoid]
        avoid = [str(a).strip() for a in avoid if str(a).strip()]
        title_hint = (src.get("title_hint") or (tc[0] if tc else "")).strip()
        plan.append(
            {
                "date": d,
                "title_hint": title_hint,
                "category": (src.get("category") or "").strip(),
                "theme": (src.get("theme") or "").strip(),
                "motif": (src.get("motif") or "").strip(),
                "theme_type": (src.get("theme_type") or "").strip(),
                "tone": (src.get("tone") or "").strip(),
                "seasonality": (src.get("seasonality") or "").strip(),
                "avoid": avoid,
                "title_candidates": tc,
                "short_summary": (src.get("short_summary") or "").strip(),
            }
        )
    return plan


# ───────────────────────── テーマ分散チェック ─────────────────────────

# 14日あたりの上限を設ける「季節・反復しやすいモチーフ」グループ。
# (表示名, 検出キーワード, 上限回数) の並び。
_LIMITED_MOTIFS = (
    ("rain/梅雨", ("梅雨", "傘", "雨上がり", "雨", "rain"), 2),
    ("七夕/短冊", ("七夕", "短冊", "そうめん"), 2),
    ("洗濯/タオル", ("洗濯", "タオル", "コインランドリー"), 2),
)


def _entry_text(entry: dict[str, Any]) -> str:
    """そのエントリ全体を、キーワード照合用の1本の文字列にする。"""
    parts: list[str] = [
        str(entry.get("theme", "")),
        str(entry.get("motif", "")),
        str(entry.get("seasonality", "")),
        str(entry.get("title_hint", "")),
    ]
    parts += [str(t) for t in (entry.get("title_candidates") or [])]
    parts += [str(a) for a in (entry.get("avoid") or [])]
    return " ".join(parts)


def _primary_motifs(entry: dict[str, Any]) -> list[str]:
    """motif 文字列を主要モチーフ語のリストに分解する。"""
    raw = str(entry.get("motif", ""))
    toks = re.split(r"[、,/・･\s]+", raw)
    return [t for t in (s.strip() for s in toks) if t]


def check_plan_diversity(plan: list[dict[str, Any]]) -> list[str]:
    """プラン全体の多様性をチェックし、違反を英語の短い警告文の配列で返す。

    検査内容:
    - 連続日の category 重複 / tone 重複
    - 直近3日以内の主要 motif 重複
    - rain/梅雨・七夕・洗濯系など季節モチーフの上限超過
    返り値が空なら問題なし。
    """
    warnings: list[str] = []

    # 1. 連続 category
    for i in range(1, len(plan)):
        a, b = plan[i - 1].get("category"), plan[i].get("category")
        if a and b and a == b:
            warnings.append(
                f"repeated category: {a} on {plan[i - 1].get('date')} and {plan[i].get('date')}"
            )

    # 2. 連続 tone
    for i in range(1, len(plan)):
        a, b = plan[i - 1].get("tone"), plan[i].get("tone")
        if a and b and a == b:
            warnings.append(
                f"repeated tone: {a} on {plan[i - 1].get('date')} and {plan[i].get('date')}"
            )

    # 3. 直近3日以内の主要 motif 重複
    for i in range(len(plan)):
        mi = set(_primary_motifs(plan[i]))
        if not mi:
            continue
        for j in range(max(0, i - 3), i):
            common = mi & set(_primary_motifs(plan[j]))
            if common:
                warnings.append(
                    f"repeated motif: {'/'.join(sorted(common))} "
                    f"on {plan[j].get('date')} and {plan[i].get('date')}"
                )

    # 4. 季節・反復モチーフの上限
    for label, keywords, cap in _LIMITED_MOTIFS:
        cnt = sum(1 for e in plan if any(k in _entry_text(e) for k in keywords))
        if cnt > cap:
            warnings.append(
                f"{label} related themes: {cnt}/{len(plan)} (上限 {cap})"
            )

    return warnings


def category_counts(plan: list[dict[str, Any]]) -> "Counter[str]":
    """category の出現数を数える（空は除外）。"""
    return Counter(e.get("category") for e in plan if e.get("category"))


def format_category_distribution(plan: list[dict[str, Any]]) -> str:
    """`family 2 / work 2 / food 1` 形式のカテゴリ分布文字列を返す。"""
    counts = category_counts(plan)
    if not counts:
        return "（categoryなし）"
    # 多い順 → 同数は名前順で安定させる
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return " / ".join(f"{name} {n}" for name, n in items)


def save_plan(data_dir: Path, start_date: date, days: int, plan: list[dict[str, Any]]) -> Path:
    """プランを data/plans/YYYY-MM-DD_<days>days.json に保存してパスを返す。"""
    plans_dir = data_dir / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    path = plans_dir / f"{start_date.isoformat()}_{days}days.json"
    payload = {
        "start_date": start_date.isoformat(),
        "days": days,
        "generated_for": [e["date"] for e in plan],
        "plan": plan,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_plan_entry(data_dir: Path, target_date: str) -> dict[str, Any] | None:
    """data/plans 配下の全プランを走査し、target_date のエントリを返す（新しいファイル優先）。"""
    plans_dir = data_dir / "plans"
    if not plans_dir.exists():
        return None
    files = sorted(plans_dir.glob("*_*days.json"), reverse=True)
    for f in files:
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for entry in payload.get("plan", []):
            if entry.get("date") == target_date:
                return entry
    return None
