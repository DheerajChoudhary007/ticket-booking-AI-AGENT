const baseUrl = (import.meta.env?.VITE_API_BASE_URL ?? '').replace(/\/+$/, '');

export class ApiError extends Error {
  constructor(message, status = 0, code = '') {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request(path, { signal, body } = {}) {
  const timeout = AbortSignal.timeout(body ? 120_000 : 12_000);
  const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
  let response;
  let data;
  try {
    response = await fetch(baseUrl + '/api' + path, {
      method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      signal: requestSignal,
    });
    if (response.headers.get('content-type')?.includes('application/json')) {
      data = await response.json();
    }
  } catch (error) {
    if (signal?.aborted) throw error;
    if (timeout.aborted) throw new ApiError('The request timed out. Check its status before trying again.', 0, 'timeout');
    throw new ApiError('Could not reach the travel service. Check your connection and try again.');
  }
  if (!response.ok) {
    throw new ApiError(data?.message || 'The travel service is temporarily unavailable.', response.status, data?.error);
  }
  if (!data || typeof data !== 'object') {
    throw new ApiError('The travel service returned an unexpected response.');
  }
  return data;
}

export const api = {
  chat: (sessionId, message, signal) => request('/chat', { body: { session_id: sessionId, message }, signal }),
  session: (id, signal) => request('/session/' + encodeURIComponent(id), { signal }),
  booking: (id, signal) => request('/bookings/' + encodeURIComponent(id), { signal }),
};
