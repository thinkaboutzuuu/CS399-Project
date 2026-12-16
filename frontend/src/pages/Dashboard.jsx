import { useEffect, useRef, useState } from 'react';
import Sidebar from '../components/Sidebar.jsx';
import GeneralResults from '../components/GeneralResults.jsx';
import GraphCard from '../components/GraphCard.jsx';
import StatCard from '../components/StatCard.jsx';
import EvidenceCard from '../components/EvidenceCard.jsx';
import LimitationsCard from '../components/LimitationsCard.jsx';
import AskBar from '../components/AskBar.jsx';
import { sendQuery, stopQuery } from '../api.js';
import { user } from '../data/dashboardData.js';
import './Dashboard.css';

// Placeholder handler for features that aren't built yet.
const todo = (what) => (detail) => console.log(`TODO: ${what}`, detail ?? '');
const conversationKey = 'ltc-dashboard-conversation';

function loadConversation() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(conversationKey) ?? 'null');
    if (Array.isArray(saved?.history)) return saved;
  } catch {
    // The conversation can still be held in memory if storage is unavailable.
  }
  return { history: [], result: null };
}

export default function Dashboard() {
  const [pending, setPending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [activity, setActivity] = useState([]);
  const [elapsed, setElapsed] = useState(0);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [selectedCard, setSelectedCard] = useState(null);
  const [conversation, setConversation] = useState(loadConversation);
  const active = useRef(null);
  const { history, result } = conversation;
  const displayedResult = pending || error ? null : result;

  useEffect(() => () => active.current?.controller.abort(), []);

  useEffect(() => {
    if (!pending) return undefined;
    const timer = setInterval(() => {
      if (active.current) setElapsed(Math.floor((performance.now() - active.current.started) / 1000));
    }, 1000);
    return () => clearInterval(timer);
  }, [pending]);

  useEffect(() => {
    try {
      sessionStorage.setItem(conversationKey, JSON.stringify(conversation));
    } catch {
      // Keep the current conversation in memory.
    }
  }, [conversation]);

  // One card at a time. Clicking it again removes it.
  function toggleCard(title) {
    if (pending) return;
    setSelectedCard((current) => (current === title ? null : title));
  }

  function cardText(title) {
    if (!result) return '';
    const evidence = result.evidence ?? result.evidenceText;
    const contents = {
      'General Results': result.answer,
      'Created Graph': { graph: result.graph, evidence },
      Conclusion: result.conclusion,
      Evidence: evidence,
      Limitations: result.limitations,
    };
    return JSON.stringify(contents[title] ?? '').slice(0, 1600);
  }

  const selection = (title) => ({
    selected: selectedCard === title,
    onSelect: displayedResult ? () => toggleCard(title) : undefined,
  });

  async function handleAsk(question) {
    if (active.current) return;
    // Read the card before the new answer replaces it
    const context = selectedCard && result
      ? { title: selectedCard, text: cardText(selectedCard),
          question: (result.resolvedQuestion ?? result.question).slice(0, 1600) }
      : null;
    const run = { controller: new AbortController(), started: performance.now(), requestId: null, stopping: false };
    active.current = run;
    setPending(true);
    setActivity([{ message: 'Connecting to the dashboard…' }]);
    setElapsed(0);
    setNotice('');
    setError('');
    try {
      const data = await sendQuery(question, context, history, {
        signal: run.controller.signal,
        onProgress(event) {
          if (event.type === 'started') {
            run.requestId = event.requestId;
            setActivity([{ message: 'Question received.' }]);
          } else if (event.type === 'progress') {
            setActivity((previous) => [...previous.slice(-4), event]);
          }
        },
      });
      if (data === null) {
        setNotice('Response stopped.');
        return;
      }
      const turn = {
        question,
        resolvedQuestion: (data.resolvedQuestion ?? question).slice(0, 1600),
        answer: data.answer.slice(0, 1600),
        graph: data.graph ?? '',
        status: data.status,
        route: data.route ?? '',
        ...(context ? { context } : {}),
      };
      // A verified coverage gap is a result the reader can follow up on.
      const failed = data.status === 'insufficient' && data.route !== 'coverage';
      setConversation((previous) => ({
        history: [...previous.history, turn],
        result: failed && previous.result ? previous.result : { ...data, question, contextTitle: context?.title },
      }));
      if (!failed) {
        setNotice(data.notice ?? '');
        setSelectedCard(null);
      } else setError(data.summary);
    } catch (err) {
      if (run.controller.signal.aborted) setNotice('Response stopped.');
      else setError(err.message);
    } finally {
      active.current = null;
      setPending(false);
      setStopping(false);
    }
  }

  async function handleStop() {
    const run = active.current;
    if (!run || run.stopping) return;
    run.stopping = true;
    setStopping(true);
    if (!run.requestId) {
      run.controller.abort();
      return;
    }
    try {
      await stopQuery(run.requestId);
    } catch {
      if (active.current !== run) return;
      run.stopping = false;
      setStopping(false);
      setActivity((previous) => [...previous.slice(-4), { message: 'Could not stop the response. Try again.' }]);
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
            stopping={stopping}
            activity={activity}
            elapsed={elapsed}
            notice={notice}
            error={error}
            result={displayedResult}
            {...selection('General Results')}
          />
          <GraphCard result={displayedResult} pending={pending} {...selection('Created Graph')} />
        </div>
        <div className="dashboard__row dashboard__row--bottom">
          <StatCard
            title="Conclusion"
            value={displayedResult?.conclusion?.value}
            caption={
              displayedResult?.conclusion?.caption ??
              (pending
                ? 'Working\u2026'
                : error
                  ? 'A conclusion will appear when your question is answered.'
                  : displayedResult
                  ? 'There is no single figure for this answer.'
                  : 'Ask a question to see the conclusion.')
            }
            {...selection('Conclusion')}
          />
          <EvidenceCard result={displayedResult} pending={pending} {...selection('Evidence')} />
          <LimitationsCard result={displayedResult} pending={pending} {...selection('Limitations')} />
        </div>
        <AskBar
          onAsk={handleAsk}
          pending={pending}
          stopping={stopping}
          onStop={handleStop}
          context={selectedCard}
          onClearContext={() => setSelectedCard(null)}
        />
      </main>
    </div>
  );
}
