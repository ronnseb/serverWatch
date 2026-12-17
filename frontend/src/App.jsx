import { useEffect, useRef, useState } from 'react'
import { streamNdjsonResponse } from './aiRequest.js'
import './App.css'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null

  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return days > 0 ? `${days}d ${hours}h ${minutes}m` : `${hours}h ${minutes}m`
}

function formatElapsed(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return null
  return seconds < 1 ? `${Math.round(seconds * 1000)} ms` : `${seconds.toFixed(1)} s`
}

function formatMemory(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  const mebibytes = bytes / 1024 / 1024
  return mebibytes >= 1024
    ? `${(mebibytes / 1024).toFixed(2)} GiB`
    : `${mebibytes.toFixed(1)} MiB`
}

function formatDetailBytes(bytes) {
  return Number.isFinite(bytes) && bytes >= 0 ? formatBytes(bytes) : 'Unavailable'
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex += 1
  }
  return `${value.toFixed(unitIndex === 0 ? 0 : 1)} ${units[unitIndex]}`
}

function formatRate(bytesPerSecond) {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond < 0) return '—'
  return `${formatBytes(bytesPerSecond)}/s`
}

function ResourceInfo({ label, children }) {
  return (
    <details className="resource-info">
      <summary aria-label={`${label} information`}>i</summary>
      <span className="resource-tooltip" role="tooltip">{children}</span>
    </details>
  )
}

function ResourcePanel({ title, tooltip, className = '', children }) {
  return (
    <article className={`resource-panel ${className}`}>
      <header className="resource-panel-heading">
        <h3>{title}</h3>
        <ResourceInfo label={title}>{tooltip}</ResourceInfo>
      </header>
      {children}
    </article>
  )
}

function Trend({ history, accent }) {
  const points = history.slice(-24)
  if (points.length < 2) return <div className="trend-empty">Collecting samples</div>

  const width = 360
  const height = 56
  const coords = points.map((point, index) => {
    const x = (index / (points.length - 1)) * width
    const y = height - (point / 100) * (height - 8) - 4
    return `${x},${y}`
  })

  return (
    <svg
      className="trend-chart"
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <polyline
        points={coords.join(' ')}
        fill="none"
        stroke={accent}
        strokeWidth="2"
        strokeLinecap="square"
        strokeLinejoin="round"
      />
    </svg>
  )
}

function formatTimestamp(value) {
  if (!value || value.startsWith('0001-01-01')) return 'Unavailable'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Unavailable' : date.toLocaleString()
}

function formatUptime(startedAt) {
  if (!startedAt || startedAt.startsWith('0001-01-01')) return 'Unavailable'
  const started = Date.parse(startedAt)
  if (!Number.isFinite(started)) return 'Unavailable'
  return formatDuration(Math.max(0, (Date.now() - started) / 1000)) || 'Unavailable'
}

function formatHealthCheckValue(nanoseconds) {
  if (!Number.isFinite(nanoseconds)) return 'Unavailable'
  return `${(nanoseconds / 1e9).toFixed(2)} s`
}

function DetailIcon({ name }) {
  const iconContent = {
    general: <><circle cx="12" cy="12" r="8" /><path d="M12 11v5m0-8h.01" /></>,
    resources: <><path d="M5 19v-5m7 5V5m7 14v-9" /><path d="M3 19h18" /></>,
    network: <><circle cx="6" cy="7" r="2" /><circle cx="18" cy="7" r="2" /><circle cx="12" cy="17" r="2" /><path d="m8 8 3 7m5-7-3 7M8 7h8" /></>,
    health: <><path d="M3 12h4l2-5 4 10 2-5h6" /></>,
    storage: <><ellipse cx="12" cy="5" rx="8" ry="3" /><path d="M4 5v14c0 1.7 16 1.7 16 0V5m-16 7c0 1.7 16 1.7 16 0" /></>,
  }[name]

  return (
    <svg className="container-detail-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      {iconContent}
    </svg>
  )
}

function DetailGroup({ title, icon, children }) {
  return (
    <section className="container-detail-group">
      <h3><DetailIcon name={icon} />{title}</h3>
      {children}
    </section>
  )
}

function DetailField({ label, value, onCopy }) {
  const displayValue = value === null || value === undefined || value === ''
    ? 'Unavailable'
    : String(value)
  return (
    <div className="container-detail-field">
      <dt>{label}</dt>
      <dd>
        <span>{displayValue}</span>
        {onCopy && displayValue !== 'Unavailable' && (
          <button type="button" className="copy-button" onClick={onCopy}>
            <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <rect x="5" y="5" width="9" height="9" rx="1" />
              <path d="M11 5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h2" />
            </svg>
            Copy
          </button>
        )}
      </dd>
    </div>
  )
}

function ContainerCard({ container }) {
  const [expanded, setExpanded] = useState(false)
  const [details, setDetails] = useState(null)
  const [loadingDetails, setLoadingDetails] = useState(false)
  const [detailsError, setDetailsError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [copyMessage, setCopyMessage] = useState('')
  const containerId = container.full_id || container.id

  useEffect(() => {
    if (!expanded || details) return undefined
    const controller = new AbortController()
    const requestTimer = window.setTimeout(() => {
      setLoadingDetails(true)
      setDetailsError(null)

      fetch(`${API_BASE_URL}/containers/${encodeURIComponent(containerId)}/details`, {
        signal: controller.signal,
      })
        .then(async (response) => {
          if (!response.ok) {
            let message = `Unable to load details (${response.status})`
            try {
              const body = await response.json()
              if (body.detail) message = body.detail
            } catch {
              // The status text above remains useful when the response has no JSON body.
            }
            throw new Error(message)
          }
          return response.json()
        })
        .then((data) => {
          if (!controller.signal.aborted) setDetails(data)
        })
        .catch((error) => {
          if (error.name !== 'AbortError' && !controller.signal.aborted) {
            setDetailsError(error.message || 'Unable to load container details')
          }
        })
        .finally(() => {
          setLoadingDetails(false)
        })
    }, 0)

    return () => {
      window.clearTimeout(requestTimer)
      controller.abort()
    }
  }, [containerId, details, expanded, reloadKey])

  async function copyValue(value, label) {
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard access unavailable')
      await navigator.clipboard.writeText(value)
      setCopyMessage(`${label} copied`)
    } catch {
      setCopyMessage(`Could not copy ${label.toLowerCase()}`)
    }
  }

  const status = container.status || 'unknown'
  const health = container.health_status
  const statusTone = health === 'unhealthy' || status === 'dead'
    ? 'critical'
    : status === 'running'
      ? health === 'starting' ? 'warning' : 'healthy'
      : 'stopped'
  const healthTone = health === 'healthy'
    ? 'healthy'
    : health === 'unhealthy'
      ? 'critical'
      : health === 'starting'
        ? 'warning'
        : 'muted'
  const memoryLimitLabel = container.memory_limit_configured === false
    ? 'No limit configured'
    : container.memory_limit_configured === true
      ? formatDetailBytes(container.memory_limit_bytes)
      : 'Unavailable'
  const memoryPercent = Number.isFinite(container.memory_usage_bytes)
    && container.memory_limit_configured === true
    && Number.isFinite(container.memory_limit_bytes)
    && container.memory_limit_bytes > 0
    ? `${((container.memory_usage_bytes / container.memory_limit_bytes) * 100).toFixed(1)}%`
    : container.memory_limit_configured === false ? 'Not applicable' : 'Unavailable'
  const detail = details || {}
  const resourceUsage = detail.resource_usage || {}
  const network = detail.network || {}
  const healthCheck = detail.health_check || {}

  return (
    <article className={`container-card container-card--${statusTone}`}>
      <button
        className="container-card-summary"
        type="button"
        aria-expanded={expanded}
        aria-controls={`container-details-${container.id}`}
        onClick={() => setExpanded((previous) => !previous)}
      >
        <span className="container-summary-name">
          <strong>{container.name || 'Unnamed container'}</strong>
          <code>{container.id}</code>
        </span>
        <span className={`state-value state-value--${statusTone} container-summary-status`}>
          <i aria-hidden="true" />
          {status}
        </span>
        <span className={`health-value health-value--${healthTone} container-summary-health`}>
          {health || 'No health check'}
        </span>
        <span className="container-summary-metric">
          <small>CPU</small>
          <strong>{Number.isFinite(container.cpu_percent) ? `${container.cpu_percent.toFixed(1)}%` : 'Unavailable'}</strong>
        </span>
        <span className="container-summary-metric">
          <small>Memory / limit</small>
          <strong>{formatDetailBytes(container.memory_usage_bytes)} / {memoryLimitLabel}</strong>
          <small>{memoryPercent}</small>
        </span>
        <span className="container-summary-metric">
          <small>Uptime</small>
          <strong>{status === 'running' ? formatUptime(container.started_at) : '—'}</strong>
        </span>
        <span className="container-summary-metric">
          <small>Restarts</small>
          <strong>{Number.isFinite(container.restart_count) ? container.restart_count : 'Unavailable'}</strong>
        </span>
        <span className={`container-chevron${expanded ? ' container-chevron--open' : ''}`} aria-hidden="true" />
      </button>

      {expanded && (
        <div className="container-card-details" id={`container-details-${container.id}`}>
          {loadingDetails && <p className="container-detail-message" role="status">Loading container details…</p>}
          {detailsError && (
            <div className="container-detail-error" role="alert">
              <span>{detailsError}</span>
              <button
                type="button"
                onClick={() => {
                  setDetailsError(null)
                  setLoadingDetails(false)
                  setReloadKey((key) => key + 1)
                }}
              >
                Retry
              </button>
            </div>
          )}
          {details && (
            <>
              <div className="container-detail-grid">
                <DetailGroup title="General information" icon="general">
                  <dl>
                    <DetailField
                      label="Full container ID"
                      value={detail.container_id}
                      onCopy={() => copyValue(detail.container_id, 'Container ID')}
                    />
                    <DetailField label="Docker image" value={detail.image} />
                    <DetailField label="Image tag" value={detail.image_tag || 'Not specified'} />
                    <DetailField label="Image digest" value={detail.image_digest} />
                    <DetailField label="Created" value={formatTimestamp(detail.created_at)} />
                    <DetailField label="Started at" value={formatTimestamp(container.started_at || detail.started_at)} />
                    <DetailField label="Finished at" value={formatTimestamp(container.finished_at || detail.finished_at)} />
                    <DetailField label="Current status" value={status} />
                    <DetailField
                      label="Exit code"
                      value={status === 'exited' || status === 'dead' ? container.exit_code : 'Unavailable'}
                    />
                  </dl>
                </DetailGroup>

                <DetailGroup title="Resource usage" icon="resources">
                  <dl>
                    <DetailField
                      label="CPU"
                      value={Number.isFinite(container.cpu_percent) ? `${container.cpu_percent.toFixed(1)}%` : 'Unavailable'}
                    />
                    <DetailField label="Memory used" value={formatDetailBytes(container.memory_usage_bytes)} />
                    <DetailField label="Memory limit" value={memoryLimitLabel} />
                    <DetailField label="Memory usage" value={memoryPercent} />
                    <DetailField label="Network received total" value={formatDetailBytes(container.network_received_bytes)} />
                    <DetailField label="Network transmitted total" value={formatDetailBytes(container.network_transmitted_bytes)} />
                    <DetailField label="Restart count" value={container.restart_count} />
                    <DetailField label="Writable layer size" value={formatDetailBytes(resourceUsage.writable_layer_size_bytes)} />
                  </dl>
                </DetailGroup>

                <DetailGroup title="Network" icon="network">
                  <dl>
                    <DetailField label="Container IP" value={network.ip_address || 'Unavailable'} />
                    <DetailField label="Network mode" value={network.mode} />
                    <DetailField
                      label="Connected networks"
                      value={network.networks?.length
                        ? network.networks.map((item) => `${item.name}${item.ip_address ? ` (${item.ip_address})` : ''}`).join(', ')
                        : 'Not configured'}
                    />
                    <DetailField
                      label="Published ports"
                      value={network.published_ports?.length
                        ? network.published_ports.map((port) => (
                          `${port.host_ip || '*'}:${port.host_port || 'Unavailable'} → ${port.container_port}`
                        )).join(', ')
                        : 'Not configured'}
                    />
                  </dl>
                </DetailGroup>

                <DetailGroup title="Health and events" icon="health">
                  <dl>
                    <DetailField
                      label="Health status"
                      value={health || (healthCheck.configured ? 'Unavailable' : 'Not configured')}
                    />
                    <DetailField
                      label="Health check"
                      value={healthCheck.configured ? 'Configured' : 'Not configured'}
                    />
                    <DetailField
                      label="Check interval"
                      value={healthCheck.configured ? formatHealthCheckValue(healthCheck.interval_ns) : 'Not configured'}
                    />
                    <DetailField
                      label="Check timeout"
                      value={healthCheck.configured ? formatHealthCheckValue(healthCheck.timeout_ns) : 'Not configured'}
                    />
                    <DetailField
                      label="Start period"
                      value={healthCheck.configured ? formatHealthCheckValue(healthCheck.start_period_ns) : 'Not configured'}
                    />
                    <DetailField label="Check retries" value={healthCheck.configured ? healthCheck.retries : 'Not configured'} />
                    <DetailField label="Error message" value={container.error_message || 'None reported'} />
                  </dl>
                  {healthCheck.configured && healthCheck.recent_checks?.length > 0 && (
                    <div className="container-events">
                      <h4>Recent health checks</h4>
                      <ul>
                        {healthCheck.recent_checks.map((check, index) => (
                          <li key={`${check.started_at}-${index}`}>
                            <strong>Exit {check.exit_code ?? 'Unavailable'}</strong>
                            <time>{formatTimestamp(check.completed_at || check.started_at)}</time>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  <div className="container-events">
                    <h4>Recorded lifecycle events</h4>
                    {!detail.events_available ? (
                      <p>Unavailable</p>
                    ) : detail.events?.length ? (
                      <ul>
                        {detail.events.map((event, index) => (
                          <li key={`${event.timestamp}-${event.event_type}-${index}`}>
                            <strong>{event.event_type || 'Unknown event'}</strong>
                            <time>{formatTimestamp(event.timestamp ? new Date(event.timestamp * 1000).toISOString() : null)}</time>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p>
                        No events recorded in the last 24 hours.
                        {detail.event_collection_started_at
                          ? ` Collection began ${formatTimestamp(new Date(detail.event_collection_started_at * 1000).toISOString())}.`
                          : ' Event history may be incomplete.'}
                      </p>
                    )}
                  </div>
                </DetailGroup>

                <DetailGroup title="Storage" icon="storage">
                  {detail.mounts?.length ? (
                    <div className="container-mount-list">
                      {detail.mounts.map((mount, index) => (
                        <dl className="container-mount" key={`${mount.destination}-${index}`}>
                          <DetailField label="Type" value={mount.type} />
                          <DetailField
                            label="Host source"
                            value={mount.source}
                            onCopy={mount.source ? () => copyValue(mount.source, 'Host path') : null}
                          />
                          <DetailField
                            label="Container path"
                            value={mount.destination}
                            onCopy={mount.destination ? () => copyValue(mount.destination, 'Container path') : null}
                          />
                          <DetailField
                            label="Access"
                            value={mount.read_write === true ? 'Read/write' : mount.read_write === false ? 'Read-only' : 'Unavailable'}
                          />
                          <DetailField label="Mode" value={mount.mode} />
                        </dl>
                      ))}
                    </div>
                  ) : <p className="container-detail-message">No mounts reported.</p>}
                </DetailGroup>
              </div>
              {copyMessage && <p className="copy-feedback" role="status">{copyMessage}</p>}
            </>
          )}
        </div>
      )}
    </article>
  )
}

function ContainerList({ containers }) {
  return (
    <div className="container-list" role="list" aria-label="Docker containers">
      {containers.map((container) => (
        <div role="listitem" key={container.id}>
          <ContainerCard container={container} />
        </div>
      ))}
    </div>
  )
}

function DiskList({ disks }) {
  if (!disks?.length) {
    return <p className="resource-empty">No disk or partition data available.</p>
  }

  return (
    <div className="disk-list">
      {disks.map((disk, index) => {
        const usage = disk.usage_percent !== null
          && disk.usage_percent !== undefined
          && Number.isFinite(Number(disk.usage_percent))
          ? Math.min(100, Math.max(0, Number(disk.usage_percent)))
          : null
        const key = `${disk.device || disk.mountpoint || 'disk'}-${index}`
        return (
          <div className="disk-entry" key={key}>
            <div className="disk-entry-heading">
              <strong>{disk.drive_name || disk.device || 'Unknown device'}</strong>
              <span>{disk.model || 'Model not reported'}</span>
            </div>
            <div className="disk-entry-meta">
              <code>{disk.mountpoint || 'Not mounted'}</code>
              <span>{disk.filesystem || 'Filesystem unavailable'}</span>
            </div>
            <div className="disk-capacity">
              <span>{formatBytes(disk.used_bytes)} used</span>
              <span>{usage === null ? '—' : `${usage.toFixed(1)}%`}</span>
            </div>
            <div
              className="resource-meter disk-meter"
              role="meter"
              aria-label={`${disk.mountpoint || disk.device || 'Disk'} usage`}
              aria-valuemin="0"
              aria-valuemax="100"
              aria-valuenow={usage === null ? undefined : usage}
              aria-valuetext={usage === null ? 'Unavailable' : `${usage.toFixed(1)} percent`}
            >
              <span style={{ width: `${usage || 0}%` }} />
            </div>
            <div className="disk-entry-meta">
              <span>Total {formatBytes(disk.total_bytes)}</span>
              <span>Available {formatBytes(disk.available_bytes)}</span>
            </div>
          </div>
        )
      })}
    </div>
  )
}

function NetworkInterfaces({ network }) {
  if (!network?.interfaces?.length) {
    return <p className="resource-empty">No network interfaces detected.</p>
  }

  return (
    <div className="network-list">
      {network.interfaces.map((networkInterface) => (
        <div className="network-entry" key={networkInterface.name}>
          <div className="network-entry-heading">
            <strong>{networkInterface.name}</strong>
            <span className={`interface-state interface-state--${networkInterface.status}`}>
              {networkInterface.status}
            </span>
          </div>
          <div className="network-speeds">
            <span><b>↓</b> {formatRate(networkInterface.download_bytes_per_second)}</span>
            <span><b>↑</b> {formatRate(networkInterface.upload_bytes_per_second)}</span>
          </div>
          <p className="network-address">
            {networkInterface.ip_addresses?.length
              ? networkInterface.ip_addresses.join(' · ')
              : 'No IP address reported'}
          </p>
        </div>
      ))}
    </div>
  )
}

function AiPanel() {
  const [status, setStatus] = useState(null)
  const [analysis, setAnalysis] = useState(null)
  const [analysisLoading, setAnalysisLoading] = useState(false)
  const [analysisError, setAnalysisError] = useState('')
  const [question, setQuestion] = useState('')
  const [useRag, setUseRag] = useState(true)
  const [chatProvider, setChatProvider] = useState('ollama')
  const [chatStatus, setChatStatus] = useState(null)
  const [chatLoading, setChatLoading] = useState(false)
  const [chatStarted, setChatStarted] = useState(false)
  const [chatError, setChatError] = useState('')
  const [messages, setMessages] = useState([])
  const chatMessagesRef = useRef(null)

  useEffect(() => {
    const chatMessages = chatMessagesRef.current
    if (chatMessages) chatMessages.scrollTop = chatMessages.scrollHeight
  }, [messages, chatLoading])

  useEffect(() => {
    let active = true
    const fetchStatus = () => {
      fetch(`${API_BASE_URL}/ai/status`)
        .then((response) => {
          if (!response.ok) throw new Error('Unable to check AI status')
          return response.json()
        })
        .then((data) => {
          if (active) setStatus(data)
        })
        .catch(() => {
          if (active) {
            setStatus({
              status: 'offline',
              model: 'qwen2.5:3b',
              model_available: false,
            })
          }
        })
    }

    fetchStatus()
    const interval = setInterval(fetchStatus, 30000)
    return () => {
      active = false
      clearInterval(interval)
    }
  }, [])

  useEffect(() => {
    if (chatProvider !== 'azure') return

    let active = true
    const fetchChatStatus = () => {
      fetch(`${API_BASE_URL}/ai/status?provider=${chatProvider}`)
        .then((response) => {
          if (!response.ok) throw new Error('Unable to check AI provider status')
          return response.json()
        })
        .then((data) => {
          if (active) setChatStatus(data)
        })
        .catch(() => {
          if (active) {
            setChatStatus({
              status: 'offline',
              model: chatProvider === 'azure' ? 'gpt-4.1-mini' : 'qwen2.5:3b',
              model_available: false,
            })
          }
        })
    }

    fetchChatStatus()
    const interval = setInterval(fetchChatStatus, 30000)
    return () => {
      active = false
      clearInterval(interval)
    }
  }, [chatProvider])

  useEffect(() => {
    fetch(`${API_BASE_URL}/ai/insights?limit=1`)
      .then(async (response) => {
        if (!response.ok) throw new Error('Unable to load previous analysis')
        return response.json()
      })
      .then((insights) => {
        if (insights.length > 0) setAnalysis(insights[0])
      })
      .catch((error) => {
        setAnalysisError(error.message || 'Unable to load previous analysis')
      })
  }, [])

  async function requestJson(path, options) {
    const response = await fetch(`${API_BASE_URL}${path}`, options)
    const body = await response.json().catch(() => ({}))
    if (!response.ok) {
      throw new Error(body.detail || `Request failed (${response.status})`)
    }
    return body
  }

  async function analyzeServer() {
    setAnalysisLoading(true)
    setAnalysisError('')
    try {
      setAnalysis(await requestJson('/ai/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ hours: 24 }),
      }))
    } catch (error) {
      setAnalysisError(error.message || 'Unable to analyze the server')
    } finally {
      setAnalysisLoading(false)
    }
  }

  async function sendQuestion(event) {
    event.preventDefault()
    const message = question.trim()
    if (!message || chatLoading) return

    setQuestion('')
    setChatError('')
    setMessages((current) => [
      ...current,
      { role: 'user', text: message },
      { role: 'assistant', text: '', streaming: true },
    ])
    setChatLoading(true)
    setChatStarted(false)
    try {
      const completion = await streamNdjsonResponse(`${API_BASE_URL}/ai/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message,
          hours: 24,
          use_rag: useRag,
          provider: chatProvider,
        }),
      }, (token) => {
        setChatStarted(true)
        setMessages((current) => current.map((item, index) => (
          index === current.length - 1
            ? { ...item, text: item.text + token }
            : item
        )))
      })
      setMessages((current) => current.map((item, index) => (
        index === current.length - 1
          ? {
            ...item,
            streaming: false,
            elapsedSeconds: completion.elapsed_seconds,
          }
          : item
      )))
    } catch (error) {
      setMessages((current) => {
        const lastMessage = current[current.length - 1]
        if (lastMessage?.role !== 'assistant') return current
        if (!lastMessage.text) return current.slice(0, -1)
        return [
          ...current.slice(0, -1),
          { ...lastMessage, streaming: false },
        ]
      })
      setChatError(error.message || 'Unable to get an AI response')
    } finally {
      setChatLoading(false)
      setChatStarted(false)
    }
  }

  const statusLabel = status?.status === 'online'
    ? 'Online'
    : status?.status === 'model_unavailable'
      ? 'Model unavailable'
      : status?.status === 'offline'
        ? 'Offline'
        : 'Checking'
  const activeChatStatus = chatProvider === 'ollama' ? status : chatStatus

  return (
    <section className="ai-panel" aria-labelledby="ai-heading">
      <header className="ai-header">
        <div>
          <p className="eyebrow">Local Ollama · read-only</p>
          <h2 id="ai-heading">ServerWatch AI</h2>
        </div>
        <div className={`ai-status ai-status--${status?.status || 'checking'}`} role="status">
          <span className="status-dot" aria-hidden="true" />
          <span>{statusLabel}</span>
          <code>{status?.model || 'qwen2.5:3b'}</code>
        </div>
      </header>

      <div className="ai-grid">
        <article className="ai-card">
          <div className="ai-card-heading">
            <div>
              <p className="eyebrow">Manual report · last 24 hours</p>
              <h3>Server analysis</h3>
            </div>
            <button
              className="ai-button"
              type="button"
              onClick={analyzeServer}
              disabled={analysisLoading || status?.status !== 'online'}
            >
              {analysisLoading && <span className="loading-indicator" aria-hidden="true" />}
              {analysisLoading ? 'Analyzing…' : 'Analyze server'}
            </button>
          </div>

          {analysisError && <p className="ai-error" role="alert">{analysisError}</p>}
          {analysis ? (
            <div className="analysis-content">
              <div className="analysis-title">
                <h4>{analysis.title}</h4>
                <span className={`severity severity--${analysis.severity}`}>
                  {analysis.severity}
                </span>
              </div>
              <p>{analysis.explanation}</p>
              <div className="recommendation">
                <span>Suggested next step</span>
                <p>{analysis.recommendation}</p>
              </div>
              <footer className="analysis-meta">
                <span>{analysis.created_at
                  ? `Generated ${new Date(analysis.created_at * 1000).toLocaleString()}`
                  : 'Saved analysis'}</span>
                <code>{analysis.model_name || status?.model || 'qwen2.5:3b'}</code>
              </footer>
            </div>
          ) : (
            !analysisError && (
              <p className="ai-empty">
                Request an analysis to review current metrics, available history, Docker status,
                and monitoring events.
              </p>
            )
          )}
        </article>

        <article className="ai-card ai-chat-card">
          <div className="ai-card-heading">
            <div>
              <p className="eyebrow">Ask about this host</p>
              <h3>AI chat</h3>
            </div>
            <label className="chat-provider">
              <span>Provider</span>
              <select
                value={chatProvider}
                onChange={(event) => setChatProvider(event.target.value)}
                disabled={chatLoading}
              >
                <option value="ollama">Ollama</option>
                <option value="azure">Azure GPT-4.1 mini</option>
              </select>
            </label>
          </div>
          <div className="chat-messages" aria-live="polite" ref={chatMessagesRef}>
            {messages.length === 0 && (
              <p className="ai-empty">
                Ask about CPU, memory, disk trends, server health, or Docker containers.
              </p>
            )}
            {messages.map((message, index) => (
              <div className={`chat-message chat-message--${message.role}`} key={index}>
                <span>{message.role === 'user' ? 'You' : 'ServerWatch AI'}</span>
                <p>{message.text || (message.streaming ? ' ' : '')}</p>
                {message.elapsedSeconds != null && (
                  <small className="chat-elapsed">
                    Completed in {formatElapsed(message.elapsedSeconds)}
                  </small>
                )}
              </div>
            ))}
            {chatLoading && (
              <p className="chat-pending" role="status">
                <span className="loading-indicator" aria-hidden="true" />
                {chatStarted
                  ? 'Streaming response…'
                  : `Waiting for ${chatProvider === 'azure' ? 'Azure OpenAI' : 'Ollama'}…`}
              </p>
            )}
          </div>
          {chatError && <p className="ai-error" role="alert">{chatError}</p>}
          <label className="chat-rag-toggle">
            <input
              type="checkbox"
              checked={useRag}
              onChange={(event) => setUseRag(event.target.checked)}
            />
            <span>Use historical incident retrieval (RAG)</span>
          </label>
          <div
            className={`chat-provider-status chat-provider-status--${activeChatStatus?.status || 'checking'}`}
            role="status"
          >
            {activeChatStatus?.status === 'online'
              ? 'Online'
              : activeChatStatus?.status === 'model_unavailable'
                ? 'Model unavailable'
                : activeChatStatus?.status === 'offline'
                  ? 'Offline'
                  : 'Checking'}
            {activeChatStatus?.model && <code>{activeChatStatus.model}</code>}
          </div>
          <form className="chat-form" onSubmit={sendQuestion}>
            <label className="visually-hidden" htmlFor="ai-question">Ask ServerWatch AI</label>
            <input
              id="ai-question"
              type="text"
              maxLength={1000}
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="Ask a question about your server…"
              disabled={chatLoading || activeChatStatus?.status !== 'online'}
            />
            <button
              className="ai-button"
              type="submit"
              disabled={chatLoading || !question.trim() || activeChatStatus?.status !== 'online'}
            >
              Send
            </button>
          </form>
        </article>
      </div>
    </section>
  )
}

function App() {
  const [metrics, setMetrics] = useState(null)
  const [connected, setConnected] = useState(false)
  const [lastUpdated, setLastUpdated] = useState(null)
  const [history, setHistory] = useState({ cpu: [], ram: [], disk: [] })
  const [hardware, setHardware] = useState(null)
  const [hardwareError, setHardwareError] = useState('')
  const [network, setNetwork] = useState(null)
  const [networkError, setNetworkError] = useState('')
  const [containers, setContainers] = useState(null)
  const [containersError, setContainersError] = useState('')
  const [activeTab, setActiveTab] = useState('dashboard')

  useEffect(() => {
    const fetchMetrics = () => {
      fetch(`${API_BASE_URL}/metrics`)
        .then((res) => res.json())
        .then((data) => {
          setMetrics(data)
          setConnected(true)
          setLastUpdated(new Date())
          setHistory((current) => ({
            cpu: [...current.cpu.slice(-23), Number(data.cpu_percent) || 0],
            ram: [...current.ram.slice(-23), Number(data.ram_percent) || 0],
            disk: [...current.disk.slice(-23), Number(data.disk_percent) || 0],
          }))
        })
        .catch(() => setConnected(false))
    }

    fetchMetrics()
    const interval = setInterval(fetchMetrics, 2000)
    return () => clearInterval(interval)
  }, [])

  useEffect(() => {
    let active = true
    const fetchHardware = () => {
      fetch(`${API_BASE_URL}/hardware`)
        .then(async (response) => {
          if (!response.ok) {
            const body = await response.json().catch(() => ({}))
            throw new Error(body.detail || 'Unable to load hardware information')
          }
          return response.json()
        })
        .then((data) => {
          if (!active) return
          setHardware(data)
          setHardwareError('')
        })
        .catch((error) => {
          if (active) setHardwareError(error.message || 'Unable to load hardware information')
        })
    }

    fetchHardware()
    const interval = setInterval(fetchHardware, 30000)
    return () => {
      active = false
      clearInterval(interval)
    }
  }, [])

  useEffect(() => {
    let active = true
    const fetchNetwork = () => {
      fetch(`${API_BASE_URL}/network`)
        .then(async (response) => {
          if (!response.ok) {
            const body = await response.json().catch(() => ({}))
            throw new Error(body.detail || 'Unable to load network information')
          }
          return response.json()
        })
        .then((data) => {
          if (!active) return
          setNetwork(data)
          setNetworkError('')
        })
        .catch((error) => {
          if (active) setNetworkError(error.message || 'Unable to load network information')
        })
    }

    fetchNetwork()
    const interval = setInterval(fetchNetwork, 2000)
    return () => {
      active = false
      clearInterval(interval)
    }
  }, [])

  useEffect(() => {
    const fetchContainers = () => {
      fetch(`${API_BASE_URL}/containers`)
        .then(async (res) => {
          if (!res.ok) {
            const body = await res.json().catch(() => ({}))
            throw new Error(body.detail || 'Unable to load Docker containers')
          }
          return res.json()
        })
        .then((data) => {
          setContainers(data)
          setContainersError('')
        })
        .catch((error) => {
          setContainersError(error.message || 'Unable to load Docker containers')
        })
    }

    fetchContainers()
    const interval = setInterval(fetchContainers, 5000)
    return () => clearInterval(interval)
  }, [])

  const uptime = metrics ? formatDuration(metrics.uptime_seconds) : null
  const updatedTime = lastUpdated
    ? lastUpdated.toLocaleTimeString(['en-GB'], {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    })
    : 'Waiting for data'

  const cpu = hardware?.cpu
  const ram = hardware?.ram
  const resourceValue = (value) => (
    value !== null && value !== undefined && value !== ''
    && Number.isFinite(Number(value))
      ? Number(value)
      : null
  )

  return (
    <main className="dashboard">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">SW</span>
          <div>
            <p className="eyebrow">Infrastructure monitor</p>
            <h1>ServerWatch</h1>
          </div>
        </div>

        <div className="header-meta">
          <div className="host-identity">
            <span className="meta-label">Host</span>
            <strong>{metrics?.hostname || 'Home'}</strong>
            {uptime && <span className="uptime">Uptime {uptime}</span>}
          </div>
          <div className={`connection-status ${connected ? 'is-connected' : ''}`}>
            <span className="status-dot" aria-hidden="true" />
            <div>
              <strong>{connected ? 'Connected' : 'Reconnecting'}</strong>
              <span>Updated {updatedTime}</span>
            </div>
          </div>
        </div>
      </header>

      <nav className="main-tabs" role="tablist" aria-label="ServerWatch sections">
        {[
          ['dashboard', 'Dashboard'],
          ['ai', 'AI Agent'],
        ].map(([tab, label]) => (
          <button
            key={tab}
            id={`tab-${tab}`}
            className={`main-tab ${activeTab === tab ? 'is-active' : ''}`}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            aria-controls={`panel-${tab}`}
            onClick={() => setActiveTab(tab)}
          >
            {label}
          </button>
        ))}
      </nav>

      <section
        id="panel-dashboard"
        className="tab-panel"
        role="tabpanel"
        aria-labelledby="tab-dashboard"
        hidden={activeTab !== 'dashboard'}
      >
        {metrics ? (
          <section className="metrics-section" aria-label="System resources">
            <div className="section-heading">
              <div>
                <p className="eyebrow">Host telemetry</p>
                <h2>System resources</h2>
              </div>
              <span className="section-note">Live · metrics 2 sec · hardware 30 sec</span>
            </div>

            {hardwareError && <p className="resource-error" role="status">{hardwareError}</p>}
            <div className="resources-grid">
              <ResourcePanel
                title="CPU"
                className="cpu-resource"
                tooltip={(
                  <span>
                    Processor utilization is current activity, not total CPU capacity. CPU model,
                    core counts, frequency, and temperature are shown only when detected.
                  </span>
                )}
              >
                <div className="resource-primary">
                  <strong>{resourceValue(metrics.cpu_percent) === null
                    ? '—'
                    : `${Number(metrics.cpu_percent).toFixed(1)}%`}</strong>
                  <span>Current usage</span>
                </div>
                <div className="resource-meter" role="meter" aria-label="CPU usage"
                  aria-valuemin="0" aria-valuemax="100"
                  aria-valuenow={resourceValue(metrics.cpu_percent) ?? undefined}>
                  <span style={{
                    width: `${Math.min(100, Math.max(0, resourceValue(metrics.cpu_percent) || 0))}%`,
                  }} />
                </div>
                <dl className="resource-details">
                  <dt>Model</dt><dd>{cpu?.model || 'Not reported'}</dd>
                  <dt>Cores / threads</dt>
                  <dd>{cpu?.physical_cores ?? '—'} / {cpu?.logical_cores ?? '—'}</dd>
                  <dt>Frequency</dt>
                  <dd>{Number.isFinite(cpu?.frequency_mhz)
                    ? `${cpu.frequency_mhz.toFixed(0)} MHz`
                    : 'Not reported'}</dd>
                  <dt>Temperature</dt>
                  <dd>{Number.isFinite(cpu?.temperature_c)
                    ? `${cpu.temperature_c.toFixed(1)} °C`
                    : 'Unavailable'}</dd>
                </dl>
              </ResourcePanel>

              <ResourcePanel
                title="RAM"
                className="ram-resource"
                tooltip={(
                  <span>
                    Used, total, and available memory come from the host memory API. Memory type
                    and speed are shown only when the operating system reports them.
                  </span>
                )}
              >
                <div className="resource-primary">
                  <strong>{resourceValue(metrics.ram_percent) === null
                    ? '—'
                    : `${Number(metrics.ram_percent).toFixed(1)}%`}</strong>
                  <span>Usage</span>
                </div>
                <div className="resource-meter" role="meter" aria-label="RAM usage"
                  aria-valuemin="0" aria-valuemax="100"
                  aria-valuenow={resourceValue(metrics.ram_percent) ?? undefined}>
                  <span style={{
                    width: `${Math.min(100, Math.max(0, resourceValue(metrics.ram_percent) || 0))}%`,
                  }} />
                </div>
                <dl className="resource-details">
                  <dt>Used</dt><dd>{formatMemory(ram?.used_bytes)}</dd>
                  <dt>Total</dt><dd>{formatMemory(ram?.total_bytes)}</dd>
                  <dt>Available</dt><dd>{formatMemory(ram?.available_bytes)}</dd>
                  <dt>Type / speed</dt>
                  <dd>{ram?.memory_type || 'Not reported'} · {
                    ram?.memory_speed || 'Not reported'
                  }</dd>
                </dl>
              </ResourcePanel>

              <ResourcePanel
                title="Disk"
                className="disk-resource"
                tooltip="Mounted filesystems and detected partitions. Capacity values are omitted where the OS cannot provide filesystem usage."
              >
                <DiskList disks={hardware?.disks} />
              </ResourcePanel>

              <ResourcePanel
                title="Network"
                className="network-resource"
                tooltip="Interface rates are calculated from successive real byte counters. Rates are unavailable until a second sample is collected."
              >
                <div className="network-totals">
                  <span>↓ {formatBytes(network?.total_bytes_downloaded)}</span>
                  <span>↑ {formatBytes(network?.total_bytes_uploaded)}</span>
                </div>
                {networkError && <p className="resource-error" role="status">{networkError}</p>}
                <NetworkInterfaces network={network} />
              </ResourcePanel>
            </div>

            <section className="trend-panel" aria-label="Recent resource trend">
              <div className="trend-heading">
                <h2>Recent activity</h2>
                <span>Samples from this session</span>
              </div>
              <div className="trend-grid">
                <div className="trend-row">
                  <span>CPU</span>
                  <Trend history={history.cpu} accent="#c39b57" />
                </div>
                <div className="trend-row">
                  <span>RAM</span>
                  <Trend history={history.ram} accent="#c39b57" />
                </div>
                <div className="trend-row">
                  <span>Disk</span>
                  <Trend history={history.disk} accent="#c39b57" />
                </div>
              </div>
            </section>
          </section>
        ) : (
          <section className="metrics-loading" role="status">
            <span className="loading-indicator" aria-hidden="true" />
            <div>
              <h2>Waiting for host metrics</h2>
              <p>ServerWatch will update as soon as Home is reachable.</p>
            </div>
          </section>
        )}

        <section className="containers-panel" aria-labelledby="containers-heading">
          <div className="containers-header">
            <div>
              <p className="eyebrow">Docker runtime</p>
              <h2 id="containers-heading">Containers</h2>
            </div>
            <span className="container-count">
              {containers === null ? '—' : `${containers.length} total`}
              <span> · refresh 5 sec</span>
            </span>
          </div>

          {containersError && (
            <p className="containers-error" role="alert">{containersError}</p>
          )}
          {containers === null ? (
            <p className="containers-message">Loading container inventory…</p>
          ) : containers.length === 0 ? (
            <p className="containers-message">No containers found.</p>
          ) : (
            <ContainerList containers={containers} />
          )}
        </section>
      </section>

      <section
        id="panel-ai"
        className="tab-panel"
        role="tabpanel"
        aria-labelledby="tab-ai"
        hidden={activeTab !== 'ai'}
      >
        <AiPanel />
      </section>

    </main>
  )
}

export default App
