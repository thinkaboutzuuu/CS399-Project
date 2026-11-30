import { useState } from 'react';
import './AskBar.css';

export default function AskBar({
  documents, index, onIndexChange, onAsk, pending, context, onClearContext,
}) {
  const [question, setQuestion] = useState('');

  function handleSubmit(event) {
    event.preventDefault();
    const trimmed = question.trim();
    if (!trimmed || !index || pending) return;
    onAsk(trimmed);
  }

  return (
    <form className="ask-bar" onSubmit={handleSubmit}>
      <select
        className="ask-bar__document"
        value={index}
        onChange={(e) => onIndexChange(e.target.value)}
        aria-label="Document to search"
        disabled={pending || !documents.length}
      >
        {!documents.length && <option value="">No documents</option>}
        {documents.map((id) => (
          <option key={id} value={id}>{id}</option>
        ))}
      </select>
      {context && (
        <span className="ask-bar__context">
          <span>Context: {context}</span>
          <button
            type="button"
            onClick={onClearContext}
            disabled={pending}
            aria-label={`Remove ${context} context`}
          >
            ×
          </button>
        </span>
      )}
      <input
        className="ask-bar__input"
        value={question}
        onChange={(e) => setQuestion(e.target.value)}
        placeholder="Ask a question!"
        aria-label="Ask a question"
        maxLength={500}
      />
      <button
        type="submit"
        className="ask-bar__submit"
        aria-label="Submit question"
        disabled={pending || !index}
      >
        <img src="/figma/ask-search.svg" alt="" />
      </button>
    </form>
  );
}
