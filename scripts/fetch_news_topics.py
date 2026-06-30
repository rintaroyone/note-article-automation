#!/usr/bin/env python3
"""NewsAPI から時事ネタを取得し、短編小説の種として data/story_materials/current_topics.json に保存する。

使い方:
    python scripts/fetch_news_topics.py                    # 取得 + 分類 + 保存
    python scripts/fetch_news_topics.py --no-classify      # 取得のみ（生のまま保存しない、デバッグ用）
    python scripts/fetch_news_topics.py --keep 25          # 上限件数（既定20）
    python scripts/fetch_news_topics.py --country jp       # 取得国（既定 .env の NEWSAPI_COUNTRY または jp）

NEWSAPI_KEY は .env から読む。未設定なら終了する。

将来 X API などを足すときは src/news_topics.py の `fetch_topics()` に provider を増やす。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic

from src.config import get_config
from src.news_topics import (
    USAGE_MODES,
    classify_topics,
    fetch_topics,
    filter_articles,
    save_topics,
)


def main() -> int:
    classify = "--no-classify" not in sys.argv
    keep = 20
    for i, arg in enumerate(sys.argv):
        if arg == "--keep" and i + 1 < len(sys.argv):
            keep = int(sys.argv[i + 1])
        elif arg.startswith("--keep="):
            keep = int(arg.split("=", 1)[1])

    country = None
    for i, arg in enumerate(sys.argv):
        if arg == "--country" and i + 1 < len(sys.argv):
            country = sys.argv[i + 1]
        elif arg.startswith("--country="):
            country = arg.split("=", 1)[1]

    config = get_config()
    if not config["newsapi_key"]:
        print("エラー: NEWSAPI_KEY が設定されていません。", file=sys.stderr)
        print("  1. https://newsapi.org/ で無料登録", file=sys.stderr)
        print("  2. .env に NEWSAPI_KEY=... を追加", file=sys.stderr)
        return 1

    print("─" * 50)
    print("  時事ネタ取得（NewsAPI）")
    print("─" * 50)
    print(f"  country: {country or config['newsapi_country']}")
    print(f"  keep:    {keep}")
    print(f"  classify:{classify}")
    print()

    print("[1/3] 取得中...")
    articles = fetch_topics(
        newsapi_key=config["newsapi_key"],
        country=country or config["newsapi_country"],
    )
    print(f"  → {len(articles)} 件取得")

    print("[2/3] 高リスクフィルタ中...")
    articles = filter_articles(articles)
    print(f"  → {len(articles)} 件（リスクワードや空タイトルを除外）")
    if len(articles) > keep:
        articles = articles[:keep]
        print(f"  → 上限 {keep} 件に切り詰め")

    if not articles:
        print("  保存する記事がありません。終了します。")
        return 0

    if classify:
        print("[3/3] 分類中（LLM 呼び出し）...")
        client = anthropic.Anthropic(api_key=config["api_key"])
        topics = classify_topics(client, config["model"], articles)
        print(f"  → {len(topics)} 件採用（skip を除外）")
    else:
        # --no-classify でも形式は揃える。usage_mode 未分類は保存しない設計のため、
        # ダミー値で背景扱いにする
        topics = [
            {
                "id": f"raw_{i}",
                "headline": a.get("title", ""),
                "summary": a.get("description", ""),
                "source": a.get("source", ""),
                "url": a.get("url", ""),
                "published_at": a.get("published_at", ""),
                "category": a.get("category", ""),
                "provider": a.get("provider", ""),
                "usage_mode": "background",
                "fiction_hint": "",
            }
            for i, a in enumerate(articles)
        ]

    path = save_topics(config["data_dir"], topics)
    print()
    print(f"保存: {path}")
    print()

    # 分類サマリー
    counts: dict[str, int] = {m: 0 for m in USAGE_MODES}
    for t in topics:
        m = t.get("usage_mode")
        if m in counts:
            counts[m] += 1
    print("usage_mode 別件数:")
    for m in USAGE_MODES:
        print(f"  - {m:<13}: {counts[m]} 件")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
