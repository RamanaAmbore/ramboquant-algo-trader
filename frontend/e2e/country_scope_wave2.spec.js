/**
 * country_scope_wave2.spec.js — country selector on brokers form/table,
 * ChartWorkspace, AddToPulseModal and history. Source-structure assertions
 * (repo norm, no live harness for admin brokers).
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import path from 'path';

const DIR = import.meta.dirname ?? new URL('.', import.meta.url).pathname;
const rd = (p) => readFileSync(path.resolve(DIR, '../src', p), 'utf-8');

test.describe('country scope wave 2 — structure', () => {
  const brokers = rd('routes/(algo)/admin/brokers/+page.svelte');
  test('brokers: form field uses local form.country (not the global scope), default IN', () => {
    expect(brokers).toMatch(/<CountrySelect value=\{form\.country \|\| 'IN'\}/);
    expect(brokers).toMatch(/onValueChange=\{\(v\) => \(form\.country = v\)\}/);
    expect(brokers).not.toMatch(/countryScope/);
    expect(brokers).toMatch(/broker_id: 'zerodha_kite', country: 'IN'/);
    expect(brokers).toMatch(/country:\s+row\.country \|\| 'IN'/);
  });
  test('brokers: country sent in create and PATCH payloads', () => {
    const edit = brokers.slice(brokers.indexOf('function _buildEditPayload'), brokers.indexOf('function _buildCreatePayload'));
    const create = brokers.slice(brokers.indexOf('function _buildCreatePayload'), brokers.indexOf('async function save'));
    expect(edit).toMatch(/country: form\.country \|\| 'IN'/);
    expect(create).toMatch(/country:\s+form\.country \|\| 'IN'/);
  });
  test('brokers: Country column header + cell in the accounts table', () => {
    expect(brokers).toMatch(/<th>Broker<\/th>\s*<th>Country<\/th>/);
    expect(brokers).toMatch(/data-testid="broker-country-cell">\{row\.country \|\| 'IN'\}/);
  });

  const cw = rd('lib/ChartWorkspace.svelte');
  test('chart: selector in picker bar (hidden when compact+no header) and array filter', () => {
    const pickerStart = cw.indexOf('class="cw-picker"');
    const sel = cw.indexOf('<CountrySelect />');
    expect(sel).toBeGreaterThan(pickerStart);
    expect(cw).toMatch(/\{#if !compact \|\| showHeader\}\s*<div class="cw-picker"/);
    expect(cw).toMatch(/exchangeFilter=\{_countryExchanges\}/);
    expect(cw.match(/<CountrySelect/g).length).toBe(1);
  });
  test('chart: SymbolPanel embed is compact + showHeader=false, so no duplicate', () => {
    const sp = rd('lib/SymbolPanel.svelte');
    const i = sp.indexOf('<ChartWorkspace');
    const tag = sp.slice(i, sp.indexOf('/>', i));
    expect(tag).toMatch(/compact=\{true\}/);
    expect(tag).toMatch(/showHeader=\{false\}/);
  });

  const pulse = rd('lib/AddToPulseModal.svelte');
  test('add-to-pulse: selector beside Type select, exchange array filter', () => {
    expect(pulse).toMatch(/<CountrySelect \/>[\s\S]*ariaLabel="Type"/);
    expect(pulse).toMatch(/exchangeFilter=\{countryScope\.selected === COUNTRY_ALL \? 'ALL' : exchangesForCountry\(countryScope\.selected\)\}/);
  });

  const hist = rd('routes/(algo)/admin/history/+page.svelte');
  test('history: selector before both account multiselects; options country-filtered', () => {
    expect(hist.match(/<CountrySelect \/>/g).length).toBe(2);
    expect(hist).toMatch(/<CountrySelect \/>\s*<span class="hist-picker-lbl">Account<\/span>/);
    expect(hist).toMatch(/filterAccountsByCountry\(/);
  });
});
