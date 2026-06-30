#!/bin/bash
# ──────────────────────────────────────────────
# pmset wake スケジュール設定スクリプト
#
# Mac を毎朝 5:58 に起こして、6:00 の launchd 実行に備える。
# sudo が必要。
#
# 使い方:
#   sudo bash scripts/setup_wake_schedule.sh          # 設定
#   sudo bash scripts/setup_wake_schedule.sh --clear   # 解除
#   pmset -g sched                                     # 確認
#
# 注意:
#   - ノートPCの蓋が閉じている場合、wakeorpoweron は動作しない可能性がある
#   - バッテリー駆動時は電源状態によって wake しないことがある
#   - デスクトップ Mac / 電源接続状態では安定して動作する
# ──────────────────────────────────────────────

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "エラー: このスクリプトは sudo で実行してください"
    echo "  sudo bash $0"
    exit 1
fi

if [ "${1:-}" = "--clear" ]; then
    echo "wake スケジュールを解除します..."
    pmset repeat cancel
    echo "解除しました。確認:"
    pmset -g sched
    exit 0
fi

echo "平日 5:58 に wakeorpoweron を設定します..."
# MTWRF = 月〜金
pmset repeat wakeorpoweron MTWRF 05:58:00

echo "設定しました。確認:"
pmset -g sched
echo ""
echo "注意:"
echo "  - ノートPCの蓋が閉じている場合は起動しないことがあります"
echo "  - バッテリー駆動時は電源状態により動作しないことがあります"
echo "  - 確実に動かすには電源接続 + 蓋を開けた状態を推奨します"
