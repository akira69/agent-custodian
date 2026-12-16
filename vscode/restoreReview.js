'use strict'

const fileKinds = new Set(['archive', 'backup', 'artifacts', 'build-output'])
const states = new Set(['preparing', 'verified', 'quarantined', 'restored', 'purged',
  'needs-review', 'archived', 'indexed'])
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value)
const hex = (value, length) => typeof value === 'string' && value.length === length && /^[a-f0-9]+$/.test(value)
const warning = label => ({ label, icon: 'warning' })

// Preserve Python's microseconds when comparing the two recorded instants.
function instant(value) {
  if (typeof value !== 'string') return
  const match = /^((?!0000)\d{4}-\d\d-\d\d)T([01]\d|2[0-3]):([0-5]\d):([0-5]\d)(?:\.(\d{1,6}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(value)
  if (!match || !Number.isFinite(Date.parse(value)) ||
      new Date(match[1]).toISOString().slice(0, 10) !== match[1]) return
  return { ms: Date.parse(value), remainder: (match[5] || '').padEnd(6, '0').slice(3) }
}

function retention(record, start) {
  const { retention_days: days = 30, hold, expires } = record
  const end = instant(expires)
  const consistent = end && Number.isSafeInteger(days) && days > 0 &&
    end.ms - start.ms === days * 86400000 && end.remainder === start.remainder
  return [
    warning(hold === true ? 'Reported hold blocks purge' :
      hold === false ? 'No hold reported · recheck before purge' : 'Hold unknown · purge blocked'),
    { label: 'Hold or release requires a known hold flag',
      description: 'Only quarantined, restored or needs-review file copies' },
    { label: 'Recorded expiry', description: consistent ? expires + ' · ' + days + ' days' : 'unknown · check retention dates',
      tooltip: 'The later deadline applies. Current policy, including per-kind overrides, can extend the recorded deadline. The default is 30 days.' },
    { label: 'Purge eligibility unknown', description: 'Expiry alone never authorizes deletion',
      tooltip: 'Only quarantined or restored file copies with an explicit false hold and elapsed deadline enter CLI review. Recheck policy, protections, exact contents, hashes and inactivity.' }
  ]
}

function manifest(text) {
  if (typeof text !== 'string' || text.length > 2 * 1024 * 1024) return
  try {
    // JSON.parse collapses duplicate names. Count member names before and
    // after decoding, including escaped equivalents and nested duplicates.
    let members = 0
    const data = JSON.parse(text, (_, value) => {
      if (object(value)) members += Object.keys(value).length
      return value
    })
    for (const token of text.matchAll(/"(?:[^"\\]|\\.)*"\s*(:)?/g)) {
      if (token[1]) members--
    }
    if (members === 0 && object(data)) return data
  } catch { return }
}

function restoreRows(text) {
  const rows = [warning('Read-only review · restore, hold changes and purge blocked'),
    warning('Historical metadata only · current availability unknown')]
  const record = manifest(text)
  const start = instant(record?.at)
  if (!record || record.product !== 'agent-custodian' || record.schema !== 1 ||
      !states.has(record.state) || !start || !hex(record.id, 32) || !hex(record.host_id, 32) ||
      !hex(record.plan_id, 24) || !hex(record.nonce, 32) || !object(record.files) ||
      !object(record.permissions) || typeof record.path !== 'string' || !record.path.trim()) {
    return [...rows, warning('Invalid, incomplete or unsupported recovery manifest')]
  }
  const { kind, state, git } = record
  const run = kind === 'run'
  if (!fileKinds.has(kind) && !run && kind !== 'worktree') {
    return [...rows, warning('Unsupported recovery kind')]
  }
  rows.push({ label: 'Recorded ' + kind + ' · ' + state, description: record.id })
  if (!['verified', 'needs-review', 'restored', run ? 'archived' : 'quarantined'].includes(state)) {
    rows.push(warning('CLI restore excludes this recorded state'))
  } else if (state === 'verified' || state === 'needs-review') {
    rows.push(warning('Possible interruption · inspect claims and any partial destination'))
  }
  rows.push(
    { label: 'Recheck the local record and payload', description: 'Same host and unchanged recovery ID required',
      tooltip: 'Reload the manifest and verify the complete payload inventory and hashes. Recheck protections and claim targets before any write.' },
    { label: run ? 'Runs require --to NEW_PATH' : 'Original path or --to NEW_PATH',
      description: 'Unused, unprotected local destination only',
      tooltip: 'Check parent directories and reject links or existing destinations. Keep file and worktree restores outside local state and avoid sensitive names.' }
  )
  if (fileKinds.has(kind)) return rows.concat(retention(record, start))
  rows.push(warning('Local file holds and retention expiry do not apply'))
  if (run) {
    rows.push(warning('Only locally archived, unshared runs qualify for CLI review'),
      warning('Verify the absolute source path, package, receipt and contents'))
  } else {
    if (!object(git) || typeof git.repo !== 'string' || !git.repo.trim() ||
        !Array.isArray(git.repo_id) || git.repo_id.length !== 2 || typeof git.branch !== 'string' || !(hex(git.head, 40) || hex(git.head, 64)) ||
        record.recovery_ref !== 'refs/agent-cleanup/recovery/' + record.id) {
      rows.push(warning('Incomplete or inconsistent worktree evidence'))
    }
    rows.push(
      { label: 'Verify repository identity and pinned recovery ref', description: 'Destination must be unregistered',
        tooltip: 'Check the saved commit, Git registration and a clean restored worktree.' },
      { label: git?.branch === '' ? 'Recorded detached HEAD · use saved commit' : 'Saved branch must still point to the commit and be unused',
        tooltip: 'A moved, missing or occupied branch requires detached recovery.' },
      warning('--detached requires a worktree and --to NEW_PATH different from the original')
    )
  }
  return rows
}

module.exports = { restoreRows }
