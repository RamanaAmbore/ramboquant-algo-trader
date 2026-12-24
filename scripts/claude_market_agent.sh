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
IST_DATE=$(TZ=Asia/Kolkata date +%F); IST_HM=$(TZ=Asia/Kolkata date +%H%M)
DONE="/tmp/claude_market_done_$IST_DATE"
[ -e "$DONE" ] && exit 0
[ "$IST_HM" -ge 0545 ] || exit 0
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
