const retry = 'Your answer could not be loaded. Please try again in a moment.';
const streamType = 'application/x-ndjson';

function post(url, data, options = {}) {
  const { headers, ...rest } = options;
  return fetch(url, {
    ...rest,
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(data),
  });
}

async function asJson(response) {
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.error ?? retry);
  return data;
}

export async function sendQuery(question, context, history, { signal, onProgress }) {
  // Match the server's byte limit. Preserve the conversation in the browser.
  const payload = { question, context, history };
  const encoder = new TextEncoder();
  let bytes = encoder.encode(JSON.stringify(payload)).length;
  let first = 0;
  while (bytes > 1_000_000 && first < history.length) {
    bytes -= encoder.encode(JSON.stringify(history[first])).length + (first + 1 < history.length ? 1 : 0);
    first++;
  }
  payload.history = history.slice(first);
  const response = await post('/api/query', payload, {
    signal, headers: { Accept: streamType },
  });
  if (!response.ok || !response.headers.get('Content-Type')?.includes(streamType)) {
    return asJson(response);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error('The connection closed before the answer arrived.');
      buffer += value;
      let end;
      while ((end = buffer.indexOf('\n')) !== -1) {
        const event = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (event.type === 'result') return event.response;
        if (event.type === 'cancelled') return null;
        if (event.type === 'error') throw new Error(event.message);
        onProgress(event);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function stopQuery(requestId) {
  return asJson(await post('/api/query/cancel', { requestId }));
}
