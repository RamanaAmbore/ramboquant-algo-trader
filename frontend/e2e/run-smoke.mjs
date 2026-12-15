// Runs the Playwright smoke subset listed in e2e/smoke.list.txt on desktop + mobile-portrait.
import { readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const specs = readFileSync(new URL('./smoke.list.txt', import.meta.url), 'utf8')
  .split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
const args = ['playwright', 'test', ...specs,
  '--project=chromium-desktop', '--project=mobile-portrait',
  '--workers=2', '--reporter=list', '--output=/tmp/pw_out_smoke'];
const r = spawnSync('npx', args, { stdio: 'inherit', cwd: new URL('..', import.meta.url).pathname });
process.exit(r.status ?? 1);
