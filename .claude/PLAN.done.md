# Plan: NavStrip P:1/P:2 relabel, Positions-grid Model P&L column, label-popup + breakdown-popup sync

## Context

Investigation found NavStrip's Positions "P" pill has real, pre-existing label inconsistency: P:1 ("Day Market P&L") has no user-visible label on its own element at all (only a generic "Click for account breakdown" tooltip); P:2 ("Day Model P&L") has a native hover-only `title=` tooltip but no click-to-pin popup. The shared group-level "P" InfoHint documents both in one panel. Separately, the value-breakdown popup (`NavBreakdown.svelte`) already has THREE different label registers for the same two metrics that disagree with each other: its own grid uses short names ("Day P&L"/"Model"), its caption uses full old names in one order (Day→P&L→Expiry→Model), and its CSV export uses the same full old names in a DIFFERENT order (Day→Model→P&L→Expiry) that happens to match the grid's order but not the caption's.

Operator's decisions, given directly:
1. Rename P:2's label from "Day Model P&L" to "Model P&L"; rename P:1's from "Day Market P&L" to "Market P&L" (both drop "Day").
2. In the MarketPulse Positions grid, rename the existing "Day P&L" column to "Market P&L", and add a genuinely NEW "Model P&L" column immediately after it (this metric isn't shown in that grid at all today).
3. Add a per-slot label popup (click-to-pin, following the already-proven `InfoHint` `hideButton`+`anchor` pattern used elsewhere for Chase/Draft tooltips) for P:1 and P:2 specifically, since those are the two slots being actively renamed and are today's most asymmetric (P:1 has no exposed label at all).
4. Fix the value-breakdown popup (`NavBreakdown.svelte`) so its grid headers, caption, and CSV export all use the SAME new short labels, in the SAME order as NavStrip's own pill sequence — closing the three-way drift found in the audit.

**Scope discipline applied:** per CLAUDE.md's explicit rule, this plan touches only the two named slots (P:1/P:2) and the one named grid (MarketPulse Positions). It does NOT add new per-slot label popups to P:3/P:4, M, or H (they keep their existing shared group-InfoHint, now just with corrected wording), and does NOT propagate the new Model P&L column to the derivatives Legs grid or PerformancePage — those would be natural follow-ups if wanted, not assumed here. The DTE-slider feature (also discussed this session) is a fully separate plan, not bundled into this one.

## Design

**1. Label text renames** (`frontend/src/lib/PositionStrip.svelte`):
- Group "P" InfoHint panel text (line 836): change `<b>Day Market P&L:</b>` → `<b>Market P&L:</b>` and `<b>Day Model P&L:</b>` → `<b>Model P&L:</b>`, keeping the rest of each explanation sentence as-is.
- P:2's existing `title=` (line 859): `"Day Model P&L — model-derived, F&O only"` → `"Model P&L — model-derived, F&O only"`.
- P:1 gets a NEW explicit label, not just the generic breakdown-click tooltip it has today.

**2. New per-slot label popups for P:1 and P:2.** Follow the `InfoHint` `hideButton` + `anchor` + `bind:open` pattern already proven in `SymbolPanel.svelte` (Chase/Draft tooltips, ~line 2564) — a small, separate trigger element next to each value (not the value itself, so a label click never fires the existing `_openBreakdown` value-popup). Each shows a focused one-slot explanation (reuse the exact wording already in the group InfoHint's panel text for that slot, don't write new copy). The existing group-level "P" InfoHint stays as-is for the pill overall (covers P:3/P:4 too) — the new per-slot popups are additive, for P:1/P:2 specifically, not a replacement.

**3. MarketPulse Positions grid** (`frontend/src/lib/data/pulseColumns.js`):
- Rename the existing `day_pnl` column's `headerName` from `'Day P&L'` to `'Market P&L'` (same field, same data — pure rename, all three sites: positions grid ~line 753, `mkPosSummaryCols` ~line 841, `mkHoldSummaryCols` ~line 872 — confirm during implementation whether Holdings' own Day P&L should also rename, since "Market P&L" is specifically a Positions-side concept per CLAUDE.md's P:1 formula; if Holdings' column is a genuinely different metric, leave its header alone and only rename the Positions-side one).
- Add a NEW column immediately after it: `headerName: 'Model P&L'`, `field: 'model_day_pnl'`. Render the RAW per-row `model_day_pnl` value (null → `'—'`, matching the existing null-guard convention already used for the `model_price` column in this same file) — deliberately NOT the aggregation-layer `modelDayPnlContribution()` F&O-fallback substitution, since that fallback exists specifically to keep the NavStrip P:2 *total* from silently excluding unresolved rows, and presenting a substituted (actually-Market-P&L) value in a cell labeled "Model P&L" would misrepresent what that specific leg's model actually says. State this null-vs-fallback distinction in a one-line code comment at the column definition so a future reader doesn't "fix" it into matching the aggregate by accident.

**4. `NavBreakdown.svelte` — unify grid headers, caption, and CSV to one label set and one order.**
- Grid `_pCols` headerNames (lines ~447, 450): `'Day P&L'` → `'Market P&L'`, `'Model'` → `'Model P&L'`. Order stays as today's already-correct `account → day_pnl → model → lifetime → expiry` (this already matches NavStrip's own P:1→P:2→P:3→P:4 sequence per the investigation — no reordering needed here, just relabeling).
- Caption (`_caption`, line ~602): rewrite to the SAME order as the grid (`Market P&L | Model P&L | P&L (Σ pnl) | Expiry P&L (lognormal projection)`) instead of its current, different order (Day→P&L→Expiry→Model).
- CSV export headers (`_downloadCsv`, lines ~620-626): change `'Day Market P&L'`/`'Day Model P&L'` → `'Market P&L'`/`'Model P&L'`; order already matches the grid (Day→Model→P&L→Expiry), keep that order, just update the two label strings.
- Net effect: grid headers, caption, and CSV headers all read identically and in identical order — the "in sync" requirement, structurally enforced rather than hoped-for.

**Existing e2e tests that pin the OLD strings and WILL need updating as part of this change** (found by the investigation, confirm no others exist via a fresh grep before considering this done): `frontend/e2e/navstrip_theoretical_daypnl_rename.spec.js` (lines ~85, 105, 129 — group InfoHint text, P:2 title, NavBreakdown caption), `frontend/e2e/navbreakdown_daypnl_ssot.spec.js` (lines ~238, 247, 310-312 — grid fieldOrder, CSV header array, CSV header literal). Update these to assert the NEW label strings or add a new dedicated spec if the old one's name no longer fits (e.g. if it's about the end of a rename-in-progress, consider whether to keep it as a regression pin or retire it per CLAUDE.md's established pattern for a completed rename).

## Agents

- **frontend**: Implement all four design points above. Files: `PositionStrip.svelte` (labels + new per-slot InfoHint popups for P:1/P:2 only), `pulseColumns.js` (Positions-grid rename + new Model P&L column), `NavBreakdown.svelte` (grid/caption/CSV label+order unification). Do not touch M/H pill rendering, the derivatives Legs grid, or PerformancePage. Run `cd frontend && npx svelte-check --output machine 2>&1` and confirm clean before reporting done.
- **playwright**: Update the two named e2e spec files to the new label strings/structure; add or extend a spec confirming NavStrip's P:1/P:2 labels, their new label-popups' text, and NavBreakdown's grid/caption/CSV all agree on wording and order for the same live data — the direct "in sync" regression test the operator asked for.
- **backend-test**: Not applicable — this is a frontend-only change (no backend field renamed, `model_day_pnl`/`day_pnl` field names are unchanged, only display labels and one new grid column reading an already-existing backend field).
- **doc**: Update CLAUDE.md's "NavStrip Expiry P&L (PE) pill" / nearby NavStrip-labeling entries and `docs/specs/NAVSTRIP_SPEC.md` (and `docs/specs/PULSE_SPEC.md` if it documents the Positions grid's column set) to reflect the new "Market P&L"/"Model P&L" naming and the new grid column, so these don't go stale the way the pre-existing drift this plan fixes did.

## Tests

- svelte-check: yes
- playwright: yes (the two updated specs + the new sync-regression spec)
- vitest: no (no store/data-layer logic changes — pure label/column-definition changes)

## Commit message

```
fix(navstrip): rename P:1/P:2 to Market P&L / Model P&L, add per-slot label popups, sync NavBreakdown grid/caption/CSV to one label set and order
feat(pulse): add Model P&L column to Positions grid, immediately after the renamed Market P&L column
```

## Done when

- NavStrip's P:1 and P:2 both expose their own label text via a click-to-pin popup (not just a value-click breakdown), reading "Market P&L" / "Model P&L".
- MarketPulse Positions grid shows "Market P&L" (renamed) immediately followed by a new "Model P&L" column, the latter showing the raw per-row `model_day_pnl` (null-guarded, never the aggregate's F&O fallback value).
- NavBreakdown's grid headers, caption, and CSV export headers are byte-identical in wording and order for the P-slot's four metrics.
- Updated e2e specs green; svelte-check 0 errors.
