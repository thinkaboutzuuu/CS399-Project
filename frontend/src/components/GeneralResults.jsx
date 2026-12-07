import Widget from './Widget.jsx';
import './GeneralResults.css';

const STATUS_NOTES = {
  clarify: 'More detail is needed to answer this.',
  insufficient: 'The data could not support a full answer.',
};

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
        <p className="general-results__summary">{withLinks(result.summary)}</p>
        {result.notes.map((note) => (
          <p key={note} className="general-results__note">{withLinks(note)}</p>
        ))}
        {STATUS_NOTES[result.status] && (
          <p className="general-results__source">{STATUS_NOTES[result.status]}</p>
        )}
        {result.notice && <p className="general-results__source">{result.notice}</p>}
        {result.contextStatus === 'not_used' && (
          <p className="general-results__source">
            Card context was not used: this model reads only your question.
          </p>
        )}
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
