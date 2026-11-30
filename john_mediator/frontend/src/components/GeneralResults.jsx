import Widget from './Widget.jsx';
import './GeneralResults.css';

const CONTEXT_NOTES = {
  sent: (card) => `Context sent: ${card}`,
  shortened: (card) => `Context sent: ${card} (shortened to fit)`,
  dropped: (card) => `Context not sent: no room to add ${card}`,
};

export default function GeneralResults({ pending, error, result, selected, onSelect }) {
  const view = pending ? 'pending' : error ? 'error' : result ? 'result' : 'idle';
  let content;
  if (pending) {
    content = <p>Getting an answer…</p>;
  } else if (error) {
    content = <p className="general-results__error">{error}</p>;
  } else if (result) {
    content = (
      <>
        <p className="general-results__question">You asked: {result.question}</p>
        <p>{result.answer}</p>
        {CONTEXT_NOTES[result.contextStatus] && (
          <p className="general-results__source">
            {CONTEXT_NOTES[result.contextStatus](result.contextTitle)}
          </p>
        )}
        <p className="general-results__source">Selected document: {result.index}</p>
      </>
    );
  } else {
    content = <p>Ask a question below to see results.</p>;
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
