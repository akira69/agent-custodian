'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { verifyRecovery } = require('../verifyRecovery')

const sha = data => createHash('sha256').update(data).digest('hex')

async function fixture(t, bytes = Buffer.from('synthetic'), change = () => {}) {
  const root = await fs.mkdtemp(path.join(await fs.realpath(os.tmpdir()), 'verify-'))
  t.after(() => fs.rm(root, {recursive:true, force:true}))
  const source = path.join(root, 'data')
  await fs.writeFile(source, bytes)
  await fs.utimes(source, 1700000000, 1700000000)
  const stat = await fs.stat(source, {bigint:true})
  const windows = process.platform === 'win32'
  const record = {
    at:'2026-01-01T00:00:00.000123+00:00', expires:'2026-01-31T00:00:00.000123+00:00',
    files:{'.':{mode:Number(stat.mode), mtime_ns:'NS', sha256:sha(bytes), size:bytes.length}},
    host_id:'a'.repeat(32), kind:'backup', nonce:'b'.repeat(32),
    path:windows ? 'C:\\synthetic\\original' : '/synthetic/original',
    permissions:windows ? {'.':'c'.repeat(64)} : {}, plan_id:'d'.repeat(24), retention_days:30
  }
  change(record)
  // Fixture keys are already sorted. Insert the stat integer without rounding.
  const encode = data => JSON.stringify(data).replace('"NS"', String(stat.mtimeNs))
  const key = sha(encode(record).replace(/":/g, '": ').replaceAll(',', ', ')).slice(0,32)
  const folder = path.join(root, key)
  await fs.mkdir(folder)
  const payload = path.join(folder, 'payload')
  await fs.rename(source, payload)
  const manifest = path.join(folder, 'manifest.json')
  const text = encode({...record, product:'agent-custodian', schema:1, id:key,
    state:'quarantined', hold:true, agent:'$(zap) private'})
  await fs.writeFile(manifest, text)
  return {folder, manifest, payload, text, root}
}

async function blocked(folder, signal) {
  const rows = await verifyRecovery(folder, signal)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].icon, 'warning')
  assert.match(rows[0].label, /restore blocked/)
  assert.doesNotMatch(JSON.stringify(rows), /synthetic|private|command|verify-/)
}

test('empty and multi-chunk payloads match without publishing paths or enabling restore', async t => {
  for (const data of [Buffer.alloc(0), Buffer.alloc(600000, 255)]) {
    const {folder, payload, manifest, text} = await fixture(t, data)
    const rows = await verifyRecovery(folder, new AbortController().signal)
    assert.match(rows[0].label, /SHA-256 matches · restore blocked/)
    assert.doesNotMatch(JSON.stringify(rows), /synthetic|private|command|verify-/)
    assert.deepEqual(await fs.readFile(payload), data)
    assert.equal(await fs.readFile(manifest, 'utf8'), text)
  }
})

test('same-size wrong digest, invalid mode, timestamp and ambiguous inventory', async t => {
  for (const change of [
    r => { r.files['.'].sha256 = sha('different') },
    r => { r.files['.'].mode++ },
    r => { r.files['.'].mtime_ns = 12 },
    r => { r.files['.'].size++ },
    r => { r.files['../other'] = r.files['.'] },
    r => { r.path = '//server/share' },
    r => { r.path = '/a/../b' },
    r => { r.kind = 'worktree' }
  ]) await blocked((await fixture(t, undefined, change)).folder)
})

test('reject malformed, oversized, duplicated, foreign or altered metadata', async t => {
  const {folder, manifest, text} = await fixture(t)
  for (const data of ['{', text + '{}', text + ' '.repeat(65536), Buffer.from([255]),
    text.replace('{', '{"\\u0073chema":1,'), text.replace('agent-custodian','other'),
    text.replace('"schema":1','"schema":1.0'), text.replace('quarantined','preparing'),
    text.replace('b'.repeat(32), 'e'.repeat(32)), text.replace('01-31','02-31'),
    text.replace('"hold":true','"hold":"true"'), text.replace('{','{"destination":"//server/share",')]) {
    await fs.writeFile(manifest, data)
    await blocked(folder)
  }
})

test('selection rejects unsafe paths before filesystem access', async t => {
  const {folder} = await fixture(t)
  t.mock.method(fs, 'lstat', () => { throw new Error('unexpected access') })
  for (const name of ['//server/share/', '\\\\server\\share\\', 'file://server/', 'relative/',
    path.dirname(folder) + path.sep + '..' + path.sep, '/dev/NUL/', '/folder:stream/']) {
    await blocked(name + path.basename(folder))
  }
  assert.equal(fs.lstat.mock.callCount(), 0)
})

test('require exact directory, ID and ordinary files', async t => {
  const {folder, payload, root} = await fixture(t)
  const other = path.join(root, '1'.repeat(32))
  await fs.rename(folder, other)
  await blocked(other)
  await fs.rename(other, folder)
  await fs.writeFile(path.join(folder, 'extra'), '')
  await blocked(folder)
  await fs.unlink(path.join(folder, 'extra'))
  await fs.unlink(payload)
  await blocked(folder)
  await fs.mkdir(payload)
  await blocked(folder)
})

test('reject links to either file and linked ancestors', async t => {
  for (const field of ['manifest','payload']) {
    const f = await fixture(t)
    const alias = path.join(f.root, 'alias')
    await fs.link(f[field], alias)
    await blocked(f.folder)
    if (process.platform !== 'win32') {
      await fs.unlink(f[field])
      await fs.symlink(alias, f[field])
      await blocked(f.folder)
    }
  }
  const {root, folder} = await fixture(t)
  const alias = path.join(root, 'link')
  await fs.symlink(root, alias, 'junction')
  await blocked(path.join(alias, path.basename(folder)))
})

test('cancellation and replacements while reading cannot publish a match', async t => {
  const {folder, payload, manifest, root} = await fixture(t, Buffer.alloc(600000))
  await blocked(folder, AbortSignal.abort())
  const open = fs.open
  const controller = new AbortController()
  let interrupt = () => controller.abort()
  t.mock.method(fs, 'open', async (...args) => {
    const handle = await open(...args)
    if (args[0] === payload) {
      const read = handle.read.bind(handle)
      handle.read = async (...params) => {
        const chunk = await read(...params)
        const action = interrupt
        interrupt = undefined
        await action?.()
        return chunk
      }
    }
    return handle
  })
  await blocked(folder, controller.signal)
  assert.ok(controller.signal.aborted)
  interrupt = async () => {
    await fs.rename(manifest, path.join(root, 'old'))
    await fs.copyFile(path.join(root, 'old'), manifest)
  }
  await blocked(folder)
  assert.equal(interrupt, undefined)
  interrupt = () => fs.appendFile(payload, 'extra')
  await blocked(folder)
  assert.equal(interrupt, undefined)
})

test('a device transition to an unknown filesystem stops before enumeration', async t => {
  const {folder} = await fixture(t)
  const lstat = fs.lstat
  t.mock.method(fs, 'lstat', async (name, options) => {
    const info = await lstat(name, options)
    if (name === folder) info.dev++
    return info
  })
  t.mock.method(fs, 'statfs', async () => ({type:0x6969}))
  t.mock.method(fs, 'opendir', () => { throw new Error('unexpected access') })
  await blocked(folder)
  assert.equal(fs.opendir.mock.callCount(), 0)
})

test('reported destinations never become filesystem inputs', async t => {
  const {folder, manifest, text} = await fixture(t)
  const destination = path.join(folder, 'untrusted')
  const record = text.replace('quarantined', 'restored').replace('{',
    '{"destination":' + JSON.stringify(destination) + ',')
  await fs.writeFile(manifest, record)
  for (const method of ['lstat','realpath','opendir','open','statfs']) t.mock.method(fs, method)
  const rows = await verifyRecovery(folder)
  assert.match(rows[0].label, /SHA-256 matches · restore blocked/)
  assert.doesNotMatch(JSON.stringify(rows), /untrusted/)
  for (const method of ['lstat','realpath','opendir','open','statfs']) {
    for (const call of fs[method].mock.calls) assert.notEqual(call.arguments[0], destination)
  }
})

function desktop(folder) {
  const h = require('./host')(require('../extension').register)
  const state = {picks:0, progress:0, disposed:0, selection:[{scheme:'file',authority:'',fsPath:folder}]}
  h.api.ProgressLocation = {Notification:15}
  h.api.window.showOpenDialog = async options => {
    state.picks++
    assert.equal(options.canSelectFiles, false)
    assert.equal(options.canSelectFolders, true)
    assert.equal(options.canSelectMany, false)
    assert.equal(options.defaultUri, undefined)
    return state.selection
  }
  h.api.window.withProgress = async (options, run) => {
    assert.equal(options.location, 15)
    assert.equal(options.cancellable, true)
    state.progress++
    return run({}, {
      isCancellationRequested:false,
      onCancellationRequested(fn) {
        state.cancel = fn
        return {dispose() { state.disposed++ }}
      }
    })
  }
  state.run = h.commands['agentCustodian.verifyRecovery']
  return {h, state}
}

test('command cancels between real payload chunks, retries and clears the match on dismissal', async t => {
  const {folder, payload, manifest, text} = await fixture(t, Buffer.alloc(600000))
  const {h, state} = desktop(folder)
  const open = fs.open
  let reads = 0
  t.mock.method(fs, 'open', async (...args) => {
    const file = await open(...args)
    if (args[0] === payload) {
      const read = file.read.bind(file)
      file.read = async (...params) => {
        const chunk = await read(...params)
        if (++reads === 1) state.cancel()
        return chunk
      }
    }
    return file
  })
  await state.run()
  assert.equal(reads, 1)
  assert.deepEqual(h.labels(), [])
  assert.deepEqual(h.focus, [])
  await state.run()
  assert.equal(state.disposed, 2)
  assert.match(h.labels()[0], /SHA-256 matches · restore blocked/)
  const [root] = h.provider.getChildren()
  const [status, retry] = h.provider.getChildren(root).map(h.provider.getTreeItem)
  assert.equal(status.command, undefined)
  assert.doesNotMatch(JSON.stringify(status), /private|synthetic|verify-/)
  assert.equal(retry.command.command, 'agentCustodian.verifyRecovery')
  assert.equal(await fs.readFile(manifest, 'utf8'), text)
  assert.deepEqual(await fs.readFile(payload), Buffer.alloc(600000))
  state.selection = undefined
  await state.run(folder)
  assert.equal(state.picks, 3)
  assert.equal(state.progress, 2)
  assert.deepEqual(h.labels(), [])
  assert.deepEqual(h.warnings, [])
})

test('command keeps mismatch and missing checks blocked', async t => {
  const {folder, manifest} = await fixture(t, undefined, r => { r.files['.'].sha256 = sha('wrong') })
  const {h, state} = desktop(folder)
  for (const missing of [false,true]) {
    if (missing) await fs.unlink(manifest)
    await state.run()
    assert.equal(h.labels()[0], 'Payload unverified · restore blocked')
  }
})

test('trust and remote gates refuse before selection or verification', async t => {
  const {folder} = await fixture(t)
  const {h, state} = desktop(folder)
  const {workspace, env} = h.api
  const verify = t.mock.method(require('../verifyRecovery'), 'verifyRecovery')
  workspace.isTrusted = false
  await state.run()
  workspace.isTrusted = true
  env.remoteName = 'ssh'
  await state.run()
  delete env.remoteName
  env.uiKind = 2
  await state.run()
  env.uiKind = 1
  workspace.workspaceFolders = [{uri:{scheme:'vscode-remote'}}]
  await state.run()
  delete workspace.workspaceFolders
  assert.equal(state.picks, 0)
  const [uri] = state.selection
  for (const selection of [[uri,uri],[{...uri,authority:'server'}],[{...uri,scheme:'remote'}],
    [{...uri,fsPath:'//server/share/'+path.basename(folder)}],[{...uri,fsPath:path.dirname(folder)}]]) {
    state.selection = selection
    await state.run()
  }
  assert.equal(state.progress, 0)
  assert.equal(verify.mock.callCount(), 0)
  assert.doesNotMatch(JSON.stringify(h.warnings), /verify-|server/)
})

test('late verifier completions cannot replace newer rows or survive cancellation, trust loss or disposal', async t => {
  const {folder} = await fixture(t)
  let release, started
  let signal
  t.mock.method(require('../verifyRecovery'), 'verifyRecovery', (_, requestSignal) => {
    signal = requestSignal
    started()
    return new Promise(resolve => { release = resolve })
  })
  for (const event of ['cancel','replace','dispose','trust']) {
    const ready = new Promise(resolve => { started = resolve })
    const {h, state} = desktop(folder)
    const pending = state.run()
    await ready
    if (event === 'cancel') state.cancel()
    if (event === 'replace') await h.command()
    if (event === 'dispose') h.subscriptions.forEach(item => item.dispose())
    if (event === 'trust') h.api.workspace.isTrusted = false
    if (event !== 'trust') assert.ok(signal.aborted)
    const before = [...h.labels()]
    release([{label:'stale match'}])
    await pending
    assert.deepEqual(h.labels(), before)
    assert.equal(state.disposed, 1)
    assert.equal(h.focus.length, Number(event === 'replace'))
  }
})

test('a superseded picker cannot start a read or erase a newer match', async t => {
  const {folder} = await fixture(t)
  const {h, state} = desktop(folder)
  const verify = t.mock.method(require('../verifyRecovery'), 'verifyRecovery')
  let release
  const picker = h.api.window.showOpenDialog
  h.api.window.showOpenDialog = () => new Promise(resolve => { release = resolve })
  const late = state.run()
  h.api.window.showOpenDialog = picker
  await state.run()
  release(state.selection)
  await late
  assert.equal(verify.mock.callCount(), 1)
  assert.match(h.labels()[0], /matches · restore blocked/)
  assert.equal(h.focus.length, 1)
})

test('progress already cancelled and trust lost in picker prevent any verifier call', async t => {
  const {folder} = await fixture(t)
  const {h, state} = desktop(folder)
  const verify = t.mock.method(require('../verifyRecovery'), 'verifyRecovery')
  h.api.window.withProgress = (_, run) => run({}, {
    isCancellationRequested:true, onCancellationRequested:() => ({dispose() {}})
  })
  await state.run()
  h.api.window.showOpenDialog = async () => {
    h.api.workspace.isTrusted = false
    return state.selection
  }
  await state.run()
  assert.equal(verify.mock.callCount(), 0)
  assert.deepEqual(h.labels(), [])
  assert.deepEqual(h.focus, [])
})

test('history review and real payload verification replace each other without sharing authority', async t => {
  const {folder, manifest, text} = await fixture(t)
  const {h, state} = desktop(folder)
  h.doc.uri.fsPath = manifest
  h.doc.text = text
  h.api.window.showInputBox = async () => ''
  const history = h.commands['agentCustodian.importHistory']
  await history()
  assert.equal(state.picks, 0)
  assert.ok(h.labels().includes('Reported hold blocks purge'))
  await state.run()
  assert.equal(state.picks, 1)
  assert.match(h.labels()[0], /SHA-256 matches · restore blocked/)
  assert.ok(!h.labels().includes('Reported hold blocks purge'))
  await history()
  assert.equal(state.picks, 1)
  assert.ok(h.labels().includes('Historical metadata only · current availability unknown'))
  assert.ok(!h.labels().some(label => label.includes('SHA-256 matches')))
  assert.equal(await fs.readFile(manifest, 'utf8'), text)
})
