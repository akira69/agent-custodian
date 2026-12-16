'use strict'

const MAX_BYTES = 64 * 1024
const counts = [
  'logical_bytes', 'protected_bytes', 'checkpoints', 'holds',
  'expired_candidates', 'failed_restores', 'shares_checked', 'offline_shares'
]

function validTime(at) {
  if (typeof at !== 'string' ||
      !/^(?!0000)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$/.test(at)) return false
  // Round-trip whole seconds to reject dates normalized by Date, e.g. February 30.
  const seconds = at.slice(0, 19)
  const date = new Date(seconds + 'Z')
  return Number.isFinite(date.valueOf()) && date.toISOString().startsWith(seconds)
}

const scopes = new Map([
  ['recovery-only-v1', 'Storage unmeasured (no roots requested)'],
  ['excluded-v1', 'Storage unmeasured (excluded or filtered)'],
  ['unavailable-v1', 'Storage unavailable (scan incomplete)'],
  ['diagnostics-v1', 'Storage measured (selected diagnostic groups)']
])

const count = value => Number.isSafeInteger(value) && value >= 0

function validScoped(r) {
  if (!scopes.has(r.scope) || !counts.every(key => Object.hasOwn(r, key))) return false
  if (![r.holds, r.expired_candidates, r.failed_restores].every(count)) return false
  if (r.checkpoints !== null && (!count(r.checkpoints) || r.scope === 'recovery-only-v1')) return false
  if (r.shares_checked === null) {
    if (r.offline_shares !== null) return false
  } else if (!count(r.shares_checked) || !r.shares_checked || !count(r.offline_shares) ||
             r.offline_shares > r.shares_checked || (r.offline_shares && !r.incomplete)) return false
  if (r.scope === 'diagnostics-v1') {
    return count(r.logical_bytes) && count(r.protected_bytes) && r.protected_bytes <= r.logical_bytes
  }
  return r.logical_bytes === null && r.protected_bytes === null &&
    (r.scope !== 'unavailable-v1' || r.incomplete)
}

function validReport(r, text) {
  const scoped = r != null && Object.hasOwn(r, 'scope')
  const fields = counts.length + (scoped ? 3 : 2)
  if (!r || Array.isArray(r) || typeof r !== 'object' ||
      Object.keys(r).length !== fields ||
      !Object.hasOwn(r, 'at') || !validTime(r.at) ||
      !Object.hasOwn(r, 'incomplete') || typeof r.incomplete !== 'boolean') return false

  // JSON.parse collapses duplicate keys and can round a fraction to an integer.
  // Outside quoted strings this flat producer emits only null, booleans and decimal digits.
  const tokens = text.replace(/"(?:[^"\\]|\\.)*"/g, '')
  if (tokens.split(':').length !== fields + 1 || /[.eE+-]/.test(tokens.replace(/true|false/g, ''))) {
    return false
  }
  if (scoped) return validScoped(r)
  return counts.every(key => Object.hasOwn(r, key) && Number.isSafeInteger(r[key]) && r[key] >= 0) &&
    r.protected_bytes <= r.logical_bytes && r.offline_shares <= r.shares_checked &&
    (r.offline_shares === 0 || r.incomplete)
}

function reportRows(text) {
  const invalid = new Error('Invalid report')
  if (typeof text !== 'string' || Buffer.byteLength(text, 'utf8') > MAX_BYTES) throw invalid
  let r
  try {
    r = JSON.parse(text)
  } catch {
    throw invalid
  }
  if (r?.scope === 'folder-summary-v1') {
    const keys = ['files','folders','skipped','dependencies','build','caches','other','depth','minimum','excluded_names']
    const tokens = text.replace(/"(?:[^"\\]|\\.)*"/g,'')
    if (/[.eE+\-]/.test(tokens) || tokens.split(':').length!==keys.length+3 ||
        Object.keys(r).length !== keys.length+2 || !keys.every(k=>count(r[k])) ||
        r.depth>64 || typeof r.at!=='string' || !Number.isFinite(Date.parse(r.at)) ||
        new Date(r.at).toISOString()!==r.at) throw invalid
    const bytes = r.dependencies+r.build+r.caches+r.other
    if (!count(bytes)) throw invalid
    return ['Saved folder summary · advisory only','Reported at: '+r.at,
      'Logical: '+bytes+' bytes',r.files+' files · '+r.folders+' folders · '+r.skipped+' skipped',
      'Dependencies: '+r.dependencies+' bytes','Build output: '+r.build+' bytes',
      'Caches: '+r.caches+' bytes','Other: '+r.other+' bytes',
      'Depth '+r.depth+' · minimum '+r.minimum+' bytes · '+r.excluded_names+' exclusions',
      'Protection and recovery unknown · no cleanup authorization']
  }
  if (!validReport(r, text)) throw invalid

  return [
    ...(r.incomplete ? ['Partial results'] : []),
    'Snapshot may be stale',
    scopes.get(r.scope) || 'Coverage unknown',
    ...(!r.scope && [r.logical_bytes, r.protected_bytes, r.checkpoints].includes(0)
      ? ['Legacy report: zero may mean unmeasured'] : []),
    'Reported at: ' + r.at,
    r.logical_bytes === null ? 'Logical: unavailable' : 'Logical: ' + r.logical_bytes + ' bytes',
    r.protected_bytes === null ? 'Protected: unavailable' : 'Protected: ' + r.protected_bytes + ' bytes (included in total)',
    'Checkpoints: ' + (r.checkpoints ?? 'unavailable'),
    'Machine-wide holds: ' + r.holds,
    'Expired candidates: ' + r.expired_candidates,
    'Failed restores: ' + r.failed_restores,
    !r.shares_checked ? 'Share availability unknown' :
      'Shares checked: ' + r.shares_checked + ' (' + r.offline_shares + ' offline)'
  ]
}

module.exports = { reportRows, MAX_BYTES }
