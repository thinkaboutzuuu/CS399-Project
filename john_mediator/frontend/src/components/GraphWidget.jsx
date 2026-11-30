import Widget from './Widget.jsx';
import AreaChart from './AreaChart.jsx';
import './GraphWidget.css';

export default function GraphWidget({ title, period, points, ticks, paragraphs, onPeriodClick }) {
  const action = (
    <button type="button" className="graph-widget__period" onClick={onPeriodClick}>
      {period}
      <img src="/figma/chevron-down.svg" alt="" />
    </button>
  );

  return (
    <Widget title={title} action={action} className="graph-widget">
      <AreaChart title={title} points={points} ticks={ticks} />
      <div className="graph-widget__text">
        {paragraphs.map((text) => (
          <p key={text}>{text}</p>
        ))}
      </div>
    </Widget>
  );
}
