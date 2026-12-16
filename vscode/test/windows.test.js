'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { folderRows, refresh, measure } = require('../folder')
const { register } = require('../extension')
const host = require('./host')

test('scan groups are advisory and totals use exact integer bytes', () => {
  const rows = folderRows('[4,3,2,120,60,3,200]\n')
  assert.ok(rows.includes('Logical size · 383 bytes'))
  assert.ok(rows.includes('4 files · 3 subfolders'))
  assert.ok(rows.includes('Dependencies · 120 bytes'))
  assert.match(rows.at(-1), /no cleanup authorization/)
})

test('reject malformed, unbounded or extra output', () => {
  for (const text of ['null', '[]', '[1,1,1,-1,0,0,0]', '[1,2,3,4,5,6,7,8]',
    '[9007199254740991,1,0,0,0,0,0]', '[1,0,0,9007199254740991,1,0,0]', '[1,0,0,1,0,0,0]\nextra']) {
    assert.throws(() => folderRows(text + '\n'))
  }
})

test('scan clears the saved report and ignores command arguments', async () => {
  const h = host((api, ctx) => register(api, ctx, refresh))
  await h.command()
  assert.ok(h.labels().length)
  let calls = 0
  h.api.window.showOpenDialog = async options => {
    calls++
    assert.ok(options.title.includes(require('../package.json').version))
    assert.equal(options.canSelectFolders, true)
    assert.equal(options.canSelectFiles, false)
    return undefined
  }
  await h.refresh({ fsPath: 'C:\\unexpected' })
  assert.equal(calls, 1)
  assert.deepEqual(h.labels(), [])
  assert.deepEqual(h.warnings, [])
})

test('refuse remote windows, untrusted folders, network URIs and cancelled selections', async () => {
  const signal = new AbortController().signal
  const api = host(register).api
  let calls = 0
  api.window.showOpenDialog = async () => {
    calls++
    return [{ scheme: 'file', authority: 'remote' }]
  }
  api.workspace.isTrusted = false
  await assert.rejects(refresh(api, signal), /Local desktop/)
  api.workspace.isTrusted = true
  api.env.remoteName = 'ssh'
  await assert.rejects(refresh(api, signal), /Local desktop/)
  api.env.remoteName = undefined
  await assert.rejects(refresh(api, signal), /Invalid folder/)
  assert.equal(calls, 1)
  await assert.rejects(measure('C:\\example', assert.fail, AbortSignal.abort()), /Unsupported/)
  await assert.rejects(measure('\\\\server\\share', assert.fail, signal), /Unsupported/)
})
