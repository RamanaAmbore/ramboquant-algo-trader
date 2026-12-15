import { describe, it, expect } from 'vitest';
import {
  countryForExchange, currencyForExchange, exchangesForCountry, countriesAvailable,
  accountCountry, rowInCountry, filterAccountsByCountry, isCashExchange, kindExchangeFallback,
} from '$lib/data/countryMath.js';

const ACCTS = [{ account_id: 'A1', country: 'IN' }, { account_id: 'U1', country: 'US' }, { account_id: 'N1' }];

describe('countryMath', () => {
  it('maps exchanges to IN/INR and tolerates unknown', () => {
    expect(countryForExchange('mcx')).toBe('IN');
    expect(currencyForExchange('NSE')).toBe('INR');
    expect(countryForExchange('ZZZ')).toBe('IN');
    expect(currencyForExchange(undefined)).toBe('INR');
  });
  it('exchangesForCountry', () => {
    expect(exchangesForCountry('IN')).toEqual(['NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'BCD', 'MCX', 'NCO']);
    expect(exchangesForCountry('ALL')).toHaveLength(8);
    expect(exchangesForCountry('US')).toEqual([]);
  });
  it('countriesAvailable is never empty', () => {
    expect(countriesAvailable()).toEqual(['IN']);
  });
  it('accountCountry defaults to IN', () => {
    expect(accountCountry('U1', ACCTS)).toBe('US');
    expect(accountCountry('N1', ACCTS)).toBe('IN');
    expect(accountCountry('nope', ACCTS)).toBe('IN');
    expect(accountCountry('A1', undefined)).toBe('IN');
  });
  it('rowInCountry: account first, exchange next, IN last; ALL matches all', () => {
    expect(rowInCountry({ account: 'U1', exchange: 'NSE' }, 'US', ACCTS)).toBe(true);
    expect(rowInCountry({ account: 'U1', exchange: 'NSE' }, 'IN', ACCTS)).toBe(false);
    expect(rowInCountry({ account: 'zz', exchange: 'MCX' }, 'IN', ACCTS)).toBe(true);
    expect(rowInCountry({}, 'IN', [])).toBe(true);
    expect(rowInCountry({}, 'US', [])).toBe(false);
    expect(rowInCountry({ account: 'U1' }, 'ALL', ACCTS)).toBe(true);
  });
  it('filterAccountsByCountry', () => {
    expect(filterAccountsByCountry(['A1', 'U1', 'N1'], 'IN', ACCTS)).toEqual(['A1', 'N1']);
    expect(filterAccountsByCountry(['A1', 'U1'], 'ALL', ACCTS)).toEqual(['A1', 'U1']);
  });
  it('isCashExchange', () => {
    expect(['NSE', 'BSE'].every(isCashExchange)).toBe(true);
    expect(['NFO', 'MCX', 'XXX'].some(isCashExchange)).toBe(false);
  });
  it('kindExchangeFallback pins pre-registry outputs', () => {
    expect(kindExchangeFallback(true, '')).toEqual(['NSE', 'BSE']);
    expect(kindExchangeFallback(false, 'CE')).toEqual(['NFO', 'BFO']);
    expect(kindExchangeFallback(false, 'PE')).toEqual(['NFO', 'BFO']);
    expect(kindExchangeFallback(false, 'FUT')).toEqual(['NFO', 'BFO', 'MCX', 'CDS']);
    expect(kindExchangeFallback(false, '')).toEqual(['NSE', 'BSE', 'NFO', 'BFO', 'MCX', 'CDS']);
  });
});
