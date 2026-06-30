#!/usr/bin/env python3
"""output/<date>.md の記事を note の下書きとして保存する（複数日分まとめて）。

2026-06 時点の note エディタ（editor.note.com）に合わせたセレクタを使う。
公開はしない。下書き保存のみ。

使い方:
    python scripts/publish_drafts_to_note.py --start-date 2026-06-19 --count 14
    python scripts/publish_drafts_to_note.py --dates 2026-06-19,2026-06-20
    HEADLESS=1 ... で headless（※ note エディタは headless だと描画されないことがある）

前提:
    - data/note_session/browser_data に note ログイン済みのセッションがあること
"""

import os
import re
import sys
import json
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.config import get_config
from src.note_body import prepare_body_for_note

EDITOR_NEW_URL = "https://editor.note.com/new"
ROOT_DIR = Path(__file__).resolve().parent.parent
SESSION_DIR = ROOT_DIR / "data" / "note_session"
SCHEDULE_DEBUG_DIR = SESSION_DIR / "schedule_debug"  # /note schedule --debug の保存先
IMAGES_DIR = ROOT_DIR / "output" / "images"  # 見出し画像（実画像）の置き場

TITLE_SELECTOR = 'textarea[placeholder="記事タイトル"]'
BODY_SELECTOR = '.ProseMirror[contenteditable="true"]'
SAVE_SELECTOR = 'button:has-text("下書き保存")'

# ── 予約投稿（公開設定画面）用セレクタ。note 側 UI 変更に備え複数候補を持つ。 ──
PROCEED_PUBLISH_SELECTORS = (
    'button:has-text("公開に進む")',
    'a:has-text("公開に進む")',
    '[role="button"]:has-text("公開に進む")',
)
HASHTAG_INPUT_SELECTORS = (
    'input[placeholder*="ハッシュタグ"]',
    'textarea[placeholder*="ハッシュタグ"]',
    'input[placeholder*="タグ"]',
    '[data-name="hashtag"] input',
)
# 公開設定画面が「読み込み完了」したと判断するためのテキストマーカー
PUBLISH_READY_MARKERS = (
    "ハッシュタグを追加する",
    "ハッシュタグ",
    "詳細設定",
    "予約投稿",
    "日時の設定",
    "投稿する",
)
# 予約投稿は「詳細設定」エリア最下部。「予約投稿」行の右にある「日時の設定」ボタンを押す。
DATETIME_SETTING_BUTTON_SELECTORS = (
    'button:has-text("日時の設定")',
    '[role="button"]:has-text("日時の設定")',
    'a:has-text("日時の設定")',
)
# 「日時の設定」クリック後に出るカレンダー/時刻ピッカーが開いたと判断するマーカー
DATETIME_PICKER_MARKERS = (
    "日時設定をキャンセル",
    "タイムゾーン",
    "日 月 火 水 木 金 土",
)
# カレンダー: 月移動の左右矢印（年月表示「M月 YYYY」の左右にある）。
# note の予約日時 UI は react-datepicker。専用の .react-datepicker__navigation--next /
# --previous と aria-label="Next Month"/"Previous Month" を最優先で使い、無い場合だけ
# 日本語 aria-label（次/翌/前）等のフォールバックに降りる。
CALENDAR_NEXT_SELECTORS = (
    '.react-datepicker__navigation--next',
    'button.react-datepicker__navigation--next',
    '[aria-label="Next Month"]',
    'button[aria-label*="Next Month" i]',
    'button[aria-label*="次"]',
    'button[aria-label*="翌"]',
    'button[aria-label*="next" i]',
    '[role="button"][aria-label*="next" i]',
    'button[aria-label*="month" i][aria-label*="next" i]',
)
CALENDAR_PREV_SELECTORS = (
    '.react-datepicker__navigation--previous',
    'button.react-datepicker__navigation--previous',
    '[aria-label="Previous Month"]',
    'button[aria-label*="Previous Month" i]',
    'button[aria-label*="前"]',
    'button[aria-label*="prev" i]',
    'button[aria-label*="previous" i]',
    '[role="button"][aria-label*="previous" i]',
    'button[aria-label*="month" i][aria-label*="prev" i]',
)
# 時刻リスト
TIME_OPTION_PROBE_LABELS = ("05:30", "06:00", "06:30", "07:00")
# 最終確定ボタン。予約日時を正しく設定すると、上部ボタンが「投稿する」→「予約投稿」に変わる。
# 予約フローで押してよいのは「予約投稿」だけ（「投稿する」＝即時投稿なので押さない）。
RESERVATION_BUTTON_SELECTORS = (
    'button:has-text("予約投稿")',
    '[role="button"]:has-text("予約投稿")',
    'a:has-text("予約投稿")',
)

# 予約投稿ボタン押下後、「予約が確定した」とみなす文言（note 側 UI 変更に備え複数候補）。
RESERVATION_DONE_PHRASES = (
    "予約投稿しました",
    "予約しました",
    "投稿を予約しました",
    "予約投稿が完了しました",
    "予約投稿を受け付けました",
    "記事を予約しました",
    "公開予定",
    "予約投稿済み",
    "予約済み",
)
# これらは「予約完了」ではない（記事は下書きのまま）ので、完了判定には使わない。
RESERVATION_NOT_DONE_PHRASES = (
    "下書き保存しました",
    "下書きを保存しました",
)

# 予約投稿ボタン押下直後の固定待機（ms）。完了検知の成否に関わらず、ここで必ず待つ。
# 「押した直後にブラウザが閉じてしまう」現象を構造的に潰すための安全弁（通常実行時のみ）。
POST_CLICK_SAFETY_WAIT_MS = 10_000

# 見出し画像（eyecatch）アップロード。2026-06 の note エディタ実 UI に合わせる:
#   タイトル上部の「丸い画像＋アイコン」ボタン（テキストなし）をクリック
#   → メニューが開く → 一番上の「画像をアップロード」をクリック → ファイル選択。
# UI 変更に備え、アイコン探索は複数戦略（属性キーワード / svg・img 内包 / 位置）で行う。

# 画像アイコンらしいボタンを広めに集める土台セレクタ（テキストではなく中身で拾う）
HEADER_IMAGE_ICON_SELECTOR = (
    'button:has(svg), button:has(img), '
    '[role="button"]:has(svg), [role="button"]:has(img)'
)
# メニュー内「画像をアップロード」項目。最優先でこれを押す（公開・投稿系は押さない）。
HEADER_IMAGE_UPLOAD_MENU_SELECTORS = (
    'text=画像をアップロード',
    'button:has-text("画像をアップロード")',
    '[role="menuitem"]:has-text("画像をアップロード")',
)
# 隠れた file input への直接フォールバック（画像受け付けを優先）
HEADER_IMAGE_FILE_INPUT_SELECTORS = (
    'input[type="file"][accept*="image"]',
    'input[accept*="image"]',
    'input[type="file"]',
)
# 画像アップロード後に出る「トリミング/位置調整」モーダル本体。
CROP_DIALOG_SELECTORS = (
    '[role="dialog"]',
    '.ReactModal__Content',
    '[class*="ImageEditor"]',
    '[class*="imageEditor"]',
)
# モーダル右下の「保存」ボタン。必ず dialog 内に scope し、記事全体の「下書き保存」は押さない。
CROP_DIALOG_SAVE_SELECTORS = (
    '[role="dialog"] button:has-text("保存")',
    '[role="dialog"] [role="button"]:has-text("保存")',
    '.ReactModal__Content button:has-text("保存")',
)
# アイコン候補のスコアリング用キーワード（aria-label / title に含まれれば優先）
_ICON_LABEL_KEYWORDS = (
    "画像", "見出し", "アイキャッチ", "eyecatch", "image", "cover", "thumbnail",
)
# 画像アップロード処理内では絶対にクリックしないボタンのテキスト（下書き保存・公開・投稿など）
_FORBIDDEN_BUTTON_TEXT = (
    "下書き保存", "保存", "公開", "投稿", "削除", "プレビュー", "設定", "目次",
)


def parse_markdown(text: str) -> tuple[str, str]:
    title = ""
    body_lines: list[str] = []
    for line in text.splitlines():
        if not title and line.startswith("# "):
            title = line[2:].strip()
        else:
            body_lines.append(line)
    return title, "\n".join(body_lines).strip()


def collect_dates() -> list[str]:
    if "--dates" in sys.argv:
        raw = sys.argv[sys.argv.index("--dates") + 1]
        return [d.strip() for d in raw.split(",") if d.strip()]
    start = date.today()
    count = 1
    for i, a in enumerate(sys.argv):
        if a == "--start-date":
            start = date.fromisoformat(sys.argv[i + 1])
        if a == "--count":
            count = int(sys.argv[i + 1])
    return [(start + timedelta(days=i)).isoformat() for i in range(count)]


def type_body(page, editor, body: str) -> None:
    """本文を note エディタに入力する。段落間は Enter を2回送って空行（空段落）を入れる。

    note のエディタ（ProseMirror）は Enter 1回だと段落が詰まって見えるため、段落の
    区切り（\\n\\n）では Enter を2回送って段落間に空段落を挟む。段落内の単一改行
    （\\n）は Shift+Enter のソフト改行にする。
    """
    editor.click()
    page.wait_for_timeout(200)
    paragraphs = [p for p in body.split("\n\n") if p.strip() != ""]
    for i, para in enumerate(paragraphs):
        if i > 0:
            editor.press("Enter")
            editor.press("Enter")  # 段落間に空段落を1つ挟む（noteで段落が詰まらないように）
        lines = para.split("\n")
        for j, line in enumerate(lines):
            if j > 0:
                editor.press("Shift+Enter")
            if line:
                editor.type(line, delay=2)


def _find_crop_dialog(page):
    """トリミング/位置調整モーダル本体を返す。無ければ (None, None)。"""
    for sel in CROP_DIALOG_SELECTORS:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return loc, sel
        except Exception:  # noqa: BLE001
            continue
    return None, None


def _wait_for_crop_dialog(page, log, max_wait_ms: int = 10000):
    """画像アップロード後のトリミング/位置調整モーダルが出るまで待つ。"""
    waited, step = 0, 500
    while waited <= max_wait_ms:
        loc, sel = _find_crop_dialog(page)
        if loc is not None:
            log(f"crop/position dialog detected ({sel})")
            return loc, sel
        page.wait_for_timeout(step)
        waited += step
    return None, None


def _click_dialog_save_button(page, log) -> bool:
    """モーダル内の「保存」ボタンをクリックする。右下に最も近い候補を選ぶ。

    dialog に scope したセレクタのみ使う。記事全体の「下書き保存」「公開」「投稿」は
    絶対にクリックしない（テキスト一致でも除外する）。
    """
    candidates = []
    for sel in CROP_DIALOG_SAVE_SELECTORS:
        try:
            loc = page.locator(sel)
            n = loc.count()
        except Exception:  # noqa: BLE001
            continue
        for i in range(n):
            el = loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                text = (el.inner_text() or "").strip()
                # 記事全体の保存・公開・投稿系は dialog 内でも念のため弾く
                if any(bad in text for bad in ("下書き保存", "公開", "投稿")):
                    continue
                box = el.bounding_box() or {"x": 0, "y": 0}
                # 右下に近いほど大きいスコア（x+y）。同点なら後勝ち＝リスト後方。
                score = box.get("x", 0) + box.get("y", 0)
                candidates.append((score, text, el))
            except Exception:  # noqa: BLE001
                continue
    if not candidates:
        return False
    candidates.sort(key=lambda c: c[0])  # 末尾が最も右下
    _score, text, el = candidates[-1]
    log(f"dialog save button found (text={text!r}, candidates={len(candidates)})")
    el.click(timeout=4000)
    log("dialog save button clicked")
    return True


def _wait_dialog_closed(page, log, max_wait_ms: int = 10000) -> bool:
    """モーダルが閉じるまで待つ。"""
    log("waiting for dialog to close")
    waited, step = 0, 500
    while waited <= max_wait_ms:
        loc, _ = _find_crop_dialog(page)
        if loc is None:
            log("dialog closed")
            return True
        page.wait_for_timeout(step)
        waited += step
    log("dialog did not close (timeout)")
    return False


# 見出し画像エリアの状態（ローディング有無・img の src / naturalSize）を一括取得する JS。
# 「3つのドット」ローディングは class/aria/role と、… や ... のテキストの両面で拾う。
_HEADER_IMAGE_STATE_JS = r"""
() => {
  const loadingSel = [
    '[aria-busy="true"]',
    '[role="progressbar"]',
    '[class*="loading" i]',
    '[class*="spinner" i]',
    '[class*="progress" i]',
    '[class*="busy" i]',
    '[class*="dots" i]',
    '[class*="skeleton" i]',
  ].join(', ');
  let loading = !!document.querySelector(loadingSel);
  if (!loading) {
    const dots = new Set(['...', '…', '・・・', '。。。']);
    const scope = document.querySelectorAll(
      'figure *, [class*="eyecatch" i] *, [class*="eyeCatch" i] *, header *');
    for (const n of scope) {
      const t = (n.textContent || '').trim();
      if (dots.has(t)) { loading = true; break; }
    }
  }
  let imgs = Array.from(document.querySelectorAll('figure img'));
  if (imgs.length === 0)
    imgs = Array.from(document.querySelectorAll(
      '[class*="eyecatch" i] img, [class*="eyeCatch" i] img'));
  const allImgs = Array.from(document.querySelectorAll('img'));
  const target = imgs.find(im => im.src && im.naturalWidth > 0) || imgs[0] || null;
  const visibleImg = allImgs.some(im => {
    const r = im.getBoundingClientRect();
    return im.src && r.width > 0 && r.height > 0;
  });
  return {
    loading: loading,
    imgCount: allImgs.length,
    hasSrc: !!(target && target.src),
    naturalWidth: target ? target.naturalWidth : 0,
    naturalHeight: target ? target.naturalHeight : 0,
    visibleImg: visibleImg,
  };
}
"""


def _inspect_header_image_state(page) -> dict | None:
    """見出し画像エリアの状態 dict を返す。取得失敗時は None（=まだ不明）。"""
    try:
        return page.evaluate(_HEADER_IMAGE_STATE_JS)
    except Exception:  # noqa: BLE001
        return None


def wait_for_header_image_ready(
    page, before_img_count: int, timeout_ms: int = 90000, log=print
) -> bool:
    """モーダル保存後、「3つのドット」ローディングが終わり見出し画像が表示されるまで待つ。

    固定 sleep ではなくポーリングで待つ。完了条件は「ローディングが消えている」かつ
    「見出し画像が visible」かつ「img の src が空でなく naturalWidth/Height>0、または
    img 数が増えた」。最大 timeout_ms（既定90秒）まで待ち、2秒ごとに状態をログする。
    """
    log("waiting for header image upload to finish")
    waited, step, last_logged = 0, 1000, -1
    while waited <= timeout_ms:
        state = _inspect_header_image_state(page)
        loading = bool(state.get("loading")) if state else True
        img_count = int(state.get("imgCount", 0)) if state else 0
        visible = bool(state.get("visibleImg")) if state else False
        has_src = bool(state.get("hasSrc")) if state else False
        nw = int(state.get("naturalWidth", 0)) if state else 0
        nh = int(state.get("naturalHeight", 0)) if state else 0

        elapsed = waited // 1000
        if elapsed != last_logged and elapsed % 2 == 0:
            last_logged = elapsed
            log(f"wait elapsed seconds: {elapsed}")
            log(f"loading indicator found {str(loading).lower()}")
            log(f"visible header image found {str(visible).lower()}")
            log(f"candidate img count: {img_count}")
            log(f"header image natural size if available: {nw}x{nh} (src={'set' if has_src else 'none'})")

        increased = img_count > before_img_count
        real_img = has_src and nw > 0 and nh > 0
        if (not loading) and visible and (real_img or increased):
            log("header image upload completed")
            return True

        page.wait_for_timeout(step)
        waited += step

    log("header image upload timeout")
    return False


def _finalize_header_image(page, before_count: int, log, date_label: str) -> bool:
    """file セット後の確定フロー: 位置調整モーダル → 保存 → 反映待ち → True/False。

    画像が下書き画面に反映されたことを確認できて初めて True を返す。
    確認できなければ debug screenshot/html を残して False を返す。
    """
    dialog, _ = _wait_for_crop_dialog(page, log)

    if dialog is None:
        # モーダルが出ない UI も一応許容: 直接、ローディング完了＋画像表示を待つ
        log("crop/position dialog not detected; checking header image directly")
        if wait_for_header_image_ready(page, before_count, log=log):
            log("upload_header_image returning True")
            return True
        _dump_image_debug(page, date_label, "ready_timeout", log)
        log("upload_header_image returning False")
        return False

    if not _click_dialog_save_button(page, log):
        log("dialog save button not found")
        _dump_image_debug(page, date_label, "after_modal_save_failed", log)
        log("upload_header_image returning False")
        return False

    _wait_dialog_closed(page, log)

    # モーダル保存後の「3つのドット」ローディングが終わるまで待つ（最大90秒）。
    # ここで True になるまで、記事全体の下書き保存には進ませない。
    if not wait_for_header_image_ready(page, before_count, log=log):
        _dump_image_debug(page, date_label, "ready_timeout", log)
        log("upload_header_image returning False")
        return False

    log("upload_header_image returning True")
    return True


def _dump_image_debug(page, date_label: str, tag: str, log) -> None:
    """画像アップロードのつまずき地点でスクショと HTML を保存する（UI 変更調査用）。"""
    stem = f"image_{tag}_{date_label or 'nodate'}"
    try:
        png = SESSION_DIR / f"{stem}.png"
        page.screenshot(path=str(png))
        log(f"debug screenshot 保存: {png.name}")
    except Exception as e:  # noqa: BLE001
        log(f"debug screenshot 保存失敗: {type(e).__name__}")
    try:
        html = SESSION_DIR / f"{stem}.html"
        html.write_text(page.content(), encoding="utf-8")
        log(f"debug html 保存: {html.name}")
    except Exception as e:  # noqa: BLE001
        log(f"debug html 保存失敗: {type(e).__name__}")


def _eyecatch_img_count(page) -> int:
    """見出し画像が入ったかの目安として figure 内の img 数を数える（取れなければ全 img）。"""
    for sel in ("figure img", "img"):
        try:
            c = page.locator(sel).count()
            if c:
                return c
        except Exception:  # noqa: BLE001
            continue
    return 0


def _find_upload_menu_item(page):
    """開いたメニュー内の「画像をアップロード」項目を返す。無ければ (None, None)。"""
    for sel in HEADER_IMAGE_UPLOAD_MENU_SELECTORS:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return loc, sel
        except Exception:  # noqa: BLE001
            continue
    return None, None


def _collect_icon_buttons(page, title_box, log) -> list:
    """タイトル上部の画像アイコンらしいボタン候補を、優先度順に並べて返す。

    属性キーワード（画像/image/cover 等）と、タイトル付近・上部という位置を加点する。
    「下書き保存」「公開」等のテキストを持つボタンは安全のため除外する。
    """
    try:
        raw = page.locator(HEADER_IMAGE_ICON_SELECTOR)
        total = raw.count()
    except Exception as e:  # noqa: BLE001
        log(f"アイコン候補の取得に失敗: {type(e).__name__}")
        return []
    log(f"アイコンらしいボタン総数（svg/img 内包）: {total}")

    scored: list[tuple[float, object, str]] = []
    for i in range(min(total, 40)):
        loc = raw.nth(i)
        try:
            if not loc.is_visible():
                continue
            label = ((loc.get_attribute("aria-label") or "") + " " +
                     (loc.get_attribute("title") or "")).strip()
            text = (loc.inner_text() or "").strip()
            if any(bad in text for bad in _FORBIDDEN_BUTTON_TEXT):
                continue  # 保存・公開・投稿系は触らない
            box = loc.bounding_box()
            if not box:
                continue

            score = 0.0
            if any(kw.lower() in label.lower() for kw in _ICON_LABEL_KEYWORDS):
                score += 100.0
            if title_box is not None:
                # タイトルと同じ高さ以下（上部）かつ近いほど優先
                if box["y"] <= title_box["y"] + title_box["height"]:
                    score += 30.0
                dist = abs(box["x"] - title_box["x"]) + abs(box["y"] - title_box["y"])
                score += max(0.0, 50.0 - dist / 20.0)
            else:
                score += max(0.0, 50.0 - box["y"] / 20.0)  # タイトル不明なら上部優先

            info = f"label={label!r} text={text[:20]!r} box=({box['x']:.0f},{box['y']:.0f})"
            scored.append((score, loc, info))
        except Exception:  # noqa: BLE001
            continue

    scored.sort(key=lambda c: c[0], reverse=True)
    return [(loc, info) for _, loc, info in scored]


def upload_header_image(page, image_path, log=print, date_label: str = "") -> bool:
    """note エディタで見出し画像をアップロードする。成功なら True を返す。

    実 UI（2026-06）: タイトル上部の丸い画像アイコンボタン → メニュー →
    「画像をアップロード」→ ファイル選択、の流れに合わせる。

    本文・タイトル保存とは独立。セレクタ不一致や予期せぬ事態でも例外は内部で
    握り潰して False を返し、本文保存フローを壊さない。「下書き保存」「公開」
    「投稿」ボタンはこの関数内では一切押さない。各ステップのログを丁寧に出す。
    """
    image_path = Path(image_path)
    if not image_path.exists():
        log(f"見出し画像が存在しないためアップロードをスキップ: {image_path}")
        return False

    log(f"見出し画像アップロード開始: name={image_path.name} size={image_path.stat().st_size}B")

    # 1) タイトル位置を取り、その上部左寄りに hover してアイコンを出す（座標フォールバック）
    title_box = None
    try:
        title_loc = page.locator(TITLE_SELECTOR).first
        if title_loc.count():
            title_box = title_loc.bounding_box()
    except Exception as e:  # noqa: BLE001
        log(f"タイトル位置の取得に失敗（hover はスキップ）: {type(e).__name__}")
    if title_box:
        hx = title_box["x"] + 24
        hy = max(title_box["y"] - 28, 8)
        try:
            page.mouse.move(hx, hy)
            page.wait_for_timeout(500)
            log(f"title 付近 hover 実行: ({hx:.0f},{hy:.0f})")
        except Exception as e:  # noqa: BLE001
            log(f"title 付近 hover に失敗（続行）: {type(e).__name__}")
    else:
        log("タイトル位置が取れず hover は省略（候補探索のみ続行）")

    # 2) 画像アイコン候補を集める
    candidates = _collect_icon_buttons(page, title_box, log)
    log(f"画像アイコン候補数: {len(candidates)}")

    # 3) 候補を順にクリックして、メニューに「画像をアップロード」が出るか確かめる
    for idx, (loc, info) in enumerate(candidates[:8]):
        log(f"画像アイコン候補#{idx} をクリック: {info}")
        try:
            loc.click(timeout=4000)
        except Exception as e:  # noqa: BLE001
            log(f"候補#{idx} のクリックで例外（次候補へ）: {type(e).__name__}")
            continue
        page.wait_for_timeout(600)

        item, isel = _find_upload_menu_item(page)
        if item is None:
            log("メニュー表示確認: 「画像をアップロード」項目 not found（Esc で閉じて次候補へ）")
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
            except Exception:  # noqa: BLE001
                pass
            continue

        log(f"メニュー表示確認: OK / 「画像をアップロード」メニュー項目 found ({isel})")
        before = _eyecatch_img_count(page)

        # 4-5) 「画像をアップロード」クリックを file chooser で捕捉してファイルを渡す
        try:
            with page.expect_file_chooser(timeout=5000) as fc_info:
                item.click(timeout=4000)
            log("file chooser opened")
            fc_info.value.set_files(str(image_path))
            log("file set completed")
        except Exception as e:  # noqa: BLE001
            log(f"file chooser not opened（{type(e).__name__}）。input fallback に切替")
            _dump_image_debug(page, date_label, "menu_no_filechooser", log)
            break  # メニューは出たので、以降は input fallback に賭ける

        # 位置調整モーダル → 右下「保存」 → 反映待ち。反映確認できて初めて True。
        return _finalize_header_image(page, before, log, date_label)

    else:
        # どの候補でもアップロードメニューが出なかった
        log("どのアイコン候補でもアップロードメニューが出なかった")
        _dump_image_debug(page, date_label, "icon_not_found", log)

    # 6) 隠れた input[type=file] / input[accept*=image] への直接フォールバック
    for sel in HEADER_IMAGE_FILE_INPUT_SELECTORS:
        try:
            finp = page.locator(sel).first
            if not finp.count():
                continue
            log(f"input fallback: {sel} に set_input_files")
            before = _eyecatch_img_count(page)
            finp.set_input_files(str(image_path))
            log("file set completed")
            # 位置調整モーダル → 右下「保存」 → 反映待ち。反映確認できて初めて True。
            return _finalize_header_image(page, before, log, date_label)
        except Exception as e:  # noqa: BLE001
            log(f"input fallback {sel} で例外（次候補へ）: {type(e).__name__}")

    log("見出し画像のアップロード口が見つからなかった（note 側 UI 変更の可能性）")
    _dump_image_debug(page, date_label, "no_upload_entry", log)
    return False


def save_jobs_to_note(jobs: list[dict], headless: bool = False, log=None) -> list[dict]:
    """与えられた {date,title,body} のジョブ群を note の下書きとして保存する。

    公開はしない。下書き保存のみ。CLI（main）と Slack ボットの両方から再利用する
    共通エントリ。playwright のセレクタを一箇所に集約しておくための関数。

    job に `image_path` があり、そのファイルが存在する場合のみ見出し画像も
    アップロードする（本文保存とは独立。画像が無ければ従来通り本文のみ保存）。

    log: 画像アップロードの詳細ログ出力先（callable）。省略時は print。
        Slack から呼ぶときは logs/slack_bot.log へ流す callback を渡す。

    返り値: 各ジョブの結果 dict のリスト。
        note_status  = saved / saved_unverified / logged_out / failed
        image_status = uploaded / upload_failed / no_image
    """
    from playwright.sync_api import sync_playwright

    if log is None:
        log = print

    results: list[dict] = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(SESSION_DIR / "browser_data"),
            headless=headless,
            slow_mo=120,
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        for n, job in enumerate(jobs, 1):
            d, title = job["date"], job["title"]
            # note 投入直前にメタデータ除去＋段落整形（公開はしない・下書きのみ）
            body = prepare_body_for_note(job["body"])
            rec = {
                "date": d, "title": title, "note_status": "failed",
                "draft_url": None, "image_status": "no_image",
            }
            print(f"\n[{n}/{len(jobs)}] {d} 「{title}」 を保存中...")
            try:
                page.goto(EDITOR_NEW_URL, wait_until="networkidle", timeout=45000)
                page.wait_for_selector(TITLE_SELECTOR, timeout=20000)
                page.wait_for_timeout(800)

                # ログイン切れ検出
                if "login" in page.url or "signin" in page.url:
                    print("  ✗ ログインが切れています。中断します。")
                    rec["note_status"] = "logged_out"
                    results.append(rec)
                    break

                # タイトル
                page.fill(TITLE_SELECTOR, title)

                # 本文（段落分けが note 上で保たれるかの診断ログを出す）
                page.wait_for_selector(BODY_SELECTOR, timeout=20000)
                editor = page.locator(BODY_SELECTOR).first
                paras = [p for p in body.split("\n\n") if p.strip()]
                preview = body[:300].replace("\n", "\\n")
                log(f"[body:{d}] raw body length: {len(job.get('body', ''))}")
                log(f"[body:{d}] cleaned body length: {len(body)}")
                log(f"[body:{d}] note body paragraphs={len(paras)} double_newlines={body.count(chr(10) * 2)}")
                log(f"[body:{d}] note input method: keyboard")
                log(f"[body:{d}] body preview (first 300, escaped): {preview}")
                type_body(page, editor, body)

                # 見出し画像（任意）: image_path があり実ファイルが存在する場合のみ。
                # 失敗しても本文保存は続行する（rec["image_status"] に結果を残す）。
                image_path = job.get("image_path")
                if image_path and Path(image_path).exists():
                    img_log = lambda m, _d=d: log(f"[image:{_d}] {m}")
                    try:
                        ok = upload_header_image(page, image_path, log=img_log, date_label=d)
                        rec["image_status"] = "uploaded" if ok else "upload_failed"
                    except Exception as e:  # noqa: BLE001  本文保存を絶対に止めない
                        rec["image_status"] = "upload_failed"
                        rec["image_error"] = str(e)
                        img_log(f"アップロードで予期せぬ例外: {type(e).__name__}: {e}")
                elif image_path:
                    log(f"[image:{d}] image_path 指定があるが実ファイルが無い: {image_path}")

                # 反映待ち → 下書き保存
                page.wait_for_timeout(1500)
                save_btn = page.locator(SAVE_SELECTOR).first
                save_btn.click(timeout=15000)
                page.wait_for_timeout(3500)

                # 検証: タイトルが入っているか / URL が下書きに変わったか
                got = page.locator(TITLE_SELECTOR).first.input_value()
                url = page.url
                rec["draft_url"] = url
                if got.strip() == title.strip():
                    rec["note_status"] = "saved"
                    print(f"  ✓ 保存 (url={url})")
                else:
                    rec["note_status"] = "saved_unverified"
                    print(f"  ⚠ 保存したがタイトル照合不一致 (got='{got[:20]}', url={url})")

                page.screenshot(path=str(SESSION_DIR / f"saved_{d}.png"))

            except Exception as e:
                print(f"  ✗ エラー: {e}")
                rec["note_error"] = str(e)
                try:
                    page.screenshot(path=str(SESSION_DIR / f"error_{d}.png"))
                except Exception:
                    pass
            results.append(rec)

        (SESSION_DIR / "session.json").write_text(
            json.dumps({"last_used": date.today().isoformat()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        page.wait_for_timeout(1500)
        ctx.close()

    return results


# ───────────────────────── 予約投稿（公開設定画面） ─────────────────────────

def _dump_schedule_debug(page, date_label: str, log) -> None:
    """予約設定でつまずいた地点のスクショ・HTML を保存する（UI 変更調査用）。"""
    stem = f"schedule_failed_{date_label or 'nodate'}"
    try:
        png = SESSION_DIR / f"{stem}.png"
        page.screenshot(path=str(png))
        log(f"debug screenshot 保存: {png.name}")
    except Exception as e:  # noqa: BLE001
        log(f"debug screenshot 保存失敗: {type(e).__name__}")
    try:
        html = SESSION_DIR / f"{stem}.html"
        html.write_text(page.content(), encoding="utf-8")
        log(f"debug html 保存: {html.name}")
    except Exception as e:  # noqa: BLE001
        log(f"debug html 保存失敗: {type(e).__name__}")


def _click_first_visible(page, selectors, log, what: str) -> bool:
    """selectors のうち最初に見つかった visible 要素をクリックする。"""
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                loc.click(timeout=6000)
                log(f"{what} clicked ({sel})")
                return True
        except Exception as e:  # noqa: BLE001
            log(f"{what} 候補 {sel} で例外（次へ）: {type(e).__name__}")
    return False


def _page_text(page) -> str:
    """document.body.innerText を取得する（取れなければ空文字）。"""
    try:
        return page.evaluate("() => document.body.innerText || ''") or ""
    except Exception:  # noqa: BLE001
        return ""


def _scroll_to_top(page, log=None) -> None:
    try:
        page.evaluate("() => window.scrollTo(0, 0)")
        page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001
        pass


def _scroll_down(page, amount: int = 1200) -> None:
    try:
        page.evaluate(f"() => window.scrollBy(0, {amount})")
        page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001
        pass


def _wait_publish_settings_ready(page, log, max_wait_ms: int = 30000) -> bool:
    """「公開に進む」後、公開設定画面が完全に読み込まれるまで待つ。

    ハッシュタグ / 詳細設定 / 予約投稿 / 日時の設定 / 投稿する のいずれかが
    見えるまで最大 max_wait_ms 待つ。2秒ごとに状態をログ出力する。
    """
    log("waiting for publish settings screen")
    waited, step, last = 0, 1000, -1
    while waited <= max_wait_ms:
        text = _page_text(page)
        hit = next((m for m in PUBLISH_READY_MARKERS if m in text), None)
        elapsed = waited // 1000
        if elapsed != last and elapsed % 2 == 0:
            last = elapsed
            log(f"waiting for publish settings screen... elapsed={elapsed}s marker={hit or 'none'}")
        if hit:
            log(f"publish settings screen ready (marker={hit})")
            return True
        page.wait_for_timeout(step)
        waited += step
    log("publish settings screen ready: timeout（マーカー未検出）")
    return False


def _find_hashtag_field(page, log):
    """公開設定画面上部のハッシュタグ入力欄を探す。見つからなければ上部へスクロールして再探索。"""
    def _try() -> tuple[object | None, str]:
        # 1) placeholder「ハッシュタグを追加する」を最優先（get_by_placeholder）
        try:
            loc = page.get_by_placeholder("ハッシュタグを追加する").first
            if loc.count() and loc.is_visible():
                return loc, 'get_by_placeholder("ハッシュタグを追加する")'
        except Exception:  # noqa: BLE001
            pass
        # 2) CSS セレクタ群
        for sel in HASHTAG_INPUT_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    return loc, sel
            except Exception:  # noqa: BLE001
                continue
        return None, ""

    field, used = _try()
    if field is None:
        log("hashtag input not found; scrolling to top and retrying")
        _scroll_to_top(page, log)
        field, used = _try()
    return field, used


def _enter_hashtags(page, tags, log) -> list[str]:
    """ハッシュタグ欄に tags を1つずつ Enter 確定で入力し、登録できなかった一覧を返す。"""
    failed: list[str] = []
    field, used = _find_hashtag_field(page, log)
    if field is None:
        log("tag input failure: ハッシュタグ入力欄が見つからない")
        return list(tags)
    log(f"hashtag input selector used: {used}")

    for tag in tags:
        word = tag.lstrip("#")
        try:
            field.click(timeout=4000)
            field.type(word, delay=10)
            page.keyboard.press("Enter")  # 1つずつ Enter 確定（連結を防ぐ）
            page.wait_for_timeout(400)
            log(f"tag input success: #{word}")
        except Exception as e:  # noqa: BLE001
            failed.append(word)
            log(f"tag input failure: #{word} ({type(e).__name__})")

    # 反映確認（ベストエフォート）: 入力後のテキストにタグ語が現れているか
    page_text_after = _page_text(page)
    for tag in tags:
        word = tag.lstrip("#")
        if word in failed:
            continue
        if word not in page_text_after:
            failed.append(word)
            log(f"tag input failure(確認): #{word} が画面に見当たらない")
    return failed


def _find_and_open_datetime_setting(page, log) -> bool:
    """「詳細設定」最下部の予約投稿行にある「日時の設定」ボタンを見つけてクリックする。

    画面下部までスクロールしないと見えないことがあるため、複数回スクロールして探す。
    クリック後、カレンダー/時刻ピッカーが開くまで待つ。開けば True。
    """
    # 1) 詳細設定 / 予約投稿 行が見えるまで下方向にスクロールしながら探す
    detail_seen = reservation_seen = False
    for i in range(8):
        text = _page_text(page)
        if not detail_seen and "詳細設定" in text:
            detail_seen = True
            log("detail settings found")
        if not reservation_seen and "予約投稿" in text:
            reservation_seen = True
            log("reservation row found")
        # 「日時の設定」ボタンが可視なら抜ける
        for sel in DATETIME_SETTING_BUTTON_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    log(f"datetime setting button found ({sel})")
                    loc.click(timeout=5000)
                    log("datetime setting button clicked")
                    return _wait_datetime_picker(page, log)
            except Exception as e:  # noqa: BLE001
                log(f"日時の設定 候補 {sel} で例外: {type(e).__name__}")
        log(f"scrolling to detail settings (step {i + 1})")
        _scroll_down(page)
    log("datetime setting button found: 「日時の設定」が見つからない")
    return False


def _wait_datetime_picker(page, log, max_wait_ms: int = 10000) -> bool:
    """カレンダー/時刻ピッカーが開くまで待つ。"""
    waited, step = 0, 500
    while waited <= max_wait_ms:
        text = _page_text(page)
        if any(m in text for m in DATETIME_PICKER_MARKERS):
            log("calendar/time picker opened")
            return True
        page.wait_for_timeout(step)
        waited += step
    log("calendar/time picker opened: timeout（ピッカー未検出）")
    return False


# react-datepicker のヘッダ年月だけをスコープして取り出す JS。
# ページ全体の innerText を正規表現で舐めると、下部の確認表示（既定の予約日時
# 「2026年6月30日…」など）を年月と取り違える事故が起きるため、カレンダーの
# ヘッダ要素（.react-datepicker__current-month / 月年ドロップダウン / __header）
# からだけ年月テキストを取り出す。取れなければ空文字。
_CAL_MONTH_TEXT_JS = r"""
() => {
  // NOTE_CAL_MONTH_TEXT: react-datepicker ヘッダの年月テキストのみを返す
  const cm = document.querySelector('.react-datepicker__current-month');
  if (cm && (cm.textContent || '').trim()) return (cm.textContent || '').trim();
  const msel = document.querySelector('.react-datepicker__month-select');
  const ysel = document.querySelector('.react-datepicker__year-select');
  if (msel && ysel) {
    const mo = msel.options[msel.selectedIndex], yo = ysel.options[ysel.selectedIndex];
    if (mo && yo) return ((yo.textContent || '').trim() + ' ' + (mo.textContent || '').trim());
  }
  const hdr = document.querySelector('.react-datepicker__header');
  if (hdr) {
    const m = (hdr.textContent || '').match(/(\d{1,2}\s*月\s*\d{4}|\d{4}\s*年\s*\d{1,2}\s*月)/);
    if (m) return m[0];
  }
  return '';
}
"""


def _parse_year_month(text: str) -> tuple[int, int] | None:
    """「6月 2026」「2026年6月」等の文字列から (year, month) を取り出す。"""
    if not text:
        return None
    # 「6月 2026」形式を優先（確認表示「2026年6月20日」と取り違えないため）
    m = re.search(r"(\d{1,2})\s*月\s*(\d{4})", text)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def _read_calendar_month(page) -> tuple[int, int] | None:
    """カレンダーのヘッダから表示中の年月を (year, month) で読む。読めなければ None。

    まず react-datepicker のヘッダ要素にスコープして読む。取れない場合だけ、保険として
    ページ全体テキストにフォールバックする（旧挙動）。
    """
    scoped = _safe_eval(page, _CAL_MONTH_TEXT_JS, "") or ""
    parsed = _parse_year_month(scoped)
    if parsed:
        return parsed
    return _parse_year_month(_page_text(page))


def _click_month_arrow(page, direction: str, log) -> str | None:
    """月移動の矢印（next / previous）をクリックする。投稿する・キャンセルは押さない。

    クリックに使えたセレクタ文字列を返す。どれも押せなければ None。
    """
    selectors = CALENDAR_NEXT_SELECTORS if direction == "next" else CALENDAR_PREV_SELECTORS
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                loc.click(timeout=4000)
                return sel
        except Exception as e:  # noqa: BLE001
            log(f"month arrow 候補 {sel} で例外: {type(e).__name__}")
    return None


def _navigate_calendar_to(page, run_at, log, max_steps: int = 24) -> bool:
    """カレンダーを指定年月まで移動してから日付選択に進めるようにする。到達できれば True。

    要件:
    - run_at の年月（例 2026-07）に、必ずヘッダ表示が一致するまで移動する。
    - current < target なら Next Month、current > target なら Previous Month。
    - クリック後はヘッダの年月表示が実際に変わるまで待ってから次の比較に進む。
    - 最大 max_steps 回まで。到達するまで日付クリックには進ませない。
    """
    target = (run_at.year, run_at.month)
    log(f"target month: {target[0]:04d}-{target[1]:02d}")
    for _ in range(max_steps + 1):
        cur = _read_calendar_month(page)
        if cur is None:
            log("calendar current month text before navigation: 読み取れず")
            log("target month reached false")
            return False
        log(f"calendar current month text before navigation: {cur[0]}年{cur[1]}月")
        if cur == target:
            log("target month reached")
            log("target month reached true")
            return True
        direction = "next" if cur < target else "previous"
        log(f"month navigation: {direction}")
        log(f"navigating month: {direction}")          # 後方互換ログ
        used = _click_month_arrow(page, direction, log)
        if not used:
            log("month navigation click failure")
            log("target month reached false")
            return False
        log(f"navigation button selector used: {used}")
        log("month navigation clicked")
        # ヘッダの年月表示が実際に変わるまで待つ（最大 ~3 秒ポーリング）
        waited = 0
        after = cur
        while waited <= 3000:
            page.wait_for_timeout(300)
            waited += 300
            after = _read_calendar_month(page)
            if after and after != cur:
                break
        if after:
            log(f"calendar current month text after navigation: {after[0]}年{after[1]}月")
        else:
            log("calendar current month text after navigation: 読み取れず")
    log("target month reached: 到達できず（最大移動回数に達した）")
    log("target month reached false")
    return False


# note の予約日時 UI は react-datepicker。日付セルは
#   <div class="react-datepicker__day react-datepicker__day--020 ...selected/highlighted"
#        role="option" aria-selected="true" aria-label="Choose 2026年6月20日土曜日">20</div>
# 時刻は .react-datepicker__time-list-item。これらの具体クラスで選択状態を判定する。

# 対象日セルの選択状態を返す（day は 3桁ゼロ埋め: 20→"020"）。
_REACT_DAY_STATE_JS = r"""
(arg) => {
  // NOTE_REACT_DAY_STATE
  const ddd = String(arg.ddd), dateStr = String(arg.date);
  const els = Array.from(document.querySelectorAll('.react-datepicker__day--' + ddd));
  const inMonth = els.filter(e => !(e.className || '').includes('--outside-month'));
  const pool = inMonth.length ? inMonth : els;
  let selected = false, cls = '', aria = null, label = '';
  for (const e of pool) {
    const c = (e.className || '').toString();
    cls = c; aria = e.getAttribute('aria-selected'); label = e.getAttribute('aria-label') || '';
    if (c.includes('--selected') || aria === 'true' || c.includes('--highlighted')) { selected = true; break; }
  }
  return { selected, cls, aria, label, count: els.length, inMonth: inMonth.length };
}
"""

# 時刻リストから対象時刻(item)を探し、見つかればマーク＆scrollIntoView。
_REACT_TIME_FIND_JS = r"""
(value) => {
  // NOTE_REACT_TIME_FIND
  const container = document.querySelector('.react-datepicker__time-container');
  const list = document.querySelector('.react-datepicker__time-list');
  const items = Array.from(document.querySelectorAll('.react-datepicker__time-list-item'));
  document.querySelectorAll('[data-note-pick="time"]').forEach(e => e.removeAttribute('data-note-pick'));
  const t = items.find(el => (el.textContent || '').trim() === String(value));
  let box = null;
  if (t) {
    t.setAttribute('data-note-pick', 'time');
    try { t.scrollIntoView({ block: 'center' }); } catch (e) {}
    const r = t.getBoundingClientRect();
    box = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  }
  return { containerFound: !!(container || list), count: items.length,
    first10: items.slice(0, 10).map(e => (e.textContent || '').trim()), found: !!t, box };
}
"""

# 時刻リストコンテナ自体を少しスクロールする（ページ全体ではなくリスト内）。
_REACT_TIME_SCROLL_JS = r"""
() => {
  // NOTE_REACT_TIME_SCROLL
  const l = document.querySelector('.react-datepicker__time-list');
  if (!l) return -1;
  l.scrollTop += 200;
  return l.scrollTop;
}
"""

# 対象時刻 item の class（クリック後の selected 判定用）。
_REACT_TIME_SELECTED_JS = r"""
(value) => {
  // NOTE_REACT_TIME_SELECTED
  const items = Array.from(document.querySelectorAll('.react-datepicker__time-list-item'));
  const t = items.find(el => (el.textContent || '').trim() === String(value));
  return t ? (t.className || '').toString() : '';
}
"""


def _click_marked(page, kind: str, box, log) -> str | None:
    """data-note-pick でマークした要素を direct → parent → coordinate の順でクリック。

    成功したら使った方法（"direct"/"parent"/"coordinate"）を返す。全部失敗なら None。
    """
    sel = f'[data-note-pick="{kind}"]'
    # direct
    try:
        loc = page.locator(sel).first
        if loc.count():
            loc.click(timeout=4000)
            return "direct"
    except Exception as e:  # noqa: BLE001
        log(f"{kind} direct click 失敗: {type(e).__name__}")
    # parent（最も近い clickable 親）
    try:
        parent = page.locator(f"{sel} >> xpath=..").first
        if parent.count():
            parent.click(timeout=4000)
            return "parent"
    except Exception as e:  # noqa: BLE001
        log(f"{kind} parent click 失敗: {type(e).__name__}")
    # coordinate（bounding box 中央）
    try:
        if box and len(box) == 4 and (box[2] or box[3]):
            x, y = box[0] + box[2] / 2, box[1] + box[3] / 2
            page.mouse.click(x, y)
            return "coordinate"
    except Exception as e:  # noqa: BLE001
        log(f"{kind} coordinate click 失敗: {type(e).__name__}")
    return None


# カレンダーの幾何（曜日行・月表示・タイムゾーン・コンテナの bounding box）を一括取得する JS。
# 日付セルが DOM で取れないとき、曜日行の座標から対象日のセル座標を計算するために使う。
_CALENDAR_GEOMETRY_JS = r"""
() => {
  // NOTE_CAL_GEOMETRY: 曜日行/月表示/タイムゾーン/カレンダーコンテナの座標
  const rectOf = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
    return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; };
  const all = Array.from(document.querySelectorAll('*'));
  let weekday = null;
  for (const el of all) {
    if ((el.textContent || '').replace(/\s+/g, '') === '日月火水木金土') {
      if (!weekday || (el.textContent || '').length < (weekday.textContent || '').length) weekday = el;
    }
  }
  let month = null;
  for (const el of all) {
    const t = (el.textContent || '').trim();
    if (el.children.length === 0 && (/^\d{4}年\d{1,2}月$/.test(t) || /^\d{1,2}月\s*\d{4}$/.test(t))) { month = el; break; }
  }
  let tz = null;
  for (const el of all) {
    if (el.children.length === 0 && (el.textContent || '').includes('タイムゾーン')) { tz = el; break; }
  }
  // コンテナ: 曜日行から上に辿り、月表示とタイムゾーンの両方を含む最小の祖先
  let cont = weekday, cur = weekday;
  for (let i = 0; i < 8 && cur; i++) {
    const t = cur.innerText || '';
    if ((/\d{4}年\d{1,2}月|\d{1,2}月\s*\d{4}/.test(t)) && t.includes('タイムゾーン')) { cont = cur; break; }
    cur = cur.parentElement; if (cur) cont = cur;
  }
  return { found: !!weekday, weekday: rectOf(weekday), month: rectOf(month),
    timezone: rectOf(tz), container: rectOf(cont),
    containerText: cont ? (cont.innerText || '').replace(/\s+/g, ' ').slice(0, 200) : '' };
}
"""


def _calc_calendar_cell(run_at) -> tuple[int, int, int]:
    """日曜始まりカレンダーでの (first_weekday, row, col) を返す。日曜=0..土曜=6。"""
    first_weekday = (date(run_at.year, run_at.month, 1).weekday() + 1) % 7  # Mon=0→Sun=0 換算
    index = first_weekday + run_at.day - 1
    return first_weekday, index // 7, index % 7


def _calendar_geometry(page, log) -> dict:
    """カレンダーの座標情報を取得してログする。"""
    geo = _safe_eval(page, _CALENDAR_GEOMETRY_JS, {})
    if not isinstance(geo, dict):
        geo = {}
    found = bool(geo.get("container") or geo.get("found"))
    log(f"calendar container found {str(found).lower()}")
    log(f"calendar container text snippet: {str(geo.get('containerText', ''))[:150]!r}")
    log(f"calendar container bounding box: {geo.get('container')}")
    log(f"weekday row bounding box: {geo.get('weekday')}")
    log(f"month label bounding box: {geo.get('month')}")
    log(f"timezone label bounding box: {geo.get('timezone')}")
    return geo


def _day_confirmed(page, run_at) -> bool:
    """下部確認表示に対象日付（YYYY年M月D日）が出ているか。"""
    conf = _read_schedule_confirmation(page)
    return f"{run_at.year}年{run_at.month}月{run_at.day}日" in conf


def _coordinate_click_day(page, run_at, geo, log) -> bool:
    """曜日行の座標から対象日セルの座標を計算して mouse.click する（DOM で取れない時の保険）。"""
    wd = (geo or {}).get("weekday")
    if not (isinstance(wd, (list, tuple)) and len(wd) == 4 and wd[2]):
        log("coordinate fallback: 曜日行の bounding box が取れないため断念")
        return False
    first_weekday, row, col = _calc_calendar_cell(run_at)
    log(f"target day calculation: first_weekday={first_weekday} row={row} col={col}")
    cell_w = wd[2] / 7
    cell_h = min(max(cell_w, 36), 56)            # セルはほぼ正方形と仮定
    grid_top = wd[1] + wd[3] + 12                 # 曜日行の下に日付グリッド
    x = wd[0] + cell_w * col + cell_w / 2
    y = grid_top + cell_h * row + cell_h / 2
    log(f"coordinate click x,y: {x:.0f},{y:.0f}")
    try:
        page.mouse.click(x, y)
        page.wait_for_timeout(500)
        return True
    except Exception as e:  # noqa: BLE001
        log(f"coordinate click 失敗: {type(e).__name__}")
        return False


def _wait_react_day_selected(page, run_at, log, max_wait_ms: int = 5000) -> bool:
    """react-datepicker の対象日が selected/highlighted/aria-selected になるまで待つ。"""
    ddd = f"{run_at.day:03d}"
    datestr = f"{run_at.year}年{run_at.month}月{run_at.day}日"
    log("day selected wait started")
    waited, step, last = 0, 500, {}
    while waited <= max_wait_ms:
        st = _safe_eval(page, _REACT_DAY_STATE_JS, {}, arg={"ddd": ddd, "date": datestr})
        if isinstance(st, dict):
            last = st
            if st.get("selected"):
                log("day selected wait success")
                log(f"target day class after wait: {str(st.get('cls'))!r}")
                log(f"target day aria-selected after wait: {st.get('aria')}")
                return True
        page.wait_for_timeout(step)
        waited += step
    log("day selected wait failure")
    log(f"target day class after wait: {str(last.get('cls'))!r}")
    log(f"target day aria-selected after wait: {last.get('aria')}")
    return False


def _click_calendar_day(page, run_at, log, debug=False, date_label="") -> bool:
    """指定年月に到達後、react-datepicker の対象日セルをクリックして選択する。

    日セルは `.react-datepicker__day--DDD`（DDD=3桁ゼロ埋め）。当月分（--outside-month
    でない）をクリックし、selected/highlighted/aria-selected になるまで待つ。DOM で取れ
    ない/選択できない場合は曜日行の座標から計算する fallback に進む。
    """
    ddd = f"{run_at.day:03d}"
    datestr = f"{run_at.year}年{run_at.month}月{run_at.day}日"
    _save_step(page, date_label, "06a_before_date_search", log, debug)
    geo = _calendar_geometry(page, log)

    # 当月分の対象日セルだけを選ぶ。翌月/前月のはみ出しセル（--outside-month）と
    # 無効セル（--disabled / aria-disabled）は必ず除外する。6月表示のまま末尾に並ぶ
    # 翌月 1〜4 のような outside-month セルを誤クリックしないための要。
    day_sel = (
        f'.react-datepicker__day--{ddd}'
        ':not(.react-datepicker__day--outside-month)'
        ':not(.react-datepicker__day--disabled)'
        ':not([aria-disabled="true"])'
    )
    log(f"day selector used: {day_sel}")
    log(f"react day selector used: {day_sel}")          # 後方互換ログ

    # クリック前のセル状態（クラス）と outside-month 除外の有無を記録
    before = _safe_eval(page, _REACT_DAY_STATE_JS, {}, arg={"ddd": ddd, "date": datestr})
    if not isinstance(before, dict):
        before = {}
    excluded = bool((before.get("count", 0) or 0) > (before.get("inMonth", 0) or 0))
    log(f"day class before click: {str(before.get('cls', ''))!r}")
    log(f"outside-month excluded {str(excluded).lower()}")

    method = None
    try:
        loc = page.locator(day_sel).first
        if loc.count():
            loc.click(timeout=4000)
            method = "dom"
        else:
            log("react day cell が見つからない（座標 fallback へ）")
    except Exception as e:  # noqa: BLE001
        log(f"react day click 失敗: {type(e).__name__}")
    after_click = _safe_eval(page, _REACT_DAY_STATE_JS, {}, arg={"ddd": ddd, "date": datestr})
    if isinstance(after_click, dict):
        log(f"day class after click: {str(after_click.get('cls', ''))!r}")
    _save_step(page, date_label, "06b_after_react_date_click", log, debug)

    # selected になるまで待つ（判定が早すぎる問題への対処）
    selected = _wait_react_day_selected(page, run_at, log)

    # 座標 fallback（react クリックで選択できなかった場合）
    if not selected and not _day_confirmed(page, run_at):
        if _coordinate_click_day(page, run_at, geo, log):
            method = "coordinate"
        selected = _wait_react_day_selected(page, run_at, log) or _day_confirmed(page, run_at)
    _save_step(page, date_label, "06c_after_day_selected_wait", log, debug)

    selected = bool(selected or _day_confirmed(page, run_at))
    conf = _read_schedule_confirmation(page)
    log(f"target day clicked method: {method}")
    log(f"date confirmation after click: {' '.join(conf.split())[:120]!r}")
    log(f"target day selected {str(selected).lower()}")
    return selected


def _select_time_in_list(page, run_at, log, debug=False, date_label="") -> bool:
    """日付選択後の react-datepicker 時刻リストから指定時刻を探してクリックする。

    日付クリック前の locator は使い回さず、毎回 .react-datepicker__time-list-item を
    取り直す。06:30 が範囲外なら時刻リスト内を scrollTop+=200 で最大20回スクロールする。
    """
    labels = (f"{run_at.hour:02d}:{run_at.minute:02d}", f"{run_at.hour}:{run_at.minute:02d}")
    _save_step(page, date_label, "07a_before_time_search", log, debug)
    scroll_saved = False

    for attempt in range(20):
        for label in labels:
            res = _safe_eval(page, _REACT_TIME_FIND_JS, {}, arg=label)
            if not isinstance(res, dict):
                res = {}
            if attempt == 0 and label == labels[0]:
                log(f"time list container found {str(bool(res.get('containerFound'))).lower()}")
                log(f"time list item count: {res.get('count', 0)}")
                first10 = res.get("first10") or []
                log(f"time list first 10 items: {first10}")
                log(f"time list visible range text: {' '.join(first10)!r}")
            if res.get("found"):
                log("target time found true")
                method = _click_marked(page, "time", res.get("box"), log)
                log(f"target time clicked method: {'locator' if method in ('direct', 'parent') else (method or 'none')}")
                page.wait_for_timeout(400)
                cls = _safe_eval(page, _REACT_TIME_SELECTED_JS, "", arg=label)
                log(f"target time class after click: {str(cls)!r}")
                conf = _read_schedule_confirmation(page)
                log(f"confirmation after time click: {' '.join(conf.split())[:120]!r}")
                _save_step(page, date_label, "07c_after_time_click", log, debug)
                return method is not None
        top = _safe_eval(page, _REACT_TIME_SCROLL_JS, -1)
        log(f"time list scrolled (scrollTop={top})")
        if not scroll_saved:
            _save_step(page, date_label, "07b_after_time_scroll", log, debug)
            scroll_saved = True

    log("target time found false")
    _save_step(page, date_label, "07c_after_time_click", log, debug)
    return False


def _read_schedule_confirmation(page) -> str:
    """予約日時の確認表示テキストを取得する（取れなければ空文字）。"""
    js = """
    () => {
      const sel = '[class*="reservation" i], [class*="schedule" i], [class*="publish" i]';
      const el = document.querySelector(sel);
      return (el && el.innerText) ? el.innerText : (document.body.innerText || '');
    }
    """
    try:
        return page.evaluate(js) or ""
    except Exception:  # noqa: BLE001
        return ""


def _verify_schedule_datetime(page, run_at, log) -> tuple[bool, bool, str]:
    """確認表示が指定日時かつ日本標準時かを検証する。(datetime一致, JST表記, テキスト) を返す。"""
    text = _read_schedule_confirmation(page)
    want_date = f"{run_at.year}年{run_at.month}月{run_at.day}日"
    want_times = (f"{run_at.hour:02d}:{run_at.minute:02d}", f"{run_at.hour}:{run_at.minute:02d}")
    dt_ok = (want_date in text) and any(t in text for t in want_times)
    jst_ok = ("日本標準時" in text) or ("JST" in text)
    snippet = " ".join(text.split())[:120]
    log(f"datetime confirmation text: {snippet!r}")
    log(f"timezone confirmation text: {'日本標準時' if jst_ok else '（JST 表記を検出できず）'}")
    return dt_ok, jst_ok, text


def _find_reservation_button(page):
    """画面上部の「予約投稿」ボタンを探す。見つからなければ (None, "")。

    予約日時を正しく設定すると上部ボタンが「投稿する」→「予約投稿」に変わる。
    ここでは「予約投稿」だけを対象にし、「投稿する」（即時投稿）は決して拾わない。
    """
    try:
        loc = page.get_by_role("button", name="予約投稿").first
        if loc.count() and loc.is_visible():
            return loc, 'get_by_role("button", name="予約投稿")'
    except Exception:  # noqa: BLE001
        pass
    for sel in RESERVATION_BUTTON_SELECTORS:
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return loc, sel
        except Exception:  # noqa: BLE001
            continue
    return None, ""


def _safe_url(page) -> str:
    """page.url を例外安全に取得する（取れなければ空文字）。"""
    try:
        return page.url or ""
    except Exception:  # noqa: BLE001
        return ""


def _detect_reservation_completion(page, url_before: str) -> str:
    """予約完了シグナルを 1 つ探す。見つかればシグナル名、無ければ空文字。

    判定順: ①URL 変化（公開設定画面 → 記事/管理画面へ遷移）→ ②完了メッセージ
    （下書き保存系は除外）→ ③最終ボタンが消えた（モーダルが閉じて画面遷移した）。
    """
    # ① URL 変化（editor から抜けた / 別画面へ遷移した）
    url_now = _safe_url(page)
    if url_now and url_now != url_before:
        if "editor.note.com" in url_before and "editor.note.com" not in url_now:
            return f"url_left_editor:{url_now}"
        return f"url_changed:{url_now}"

    # ② 完了メッセージ（トースト/完了画面）。下書き保存系の文言は完了とみなさない。
    text = _page_text(page)
    if not any(neg in text for neg in RESERVATION_NOT_DONE_PHRASES):
        for ph in RESERVATION_DONE_PHRASES:
            if ph in text:
                return f"message:{ph}"

    # ③ 上部「予約投稿」ボタンが消えた（モーダルが閉じ、公開設定画面から抜けた）
    btn, _used = _find_reservation_button(page)
    if btn is None:
        return "reservation_button_gone"
    return ""


def _wait_reservation_complete(page, url_before: str, log, *,
                               max_wait_ms: int = 60000, poll_ms: int = 1000):
    """予約投稿ボタン押下後、完了シグナルが出るまで最大 max_wait_ms 待つ。

    戻り値 (confirmed: bool, signal: str)。無限待機にはせず最大 60 秒で打ち切る。
    まず networkidle を試し、その後 poll_ms 間隔で完了シグナルをポーリングする。
    """
    log("waiting for reservation completion")
    log("reservation completion wait started")
    try:
        # まず networkidle を試す（Fake page 等で未対応なら握り潰す）
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            pass

        sig = _detect_reservation_completion(page, url_before)
        if sig:
            return True, sig

        polls = max(1, int(max_wait_ms // poll_ms))
        for _ in range(polls):
            try:
                page.wait_for_timeout(poll_ms)
            except Exception:  # noqa: BLE001
                pass
            sig = _detect_reservation_completion(page, url_before)
            if sig:
                return True, sig
        return False, ""
    finally:
        # 成否・例外に関わらず「待機を抜けた」ことを必ず残す（閉じる前の最終ログ）。
        log("reservation completion wait finished")


# ───────────────────────── 予約投稿のデバッグ計測 ─────────────────────────

def _safe_eval(page, js, default=None, arg=None):
    """page.evaluate を例外安全に呼ぶ。"""
    try:
        return page.evaluate(js, arg) if arg is not None else page.evaluate(js)
    except Exception:  # noqa: BLE001
        return default


def _schedule_debug_dir(date_label: str) -> Path:
    d = SCHEDULE_DEBUG_DIR / (date_label or "nodate")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_step(page, date_label: str, step_name: str, log, debug: bool) -> None:
    """--debug 時に、現在のスクショ・HTML・ページ基本情報を保存・記録する。"""
    if not debug:
        return
    d = _schedule_debug_dir(date_label)
    try:
        page.screenshot(path=str(d / f"{step_name}.png"))
    except Exception as e:  # noqa: BLE001
        log(f"debug screenshot 保存失敗 ({step_name}): {type(e).__name__}")
    try:
        (d / f"{step_name}.html").write_text(page.content(), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log(f"debug html 保存失敗 ({step_name}): {type(e).__name__}")
    # ページ基本情報（current URL / page title / visible text snippet）
    try:
        url = page.url
    except Exception:  # noqa: BLE001
        url = "(取得不可)"
    title = _safe_eval(page, "() => document.title || ''", "")
    snippet = " ".join(_page_text(page).split())[:200]
    log(f"[{step_name}] current URL: {url}")
    log(f"[{step_name}] page title: {title}")
    log(f"[{step_name}] visible text snippets: {snippet!r}")


def _log_top_buttons(page, log) -> None:
    """画面上部付近の button / [role=button] を列挙し、予約投稿/投稿する 個数も出す。"""
    js = """() => {
      const els = Array.from(document.querySelectorAll('button,[role="button"]'));
      return els.slice(0, 50).map(e => {
        const r = e.getBoundingClientRect();
        return {
          text: (e.innerText || '').trim().slice(0, 30),
          aria: e.getAttribute('aria-label') || '',
          title: e.getAttribute('title') || '',
          disabled: e.disabled === true || e.getAttribute('aria-disabled') === 'true',
          visible: !!(r.width && r.height),
          box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
          cls: (e.className || '').toString().slice(0, 40),
        };
      });
    }"""
    btns = _safe_eval(page, js, [])
    if not isinstance(btns, list):
        btns = []
    reserve_ct = sum(1 for b in btns if "予約投稿" in (b.get("text", "") + b.get("aria", "")))
    post_ct = sum(1 for b in btns if "投稿する" in (b.get("text", "") + b.get("aria", "")))
    log(f"予約投稿 button count: {reserve_ct}")
    log(f"投稿する button count: {post_ct}")
    log(f"top buttons text一覧: {[b.get('text') for b in btns][:20]}")
    for b in btns[:15]:
        log(
            f"  top button: text={b.get('text')!r} aria={b.get('aria')!r} "
            f"title={b.get('title')!r} disabled={b.get('disabled')} "
            f"visible={b.get('visible')} box={b.get('box')} cls={b.get('cls')!r}"
        )


def _log_cell_state(page, text_value: str, what: str, log) -> None:
    """日付/時刻セルの選択状態（aria-selected / class / style / bbox / 緑ハイライト）を出す。"""
    js = """(t) => {
      const els = Array.from(document.querySelectorAll('*'))
        .filter(e => (e.textContent || '').trim() === t && e.children.length === 0);
      if (!els.length) return null;
      const e = els[0]; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
      return {
        ariaSelected: e.getAttribute('aria-selected'),
        ariaDisabled: e.getAttribute('aria-disabled'),
        cls: (e.className || '').toString().slice(0, 80),
        color: cs.color, bg: cs.backgroundColor,
        box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      };
    }"""
    st = _safe_eval(page, js, None, arg=str(text_value))
    if not isinstance(st, dict):
        log(f"{what} state ({text_value}): 要素を特定できず")
        return
    bg = str(st.get("bg", ""))
    greenish = "green" in bg.lower() or _looks_greenish(bg)
    log(
        f"{what} state ({text_value}): aria-selected={st.get('ariaSelected')} "
        f"aria-disabled={st.get('ariaDisabled')} class={st.get('cls')!r} "
        f"color={st.get('color')} bg={bg} box={st.get('box')} greenish={greenish}"
    )


def _looks_greenish(rgb: str) -> bool:
    """'rgb(r, g, b)' で緑が優勢かをざっくり判定（緑ハイライトの目安）。"""
    m = re.findall(r"\d+", rgb or "")
    if len(m) < 3:
        return False
    r, g, b = int(m[0]), int(m[1]), int(m[2])
    return g > r + 20 and g > b + 20


def _log_confirmation_lines(page, run_at, log) -> None:
    """公開設定画面の visible text から、予約日時に関係しそうな行を抽出してログする。"""
    keys = (
        f"{run_at.year}年", "2026年", f"{run_at.hour:02d}:{run_at.minute:02d}",
        "タイムゾーン", "日本標準時", "予約投稿", "投稿する",
    )
    text = _page_text(page)
    # innerText は改行・スペース両方で来うるので両方で行分割する
    lines = re.split(r"[\n\r]+", text)
    if len(lines) <= 1:
        lines = text.split("  ")
    seen = set()
    for ln in lines:
        s = ln.strip()
        if s and s not in seen and any(k in s for k in keys):
            seen.add(s)
            log(f"confirmation line: {s[:120]}")


def schedule_post_to_note(
    draft_url: str,
    title: str,
    tags,
    run_at,
    *,
    headless: bool = False,
    finalize: bool = True,
    log=None,
    date_label: str = "",
    debug: bool = False,
) -> dict:
    """既存の note 下書きを開き、ハッシュタグと予約日時を設定して予約投稿する。

    即時公開はしない。予約日時の確認表示が指定日時になっていることを確認できた場合のみ
    最終ボタンを押す。finalize=False（--prepare）なら最終ボタンは押さず prepared で止める。

    返り値 dict の schedule_status:
        scheduled / schedule_uncertain / prepared / datetime_unconfirmed
        / reservation_button_missing / failed / logged_out

    schedule_uncertain は「予約投稿ボタンは押したが 60 秒以内に完了確認が取れなかった」状態。
    ボタンは押下済みのため、単純な failed ではなく uncertain として扱う（再実行＝二重操作の恐れ）。
    """
    from playwright.sync_api import sync_playwright

    if log is None:
        log = print

    with sync_playwright() as p:
        ctx = None
        page = None
        rec: dict = {"schedule_status": "failed", "step": "launch"}
        try:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(SESSION_DIR / "browser_data"),
                headless=headless,
                slow_mo=120,
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            # _drive_schedule は「予約ボタン押下 → 固定待機 → 完了待機」まで終えてから返る。
            # close は必ずこの戻り値を受け取った後（= 待機の後）に行う。
            rec = _drive_schedule(
                page, draft_url, title, tags, run_at,
                finalize=finalize, log=log, date_label=date_label, debug=debug,
            )
            try:
                _save_step(page, date_label, "before_browser_close", log, debug)
            except Exception:  # noqa: BLE001
                pass
            log("closing browser after reservation wait")
            return rec
        finally:
            # 例外時も含め、close は finally でのみ行う（待機より前に閉じないことを保証）。
            if ctx is not None:
                log("closing browser from finally")
                try:
                    if page is not None:
                        page.wait_for_timeout(800)
                    ctx.close()
                except Exception:  # noqa: BLE001
                    pass


def _drive_schedule(page, draft_url, title, tags, run_at, *, finalize=True, log=print,
                    date_label="", debug=False) -> dict:
    """与えられた page 上で公開設定→タグ→予約日時→（確認できれば）確定まで行う。

    ブラウザ起動と分離しておき、Fake page でテストできるようにしている。
    即時公開はしない。予約日時の確認表示が指定日時のときだけ最終ボタンを押す。
    debug=True なら各ステップで data/note_session/schedule_debug/<date>/ にスクショ/HTML を保存。
    """
    run_at_str = f"{run_at.year:04d}-{run_at.month:02d}-{run_at.day:02d} {run_at.hour:02d}:{run_at.minute:02d}"
    tags = list(tags)
    rec: dict = {
        "date": date_label, "title": title, "draft_url": draft_url,
        "run_at": run_at_str, "tags": tags, "tags_failed": [],
        "schedule_status": "failed", "datetime_confirmed": False,
        "reservation_button_found": False, "final_clicked": False,
        "reservation_confirmed": False, "reservation_signal": "",
        "step": "start",
    }
    if debug:
        rec["debug_dir"] = str(_schedule_debug_dir(date_label).relative_to(ROOT_DIR))
    log(f"schedule target date: {date_label}")
    log(f"note draft URL: {draft_url}")
    log(f"title: {title}")
    log(f"target date: {run_at.year}年{run_at.month}月{run_at.day}日")
    log(f"target time: {run_at.hour:02d}:{run_at.minute:02d}")
    log(f"target datetime: {run_at_str} (JST)")
    log(f"tags: {format_tags_inline(tags)}")

    try:
        page.goto(draft_url, wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(800)
        rec["step"] = "open_draft"
        _save_step(page, date_label, "01_open_draft", log, debug)
        if "login" in page.url or "signin" in page.url:
            log("schedule failure: ログイン切れ")
            rec["schedule_status"] = "logged_out"
            return rec

        # 1) 公開に進む（これは押してよい。即時公開ではない）
        rec["step"] = "click_publish"
        if not _click_first_visible(page, PROCEED_PUBLISH_SELECTORS, log, "公開に進む"):
            log("schedule failure: 「公開に進む」が見つからない")
            _dump_schedule_debug(page, date_label, log)
            return rec
        _save_step(page, date_label, "02_after_click_publish", log, debug)

        # 2) 公開設定画面が完全に読み込まれるまで待つ（遷移/ローディングがあるため必須）
        rec["step"] = "publish_settings_ready"
        if not _wait_publish_settings_ready(page, log):
            log("schedule failure: 公開設定画面が読み込まれない")
            _dump_schedule_debug(page, date_label, log)
            return rec
        _save_step(page, date_label, "03_publish_settings_ready", log, debug)

        # 3) ハッシュタグ入力（画面上部）
        rec["step"] = "tags"
        rec["tags_failed"] = _enter_hashtags(page, tags, log)
        _save_step(page, date_label, "04_after_tags", log, debug)

        # 4) 「詳細設定」最下部の予約投稿行 → 「日時の設定」ボタン → ピッカーを開く
        rec["step"] = "open_datetime_setting"
        if not _find_and_open_datetime_setting(page, log):
            log("schedule failure: 予約投稿の「日時の設定」に到達できない")
            _dump_schedule_debug(page, date_label, log)
            return rec
        _save_step(page, date_label, "05_after_click_datetime_setting", log, debug)

        # 5) カレンダー: 対象年月へ移動 → 日付クリック → 時刻リストから選択
        rec["step"] = "navigate_calendar"
        if not _navigate_calendar_to(page, run_at, log):
            log("schedule failure: 対象年月に到達できない")
            _dump_schedule_debug(page, date_label, log)
            return rec
        rec["step"] = "click_date"
        # 日付クリック（debug 保存・セル状態ログは関数内で実施）
        _click_calendar_day(page, run_at, log, debug=debug, date_label=date_label)

        # 重要: 日付選択後に時刻リストを再取得して 06:30 を探す
        rec["step"] = "click_time"
        _select_time_in_list(page, run_at, log, debug=debug, date_label=date_label)
        page.wait_for_timeout(600)

        # 6) 予約日時の確認（下部確認表示＋日本標準時）と、上部「予約投稿」ボタンの確認
        rec["step"] = "verify_datetime"
        dt_ok, jst_ok, _text = _verify_schedule_datetime(page, run_at, log)
        confirmed = bool(dt_ok and jst_ok)
        rec["datetime_confirmed"] = confirmed
        log(f"schedule datetime verified {str(confirmed).lower()}")
        if debug:
            _log_confirmation_lines(page, run_at, log)
        _save_step(page, date_label, "08_datetime_confirmation", log, debug)

        # 予約日時を正しく設定できると上部ボタンが「投稿する」→「予約投稿」に変わる。
        rec["step"] = "find_reservation_button"
        log("final reservation button expected: 予約投稿")
        if debug:
            _log_top_buttons(page, log)
        res_btn, res_used = _find_reservation_button(page)
        res_present = res_btn is not None
        rec["reservation_button_found"] = res_present
        log(f"reservation button found {str(res_present).lower()}")
        _save_step(page, date_label, "09_final_button_search", log, debug)

        # --prepare: ここまで（タグ・日時・予約投稿ボタン表示確認）で止め、絶対に押さない
        if not finalize:
            log("reservation button skipped")
            log("skipped because prepare")
            rec["step"] = "prepared"
            rec["schedule_status"] = "prepared"
            return rec

        # 安全: 予約日時が確認できなければ絶対に押さない（記事は下書きのまま）
        if not confirmed:
            log("reservation button skipped")
            log("skipped because datetime unconfirmed")
            rec["schedule_status"] = "datetime_unconfirmed"
            _dump_schedule_debug(page, date_label, log)
            return rec

        # 安全: 上部に「予約投稿」ボタンが無ければ押さない（「投稿する」は即時投稿なので不可）
        if not res_present:
            log("reservation button skipped")
            log("skipped because reservation button not found")
            rec["schedule_status"] = "reservation_button_missing"
            _dump_schedule_debug(page, date_label, log)
            return rec

        # 7) 上部「予約投稿」ボタンで予約を確定 → note 側で予約が完了するまで待つ。
        #    クリック直後に閉じると下書きのまま終わる恐れがあるため、完了確認を必須にする。
        rec["step"] = "click_reservation"
        url_before = _safe_url(page)
        log(f"url before reservation click: {url_before}")
        _save_step(page, date_label, "before_reservation_click", log, debug)
        try:
            res_btn.click(timeout=6000)
        except Exception as e:  # noqa: BLE001
            log(f"reservation button skipped (クリック失敗: {type(e).__name__})")
            rec["schedule_status"] = "reservation_button_missing"
            _dump_schedule_debug(page, date_label, log)
            _save_step(page, date_label, "after_reservation_click", log, debug)
            return rec

        rec["final_clicked"] = True
        log("final reservation button clicked")
        log(f"reservation button clicked ({res_used})")
        _save_step(page, date_label, "after_reservation_click", log, debug)
        _save_step(page, date_label, "immediately_after_reservation_click", log, debug)
        url_after = _safe_url(page)
        log(f"url after reservation click: {url_after}")
        preview = " ".join(_page_text(page).split())[:200]
        log(f"page text after reservation click preview: {preview!r}")

        # click() が load 完了前に戻ることがあるため、まず load 状態を待つ（best-effort）。
        # ただし load_state だけに依存せず、この後の固定待機を必ず通す。
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            pass

        # 押下直後に閉じる問題を構造的に潰す固定待機（完了検知の前・通常実行時のみ到達）。
        log("post-click safety wait started: 10s")
        try:
            page.wait_for_timeout(POST_CLICK_SAFETY_WAIT_MS)
        except Exception:  # noqa: BLE001
            pass
        log("post-click safety wait finished")
        _save_step(page, date_label, "after_post_click_10s_wait", log, debug)
        log(f"url after post-click safety wait: {_safe_url(page)}")

        # 完了確認（最大 60 秒）。確認できるまでページ/ブラウザを閉じない。
        confirmed, signal = _wait_reservation_complete(page, url_before, log)
        rec["reservation_confirmed"] = confirmed
        rec["reservation_signal"] = signal
        _save_step(page, date_label, "after_reservation_wait", log, debug)
        _save_step(page, date_label, "after_reservation_completion_wait", log, debug)

        if confirmed:
            rec["schedule_status"] = "scheduled"
            rec["step"] = "done"
            log(f"reservation completion signal: {signal}")
            log("reservation completion confirmed true")
            log(f"note scheduled: {date_label} run_at={run_at_str}")
            log("schedule success")
        else:
            # ボタンは押している。再実行すると二重操作になりうるので failed ではなく uncertain。
            rec["schedule_status"] = "schedule_uncertain"
            rec["step"] = "reservation_unconfirmed"
            log("reservation completion confirmed false")
            log("reservation completion wait timeout")
            log("reservation clicked but completion unconfirmed")
            log("possible note-side pending state")
            _dump_schedule_debug(page, date_label, log)
        return rec

    except Exception as e:  # noqa: BLE001
        log(f"schedule failure: {type(e).__name__}: {e}")
        rec["error"] = str(e)
        try:
            _dump_schedule_debug(page, date_label, log)
            _save_step(page, date_label, "99_exception", log, debug)
        except Exception:  # noqa: BLE001
            pass
        return rec


def format_tags_inline(tags) -> str:
    """ログ表示用に `#a #b` を組み立てる（秘密情報は含まない）。"""
    return " ".join(f"#{str(t).lstrip('#')}" for t in tags)


def main() -> None:
    config = get_config()
    dates = collect_dates()
    headless = os.getenv("HEADLESS") == "1"

    # 対象ファイルを先に読み込み・検証
    jobs = []
    for d in dates:
        path = config["output_dir"] / f"{d}.md"
        if not path.exists():
            print(f"⚠ {d}: ファイルなし、スキップ ({path})")
            continue
        title, body = parse_markdown(path.read_text(encoding="utf-8"))
        if not title or not body:
            print(f"⚠ {d}: タイトル/本文が空、スキップ")
            continue
        job = {"date": d, "title": title, "body": body, "path": str(path)}
        img = IMAGES_DIR / f"{d}.png"
        if img.exists():
            job["image_path"] = str(img)
            print(f"  ・{d}: 見出し画像あり（{img.relative_to(ROOT_DIR)}）も登録します")
        jobs.append(job)

    print(f"対象 {len(jobs)} 件を note 下書きに保存します（公開しません）")

    results = save_jobs_to_note(jobs, headless=headless)

    # サマリ
    print("\n==== note 下書き保存 結果 ====")
    ok = 0
    for r in results:
        mark = "✓" if r["note_status"] in ("saved", "saved_unverified") else "✗"
        if r["note_status"] in ("saved", "saved_unverified"):
            ok += 1
        img = r.get("image_status", "no_image")
        img_note = "" if img == "no_image" else f" / image:{img}"
        print(f"  {mark} {r['date']} [{r['note_status']}{img_note}] {r['title']}")
    print(f"  保存成功 {ok}/{len(results)}")

    out = SESSION_DIR / f"publish_result_{date.today().isoformat()}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  結果JSON: {out}")


if __name__ == "__main__":
    main()
