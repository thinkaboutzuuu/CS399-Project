import { useState } from 'react';
import Sidebar from '../components/Sidebar.jsx';
import GeneralResults from '../components/GeneralResults.jsx';
import GraphCard from '../components/GraphCard.jsx';
import StatCard from '../components/StatCard.jsx';
import EvidenceCard from '../components/EvidenceCard.jsx';
import LimitationsCard from '../components/LimitationsCard.jsx';
import AskBar from '../components/AskBar.jsx';
import { sendQuery } from '../api.js';
import { user } from '../data/dashboardData.js';
import './Dashboard.css';

// Placeholder handler for features that aren't built yet.
const todo = (what) => (detail) => console.log(`TODO: ${what}`, detail ?? '');

export default function Dashboard() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [selectedCard, setSelectedCard] = useState(null);

  // One card at a time. Clicking it again removes it.
  function toggleCard(title) {
    if (pending) return;
    setSelectedCard((current) => (current === title ? null : title));
  }

  // The text currently shown on a card. Empty cards send only their title.
  const cardText = (title) =>
    title === 'General Results' ? (result?.answer ?? '') : '';

  const selection = (title) => ({
    selected: selectedCard === title,
    onSelect: () => toggleCard(title),
  });

  async function handleAsk(question) {
    // Read the card before the new answer replaces it
    const context = selectedCard
      ? { title: selectedCard, text: cardText(selectedCard) }
      : null;
    setPending(true);
    setError('');
    setResult(null);
    try {
      const data = await sendQuery(question, context);
      setResult({ ...data, question, contextTitle: context?.title });
      setSelectedCard(null); // context applies to one successful search
    } catch (err) {
      setError(err.message);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="dashboard">
      <Sidebar
        user={user}
        activeId="dashboard"
        onNavigate={todo('navigate')}
        onSearch={todo('search')}
        onLogout={() => todo('log out')()}
      />
      <main className="dashboard__body">
        <h1 className="sr-only">Dashboard</h1>
        <div className="dashboard__row dashboard__row--top">
          <GeneralResults
            pending={pending}
            error={error}
            result={result}
            {...selection('General Results')}
          />
          <GraphCard result={result} pending={pending} {...selection('Created Graph')} />
        </div>
        <div className="dashboard__row dashboard__row--bottom">
          <StatCard
            title="Conclusion"
            value={result?.conclusion?.value ?? '\u2014'}
            caption={
              result?.conclusion?.caption ??
              (pending
                ? 'Working\u2026'
                : result
                  ? 'There is no single figure for this answer.'
                  : 'Ask a question to see the conclusion.')
            }
            {...selection('Conclusion')}
          />
          <EvidenceCard result={result} pending={pending} {...selection('Evidence')} />
          <LimitationsCard result={result} pending={pending} {...selection('Limitations')} />
        </div>
        <AskBar
          onAsk={handleAsk}
          pending={pending}
          context={selectedCard}
          onClearContext={() => setSelectedCard(null)}
        />
      </main>
    </div>
  );
}
