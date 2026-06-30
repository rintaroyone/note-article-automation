#!/bin/bash
# ──────────────────────────────────────────────
# Note Fiction Bot — 毎朝の自動実行スクリプト
#
# launchd から呼ばれることを想定。
# 手動テスト: ./run_note_daily.sh
#
# 処理の流れ:
#   1. ログローテーション（7日分保持）
#   2. caffeinate でスリープ抑止しつつ run_daily.py を実行
#   3. 失敗時に macOS 通知を表示
# ──────────────────────────────────────────────

set -euo pipefail

# ── プロジェクトルート ──
PROJECT_DIR="/Users/milintailang/Desktop/Note Article"
cd "$PROJECT_DIR"

# ── ログ設定 ──
LOG_DIR="$PROJECT_DIR/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/run_daily.log"
TODAY=$(date '+%Y-%m-%d')

# ── 通知設定 ──
# 成功時も通知する場合は true にする
NOTIFY_ON_SUCCESS="${NOTIFY_ON_SUCCESS:-false}"

# ──────────────────────────────────────────────
# 通知関数
#
# 将来 Slack webhook を追加する場合はここに分岐を足す:
#   SLACK_WEBHOOK_URL が設定されていれば curl で送信、など
# ──────────────────────────────────────────────
notify() {
    local title="$1"
    local message="$2"

    # macOS 通知（osascript）
    osascript -e "display notification \"$message\" with title \"$title\"" 2>/dev/null || true

    # --- 将来の Slack 通知（例）---
    # if [ -n "${SLACK_WEBHOOK_URL:-}" ]; then
    #     curl -s -X POST "$SLACK_WEBHOOK_URL" \
    #         -H 'Content-Type: application/json' \
    #         -d "{\"text\": \"*${title}*\n${message}\"}" >/dev/null 2>&1 || true
    # fi
}

# ──────────────────────────────────────────────
# ログローテーション
#
# - 既存の run_daily.log を日付付きファイルに退避
# - launchd.out.log / launchd.err.log も同様
# - 7日より古いログを削除
# ──────────────────────────────────────────────
rotate_logs() {
    local log_retention_days=7

    # run_daily.log を退避（中身があれば）
    if [ -s "$LOG_DIR/run_daily.log" ]; then
        mv "$LOG_DIR/run_daily.log" "$LOG_DIR/run_daily-${TODAY}.log"
    fi

    # launchd ログを退避（中身があれば）
    for name in launchd.out launchd.err; do
        if [ -s "$LOG_DIR/${name}.log" ]; then
            mv "$LOG_DIR/${name}.log" "$LOG_DIR/${name}-${TODAY}.log"
        fi
    done

    # 古いログを削除（7日超）
    find "$LOG_DIR" -name "*.log" -mtime +${log_retention_days} -delete 2>/dev/null || true
}

# ── ログローテーション実行 ──
rotate_logs

# ── 仮想環境を有効化 ──
source "$PROJECT_DIR/.venv/bin/activate"

# ── 環境変数の読み込み ──
# .env は python-dotenv が読むので、シェル側での明示的な読み込みは不要。
# launchd 環境ではシェルプロファイルが読まれないため、
# .env 以外で環境変数を設定している場合はここで export する:
#
#   export ANTHROPIC_API_KEY="sk-..."

# ── 実行 ──
echo "────────────────────────────────────────" >> "$LOG_FILE"
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 実行開始" >> "$LOG_FILE"

# caffeinate -i: システムのアイドルスリープを抑止
# 実行中にスリープに入るのを防ぐ
EXIT_CODE=0
caffeinate -i python scripts/run_daily.py --auto --publish >> "$LOG_FILE" 2>&1 || EXIT_CODE=$?

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 実行完了 (exit: $EXIT_CODE)" >> "$LOG_FILE"
echo "" >> "$LOG_FILE"

# ── 結果に応じた通知 ──
if [ $EXIT_CODE -ne 0 ]; then
    notify "Note Fiction Bot: 失敗" "毎朝の自動生成が失敗しました (exit: $EXIT_CODE)。ログを確認してください。"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 失敗通知を送信" >> "$LOG_FILE"
elif [ "$NOTIFY_ON_SUCCESS" = "true" ]; then
    notify "Note Fiction Bot: 成功" "本日の小説を生成しました。"
fi

exit $EXIT_CODE
