'use strict'

const { reportRows, MAX_BYTES } = require('./report')

function register(api, context, refresh) {
  const { window, workspace, commands } = api
  const changes = new api.EventEmitter()
  let pending
  let source
  let rows = []

  function clear() {
    pending?.abort()
    pending = undefined
    source = undefined
    rows = []
    changes.fire(undefined)
  }

  function invalidate(document) {
    if (source?.has(document)) clear()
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
      rows = reportRows(doc.getText())
    } catch {
      return window.showWarningMessage('Expected an Agent Custodian JSON report of at most 64 KiB.')
    }
    source = new WeakSet([doc])
    changes.fire(undefined)
    return commands.executeCommand('agentCustodian.report.focus')
  }

  if (refresh) {
    context.subscriptions.push(
      commands.registerCommand('agentCustodian.refreshFolder', async () => {
        clear()
        const request = new AbortController()
        pending = request
        try {
          const result = await refresh(api, request.signal)
          if (pending !== request || !result || !workspace.isTrusted || api.env.remoteName ||
              api.env.uiKind !== api.UIKind.Desktop) return
          rows = result
          changes.fire(undefined)
          return commands.executeCommand('agentCustodian.report.focus')
        } catch {
          if (pending === request) {
            clear()
            return window.showWarningMessage('Scan unavailable. Choose a local folder in a trusted desktop window.')
          }
        }
      }),
      workspace.onDidChangeWorkspaceFolders(() => { if (pending) clear() }),
      { dispose: clear }
    )
  }

  context.subscriptions.push(
    changes,
    window.registerTreeDataProvider('agentCustodian.report', {
      onDidChangeTreeData: changes.event,
      getChildren: parent => parent === undefined ? rows : [],
      getTreeItem(label) {
        const item = new api.TreeItem(label)
        if (label === rows[0]) item.iconPath = api.Uri.joinPath(context.extensionUri, 'icon.png')
        return item
      }
    }),
    commands.registerCommand('agentCustodian.showReport', showReport),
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
