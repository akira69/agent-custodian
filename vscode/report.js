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

function validReport(r, text) {
  if (!r || Array.isArray(r) || typeof r !== 'object' ||
      Object.keys(r).length !== counts.length + 2 ||
      !Object.hasOwn(r, 'at') || !validTime(r.at) ||
      !Object.hasOwn(r, 'incomplete') || typeof r.incomplete !== 'boolean') return false

  // JSON.parse collapses duplicate keys and can round a fraction to an integer.
  // Outside quoted strings this flat producer emits only booleans and decimal digits.
  const tokens = text.replace(/"(?:[^"\\]|\\.)*"/g, '')
  if (tokens.split(':').length !== counts.length + 3 || /[.eE+-]/.test(tokens.replace(/true|false/g, ''))) {
    return false
  }
  return counts.every(key => Object.hasOwn(r, key) && Number.isSafeInteger(r[key]) && r[key] >= 0) &&
    r.protected_bytes <= r.logical_bytes && r.offline_shares <= r.shares_checked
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
  if (!validReport(r, text)) throw invalid

  return [
    ...(r.incomplete ? ['Partial results'] : []),
    'Snapshot may be stale',
    'Coverage unknown',
    'Reported at: ' + r.at,
    'Logical: ' + r.logical_bytes + ' bytes',
    'Protected: ' + r.protected_bytes + ' bytes (included in total)',
    'Checkpoints: ' + r.checkpoints,
    'Machine-wide holds: ' + r.holds,
    'Expired candidates: ' + r.expired_candidates,
    'Failed restores: ' + r.failed_restores,
    r.shares_checked === 0 ? 'Share availability unknown' :
      'Shares checked: ' + r.shares_checked + ' (' + r.offline_shares + ' offline)'
  ]
}

module.exports = { reportRows, MAX_BYTES }
