'use strict'

const states = ['protected', 'unknown', 'local_work', 'missing', 'review']
const flags = ['pending', 'retry', 'handoff', 'hold', 'review_open', 'retained']
const warning = 'Advisory only. Reports may be stale or incomplete. They cannot prove freshness, ' +
  'absence or ownership and cannot authorize any action.'
const count = n => Number.isSafeInteger(n) && n >= 0
const token = s => typeof s === 'string' && s.trim().length > 0
const alias = s => token(s) && /^[a-z][a-z0-9_]{0,31}$/.test(s)
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x)
const row = (label, description = '') => ({label, description})

function check(ok) {
  if (!ok) throw new Error('Invalid offline report')
}

// Count member separators before JSON.parse collapses duplicate (even escaped) keys.
// CLI numbers are decimal integers. Reject fractions before JS can round them.
function parse(text) {
  check(typeof text === 'string' && text.length <= 262144 && Buffer.byteLength(text) <= 262144)
  let members = 0, depth = 0, quoted = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (quoted && c === '\\') { i++; continue }
    if (c === '"') quoted = !quoted
    if (quoted) continue
    if (c === '.' || c === '-' || c === '+' || c === 'E' ||
        (c === 'e' && /[0-9]/.test(text[i-1]))) check(false)
    if (c === ':') members++
    if (c === '{' || c === '[') check(++depth <= 16)
    if (c === '}' || c === ']') depth--
  }
  const data = JSON.parse(text, (_, value) => {
    if (object(value)) {
      check(value.authorizes_changes === undefined || value.authorizes_changes === false)
      members -= Object.keys(value).length
    }
    if (typeof value === 'number') check(count(value))
    return value
  })
  check(members === 0)
  return data
}

function timestamp(at, shared) {
  check(count(at) && at <= 8640000000000)
  const age = Math.floor(Date.now() / 1000) - at
  const status = age < 0 ? 'Future timestamp' : !shared ? 'Freshness unknown' :
    age > 900 ? 'Stale' : 'Within 15 minutes, unverified'
  return new Date(at * 1000).toISOString() + ' · ' + status
}

function notice(data) {
  return data.advisory === true && data.authorizes_changes === false && data.warning === warning
}

function sharedRows(data, bytes) {
  const list = Object.hasOwn(data, 'reports')
  if (list) check(notice(data) && Object.keys(data).length === 4 && Array.isArray(data.reports))
  else check(bytes <= 65536)
  const reports = list ? data.reports : [data]
  const rows = [row('Shared inventory', reports.length + ' reports · coverage unverified')]
  const seen = new Set()
  for (const r of reports) {
    check(object(r) && r.schema === 1 && alias(r.project) && token(r.host) && /^[a-f0-9]{32}$/.test(r.host))
    const legacy = Object.keys(r).length === 5
    check(legacy || (notice(r) && Object.keys(r).length === 8))
    check(Array.isArray(r.runs) && r.runs.length > 0 && r.runs.length <= 256)
    const id = r.project + ' / ' + r.host
    check(!seen.has(id))
    seen.add(id)
    rows.push(row(id, timestamp(r.at, true) + (legacy ? ' · legacy' : '')))
    const names = new Set()
    for (const run of r.runs) {
      check(object(run) && Object.keys(run).length === 4 && alias(run.alias) && !names.has(run.alias))
      check(count(run.count) && count(run.bytes) && typeof run.hold === 'boolean')
      names.add(run.alias)
      rows.push(row('Run ' + run.alias, run.hold ? 'Held · protected' :
        run.count + ' files · ' + run.bytes + ' bytes · protected'))
    }
  }
  return rows
}

function snapshotRows(data) {
  check(data.version === 1 && data.cli === '0.16.0' && token(data.snapshot))
  check(object(data.runtimes) && object(data.expected) && Array.isArray(data.pages))
  const hosts = new Set(Object.values(data.runtimes))
  const [host] = hosts
  check(hosts.size === 1 && token(host) && Object.keys(data.runtimes).every(token))
  const cursors = new Map(), owners = new Map(), seen = new Set()
  const storage = data.storage === undefined || data.storage === 'local' ? 'Local (reported/default)' : 'Shared or unknown'
  let partial = data.online !== true || data.roster_complete !== true || data.lifecycle_complete !== true
  for (const [agent, tasks] of Object.entries(data.expected)) {
    check(token(agent) && Array.isArray(tasks))
    cursors.set(agent, null)
    for (const task of tasks) {
      check(token(task) && !owners.has(task))
      owners.set(task, agent)
    }
  }
  check(cursors.size)
  let busy = 0, uncertain = 0
  const visited = new Set()
  for (const page of data.pages) {
    const {agent, before, next, rows} = page
    check(Array.isArray(rows) && rows.length <= 200 && (next === null || token(next)))
    const cursor = JSON.stringify([agent, before])
    check(cursors.has(agent) && cursors.get(agent) === before && !visited.has(cursor))
    visited.add(cursor)
    if (next === null) cursors.delete(agent)
    else cursors.set(agent, next)
    if (page.ok !== true || page.snapshot !== data.snapshot) partial = true
    for (const task of rows) {
      check(task.agent === agent && owners.get(task.task) === agent && !seen.has(task.task))
      seen.add(task.task)
      if (['queued','running','dispatched','waiting_local_directory'].includes(task.status)) busy++
      if (task.status !== 'completed' || flags.some(key => task[key] !== false) ||
          !token(task.issue) || !token(task.session) || !token(task.path) ||
          !token(task.runtime) || !Object.hasOwn(data.runtimes, task.runtime) ||
          !count(task.activity) || !task.activity || task.activity > Date.now() / 1000) uncertain++
    }
  }
  const freshness = data.fresh === true ? 'Reported fresh, unverified' : data.fresh === false ? 'Stale' : 'Freshness unknown'
  return [
    row('Multica task snapshot · CLI 0.16.0', /^runner-[1-4]$/.test(host) ? host : 'Host alias unknown'),
    row('Storage', storage + ' · protected'),
    row(freshness, partial || cursors.size || seen.size !== owners.size ? 'Partial coverage' : 'Coverage unverified'),
    row('Tasks', seen.size + ' of ' + owners.size + ' expected · ' + busy + ' in flight · ' + uncertain + ' flagged or unknown')
  ]
}

function projection(r, name) {
  const {totals: t, references: refs} = r
  check(count(refs) && object(t) && object(t.counts) && states.every(k => count(t.counts[k])))
  const n = states.reduce((sum,k) => sum + t.counts[k], 0)
  const {measured, logical_bytes: logical, allocated_bytes: allocated} = t
  const {missing, unknown, local_work, review} = t.counts
  check(count(n) && count(measured) && measured <= n - missing && measured >= local_work + review &&
    measured + missing <= refs && n - unknown <= refs && (!refs || n))
  check(measured ? count(logical) && (allocated === null || count(allocated)) : logical === null && allocated === null)
  return [
    row(name, timestamp(r.observed, false)),
    row(refs + ' references', states.map(k => k + ' ' + t.counts[k]).join(' · ')),
    row(measured + ' measured', (logical ?? 'unknown') + ' logical bytes · ' + (allocated ?? 'unknown') + ' allocated bytes')
  ]
}

function multicaRows(data) {
  const array = Array.isArray(data)
  if (!array) check(data.version === 1 && data.advisory === true && Array.isArray(data.errors))
  if (!array && data.errors.length && !Object.hasOwn(data, 'runner') && !Object.hasOwn(data, 'runners')) {
    return [row('Multica inventory unavailable', 'Coverage unknown · totals withheld')]
  }
  const combined = !array && Object.hasOwn(data, 'runners')
  const reports = array ? data : combined ? data.runners : [data]
  check(Array.isArray(reports) && reports.length && reports.length <= 4)
  const roster = array || combined
  let partial = (roster && reports.length !== 4) || (!array && data.errors.length > 0)
  const rows = []
  for (const [i, r] of reports.entries()) {
    const name = combined ? r.alias : r.runner
    check((!roster && name === null) || (typeof name === 'string' && /^runner-[1-4]$/.test(name)))
    if (roster) check(name === 'runner-' + (i + 1))
    if (combined) check(['reported','unknown'].includes(r.coverage))
    else check(r.version === 1 && r.advisory === true && Array.isArray(r.errors))
    const label = name ?? 'Unknown runner'
    if (combined ? r.coverage === 'unknown' : r.errors.length || (r.unmapped ?? 0) !== 0) {
      partial = true
      rows.push(row(label, 'Coverage unknown · totals withheld'))
    } else rows.push(...projection(r, label))
  }
  return [row('Multica runner inventory', partial ? 'Partial coverage' : 'Coverage unverified'), ...rows]
}

function offlineRows(text) {
  const advisory = row('Advisory only · no changes authorized', 'May be stale or incomplete · all items protected')
  try {
    const data = parse(text)
    const rows = data.cli !== undefined ? snapshotRows(data) :
      data.schema !== undefined || data.reports !== undefined ? sharedRows(data, Buffer.byteLength(text)) : multicaRows(data)
    if (rows.length > 257) return [advisory, ...rows.slice(0, 256), row('Partial display · more rows omitted')]
    return [advisory, ...rows]
  } catch {
    return [advisory, row('Invalid, duplicate or unsupported report', 'Coverage unknown')]
  }
}

module.exports = {offlineRows}
