const test = require('node:test')
const assert = require('node:assert/strict')
const { reportRows } = require('../report')
const sample = require('./sample.json')
const text = JSON.stringify(sample)
const rowsFor = changes => reportRows(JSON.stringify({ ...sample, ...changes }))
const refused = input => assert.throws(() => reportRows(input), { message: 'Invalid report' })

test('partial totals stay advisory', () => {
  const rows = reportRows(text)
  assert.equal(rows[0], 'Partial results')
  assert.ok(rows.includes('Coverage unknown'))
  assert.ok(rows.includes('Protected: 256 bytes (included in total)'))
  assert.ok(rows.includes('Share availability unknown'))
  assert.ok(rows.includes('Snapshot may be stale'))
})

for (const incomplete of [true, false]) {
  test('zero totals with incomplete=' + incomplete, () => {
    const zero = Object.fromEntries(Object.keys(sample).slice(2).map(key => [key, 0]))
    const rows = rowsFor({ ...zero, incomplete })
    assert.equal(rows.includes('Partial results'), incomplete)
    assert.ok(rows.includes('Coverage unknown'))
    assert.ok(rows.includes('Snapshot may be stale'))
    assert.ok(rows.includes('Share availability unknown'))
  })
}

test('whole UTC seconds, leap day and share results', () => {
  const at = '2024-02-29T23:59:59+00:00'
  const rows = rowsFor({ at, shares_checked: 4, offline_shares: 2 })
  assert.ok(rows.includes('Shares checked: 4 (2 offline)'))
  assert.ok(rows.includes('Reported at: ' + at))
  assert.ok(rowsFor({ holds: Number.MAX_SAFE_INTEGER }).includes('Machine-wide holds: 9007199254740991'))
})

test('offline shares require partial results', () => {
  const offline = { shares_checked: 1, offline_shares: 1 }
  refused(JSON.stringify({ ...sample, ...offline, incomplete: false }))
  const partial = rowsFor({ ...offline, incomplete: true })
  assert.equal(partial[0], 'Partial results')
  assert.ok(partial.includes('Shares checked: 1 (1 offline)'))
  const online = rowsFor({ shares_checked: 1, offline_shares: 0, incomplete: false })
  assert.ok(online.includes('Shares checked: 1 (0 offline)'))
  assert.ok(!online.includes('Partial results'))
})

test('strict shape and fixed error', () => {
  for (const key of Object.keys(sample)) refused(JSON.stringify({ ...sample, [key]: undefined }))
  for (const input of [null, 'private!', 'null', '[]', '{"secret":0,' + text.slice(1),
    '{"holds":99,' + text.slice(1), JSON.stringify({ ...sample, incomplete: 1 })]) refused(input)
})

test('invalid UTC timestamps', () => {
  for (const at of [1, '2026-02-29T00:00:00+00:00', '0000-01-01T00:00:00+00:00',
    '2026-01-01T24:00:00+00:00', '2026-01-01T00:00:00Z', sample.at.slice(0,-1),
    sample.at.replace('000001', '123'), sample.at.replace('+00', '+02')]) {
    refused(JSON.stringify({ ...sample, at }))
  }
})

test('counts are exact and internally consistent', () => {
  for (const key of Object.keys(sample).slice(2)) {
    for (const value of [-1, 1.2, null, true, '3', 2 ** 53]) {
      refused(JSON.stringify({ ...sample, [key]: value }))
    }
  }
  refused(text.replace('1024', '1024.00000000000001'))
  refused(text.replace('1024', '1e-500'))
  refused(JSON.stringify({ ...sample, protected_bytes: 1025 }))
  refused(JSON.stringify({ ...sample, offline_shares: 1 }))
})

test('64 KiB inclusive in UTF-8', () => {
  reportRows(text.padEnd(65536))
  refused(text.padEnd(65537))
})

const scoped = {
  ...sample, scope: 'recovery-only-v1', incomplete: false,
  logical_bytes: null, protected_bytes: null, checkpoints: null,
  shares_checked: null, offline_shares: null
}

test('legacy zero warns while scoped reports distinguish absent and measured values', () => {
  assert.ok(rowsFor({ logical_bytes: 0, protected_bytes: 0 }).includes('Legacy report: zero may mean unmeasured'))
  for (const [scope, label] of [
    ['recovery-only-v1', 'Storage unmeasured (no roots requested)'],
    ['excluded-v1', 'Storage unmeasured (excluded or filtered)'],
    ['unavailable-v1', 'Storage unavailable (scan incomplete)']
  ]) {
    const rows = rowsFor({ ...scoped, scope, incomplete: scope === 'unavailable-v1' })
    assert.ok(rows.includes(label))
    assert.ok(rows.includes('Logical: unavailable'))
    assert.ok(rows.includes('Protected: unavailable'))
    assert.ok(rows.includes('Checkpoints: unavailable'))
    assert.ok(rows.includes('Machine-wide holds: 1'))
  }
  for (const size of [0, 6]) {
    const rows = rowsFor({ ...scoped, scope: 'diagnostics-v1', logical_bytes: size, protected_bytes: 0 })
    assert.ok(rows.includes('Logical: ' + size + ' bytes'))
    assert.ok(rows.includes('Storage measured (selected diagnostic groups)'))
    assert.ok(!rows.some(row => row.includes('may mean unmeasured')))
  }
})

test('scoped reports reject inconsistent metrics and private refresh scope', () => {
  for (const change of [
    { scope: 'direct-files-v1' }, { scope: 'diagnostics-v1' }, { scope: 'unavailable-v1' },
    { logical_bytes: 0 }, { protected_bytes: 0 }, { checkpoints: 0 }, { holds: null },
    { shares_checked: 1 }, { offline_shares: 0 }, { shares_checked: 1, offline_shares: 1 },
    { scope: 'diagnostics-v1', logical_bytes: 1, protected_bytes: 2 }
  ]) refused(JSON.stringify({ ...scoped, ...change }))
  refused('{"scope":"excluded-v1",' + JSON.stringify(scoped).slice(1))
})
