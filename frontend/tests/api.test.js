import assert from 'node:assert/strict';
import { test } from 'node:test';
import { api, ApiError } from '../src/api.js';

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
}

test('chat submits backend commands and returns structured results', async (t) => {
  const data = { session_id: 'demo', booking_confirmation: { booking_id: 'BK000000000001' } };
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/chat');
    assert.equal(options.method, 'POST');
    assert.deepEqual(JSON.parse(options.body), { session_id: 'demo', message: 'Confirm booking' });
    return json(data);
  });
  assert.deepEqual(await api.chat('demo', 'Confirm booking'), data);
});

test('session failures preserve the backend error code and status', async (t) => {
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/session/new-trip');
    assert.equal(options.method, 'GET');
    return json({ error: 'session_not_found', message: 'No such session.' }, 404);
  });
  await assert.rejects(api.session('new-trip'), { status: 404, code: 'session_not_found', message: 'No such session.' });
});

test('booking lookup handles an unavailable HTTP gateway and transport errors', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('Upstream down', { status: 502 }));
  await assert.rejects(api.booking('BK000000000001'), { status: 502 });
  fetch.mock.mockImplementation(async () => { throw new TypeError('Offline'); });
  await assert.rejects(api.booking('BK000000000001'), (error) => error instanceof ApiError && error.status === 0);
});
