/**
 * Expiry date for mocked F&O contracts. A fixed literal (e.g. 2026-12-31)
 * expires, and the page then filters the contract out as delisted. Computed
 * three calendar years ahead so the mock stays listed for years.
 * 26-Dec is a plain trading-calendar-neutral date for mock purposes.
 */
export const FUTURE_EXPIRY = `${new Date().getFullYear() + 3}-12-26`;
