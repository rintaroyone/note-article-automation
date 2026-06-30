#!/usr/bin/env python3
"""7本分の短編をまとめて生成し、note 下書きに保存する。

使い方:
    python scripts/run_batch.py                  # 生成 + note 下書き保存
    python scripts/run_batch.py --generate-only  # 生成のみ（note 保存なし）
    python scripts/run_batch.py --publish-only   # 既存ファイルを note に保存のみ

生成される日付: 2026-04-08 〜 2026-04-14（7日分）
"""

import json
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anthropic
from src.config import get_config
from src.theme_picker import generate_themes, add_to_history
from src.fiction_writer import write_fiction
from src.title_generator import generate_titles
from src.fiction_editor import edit_fiction
from src.checker import check_fiction
from src.story_materials import tone_buckets, tones_by_id
from src.news_topics import (
    USAGE_MODE_TONE,
    pick_topic_for_slot,
    topics_by_usage,
)


def pick_theme_with_meta(
    client,
    model,
    *,
    prefer_theme_type: str | None = None,
    avoid_theme_type: str | None = None,
    prefer_tone: str | None = None,
    current_topic: dict | None = None,
) -> dict:
    """構造化テーマ生成（8スロット式）で候補を出し、先頭を採用する。

    各回の呼び出しで `data/theme_history.json` を読み、直近の連続を回避する。
    返り値は theme / theme_type / character / setting / season_motif / tone を含むdict。
    current_topic を渡すと、候補1番目に時事ネタを織り込ませる。
    """
    candidates = generate_themes(
        client, model,
        return_meta=True,
        prefer_theme_type=prefer_theme_type,
        avoid_theme_type=avoid_theme_type,
        prefer_tone=prefer_tone,
        current_topic=current_topic,
    )
    if not candidates:
        raise RuntimeError("テーマ候補が生成できませんでした")
    return candidates[0]


def allocate_concrete_slots(n_total: int, n_concrete: int) -> set[int]:
    """concrete_topic を割り当てるスロットのindex集合を返す。

    制約:
    - 隣接（連続）させない
    - 全体の中で偏らせない（前後どちらかに固まらない）

    例: n_total=7, n_concrete=2 → {2, 5}（3本目と6本目）
        n_total=7, n_concrete=1 → {3}（4本目）
        n_total=4, n_concrete=1 → {1}（2本目）
    """
    if n_concrete <= 0 or n_total <= 0:
        return set()
    n_concrete = min(n_concrete, (n_total + 1) // 2)  # 隣接禁止下の最大数
    if n_concrete == 1:
        return {n_total // 2}
    # n_concrete 個を、隣接させずに均等に並べる
    gap = n_total / (n_concrete + 1)
    raw = [round(gap * (i + 1)) for i in range(n_concrete)]
    # 隣接していたら 1つずらす
    fixed: list[int] = []
    for v in raw:
        v = max(0, min(v, n_total - 1))
        while fixed and v - fixed[-1] < 2:
            v += 1
            if v >= n_total:
                v = fixed[-1] - 2
        fixed.append(v)
    return set(fixed)


def _pick_distributed(available: list[int], k: int, n_total: int | None = None) -> list[int]:
    """available の中から k 個を、なるべく等間隔に選ぶ。

    n_total が渡されたときは『元の n 本の中で散らばること』を優先する。
    available にギャップ（concrete_slots に取られた位置など）があっても、
    隣接スロットに k 個が集中しないように選ぶ。
    """
    if k <= 0 or not available:
        return []
    if k >= len(available):
        return list(available)

    avail = sorted(available)

    # n_total が無い場合は available index 上での等間隔抽出（旧挙動）
    if n_total is None:
        n = len(avail)
        gap = n / (k + 1)
        raw_idx = [round(gap * (i + 1)) for i in range(k)]
        raw_idx = [max(0, min(i, n - 1)) for i in raw_idx]
        fixed: list[int] = []
        for v in raw_idx:
            while v in fixed and v < n - 1:
                v += 1
            fixed.append(v)
        return [avail[i] for i in fixed]

    # 元の n_total 空間で等間隔の目標位置を作り、最寄りの available にスナップする。
    # 既選択との最小ギャップを保つ（候補があれば）ことで、隣接配置を避ける。
    targets = [n_total * (i + 1) / (k + 1) for i in range(k)]
    min_gap = max(2, n_total // (k + 1))  # 隣接禁止
    chosen: list[int] = []
    used: set[int] = set()
    for t in targets:
        cands = [a for a in avail if a not in used]
        if chosen:
            far_cands = [a for a in cands if all(abs(a - c) >= min_gap for c in chosen)]
            if far_cands:
                cands = far_cands
            else:
                # 最低でも隣接（gap=1）は避ける
                non_adj = [a for a in cands if all(abs(a - c) >= 2 for c in chosen)]
                if non_adj:
                    cands = non_adj
        best = min(cands, key=lambda a: abs(a - t))
        chosen.append(best)
        used.add(best)
    return sorted(chosen)


def allocate_tone_plan(
    n_total: int,
    *,
    n_concrete: int = 2,
    n_quiet: int = 2,
    n_playful: int = 1,
    n_current_topic: int = 0,
    tones_dir: Path,
    data_dir: Path | None = None,
    seed: int | None = None,
) -> list[dict[str, str | None]]:
    """7本まとめて生成するときの、各スロットのトーン/テーマtypeを事前割当する。

    配分方針 (n=7 既定):
      - concrete スロット (2本): theme_type=concrete_topic, tone は varied プールから1つ
      - quiet スロット   (最大2本): tone=quiet_daily（静かな日常短編）
      - playful スロット (1本):     tone は playful プール（gag_light/ensemble/mystery_light）から1つ
      - current_topic スロット (既定2本, 最大2本): NewsAPI 時事ネタを織り込む。
                                                   varied 枠から差し引いて確保する。
                                                   7本中 2本程度は時事ネタを混ぜて鮮度を上げる方針
      - varied スロット  (残り):    tone は varied プール（恋愛/元気/シリアス/ハラハラ/少し不思議/会話劇）から1つ

    制約:
      - concrete スロット同士は隣接しない（既存ロジック踏襲）
      - 隣接スロットでトーンが連続しないよう調整する
      - 隣接スロットで温度感（warmth: cool/neutral/warm）が同じになりすぎないよう調整する
      - current_topic スロットは varied から差し引く（quiet/concrete/playful は維持）

    返り値: 各スロットについて
      {"category": ..., "theme_type": str|None, "avoid_theme_type": str|None,
       "tone": str|None, "current_topic": dict|None}
    """
    rng = random.Random(seed)
    buckets = tone_buckets(tones_dir)
    tone_index = tones_by_id(tones_dir)
    quiet_pool = buckets.get("quiet", ["quiet_daily"])
    playful_pool = list(buckets.get("playful", []))
    varied_pool = list(buckets.get("varied", []))

    def warmth_of(tone_id: str | None) -> str:
        if not tone_id:
            return "neutral"
        return tone_index.get(tone_id, {}).get("warmth", "neutral")

    if not playful_pool:
        playful_pool = ["gag_light"]
    if not varied_pool:
        varied_pool = ["cheerful_daily", "romance", "serious", "suspenseful", "slightly_strange", "dialogue_focused"]

    # ── スロットの category 割当 ──
    concrete_slots = sorted(allocate_concrete_slots(n_total, n_concrete))
    remaining = [i for i in range(n_total) if i not in concrete_slots]

    n_quiet = min(n_quiet, len(remaining))
    # n_total を渡して、元の並びの中で quiet 同士が隣接しないように選ぶ
    quiet_slots = sorted(_pick_distributed(remaining, n_quiet, n_total=n_total))
    remaining = [i for i in remaining if i not in quiet_slots]

    n_playful = min(n_playful, len(remaining))
    playful_slots: list[int] = []
    if n_playful > 0:
        # 配分の偏りを避けるため、残りのうち中央寄りから1つ
        center = remaining[len(remaining) // 2]
        playful_slots = [center]
        remaining = [i for i in remaining if i != center]

    # current_topic スロットを varied から差し引いて取る
    current_topic_slots: list[int] = []
    if n_current_topic > 0 and remaining and data_dir is not None:
        n_current_topic = min(n_current_topic, len(remaining), 2)
        # remaining の中で、quiet/concrete とできるだけ離れた位置に置く
        current_topic_slots = sorted(
            _pick_distributed(remaining, n_current_topic, n_total=n_total)
        )
        remaining = [i for i in remaining if i not in current_topic_slots]

    varied_slots = remaining

    # ── 各スロットへのトーン割当 ──
    plan: list[dict[str, str | None]] = [
        {
            "category": "varied",
            "theme_type": None,
            "avoid_theme_type": None,
            "tone": None,
            "current_topic": None,
        }
        for _ in range(n_total)
    ]

    # quiet
    for i in quiet_slots:
        tone = rng.choice(quiet_pool) if quiet_pool else "quiet_daily"
        plan[i] = {
            "category": "quiet",
            "theme_type": None,
            "avoid_theme_type": "concrete_topic",
            "tone": tone,
            "current_topic": None,
        }

    # concrete: トーンも varied から1つ振って『静かな具体テーマ』にならないようにする
    rng.shuffle(varied_pool)
    concrete_tone_iter = iter(varied_pool * 3)
    for i in concrete_slots:
        plan[i] = {
            "category": "concrete",
            "theme_type": "concrete_topic",
            "avoid_theme_type": None,
            "tone": next(concrete_tone_iter),
            "current_topic": None,
        }

    # playful
    rng.shuffle(playful_pool)
    playful_iter = iter(playful_pool * 3)
    for i in playful_slots:
        plan[i] = {
            "category": "playful",
            "theme_type": None,
            "avoid_theme_type": "concrete_topic",
            "tone": next(playful_iter),
            "current_topic": None,
        }

    # current_topic: トピック選択は run_batch.main 側で行う（バッチ全体での重複回避のため）。
    # ここでは category と暫定 tone のみ決めておく。tone は usage_mode を見て後段で上書きされる。
    for i in current_topic_slots:
        plan[i] = {
            "category": "current_topic",
            "theme_type": None,
            "avoid_theme_type": "concrete_topic",
            "tone": rng.choice(varied_pool) if varied_pool else "cheerful_daily",
            "current_topic": None,
        }

    # varied
    pool = list(varied_pool)
    rng.shuffle(pool)
    varied_iter = iter(pool * 3)
    for i in varied_slots:
        plan[i] = {
            "category": "varied",
            "theme_type": None,
            "avoid_theme_type": "concrete_topic",
            "tone": next(varied_iter),
            "current_topic": None,
        }

    # ── 隣接トーン重複の解消（最大1パスのスワップで十分軽い処理） ──
    pool_by_cat = {
        "concrete": varied_pool,
        "playful": playful_pool,
        "varied": varied_pool,
        "current_topic": varied_pool,
    }

    # Pass 1: 同じ tone が連続していたら差し替える
    for i in range(1, n_total):
        if plan[i]["tone"] and plan[i]["tone"] == plan[i - 1]["tone"]:
            cat = plan[i]["category"]
            if cat == "quiet":
                # quiet は1本の純度を保ちたいので無理に変えない
                continue
            alts = [t for t in pool_by_cat.get(cat, varied_pool) if t != plan[i - 1]["tone"]]
            if alts:
                plan[i]["tone"] = rng.choice(alts)

    # Pass 2: 隣接スロットの warmth（温度感）が同じなら、別 warmth に振り直す
    # quiet は cool 固定で動かさない。concrete/playful/varied の後ろ側だけを差し替える。
    for i in range(1, n_total):
        cat = plan[i]["category"]
        if cat == "quiet":
            continue
        prev_tone = plan[i - 1]["tone"]
        cur_tone = plan[i]["tone"]
        if not prev_tone or not cur_tone:
            continue
        if warmth_of(cur_tone) != warmth_of(prev_tone):
            continue
        alts = [
            t for t in pool_by_cat.get(cat, varied_pool)
            if t != prev_tone and warmth_of(t) != warmth_of(prev_tone)
        ]
        if alts:
            plan[i]["tone"] = rng.choice(alts)

    return plan


def generate_one(client, model, config, theme_meta: dict, target_date: str) -> dict:
    """1本分の生成パイプラインを実行し、結果を返す。"""
    theme_text = theme_meta["theme"]
    result = {
        "date": target_date,
        "theme": theme_text,
        "theme_meta": theme_meta,
        "title": None,
        "output_path": None,
        "char_count": 0,
        "warnings": [],
        "status": "failed",
        "error": None,
    }

    try:
        # 初稿生成（メタ情報付きで渡す）
        print(f"  執筆中...")
        draft_body = write_fiction(client, model, theme_meta)

        # タイトル生成
        print(f"  タイトル候補を生成中...")
        titles = generate_titles(client, model, draft_body)
        selected_title = titles[0] if titles else "無題"
        print(f"  → タイトル: {selected_title}")

        # 初稿保存
        drafts_dir = config["data_dir"] / "drafts"
        drafts_dir.mkdir(parents=True, exist_ok=True)
        draft_path = drafts_dir / f"{target_date}_draft.md"
        meta_tag = " ".join(
            f"{k}={theme_meta[k]}"
            for k in ("theme_type", "character", "setting", "season_motif")
            if theme_meta.get(k)
        )
        draft_meta = [
            f"<!-- theme: {theme_text} -->",
            f"<!-- meta: {meta_tag} -->",
            f"<!-- titles: {' / '.join(titles)} -->",
            f"<!-- date: {target_date} -->",
            "",
        ]
        draft_path.write_text(
            "\n".join(draft_meta) + f"# {selected_title}\n\n{draft_body}",
            encoding="utf-8",
        )

        # 推敲
        print(f"  推敲中...")
        revised_body = edit_fiction(client, model, draft_body)

        # チェック
        warnings = check_fiction(revised_body, config["fiction_min_chars"], config["fiction_max_chars"])
        if warnings:
            print(f"  ⚠ チェック: {warnings}")
        else:
            print(f"  ✓ チェック問題なし")

        # 推敲済み保存
        revised_path = drafts_dir / f"{target_date}_revised.md"
        revised_meta = draft_meta + ["<!-- status: revised -->", ""]
        revised_path.write_text(
            "\n".join(revised_meta) + f"# {selected_title}\n\n{revised_body}",
            encoding="utf-8",
        )

        # 最終出力
        output_dir = config["output_dir"]
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{target_date}.md"
        final_content = f"# {selected_title}\n\n{revised_body}"
        output_path.write_text(final_content, encoding="utf-8")

        # テーマ履歴に追加（メタ込みで保存し、次回以降の偏り回避に効かせる）
        add_to_history(config["data_dir"], theme_meta)

        char_count = len(revised_body.replace("\n", "").replace(" ", "").replace("　", ""))
        print(f"  保存: {output_path}（{char_count}字）")

        result.update({
            "title": selected_title,
            "title_candidates": titles,
            "output_path": str(output_path),
            "char_count": char_count,
            "warnings": warnings,
            "status": "generated",
        })

    except Exception as e:
        result["error"] = str(e)
        print(f"  ✗ エラー: {e}")

    return result


def publish_batch(results: list[dict]) -> list[dict]:
    """生成済みの全ファイルを note の下書きに保存する。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("エラー: playwright がインストールされていません", file=sys.stderr)
        return results

    session_dir = Path(__file__).resolve().parent.parent / "data" / "note_session"
    session_dir.mkdir(parents=True, exist_ok=True)
    session_file = session_dir / "session.json"

    # 2026-06 時点。note エディタは editor.note.com に移行済み。
    # まとめて確実に保存したいときは scripts/publish_drafts_to_note.py を使う（検証付き）。
    NOTE_NEW_ARTICLE_URL = "https://editor.note.com/new"

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(session_dir / "browser_data"),
            headless=False,
            slow_mo=300,
        )
        page = context.pages[0] if context.pages else context.new_page()

        for i, result in enumerate(results):
            if result["status"] != "generated" or not result["output_path"]:
                print(f"\n[{i+1}/{len(results)}] {result['date']} — スキップ（生成失敗）")
                continue

            output_path = Path(result["output_path"])
            if not output_path.exists():
                print(f"\n[{i+1}/{len(results)}] {result['date']} — スキップ（ファイルなし）")
                result["note_status"] = "skipped"
                continue

            text = output_path.read_text(encoding="utf-8")
            title = ""
            body_lines = []
            for line in text.splitlines():
                if not title and line.startswith("# "):
                    title = line[2:].strip()
                else:
                    body_lines.append(line)
            body = "\n".join(body_lines).strip()

            print(f"\n[{i+1}/{len(results)}] {result['date']} — 「{title}」を note に保存中...")

            try:
                # 新規記事画面を開く
                page.goto(NOTE_NEW_ARTICLE_URL, wait_until="networkidle")

                # ログイン確認
                if "login" in page.url:
                    print("  note にログインしていません。ブラウザでログインしてください。")
                    input("  (ログイン完了後に Enter): ")
                    page.goto(NOTE_NEW_ARTICLE_URL, wait_until="networkidle")

                # タイトル入力
                title_selector = 'textarea[placeholder="記事タイトル"], textarea[placeholder*="タイトル"], [data-placeholder*="タイトル"]'
                page.wait_for_selector(title_selector, timeout=10000)
                page.fill(title_selector, title)

                # 本文入力
                body_selector = '.ProseMirror[contenteditable="true"], [contenteditable="true"]'
                page.wait_for_selector(body_selector, timeout=10000)
                editor = page.locator(body_selector).first

                paragraphs = body.split("\n\n")
                for pi, para in enumerate(paragraphs):
                    if pi > 0:
                        editor.press("Enter")
                        editor.press("Enter")
                    lines = para.split("\n")
                    for j, line in enumerate(lines):
                        if j > 0:
                            editor.press("Shift+Enter")
                        editor.type(line, delay=5)

                # 下書き保存
                page.wait_for_timeout(2000)
                save_selector = 'button:has-text("下書き保存"), button:has-text("保存")'
                save_button = page.locator(save_selector).first
                if save_button.is_visible():
                    save_button.click()
                    page.wait_for_timeout(3000)
                    print(f"  ✓ 下書き保存完了")
                    result["note_status"] = "saved"
                else:
                    print(f"  ⚠ 保存ボタンが見つかりません（自動保存の可能性あり）")
                    page.screenshot(path=str(session_dir / f"batch_{result['date']}.png"))
                    result["note_status"] = "auto_saved_maybe"

            except Exception as e:
                print(f"  ✗ note 保存エラー: {e}")
                page.screenshot(path=str(session_dir / f"error_{result['date']}.png"))
                result["note_status"] = "failed"
                result["note_error"] = str(e)

        # セッション状態を記録
        session_file.write_text(
            json.dumps({"last_used": date.today().isoformat()}, indent=2),
            encoding="utf-8",
        )

        print("\n全件処理完了。ブラウザを閉じます...")
        page.wait_for_timeout(2000)
        context.close()

    return results


def main():
    generate_only = "--generate-only" in sys.argv
    publish_only = "--publish-only" in sys.argv

    # --start-date YYYY-MM-DD（省略時は今日）
    start_date = date.today()
    for i, arg in enumerate(sys.argv):
        if arg == "--start-date" and i + 1 < len(sys.argv):
            start_date = date.fromisoformat(sys.argv[i + 1])
            break
        if arg.startswith("--start-date="):
            start_date = date.fromisoformat(arg.split("=", 1)[1])
            break

    # --count N（省略時は7）
    count = 7
    for i, arg in enumerate(sys.argv):
        if arg == "--count" and i + 1 < len(sys.argv):
            count = int(sys.argv[i + 1])
            break
        if arg.startswith("--count="):
            count = int(arg.split("=", 1)[1])
            break

    # --concrete-count N（省略時は count>=4 なら 2、2-3 なら 1、それ以外 0）
    if count >= 4:
        concrete_count = 2
    elif count >= 2:
        concrete_count = 1
    else:
        concrete_count = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--concrete-count" and i + 1 < len(sys.argv):
            concrete_count = int(sys.argv[i + 1])
            break
        if arg.startswith("--concrete-count="):
            concrete_count = int(arg.split("=", 1)[1])
            break

    # --quiet-count N（省略時は count>=5 なら 2、2-4 なら 1、それ以外 0）
    if count >= 5:
        quiet_count = 2
    elif count >= 2:
        quiet_count = 1
    else:
        quiet_count = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--quiet-count" and i + 1 < len(sys.argv):
            quiet_count = int(sys.argv[i + 1])
            break
        if arg.startswith("--quiet-count="):
            quiet_count = int(arg.split("=", 1)[1])
            break

    # --playful-count N（省略時は count>=5 なら 1、それ以外 0）
    playful_count = 1 if count >= 5 else 0
    for i, arg in enumerate(sys.argv):
        if arg == "--playful-count" and i + 1 < len(sys.argv):
            playful_count = int(sys.argv[i + 1])
            break
        if arg.startswith("--playful-count="):
            playful_count = int(arg.split("=", 1)[1])
            break

    # --wordplay-count N（「言葉のあや」を忍ばせる本数）
    # 省略時は count>=6 なら 2、count>=3 なら 1、それ以外 0。
    # 週1〜2本程度の頻度で自然に混ぜる運用方針に合わせた既定値。
    if count >= 6:
        wordplay_count = 2
    elif count >= 3:
        wordplay_count = 1
    else:
        wordplay_count = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--wordplay-count" and i + 1 < len(sys.argv):
            wordplay_count = int(sys.argv[i + 1])
            break
        if arg.startswith("--wordplay-count="):
            wordplay_count = int(arg.split("=", 1)[1])
            break

    config = get_config()
    client = anthropic.Anthropic(api_key=config["api_key"])
    model = config["model"]

    # --current-topic-count N
    # 既定: count>=5 でトピックが2件以上あれば 2、1件しかなければ 1、無ければ 0。
    # 7本中 2本程度は時事ネタを混ぜたい、という運用方針に合わせた既定値。
    available_by_usage = topics_by_usage(config["data_dir"])
    available_topic_total = sum(len(v) for v in available_by_usage.values())
    if count >= 5 and available_topic_total >= 2:
        current_topic_count = 2
    elif count >= 5 and available_topic_total >= 1:
        current_topic_count = 1
    else:
        current_topic_count = 0
    for i, arg in enumerate(sys.argv):
        if arg == "--current-topic-count" and i + 1 < len(sys.argv):
            current_topic_count = int(sys.argv[i + 1])
            break
        if arg.startswith("--current-topic-count="):
            current_topic_count = int(arg.split("=", 1)[1])
            break

    # 使えるトピックが無いのに >0 を指定された場合は 0 に落とす（生成は続行）
    if current_topic_count > 0 and available_topic_total == 0:
        print("⚠ current_topics.json に使えるトピックがありません。current-topic-count=0 に落とします。")
        print("   （`python scripts/fetch_news_topics.py` で取得してください）")
        current_topic_count = 0

    dates = [(start_date + timedelta(days=i)).isoformat() for i in range(count)]

    print(f"\n{'='*50}")
    print(f"  Note Fiction Bot — バッチ生成（7本）")
    print(f"  対象日付: {dates[0]} 〜 {dates[-1]}")
    print(f"{'='*50}\n")

    start_time = time.time()
    results = []

    if publish_only:
        # 既存ファイルから結果を構築
        for d in dates:
            output_path = config["output_dir"] / f"{d}.md"
            if output_path.exists():
                text = output_path.read_text(encoding="utf-8")
                title = ""
                for line in text.splitlines():
                    if line.startswith("# "):
                        title = line[2:].strip()
                        break
                results.append({
                    "date": d,
                    "title": title,
                    "output_path": str(output_path),
                    "status": "generated",
                })
            else:
                print(f"⚠ {d}: ファイルなし、スキップ")
                results.append({"date": d, "status": "failed"})
    else:
        # 1本ずつ「候補生成 → 採用 → 履歴更新」を回す。
        # 履歴は generate_one 内の add_to_history で更新されるので、次の反復では
        # 直近の連続が自動的に回避される。
        tone_label = tones_by_id(config["data_dir"])
        plan = allocate_tone_plan(
            len(dates),
            n_concrete=concrete_count,
            n_quiet=quiet_count,
            n_playful=playful_count,
            n_current_topic=current_topic_count,
            tones_dir=config["data_dir"],
            data_dir=config["data_dir"],
        )

        # current_topic スロットに、バッチ内で重複しないようトピックを割り当てる。
        # main / gag / conversation / background の優先順で拾い、tone は usage_mode から決める。
        used_topic_ids: set[str] = set()
        topic_rng = random.Random()
        for slot in plan:
            if slot.get("category") != "current_topic":
                continue
            topic = pick_topic_for_slot(
                config["data_dir"],
                used_topic_ids,
                prefer_modes=("main", "gag", "conversation", "background"),
                rng=topic_rng,
            )
            if topic is None:
                # 取れなかったら varied 扱いに格下げする（生成は続ける）
                slot["category"] = "varied"
                slot["current_topic"] = None
                continue
            used_topic_ids.add(topic.get("id", ""))
            slot["current_topic"] = topic
            # usage_mode に対応する tone を上書き（fallback として元の tone を残す）
            mode_tone = USAGE_MODE_TONE.get(topic.get("usage_mode", ""))
            if mode_tone:
                slot["tone"] = mode_tone

        # 「言葉のあや」スロットを割り当てる。
        # 全スロットに均等に散らし、毎回ではなく週1〜2本程度だけ忍ばせる。
        wp_n = min(wordplay_count, len(plan))
        wordplay_slots = set(_pick_distributed(list(range(len(plan))), wp_n, n_total=len(plan)))
        for idx in wordplay_slots:
            plan[idx]["wordplay"] = True

        print("各話で構造化テーマ生成（8スロット式）を行い、1本ずつ採用していきます。")
        print("【今回のトーン配分】")
        for d, slot in zip(dates, plan):
            tone = slot.get("tone")
            tone_def = tone_label.get(tone, {}) if tone else {}
            label = tone_def.get("label", tone) if tone else "—"
            warmth = tone_def.get("warmth", "—") if tone else "—"
            cat = slot.get("category", "—")
            tt = slot.get("theme_type") or "—"
            topic = slot.get("current_topic")
            topic_tag = ""
            if topic:
                topic_tag = f" / topic={topic.get('usage_mode')}「{(topic.get('headline') or '')[:18]}…」"
            wp_tag = " / 言葉のあや" if slot.get("wordplay") else ""
            print(
                f"  {d}: category={cat:<13} theme_type={tt:<14} tone={tone or '—':<18}"
                f" warmth={warmth:<8} ({label}){topic_tag}{wp_tag}"
            )
        print()

        for i, target_date in enumerate(dates, 1):
            slot = plan[i - 1]
            prefer_type = slot.get("theme_type")
            avoid_type = slot.get("avoid_theme_type")
            prefer_tone = slot.get("tone")
            current_topic = slot.get("current_topic")
            tone_lbl = tone_label.get(prefer_tone, {}).get("label", prefer_tone) if prefer_tone else None

            slot_bits = []
            if prefer_type == "concrete_topic":
                slot_bits.append("concrete_topic 枠")
            if current_topic:
                slot_bits.append(f"current_topic（{current_topic.get('usage_mode')}）")
            if prefer_tone:
                slot_bits.append(f"tone={prefer_tone}（{tone_lbl}）")
            slot_tag = f" [{' / '.join(slot_bits)}]" if slot_bits else ""

            print(f"\n{'─'*40}")
            print(f"[{i}/{len(dates)}] {target_date}: テーマ候補を生成中...{slot_tag}")
            print(f"{'─'*40}")
            if current_topic:
                print(f"  時事ネタ: 「{current_topic.get('headline')}」 (mode={current_topic.get('usage_mode')})")

            try:
                theme_meta = pick_theme_with_meta(
                    client, model,
                    prefer_theme_type=prefer_type,
                    avoid_theme_type=avoid_type,
                    prefer_tone=prefer_tone,
                    current_topic=current_topic,
                )
            except Exception as e:
                print(f"  ✗ テーマ生成失敗: {e}")
                results.append({
                    "date": target_date,
                    "status": "failed",
                    "error": f"theme_picker: {e}",
                })
                continue

            # LLMがtoneを書き忘れても、配分意図を上書きで反映する
            if prefer_tone and not theme_meta.get("tone"):
                theme_meta["tone"] = prefer_tone

            # 「言葉のあや」スロットなら執筆時に追加指示を効かせる
            if slot.get("wordplay"):
                theme_meta["wordplay"] = True
                print("  言葉のあや: この回は言葉遊びを自然に1つ忍ばせます")

            tag = " / ".join(
                f"{k}={theme_meta[k]}"
                for k in ("theme_type", "tone", "character", "setting") if theme_meta.get(k)
            )
            print(f"  採用テーマ: {theme_meta['theme']}")
            if tag:
                print(f"  メタ: {tag}")
            if theme_meta.get("current_topic_id"):
                print(f"  時事ネタ反映: {theme_meta.get('current_topic_id')}")

            result = generate_one(client, model, config, theme_meta, target_date)
            results.append(result)

    # note 下書き保存
    if not generate_only:
        print(f"\n{'='*50}")
        print(f"  note 下書き保存フェーズ")
        print(f"{'='*50}")
        results = publish_batch(results)

    # 結果サマリー
    elapsed = round(time.time() - start_time, 1)
    print(f"\n{'='*50}")
    print(f"  バッチ実行結果")
    print(f"{'='*50}")

    for r in results:
        status_icon = "✓" if r.get("note_status") == "saved" or r["status"] == "generated" else "✗"
        note_status = r.get("note_status", "—")
        title = r.get("title", "—")
        print(f"  {status_icon} {r['date']}: 「{title}」")
        print(f"    生成: {r['status']} | note: {note_status} | ファイル: {r.get('output_path', '—')}")

    print(f"\n  所要時間: {elapsed}秒")
    print(f"{'='*50}\n")

    # バッチ履歴を保存
    history_dir = config["data_dir"] / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    batch_history_path = history_dir / f"batch_{date.today().isoformat()}.json"
    batch_history_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"バッチ履歴: {batch_history_path}")


if __name__ == "__main__":
    main()
