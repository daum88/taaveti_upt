import { createActivity } from './modules/activity.js';
import { createAgentDrawer } from './modules/agent-drawer.js';
import { registerChartZoom, replaceChart } from './modules/charts.js';
import { startDelegatedActions } from './modules/delegated-actions.js';
import { createLeaderboard } from './modules/leaderboard.js';
import { createPortfolioValueChart } from './modules/portfolio-value-chart.js';
import {
  $, badgeFor, cls, escapeHtml, fmt$, fmtPct, fmtQty, formatChartTimestamp,
  initials, renderHtml, transactionClass,
} from './modules/presentation.js';
import { createReports } from './modules/reports.js';
import { snapshot } from './snapshot.js';

const requestJson = async (path, { method = 'GET' } = {}) => {
  if (method !== 'GET') throw new Error('This snapshot is read-only.');
  const url = new URL(path, 'https://offline.invalid');
  if (url.pathname === '/api/leaderboard') return snapshot.leaderboard;
  if (url.pathname === '/api/portfolio-history') return snapshot.portfolio_history;
  if (url.pathname === '/api/transactions') return snapshot.transactions;
  const detail = /^\/api\/agent-detail\/([^/]+)$/.exec(url.pathname);
  if (detail) return snapshot.details[decodeURIComponent(detail[1])];
  const decisions = /^\/api\/agents\/([^/]+)\/decisions$/.exec(url.pathname);
  if (decisions) {
    const items = snapshot.decisions[decodeURIComponent(decisions[1])] || [];
    const beforeId = url.searchParams.get('before_id');
    const limit = Number(url.searchParams.get('limit') || 10);
    return items.filter(item => beforeId === null || item.id < Number(beforeId)).slice(0, limit);
  }
  throw new Error('This data is not included in the offline snapshot.');
};

registerChartZoom();

const portfolioChart = createPortfolioValueChart({
  canvas: $('lbChart'),
  controls: {
    player: $('lb-chart-player'),
    legend: $('lb-chart-legend'),
    summary: $('lb-chart-summary'),
    ranges: [...document.querySelectorAll('[data-lb-chart-range]')],
    reset: $('lb-chart-reset'),
    description: $('lb-chart-description'),
    hint: $('lb-chart-hint'),
    status: $('lb-chart-status'),
    retry: $('lb-chart-retry'),
    announcer: $('lb-chart-announcements'),
  },
  formatTimestamp: formatChartTimestamp,
  formatMoney: fmt$,
  now: () => new Date(snapshot.captured_at).valueOf(),
});

const leaderboard = createLeaderboard({
  requestJson, element: $, renderHtml, escapeHtml, fmt$, fmtPct, cls, initials,
  badgeFor, portfolioChart, getDecisionBatchStatus: () => null,
});

const drawer = createAgentDrawer({
  requestJson, element: $, renderHtml, escapeHtml, fmt$, fmtPct, fmtQty, cls, badgeFor,
  transactionClass, formatChartTimestamp, replaceChart,
  getDecisionBatchStatus: () => null,
  renderTradeTab: () => {},
  isTradeUser: () => false,
  readOnly: true,
});

const activity = createActivity({
  requestJson, element: $, renderHtml, escapeHtml, fmt$, fmtQty, cls, transactionClass,
});

const reports = createReports({
  requestJson, element: $, renderHtml, escapeHtml, fmt$, fmtPct, cls, replaceChart,
  readOnly: true,
});

function showReport() {
  const report = snapshot.reports[$('report-account').value]?.[$('report-month').value];
  renderHtml($('report-body'), '');
  if (report) {
    reports.render(report);
    $('report-status').textContent = 'Saved monthly report · no live calculation or AI generation.';
  } else {
    $('report-status').textContent = 'No saved report for this selection.';
  }
}

renderHtml($('report-account'), snapshot.report_accounts.map(account =>
  `<option value="${Number(account.user_id)}">${escapeHtml(account.display_name)}${account.is_benchmark ? ' (benchmark)' : ''}</option>`
).join(''));
renderHtml($('report-month'), [...snapshot.report_months].reverse().map(month =>
  `<option value="${escapeHtml(month)}">${escapeHtml(month)}</option>`
).join(''));

function showView(name) {
  if (!['leaderboard', 'activity', 'reports'].includes(name)) return;
  for (const [view, nav] of [['leaderboard', 'lb'], ['activity', 'act'], ['reports', 'reports']]) {
    $(`view-${view}`).hidden = view !== name;
    $(`nav-${nav}`).classList.toggle('active', view === name);
  }
  if (name === 'activity') activity.load();
  if (name === 'reports') showReport();
}

function closeStockDrawer() {
  $('stock-overlay').classList.remove('open');
  $('stock-drawer').classList.remove('open');
}

function openPlayer(username) {
  closeStockDrawer();
  drawer.openDrawer(username);
}

function openTicker(ticker) {
  const holders = Object.values(snapshot.details).flatMap(detail =>
    (detail.portfolio.holdings || []).filter(holding => holding.ticker === ticker)
      .map(holding => ({ detail, holding }))
  );
  const trades = snapshot.transactions.filter(trade => trade.ticker === ticker);
  $('s-name').textContent = ticker;
  $('s-sub').textContent = 'Saved holdings and activity · no live market lookup';
  renderHtml($('stock-body'), `
    <div class="section-title">Current holders (${holders.length})</div>
    ${holders.length ? `<table class="mini-table"><thead><tr><th>Player</th><th class="num">Qty</th><th class="num">Saved price</th><th class="num">Value</th></tr></thead><tbody>
      ${holders.map(({ detail, holding }) => `<tr>
        <td><button class="ticker-link" data-action="open-drawer" data-arg="${escapeHtml(detail.username)}">${escapeHtml(detail.display_name || detail.username)}</button></td>
        <td class="num">${fmtQty(holding.quantity)}</td><td class="num">${fmt$(holding.current_price)}</td><td class="num">${fmt$(holding.market_value)}</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="loading">No open positions in this snapshot.</div>'}
    <div class="section-title">Saved trades (${trades.length})</div>
    ${trades.length ? trades.map(trade => `<div class="history-item">
      <div class="history-summary"><span class="txn-type ${transactionClass(trade.transaction_type)}">${escapeHtml(trade.transaction_type)}</span>
      <span>${escapeHtml(trade.username)}</span><span class="detail-meta">${fmtQty(trade.quantity)} @ ${fmt$(trade.price_per_share)}</span>
      <span class="history-total">${fmt$(trade.total_value)}</span></div>
      <div class="detail-meta history-time">${escapeHtml(formatChartTimestamp(trade.executed_at))}</div>
      ${trade.llm_reasoning ? `<details><summary>Why</summary><div class="reason">${escapeHtml(trade.llm_reasoning)}</div></details>` : ''}
    </div>`).join('') : '<div class="loading">No saved trades.</div>'}
  `);
  $('stock-overlay').classList.add('open');
  $('stock-drawer').classList.add('open');
}

startDelegatedActions({
  clickActions: {
    'show-view': showView,
    'open-drawer': openPlayer,
    'close-drawer': drawer.closeDrawer,
    'show-tab': drawer.showTab,
    'set-history-filter': drawer.setHistFilter,
    'load-more-decisions': drawer.loadMoreDecisions,
    'reset-lb-chart-zoom': portfolioChart.resetView,
    'open-drawer-ticker': openTicker,
    'close-stock-drawer': closeStockDrawer,
  },
  changeActions: { 'saved-report': showReport },
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    closeStockDrawer();
    drawer.closeDrawer();
  }
});

leaderboard.load().catch(error => {
  $('lb-chart-status').textContent = `Snapshot could not be displayed: ${error.message}`;
});
