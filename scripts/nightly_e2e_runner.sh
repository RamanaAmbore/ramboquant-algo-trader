#!/bin/zsh
# Nightly FULL Playwright suite + unattended fix phase.
#
# NOTE (2026-12-19): this is now STAGE 4 (e2e) + 5 (fix) of the unified hygiene pipeline (scripts/hygiene/run.sh,
# docs/guides/HYGIENE_PIPELINE.md), which runs the same suite behind a dead API proxy (E2E_API_TARGET) on its own
# branch hygiene/<date>. This script is kept working STANDALONE (legacy launchd job com.ramboq.nightly-e2e, 03:00 IST
# window, commits to workshop). Do not load both jobs: swap with the commands in scripts/hygiene/run.sh's header.
#
# Schedule: invoked every 15 min by launchd (scripts/com.ramboq.nightly-e2e.plist, StartInterval 900);
# self-gates to 03:00-03:14 IST, once per IST date (marker file); this machine's local zone has DST,
# IST does not, so a fixed local-clock StartCalendarInterval would drift an hour twice a year.
#
# Operator install (NOT loaded automatically):
#   cp ~/projects/ramboq/scripts/com.ramboq.nightly-e2e.plist ~/Library/LaunchAgents/
#   launchctl load ~/Library/LaunchAgents/com.ramboq.nightly-e2e.plist
# Uninstall: launchctl unload ~/Library/LaunchAgents/com.ramboq.nightly-e2e.plist
#
# Flags:  --dry-run   print the plan (gate, worktree, commands, fix-phase budget); create nothing, run nothing
#         --force     ignore the time-of-day gate and the once-per-day marker (manual run)
#
# Phases
#  1. Fresh clean `git worktree` of workshop HEAD under $TMPDIR (never touches the working tree);
#     node_modules symlinked, own vite port + VITE_CACHE_DIR. FULL suite, chromium-desktop +
#     mobile-portrait, E2E_WORKERS=2 (default).
#  2. frontend/e2e/nightly-summary.mjs writes .claude/.nightly-e2e/<date>.json, queue.json
#     (spec, first_seen, consecutive_nights) and appends docs/audits/NIGHTLY_E2E_LOG.md. If failures
#     increased vs the previous night an ntfy alert is sent via send_ntfy_alert() (backend helper).
#  3. Fix phase: while the queue is non-empty, rounds < 3 and elapsed < 4h: run
#     `claude -p /e2efix --permission-mode bypassPermissions` (see .claude/commands/e2efix.md), then
#     re-run only the queued specs in a fresh worktree and prune the queue. Never pushes.
#  4. The log gets the final queue size every morning.
set -u

PROJECT_DIR="${RAMBOQ_DIR:-$HOME/projects/ramboq}"
STATE_DIR="$PROJECT_DIR/.claude/.nightly-e2e"
MARKER_DIR="$STATE_DIR/markers"
LOG_DIR="$STATE_DIR/logs"
LOCK_DIR="$STATE_DIR/lock"
NIGHT_LOG="$PROJECT_DIR/docs/audits/NIGHTLY_E2E_LOG.md"
WORKERS="${E2E_WORKERS:-2}"
MAX_ROUNDS=3
MAX_SECS=$((4 * 3600))

DRY=0; FORCE=0
for a in "$@"; do
  case "$a" in --dry-run) DRY=1 ;; --force) FORCE=1 ;; esac
done

IST_DATE="$(TZ=Asia/Kolkata date +%Y-%m-%d)"
IST_HOUR="$(TZ=Asia/Kolkata date +%H)"
IST_MIN="$(TZ=Asia/Kolkata date +%M)"
MARKER_FILE="$MARKER_DIR/$IST_DATE.ran"
SUMMARY="$PROJECT_DIR/frontend/e2e/nightly-summary.mjs"

in_window() { [[ "$IST_HOUR" == "03" && "$IST_MIN" -lt 15 ]]; }

if (( DRY )); then
  echo "[dry-run] nightly_e2e_runner.sh — nothing will be created or executed"
  echo "[dry-run] IST now: $IST_DATE $IST_HOUR:$IST_MIN  | in 03:00-03:14 window: $(in_window && echo yes || echo no)"
  echo "[dry-run] marker: $MARKER_FILE ($([[ -f $MARKER_FILE ]] && echo 'present -> would skip' || echo 'absent'))"
  echo "[dry-run] lock:   $LOCK_DIR (single-instance, stale pid detected via kill -0)"
  echo "[dry-run] commit under test: workshop HEAD = $(git -C "$PROJECT_DIR" rev-parse --short workshop 2>/dev/null)"
  echo "[dry-run] phase 1: git worktree add --detach \$TMPDIR/e2e_nightly_XXXX workshop"
  echo "[dry-run]          ln -s $PROJECT_DIR/frontend/node_modules <wt>/frontend/node_modules; copy e2e/.auth"
  echo "[dry-run]          VITE_CACHE_DIR=\$TMPDIR/vite_cache_nightly_<port> npx vite dev --port <free> --strictPort"
  echo "[dry-run]          E2E_WORKERS=$WORKERS npx playwright test --project=chromium-desktop --project=mobile-portrait --workers=$WORKERS --reporter=json (ALL specs)"
  echo "[dry-run]          then: git worktree remove --force <wt>"
  echo "[dry-run] phase 2: node $SUMMARY --report <json> --date $IST_DATE --commit <sha> --dir $STATE_DIR --log $NIGHT_LOG"
  echo "[dry-run]          writes $STATE_DIR/$IST_DATE.json + queue.json; appends $NIGHT_LOG"
  echo "[dry-run]          if failed count increased vs previous night: ntfy via $PROJECT_DIR/venv/bin/python -c 'send_ntfy_alert(...)' (backend/shared/helpers/alert_utils.py)"
  if [[ -f "$STATE_DIR/queue.json" ]]; then
    echo "[dry-run] current queue.json entries: $(node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).length)' "$STATE_DIR/queue.json")"
  else
    echo "[dry-run] queue.json: absent (first night)"
  fi
  echo "[dry-run] phase 3 (fix phase, only if queue non-empty after phase 2):"
  echo "[dry-run]   budget: max $MAX_ROUNDS rounds, $((MAX_SECS/3600))h wall time since 03:00 start (watchdog kills claude at the cap)"
  echo "[dry-run]   each round: cd $PROJECT_DIR && claude -p \"/e2efix\" --permission-mode bypassPermissions   (.claude/commands/e2efix.md; worktree+temp branch, commits to workshop by pathspec, never pushes)"
  echo "[dry-run]   after each round: fresh worktree of workshop HEAD, run ONLY queued specs, node $SUMMARY --verify prunes queue.json"
  echo "[dry-run]   stop when queue empty, $MAX_ROUNDS rounds done, or $((MAX_SECS/3600))h elapsed; leftovers keep a diagnosis in the log"
  echo "[dry-run] phase 5: scripts/prune_old_plans.sh (deletes .claude/plans/done files older than 90 days by file-name date, commits by pathspec)"
  echo "[dry-run] phase 4: node $SUMMARY --finalize ... (final queue size appended to $NIGHT_LOG)"
  echo "[dry-run] done"
  exit 0
fi

if (( ! FORCE )); then
  in_window || exit 0
  [[ -f "$MARKER_FILE" ]] && exit 0
fi

mkdir -p "$MARKER_DIR" "$LOG_DIR"
# single-instance lock (mkdir is atomic); reclaim if the recorded pid is dead
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  OLD="$(cat "$LOCK_DIR/pid" 2>/dev/null)"
  if [[ -n "$OLD" ]] && kill -0 "$OLD" 2>/dev/null; then exit 0; fi
  rm -rf "$LOCK_DIR"; mkdir "$LOCK_DIR" || exit 0
fi
echo $$ > "$LOCK_DIR/pid"
touch "$MARKER_FILE"

START=$(date +%s)
WT=""; VITE_PID=""
cleanup() {
  [[ -n "$VITE_PID" ]] && kill "$VITE_PID" 2>/dev/null
  if [[ -n "$WT" && -d "$WT" ]]; then
    git -C "$PROJECT_DIR" worktree remove --force "$WT" >/dev/null 2>&1
    rm -rf "${WT:h}"
  fi
  rm -rf "$LOCK_DIR"
}
trap cleanup EXIT INT TERM

LOG_FILE="$LOG_DIR/$IST_DATE.log"
exec >> "$LOG_FILE" 2>&1
echo "=== nightly_e2e_runner.sh fired at $(date) (IST $(TZ=Asia/Kolkata date)) ==="
cd "$PROJECT_DIR" || exit 1

free_port() { node -e 'const s=require("net").createServer().listen(0,()=>{console.log(s.address().port);s.close()})'; }

# run_suite <report.json> [spec ...]  — fresh worktree of workshop HEAD; no spec args = FULL suite.
run_suite() {
  local report="$1"; shift
  local tmp="$(mktemp -d "${TMPDIR:-/tmp}/e2e_nightly_XXXXXX")"
  WT="$tmp/wt"
  git -C "$PROJECT_DIR" worktree add --detach "$WT" workshop >/dev/null || return 1
  ln -s "$PROJECT_DIR/frontend/node_modules" "$WT/frontend/node_modules"
  [[ -d "$PROJECT_DIR/frontend/e2e/.auth" ]] && cp -R "$PROJECT_DIR/frontend/e2e/.auth" "$WT/frontend/e2e/.auth"
  RUN_COMMIT="$(git -C "$WT" rev-parse HEAD)"
  local port="$(free_port)"
  ( cd "$WT/frontend" && VITE_CACHE_DIR="${TMPDIR:-/tmp}/vite_cache_nightly_$port" npx vite dev --port "$port" --strictPort >/dev/null 2>&1 ) &
  VITE_PID=$!
  local i; for i in {1..90}; do curl -fs -o /dev/null "http://localhost:$port/" && break; sleep 1; done
  rm -f "$report"
  ( cd "$WT/frontend" && PLAYWRIGHT_BASE_URL="http://localhost:$port" PLAYWRIGHT_JSON_OUTPUT_NAME="$report" \
      npx playwright test "$@" --project=chromium-desktop --project=mobile-portrait \
      --workers="$WORKERS" --reporter=json --output="${TMPDIR:-/tmp}/pw_out_nightly_$port" >/dev/null )
  kill "$VITE_PID" 2>/dev/null; VITE_PID=""
  git -C "$PROJECT_DIR" worktree remove --force "$WT" >/dev/null 2>&1; rm -rf "$tmp"; WT=""
  [[ -s "$report" ]]
}

REPORT="$STATE_DIR/$IST_DATE.report.json"
echo "--- phase 1: full suite"
if ! run_suite "$REPORT"; then
  echo "full suite produced no report"
  { echo "## $IST_DATE — nightly run FAILED TO PRODUCE A REPORT (see $LOG_FILE)"; echo; } >> "$NIGHT_LOG"
  exit 1
fi
echo "--- phase 2: summary"
OUT="$(node "$SUMMARY" --report "$REPORT" --date "$IST_DATE" --commit "$RUN_COMMIT" --dir "$STATE_DIR" --log "$NIGHT_LOG")" || { echo "$OUT"; exit 1; }
echo "$OUT"
if [[ "$OUT" == *INCREASED* ]]; then
  MSG="Nightly e2e: failures increased for $IST_DATE. $(head -1 <<< "$OUT"). See docs/audits/NIGHTLY_E2E_LOG.md"
  NIGHTLY_MSG="$MSG" "$PROJECT_DIR/venv/bin/python" -c "
import os
from backend.shared.helpers.alert_utils import send_ntfy_alert
send_ntfy_alert('RamboQuant nightly e2e regressed', os.environ['NIGHTLY_MSG'], priority='high')
" || echo "ntfy send failed (log entry still written)"
fi

queue_size() { node -e 'try{console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).length)}catch{console.log(0)}' "$STATE_DIR/queue.json"; }

echo "--- phase 3: fix phase"
ROUND=0
while (( $(queue_size) > 0 && ROUND < MAX_ROUNDS )); do
  ELAPSED=$(( $(date +%s) - START ))
  (( ELAPSED >= MAX_SECS )) && { echo "wall-time cap reached"; break; }
  ROUND=$((ROUND + 1))
  echo "fix round $ROUND (elapsed ${ELAPSED}s, queue $(queue_size))"
  claude -p "/e2efix" --permission-mode bypassPermissions &
  CPID=$!
  ( sleep $(( MAX_SECS - ELAPSED )); kill "$CPID" 2>/dev/null ) &
  WD=$!
  wait "$CPID"; kill "$WD" 2>/dev/null
  # re-verify: queued specs only, fresh worktree of the (possibly advanced) workshop HEAD
  QSPECS=( $(node -e 'for(const q of JSON.parse(require("fs").readFileSync(process.argv[1])))console.log(q.spec)' "$STATE_DIR/queue.json") )
  if run_suite "$STATE_DIR/$IST_DATE.verify$ROUND.json" "${QSPECS[@]}"; then
    node "$SUMMARY" --verify --report "$STATE_DIR/$IST_DATE.verify$ROUND.json" --dir "$STATE_DIR" --date "$IST_DATE" >/dev/null
  fi
done

echo "--- phase 4: finalize"
FINAL="$(queue_size)"
node "$SUMMARY" --finalize --date "$IST_DATE" --dir "$STATE_DIR" --log "$NIGHT_LOG" --queue-size "$FINAL" --note "rounds used: $ROUND"
git -C "$PROJECT_DIR" add "$NIGHT_LOG" && git -C "$PROJECT_DIR" commit -o "$NIGHT_LOG" -m "chore(e2e): nightly full-suite log $IST_DATE (queue $FINAL)

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>" >/dev/null 2>&1 || echo "log commit skipped (untracked or index busy)"
"$PROJECT_DIR/scripts/prune_old_plans.sh" || true
echo "=== done; final queue size $FINAL ==="
