import { useEffect, useState } from 'react';
import Widget from './Widget.jsx';
import './GraphCard.css';

export default function GraphCard({ result, pending, selected, onSelect }) {
  const [failed, setFailed] = useState(false);
  const graph = result?.graph;
  useEffect(() => setFailed(false), [graph]);

  let body;
  if (pending) {
    body = <p className="graph-card__empty">Working…</p>;
  } else if (graph && !failed) {
    body = (
      <img
        className="graph-card__image"
        src={`/api/graphs/${encodeURIComponent(graph)}`}
        alt={`Graph for: ${result.summary}`}
        onError={() => setFailed(true)}
      />
    );
  } else if (graph) {
    body = <p className="graph-card__empty">The graph file could not be loaded.</p>;
  } else {
    body = (
      <p className="graph-card__empty">
        {result ? 'There is no graph for this answer.' : 'Ask a question to see a graph.'}
      </p>
    );
  }

  return (
    <Widget title="Created Graph" className="graph-card" selected={selected} onSelect={onSelect}>
      {body}
    </Widget>
  );
}
