const test = require('node:test')
const assert = require('node:assert/strict')
const sample = require('./sample.json')
const { register } = require('../extension')

function host(connect = register) {
  let reads = 0
  let command, provider, close, edit, switchEditor
  const warnings = []
  const subscriptions = []
  const focus = []
  const doc = {
    uri: { scheme: 'file', authority: '' },
    lineCount: 2,
    text: JSON.stringify(sample),
    offsetAt(pos) {
      assert.equal(pos.line, this.lineCount)
      return this.text.length
    },
    getText() { reads++; return this.text }
  }
  const disposable = { dispose() {} }
  const api = {
    env: { uiKind: 1 }, UIKind: { Desktop: 1 },
    Position: class { constructor(line) { this.line = line } },
    EventEmitter: class {
      event = fn => { this.listener = fn }
      fire() { this.listener?.() }
      dispose() {}
    },
    TreeItem: class { constructor(label) { this.label = label } },
    commands: {
      registerCommand(id, fn) {
        assert.equal(id, 'agentCustodian.showReport')
        command = fn
        return disposable
      },
      executeCommand(id) { focus.push(id) }
    },
    workspace: {
      isTrusted: true,
      onDidCloseTextDocument(fn) { close = fn; return disposable },
      onDidChangeTextDocument(fn) { edit = fn; return disposable }
    },
    window: {
      activeTextEditor: { document: doc },
      registerTreeDataProvider(id, tree) {
        assert.equal(id, 'agentCustodian.report')
        provider = tree
        return disposable
      },
      onDidChangeActiveTextEditor(fn) { switchEditor = fn; return disposable },
      showWarningMessage(message) { warnings.push(message) }
    }
  }
  connect(api, { subscriptions })
  assert.equal(subscriptions.length, 6)
  assert.ok(subscriptions.every(item => typeof item.dispose === 'function'))
  let labels = []
  provider.onDidChangeTreeData(() => {
    labels = provider.getChildren().map(row => {
      const item = provider.getTreeItem(row)
      assert.equal(item.command, undefined)
      assert.equal(provider.getChildren(row).length, 0)
      return item.label
    })
  })
  return { api, doc, command, close, edit, switchEditor, warnings, focus,
    reads: () => reads, labels: () => labels }
}

test('replace, focus and clear on invalid retry without echoing input', async () => {
  const h = host()
  await h.command()
  assert.deepEqual(h.focus, ['agentCustodian.report.focus'])
  assert.ok(h.labels().includes('Logical: 1024 bytes'))
  h.doc.text = JSON.stringify({ ...sample, logical_bytes: 512 })
  await h.command()
  assert.ok(h.labels().includes('Logical: 512 bytes'))
  assert.ok(!h.labels().includes('Logical: 1024 bytes'))
  h.doc.text = 'private!'
  await h.command()
  assert.deepEqual(h.labels(), [])
  assert.equal(h.reads(), 3)
  assert.equal(h.warnings.length, 1)
  assert.doesNotMatch(h.warnings[0], /private/)
})

for (const [name, invalidate] of Object.entries({
  edit: h => h.edit({ document: h.doc }),
  close: h => h.close(h.doc),
  switch: h => h.switchEditor({ document: {} }),
  blur: h => h.switchEditor(undefined)
})) {
  test('invalidate on ' + name, async () => {
    const h = host()
    await h.command()
    h.edit({ document: {} })
    h.close({})
    assert.ok(h.labels().length)
    invalidate(h)
    assert.deepEqual(h.labels(), [])
    assert.equal(h.reads(), 1)
  })
}

for (const [name, restrict] of Object.entries({
  absent: h => { h.api.window.activeTextEditor = undefined },
  virtual: h => { h.doc.uri.scheme = 'untitled' },
  authority: h => { h.doc.uri.authority = 'example' },
  remote: h => { h.api.env.remoteName = 'remote' },
  web: h => { h.api.env.uiKind = 2 },
  restricted: h => { h.api.workspace.isTrusted = false },
  oversized: h => { h.doc.text = ' '.repeat(65537) }
})) {
  test('no buffer read when ' + name, async () => {
    const h = host()
    assert.equal(h.reads(), 0)
    await h.command()
    assert.ok(h.labels().length)
    restrict(h)
    await h.command()
    assert.deepEqual(h.labels(), [])
    assert.equal(h.reads(), 1)
    assert.equal(h.warnings.length, 1)
  })
}

test('desktop entry activates using only the viewer and VS Code API', async () => {
  const { readFileSync } = require('node:fs')
  const { runInNewContext } = require('node:vm')
  const manifest = require('../package.json')
  assert.equal(manifest.capabilities.untrustedWorkspaces.supported, false)
  assert.deepEqual(manifest.contributes.commands.map(c => c.command), ['agentCustodian.showReport'])
  assert.equal(manifest.contributes.configuration, undefined)
  assert.equal(manifest.dependencies, undefined)
  assert.equal(manifest.contributes.views.explorer[0].id, 'agentCustodian.report')
  const imports = []
  function load(path, allowed) {
    const module = {}
    const code = readFileSync(require.resolve(path), 'utf8')
    runInNewContext(code, {
      module, Buffer,
      require(name) {
        imports.push(name)
        assert.ok(Object.hasOwn(allowed, name))
        return allowed[name]
      }
    })
    return module.exports
  }
  const h = host((api, context) => {
    const report = load('../report', {})
    load('../' + manifest.main, { './report': report, vscode: api }).activate(context)
  })
  await h.command()
  assert.deepEqual(imports, ['./report', 'vscode'])
  assert.deepEqual(h.focus, ['agentCustodian.report.focus'])
  assert.ok(h.labels().includes('Expired candidates: 3'))
})
