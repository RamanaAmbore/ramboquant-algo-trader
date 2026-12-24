#!/bin/zsh
# Daily Claude (Sonnet 5.5) Market summary writer: reads inputs and publishes through the PROD
# RamboQuant MCP server. Gemini is the automatic backup (market.claude_wait_until_ist).
# Scheduled by scripts/com.ramboq.claude-market.plist. Guide: docs/guides/CLAUDE_MARKET_AGENT.md
# The agent prompt is the first fenced block under "## Agent prompt" in that guide (single source).
set -u
cd "$(dirname "$0")/.." || exit 1
LOG=/tmp/claude_market_agent.log
GUIDE=docs/guides/CLAUDE_MARKET_AGENT.md
PROMPT=$(awk '/^## Agent prompt/{f=1;next} f&&/^```/{c++;next} f&&c==1{print} c==2{exit}' "$GUIDE")
[ -n "$PROMPT" ] || { echo "$(date -Iseconds) no prompt in $GUIDE" >> "$LOG"; exit 1; }
# Unattended auth: `claude setup-token` once, then store the token (chmod 600) in this file.
TOKEN_FILE="$HOME/.config/ramboq/claude_oauth_token"
[ -r "$TOKEN_FILE" ] && export CLAUDE_CODE_OAUTH_TOKEN="$(cat "$TOKEN_FILE")"
# GAP-56: due check on the IST clock (launchd's own calendar follows the Mac's local zone).
# Runs only from 05:45 IST until the Gemini wait deadline (06:45 IST), at most MAX_TRIES times and
# at most once successfully per IST date; state is durable (survives a reboot), not in /tmp.
IST_DATE=$(TZ=Asia/Kolkata date +%F); IST_HM=$(TZ=Asia/Kolkata date +%H%M)
STATE_DIR="$HOME/.local/state/ramboq"; mkdir -p "$STATE_DIR"
DONE="$STATE_DIR/claude_market_done_$IST_DATE"; TRIES="$STATE_DIR/claude_market_tries_$IST_DATE"
MAX_TRIES=3
[ -e "$DONE" ] && exit 0
[ "$IST_HM" -ge 0545 ] && [ "$IST_HM" -lt 0645 ] || exit 0
[ "$(cat "$TRIES" 2>/dev/null || echo 0)" -lt "$MAX_TRIES" ] || exit 0
echo $(( $(cat "$TRIES" 2>/dev/null || echo 0) + 1 )) > "$TRIES"
find "$STATE_DIR" -name 'claude_market_*' -mtime +7 -delete 2>/dev/null
echo "$(date -Iseconds) start" >> "$LOG"
/opt/homebrew/bin/claude -p "$PROMPT" \
  --model claude-sonnet-5-5 \
  --mcp-config scripts/claude_market_mcp.json --strict-mcp-config \
  --allowedTools mcp__ramboq-research__get_market_inputs mcp__ramboq-research__publish_market_report \
  >> "$LOG" 2>&1
rc=$?
echo "$(date -Iseconds) exit=$rc" >> "$LOG"
[ "$rc" -eq 0 ] && touch "$DONE"
exit $rc
