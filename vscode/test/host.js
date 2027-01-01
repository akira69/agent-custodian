const assert = require('node:assert/strict')
const sample = require('./sample.json')

function host(connect) {
  let reads = 0
  let refresh, command, provider, close, edit, switchEditor
  const commands = {}
  const warnings = []
  const subscriptions = []
  let persistedSamples = 0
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
    TreeItemCollapsibleState: { None:0, Collapsed:1, Expanded:2 },
    ThemeIcon: class { constructor(id) { this.id = id } },
    TreeItem: class { constructor(label) { this.label = label } },
    commands: {
      registerCommand(id, fn) {
        commands[id] = fn
        if (id === 'agentCustodian.showQueue') return disposable
        if (id === 'agentCustodian.connectMultica') return disposable
        if (['agentCustodian.taskActivity','agentCustodian.cleanWorktrees','agentCustodian.cleanArtifacts','agentCustodian.checkSuperpowers','agentCustodian.recycleSelected','agentCustodian.importReceipt','agentCustodian.verifyRecovery','agentCustodian.importInventory','agentCustodian.previewPlan','agentCustodian.importHistory','agentCustodian.switchFolder','agentCustodian.exportSummary','agentCustodian.dashboard','agentCustodian.clearTrends','agentCustodian.scanAgent','agentCustodian.pauseScan','agentCustodian.resumeScan','agentCustodian.retrySkipped','agentCustodian.revealFolder'].includes(id)) return disposable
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
  connect(api, {
    subscriptions,extensionUri:'file:///extension',
    workspaceState:{get:(_key,fallback)=>fallback,update(key,value) {
      if (key==='custodian.trends.v1') persistedSamples = value?.length ?? 0
    }}
  })
  assert.equal(subscriptions.length, refresh ? 31 : 26)
  assert.ok(subscriptions.every(item => typeof item.dispose === 'function'))
  let labels = []
  provider.onDidChangeTreeData(() => {
    const [report] = provider.getChildren()
    if (!report) { labels = []; return }
    const title = provider.getTreeItem(report)
    assert.ok(['Report','Recovery & History','Runs & Inventory','Measuring folders','Paused review','Partial review','Complete review','Resumed review','Stale review'].includes(title.label))
    assert.equal(title.iconPath,'file:///extension/icon.png')
    labels = provider.getChildren(report).map(row => provider.getTreeItem(row).label)
  })
  return { subscriptions, provider, api, doc, commands, command, refresh, close, edit, switchEditor, warnings, focus,
    reads: () => reads, labels: () => labels, persistedSamples:()=>persistedSamples }
}

module.exports = host
