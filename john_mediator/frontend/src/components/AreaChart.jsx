import { useId } from 'react';
import './AreaChart.css';

const WIDTH = 492;
const HEIGHT = 170;
const LEFT = 56.5;
const RIGHT = 449.5;
const TOP = 7.5;
const BOTTOM = 129.5;

const formatTick = (n) => (n >= 1000 ? `${n / 1000}k` : String(n));

// Maps a value onto evenly spaced ticks, interpolating between neighbours.
function toY(value, ticks) {
  const last = ticks.length - 1;
  const v = Math.min(Math.max(value, ticks[0]), ticks[last]);
  let i = 0;
  while (i < last - 1 && v > ticks[i + 1]) i += 1;
  const position = i + (v - ticks[i]) / (ticks[i + 1] - ticks[i]);
  return BOTTOM - (position / last) * (BOTTOM - TOP);
}

export default function AreaChart({ points, ticks, title }) {
  const gradientId = useId();
  const step = points.length > 1 ? (RIGHT - LEFT) / (points.length - 1) : 0;
  const coords = points.map((p, i) => [LEFT + i * step, toY(p.value, ticks)]);
  const line = coords.map(([x, y], i) => `${i ? 'L' : 'M'}${x},${y}`).join(' ');
  const area = coords.length
    ? `${line} L${coords.at(-1)[0]},${BOTTOM} L${coords[0][0]},${BOTTOM} Z`
    : '';
  const summary = points.map((p) => `${p.label}: ${p.value.toLocaleString()}`).join(', ');

  return (
    <svg
      className="area-chart"
      viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      role="img"
      aria-label={`${title}. ${summary}`}
    >
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" className="area-chart__stop" stopOpacity="0.4" />
          <stop offset="1" className="area-chart__stop" stopOpacity="0" />
        </linearGradient>
      </defs>
      {ticks.map((tick) => {
        const y = toY(tick, ticks);
        return (
          <g key={tick}>
            <line className="area-chart__grid" x1="43" x2="462" y1={y} y2={y} />
            <text className="area-chart__label" x="0" y={y + 3.5}>{formatTick(tick)}</text>
          </g>
        );
      })}
      {points.map((p, i) => (
        <g key={p.label}>
          <line className="area-chart__grid" x1={coords[i][0]} x2={coords[i][0]} y1="0" y2={BOTTOM} />
          <text className="area-chart__label" x={coords[i][0]} y="157" textAnchor="middle">
            {p.label}
          </text>
        </g>
      ))}
      <path d={area} fill={`url(#${gradientId})`} />
      <path d={line} className="area-chart__line" />
    </svg>
  );
}
