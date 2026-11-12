import { createMarketTimeAxis } from './market-time.js';
import { buildPortfolioTimeline } from './portfolio-timeline.js';

export const createLeaderboard = ({
  requestJson,
  element: $,
  renderHtml,
  escapeHtml,
  fmt$,
  fmtPct,
  cls,
  initials,
  badgeFor,
  portfolioChart,
  getDecisionBatchStatus,
}) => {
  let lbData = [];
  let sortKey = 'rank', sortDir = 1;
  const riskCache = {}; // username -> {volatility, maxdd, pnl_history}
  let chartHistory = null;
  let chartUsers = null;
  let chartClosedIntervals = null;
  let lbChartRequest = 0;

  // ---- Risk metrics computed client-side from pnl_history ----
  function computeRisk(pnlHist) {
    const pts = (pnlHist || []).map(p => p.pnl_pct).filter(v => v != null);
    if (pts.length < 2) return { volatility: 0, maxdd: 0 };
    // period returns from pnl% series (relative to starting value baseline)
    const rets = [];
    for (let i = 1; i < pts.length; i++) rets.push((pts[i] - pts[i - 1]));
    const mean = rets.reduce((a, b) => a + b, 0) / rets.length;
    const variance = rets.reduce((a, b) => a + (b - mean) ** 2, 0) / rets.length;
    const volatility = Math.sqrt(variance);
    // max drawdown on equity (1 + pnl%/100)
    let peak = -Infinity, maxdd = 0;
    for (const v of pts) {
      const eq = 1 + v / 100;
      if (eq > peak) peak = eq;
      const dd = (peak - eq) / peak * 100;
      if (dd > maxdd) maxdd = dd;
    }
    return { volatility, maxdd };
  }

  function normalizePnlHistory(history) {
    const entries = Array.isArray(history) ? history : [];
    const firstValue = entries.map(entry => Number(entry?.value)).find(Number.isFinite);
    return entries.flatMap((entry) => {
      const value = Number(entry?.value);
      if (!Number.isFinite(value)) return [];
      const recordedPercent = Number(entry?.pnl_percent);
      const pnlPct = Number.isFinite(recordedPercent)
        ? recordedPercent
        : Number.isFinite(firstValue) && firstValue !== 0 ? (value - firstValue) / firstValue * 100 : 0;
      return [{ pnl_pct: pnlPct }];
    });
  }

  function applyHistoryMetrics(history, closedIntervals) {
    for (const username of Object.keys(riskCache)) delete riskCache[username];
    const calendarAxis = createMarketTimeAxis((closedIntervals || []).map(({ start, end }) => ({
      start: Date.parse(start), end: Date.parse(end),
    })));
    const observations = new Map(lbData.map((row) => {
      const entries = (history?.[String(row.user_id)] || []).filter((entry) =>
        entry.value != null && typeof entry.value !== 'boolean'
        && !(typeof entry.value === 'string' && !entry.value.trim())
        && Number.isFinite(Number(entry.value)) && Number.isFinite(Date.parse(entry.time)));
      const pnlHistory = normalizePnlHistory(entries);
      riskCache[row.username] = { ...computeRisk(pnlHistory), pnl_history: pnlHistory };
      return [String(row.user_id), entries.map((entry, index) => ({
        time: Date.parse(entry.time), value: pnlHistory[index].pnl_pct,
      }))];
    }));
    const { framesByPlayer } = buildPortfolioTimeline(observations, { calendarAxis, timeAxis: calendarAxis });
    for (const row of lbData) riskCache[row.username].sparkline_history = framesByPlayer.get(String(row.user_id)) || [];
  }

  // ---- Sparkline ----
  function sparkline(pnlHist) {
    const frames = pnlHist || [];
    const pts = frames.filter((point) => Number.isFinite(point.y));
    if (pts.length < 2) return '<span class="muted-text">—</span>';
    const w = 90, h = 26, min = Math.min(...pts.map((point) => point.y)), max = Math.max(...pts.map((point) => point.y));
    const range = max - min || 1;
    const duration = frames.at(-1).x - frames[0].x || 1;
    const coordinates = (point) => {
      const x = (point.x - frames[0].x) / duration * w;
      const y = h - ((point.y - min) / range) * (h - 4) - 2;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    };
    const color = pts.at(-1).y >= pts[0].y ? 'var(--green)' : 'var(--red)';
    const markup = `<path d="M${pts.map(coordinates).join(' L')}" fill="none" stroke="${color}" stroke-width="1.5"/>`;
    return `<svg class="spark" viewBox="-2 -2 ${w + 4} ${h + 4}">${markup}</svg>`;
  }

  // ---- Leaderboard ----
  async function load() {
    const data = await requestJson('/api/leaderboard');
    lbData = data;
    renderKPIs(data);
    renderTable();
    await renderLbChart();
  }

  async function renderLbChart() {
    const request = ++lbChartRequest;
    portfolioChart.setLoading();
    try {
      const { history, users, market_closed_intervals: closedIntervals } = await requestJson('/api/portfolio-history');
      if (request !== lbChartRequest) return;
      chartHistory = history;
      chartUsers = users;
      chartClosedIntervals = closedIntervals;
      applyHistoryMetrics(history, closedIntervals);
      portfolioChart.update({ history, users, rankings: lbData, closedIntervals });
      renderTable();
    } catch (error) {
      if (request !== lbChartRequest) return;
      console.error('leaderboard chart failed', error);
      portfolioChart.showError(renderLbChart);
    }
  }

  function applyLiveUpdate(data) {
    if (!Array.isArray(data)) return;
    lbData = data;
    renderKPIs(data);
    renderTable();
    if (chartHistory && chartUsers) {
      portfolioChart.update({ history: chartHistory, users: chartUsers, rankings: lbData, closedIntervals: chartClosedIntervals });
    }
  }

  function renderKPIs(data) {
    if (!data.length) {
      renderHtml($('kpis'), '<div class="loading">No portfolios in this snapshot.</div>');
      return;
    }
    const best = data.reduce((a, b) => (b.pnl_percent > a.pnl_percent ? b : a), data[0]);
    const worst = data.reduce((a, b) => (b.pnl_percent < a.pnl_percent ? b : a), data[0]);
    renderHtml($('kpis'), `
      <div class="kpi"><div class="label">Players</div><div class="value">${data.length}</div></div>
      <div class="kpi"><div class="label">Best</div><div class="value small">${escapeHtml(best.display_name || best.username)} <span class="${cls(best.pnl_percent)}">${fmtPct(best.pnl_percent)}</span></div></div>
      <div class="kpi"><div class="label">Worst</div><div class="value small">${escapeHtml(worst.display_name || worst.username)} <span class="${cls(worst.pnl_percent)}">${fmtPct(worst.pnl_percent)}</span></div></div>
      <div class="kpi"><div class="label">Avg Return</div><div class="value ${cls(data.reduce((a,b)=>a+b.pnl_percent,0)/data.length)}">${fmtPct(data.reduce((a,b)=>a+b.pnl_percent,0)/data.length)}</div></div>`);
  }

  function decisionIndicatorFor(row) {
    return row.user_type === 'llm_agent' && getDecisionBatchStatus()?.agents?.[row.username]?.status === 'running'
      ? '<span class="ai-decision-indicator" role="status" aria-label="AI is analyzing" title="AI is analyzing"></span>'
      : '';
  }

  function renderTable() {
    const rows = [...lbData].sort((a, b) => {
      let av, bv;
      if (sortKey === 'volatility' || sortKey === 'maxdd') {
        av = (riskCache[a.username] || {})[sortKey] ?? 0;
        bv = (riskCache[b.username] || {})[sortKey] ?? 0;
      } else { av = a[sortKey]; bv = b[sortKey]; }
      if (typeof av === 'string') return av.localeCompare(bv) * sortDir;
      return (av - bv) * sortDir;
    });
    renderHtml($('lb-body'), rows.map(r => {
      const risk = riskCache[r.username] || {};
      const username = escapeHtml(r.username);
      const displayName = escapeHtml(r.display_name || r.username);
      return `<tr data-action="open-drawer" data-arg="${username}">
        <td class="num rank r${Number(r.rank)}">${Number(r.rank)}</td>
        <td><div class="name-cell"><span class="avatar">${escapeHtml(initials(r.display_name || r.username))}</span>${displayName}${decisionIndicatorFor(r)}${badgeFor(r.user_type, r.decision_architecture)}</div></td>
        <td class="num">${fmt$(r.total_value)}</td>
        <td class="num hide-mobile">${fmt$(r.holdings_value)}</td>
        <td class="num hide-mobile">${fmt$(r.cash_balance)}</td>
        <td class="num ${cls(r.pnl_percent)}">${fmtPct(r.pnl_percent)}</td>
        <td class="num hide-mobile">${risk.volatility != null ? risk.volatility.toFixed(2) + '%' : '…'}</td>
        <td class="num hide-mobile neg">${risk.maxdd != null ? '-' + risk.maxdd.toFixed(2) + '%' : '…'}</td>
        <td class="hide-mobile">${risk.sparkline_history ? sparkline(risk.sparkline_history) : ''}</td>
      </tr>`;
    }).join(''));
  }

  document.querySelectorAll('#lb-table th[data-sort]').forEach(th => {
    th.addEventListener('click', () => {
      const k = th.dataset.sort;
      if (sortKey === k) sortDir *= -1; else { sortKey = k === 'username' ? 1 : (k === 'rank' ? 1 : -1); sortKey = k; }
      renderTable();
    });
  });

  return {
    load,
    applyLiveUpdate,
    renderTable,
    invalidate: (username) => { delete riskCache[username]; },
    get data() { return lbData; },
    set data(value) { lbData = value; },
    get sortKey() { return sortKey; },
    set sortKey(value) { sortKey = value; },
    get sortDir() { return sortDir; },
    set sortDir(value) { sortDir = value; },
  };
};
