// Optional wall-clock regression. Run against an extracted VSIX in a separate
// Node process. Delays are between actual operations, not simulated timers.
'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { setTimeout: delay } = require('node:timers/promises')
const { scan } = require(path.resolve(process.argv[2], 'dist/scanner.js'))

test('active measurement survives five minutes', { timeout: 420000 }, async t => {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-paced-')))
  t.after(() => fs.rmSync(base, { recursive: true, force: true }))
  for (let i = 0; i < 31; i++) {
    const sub = path.join(base, String(i))
    fs.mkdirSync(sub)
    fs.writeFileSync(path.join(sub, 'test'), 'data')
  }
  const open = fs.promises.opendir
  t.mock.method(fs.promises, 'opendir', async (dir, ...args) => {
    if (dir !== base) await delay(10000)
    return open(dir, ...args)
  })
  let last
  const result = await scan(base, async () => true, new AbortController().signal,
    undefined, (entries, seconds, rate, bytes) => { last = { entries, seconds, rate, bytes } })
  assert.deepEqual(result, [31, 31, 0, 0, 0, 0, 124])
  assert.equal(last.entries, 62)
  assert.equal(last.bytes, 124)
  assert.ok(last.seconds >= 310 && last.rate > 0)
})

test('no filesystem progress still times out after 30 seconds', {timeout: 45000}, async t => {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-stall-')))
  t.after(() => fs.rmSync(base, {recursive: true, force: true}))
  t.mock.method(fs.promises, 'opendir', () => new Promise(() => {}))
  const start = performance.now()
  await assert.rejects(scan(base, async () => true, new AbortController().signal), /idle/)
  assert.ok(performance.now() - start >= 29900)
})
