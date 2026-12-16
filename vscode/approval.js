// @ts-check
'use strict'

const {isProxy} = require('node:util').types

const maxPicks = 10
const checks = [
  ['Plan validity', 'Invalid or expired picks must be discarded. Current scan identity and expiry are unknown.'],
  ['Local selection', 'Local origin is unverified. Imported, shared and remote selections are forbidden.'],
  ['CLI dry run', 'Equivalent Git branch, merge, dirty state and tool checks are unavailable.'],
  ['Protection', 'Ownership, holds, protected sessions and keep markers need fresh evidence.'],
  ['Activity', 'Process, session and open-file activity are unknown.'],
  ['Access', 'ACLs and exclusive access through the operation are unverified.'],
  ['Rescue', 'Verify a retained quarantine copy and a safe restore destination before removal.'],
  ['Audit', 'Durable attempt, archive and rollback records are unavailable.'],
  ['Revalidation', 'Recheck containment, file identity, metadata and safety evidence at execution.'],
  ['User confirmation', 'Require explicit approval bound to this action, exact picks and current metadata.'],
  ['Purge', 'Requires its own retention review, preview and separate manual confirmation.']
]

/** @param {string} label @param {string} tooltip */
function blocked(label, tooltip) {
  return Object.freeze({label, description:'Blocked', tooltip, icon:'warning'})
}

// Read only plain data fields. Never invoke supplied accessors or display supplied text.
/** @param {unknown} value @param {string} key @returns {unknown} */
function field(value, key) {
  if (!value || typeof value !== 'object' || isProxy(value)) return
  return Object.getOwnPropertyDescriptor(value, key)?.value
}

/** @param {unknown} n @returns {n is number} */
function positive(n) {
  return typeof n === 'number' && Number.isSafeInteger(n) && n > 0
}

/**
 * plan.preview has no proof of origin or lifetime. Even an exact frozen copy
 * can only describe gaps. Never derive permission from these display rows.
 * @param {unknown} preview
 */
function approvalRows(preview) {
  const invalid = blocked('Invalid or expired selection', 'Rescan locally and select fresh items. Imported previews cannot authorize changes.')
  const forbidden = ['shared', 'remote', 'imported', 'protected', 'expired', 'active']
  if (forbidden.some(key => field(preview, key) === true)) {
    return [blocked('Excluded selection', 'Shared, remote, imported, protected, expired or active picks are forbidden.')]
  }
  const picks = field(preview, 'selected')
  const count = field(preview, 'count')
  if (isProxy(picks) || !Array.isArray(picks) || picks.length !== count ||
      field(preview, 'eligible') !== false) return [invalid]
  if (!count) return [blocked('No items selected', 'Select items from a current local scan.')]
  if (count > maxPicks) return [blocked('Selection too large', 'Review at most ten items at a time. No partial approval.')]
  const rows = []
  let total = 0
  let previous = 0
  // preview emits unique IDs in ascending plan order, regardless of pick order.
  for (let i = 0; i < count; i++) {
    const pick = field(picks, String(i))
    const id = field(pick, 'id')
    const bytes = field(pick, 'bytes')
    if (!positive(id) || id <= previous || !positive(bytes)) return [invalid]
    previous = id
    total += bytes
    const prefix = 'Item ' + id + ' · '
    if (forbidden.some(key => field(pick, key) === true) || field(pick, 'status') !== 'decision' || field(pick, 'selectable') !== true ||
        field(pick, 'eligible') !== false) {
      rows.push(blocked(prefix + 'Excluded', 'Protected, active, recent or unverified items cannot be selected.'))
    }
    for (const [name, gap] of checks) rows.push(blocked(prefix + name, gap))
  }
  if (!Number.isSafeInteger(total) || total !== field(preview, 'bytes')) return [invalid]
  return rows
}

module.exports = {approvalRows}
