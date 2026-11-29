/**
 * Market grid: two to four charts side by side, each with its OWN symbol and bar interval, so several
 * instruments can be watched at once. Each tile has its own scale toggles (AUTO / LIN / LOG) and can be
 * maximised to fill the screen.
 *
 * Each chart loads its own bars from the same source as the Chart page, and a failed one says so for itself
 * while the others carry on. The bars are NOT streamed: a tile shows when its newest bar started and how long
 * ago that was, never a "LIVE" badge, because the source can be delayed and a badge would be a guess.
 *
 * Presentation only: it never changes the execution mode, risk limits or account, and places no orders.
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import CandlestickChart from "../components/CandlestickChart";
import IndicatorPicker from "../components/chart/IndicatorPicker";
import { useIndicatorSelection } from "../components/chart/useIndicatorSelection";
import { useChartBarsMany, type ChartBarsState } from "../components/chart/useChartBarsMany";
import { barFreshness } from "../components/chart/barFreshness";
import {
  GRID_INDICATORS_KEY, GRID_MAX_TILES, GRID_MIN_TILES, readGrid, resizeGrid, setAllIntervals, setTile, writeGrid,
  type GridLayout, type GridTile,
} from "../components/chart/gridPrefs";
import { RANGE_FOR_INTERVAL } from "../components/chart/multiTimeframePrefs";
import { INTERVAL_OPTIONS, type IntervalKey } from "../components/chart/timeframes";
import type { IndicatorId } from "../components/chart/indicators";
import { readWatchlist } from "../workspace/useWatchlist";
import { normalizeSymbol } from "../workspace/layout";
import { pnlColor } from "../utils/pnlTone";
import "./MarketGrid.css";

/** The tiles are small, so they start lighter than the main chart: two averages and volume. */
const TILE_DEFAULT_INDICATORS: readonly IndicatorId[] = ["ma20", "ma50", "volume"];
const MIN_TILE_H = 200;
const SYMBOL_LIST_ID = "mg-symbols";

function browserStorage(): Storage | null {
  try { return window.localStorage; } catch { return null; }
}

/** Two decimals from $1 up, four below it (a $0.67 coin-sized price needs them); never drops a trailing zero. */
function px(n: number): string { return Math.abs(n) >= 1 ? n.toFixed(2) : n.toFixed(4); }

/** Last close and the change from the bar before it, or null when there are fewer than two bars. */
function lastMove(bars: ChartBarsState["bars"]): { last: number; pct: number | null } | null {
  if (!bars.length) return null;
  const last = bars[bars.length - 1].close;
  if (!Number.isFinite(last)) return null;
  const prev = bars.length > 1 ? bars[bars.length - 2].close : NaN;
  return { last, pct: Number.isFinite(prev) && prev !== 0 ? ((last - prev) / prev) * 100 : null };
}

function Tile({ index, tile, data, indicators, now, maximised, onChange, onMaximise }: {
  index: number; tile: GridTile; data: ChartBarsState; indicators: readonly IndicatorId[]; now: number; maximised: boolean;
  onChange: (patch: Partial<GridTile>) => void; onMaximise: () => void;
}) {
  const body = useRef<HTMLDivElement>(null);
  const [h, setH] = useState(0);
  useEffect(() => {
    const el = body.current;
    if (!el) return;
    const read = () => setH(Math.max(MIN_TILE_H, Math.floor(el.clientHeight)));
    read();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const [draft, setDraft] = useState(tile.symbol);
  const [bad, setBad] = useState(false);
  useEffect(() => { setDraft(tile.symbol); setBad(false); }, [tile.symbol]);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const s = normalizeSymbol(draft);
    if (!s) { setBad(true); return; }
    setBad(false);
    setDraft(s);
    if (s !== tile.symbol) onChange({ symbol: s });
  };

  const ready = !data.loading && !data.error && data.bars.length > 0;
  const move = ready ? lastMove(data.bars) : null;
  const fresh = ready ? barFreshness(data.bars, tile.interval, now) : null;
  const intervalTitle = INTERVAL_OPTIONS.find((o) => o.key === tile.interval)?.title ?? tile.interval;

  return (
    <section className={`mg-tile${maximised ? " mg-tile--max" : ""}`} aria-label={`Chart ${index + 1}: ${tile.symbol}, ${intervalTitle}`}>
      <header className="mg-tile__head">
        <form className="mg-tile__symbol" onSubmit={submit}>
          <label>
            <span className="mg-sr">Symbol for chart {index + 1}</span>
            <input
              value={draft} list={SYMBOL_LIST_ID} maxLength={20} spellCheck={false} autoCapitalize="characters"
              aria-invalid={bad} onChange={(e) => { setDraft(e.target.value); setBad(false); }}
              onBlur={() => { setDraft(tile.symbol); setBad(false); }}
            />
          </label>
        </form>
        <label className="mg-tile__pick">
          <span className="mg-sr">Bar interval for chart {index + 1}</span>
          <select value={tile.interval} onChange={(e) => onChange({ interval: e.target.value as IntervalKey })}>
            {INTERVAL_OPTIONS.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
          </select>
        </label>
        {move && (
          <span className="mg-tile__quote tnum" aria-label={`Last close ${px(move.last)}${move.pct == null ? "" : `, ${move.pct >= 0 ? "up" : "down"} ${Math.abs(move.pct).toFixed(2)} percent from the previous bar`}`}>
            {px(move.last)}
            {move.pct != null && (
              <span style={{ color: pnlColor(move.pct) }}> {move.pct >= 0 ? "▲" : "▼"} {move.pct >= 0 ? "+" : "−"}{Math.abs(move.pct).toFixed(2)}%</span>
            )}
          </span>
        )}
        <span className="mg-tile__tools">
          <span className="mg-scale" role="group" aria-label={`Price scale for chart ${index + 1}`}>
            <button type="button" aria-pressed={tile.auto} onClick={() => onChange({ auto: !tile.auto })} title="Fit the price axis to the bars in view">AUTO</button>
            <button type="button" aria-pressed={!tile.log} onClick={() => onChange({ log: false })} title="Linear price scale">LIN</button>
            <button type="button" aria-pressed={tile.log} onClick={() => onChange({ log: true })} title="Logarithmic price scale">LOG</button>
          </span>
          <button type="button" className="mg-max" aria-pressed={maximised} onClick={onMaximise}
            aria-label={`${maximised ? "Restore" : "Maximize"} chart ${index + 1}`} title={maximised ? "Back to the grid (Esc)" : "Fill the screen"}>
            {maximised ? "Restore" : "Maximize"}
          </button>
        </span>
      </header>
      {bad && <p className="mg-tile__bad" role="alert">Not a valid symbol.</p>}
      <div className="mg-tile__body" ref={body}>
        {data.loading ? (
          <div className="skeleton-block" style={{ height: h || MIN_TILE_H }} aria-busy="true" aria-label={`Loading chart ${index + 1}`}>
            <div className="skeleton-shimmer" />
          </div>
        ) : data.error ? (
          <p className="mg-note mg-note--warn" role="status">Chart data unavailable for {tile.symbol}. {data.error}</p>
        ) : data.bars.length === 0 ? (
          <p className="mg-note" role="status">No bars returned for {tile.symbol} at this interval.</p>
        ) : (
          <CandlestickChart bars={data.bars} levels={[]} height={h || MIN_TILE_H} indicators={indicators} logScale={tile.log} autoScale={tile.auto} />
        )}
      </div>
      <footer className="mg-tile__foot">
        {fresh && <span className={`mg-fresh mg-fresh--${fresh.state}`} role="status">{fresh.state === "old" ? "No new bar · " : ""}{fresh.text}</span>}
        {data.note && <span className="mg-tile__clamp" role="status">{data.note}</span>}
      </footer>
    </section>
  );
}

export default function MarketGrid() {
  const [layout, setLayout] = useState<GridLayout>(() => readGrid(browserStorage()));
  const [indicators, setIndicators, resetIndicators] = useIndicatorSelection({ key: GRID_INDICATORS_KEY, fallback: TILE_DEFAULT_INDICATORS });
  const watchlist = useMemo(() => readWatchlist(browserStorage()).slice(0, 30), []);
  const [maxIndex, setMaxIndex] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  // Ages in the footers move on their own; the data is not refetched.
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(t);
  }, []);

  // Escape puts a maximised chart back.
  useEffect(() => {
    if (maxIndex === null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMaxIndex(null); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [maxIndex]);

  const specs = useMemo(
    () => layout.tiles.map((t) => ({ symbol: t.symbol, interval: t.interval, range: RANGE_FOR_INTERVAL[t.interval] })),
    [layout],
  );
  const data = useChartBarsMany(specs);

  const update = (next: GridLayout) => { setLayout(next); writeGrid(browserStorage(), next); };
  const count = layout.tiles.length;
  const shown = maxIndex !== null && maxIndex < count ? maxIndex : null;

  return (
    <div className={`mg${shown !== null ? " mg--has-max" : ""}`} aria-label="Market grid">
      <div className="mg__bar">
        <h2 className="mg__title">Grid</h2>
        <label className="mg__count">
          <span className="mg-sr">Number of charts</span>
          <select value={count} onChange={(e) => { setMaxIndex(null); update(resizeGrid(layout, Number(e.target.value))); }}>
            {Array.from({ length: GRID_MAX_TILES - GRID_MIN_TILES + 1 }, (_, i) => GRID_MIN_TILES + i).map((n) => <option key={n} value={n}>{n} charts</option>)}
          </select>
        </label>
        <label className="mg__all">
          <span className="mg-sr">Set every chart to one interval</span>
          <select value="" onChange={(e) => { if (e.target.value) update(setAllIntervals(layout, e.target.value as IntervalKey)); }}>
            <option value="">All intervals…</option>
            {INTERVAL_OPTIONS.map((o) => <option key={o.key} value={o.key}>All {o.title}</option>)}
          </select>
        </label>
        <IndicatorPicker selected={indicators} onChange={setIndicators} onReset={resetIndicators} buttonClassName="mg__btn" />
      </div>
      <datalist id={SYMBOL_LIST_ID}>{watchlist.map((s) => <option key={s} value={s} />)}</datalist>

      <div className="mg__grid" style={{ "--mg-cols": count === 3 ? 3 : 2 } as React.CSSProperties}>
        {layout.tiles.map((tile, i) => (
          <Tile
            key={i}
            index={i}
            tile={tile}
            data={data[i]}
            indicators={indicators}
            now={now}
            maximised={shown === i}
            onChange={(patch) => update(setTile(layout, i, patch))}
            onMaximise={() => setMaxIndex(shown === i ? null : i)}
          />
        ))}
      </div>

      <p className="mg__note">
        Each chart loads its own bars and they are not streamed or synchronised: the line under each chart says when its newest
        bar started and how long ago that was. The data can be delayed, so no chart claims to be live. Descriptive only; no orders are placed here.
      </p>
    </div>
  );
}
