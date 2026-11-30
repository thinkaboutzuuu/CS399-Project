import { useEffect, useState } from 'react';
import Sidebar from '../components/Sidebar.jsx';
import GeneralResults from '../components/GeneralResults.jsx';
import Widget from '../components/Widget.jsx';
import AskBar from '../components/AskBar.jsx';
import { getDocuments, sendQuery } from '../api.js';
import { user } from '../data/dashboardData.js';
import './Dashboard.css';

// Placeholder handler for features that aren't built yet.
const todo = (what) => (detail) => console.log(`TODO: ${what}`, detail ?? '');

// The backend returns only an answer, so these cards have no data yet.
const EMPTY_CARDS = ['Conclusion', 'Implications', 'Limitations'];

export default function Dashboard() {
  const [documents, setDocuments] = useState([]);
  const [index, setIndex] = useState('');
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

  useEffect(() => {
    getDocuments()
      .then((data) => {
        setDocuments(data.documents);
        setIndex(data.documents[0] ?? '');
        setError('');
      })
      .catch((err) => setError(`${err.message} Then refresh the page.`));
  }, []);

  async function handleAsk(question) {
    // Read the card before the new answer replaces it
    const context = selectedCard
      ? { title: selectedCard, text: cardText(selectedCard) }
      : null;
    setPending(true);
    setError('');
    try {
      const data = await sendQuery(question, index, context);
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
          <Widget title="Created Graph" {...selection('Created Graph')}>
            <p className="dashboard__empty">No chart data is available yet.</p>
          </Widget>
        </div>
        <div className="dashboard__row dashboard__row--bottom">
          {EMPTY_CARDS.map((title) => (
            <Widget key={title} title={title} {...selection(title)}>
              <p className="dashboard__empty">No data is available yet.</p>
            </Widget>
          ))}
        </div>
        <AskBar
          documents={documents}
          index={index}
          onIndexChange={setIndex}
          onAsk={handleAsk}
          pending={pending}
          context={selectedCard}
          onClearContext={() => setSelectedCard(null)}
        />
      </main>
    </div>
  );
}
