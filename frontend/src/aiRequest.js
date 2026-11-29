export const AI_REQUEST_TIMEOUT_MS = 195_000

export async function requestJsonWithTimeout(
  url,
  options = {},
  timeoutMs = AI_REQUEST_TIMEOUT_MS,
  fetchImpl = fetch,
) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), timeoutMs)

  try {
    const response = await fetchImpl(url, {
      ...options,
      signal: controller.signal,
    })
    const body = await response.json().catch(() => ({}))
    if (!response.ok) {
      throw new Error(body.detail || `Request failed (${response.status})`)
    }
    return body
  } catch (error) {
    if (controller.signal.aborted) {
      throw new Error('AI request timed out', { cause: error })
    }
    throw error
  } finally {
    clearTimeout(timeout)
  }
}

export async function streamNdjsonResponse(
  url,
  options = {},
  onToken = () => {},
  timeoutMs = AI_REQUEST_TIMEOUT_MS,
  fetchImpl = fetch,
) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), timeoutMs)
  let reader

  try {
    const response = await fetchImpl(url, {
      ...options,
      signal: controller.signal,
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.detail || `Request failed (${response.status})`)
    }
    if (!response.body?.getReader) {
      throw new Error('Streaming is not supported by this response')
    }

    reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let completion = null

    const processLine = (line) => {
      if (!line.trim()) return
      const event = JSON.parse(line)
      if (event.type === 'token' && typeof event.content === 'string') {
        onToken(event.content)
      } else if (event.type === 'done') {
        completion = event
      } else if (event.type === 'error') {
        throw new Error(event.detail || 'The AI stream failed')
      } else {
        throw new Error('The AI stream returned an invalid event')
      }
    }

    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done })
      const lines = buffer.split('\n')
      buffer = lines.pop()
      lines.forEach(processLine)
      if (done) break
    }
    if (buffer.trim()) processLine(buffer)
    if (!completion) throw new Error('The AI stream ended before completion')
    return completion
  } catch (error) {
    if (controller.signal.aborted) {
      throw new Error('AI request timed out', { cause: error })
    }
    throw error
  } finally {
    reader?.releaseLock()
    clearTimeout(timeout)
  }
}

export function createElapsedTimer(now = () => performance.now()) {
  let startedAt = null

  return {
    start() {
      if (startedAt !== null) return false
      startedAt = now()
      return true
    },
    elapsed() {
      return startedAt === null ? null : Math.max(0, now() - startedAt)
    },
    stop() {
      const elapsed = this.elapsed()
      startedAt = null
      return elapsed
    },
    isRunning() {
      return startedAt !== null
    },
  }
}
