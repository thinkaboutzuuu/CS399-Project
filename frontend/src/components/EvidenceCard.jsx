import Widget from './Widget.jsx';
import './EvidenceCard.css';

export default function EvidenceCard({ result, pending, selected, onSelect }) {
  const evidence = result?.evidence;
  let body;
  if (pending) {
    body = <p className="evidence__empty">Working…</p>;
  } else if (evidence) {
    const hasPeers = evidence.rows.some((row) => row.peerCount != null);
    body = (
      <>
        <table className="evidence__table">
          <thead>
            <tr>
              <th scope="col">{evidence.rowHeader ?? 'Period'}</th>
              {evidence.series.map((name) => (
                <th key={name} scope="col">{name}</th>
              ))}
              {hasPeers && <th scope="col">Peer homes</th>}
            </tr>
          </thead>
          <tbody>
            {evidence.rows.map((row) => (
              <tr key={row.period}>
                <th scope="row">
                  {row.period}
                  {row.direction && <small className="evidence__detail">{row.direction} is favorable</small>}
                </th>
                {row.values.map((value, i) => (
                  <td key={i}>
                    {value == null ? '—' : `${value}%`}
                    {row.intervals?.[i] && <small className="evidence__detail">CI {row.intervals[i].join('–')}%</small>}
                    {row.benchmarks?.[i] && <small className="evidence__detail">{row.benchmarks[i]}</small>}
                  </td>
                ))}
                {hasPeers && <td>{row.peerCount ?? '—'}</td>}
              </tr>
            ))}
          </tbody>
        </table>
        {evidence.sources.map((source) => (
          <p key={source} className="evidence__source">Source: {source}</p>
        ))}
      </>
    );
  } else if (result?.evidenceText) {
    body = <p className="evidence__text">{result.evidenceText}</p>;
  } else {
    body = (
      <p className="evidence__empty">
        {result ? 'There is no evidence to show for this answer.' : 'Ask a question to see the evidence.'}
      </p>
    );
  }

  return (
    <Widget title="Evidence" selected={selected} onSelect={onSelect}>
      {body}
    </Widget>
  );
}
