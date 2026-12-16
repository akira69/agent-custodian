'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { register } = require('../extension')
const { measure, refresh, folderRows } = require('../refresh')
const sample = require('./sample.json')

const linux = { skip: process.platform !== 'linux' || process.arch !== 'x64' }

function fixture(t) {
  const base = fs.mkdtempSync(process.cwd() + '/measure-')
  t.after(() => fs.rmSync(base, { recursive: true, force: true }))
  const root = base + '/parent/selected'
  fs.mkdirSync(root, { recursive: true })
  return { base, root }
}

function scan(folder, confirm = () => true) {
  return measure(folder, confirm, new AbortController().signal)
}

test('exact scope, UTC and unavailable fields only', () => {
  const text = JSON.stringify({
    scope: 'direct-files-v1', at: '2026-12-15T12:00:00+00:00', incomplete: true,
    logical_bytes: 4, protected_bytes: null, checkpoints: null, holds: null,
    expired_candidates: null, failed_restores: null, shares_checked: null, offline_shares: null
  }) + '\n'
  assert.ok(folderRows(text).includes('Logical: 4 bytes'))
  for (const bad of ['{}', text + text, text.replace('null', '0'), text.replace('true', 'false'),
    text.replace('12-15', '02-31'), text.replace(':4', ':4.00000000000000001'),
    text.replace(':4', ':9007199254740992'), text.replace(':4', ':4,"logical_bytes":4'),
    text.replace('direct-files-v1', 'unknown')]) assert.throws(() => folderRows(bad))
})

test('empty, sparse, nested, symlinks, aliases and hard links', linux, async t => {
  const { root, base } = fixture(t)
  assert.ok((await scan(root)).includes('Logical: 0 bytes'))
  fs.mkdirSync(root + '/nested')
  fs.writeFileSync(root + '/nested/other', 'ignored')
  fs.writeFileSync(root + '/data', '')
  fs.truncateSync(root + '/data', 1000000)
  fs.writeFileSync(base + '/outside', 'ignored')
  fs.symlinkSync(base + '/outside', root + '/link')
  fs.symlinkSync(base + '/parent', base + '/alias')
  assert.ok((await scan(root)).includes('Logical: 1000000 bytes'))
  fs.mkdirSync(root + '/.git')
  for (const bad of [root + '/.git', root + '/missing', base + '/alias',
    base + '/alias/selected', root + '/..', '/' + root, 'relative']) {
    await assert.rejects(scan(bad))
  }
  fs.linkSync(base + '/outside', root + '/alias')
  await assert.rejects(scan(root))
})

test('4096 entries accepted, one additional link refuses entire result', linux, async t => {
  const { root } = fixture(t)
  for (let i = 0; i < 4096; i++) fs.writeFileSync(root + '/' + i, 'a')
  assert.ok((await scan(root)).includes('Logical: 4096 bytes'))
  fs.symlinkSync('missing', root + '/extra')
  await assert.rejects(scan(root))
})

test('ancestor replacement after pin and change inside selected folder', linux, async t => {
  const { root, base } = fixture(t)
  await assert.rejects(scan(root, () => {
    fs.writeFileSync(root + '/new', 'changed')
    return true
  }))
  await assert.rejects(scan(root, () => {
    fs.renameSync(base + '/parent', base + '/old')
    fs.mkdirSync(root, { recursive: true })
    return true
  }))
  assert.ok(fs.existsSync(base + '/old/selected/new'))
})

test('confirmation refused, cancelled or timed out', linux, async t => {
  const { root } = fixture(t)
  await assert.rejects(scan(root, () => false))
  const controller = new AbortController()
  await assert.rejects(measure(root, () => {
    controller.abort()
    return true
  }, controller.signal))
  assert.ok(controller.signal.aborted)
  await assert.rejects(measure(root, () => new Promise(() => {}),
    new AbortController().signal, 150))
})

function desktop(root) {
  const folder = { uri: { scheme: 'file', authority: '', fsPath: root } }
  const commands = {}
  const noop = () => {}
  let tree, changed
  const api = {
    commands: {
      registerCommand(id, fn) { commands[id] = fn },
      executeCommand: noop
    },
    EventEmitter: class { fire() {} }, Position: class {},
    UIKind: { Desktop: 1 }, env: { uiKind: 1 }, ProgressLocation: { Notification: 1 },
    workspace: {
      isTrusted: true, workspaceFolders: [folder],
      onDidChangeWorkspaceFolders(fn) { changed = fn },
      onDidCloseTextDocument: noop, onDidChangeTextDocument: noop
    },
    window: {
      activeTextEditor: { document: {
        uri: { scheme: 'file' }, offsetAt: () => 100, getText: () => JSON.stringify(sample)
      } },
      registerTreeDataProvider(id, provider) { tree = provider },
      onDidChangeActiveTextEditor: noop, showWarningMessage: noop,
      showWorkspaceFolderPick: () => folder,
      showInformationMessage: () => 'Measure',
      withProgress: (_, fn) => fn({}, { onCancellationRequested: () => ({ dispose: noop }) })
    }
  }
  register(api, { subscriptions: [] }, refresh)
  return { api, folder, rows: () => tree.getChildren()[0]?.children().map(row=>row.label) ?? [], changed,
    run: commands['agentCustodian.refreshFolder'], show: commands['agentCustodian.showReport'] }
}

test('explicit trusted local selection only, clear on retry and workspace change', linux, async t => {
  const { root } = fixture(t)
  const h = desktop(root)
  fs.writeFileSync(root + '/data', 'abcd')
  await h.run()
  assert.ok(h.rows().includes('Logical: 4 bytes'))
  h.changed()
  assert.deepEqual(h.rows(), [])
  for (const [obj, key, value] of [
    [h.api.env, 'remoteName', 'ssh'], [h.api.env, 'uiKind', 2],
    [h.api.workspace, 'isTrusted', false], [h.folder.uri, 'scheme', 'virtual'],
    [h.folder.uri, 'authority', 'server'], [h.api.window, 'showWorkspaceFolderPick', () => undefined]
  ]) {
    await h.show()
    assert.ok(h.rows().length)
    const previous = obj[key]
    obj[key] = value
    await h.run()
    assert.deepEqual(h.rows(), [])
    obj[key] = previous
  }
})

test('late confirmation cannot overwrite saved report or survive trust loss', linux, async t => {
  const h = desktop(fixture(t).root)
  for (const invalidate of [h.show, () => { h.api.workspace.isTrusted = false }]) {
    h.api.window.showInformationMessage = () => { invalidate(); return 'Measure' }
    await h.run()
    if (h.api.workspace.isTrusted) assert.ok(h.rows().includes('Logical: 1024 bytes'))
    else assert.deepEqual(h.rows(), [])
  }
})

test('launcher rejects oversized output, stderr and unsolicited data', linux, async t => {
  const { EventEmitter } = require('node:events')
  const { runInNewContext } = require('node:vm')
  const { root } = fixture(t)
  for (const [stream, data] of [
    ['stdout', Buffer.alloc(65537)], ['stderr', Buffer.from('error')],
    ['stdout', Buffer.from('ready\n{}')]
  ]) {
    const child = new EventEmitter()
    for (const name of ['stdin', 'stdout', 'stderr']) child[name] = new EventEmitter()
    let killed
    child.kill = signal => {
      killed = signal
      queueMicrotask(() => child.emit('close', null))
    }
    const module = {}
    runInNewContext(fs.readFileSync(require.resolve('../refresh'), 'utf8'), {
      module, Buffer, process, __dirname, setTimeout, clearTimeout,
      require: name => name === 'node:child_process' ? { spawn: () => child } : name === './report' ? require('../report') : require(name)
    })
    const result = module.exports.measure(root, () => true, new AbortController().signal)
    child[stream].emit('data', data)
    await assert.rejects(result)
    assert.equal(killed, 'SIGKILL')
  }
})
