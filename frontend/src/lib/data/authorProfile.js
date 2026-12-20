// authorProfile.js — SSOT for the platform architect's name, credentials and
// roles. Every surface that names him (public About text + JSON-LD, the algo
// About page /showcase, both footers, the landing trust strip) imports from
// here; a Vitest (authorProfile.test.js) pins the exact strings and fails if a
// route hand-types a credential or a spaced form of the name.
//
// Operator copy rules (do not relax):
//   - name is always 'Ramana R. Ambore, FRM'; never "founder" (Haritha Chikile
//     is the founder of RamboQuant LLP), never "designated partner", and no
//     wording that says he trades: platform development, AI-augmented, built
//     with Claude Code.
//   - credential ORDER is part of the contract (see CREDENTIALS).

export const AUTHOR_NAME = 'Ramana R. Ambore, FRM';

/** Ordered credentials. `full` is the long wording, `chip` the compact label
 *  for tight strips, `detail` (optional) the dated/qualified form used in
 *  prose and JSON-LD. */
export const CREDENTIALS = [
  { key: 'frm',      full: 'FRM',                                           chip: 'FRM',            detail: 'FRM (GARP, 2022)' },
  { key: 'cfa',      full: 'CFA Level 3 candidate',                         chip: 'CFA L3 (cand.)', detail: 'CFA Level 3 candidate' },
  { key: 'ccap',     full: 'Claude Certified Architect Professional (CCAP)', chip: 'CCAP' },
  { key: 'pgcbm',    full: 'PGCBM (XLRI)',                                  chip: 'PGCBM (XLRI)' },
  { key: 'mcs',      full: "Master's Computer Science",                     chip: 'M.S. CS' },
  { key: 'sixsigma', full: 'Six Sigma Green Belt',                          chip: 'Six Sigma GB' },
  { key: 'db2',      full: 'IBM Certified DB2 DBA',                         chip: 'IBM DB2 DBA' },
  { key: 'java',     full: 'Sun Certified Java Programmer',                 chip: 'Sun Java' },
];

/** How many credentials the compact public trust strips show. */
export const STRIP_COUNT = 5;

export const AUTHOR_ROLES = {
  dayJob:   { title: 'Principal System Analyst', org: 'Fidelity Investments', years: 19 },
  platform: { title: 'Platform Architect & Quantitative Developer', org: 'RamboQuant LLP' },
};

const _join = (list, sep) => list.join(sep);

/** Full credentials, dot-separated (algo About hero). */
export const credentialsFullText = () => _join(CREDENTIALS.map((c) => c.full), ' · ');

/** Compact chips for the first STRIP_COUNT credentials (landing + About strips). */
export const stripChipsText = () =>
  _join(CREDENTIALS.slice(0, STRIP_COUNT).map((c) => c.chip), ' · ');

/** Prose list, comma-separated, using the detailed form where one exists. */
export const credentialsProse = () =>
  _join(CREDENTIALS.map((c) => c.detail || c.full), ', ');

/** schema.org `hasCredential` values. */
export const credentialsJsonLd = () => CREDENTIALS.map((c) => c.detail || c.full);
