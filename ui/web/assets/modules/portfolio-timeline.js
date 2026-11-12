const DAY = 86_400_000;
const marketDate = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', year: 'numeric', month: 'numeric', day: 'numeric',
});

const dayAt = (time) => {
  const parts = Object.fromEntries(marketDate.formatToParts(time).map(({ type, value }) => [type, Number(value)]));
  return Date.UTC(parts.year, parts.month - 1, parts.day) / DAY;
};

export const buildPortfolioTimeline = (observationsByPlayer, { timeAxis, calendarAxis }) => {
  const all = [...observationsByPlayer.values()].flat();
  if (!all.length) return { timestamps: [], framesByPlayer: new Map() };
  const earliest = Math.min(...all.map(({ time }) => time));
  const latest = Math.max(...all.map(({ time }) => time));
  const tradingDays = [];
  for (let day = dayAt(earliest); day <= dayAt(latest); day++) {
    const weekday = new Date(day * DAY).getUTCDay();
    if (weekday !== 0 && weekday !== 6 && !calendarAxis.isClosed(day * DAY + DAY / 2)) tradingDays.push(day);
  }
  const missingDays = (before, after, knownDays) => {
    const first = dayAt(before), last = dayAt(after);
    return tradingDays.filter((day) => day > first && day < last && !knownDays.has(day));
  };
  const byPlayer = new Map();
  const times = new Set();
  for (const [id, observations] of observationsByPlayer) {
    const knownDays = new Set(observations.map(({ time }) => dayAt(time)));
    const visible = [...new Map(observations.map((observation) => [observation.time, observation])).values()]
      .filter(({ time, live }) => live || !timeAxis.isClosed(time))
      .toSorted((left, right) => left.time - right.time);
    const breaks = [];
    const prepared = visible.map((observation, index) => {
      const previous = visible[index - 1];
      const missing = previous ? missingDays(previous.time, observation.time, knownDays) : [];
      const qualityChanged = previous && Boolean(previous.provisional) !== Boolean(observation.provisional);
      const disconnected = previous && (missing.length || qualityChanged || previous.live || observation.live);
      if (disconnected && observation.time > previous.time) {
        const at = previous.time + Math.min(.5, (observation.time - previous.time) / 2);
        breaks.push({ start: previous.time, end: observation.time });
        times.add(at);
      }
      times.add(observation.time);
      return {
        ...observation,
        gapBefore: missing.length > 0,
        qualityChanged: Boolean(qualityChanged),
        change: previous && !disconnected ? observation.value - previous.value : null,
        changePercent: previous?.value && !disconnected ? (observation.value - previous.value) / previous.value * 100 : null,
      };
    });
    const last = prepared.at(-1);
    if (last && missingDays(last.time, latest, knownDays).length) {
      breaks.push({ start: last.time, end: Number.POSITIVE_INFINITY });
      times.add(last.time + .5);
    }
    byPlayer.set(id, { prepared, breaks });
  }
  const timestamps = [...times].sort((left, right) => left - right);
  const framesByPlayer = new Map();
  for (const [id, { prepared, breaks }] of byPlayer) {
    const observationsAt = new Map(prepared.map((observation) => [observation.time, observation]));
    let last = null;
    const frames = timestamps.map((time) => {
      const actual = observationsAt.get(time);
      if (actual) last = actual;
      const x = timeAxis.compress(time) - (timeAxis.isClosed(time) ? 1 : 0);
      if (!last || (!actual && (last.live || breaks.some(({ start, end }) => time > start && time < end)))) {
        return { x, time, y: null, actual: false };
      }
      return {
        x, time, y: last.value, actual: Boolean(actual), observedAt: last.time,
        live: Boolean(last.live), provisional: Boolean(last.provisional),
        gapBefore: Boolean(last.gapBefore), qualityChanged: Boolean(last.qualityChanged),
        change: last.change, changePercent: last.changePercent,
        totalPnl: last.pnl, totalReturn: last.returnPercent,
      };
    });
    framesByPlayer.set(id, frames);
  }
  return { timestamps, framesByPlayer };
};
