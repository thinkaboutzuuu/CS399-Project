import Widget from './Widget.jsx';
import './GeneralResults.css';

// Turns https links in the text into clickable links
function withLinks(text) {
  return text.split(/(https:\/\/[^\s]+)/).map((part, i) => {
    if (i % 2 === 0) return part;
    try {
      return (
        <a key={i} href={new URL(part).href} target="_blank" rel="noreferrer noopener">
          {part}
        </a>
      );
    } catch {
      return part;
    }
  });
}

export default function GeneralResults({ pending, stopping, activity = [], elapsed = 0, notice,
  error, result, selected, onSelect }) {
  const view = pending ? 'pending' : error ? 'error' : result ? 'result' : 'idle';
  let content;
  if (pending) {
    const timer = `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, '0')}`;
    content = (
      <>
        <p className="general-results__summary">
          {stopping ? 'Stopping response…' : 'Working on your question'}
          <span className="general-results__timer" aria-hidden="true">{timer}</span>
        </p>
        <ul className="general-results__activity">
          {activity.map(({ agent, message }, index) => (
            <li key={index}>{agent && <strong>{agent} </strong>}{message}</li>
          ))}
        </ul>
      </>
    );
  } else if (error) {
    content = <p className="general-results__error">{error}</p>;
  } else if (result) {
    content = (
      <>
        {notice && <p className="general-results__note">{notice}</p>}
        <p className="general-results__question">You asked: {result.question}</p>
        {result.report && (
          <a className="general-results__report" href={`/api/reports/${encodeURIComponent(result.report)}`}
            target="_blank" rel="noopener noreferrer">
            Explore all sites and years ↗
          </a>
        )}
        <p className="general-results__summary">{withLinks(result.summary)}</p>
        {result.notes.map((note) => (
          <p key={note} className="general-results__note">{withLinks(note)}</p>
        ))}
        {result.mode && (
          <p className="general-results__source">
            {result.route === 'coverage' ? 'Workbook coverage check'
              : result.mode === 'model' ? `${result.provider ?? 'Model'} response` : 'Local response'}
          </p>
        )}
        {result.dataset && <p className="general-results__source">Data: {result.dataset}</p>}
      </>
    );
  } else {
    content = <p>{notice || 'Ask a question below to see results.'}</p>;
  }

  return (
    <Widget
      title="General Results"
      className="general-results"
      selected={selected}
      onSelect={onSelect}
    >
      <div className="general-results__body" aria-live="polite">
        {/* A new key replays the fade when the view changes */}
        <div key={view} className="general-results__content">{content}</div>
      </div>
    </Widget>
  );
}
