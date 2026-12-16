'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { restoreRows } = require('../restoreReview')

const id = 'a'.repeat(32)
const base = {
  product: 'agent-custodian', schema: 1, id, nonce: 'b'.repeat(32),
  host_id: 'c'.repeat(32), plan_id: 'd'.repeat(24), files: {}, permissions: {},
  path: 'C:\\fixture\\old', kind: 'backup', state: 'quarantined', hold: true,
  at: '2026-01-01T00:00:00.123456+00:00', expires: '2026-01-31T00:00:00.123456Z'
}
const encode = changes => JSON.stringify({ ...base, ...changes })
function review(text) {
  const rows = restoreRows(text)
  assert.ok(rows.length < 12)
  for (const row of rows) {
    for (const [key, value] of Object.entries(row)) {
      assert.ok(['label', 'description', 'tooltip', 'icon'].includes(key))
      assert.equal(typeof value, 'string')
      assert.ok(value.length < 256)
    }
  }
  const result = JSON.stringify(rows)
  assert.match(result, /restore, hold changes and purge blocked/)
  assert.match(result, /availability unknown/)
  return result
}
const view = changes => review(encode(changes))

test('rejects malformed, oversized, foreign, ambiguous and partial input', () => {
  for (const text of [null, {}, '', '{', '[]', 'null', encode() + ' '.repeat(2097152),
    encode({ product: 'other' }), encode({ schema: 2 }), encode({ nonce: null }),
    encode({ files: [] }), encode({ id: [id] }), encode({ kind: 'other' }),
    encode({ state: 'ready' }), encode({ at: '2026-02-30T00:00:00Z' }),
    encode().replace('"hold"', '"h\\u006fld":false,"hold"'),
    encode().replace('"files":{}', '"files":{"a":0,"a":1}')]) {
    assert.match(review(text), /Invalid|Unsupported/)
  }
})

test('never exposes path, link, command or nested display data', () => {
  const path = 'command:secret\n$(check)\u202e'
  const text = encode({ path, destination: path, command: path, files: { [path]: { x: '":' } } })
  assert.doesNotMatch(review(text), /secret|Invalid|check\)/)
  assert.deepEqual(restoreRows(text), restoreRows(text))
})

test('all file kinds explain alternate destination, host and policy checks', () => {
  for (const kind of ['archive', 'backup', 'build-output', 'artifacts']) {
    const result = view({ kind })
    for (const term of ['--to NEW_PATH', 'Same host', 'hashes', 'outside local state',
      'hold blocks purge', 'Hold or release', base.expires, '30 days', 'later deadline', 'Purge eligibility unknown']) {
      assert.ok(result.includes(term), term)
    }
  }
})

test('false hold and past expiry cannot authorize purge', () => {
  const result = view({ hold: false, state: 'restored' })
  assert.match(result, /No hold reported/)
  assert.match(result, /Purge eligibility unknown/)
  for (const hold of [undefined, 'false', 0, null]) assert.match(view({ hold }), /Hold unknown/)
})

test('expiry respects offsets, calendar validity, recorded days and microseconds', () => {
  const expires = '2026-01-02T01:00:00.123456+01:00'
  assert.ok(view({ retention_days: 1, expires }).includes(expires))
  for (const changes of [{ expires }, { expires: undefined }, { retention_days: 0 },
    { retention_days: '30' }, { expires: base.expires.slice(0, -1) },
    { expires: '2026-01-31T00:00:00.123457Z' }, { expires: '2026-01-31T24:00:00Z' }]) {
    assert.match(view(changes), /unknown · check retention/)
  }
})

test('separates interrupted phases from excluded states', () => {
  for (const state of ['verified', 'needs-review']) assert.match(view({ state }), /interruption/)
  for (const state of ['purged', 'preparing', 'archived', 'indexed']) assert.match(view({ state }), /excludes/)
})

test('worktrees require a pin, unused branch and different explicit detached path', () => {
  const tree = { kind: 'worktree', recovery_ref: 'refs/agent-cleanup/recovery/' + id,
    git: { repo: 'C:\\fixture', repo_id: [1, 2], branch: 'feature', head: 'f'.repeat(40) } }
  const result = view(tree)
  assert.match(result, /unregistered/)
  assert.match(result, /moved, missing or occupied/)
  assert.match(result, /--detached.*--to NEW_PATH different/)
  assert.doesNotMatch(result, /Recorded expiry|inconsistent/)
  assert.match(view({ ...tree, git: { ...tree.git, branch: '' } }), /Recorded detached HEAD/)
  assert.match(view({ ...tree, recovery_ref: '' }), /inconsistent/)
})

test('runs require a separate local destination and unshared archive', () => {
  const result = view({ kind: 'run', state: 'archived' })
  assert.match(result, /Runs require --to NEW_PATH/)
  assert.match(result, /unshared/)
  assert.doesNotMatch(result, /excludes|Recorded expiry|--detached/)
  assert.match(view({ kind: 'run', state: 'indexed' }), /excludes/)
})
