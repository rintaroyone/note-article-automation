# Note Fiction Bot

noteに毎日1本、短編小説の下書きを自動生成するBot。

## 仕組み

```
テーマ候補生成 → テーマ選択 → 執筆 → 推敲 → 保存 → 見出し画像プロンプト → 見出し画像生成 → note下書き保存
```

1. **テーマ候補** — 日常ベースのテーマを5つ提案（過去履歴と重複回避）
2. **テーマ選択** — 1つ選ぶ（`--auto`で自動選択可）
3. **執筆** — 1000〜1500字の1話完結短編 + タイトル候補を生成
4. **推敲** — 文体調整、禁止表現の除去、文字数チェック
5. **保存** — `output/YYYY-MM-DD.md` に出力、履歴を記録
6. **見出し画像プロンプト** — 本文から画像生成用プロンプトを作り `data/image_prompts/YYYY-MM-DD.json` に保存
7. **見出し画像生成** — OpenAI `gpt-image-1` で横長PNGを生成し `output/images/YYYY-MM-DD.png` に保存（`OPENAI_API_KEY` 未設定時はスキップ）
8. **note下書き保存** — Playwrightでnoteの新規記事画面に入力（任意）

公開は自動化しない。最終確認後に手動で行う。

## セットアップ

```bash
# 依存パッケージをインストール
pip install -r requirements.txt

# note 下書き保存を使う場合のみ
playwright install chromium

# 環境変数を設定
cp .env.example .env
# .env を編集して ANTHROPIC_API_KEY を設定
# 見出し画像も生成する場合は OPENAI_API_KEY も設定
```

### 見出し画像について

- プロンプト生成は Claude、画像生成は OpenAI `gpt-image-1` を使用
- 共通スタイルは `prompts/image_prompt.md` の「必ず反映する標準テイスト」で定義（`/note image` と `/note full` の画像プロンプトステップが共有）。**明るく温かい・写実とイラストの中間・やわらかな自然光・暗すぎない・人物の顔は大きく描かない・文字/ロゴなし**の方向性。雨の室内・夜の台所・窓辺に偏らせず、商店街/食卓/帰り道/喫茶店/公園など明るく親しみやすいモチーフを散らす
- `OPENAI_API_KEY` 未設定時はプロンプトJSONだけが保存され、画像ステップはスキップ
- 画像サイズは `.env` の `IMAGE_SIZE`（既定 `1536x1024`）
- 画像を使わない日は `--no-image` で丸ごとスキップできる
- 画像プロバイダを差し替える場合は `src/header_image.py` の `generate_header_image()` を書き換える

## 使い方

### 毎朝の一括実行（推奨）

```bash
# 対話モード（テーマ・タイトルを自分で選ぶ）
python scripts/run_daily.py

# 全自動モード
python scripts/run_daily.py --auto

# 全自動 + note 下書き保存
python scripts/run_daily.py --auto --publish

# 全自動 + note 確認のみ（ブラウザ起動なし）
python scripts/run_daily.py --auto --publish --dry-run
```

### 個別ステップの実行

各スクリプトを単独で実行することもできます。

```bash
# テーマ候補だけ生成
python scripts/generate_theme_candidates.py

# テーマ選択
python scripts/pick_theme.py --auto          # 自動で1番目
python scripts/pick_theme.py --index 3       # 3番目を選択

# 小説生成
python scripts/generate_story.py
python scripts/generate_story.py --theme "テーマ文字列"

# 推敲
python scripts/revise_story.py
python scripts/revise_story.py --file data/drafts/2026-04-05_draft.md

# 最終保存
python scripts/save_draft.py

# note 下書き保存
python scripts/publish_to_note.py
python scripts/publish_to_note.py --dry-run

# 見出し画像プロンプトだけ生成（→ data/image_prompts/YYYY-MM-DD.json）
python scripts/generate_header_prompt.py output/2026-04-15.md

# 見出し画像を生成（プロンプトJSONから）
python scripts/generate_header_image.py data/image_prompts/2026-04-15.json

# mdから一気に画像まで（プロンプトも同時に作る）
python scripts/generate_header_image.py output/2026-04-15.md
```

### 画像ステップをスキップ

```bash
python scripts/run_daily.py --auto --no-image
```

### 旧エントリーポイント

```bash
python generate.py          # 対話モード（rich UI）
python generate.py --auto   # 自動モード
```

## 毎朝の想定フロー

1. `python scripts/run_daily.py --auto` を実行
2. `output/YYYY-MM-DD.md` を確認
3. 問題なければ `python scripts/publish_to_note.py` で note に下書き保存
4. note の下書き一覧 (https://note.com/notes) で内容を確認
5. 手動で公開

cron で自動化する場合:
```bash
# 毎朝7時に自動生成（下書き保存なし）
0 7 * * * cd /path/to/Note\ Article && python scripts/run_daily.py --auto
```

## note 下書きの確認

- note の下書き一覧: https://note.com/notes
- 初回実行時はブラウザでnoteにログインが必要
- セッション情報は `data/note_session/` に保存される
- UI変更でセレクタが合わない場合は `publish_to_note.py` のコメントを参考に修正

### まとめて下書き保存（複数日分）— `publish_drafts_to_note.py`

`output/<date>.md` を複数日分まとめて note 下書きに保存する、検証付きのスクリプト。
タイトル照合と下書きURL取得まで行い、結果を `data/note_session/publish_result_<today>.json` に残す。

```bash
# 日付範囲で
python scripts/publish_drafts_to_note.py --start-date 2026-06-19 --count 14
# 個別指定で
python scripts/publish_drafts_to_note.py --dates 2026-06-19,2026-06-20
```

- **公開はしない**（「下書き保存」ボタンのみ。「公開に進む」は押さない）
- note のエディタは **2026年に `editor.note.com` へ移行**。本スクリプトと `publish_to_note.py` / `run_batch.py` は新URL・新セレクタ（タイトル `textarea[placeholder="記事タイトル"]` / 本文 `.ProseMirror[contenteditable]` / 保存 `button:has-text("下書き保存")`）に更新済み
- **headless では note エディタがハイドレートせず空になる**。必ず headed（実ブラウザ表示）で実行する（既定で headed）
- 事前に `data/note_session/browser_data` に note ログイン済みセッションが必要

## Slack から操作する（司令塔）

Slack のスラッシュコマンド `/note` から、記事の計画・生成・note下書き保存・状況確認を行えます。
重い処理（小説生成・ブラウザ操作）はバックグラウンドで実行し、結果を Slack に返信します。

### コマンド一覧

```
/note full YYYY-MM-DD     draft→image→generate-image→save→schedule を一括実行（既定 06:30 JST 予約・別名 /note autopilot）
/note plan 14days        今日以降14日分のテーマ計画を生成 → data/plans/YYYY-MM-DD_14days.json（各日に category / motif / tone / avoid を付与し連続重複を回避。既存があれば上書きせず、再生成は --force）
/note plan YYYY-MM-DD 14days --force  開始日を指定してテーマ計画を再生成（既存プランを上書き）
/note draft YYYY-MM-DD    指定日の本文を生成（1000〜1500字・【短編小説】付与）→ drafts/YYYY-MM-DD.md
/note save YYYY-MM-DD     drafts/YYYY-MM-DD.md を note に下書き保存（公開はしない / output/images/YYYY-MM-DD.png があれば見出し画像も登録）
/note schedule YYYY-MM-DD 06:30  既存の note 下書きにハッシュタグを付け、指定日時で予約投稿（時刻省略時は 06:30 JST・即時公開しない）
/note image YYYY-MM-DD    drafts/YYYY-MM-DD.md から見出し画像用の画像生成プロンプトを作成 → output/image_prompts/YYYY-MM-DD.txt（画像生成・note保存はしない）
/note generate-image YYYY-MM-DD  output/image_prompts/YYYY-MM-DD.txt から実画像を生成 → output/images/YYYY-MM-DD.png（横長・1枚・note保存はしない / 既存画像は --force で上書き）
/note status             各日付の記事ステータス（planned / drafted / image_prompt_ready / image_ready / saved_to_note / scheduled_to_note / error）を一覧表示
```

- 実行できるのは上記コマンドのみ（**ホワイトリスト**。`/note` 以外のコマンドや未知のサブコマンドは拒否）
- **削除系操作はなし**。note への**公開はせず下書き保存まで**
- API キーや cookie などの**秘密情報は Slack に出さない**（エラー詳細は `logs/slack_bot.log` にのみ記録）
- note 保存は既存の `scripts/publish_drafts_to_note.py`（`data/note_session/` のログイン済みセッションを利用）を再利用
- `/note save YYYY-MM-DD` は、本文・タイトルの下書き保存に加えて、**`output/images/YYYY-MM-DD.png` が存在する場合はその画像を見出し画像としてアップロード**する（画像が無ければ従来どおり本文のみ保存）。画像アップロードに失敗しても本文保存が成功していれば「本文は保存済み・見出し画像は失敗」と返し、詳細は `logs/slack_bot.log` に記録する。`--dry-run` では画像アップロードは行わず `image: found / missing` を表示するだけ
- `/note schedule YYYY-MM-DD [HH:MM]` は、**`/note save` で保存済みの note 下書き**を開いて、ハッシュタグを付け、指定日時（時刻省略時は **朝 6:30 / 日本標準時**）で**予約投稿**する。即時公開はしない。
  - 必須タグ `#短編小説 #小説 #創作 #ショートストーリー #朝に読む小説` を必ず付け、さらに本文内容から `#雨の日` `#商店街` などの追加タグを1〜2個自動生成する（タグ生成は `src/hashtags.py`）。
  - 予約日時の確認表示が指定日時（かつ日本標準時）になっていることを確認できた場合のみ最終ボタンを押す。確認できないときは投稿せず「記事は下書きのまま」と返す。
  - **最終「予約投稿」ボタンを押した後は、note 側で予約が完了するまで（最大 60 秒）待ってからページ／ブラウザを閉じる**。押下直後に閉じると予約が確定せず下書きのまま残る恐れがあるため。完了は複数候補で判定する（URL 遷移／「予約投稿しました」等の完了メッセージ／editor からの離脱／最終ボタンの消失）。`networkidle` を先に試し、その後ポーリングで完了シグナルを確認する。
  - 完了確認が取れたら `scheduled`（success）。**ボタンは押したが 60 秒以内に完了確認が取れない場合は `schedule_uncertain`** として `⚠️ 予約投稿ボタンは押しましたが、完了確認が取れませんでした。note上で状態を確認してください — YYYY-MM-DD` を返す。これは**再実行すると二重操作になりうるため、単純な失敗（failed）ではなく uncertain 扱い**にする（まず note 側の状態を確認すること）。
  - **月をまたぐ予約（例: 6月に翌7月分を予約）**: カレンダー（react-datepicker）はヘッダの年月（`.react-datepicker__current-month`）にスコープして読み、対象年月に一致するまで「次の月／前の月」ボタン（`.react-datepicker__navigation--next/--previous`）で移動してから日付を選ぶ。移動が完了するまで日付クリックには進まない。日付セルは当月分のみを対象にし、はみ出し（`--outside-month`）・無効（`--disabled` / `[aria-disabled="true"]`）セルは除外する（6月表示の末尾に並ぶ翌月 1〜4 を誤クリックしない）。
  - `--dry-run` … note にアクセスせず、対象 URL・タイトル・設定予定タグ・予約日時だけ確認する。
  - `--prepare` … タグと予約日時まで入力して最終ボタンは押さずに止める（内容を手動確認したいとき用）。
  - `--debug` … 予約フローの各ステップで `data/note_session/schedule_debug/YYYY-MM-DD/` にスクショ・HTML を保存し、URL/ページタイトル/上部ボタン一覧/日付・時刻セルの状態/確認表示などを `logs/slack_bot.log` に詳細出力する。予約投稿ボタン押下まわりは `before_reservation_click` / `after_reservation_click` / `after_reservation_wait` のスクショを保存する。Slack には失敗ステップ・`datetime_verified`・`reservation_button_found`・`final_clicked`・`reservation_confirmed`・`reservation_signal` を返す。UI 不一致の原因調査用。安全のためまず `--prepare --debug` を推奨（最終ボタンは押さない）。
  - 予約には note 下書き URL が必要。`/note save` 成功時に `data/article_status.json` の `draft_url` に記録されたものを使う。失敗時の詳細は `logs/slack_bot.log` と `data/note_session/schedule_failed_YYYY-MM-DD.png|.html`。
- `/note full YYYY-MM-DD [HH:MM]`（別名 `/note autopilot`）は、**plan → draft → image（プロンプト）→ generate-image → save → schedule** を順に実行する統合コマンド。指定日のテーマ計画を（無ければ）自動生成し、短編を生成し、見出し画像を作り、note 下書きに本文＋見出し画像を保存し、タグを付けて翌朝（既定 **06:30 JST**）に予約投稿するところまで一気通貫で行う。
  - 事前に `/note plan` を実行していなくても動く。対象日の plan が無ければ `/note plan` の下層関数を直接呼んで**その日の plan を自動生成**してから draft に進む（既存 plan は再利用し、上書きしない）。範囲実行では先に不足日の plan だけまとめて補完する。`--force-plan` を付けると、既存 plan があっても対象日の plan を再生成する（`--force` は成果物のみ再生成し plan は再利用するので、両者は独立）。
  - 各ステップが成功したときだけ次へ進み、途中で失敗したらそこで停止して「どのステップで失敗したか」を返す（以降は `skipped`）。plan 自動生成に失敗した場合は `failed at plan` を返し `/note plan 14days` を案内する。
  - 既存成果物（`drafts/YYYY-MM-DD.md` / `output/image_prompts/YYYY-MM-DD.txt` / `output/images/YYYY-MM-DD.png` / 台帳の `draft_url`）は**再利用**し、`--force` のときだけ再生成・再保存する。
  - 見出し画像があるのにアップロードに失敗した場合は、本文が保存済みでも**予約には進まない**（安全側）。
  - **範囲実行**（最大 **14 本/回**）にも対応:
    - `/note full 2026-06-21 14days` … 開始日含め14日分（2026-06-21〜2026-07-04）
    - `/note full 2026-06-21 2weeks` … 7×N 日分（14日）
    - `/note full 2026-06-21 to 2026-07-04` … 開始日・終了日を含む範囲
    - `/note full 2026-06-21 14days 07:00` … 各日 07:00 JST に予約
    - 範囲は**日付順に逐次実行**（並列はしない＝note UI 衝突・レート制限回避）。ある日が失敗しても既定では次の日へ進み、最終サマリーで成功/失敗・失敗ステップ・予約済み URL を一覧表示する。15 本以上はエラー。
  - `--dry-run` … API・note アクセスをせず、対象日付一覧・本数・予約時刻・各日の既存成果物（draft/image/note URL/schedule）を表示。
  - `--prepare` … draft〜save までは実行し、schedule は公開設定画面でタグ・日時入力まで（最終「予約投稿」は押さない）。**範囲実行では `--prepare` は未対応**（単日のみ）。
  - `--force` … 既存の draft/プロンプト/画像があっても再生成し、note も再保存（新規下書きを作成）。plan は再利用する（plan も作り直したいときは `--force-plan`）。
  - `--force-plan` … 対象日の plan を（既存があっても）再生成する。テーマ計画だけ作り直したいときに使う。
  - `--stop-on-error` … 範囲実行で最初の失敗が出た時点で全体を停止する。
  - 重い処理のため、Slack には即時 ack（`🚀 … 開始しました`）を返し、完了後に `response_url` 経由で最終結果（タイトル・note URL・予約日時・タグ・各ステップの ✅/❌）を返す。

### Slack App の設定手順

1. <https://api.slack.com/apps> →「Create New App」→「From scratch」でアプリを作成
2. **Slash Commands** → 「Create New Command」
   - Command: `/note`
   - Request URL: `https://<公開URL>/slack/commands`（後述の ngrok URL）
   - Short Description: `Note Article 司令塔`
   - Usage Hint: `full YYYY-MM-DD | plan 14days | draft YYYY-MM-DD | save YYYY-MM-DD | schedule YYYY-MM-DD 06:30 | status`
3. **OAuth & Permissions** → Bot Token Scopes に `commands` を追加 → ワークスペースにインストール
   - 発行された **Bot User OAuth Token (`xoxb-...`)** を `.env` の `SLACK_BOT_TOKEN` に設定
4. **Basic Information** → App Credentials の **Signing Secret** を `.env` の `SLACK_SIGNING_SECRET` に設定

```bash
cp .env.example .env
# .env に SLACK_SIGNING_SECRET / SLACK_BOT_TOKEN / ANTHROPIC_API_KEY を設定
```

### ローカル起動

```bash
# 依存（初回のみ）
pip install -r requirements.txt

# ボット起動（既定ポート 3000）
python scripts/run_slack_bot.py
# 動作確認: curl http://localhost:3000/health  → {"ok": true}
```

### ngrok で Slack に公開してテスト

```bash
# 別ターミナルで（ボットは起動したまま）
ngrok http 3000
# 払い出された https URL をコピーし、
#   <https URL>/slack/commands
# を Slack App の Slash Command の Request URL に設定する
```

設定後、Slack のチャンネルで `/note status` などを実行すると、まず「受け付けました」と即時応答が返り、
処理が終わると結果（タイトル・本文冒頭・保存パスなど）が返信されます。

> 注意: note エディタは **headed（実ブラウザ表示）でのみ動作**するため、`/note save` を使う端末は
> GUI のある環境（手元の Mac 等）で起動してください。`data/note_session/` にログイン済みセッションが必要です。

## Claude Code で使う

slash command が `.claude/commands/` に入っています:

```
/generate-fiction    — 小説を1本生成
/pick-theme          — テーマ候補だけ生成
/edit-fiction <file>  — 既存ファイルを校正
```

## 設定

`.env` で調整できます:

| 変数 | デフォルト | 説明 |
|------|-----------|------|
| `ANTHROPIC_API_KEY` | (必須) | Anthropic APIキー |
| `MODEL` | `claude-sonnet-4-6` | 使用モデル |
| `FICTION_MIN_CHARS` | `1000` | 最小文字数 |
| `FICTION_MAX_CHARS` | `1500` | 最大文字数 |
| `THEME_COUNT` | `5` | テーマ候補数 |
| `TITLE_COUNT` | `3` | タイトル候補数 |
| `WORDPLAY_PROB` | `0.2` | 1本生成（`run_daily.py` / `generate.py`）で「言葉のあや」を忍ばせる確率。`0` で無効、`1` で必ず有効 |
| `OUTPUT_DIR` | `output` | 出力先ディレクトリ |
| `NEWSAPI_KEY` | (任意) | NewsAPI のキー。時事ネタ取得に使う。未設定なら時事ネタ機能はスキップ |
| `NEWSAPI_COUNTRY` | `jp` | NewsAPI top-headlines の country |

## 時事ネタ（NewsAPI 連携）

短編に「最近ニュースになったこと」を種として混ぜるための連携機能。生成本体には影響しないので、未セットアップでも従来通り動く。

### セットアップ

1. https://newsapi.org/ で無料登録し API キーを取得
2. `.env` に `NEWSAPI_KEY=...` を追加（必要なら `NEWSAPI_COUNTRY=jp` も上書き）
3. `python scripts/fetch_news_topics.py` を実行して `data/story_materials/current_topics.json` を更新

### 取得 → 分類 → 保存

```bash
python scripts/fetch_news_topics.py                # 取得 + LLM 分類 + 保存
python scripts/fetch_news_topics.py --keep 25      # 上限件数（既定20）
python scripts/fetch_news_topics.py --country jp   # 取得国を上書き
```

取得時に以下を行う:
- NewsAPI top-headlines を `business / entertainment / technology / sports / health` から取得（`politics / general` は除外）
- **高リスクキーワード**（戦争・災害・死傷者・政治対立など）を含む見出しを除外
- 残った記事を Claude に投げ、各見出しに `usage_mode` と `fiction_hint` を付ける
- `data/story_materials/current_topics.json` に保存

### usage_mode

LLM が各見出しを以下のどれかに分類する:

| usage_mode | 用途 |
|------------|------|
| `main` | 主題として1編まるごと使える（軽めのエンタメ・企業ニュース等） |
| `background` | 舞台や設定の背景として置ける（季節イベント、街の風景など） |
| `conversation` | 登場人物が会話で話題に出すと自然なトピック |
| `gag` | クスッと笑える素材として使えるシュールな話題 |
| `skip` | 重い話題・専門的すぎる・物語性が湧かない → 保存しない |

### バッチ生成への組み込み

`scripts/run_batch.py` を実行すると、`current_topics.json` に使えるトピックが2件以上あれば自動で **2本** `current_topic` スロットを差し込む（既定）。1件しかなければ1本、無ければスキップ。

- 配分例（n=7, 既定 / トピック2件以上あり）: concrete=2 / quiet=2 / playful=1 / **current_topic=2** / varied=0
- 配分例（n=7, トピック1件のみ）: concrete=2 / quiet=2 / playful=1 / **current_topic=1** / varied=1
- 配分例（n=7, トピックなし）: concrete=2 / quiet=2 / playful=1 / varied=2
- current_topic スロットは **varied から差し引いて確保**する。quiet/concrete/playful の数は変わらない
- 2本になるときは隣接配置を避けて、n_total 空間で等間隔に散らす
- スロットの tone は usage_mode から自動決定:
  - `main` → `cheerful_daily`
  - `background` → `quiet_daily`
  - `conversation` → `dialogue_focused`
  - `gag` → `gag_light`
- バッチ内でトピックが重複しないよう、選択時に `id` で deduplication
- **時事ネタはニュース解説にせず、人間関係・会話・記憶・空気感のきっかけとして使う**（プロンプトレベルで強調）

CLI で本数を上書きできる:

```bash
python scripts/run_batch.py --current-topic-count 0    # 時事ネタを使わない
python scripts/run_batch.py --current-topic-count 1    # 時事ネタを1本に戻す
python scripts/run_batch.py --current-topic-count 2    # 既定どおり 2本（最大2）
```

### theme-picker への伝え方

`current_topic` が割り当てられたスロットでは、theme-picker のプロンプトに以下が追加される:

- ニュース見出し / 概要 / fiction_hint
- usage_mode に応じた『使い方』指示（主題に置く / 背景に置く / 会話で触れる / ギャグ素材）
- **「ニュース解説にせず、人間関係・会話・記憶・空気感のきっかけとして使う」** ことを強調

採用されたテーマには `current_topic_id` が紐付けられて保存される。

### X API などを将来追加するとき

`src/news_topics.py` の `_newsapi_top_headlines()` と同じ形で別 provider 関数を足し、`fetch_topics()` から呼び出すだけでよい。返り値の形（title/description/source/url/published_at/category/provider）を揃えれば、その先のフィルタ・分類・保存はそのまま使える。

## ディレクトリ構成

```
├── generate.py                      # 旧エントリーポイント（rich UI版）
├── scripts/
│   ├── run_daily.py                 # 毎朝の一括実行
│   ├── run_batch.py                 # 7本まとめて生成 + note 下書き保存
│   ├── generate_theme_candidates.py # テーマ候補生成
│   ├── pick_theme.py                # テーマ選択
│   ├── generate_story.py            # 小説生成
│   ├── revise_story.py              # 推敲
│   ├── save_draft.py                # 最終保存 + 履歴記録
│   ├── publish_to_note.py           # note 下書き保存
│   ├── publish_drafts_to_note.py    # note 下書き保存（save_jobs_to_note / 見出し画像 upload_header_image / 予約投稿 schedule_post_to_note）
│   ├── fetch_news_topics.py         # NewsAPI から時事ネタ取得 + 分類 + 保存
│   ├── run_slack_bot.py             # Slack ボット（FastAPI）をローカル起動
│   └── setup_wake_schedule.sh       # pmset wake スケジュール設定
├── src/
│   ├── config.py                    # 設定・プロンプト読み込み
│   ├── article_planner.py           # N日分のテーマ計画を生成・保存（/note plan）
│   ├── slack_commands.py            # /note の実処理（full/plan/draft/save/schedule/image/status・run_full_pipeline・redact）
│   ├── hashtags.py                  # 予約投稿タグの組み立て（必須タグ＋内容由来の追加タグ）
│   ├── slack_bot.py                 # Slack 受信用 FastAPI アプリ（署名検証・即時ack・遅延応答）
│   ├── story_materials.py           # 素材辞書ローダー + 偏り回避ヘルパー
│   ├── theme_picker.py              # テーマ候補生成 + 履歴管理（メタ付き）
│   ├── fiction_writer.py            # 小説執筆（メタ情報を視点・語彙の指針に）
│   ├── title_generator.py           # タイトル候補生成
│   ├── fiction_editor.py            # 校正
│   ├── checker.py                   # 禁止表現・文字数チェック
│   ├── news_topics.py               # NewsAPI 連携: 取得・フィルタ・分類・保存・スロット用ピックアップ
│   └── cli.py                       # 旧パイプライン制御
├── prompts/                         # プロンプト定義
│   ├── theme_picker.md
│   ├── fiction_writer.md
│   ├── title_generator.md
│   ├── article_planner.md
│   └── fiction_editor.md
├── data/
│   ├── theme_history.json           # テーマ使用履歴（直近30件、メタ情報付き）
│   ├── seasonal_motifs.json         # 月ごとのモチーフ・五感ヒント
│   ├── story_materials/             # テーマ生成用の素材辞書（後述）
│   │   ├── theme_types.json
│   │   ├── tones.json
│   │   ├── concrete_themes.json
│   │   ├── characters.json
│   │   ├── settings.json
│   │   ├── seasonal_events.json
│   │   ├── emotion_shifts.json
│   │   ├── turn_patterns.json
│   │   ├── motifs.json
│   │   └── current_topics.json      # NewsAPI から取得した時事ネタ（usage_mode 付き）
│   ├── drafts/                      # 初稿・推敲済み原稿（旧パイプライン）
│   ├── plans/                       # /note plan の出力（YYYY-MM-DD_Ndays.json）
│   ├── article_status.json          # /note status 用のステータス台帳
│   ├── themes/                      # 日別テーマ候補
│   ├── history/                     # 日別実行履歴
│   └── note_session/                # note ログインセッション
├── drafts/                          # /note draft の出力（YYYY-MM-DD.md）
├── output/                          # 最終出力
├── .claude/
│   ├── CLAUDE.md                    # プロジェクト共通ルール
│   ├── commands/                    # Claude Code slash commands
│   └── skills/                      # プロジェクト専用 skill
│       ├── fiction-writer/
│       ├── theme-picker/
│       └── fiction-editor/
├── logs/                            # 実行ログ
├── run_note_daily.sh                # launchd 用実行スクリプト
├── com.milintailang.note-fiction-bot.plist  # launchd plist
├── .env.example
├── .gitignore
└── requirements.txt
```

## テーマ生成の仕組み（2026-04-30 更新）

テーマは単なる『お題』ではなく、以下の9スロットの組み合わせとして設計される。

- **theme_type** — 物語の方向性（concrete_topic / small_observation / relationship_quiet / transition_moment / stranger_encounter / object_centered / generation_gap）
- **tone** — 物語の温度・ジャンル感（quiet_daily / cheerful_daily / romance / serious / suspenseful / slightly_strange / dialogue_focused / gag_light / ensemble / mystery_light）。theme_typeとは独立軸
- **具体テーマ** — `concrete_topic` のときに使う題材（『きのこの山 vs たけのこの里』『目玉焼きに何をかけるか』『句点メッセージは怖いか』『Slackの👍と❤️』など）
- **登場人物属性（character）** — 小学生・中高生・大学生・若手社会人・中堅・保護者・教師・接客業・フリーランス・高齢者
- **舞台（setting）** — 教室・職員室・家庭の食卓・商店街・フードコート・公園・病院待合・コインランドリー など。category（school/home/town/public/work/ceremony/leisure）で分散
- **季節・行事** — 月ごとの年中行事を、感情や出来事に効く形で使う
- **感情の揺れ** — 物語の核となる小さな心の動き
- **転換パターン** — 視点や事実の小さな反転
- **モチーフ** — 手触りを与える具体物

各スロットの素材は `data/story_materials/*.json` に置かれ、`src/story_materials.py` が当日のパレットとしてランダム抽出してプロンプトに渡す。

### 偏り回避

`data/theme_history.json` はテーマ文だけでなく `theme_type / character / setting / season_motif` のメタ情報込みで保存される。
直近7件のうち2回以上出ているメタ値は『今回避ける』リストとしてプロンプトに渡され、

- 同じテーマtypeが3日連続しない
- 同じ登場人物属性（特に社会人系）が3日連続しない
- 同じ舞台（特に駅・電車・会社オフィス）が3日連続しない
- 同じ季節モチーフを多用しない

を実現する。1セットの候補内でも、社会人通勤系は最大1件・社会人以外は3件以上・concrete_topic は1〜2件、というバランス制約がプロンプトに入っている。

### 現実テーマの扱い

`concrete_topic` を選んだ日の作品では、題材を論じない（うんちく・正解・教訓を書かない）。
題材は『人物の関係や生活を映す鏡』として使い、商品名・絵文字・言い方などの具体性は残す。
fiction-editor も題材の解釈・解説が地の文として残っていれば削る方向で校正する。

### バッチ生成時のトーン配分（2026-05-07 更新）

`scripts/run_batch.py` で7本まとめて作るときは、コード側がスロットを事前割当して **theme_type と tone の両方** を制御する。これは「全部似た静かな日常短編」になるのを構造的に防ぐための仕組み。

#### 7本のデフォルト配分

| カテゴリ | 既定本数 | 内容 |
|----------|----------|------|
| **concrete** | 2本 | `theme_type=concrete_topic`、tone は varied プールから（恋愛/元気/シリアス/ハラハラ/少し不思議/会話劇）。具体テーマを論じず関係や生活に落とす |
| **quiet** | 2本 | `tone=quiet_daily`（静かな日常）。これまでの基本トーン。**quiet 同士は隣接させない**（n_total 空間で等間隔配置） |
| **playful** | 1本 | tone は playful プール（`gag_light` / `ensemble` / `mystery_light`）からランダム |
| **current_topic** | 0〜2本（既定2本） | NewsAPI 時事ネタ。`current_topics.json` にトピックが2件以上あれば自動で2本、1件なら1本入る。tone は usage_mode から決まる。**7本中 2本は時事ネタで鮮度を上げる方針** |
| **varied** | 残り | tone は varied プールからランダム。current_topic が入った分だけ減る |

#### 隣接スロットの重複回避

各 tone には `warmth`（温度感: `cool` / `neutral` / `warm`）が付いている（`data/story_materials/tones.json`）。スロット割当後に2パスで重複を解消する:

1. **同 tone 連続**を解消（`romance` → `romance` のような明らかな重複を別 tone に振り直す）
2. **同 warmth 連続**を解消（`serious`(cool) → `slightly_strange`(cool) のような『似た温度感の連続』を別 warmth に振り直す）

quiet スロットは温度感的に cool 固定なので Pass 2 では動かさない。代わりに quiet 同士の隣接を `_pick_distributed` 段階で防ぐ（n_total を渡して元の並びの中で等間隔にする）。

#### warmth の対応表

| warmth | tones |
|--------|-------|
| **cool** | `quiet_daily` / `serious` / `slightly_strange` / `mystery_light` |
| **neutral** | `suspenseful` / `dialogue_focused` / `ensemble` |
| **warm** | `cheerful_daily` / `romance` / `gag_light` |

これにより:
- 全部静かな日常にならない（quiet は最大2本、かつ隣接しない）
- 議論になりやすい具体テーマが必ず2本入る（連続しない）
- ギャグ・群像劇・ちょいミステリのいずれかが必ず1本入る
- **時事ネタが既定で 2本入って全体の鮮度が上がる**（連続しない位置に分散配置）
- 残りは元気・恋愛・シリアス・ハラハラ・少し不思議・会話劇から幅広く混ざる
- 隣接スロットで「似た温度感」が続かない（cool→cool, warm→warm の連続を回避）

#### CLI フラグ

```bash
# 既定（concrete=2 / quiet=2 / playful=1 / varied=2）
python scripts/run_batch.py --start-date 2026-05-08 --count 7

# 静かな日常を1本に減らす
python scripts/run_batch.py --count 7 --quiet-count 1

# ギャグ系を入れない
python scripts/run_batch.py --count 7 --playful-count 0

# 具体テーマを1本に
python scripts/run_batch.py --count 7 --concrete-count 1

# 全部 varied（静かな日常も具体テーマもギャグも入れない）
python scripts/run_batch.py --count 7 --concrete-count 0 --quiet-count 0 --playful-count 0

# 「言葉のあや」を入れる本数を変える（既定: 7本中2本、3〜5本で1本、2本以下は0本）
python scripts/run_batch.py --count 7 --wordplay-count 1
python scripts/run_batch.py --count 7 --wordplay-count 0   # 言葉遊びを一切入れない
```

#### theme-picker への伝え方

各スロットで `prefer_theme_type` / `avoid_theme_type` / `prefer_tone` を theme-picker に渡し、プロンプトレベルで「候補1番目をこの type/tone で書く」ことを強制する。LLM が従わなかった場合は `_select_top()` が候補リストを並べ替えてフォールバック（theme_type を優先、次に tone）。LLMが tone をメタに書き忘れた場合も、`run_batch.py` 側が `theme_meta['tone']` に上書き補完する。

#### 1本生成 (`scripts/run_daily.py`) の挙動

1本生成時は配分制約を適用しない。`prefer_tone=None` でtheme-pickerが自由に選ぶ（履歴からの偏り回避は引き続き効く）。

### タイトル接頭辞 `【短編小説】`（2026-06-07 追加）

note 記事のタイトルは必ず `【短編小説】タイトル名` の形で出力される（例: `【短編小説】三膳の箸`）。

- 接頭辞の付与は `src/title_generator.py` の `add_title_prefix()` が**最終出力時に自動で行う**。タイトル生成プロンプト（`prompts/title_generator.md`）は接頭辞抜きの本体だけを考える
- `run_batch.py` / `run_daily.py` / `generate.py`（CLI）すべてが `generate_titles()` を経由するので、どの生成経路でも接頭辞が付く
- 二重付与はしない（既に `【短編小説】` で始まるタイトルはそのまま）
- `【短編小説】` の後ろは、これまで通り具体語入り・文学的で余韻のある短いタイトル

### 「言葉のあや」をたまに忍ばせる（2026-06-07 追加）

毎回ではなく **週1〜2本程度** の頻度で、物語に「言葉のあや」「言葉遊び」「少し珍しいけれど身近な言葉」（例:「缶熟」、同音異義語、聞き間違い、慣用句の言い換え、最初と最後で意味が半歩ずれる言葉）を1つだけ自然に忍ばせる。

- 発火条件は `theme_meta["wordplay"] == True`。立った回だけ `src/fiction_writer.py` が追加指示（`_WORDPLAY_HINT`）をプロンプトに注入する
- **バッチ**: `scripts/run_batch.py` が `--wordplay-count`（既定 7本中2本）で対象スロットを全体に散らして割り当てる
- **単発**: `run_daily.py` / `generate.py` は `WORDPLAY_PROB`（既定0.2）で確率的に発火する
- 言葉遊びを主役にしない／雑学・トリビアの解説にしない／コメディに寄せすぎない。静かで余韻のあるトーンを維持する
- 詳細ルールは `.claude/skills/fiction-writer/SKILL.md`「言葉のあや」、編集側は `.claude/skills/fiction-editor/SKILL.md`「言葉のあや」を参照

### 素材を増やしたいとき

`data/story_materials/*.json` に項目を追加するだけ。コードは自動でパレットの抽選対象に含める。

| ファイル | 追加すると効くこと |
|---------|-------------------|
| `tones.json` | バッチ配分で使えるトーン（温度・ジャンル感）を増やす。`bucket` で配分カテゴリを指定 |
| `concrete_themes.json` | 新しい『現実の具体テーマ』を扱えるようになる |
| `characters.json` | 新しい人物属性で書けるようになる |
| `settings.json` | 舞台のバリエーションが増える |
| `seasonal_events.json` | 月別の行事を増やす |
| `emotion_shifts.json` / `turn_patterns.json` / `motifs.json` | 感情・転換・小物の引き出しを増やす |

## データの流れ

```
data/themes/YYYY-MM-DD.json    ← テーマ候補 + 選択結果
data/drafts/YYYY-MM-DD_draft.md    ← 初稿
data/drafts/YYYY-MM-DD_revised.md  ← 推敲済み
output/YYYY-MM-DD.md           ← 最終出力（noteに貼る用）
data/history/YYYY-MM-DD.json   ← 実行履歴（テーマ、タイトル、文字数等）
data/theme_history.json        ← テーマ使用履歴（重複チェック用、直近30件）
```

## 毎朝 6:00 の自動実行（launchd）

Mac の `launchd` を使って毎朝 6:00 に自動生成 + note 下書き保存を行う。

### 仕組み

```
pmset (5:58 に Mac を起こす)
  ↓
launchd (6:00 にスケジュール発火)
  ↓
run_note_daily.sh
  ├── ログローテーション（7日分保持）
  ├── caffeinate -i で実行中のスリープ抑止
  ├── python scripts/run_daily.py --auto --publish
  └── 失敗時に macOS 通知
```

- `run_note_daily.sh` — ログローテーション、caffeinate 経由の実行、失敗通知を行うラッパー
- `com.milintailang.note-fiction-bot.plist` — launchd のスケジュール定義

### 初回セットアップ

```bash
# 1. 実行権限を付与
chmod +x run_note_daily.sh

# 2. plist を LaunchAgents にコピー
cp com.milintailang.note-fiction-bot.plist ~/Library/LaunchAgents/

# 3. launchd に登録
launchctl load ~/Library/LaunchAgents/com.milintailang.note-fiction-bot.plist

# 4. （推奨）wake スケジュールを設定（後述）
sudo bash scripts/setup_wake_schedule.sh
```

### スリープ対策

launchd の `StartCalendarInterval` は **Mac がスリープ中だと発火しない**。スリープ中に 6:00 を過ぎた場合、起動後に1回だけ実行されるが、タイミングが読めない。

対策として2つの仕組みを入れている:

#### 1. pmset で Mac を事前に起こす

毎朝 5:58 に Mac を起こし、6:00 の launchd 実行に備える。

```bash
# 平日 5:58 に wakeorpoweron を設定（sudo 必要）
sudo pmset repeat wakeorpoweron MTWRF 05:58:00

# 設定を確認
pmset -g sched

# 解除する場合
sudo pmset repeat cancel
```

補助スクリプトも用意してある:

```bash
sudo bash scripts/setup_wake_schedule.sh          # 設定
sudo bash scripts/setup_wake_schedule.sh --clear   # 解除
```

**注意:**
- ノートPC の蓋が閉じている場合、`wakeorpoweron` は動作しないことがある
- バッテリー駆動時は電源状態によって wake しないことがある
- 確実に動かすには **電源接続 + 蓋を開けた状態**（または外部ディスプレイ接続）を推奨
- デスクトップ Mac では安定して動作する

#### 2. caffeinate で実行中のスリープを防ぐ

`run_note_daily.sh` は `caffeinate -i` 経由でスクリプトを実行する。これにより、生成処理の途中でシステムがアイドルスリープに入ることを防ぐ。

### 失敗通知

`run_note_daily.sh` は終了コードを見て、失敗時に macOS 通知を表示する。

- 失敗時: 「Note Fiction Bot: 失敗」という通知が表示される
- 成功時: デフォルトでは通知しない

成功時も通知したい場合は、環境変数で切り替える:

```bash
NOTIFY_ON_SUCCESS=true ./run_note_daily.sh
```

通知処理は `run_note_daily.sh` 内の `notify()` 関数に集約している。将来 Slack webhook 等を追加する場合は、この関数に分岐を足す形で拡張できる。

### ログローテーション

`run_note_daily.sh` は実行のたびに以下のローテーションを行う:

1. `run_daily.log` → `run_daily-YYYY-MM-DD.log` に退避
2. `launchd.out.log` → `launchd.out-YYYY-MM-DD.log` に退避
3. `launchd.err.log` → `launchd.err-YYYY-MM-DD.log` に退避
4. **7日より古い** `.log` ファイルを自動削除

ログは `logs/` ディレクトリに保存される。日付付きファイルになるため、過去の実行結果を日ごとに確認できる。

### よく使うコマンド

```bash
# 登録解除（設定変更時に先に実行）
launchctl unload ~/Library/LaunchAgents/com.milintailang.note-fiction-bot.plist 2>/dev/null

# 登録
launchctl load ~/Library/LaunchAgents/com.milintailang.note-fiction-bot.plist

# 今すぐ手動実行（テスト用）
launchctl start com.milintailang.note-fiction-bot

# 登録状態を確認
launchctl list | grep note-fiction

# シェルスクリプトを直接テスト
./run_note_daily.sh

# wake スケジュールを確認
pmset -g sched
```

### ログ確認

```bash
# 今日のアプリケーションログ
tail -n 50 logs/run_daily.log

# 過去のログ（日付指定）
tail -n 50 logs/run_daily-2026-04-05.log

# launchd の標準出力
tail -n 50 logs/launchd.out.log

# launchd のエラー出力
tail -n 50 logs/launchd.err.log

# ログ一覧
ls -la logs/
```

### 手動テスト

```bash
# 1. シェルスクリプトを直接実行（launchd を経由しない）
./run_note_daily.sh

# 2. launchd 経由で実行（実際の自動実行と同じ環境）
launchctl start com.milintailang.note-fiction-bot

# 3. 実行後にログを確認
tail -n 50 logs/run_daily.log
tail -n 50 logs/launchd.err.log
```

### トラブルシューティング

- **Mac がスリープ中だと実行されない** — `pmset repeat wakeorpoweron` で事前に起こす設定を入れる。蓋が閉じている場合は動作しないことがあるので注意
- **6:00 に実行されたか分からない** — `tail -n 50 logs/run_daily.log` でログを確認。日付付きログが残る
- **通知が出ない** — macOS の「システム設定 → 通知」で「スクリプトエディタ」の通知が許可されているか確認
- **`ANTHROPIC_API_KEY` エラーが出る** — `.env` に API キーが設定されているか確認。`cat .env | grep ANTHROPIC`
- **playwright 関連のエラー** — `pip install playwright && playwright install chromium` を実行
- **plist 変更が反映されない** — `launchctl unload` → 上書きコピー → `launchctl load` の順で再登録
- **note 下書き保存が失敗する** — `data/note_session/` のセッションが有効か確認。期限切れなら `python scripts/save_note_session.py` で再保存
- **note の下書き確認** — https://note.com/notes で下書き一覧を確認
- **ログが肥大化している** — `ls -la logs/` で確認。7日超のログは自動削除されるが、手動で消す場合は `rm logs/run_daily-2026-03-*.log` など

---

## 今後の TODO

- [x] launchd で毎朝自動実行
- [x] スリープ対策（pmset + caffeinate）
- [x] 失敗時の macOS 通知
- [x] ログローテーション（7日保持）
- [ ] Slack webhook 通知
- [ ] 季節・曜日に応じたテーマの傾向調整
- [ ] テーマ履歴の高度な重複検知（場所・関係性・感情の軸で比較）
- [ ] 複数キャラクターの登場パターン管理
- [ ] 生成品質のフィードバックループ（良かった作品にスター）
- [ ] シリーズもの（連作短編）への対応
- [ ] note UI 変更への自動追従テスト
- [ ] 見出し画像を note 下書きにアップロードする（現在はローカル保存のみ）
- [ ] 画像プロバイダの差し替え（Stability AI / Replicate など）を設定で切り替え可能にする
- [ ] 画像の再生成（気に入らなかった場合のリトライ用 `regenerate_header_image.py`）
