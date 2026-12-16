// Run with Node on Windows x64, passing an extracted VSIX extension directory.
'use strict'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { measure } = require(path.resolve(process.argv[2], 'windows.js'))

async function run() {
  assert.equal(process.platform, 'win32')
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-'))
  const selected = path.join(home, 'Test Ω')
  try {
    for (const [name, size] of [['node_modules/a', 120], ['build/b', 60],
      ['.cache/c', 3], ['d', 200], ['.git/private', 222], ['../outside/private', 1000]]) {
      const file = path.join(selected, name)
      fs.mkdirSync(path.dirname(file), { recursive: true })
      fs.writeFileSync(file, Buffer.alloc(size))
    }
    const link = path.join(selected, 'junction')
    fs.symlinkSync(path.join(home, 'outside'), link, 'junction')
    const signal = new AbortController().signal
    await assert.rejects(measure(link, assert.fail, signal))
    await assert.rejects(measure(selected, async () => false, signal))
    const rows = await measure(selected, async () => true, signal)
    assert.ok(rows.includes('Logical size · 383 bytes'))
    assert.ok(rows.includes('4 files · 3 subfolders'))
    assert.ok(rows.some(row => row.startsWith('2 entries skipped')))
    console.log('Windows packaged scan passed')
  } finally {
    fs.rmSync(home, { recursive: true, force: true })
  }
}
run().catch(error => { console.error(error); process.exitCode = 1 })
