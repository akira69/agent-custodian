const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { resolve } = require('node:path')
const host = require('./host')

// packaged.py runs Node in the fresh extraction, separate from the sources.
const { reportRows } = require(resolve('extension/report.js'))
const { register } = require(resolve('extension'))
const mode = process.argv[2]
const scopes = {
  recovery: ['recovery-only-v1', 'Storage unmeasured (no roots requested)'],
  excluded: ['excluded-v1', 'Storage unmeasured (excluded or filtered)'],
  missing: ['unavailable-v1', 'Storage unavailable (scan incomplete)']
}
const report = name => readFileSync(resolve(mode, name + '.json'), 'utf8')

for (const name of ['recovery', 'empty', 'excluded', 'missing', 'positive', 'protected']) {
  test(mode + ' ' + name, async () => {
    const text = report(name)
    const rows = reportRows(text)
    const h = host(register)
    h.doc.text = text
    await h.command()
    assert.deepEqual(h.labels(), rows)
    assert.deepEqual(h.warnings, [])
    assert.ok(rows.includes('Snapshot may be stale'))
    assert.ok(rows.includes('Expired candidates: ' + (name === 'recovery' ? 1 : 0)))
    assert.ok(rows.includes('Share availability unknown'))
    assert.equal(rows.includes('Partial results'), ['missing', 'protected'].includes(name))
    const data = JSON.parse(text)
    if (mode === 'legacy') {
      assert.equal(Object.keys(data).length, 10)
      assert.ok(rows.includes('Coverage unknown'))
      if (!process.argv.includes('--legacy-only')) assert.ok(rows.includes('Legacy report: zero may mean unmeasured'))
    } else {
      const [scope, label] = scopes[name] ??
        ['diagnostics-v1', 'Storage measured (selected diagnostic groups)']
      assert.equal(data.scope, scope)
      assert.ok(rows.includes(label))
      assert.ok(rows.includes('Checkpoints: unavailable'))
      assert.deepEqual([data.checkpoints, data.shares_checked, data.offline_shares], [null, null, null])
      if (scope !== 'diagnostics-v1') {
        assert.deepEqual([data.logical_bytes, data.protected_bytes], [null, null])
        assert.ok(rows.includes('Logical: unavailable'))
        assert.ok(rows.includes('Protected: unavailable'))
        return
      }
    }
    const bytes = { positive: 4, protected: 8 }[name] ?? 0
    const protectedBytes = name === 'protected' ? 8 : 0
    assert.ok(rows.includes(`Logical: ${bytes} bytes`))
    assert.ok(rows.includes(`Protected: ${protectedBytes} bytes (included in total)`), rows.join('\n'))
  })
}

test(mode + ' schema drift and malformed output clear the snapshot', async () => {
  const valid = report('empty')
  const drift = JSON.stringify({ ...JSON.parse(valid), unexpected_field: 1 })
  const missing = JSON.parse(valid)
  delete missing.incomplete
  const invalidReports = [drift, JSON.stringify(missing), valid.trimEnd().slice(0, -1)]
  if (mode === 'scoped') {
    invalidReports.push(JSON.stringify({ ...JSON.parse(valid), scope: 'direct-files-v1' }))
  }
  const h = host(register)
  for (const invalid of invalidReports) {
    const before = h.warnings.length
    h.doc.text = valid
    await h.command()
    assert.ok(h.labels().length)
    assert.equal(h.warnings.length, before)
    assert.throws(() => reportRows(invalid), /Invalid report/)
    h.doc.text = invalid
    await h.command()
    assert.deepEqual(h.labels(), [])
    assert.equal(h.warnings.length, before + 1)
    assert.doesNotMatch(h.warnings.at(-1), /unexpected_field/)
  }
})
