const assert = require('node:assert/strict')
const sample = require('./sample.json')

function host(connect) {
  let reads = 0
  let refresh, command, provider, close, edit, switchEditor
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
    Uri: { joinPath: (base, file) => base + '/' + file },
    TreeItem: class { constructor(label) { this.label = label } },
    commands: {
      registerCommand(id, fn) {
        if (id === 'agentCustodian.refreshFolder') { refresh = fn; return disposable }
        assert.equal(id, 'agentCustodian.showReport')
        command = fn
        return disposable
      },
      executeCommand(id) { focus.push(id) }
    },
    workspace: {
      isTrusted: true,
      onDidChangeWorkspaceFolders() { return disposable },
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
  connect(api, { subscriptions, extensionUri: 'file:///extension' })
  assert.equal(subscriptions.length, refresh ? 9 : 6)
  assert.ok(subscriptions.every(item => typeof item.dispose === 'function'))
  let labels = []
  provider.onDidChangeTreeData(() => {
    labels = provider.getChildren().map((row, index) => {
      const item = provider.getTreeItem(row)
      assert.equal(item.iconPath, index === 0 ? 'file:///extension/icon.png' : undefined)
      assert.equal(item.command, undefined)
      assert.equal(provider.getChildren(row).length, 0)
      return item.label
    })
  })
  return { api, doc, command, refresh, close, edit, switchEditor, warnings, focus,
    reads: () => reads, labels: () => labels }
}

module.exports = host
