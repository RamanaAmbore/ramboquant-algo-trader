/**
 * exp_close_band_and_id_tooltips.spec.js
 *
 * issue 179 — the Exp Close and Paired grids have bucket headings and plain
 * C1/N1 labels. The old per-row band header, its tooltips and the
 * order-status chip this spec used to cover must not come back.
 */

import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';

const SRC_PATH = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte'
);

function readSrc() {
  return fs.readFileSync(SRC_PATH, 'utf8');
}

test('CandidateLegRow renders the pair labels outside the Legs view', () => {
  expect(readSrc()).toContain("{#if legsTab !== 'legs'}<PairLabels closeId={c._closeId} netId={c._netId} reason={c._reason} />{/if}");
});

for (const [name, pattern] of /** @type {const} */ ([
  ['band header', /expiry-band-(header|pill|label|hint|count)/],
  ['id chip', /expiry-id-chip/],
  ['order status chip', /expiry-ord|ORDER_STATUS_LABEL/],
  ['tooltip popup', /InfoHint/],
  ['reason text on the row', /data-expiry-reason|title=\{[^}]*_reason/],
])) {
  test(`CandidateLegRow has no ${name}`, () => {
    expect(fs.readFileSync(SRC_PATH, 'utf8')).not.toMatch(pattern);
  });
}
