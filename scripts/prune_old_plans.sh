#!/bin/zsh
# Delete archived plans older than 90 days (by the YYYY-MM-DD in the file name) from
# .claude/plans/done and commit the removal by pathspec on the current branch. Never pushes.
# Usage: scripts/prune_old_plans.sh [--dry-run]
set -u
PROJECT_DIR="${PROJECT_DIR:-$HOME/projects/ramboq}"
DONE_DIR=".claude/plans/done"
CUTOFF="$(date -v-90d +%Y-%m-%d 2>/dev/null || date -d '90 days ago' +%Y-%m-%d)"
cd "$PROJECT_DIR" || exit 1
OLD=()
for f in "$DONE_DIR"/*.md(N); do
  d="${${f:t}[1,10]}"
  [[ "$d" =~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' ]] || continue
  [[ "$d" < "$CUTOFF" ]] && OLD+=("$f")
done
(( ${#OLD[@]} )) || { echo "prune_old_plans: nothing older than $CUTOFF"; exit 0; }
echo "prune_old_plans: ${#OLD[@]} plan(s) older than $CUTOFF"; printf '  %s\n' "${OLD[@]}"
[[ "${1:-}" == "--dry-run" ]] && exit 0
git rm -q "${OLD[@]}" && git commit -q -o "${OLD[@]}" -m "chore: prune ${#OLD[@]} archived plan(s) older than $CUTOFF

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>" || echo "prune_old_plans: commit skipped (index busy)"
