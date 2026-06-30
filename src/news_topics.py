"""NewsAPI から時事ネタを取得し、短編小説の種として保存・分類する。

このモジュールは fetch / filter / classify / save / load を提供する。
将来 X API などを足すときは `_provider_*` 系の関数を追加し、`fetch_topics()` で
切り替える形を想定している（現状は NewsAPI のみ）。

usage_mode の意味:
- main:         主題として1編まるごと使える
- background:   舞台や設定の背景として使える
- conversation: 登場人物が会話の中で話題に出すと自然
- gag:          ギャグ寄り。クスッと笑える素材として使える
- skip:         短編に落とし込みにくい / リスクが高い → 保存しない
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anthropic


# NewsAPI top-headlines の対応カテゴリのうち、短編に落としやすいものだけ使う。
# politics / general はノイズと高リスク話題が多いので除外。
DEFAULT_CATEGORIES = ("business", "entertainment", "technology", "sports", "health")

# 高リスクの話題を弾くキーワード。タイトル or description に含まれていたら除外。
# 戦争・災害・死傷者を伴う事件・政治対立などは『主題向き』には使わない方針。
HIGH_RISK_KEYWORDS = (
    # 戦争・紛争
    "戦争", "戦闘", "紛争", "侵攻", "侵略", "派兵", "軍事", "ミサイル", "砲撃", "空爆", "停戦",
    # 災害
    "震災", "地震", "津波", "台風", "豪雨", "土砂崩れ", "噴火", "竜巻", "洪水", "土石流",
    # 死傷・事件
    "死亡", "死者", "死傷", "殺害", "殺人", "自殺", "事故死", "焼死", "溺死",
    "刺傷", "暴行", "誘拐", "銃撃", "テロ", "爆発", "犠牲",
    # 政治対立（解説調になりやすい）
    "首相", "大統領", "政権", "与党", "野党", "選挙", "総選挙", "政界", "閣僚",
    # 国際の高リスク固有名（暫定）
    "ウクライナ", "ロシア軍", "イスラエル", "ガザ", "パレスチナ", "ハマス", "北朝鮮", "ミサイル発射",
)

USAGE_MODES = ("main", "background", "conversation", "gag")


# ─────────────────────────────────────────────
# Provider: NewsAPI
# ─────────────────────────────────────────────

def _newsapi_top_headlines(
    api_key: str,
    *,
    country: str = "jp",
    category: str = "business",
    page_size: int = 20,
) -> list[dict[str, Any]]:
    """NewsAPI top-headlines を1カテゴリ分取得する。"""
    base = "https://newsapi.org/v2/top-headlines"
    params = {
        "country": country,
        "category": category,
        "pageSize": page_size,
        "apiKey": api_key,
    }
    url = f"{base}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "note-fiction-bot/0.1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read().decode("utf-8")
    data = json.loads(body)
    if data.get("status") != "ok":
        raise RuntimeError(f"NewsAPI error: {data.get('message') or data.get('code')}")
    out = []
    for art in data.get("articles", []) or []:
        out.append({
            "title": (art.get("title") or "").strip(),
            "description": (art.get("description") or "").strip(),
            "source": (art.get("source") or {}).get("name", ""),
            "url": art.get("url") or "",
            "published_at": art.get("publishedAt") or "",
            "category": category,
            "provider": "newsapi",
        })
    return out


def fetch_topics(
    *,
    newsapi_key: str | None,
    country: str = "jp",
    categories: tuple[str, ...] = DEFAULT_CATEGORIES,
    page_size: int = 15,
) -> list[dict[str, Any]]:
    """有効な provider から見出しを集める。今は NewsAPI のみ。"""
    if not newsapi_key:
        raise RuntimeError("NEWSAPI_KEY が設定されていません。.env を確認してください。")

    seen_titles: set[str] = set()
    out: list[dict[str, Any]] = []
    for cat in categories:
        try:
            arts = _newsapi_top_headlines(newsapi_key, country=country, category=cat, page_size=page_size)
        except Exception as e:
            print(f"  ⚠ {cat}: 取得失敗 ({e})")
            continue
        for a in arts:
            title = a["title"]
            if not title or title in seen_titles:
                continue
            seen_titles.add(title)
            out.append(a)
    return out


# ─────────────────────────────────────────────
# Filtering
# ─────────────────────────────────────────────

def is_high_risk(text: str) -> bool:
    """高リスクキーワードが含まれていれば True。"""
    if not text:
        return False
    return any(kw in text for kw in HIGH_RISK_KEYWORDS)


def filter_articles(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """高リスク記事と空タイトルを除外する。"""
    out = []
    for art in articles:
        title = art.get("title") or ""
        desc = art.get("description") or ""
        if not title.strip():
            continue
        # NewsAPI が [Removed] を返すことがある
        if "[Removed]" in title:
            continue
        if is_high_risk(title) or is_high_risk(desc):
            continue
        out.append(art)
    return out


# ─────────────────────────────────────────────
# Classification (LLM)
# ─────────────────────────────────────────────

_CLASSIFY_SYSTEM = """あなたは時事ニュースを短編小説の素材として分類する編集者です。
渡されたニュース見出しのリストに対し、それぞれを以下のいずれかの usage_mode で分類してください。

- main: 主題として使える。1編まるごとそのトピックの周りで成立しうる軽い話題（企業の新サービス、商品変更、エンタメの話題、施設やイベント関連など）
- background: 背景として使える。舞台や設定の一部として置ける（季節イベント、街の風景に関わる話題など）
- conversation: 会話のきっかけとして使える。登場人物が話題に出すと自然
- gag: ギャグ寄り。クスッと笑える題材として使える（妙な企業発表、シュールな出来事など）
- skip: 以下のいずれかに該当するものは skip:
    * 戦争・災害・死傷者・事件・政治対立など重い話題
    * 専門的すぎて生活感が湧かない話題（金利、株価、業界の数字など）
    * 単なる速報で物語性が湧かないもの

各トピックには `fiction_hint`（短編にどう落とすかの一言ヒント。20〜40字目安）を付けてください。
ヒントは題材を論じる方向ではなく、人物の関係・会話・記憶・空気感に絡めるイメージで書きます。
"""

_CLASSIFY_USER = """以下のニュース見出しを分類してください。

{headlines}

出力フォーマット（厳守）: 各見出しごとに1行、JSON1オブジェクトで。前置き・解説・コードブロック禁止。
{{"index": 1, "usage_mode": "main", "fiction_hint": "..."}}
{{"index": 2, "usage_mode": "background", "fiction_hint": "..."}}
"""


def classify_topics(
    client: anthropic.Anthropic,
    model: str,
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """LLM に分類させ、各記事に usage_mode と fiction_hint を付ける。skip は除外。"""
    if not articles:
        return []
    headlines = "\n".join(
        f"{i + 1}. {a.get('title', '')}"
        + (f" — {a.get('description', '')}" if a.get('description') else "")
        for i, a in enumerate(articles)
    )
    response = client.messages.create(
        model=model,
        max_tokens=2048,
        system=_CLASSIFY_SYSTEM,
        messages=[{"role": "user", "content": _CLASSIFY_USER.format(headlines=headlines)}],
    )
    text = response.content[0].text

    classifications: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        idx = obj.get("index")
        if isinstance(idx, int):
            classifications[idx - 1] = obj

    out: list[dict[str, Any]] = []
    for i, art in enumerate(articles):
        c = classifications.get(i, {})
        usage_mode = c.get("usage_mode", "skip")
        if usage_mode not in USAGE_MODES:
            continue
        out.append({
            "id": _make_id(art.get("title") or "", art.get("published_at") or ""),
            "headline": art.get("title") or "",
            "summary": art.get("description") or "",
            "source": art.get("source") or "",
            "url": art.get("url") or "",
            "published_at": art.get("published_at") or "",
            "category": art.get("category") or "",
            "provider": art.get("provider") or "",
            "usage_mode": usage_mode,
            "fiction_hint": c.get("fiction_hint", "")[:120],
        })
    return out


def _make_id(title: str, published_at: str) -> str:
    """見出し+発行日から安定IDを作る。"""
    base = re.sub(r"[^\w぀-ヿ一-鿿]+", "_", title.lower())[:32].strip("_")
    date_part = (published_at or "")[:10].replace("-", "")
    return f"{date_part}_{base}" if base else date_part or "topic"


# ─────────────────────────────────────────────
# Persistence
# ─────────────────────────────────────────────

def topics_path(data_dir: Path) -> Path:
    return data_dir / "story_materials" / "current_topics.json"


def save_topics(data_dir: Path, topics: list[dict[str, Any]]) -> Path:
    """current_topics.json に保存する。"""
    path = topics_path(data_dir)
    payload = {
        "_description": (
            "NewsAPI から取得した時事ネタ。短編小説の種として使う。"
            "usage_mode: main(主題)/background(背景)/conversation(会話のきっかけ)/gag(ギャグ寄り)"
        ),
        "_usage": (
            "scripts/fetch_news_topics.py で更新する。run_batch.py の current_topic スロットが"
            "ここから1件ずつピックして theme-picker に渡す。"
        ),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "topics": topics,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_topics(data_dir: Path) -> list[dict[str, Any]]:
    path = topics_path(data_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return data.get("topics", []) or []


def topics_by_usage(data_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """usage_mode 別に分類して返す。"""
    out: dict[str, list[dict[str, Any]]] = {m: [] for m in USAGE_MODES}
    for t in load_topics(data_dir):
        mode = t.get("usage_mode") or ""
        if mode in out:
            out[mode].append(t)
    return out


# ─────────────────────────────────────────────
# Slot integration helpers
# ─────────────────────────────────────────────

# usage_mode → 推奨される tone のマッピング。run_batch が current_topic スロットの
# tone を決めるときに参照する。LLM が theme-picker でトーンを書き換えても
# fallback として効くよう、明確な対応を持つ。
USAGE_MODE_TONE: dict[str, str] = {
    "main": "cheerful_daily",         # 主題として持っていける明るめな着地
    "background": "quiet_daily",      # 背景に置けるなら静かな日常で受け止める
    "conversation": "dialogue_focused",
    "gag": "gag_light",
}


def pick_topic_for_slot(
    data_dir: Path,
    used_ids: set[str],
    *,
    prefer_modes: tuple[str, ...] = USAGE_MODES,
    rng: Any = None,
) -> dict[str, Any] | None:
    """指定の usage_mode 群から、まだ使っていないトピックを1件選ぶ。

    used_ids は同じバッチ内で重複を避けるためのセット。
    prefer_modes の順序に従って優先度を付ける。
    """
    import random
    rng = rng or random
    by_usage = topics_by_usage(data_dir)
    for mode in prefer_modes:
        cands = [t for t in by_usage.get(mode, []) if t.get("id") not in used_ids]
        if cands:
            return rng.choice(cands)
    return None
