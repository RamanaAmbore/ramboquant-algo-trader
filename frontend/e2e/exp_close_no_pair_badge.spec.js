/**
 * exp_close_no_pair_badge.spec.js
 *
 * The auto-pair St badge (P1/P2/GTT/orphan) was first removed from Exp Close,
 * and with issue 179 from Paired as well: no derivatives grid row carries it.
 */

import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';

const SRC_PATH = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte'
);

test('CandidateLegRow: no St-column cell or badge', () => {
  const src = fs.readFileSync(SRC_PATH, 'utf8');
  expect(src).not.toMatch(/positionStateBadge/);
  expect(src).not.toMatch(/<span class="cand-state-cell/);
  expect(src).not.toMatch(/cand-state-badge-btn/);
});

test('CandidateLegRow: tags and chips are limited to the Legs view', () => {
  const src = fs.readFileSync(SRC_PATH, 'utf8');
  expect(src).toContain("{#if legsTab === 'legs' && c.kind === 'eq'}");
  expect(src).toContain("{#if legsTab === 'legs' && c._provisional}");
  expect(src).toContain("{:else if legsTab === 'legs' && c._draft_store}");
});
