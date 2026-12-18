#!/bin/zsh
# Operator merge helper: scripts/hygiene/merge.sh <IST-date>   — NEVER run by the pipeline.
# Shows the hygiene/<date> branch summary, then merges it into workshop (fast-forward when possible).
# Refuses when the working tree is dirty or when not on workshop. Never pushes.
set -u
DATE="${1:-}"; [[ "$DATE" =~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' ]] || { echo "usage: merge.sh YYYY-MM-DD"; exit 2; }
BR="hygiene/$DATE"
cd "${RAMBOQ_DIR:-$HOME/projects/ramboq}" || exit 1
git rev-parse --verify -q "$BR" >/dev/null || { echo "no branch $BR"; exit 1; }
[[ "$(git rev-parse --abbrev-ref HEAD)" == "workshop" ]] || { echo "refusing: current branch is not workshop"; exit 1; }
[[ -z "$(git status --porcelain)" ]] || { echo "refusing: working tree is dirty"; git status --short | head; exit 1; }
echo "== $BR vs workshop =="; git log --oneline workshop.."$BR"; git diff --stat workshop..."$BR" | tail -15
[[ -f "docs/audits/HYGIENE_$DATE.md" ]] && echo "report: docs/audits/HYGIENE_$DATE.md"
[[ "${HYGIENE_MERGE_YES:-}" == "1" ]] || { printf "Merge into workshop? [y/N] "; read -r ans; [[ "$ans" == y* ]] || { echo aborted; exit 1; }; }
if git merge --ff-only "$BR" 2>/dev/null; then echo "fast-forwarded"; else git merge --no-ff -m "Merge $BR (hygiene pipeline)" "$BR" || { echo "merge conflict: resolve manually"; exit 1; }; fi
echo "merged. Branch kept: git branch -d $BR when satisfied. Not pushed."
