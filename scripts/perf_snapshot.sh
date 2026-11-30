#!/usr/bin/env bash
set -euo pipefail

# Reproducible cold-start / idle-memory snapshot for the packaged app.
# The app must not be running: the script owns the instance and kills it at exit.
#
# Usage: scripts/perf_snapshot.sh [--app /Applications/Qimingxing.app] [--json]

APP="${QMX_APP:-/Applications/Qimingxing.app}"
JSON=0
while (( $# > 0 )); do
  case "$1" in
    --app) APP="$2"; shift ;;
    --json) JSON=1 ;;
    -h|--help)
      echo "Usage: scripts/perf_snapshot.sh [--app <Qimingxing.app>] [--json]"
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

BIN="${APP}/Contents/MacOS/Qimingxing"
if [[ ! -x "${BIN}" ]]; then
  echo "❌ 未找到可执行文件: ${BIN}" >&2
  exit 1
fi
if pgrep -f "${APP}/Contents/MacOS/Qimingxing" >/dev/null 2>&1; then
  echo "❌ 启明星已在运行，请先退出再测冷启动。" >&2
  exit 1
fi

LOG="$(mktemp /tmp/qmx-perf.XXXXXX.log)"
cleanup() {
  pkill -f "${APP}/Contents/MacOS/Qimingxing" >/dev/null 2>&1 || true
  pkill -f "${APP}/Contents/Resources/python/bin/python3.12 -m brain.main" >/dev/null 2>&1 || true
  pkill -f "${APP}/Contents/Resources/python/bin/python3.12 -m senses.main" >/dev/null 2>&1 || true
  rm -f "${LOG}"
}
trap cleanup EXIT

START_EPOCH="$(python3 -c 'import time; print(time.time())')"
QMX_WINDOW_DEBUG=1 nohup "${BIN}" >"${LOG}" 2>&1 &
LAUNCH_PID=$!
disown "${LAUNCH_PID}" 2>/dev/null || true

# 1. Brain HTTP ready
HEALTH_DEADLINE=$((SECONDS + 30))
while (( SECONDS < HEALTH_DEADLINE )); do
  if curl -fsS --max-time 1 http://127.0.0.1:18790/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
if ! curl -fsS --max-time 1 http://127.0.0.1:18790/health >/dev/null 2>&1; then
  echo "❌ Brain 未在 30s 内就绪，日志: ${LOG}" >&2
  exit 1
fi
HEALTH_EPOCH="$(python3 -c 'import time; print(time.time())')"

# 2. Quick Entry visible (the first window the user can type into)
swift -e 'import Foundation; DistributedNotificationCenter.default().postNotificationName(NSNotification.Name("com.qimingxing.desktop.activateExisting"), object: nil, deliverImmediately: true)' >/dev/null 2>&1 || true
QE_DEADLINE=$((SECONDS + 10))
while (( SECONDS < QE_DEADLINE )); do
  if grep -q '\[QMXWindow\] present quickEntry' "${LOG}"; then
    break
  fi
  sleep 0.1
done
if ! grep -q '\[QMXWindow\] present quickEntry' "${LOG}"; then
  echo "❌ Quick Entry 未在 10s 内出现，日志: ${LOG}" >&2
  exit 1
fi
QE_EPOCH="$(python3 -c 'import time; print(time.time())')"

# 3. Idle RSS after the panel has settled
sleep 5
PIDS="$(pgrep -f "${APP}/Contents/MacOS/Qimingxing" || true) $(pgrep -f "${APP}/Contents/Resources/python/bin/python3.12 -m brain.main" || true) $(pgrep -f "${APP}/Contents/Resources/python/bin/python3.12 -m senses.main" || true)"
RSS_KB="$(ps -o rss= -p ${PIDS} 2>/dev/null | awk '{s+=$1} END {print s+0}')"
PACKAGE_MB="$(du -sm "${APP}" | awk '{print $1}')"

python3 - "$START_EPOCH" "$HEALTH_EPOCH" "$QE_EPOCH" "$RSS_KB" "$PACKAGE_MB" "$JSON" <<'PY'
import json, sys
start, health, qe, rss_kb, package_mb, as_json = sys.argv[1:]
data = {
    "cold_start_to_health_seconds": round(float(health) - float(start), 3),
    "cold_start_to_quick_entry_seconds": round(float(qe) - float(start), 3),
    "idle_memory_mb": round(int(rss_kb) / 1024, 1),
    "package_mb": int(package_mb),
}
if as_json == "1":
    print(json.dumps(data, ensure_ascii=False))
else:
    for key, value in data.items():
        print(f"{key}: {value}")
PY
