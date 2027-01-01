'use strict'

const { createPanel } = require('./explorer')
const { reportRows, MAX_BYTES } = require('./report')

function register(api, context, refresh) {
  const { window, workspace, commands } = api
  const changes = new api.EventEmitter()
  let pending
  let reviewSession
  let reviewSummary
  let measuring = false
  let source
  let queueView
  let importGeneration = 0
  const panel = createPanel(api, context, () => changes.fire(undefined))

  function clear() {
    importGeneration++
    pending?.abort()
    pending = undefined
    reviewSession = undefined
    reviewSummary = undefined
    measuring = false
    source = undefined
    panel.set([])
    changes.fire(undefined)
  }

  function invalidate(document) {
    if (queueView?.doc===document) queueView.view.dispose()
    if (source?.has(document)) clear()
  }

  function showQueue() {
    const doc = window.activeTextEditor?.document
    const {trustedDesktop,local} = require('./dist/recoverySelection')
    if (!trustedDesktop(api) || !doc || doc.isClosed || !local(doc.uri)) {
      return window.showWarningMessage('Open a local queue JSON file in a trusted desktop window.')
    }
    const max = 8*1024*1024
    const tooLarge = () => window.showWarningMessage('Queue exceeds 8 MiB. Open the CLI-generated HTML locally instead.')
    if (doc.offsetAt(new api.Position(doc.lineCount,0))>max) return tooLarge()
    const text = doc.getText()
    if (Buffer.byteLength(text)>max) return tooLarge()
    let html
    try {
      html = require('./dashboard').queueDashboard(text)
    } catch {
      return window.showWarningMessage('Open a JSON preview from Agent Custodian queue scan, queue space, queue monitor or queue orbit.')
    }
    queueView?.view.dispose()
    const view = window.createWebviewPanel('custodianQueue','Agent Custodian · Cleanup Review',api.ViewColumn.Beside,
      {enableScripts:true,enableCommandUris:false,localResourceRoots:[]})
    queueView = {doc,view}
    view.onDidDispose(()=>{ if (queueView?.view===view) queueView=undefined })
    view.iconPath = api.Uri.joinPath(context.extensionUri,'icon.png')
    view.webview.html = html
  }

  // Keep imported records separate from scan history. Only read a local buffer
  // after an explicit command and invalidate the rows when its source changes.
  async function importRecords(kind) {
    const history = kind === 'history'
    const doc = window.activeTextEditor?.document
    const generation = ++importGeneration
    const { trustedDesktop, local } = require('./dist/recoverySelection')
    const valid = () => generation === importGeneration && trustedDesktop(api) &&
      doc && !doc.isClosed && local(doc.uri) &&
      window.activeTextEditor?.document === doc
    if (!valid()) return window.showWarningMessage('Open a local report or history file in a trusted desktop window.')
    const version = doc.version
    const query = history ? await window.showInputBox({title:'Filter recovery history',prompt:'Enter an ID, date, agent, path or status. Press Enter to show all.'}) : ''
    if (query===undefined || !valid() || doc.version!==version) return
    const max = kind === 'inventory' ? 256*1024 : 2*1024*1024
    if (doc.offsetAt(new api.Position(doc.lineCount,0))>max) return window.showWarningMessage('Report exceeds '+(max/1024)+' KiB.')
    const text = doc.getText()
    if (Buffer.byteLength(text)>max) return window.showWarningMessage('Report exceeds '+(max/1024)+' KiB.')
    const rows = history
      ? require('./recovery').recoveryRows(text, query, value => require('./restoreReview').restoreRows(value))
      : kind === 'receipt' ? require('./receipt').receiptRows(text) : require('./offline').offlineRows(text)
    clear()
    panel.importRows(history ? 'Recovery & History' : 'Runs & Inventory',rows)
    source = new WeakSet([doc])
    changes.fire(undefined)
    return commands.executeCommand('agentCustodian.report.focus')
  }

  async function showReport() {
    // Invalidate stale imports, but keep a local scan until replacement is accepted.
    if (source || !workspace.isTrusted || api.env.remoteName || api.env.uiKind !== api.UIKind.Desktop) clear()
    const generation = ++importGeneration
    const doc = window.activeTextEditor?.document
    if (!workspace.isTrusted || api.env.remoteName || api.env.uiKind !== api.UIKind.Desktop ||
        !doc || doc.isClosed || doc.uri.scheme !== 'file' || doc.uri.authority) {
      return window.showWarningMessage('Open a report file in a trusted local desktop window.')
    }

    const version = doc.version
    let rows
    try {
      // offsetAt clamps the position just past the last line to the document end.
      const length = doc.offsetAt(new api.Position(doc.lineCount, 0))
      if (length > MAX_BYTES) return window.showWarningMessage('Report exceeds 64 KiB.')
      rows = reportRows(doc.getText())
    } catch {
      return window.showWarningMessage('Expected an Agent Custodian JSON report of at most 64 KiB.')
    }
    if (panel.hasScan()) {
      const choice = await window.showWarningMessage('Replace the current scan with the report from the active file?',
        {modal:true, detail:'This discards the current folder breakdown and selections.'}, 'Replace Scan')
      if (choice !== 'Replace Scan' || generation !== importGeneration || doc.isClosed ||
          doc.version !== version || window.activeTextEditor?.document !== doc ||
          !workspace.isTrusted || api.env.remoteName || api.env.uiKind !== api.UIKind.Desktop) return
    }
    clear()
    panel.set(rows)
    source = new WeakSet([doc])
    changes.fire(undefined)
    return commands.executeCommand('agentCustodian.report.focus')
  }

  async function verifyRecovery() {
    clear()
    const { trustedDesktop, selectRecovery } = require('./dist/recoverySelection')
    if (!trustedDesktop(api)) return window.showWarningMessage('Verification requires a trusted local desktop window. Restore blocked.')
    const request = new AbortController()
    pending = request
    const current = () => pending === request && !request.signal.aborted && trustedDesktop(api)
    try {
      const rows = await selectRecovery(api, request, require('./verifyRecovery').verifyRecovery)
      if (!rows || !current()) return
      panel.verification(rows)
      changes.fire(undefined)
      return commands.executeCommand('agentCustodian.report.focus')
    } catch {
      if (current()) return window.showWarningMessage('Verification unavailable. Choose one trusted local recovery ID folder. Restore blocked.')
    }
  }

  if (refresh) {
    const trusted = () => workspace.isTrusted && !api.env.remoteName && api.env.uiKind === api.UIKind.Desktop
    const current = request => pending === request && !request.signal.aborted && trusted()
    function showReview(summary, previous) {
      reviewSummary = summary
      measuring = summary.status === 'running'
      panel.showReview(summary, previous)
      changes.fire(undefined)
    }
    function reviewCommand(id) {
      if (!trusted()) { clear(); return false }
      if (!reviewSession || (id !== undefined && id !== reviewSession.id)) return false
      if (reviewSession.settingsKey !== require('./folder').settingsKey(api)) {
        clear()
        return false
      }
      return true
    }
    async function continueReview(id, ids) {
      if (!reviewCommand(id) || measuring || reviewSummary?.limited) return
      if (!['paused','partial','stale'].includes(reviewSummary?.status)) return
      const permitted = new Set(reviewSummary.gaps.map(gap=>gap.unitId).filter(Boolean))
      if (ids !== undefined && (!Array.isArray(ids) || !ids.length || ids.length>1000 ||
          ids.some(unitId=>!permitted.has(unitId)))) return
      const request = new AbortController()
      const session = reviewSession
      pending?.abort()
      pending = request
      showReview({id:session.id,status:'running'})
      try {
        const summary = await require('./folder').reviewProgress(api,session,request.signal,ids)
        if (!current(request)) { if (pending === request) clear(); return }
        if (!summary) { clear(); return }
        showReview(summary)
      } catch {
        if (current(request)) clear()
      }
    }
    async function run(mode) {
      const previous = panel.summary()
      clear()
      const request = new AbortController()
      pending = request
      try {
        let inventory, values, scans
        const result = await refresh(api, request.signal, mode, (index, totals, results) => {
          scans = results
          inventory = index
          values = totals
        }, {
          start(session) {
            if (!current(request)) return
            reviewSession = session
            showReview({id:session.id,status:'running'},previous)
          }
        })
        if (!current(request)) {
          if (pending === request) clear()
          return
        }
        if (!result) {
          if (reviewSession) clear()
          return
        }
        if (result.review) showReview(result.review)
        else {
          reviewSession = undefined
          reviewSummary = undefined
          measuring = false
          panel.set(result, inventory, values, scans, inventory ? undefined : previous)
          changes.fire(undefined)
        }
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
      commands.registerCommand('agentCustodian.pauseScan', id => {
        if (reviewCommand(id) && measuring) reviewSession.pause()
      }),
      commands.registerCommand('agentCustodian.resumeScan', id => continueReview(id)),
      commands.registerCommand('agentCustodian.retrySkipped', (id, ids) =>
        continueReview(id, ids ?? [...new Set(reviewSummary?.gaps?.map(gap=>gap.unitId).filter(Boolean))]))
    )
  }

  if (workspace.onDidChangeConfiguration) {
    context.subscriptions.push(workspace.onDidChangeConfiguration(event=>{
      if (reviewSession && (!workspace.isTrusted || (event.affectsConfiguration('agentCustodian') &&
          reviewSession.settingsKey !== require('./folder').settingsKey(api)))) clear()
    }))
  }
  if (workspace.onDidChangeWorkspaceTrust) {
    context.subscriptions.push(workspace.onDidChangeWorkspaceTrust(()=>{ if (!workspace.isTrusted) clear() }))
  }
  context.subscriptions.push(
    { dispose() { queueView?.view.dispose(); clear() } },
    workspace.onDidChangeWorkspaceFolders(() => {
      queueView?.view.dispose()
      if (pending || source) clear(); else importGeneration++
    }),
    commands.registerCommand('agentCustodian.verifyRecovery', verifyRecovery),
    changes,
    window.registerTreeDataProvider('agentCustodian.report', {
      onDidChangeTreeData: changes.event,
      getChildren: panel.children,
      getTreeItem: panel.item
    }),
    commands.registerCommand('agentCustodian.showReport', showReport),
    commands.registerCommand('agentCustodian.showQueue', showQueue),
    commands.registerCommand('agentCustodian.connectMultica', () => require('./multica').connect(api)),
    commands.registerCommand('agentCustodian.importReceipt', () => importRecords('receipt')),
    commands.registerCommand('agentCustodian.importHistory', () => importRecords('history')),
    commands.registerCommand('agentCustodian.importInventory', () => importRecords('inventory')),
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
