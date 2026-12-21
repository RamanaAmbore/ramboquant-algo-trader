// Dev-only live specs (*.live.spec.js): real backend state, never in the gate.
// Run with `npm run test:e2e:live`. Inherits everything from playwright.config.js
// except the testIgnore that keeps these specs out of the default run.
import { defineConfig } from '@playwright/test';
import base from './playwright.config.js';

export default defineConfig({
  ...base,
  testIgnore: [],
  testMatch: ['**/*.live.spec.js'],
});
