'use strict'

const app = 'Agent Custodian ' + require('./package.json').version
const { record, warn, registerDiagnostics } = require('./diagnostics')
const path = require('node:path')
const os = require('node:os')
const { Inventory } = require('./dist/inventory')
const { scan } = require('./dist/scanner')

function folderRows(text) {
  const values = JSON.parse(text)
  if (!Array.isArray(values) || values.length !== 7 ||
      values.some(n => !Number.isSafeInteger(n) || n < 0) ||
      JSON.stringify(values) + '\n' !== text) throw new Error('Invalid snapshot')
  const [files, folders, skipped, ...groups] = values
  const total = groups.reduce((a, b) => a + b)
  if (!Number.isSafeInteger(total) || !Number.isSafeInteger(files + folders + skipped)) throw new Error('Invalid totals')
  function format(bytes) {
    const exact = bytes.toLocaleString() + ' bytes'
    return bytes < 1048576 ? exact : (bytes / 1048576).toFixed(1) + ' MiB · ' + exact
  }
  return [
    'Advisory snapshot · ' + new Date().toLocaleTimeString(),
    'Logical size · ' + format(total),
    files + ' files · ' + folders + ' subfolders',
    ...['Dependencies', 'Build output', 'Caches', 'Other'].map((name, i) => name + ' · ' + format(groups[i])),
    skipped + ' entries skipped · excludes links and .git',
    'Protection and recovery status unknown · no cleanup authorization'
  ]
}

async function measure(...args) {
  const values = await scan(...args)
  return folderRows(JSON.stringify(values) + '\n')
}

function progressMessage(count, seconds, rate, bytes) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let unit = 0
  while (bytes >= 1024 && unit < units.length - 1) {
    bytes /= 1024
    unit++
  }
  const size = bytes.toLocaleString(undefined, { maximumFractionDigits: 2 }) + ' ' + units[unit]
  const speed = rate > 0 && rate < 0.1 ? '<0.1' :
    rate.toLocaleString(undefined, { maximumFractionDigits: rate < 10 ? 1 : 0 })
  const label = count === 1 ? ' entry' : ' entries'
  return count.toLocaleString() + label + ' · ' + speed + '/s · ' + size + ' · ' + seconds + 's'
}

function trusted(api) {
  return api.workspace.isTrusted && !api.env.remoteName &&
    api.env.uiKind === api.UIKind.Desktop
}

async function pickAgent(api) {
  const home = os.homedir()
  const code = process.platform === 'win32' ? process.env.APPDATA || path.join(home,'AppData','Roaming') :
    process.platform === 'darwin' ? path.join(home,'Library','Application Support') : path.join(home,'.config')
  const options = [
    ['Codex', process.env.CODEX_HOME || path.join(home,'.codex')],
    ['Claude Code', path.join(home,'.claude')],
    ['VS Code', path.join(code,'Code','User','workspaceStorage')],
    ['Copilot', process.env.COPILOT_HOME || path.join(home,'.copilot')],
    ['Cursor', path.join(home,'.cursor')],
    ['Gemini CLI', path.join(home,'.gemini')],
    ['OpenCode', path.join(home,'.local','share','opencode')],
    ['Conductor', path.join(home,'conductor','workspaces')],
    ['Multica', path.join(home,'.multica')]
  ].filter(([,folder])=>path.isAbsolute(folder)).map(([label,folder])=>({label,description:folder}))
  const chosen = await api.window.showQuickPick(options, {
    title:'Scan Agent Storage', placeHolder:'Choose one local data folder to measure. Use Scan Folder for other locations.'
  })
  return chosen && {uri:api.Uri.file(chosen.description), agent:chosen.label}
}

async function refresh(api, signal, mode = 'folder', onInventory) {
  const { window } = api
  if (!trusted(api)) throw new Error('Local desktop required')
  const agent = mode === 'agent' ? await pickAgent(api) : undefined
  const picked = mode === 'agent' ? agent && [agent.uri] : await window.showOpenDialog({
    title: app + ' · Scan Folder', openLabel: 'Scan Folder',
    canSelectFiles: false, canSelectFolders: true, canSelectMany: false,
    availableFileSystems: ['file']
  })
  if (!picked || signal.aborted) return
  const uri = picked[0]
  const current = () => !signal.aborted && trusted(api)
  if (!current() || uri.scheme !== 'file' || uri.authority || uri.query || uri.fragment) {
    throw new Error('Invalid folder')
  }
  return window.withProgress({
    location: api.ProgressLocation.Notification, title: 'Measuring folder', cancellable: true
  }, async (progress, token) => {
    let stage = 'opening'
    let entries = 0
    const started = performance.now()
    const controller = new AbortController()
    const cancel = () => controller.abort()
    const listener = token.onCancellationRequested(cancel)
    signal.addEventListener('abort', cancel)
    try {
      if (!current() || token.isCancellationRequested) return
      progress.report({ message: 'Opening folder…' })
      const inventory = onInventory && new Inventory(uri.fsPath,agent?.agent)
      const values = await scan(uri.fsPath, async () => {
        if (!current() || controller.signal.aborted) return false
        stage = 'scanning'
        return true
      }, controller.signal, 30000, (count, seconds, rate, bytes) => {
        entries = count
        progress.report({ message: progressMessage(count, seconds, rate, bytes) })
      }, inventory)
      if (current() && !controller.signal.aborted) {
        const result = folderRows(JSON.stringify(values) + '\n')
        onInventory?.(inventory, values)
        record(api, stage, 'complete', started, entries)
        return result
      }
    } catch (error) {
      if (!current() || controller.signal.aborted || error.message === 'cancelled') return
      const reasons = new Map([
        ['changed', 'Folder identity or metadata changed, or a link was detected. Choose a stable local project.'],
        ['overflow', 'The measured size exceeds the supported range. Choose a smaller folder.'],
        ['open', 'Cannot open this folder. Choose an accessible local folder outside links or synced placeholders.'],
        ['Unsupported folder', 'Choose a local project folder below the drive root.'],
        ['idle', 'No scan progress for 30 seconds. Try a smaller local subfolder.'],
        ['measurement', 'A directory changed or could not be measured. Pause writes or try a smaller subfolder.']
      ])
      const code = reasons.has(error.message) ? error.message : 'unexpected'
      const text = record(api, stage, code, started, entries, error)
      let reason = reasons.get(code) || 'Could not measure this local folder.'
      if (['EPERM','EACCES'].includes(error.code)) reason = 'Folder access denied. Choose a folder you have permission to read.'
      if (error.code === 'ENOENT') reason = 'A folder or file disappeared. Retry on a stable local project.'
      // An undismissed warning must not keep the progress notification running.
      void warn(api, app + ' · ' + reason, text)
    } finally {
      listener.dispose()
      signal.removeEventListener('abort', cancel)
    }
  })
}

module.exports = { progressMessage, registerDiagnostics, refresh, measure, folderRows }
