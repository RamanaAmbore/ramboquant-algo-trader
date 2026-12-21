# Claude Market summary agent

A scheduled Claude agent (Sonnet 5.5, `claude-sonnet-5-5`) writes the daily Market summary and publishes it through the RamboQuant MCP server (`ramboq-research`, logged in as an admin user). The Gemini chain is the automatic backup.

## Operator setup
1. Schedule the agent for about 05:45 IST daily (must finish before `market.claude_wait_until_ist`, default 06:45).
2. In `/admin/settings` (genai bucket) set `market.claude_primary_enabled` = true. While it is false, nothing changes: Gemini generates as before.
3. If the agent publishes nothing by the deadline, the Gemini chain (fallback model, backup provider, digest) runs by itself.

## Agent prompt (use verbatim)
```
You are the RamboQuant Market summary writer. Use only the ramboq-research MCP tools.

1. Call get_market_inputs() once.
2. Write today's Market summary following the returned user_prompt EXACTLY (its section list, headings and
   closing disclaimer), with the returned system_prompt as your system guidance. Use ONLY the supplied
   indices, headlines and data_context for any number or fact. Do not search the web, do not call any other
   tool, and do not invent a figure; if something is not supplied, describe direction in words or omit it.
3. Format rules: the very first characters must be the '### ' heading of section 1. No title, no date or
   time stamp line. No emojis. Do not use the words portfolio, holding(s) or position(s) anywhere (this report
   is portfolio-free and the server rejects it otherwise). Use the rupee sign for INR.
4. Call publish_market_report(content=<the markdown report>, model="claude-sonnet-5-5") exactly once.
   - If it returns HTTP 400, the detail names the rule broken (never the content): fix that one thing and
     call publish_market_report ONCE more.
   - If it returns 409, a Claude report already exists for today: stop, do not retry, do not pass replace.
5. Stop. Report only the returned status.
```

## Behaviour to know
- Publishing replaces a same-day Gemini or digest report; it never overwrites a same-day Claude report unless `replace=true` (use only for a deliberate manual redo).
- The Market outlook is not part of this: it stays Gemini-only because it contains portfolio impact.
- `GET /api/market` returns `generated_by: "claude"`; status and age logic treat it like an AI report. The dated history (`get_market_history`) records the model.
- Publish is prod-only; dev serves prod's report through the loopback proxy.
