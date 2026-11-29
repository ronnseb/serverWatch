import assert from 'node:assert/strict'
import test from 'node:test'

import {
  createElapsedTimer,
  requestJsonWithTimeout,
  streamNdjsonResponse,
} from './aiRequest.js'

test('elapsed timer is idempotent and stops with a final duration', () => {
  let now = 100
  const timer = createElapsedTimer(() => now)

  assert.equal(timer.start(), true)
  assert.equal(timer.start(), false)
  now = 2450
  assert.equal(timer.elapsed(), 2350)
  assert.equal(timer.stop(), 2350)
  assert.equal(timer.stop(), null)
})

test('AI request returns the parsed successful response', async () => {
  const result = await requestJsonWithTimeout(
    '/ai/chat',
    {},
    100,
    async () => ({
      ok: true,
      json: async () => ({ response: 'ready' }),
    }),
  )

  assert.deepEqual(result, { response: 'ready' })
})

test('AI request reports HTTP failures', async () => {
  await assert.rejects(
    requestJsonWithTimeout(
      '/ai/chat',
      {},
      100,
      async () => ({
        ok: false,
        status: 502,
        json: async () => ({ detail: 'Ollama failed' }),
      }),
    ),
    /Ollama failed/,
  )
})

test('AI request aborts and reports timeout', async () => {
  await assert.rejects(
    requestJsonWithTimeout(
      '/ai/chat',
      {},
      5,
      (_url, { signal }) => new Promise((resolve, reject) => {
        signal.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'))
        }, { once: true })
      }),
    ),
    (error) => {
      assert.match(error.message, /timed out/)
      assert.ok(error.cause instanceof DOMException)
      return true
    },
  )
})

test('AI stream delivers tokens before completion and returns elapsed time', async () => {
  const encoder = new TextEncoder()
  const chunks = [
    encoder.encode('{"type":"token","content":"Hello "}\n{"type":"to'),
    encoder.encode('ken","content":"there."}\n{"type":"done","elapsed_seconds":2.4}\n'),
  ]
  let index = 0
  const tokens = []
  const completion = await streamNdjsonResponse(
    '/ai/chat/stream',
    {},
    (token) => tokens.push(token),
    100,
    async () => ({
      ok: true,
      body: {
        getReader: () => ({
          read: async () => index < chunks.length
            ? { value: chunks[index++], done: false }
            : { done: true },
          releaseLock() {},
        }),
      },
    }),
  )

  assert.deepEqual(tokens, ['Hello ', 'there.'])
  assert.equal(completion.elapsed_seconds, 2.4)
})

test('AI stream surfaces server-sent stream errors', async () => {
  const encoder = new TextEncoder()
  await assert.rejects(
    streamNdjsonResponse(
      '/ai/chat/stream',
      {},
      () => {},
      100,
      async () => ({
        ok: true,
        body: {
          getReader: () => ({
            read: async () => ({
              value: encoder.encode('{"type":"error","detail":"Ollama offline"}\n'),
              done: false,
            }),
            releaseLock() {},
          }),
        },
      }),
    ),
    /Ollama offline/,
  )
})
