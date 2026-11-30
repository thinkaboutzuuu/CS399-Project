async function request(url, options) {
  const offline = 'Could not reach the API. Is server.py running?';
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error(offline);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.error ?? offline);
  return data;
}

export const getDocuments = () => request('/api/documents');

export const sendQuery = (question, index, context) =>
  request('/api/query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, index, context }),
  });
