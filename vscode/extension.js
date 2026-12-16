'use strict'

const { createPanel } = require('./explorer')
const { reportRows, MAX_BYTES } = require('./report')

function register(api, context, refresh) {
  const { window, workspace, commands } = api
  const changes = new api.EventEmitter()
  let pending
  let source
  const panel = createPanel(api, context, () => changes.fire(undefined))

  function clear() {
    pending?.abort()
    pending = undefined
    source = undefined
    panel.set([])
    changes.fire(undefined)
  }

  function invalidate(document) {
    if (source?.has(document)) clear()
  }

  // Keep imported records separate from scan history. Only read a local buffer
  // after an explicit command and invalidate the rows when its source changes.
  async function importRecords(history) {
    const doc = window.activeTextEditor?.document
    const valid = () => workspace.isTrusted && !api.env.remoteName && api.env.uiKind === api.UIKind.Desktop &&
      doc && !doc.isClosed && doc.uri.scheme === 'file' && !doc.uri.authority &&
      window.activeTextEditor?.document === doc
    if (!valid()) return window.showWarningMessage('Open a local report or history file in a trusted desktop window.')
    const version = doc.version
    const query = history ? await window.showInputBox({title:'Filter recovery history',prompt:'Enter an ID, date, agent, path or status. Press Enter to show all.'}) : ''
    if (query===undefined || !valid() || doc.version!==version) return
    const max = history ? 2*1024*1024 : 256*1024
    if (doc.offsetAt(new api.Position(doc.lineCount,0))>max) return window.showWarningMessage('Report exceeds '+(max/1024)+' KiB.')
    const text = doc.getText()
    if (Buffer.byteLength(text)>max) return window.showWarningMessage('Report exceeds '+(max/1024)+' KiB.')
    const rows = history ? require('./recovery').recoveryRows(text,query) : require('./offline').offlineRows(text)
    clear()
    panel.importRows(history ? 'Recovery & History' : 'Runs & Inventory',rows)
    source = new WeakSet([doc])
    changes.fire(undefined)
    return commands.executeCommand('agentCustodian.report.focus')
  }

  function showReport() {
    clear()
    const doc = window.activeTextEditor?.document
    if (!workspace.isTrusted || api.env.remoteName || api.env.uiKind !== api.UIKind.Desktop ||
        !doc || doc.isClosed || doc.uri.scheme !== 'file' || doc.uri.authority) {
      return window.showWarningMessage('Open a report file in a trusted local desktop window.')
    }

    try {
      // offsetAt clamps the position just past the last line to the document end.
      const length = doc.offsetAt(new api.Position(doc.lineCount, 0))
      if (length > MAX_BYTES) return window.showWarningMessage('Report exceeds 64 KiB.')
      panel.set(reportRows(doc.getText()))
    } catch {
      return window.showWarningMessage('Expected an Agent Custodian JSON report of at most 64 KiB.')
    }
    source = new WeakSet([doc])
    changes.fire(undefined)
    return commands.executeCommand('agentCustodian.report.focus')
  }

  if (refresh) {
    async function run(mode) {
      clear()
      const request = new AbortController()
      pending = request
      try {
        let inventory, values, scans
        const result = await refresh(api, request.signal, mode, (index, totals, results) => {
          scans = results
          inventory = index
          values = totals
        })
        if (pending !== request || !result || !workspace.isTrusted || api.env.remoteName ||
            api.env.uiKind !== api.UIKind.Desktop) return
        panel.set(result, inventory, values, scans)
        changes.fire(undefined)
        return commands.executeCommand('agentCustodian.report.focus')
      } catch {
        if (pending === request) {
          clear()
          return window.showWarningMessage('Scan unavailable. Choose a local folder in a trusted desktop window.')
        }
      }
    }
    context.subscriptions.push(
      commands.registerCommand('agentCustodian.refreshFolder', () => run('folder')),
      commands.registerCommand('agentCustodian.scanAgent', () => run('agent')),
      workspace.onDidChangeWorkspaceFolders(() => { if (pending) clear() }),
      { dispose: clear }
    )
  }

  context.subscriptions.push(
    changes,
    window.registerTreeDataProvider('agentCustodian.report', {
      onDidChangeTreeData: changes.event,
      getChildren: panel.children,
      getTreeItem: panel.item
    }),
    commands.registerCommand('agentCustodian.showReport', showReport),
    commands.registerCommand('agentCustodian.importHistory', () => importRecords(true)),
    commands.registerCommand('agentCustodian.importInventory', () => importRecords(false)),
    workspace.onDidChangeTextDocument(event => invalidate(event.document)),
    workspace.onDidCloseTextDocument(invalidate),
    window.onDidChangeActiveTextEditor(editor => {
      if (source && !source.has(editor?.document)) clear()
    })
  )
}

function activate(context) {
  const api = require('vscode')
  const folder = require('./folder')
  folder.registerDiagnostics(api, context)
  register(api, context, folder.refresh)
}

module.exports = { activate, register }
