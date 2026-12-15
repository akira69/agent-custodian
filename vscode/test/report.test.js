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
