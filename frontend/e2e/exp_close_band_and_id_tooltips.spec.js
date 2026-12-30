/**
 * exp_close_band_and_id_tooltips.spec.js
 *
 * issue 179 — the Exp Close and Paired grids carry no labels: the band
 * headers, the C1/N1 id chips, their tooltips and the order-status chip this
 * spec used to cover are gone. It now guards that they do not come back.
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

for (const [name, pattern] of /** @type {const} */ ([
  ['band header', /expiry-band-(header|pill|label|hint|count)/],
  ['id chip', /expiry-id-chip|_closeId/],
  ['order status chip', /expiry-ord|ORDER_STATUS_LABEL/],
  ['tooltip popup', /InfoHint/],
  ['reason text', /data-expiry-reason|_reason/],
])) {
  test(`CandidateLegRow has no ${name}`, () => {
    expect(fs.readFileSync(SRC_PATH, 'utf8')).not.toMatch(pattern);
  });
}
