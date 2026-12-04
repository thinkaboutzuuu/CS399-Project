import Widget from './Widget.jsx';
import './LimitationsCard.css';

export default function LimitationsCard({ result, pending, selected, onSelect }) {
  let body;
  if (pending) {
    body = <p className="limitations__empty">Working…</p>;
  } else if (!result) {
    body = <p className="limitations__empty">Ask a question to see its limitations.</p>;
  } else if (result.status === 'clarify') {
    body = <p className="limitations__empty">Nothing to report until the question is answered.</p>;
  } else if (result.limitations.length) {
    body = (
      <ul className="limitations__list">
        {result.limitations.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    );
  } else {
    body = <p className="limitations__empty">No limitations were reported for this answer.</p>;
  }

  return (
    <Widget title="Limitations" selected={selected} onSelect={onSelect}>
      {body}
    </Widget>
  );
}
