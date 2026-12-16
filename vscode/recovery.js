'use strict'

// Pure projection of recovery.py summaries, manifests, claims and history.jsonl.
// Limits are UTF-16 code units. Never parse a prefix of an oversized document.
const maxRows = 100
const maxRecords = 5000
const fileKinds = new Set(['archive', 'backup', 'artifacts', 'build-output'])
const states = new Set(['preparing', 'verified', 'quarantined', 'restored', 'purged',
  'needs-review', 'archived', 'indexed', 'applied', 'not-applied'])
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value)
const string = value => typeof value === 'string' && value.trim().length > 0
const warning = label => ({ label, icon: 'warning' })

function plain(value, limit = 240) {
  if (!string(value)) return 'unknown'
  return value.slice(0, limit).replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, ' ')
    .replaceAll('$(', '＄(') + (value.length > limit ? '…' : '')
}

function timestamp(value) {
  if (!string(value)) return 'unknown'
  const match = /^(\d{4}-\d\d-\d\d)(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?)?$/.exec(value)
  if (!match || !Number.isFinite(Date.parse(value)) ||
      new Date(match[1]).toISOString().slice(0, 10) !== match[1]) return 'unknown'
  return value
}

function decode(text) {
  try {
    const data = JSON.parse(text)
    if (object(data) && Object.hasOwn(data, 'items')) {
      return Array.isArray(data.items) ? data.items : [null]
    }
    // A raw claim contains target strings. A CLI export wraps rows in items.
    if (Array.isArray(data)) {
      return data.length && data.every(string)
        ? [{ state: 'claimed', path: data.join(', ') }] : [null]
    }
    // Preserve the top-level shape. A one-item list is still a history export.
    if (object(data) && data.product === 'agent-custodian' && data.schema === 1 &&
        'files' in data && !('item' in data) && !('ok' in data) &&
        data.state !== 'claimed' && data.state !== 'unavailable') return data
    return [data]
  } catch {
    // Preserve intact audit events on either side of a torn line.
    return text.split('\n', maxRecords + 1).map(line => {
      try {
        const event = JSON.parse(line)
        return object(event) && 'item' in event ? event : null
      } catch { return null }
    })
  }
}

function summary(data, fields) {
  if (!object(data)) return warning('Malformed record · unavailable')
  const manifest = 'product' in data || 'schema' in data || 'files' in data
  if (manifest && (data.product !== 'agent-custodian' || data.schema !== 1)) {
    return warning('Unsupported product or schema · unavailable')
  }
  const audit = 'item' in data || 'ok' in data
  if (audit && (manifest || !object(data.item) || typeof data.ok !== 'boolean')) {
    return warning('Malformed audit event · unavailable')
  }
  const item = audit ? data.item : data
  const id = plain(data.id, 64)
  // Search the complete path even when the displayed copy is abbreviated.
  if ((audit || data.state !== 'unavailable') && string(item.path) && item.path.length > 240) {
    fields.push(item.path)
  }
  const path = plain(item.path)
  if (!audit && data.state === 'claimed') {
    return { ...warning('Claim · active or interrupted'), description: id,
      tooltip: 'Manual review required\nTargets: ' + path }
  }
  if (!audit && data.state === 'unavailable') {
    return { ...warning('Record unavailable'), description: id }
  }
  const kind = plain(item.kind, 64)
  const at = timestamp(data.at)
  const state = audit ? (data.ok ? 'applied' : 'not-applied')
    : states.has(data.state) ? data.state : 'unknown'
  const phase = ['verified', 'preparing'].includes(state) ? state : data.phase
  const interrupted = phase === 'verified' || phase === 'preparing'
  const outcome = interrupted ? 'needs-review · phase ' + phase : state
  const partial = [kind, at, state, path].includes('unknown') ||
    (!audit && (!string(data.id) || !/^[a-f0-9]{32}$/.test(data.id))) ||
    (manifest && (!string(data.host_id) || !/^[a-f0-9]{32}$/.test(data.host_id) ||
      !string(data.plan_id) || !/^[a-f0-9]{24}$/.test(data.plan_id)))
  const details = [
    'Original path: ' + path, 'Destination: ' + plain(data.destination),
    'Project: ' + plain(audit ? item.repo : data.project),
    'Agent: ' + plain(item.agent || item.owner),
    'Plan: ' + plain(data.plan_id), 'Host: ' + plain(data.host_id)
  ]
  let retention = ''
  if (fileKinds.has(kind) && !audit) {
    const hold = data.hold === true ? 'held' : data.hold === false ? 'no hold reported' : 'hold unknown'
    let expires = timestamp(data.expires)
    if (!/(?:Z|[+-]\d\d:\d\d)$/.test(expires)) expires = 'unknown'
    if (manifest) {
      const days = data.retention_days === undefined ? 30 : data.retention_days
      if (!Number.isSafeInteger(days) || days < 1 || !/(?:Z|[+-]\d\d:\d\d)$/.test(at) ||
          Date.parse(expires) - Date.parse(at) !== days * 86400000) expires = 'unknown'
    }
    retention = ' · ' + hold + ' · expiry ' + expires
    details.push('Retention days: ' + (Number.isSafeInteger(data.retention_days) && data.retention_days > 0
      ? data.retention_days : 'unknown'), 'Current policy and purge eligibility unknown')
  }
  if (kind === 'worktree') {
    details.push('Branch: ' + plain(data.git?.branch), 'Commit: ' + plain(data.git?.head))
  }
  if (kind === 'run') {
    for (const key of ['sha256', 'receipt_sha256']) {
      const digest = data.package?.[key]
      details.push(key + ': ' + (string(digest) && /^[a-f0-9]{64}$/.test(digest) ? digest : 'unknown'))
    }
  }
  details.push('Reported metadata only · payload and restore conflicts unverified')
  return {
    label: (partial ? 'Incomplete · ' : '') + kind + ' · ' + outcome,
    description: at + (audit ? '' : ' · ' + id) + retention,
    tooltip: details.join('\n'),
    icon: partial || interrupted || state === 'needs-review' ? 'warning' : 'history'
  }
}

function recoveryRows(text, query = '', reviewManifest) {
  if (typeof text !== 'string' || text.length > 2 * 1024 * 1024) return [warning('Invalid or oversized history')]
  if (typeof query !== 'string' || query.length > 256) return [warning('Invalid or oversized search')]
  const needle = query.trim().toLowerCase()
  const decoded = text.trim() ? decode(text.trim()) : []
  const singleManifest = object(decoded)
  const records = singleManifest ? [decoded] : decoded
  const rows = []
  let hiddenWarnings = 0
  for (const record of records.slice(0, maxRecords)) {
    const fields = []
    const row = summary(record, fields)
    fields.push(row.label, row.description, row.tooltip?.split('\nReported metadata')[0])
    if (needle && !fields.some(s => s?.toLowerCase().includes(needle))) {
      if (row.icon === 'warning') hiddenWarnings++
      continue
    }
    // Filter on the same summary fields, then show only inert historical guidance.
    if (singleManifest && reviewManifest) return reviewManifest(text)
    rows.push(row)
    if (rows.length > maxRows) break
  }
  if (hiddenWarnings) rows.push(warning(hiddenWarnings + ' warning(s) outside search results'))
  if (records.length > maxRecords || rows.length > maxRows) {
    return [...rows.slice(0, maxRows - 1), warning('Partial history · record or result limit reached')]
  }
  return rows
}

module.exports = { recoveryRows }
