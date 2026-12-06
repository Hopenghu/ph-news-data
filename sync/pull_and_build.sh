#!/usr/bin/env bash
# 本機端：拉下資料 → 覆蓋到 PH_NEWS/data → 重生兩個頁面
# 用法：./pull_and_build.sh
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/Users/blackiehs24/Developer/hopenghucc/PH_NEWS}"
SYNC_DIR="${SYNC_DIR:-$HOME/ph_news_sync}"   # data repo 的 clone 位置（只放 *.json）
BRANCH="${BRANCH:-main}"
PY="${PY:-$PROJECT_DIR/.venv/bin/python}"

echo "== $(date '+%F %T') 同步開始 =="

if [ ! -d "$SYNC_DIR/.git" ]; then
  echo "找不到 $SYNC_DIR，請先 clone 一次："
  echo "  git clone <repo-url> \"$SYNC_DIR\""
  exit 1
fi

git -C "$SYNC_DIR" fetch origin "$BRANCH"
git -C "$SYNC_DIR" checkout "$BRANCH" >/dev/null 2>&1 || true
git -C "$SYNC_DIR" pull --ff-only origin "$BRANCH"

# 只搬 .json，不刪本機既有檔案（歷史檔案保留）
rsync -a --include='*.json' --exclude='*' "$SYNC_DIR/data/" "$PROJECT_DIR/data/"

cd "$PROJECT_DIR"
echo "-- build_feed.py"
"$PY" build_feed.py
echo "-- build_dashboard.py"
"$PY" build_dashboard.py
echo "-- build_archive.py"
"$PY" build_archive.py

"$PY" - <<'PY'
import json, collections
idx = json.load(open("data/index.json"))
pool = json.load(open("data/pool.json"))
tools = json.load(open("data/tools.json"))
print("index total:", idx.get("total"), idx.get("by_type"))
print("pool:", collections.Counter(i["source_type"] for i in pool.get("items", [])))
print("tools:", tools.get("updated_at"),
      "| 天氣", len(tools.get("days", [])), "天",
      "| 潮汐", "有" if tools.get("tide", {}).get("ok") else "無",
      "| 船班即時", len(tools.get("ships", {}).get("items", [])),
      "班表", len(tools.get("ships", {}).get("schedule", [])))
PY

echo "== 完成：penghu_feed.html / penghu_dashboard.html / penghu_archive.html 已更新 =="