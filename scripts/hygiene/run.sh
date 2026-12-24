#!/bin/zsh
# RamboQuant hygiene pipeline — ONE unattended job replacing the separate nightly jobs.
#
# Schedule: launchd calls this every 15 min (scripts/com.ramboq.hygiene.plist, StartInterval 900). DUE semantics, not a
# window: it runs when IST time >= 01:30 and there is no done-marker for the IST date, so a sleeping Mac catches up on
# wake. A crashed/interrupted run resumes at the unfinished stage (max 3 attempts, 9h wall cap from the day's FIRST
# start). Running twice the same day is a no-op unless --force. Dead-man check (no success in 36h) runs on every tick.
#
# Flags:  --dry-run     print the plan (due decision, per-stage run/skip, timeouts); create/run nothing
#         --force       ignore due/marker/courtesy/skip-if-unchanged (still never pushes)
#         --stage NAME  run only that stage (preflight scan cleanup verify e2e fix tighten weekly publish); does not mark the day done
#         --only-scan   run only the read-only scan stage
#         --selftest    fast synthetic end-to-end pass (fake repo, stub stages); no side effects on the real repo
#
# Stages: 0 preflight, 1 scan, 2 cleanup, 3 verify, 4 e2e, 5 fix, 6 tighten, 7 weekly (Sunday IST + weekly.enabled),
#         8 publish. Config: scripts/hygiene/hygiene.yaml. State: .claude/.hygiene/<IST-date>/. Docs:
#         docs/guides/HYGIENE_PIPELINE.md. Fixes land ONLY on branch hygiene/<date>; merge with scripts/hygiene/merge.sh.
#
# SWAP launchd jobs (operator; nothing here loads anything):
#   launchctl unload ~/Library/LaunchAgents/com.ramboq.nightly-e2e.plist
#   rm ~/Library/LaunchAgents/com.ramboq.nightly-e2e.plist          # optional
#   cp ~/projects/ramboq/scripts/com.ramboq.hygiene.plist ~/Library/LaunchAgents/
#   launchctl load ~/Library/LaunchAgents/com.ramboq.hygiene.plist
# Roll back: launchctl unload ~/Library/LaunchAgents/com.ramboq.hygiene.plist && launchctl load .../com.ramboq.nightly-e2e.plist
#
# Wake the Mac for the run (closed lid / battery sleep): IST 01:30 = 15:00 EST = 16:00 EDT, so re-check the pmset time in March
# and November when US DST moves the local wake time:  sudo pmset repeat wakeorpoweron MTWRFSU 15:10:00
# While running, the job holds `caffeinate -i -s`. If the Mac slept anyway, the next wake catches up (due semantics).
set -u
SELF="${0:A}"
PROJECT_DIR="${RAMBOQ_DIR:-$HOME/projects/ramboq}"
HYG="$PROJECT_DIR/.claude/.hygiene"
PY="$PROJECT_DIR/tools/hygiene/.venv/bin/python"; [[ -x "$PY" ]] || PY=python3
export HYGIENE_PY="$PY" PYTHONPATH="$PROJECT_DIR/scripts/hygiene" PYTHONDONTWRITEBYTECODE=1 HYGIENE_NO_PUSH=1 CI=1
cd "$PROJECT_DIR/scripts/hygiene" || exit 1
cli() { "$PY" -m hyglib.cli "$@"; }

ARGS=("$@"); DRY=0; FORCE=0
for a in "$@"; do [[ "$a" == "--dry-run" ]] && DRY=1; [[ "$a" == "--force" ]] && FORCE=1; done
[[ " $* " == *" --selftest "* ]] && { cli selftest; exit $?; }
if (( DRY )); then cli run "${ARGS[@]}"; exit $?; fi

mkdir -p "$HYG/markers"
FORCEFLAG=(); (( FORCE )) && FORCEFLAG=(--force)
if [[ -z "${HYGIENE_CAFFEINATED:-}" ]]; then
  cli precheck "${FORCEFLAG[@]}" || exit 0                       # not due / courtesy skip: cheap exit every tick
  command -v caffeinate >/dev/null && exec caffeinate -i -s env HYGIENE_CAFFEINATED=1 "$SELF" "$@"
fi

FREE_GB=$(df -g "$PROJECT_DIR" | awk 'NR==2{print $4}')
(( FREE_GB < 5 )) && { echo "hygiene: only ${FREE_GB}GB free (<5GB); refusing to run"; cli crash; exit 1; }

export HYGIENE_LOCK_PID=$$
cli lock-acquire || { echo "hygiene: another run holds the lock"; exit 0; }
DONE=0
on_exit() {
  local rc=$?
  cli cleanup >/dev/null 2>&1                                    # recorded child pgids + worktree + secrets copy only
  cli lock-release >/dev/null 2>&1
  (( DONE )) || { [[ $rc -ne 0 ]] && cli crash >/dev/null 2>&1; }
}
trap on_exit EXIT
trap 'exit 130' INT TERM

DATE="$(TZ=Asia/Kolkata date +%Y-%m-%d)"
mkdir -p "$HYG/$DATE/logs"
LOG="$HYG/$DATE/logs/run.log"
cli run "${ARGS[@]}" 2>&1 | tee -a "$LOG"
RC=${pipestatus[1]}
(( RC == 0 )) && DONE=1
exit $RC
