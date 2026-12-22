/**
 * Full mocked environment for the chart-bearing pages (/charts, /dashboard,
 * /admin/derivatives, /admin/execution). One call installs every feed those
 * pages read, then signs in through the cached fixture login, so specs assert
 * rendered chart output without live market data or a broker session.
 */

import { loginAsAdmin } from './auth.js';
import { mockChartApis, mockChartShell } from './chartMocks.js';
import { mockPulseEnv } from './pulseEnv.js';
import { mockDerivativesApi } from './derivMock.js';
import { mockDashboardCharts } from './dashboardChartsMock.js';
import { mockPnlRange } from './pnlRangeMock.js';

/**
 * @param {import('@playwright/test').Page} page
 * @returns {Promise<void>}
 */
export async function mockChartPageEnv(page) {
  await mockChartShell(page);
  await mockChartApis(page);
  await mockPulseEnv(page);
  await mockDerivativesApi(page);
  await mockDashboardCharts(page);
  await mockPnlRange(page);
  await loginAsAdmin(page);
}
