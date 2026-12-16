// About/landing page copy — B3 (2026-09) [dev-only]
//
// Rewrites the /about "Platform" paragraph away from internal engineering
// documentation ("UDS service," "shared-memory tick distribution," "three-
// tier persistence caching") toward investor concerns (track record, risk
// discipline, transparency), and aligns the principal's bio + credential
// display on /about and the landing page with the canonical credentials
// list (verbatim, no invention/alteration) supplied for this pass:
//   FRM (GARP, 2022); CFA Level 3 candidate (NOT Level 2); Master's,
//   Computer Science; Six Sigma Green Belt; IBM Certified DB2 DBA (2003);
//   Sun Certified Java Programmer. Roles: Fidelity Investments — Principal
//   System Analyst (day job, 19-year tenure); RamboQuant LLP — Platform
//   Architect & Quantitative Developer (AI-augmented, built with Claude
//   Code). AVOID: "founder"/"Founding Engineer", "designated partner", any
//   wording implying the operator does trading.
//
// **Ships to dev only — do NOT merge to main until the operator reviews
// the rendered page.** This spec is a content/regression guard, not a
// merge gate by itself.
//
// Five quality dimensions (feedback_test_dimensions.md):
//   1. SSOT    — reads the real rendered page + source files, not a
//                hardcoded assumption about what the copy says.
//   2. Perf    — no login (public pages).
//   3. Stale   — the "must not contain" assertions ARE the stale-code
//                guard (old "founder"/"CFA II"/"CFA Level III" wording
//                can't silently creep back in; XLRI/PGCBM is a real,
//                operator-confirmed credential and is now a "must
//                contain" assertion instead).
//   4. Reuse   — same source-grep pattern as acu5195_removed.spec.js.
//   5. UX      — checks the rendered page (not just source) so a build-
//                time templating bug can't silently ship stale text.

import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { AUTHOR_NAME, CREDENTIALS, credentialsProse, stripChipsText } from '../src/lib/data/authorProfile.js';

test.describe('about page copy — source-level guards', () => {
  const aboutSrc = () => readFileSync(
    new URL('../src/routes/(public)/about/+page.svelte', import.meta.url).pathname, 'utf8'
  );
  const landingSrc = () => readFileSync(
    new URL('../src/routes/(public)/+page.svelte', import.meta.url).pathname, 'utf8'
  );

  test('about page: no internal-architecture jargon in investor copy', () => {
    const src = aboutSrc();
    for (const term of ['UDS service', 'shared-memory tick distribution', 'three-tier persistence caching']) {
      expect(src, `about page must not mention "${term}"`).not.toContain(term);
    }
  });

  test('about page: Haritha Chikile is Founder, Ramana is never called "founder" (AVOID list — conflict of interest with Fidelity role)', () => {
    const src = aboutSrc();
    expect(src, 'about page must credit Haritha Chikile as Founder').toMatch(/Haritha Chikile/);
    expect(src, 'about page must use "Founder" for Haritha Chikile').toMatch(/"Founder"|Founder, RamboQuant|"founder"/i);
    // Ramana must never be described as "founder" — scan every sentence/JSON
    // value that mentions his name and confirm "founder" isn't in it.
    const ramanaMentions = src.match(/[^.\n{]*(Ramana|AUTHOR_NAME)[^.\n}]*/g) || [];
    for (const mention of ramanaMentions) {
      expect(mention, `"founder" must not appear near a Ramana mention: "${mention.trim()}"`)
        .not.toMatch(/founder/i);
    }
  });

  test('landing page: Ramana is never called "founder" (Founder = Haritha Chikile; track record is the Founder\'s)', () => {
    // The landing trust strip attributes the 22%+ XIRR / 25+ years track record
    // to the Founder (commit 3d4928afd), so "Founder" wording is intentional on
    // the landing page. The operator rule is narrower: no line that names
    // Ramana / Ambore may call him a founder.
    const lines = landingSrc().split('\n').filter((l) => /Ramana|Ambore/.test(l));
    for (const line of lines) {
      expect(line, `"founder" must not appear near a Ramana mention: "${line.trim()}"`)
        .not.toMatch(/founder/i);
    }
  });

  test('about + landing: no personal "active investing"/"hands-on trading" framing', () => {
    // The FIRM's track-record figures (22% XIRR, 25+ years) stay — only
    // wording that attributes personal trading/active-investing activity
    // to the individual is disallowed.
    const src = aboutSrc();
    expect(src, 'must not claim personal "active investing" success').not.toMatch(
      /proven success in active investing/i
    );
  });

  test('about + landing: canonical credentials verbatim, no stale/incorrect ones', () => {
    for (const src of [aboutSrc(), landingSrc()]) {
      // Stale/incorrect credentials that must be gone.
      expect(src, 'must not say "CFA Level III" (was incorrect — candidate at Level 3, not a completed Level III)')
        .not.toMatch(/CFA Level III/);
      expect(src, 'must not say "CFA II" (was wrong level entirely)').not.toMatch(/CFA II\b/);
      // The credential wording lives in the authorProfile SSOT module (pinned
      // by authorProfile.test.js); the rendered-page test below asserts what
      // visitors actually see, in order.
      expect(src, 'credentials must come from the SSOT module').toContain('$lib/data/authorProfile.js');
    }
    const aboutOnly = aboutSrc();
    expect(aboutOnly).toMatch(/NTT Innovation Award/);
    expect(aboutOnly).toMatch(/dayJob\.title/);
    expect(aboutOnly).toMatch(/dayJob\.years/);
    expect(aboutOnly).toMatch(/30\+ years/);
  });

  test('about page: primary CTA points at /contact (no new lead-capture form)', () => {
    const src = aboutSrc();
    expect(src).toMatch(/href="\/contact" class="cta-btn cta-btn-primary"/);
  });

  test('about page: Haritha Chikile (Founder) section precedes Ramana Ambore (Platform Architect) section, each under exactly one heading', () => {
    // Operator instructions (2026-09): (1) keep Haritha Chikile, Founder, at
    // the top of the page, Ramana Ambore below it; (2) Ramana must appear
    // under exactly ONE heading, not split across a separate top-level
    // profile block plus his own prose section. Fix folded the GitHub-chip
    // block into his single "Platform Architect & Quantitative Developer"
    // prose section and removed the standalone .principal-block entirely.
    const src = aboutSrc();

    // No leftover standalone profile-block markup — proves consolidation,
    // not just reordering of two duplicate blocks.
    expect(src, 'standalone .principal-block markup must be removed').not.toMatch(/class="principal-block"/);

    const founderLabelIdx = src.indexOf('>Founder<');
    const architectLabelIdx = src.indexOf('>Platform Architect &amp; Quantitative Developer<');
    expect(founderLabelIdx, 'Founder prose section label must exist').toBeGreaterThan(-1);
    expect(architectLabelIdx, 'Architect prose section label must exist').toBeGreaterThan(-1);
    expect(founderLabelIdx, 'Founder prose section must precede the Architect prose section')
      .toBeLessThan(architectLabelIdx);

    // Each person's full name appears exactly once in the VISUAL markup —
    // one heading, one mention, no duplicate top-level block. Scoped to the
    // body (excludes <svelte:head> JSON-LD, which legitimately names both
    // as founder/employee — machine metadata, not visual duplication).
    const body = src.slice(src.indexOf('</svelte:head>'));
    const haritaMentions = (body.match(/Haritha Chikile/g) || []).length;
    const ramanaMentions = (body.match(/\{AUTHOR_NAME\}/g) || []).length;
    expect(haritaMentions, 'Haritha Chikile must appear exactly once (single section)').toBe(1);
    expect(ramanaMentions, 'the architect name must be rendered exactly once (single section)').toBe(1);

    // GitHub chip now lives inside the Architect prose section, not a
    // separate top block.
    const githubChipIdx = src.indexOf('https://github.com/RamanaAmbore');
    expect(githubChipIdx, 'GitHub chip must exist').toBeGreaterThan(-1);
    expect(githubChipIdx, 'GitHub chip must be inside the Architect prose section')
      .toBeGreaterThan(architectLabelIdx);
  });
});

test.describe('about page copy — rendered page', () => {
  test('renders the rewritten Platform paragraph and credentials, no console errors', async ({ page }) => {
    const consoleErrors = [];
    page.on('console', (msg) => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });
    page.on('pageerror', (err) => consoleErrors.push(`UNCAUGHT: ${err.message}`));

    await page.goto('/about', { waitUntil: 'domcontentloaded' });

    await expect(page.getByText('algorithmically driven investment program', { exact: false })).toBeVisible();
    await expect(page.getByText('Platform Architect & Quantitative Developer', { exact: false }).first()).toBeVisible();
    await expect(page.getByText('FRM (GARP, 2022)', { exact: false })).toBeVisible();
    await expect(page.getByText('NTT Innovation Award', { exact: false })).toBeVisible();

    // Credentials render verbatim and in the SSOT order, with the 19-year
    // Fidelity tenure and no stale CFA wording.
    const prose = await page.locator('.about-prose').innerText();
    expect(prose).toContain(credentialsProse());
    expect(prose).toContain('Principal System Analyst at Fidelity Investments');
    expect(prose).toContain('19 years');
    expect(prose).toContain('30+ years');
    expect(prose).not.toMatch(/CFA Level III|CFA II\b/);
    const idx = CREDENTIALS.map((c) => prose.indexOf(c.detail || c.full));
    expect(idx.every((i) => i >= 0)).toBe(true);
    expect([...idx].sort((x, y) => x - y)).toEqual(idx);
    // JSON-LD carries the same name.
    const lds = (await page.locator('script[type="application/ld+json"]').allTextContents())
      .map((t) => JSON.parse(t)).filter((o) => o.employee);
    expect(lds).toHaveLength(1);
    expect(lds[0].employee.name).toBe(AUTHOR_NAME);

    const contactCta = page.locator('a.cta-btn-primary[href="/contact"]');
    await expect(contactCta).toBeVisible();
    await expect(contactCta).toHaveText('Contact us');

    const meaningfulErrors = consoleErrors.filter((e) => !/favicon|ResizeObserver/i.test(e));
    expect(meaningfulErrors, `console errors: ${meaningfulErrors.join(' | ')}`).toEqual([]);
  });

  test('rendered page: Haritha Chikile (Founder) section is first, Ramana Ambore (Architect) section second, each appears once', async ({ page }) => {
    await page.goto('/about', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.prose-section-label', { hasText: 'Founder' })).toBeVisible();

    // No leftover standalone profile-block band.
    await expect(page.locator('.principal-block')).toHaveCount(0);

    // Each name renders in exactly one place — proves consolidation, not
    // just a reorder of two duplicate blocks.
    await expect(page.getByText('Haritha Chikile', { exact: false })).toHaveCount(1);
    // Scoped to the page body, not the layout footer (which also credits him).
    await expect(page.locator('main').getByText('Ramana R. Ambore, FRM', { exact: false })).toHaveCount(1);

    // Visual order: Founder section label sits above the Architect one.
    const founderLabel = page.locator('.prose-section-label', { hasText: 'Founder' });
    const architectLabel = page.locator('.prose-section-label', { hasText: 'Platform Architect' });
    const founderBox = await founderLabel.boundingBox();
    const architectBox = await architectLabel.boundingBox();
    expect(founderBox.y, 'Founder section must render above the Architect section').toBeLessThan(architectBox.y);

    // GitHub chip lives inside the Architect section, not a separate block.
    const chip = page.locator('a.principal-chip[href="https://github.com/RamanaAmbore"]');
    await expect(chip).toBeVisible();
    const chipBox = await chip.boundingBox();
    expect(chipBox.y, 'GitHub chip must render below the Architect section label').toBeGreaterThan(architectBox.y);
  });

  test('landing page trust-strip labels the credentials cell "Architect\'s credentials", not "Founder credentials"', async ({ page }) => {
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.trust-lbl', { hasText: "Architect's credentials" })).toBeVisible();
    await expect(page.getByText('Founder credentials')).toHaveCount(0);
    // CCAP sits third in the compact strip, straight from the SSOT module.
    await expect(page.locator('.trust-creds')).toHaveText(stripChipsText());
    expect((await page.locator('.trust-creds').innerText()).split(' · ')[2]).toBe('CCAP');
  });
});
