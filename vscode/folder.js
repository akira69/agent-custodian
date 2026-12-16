'use strict'

const app = 'Agent Custodian ' + require('./package.json').version
const { record, warn, registerDiagnostics } = require('./diagnostics')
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

function trusted(api) {
  return api.workspace.isTrusted && !api.env.remoteName &&
    api.env.uiKind === api.UIKind.Desktop
}

async function refresh(api, signal) {
  const { window } = api
  if (!trusted(api)) throw new Error('Local desktop required')
  const picked = await window.showOpenDialog({
    title: app + ' · Scan Folder', openLabel: 'Select folder',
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
      const result = await measure(uri.fsPath, async () => {
        if (!current() || controller.signal.aborted) return false
        stage = 'confirmation'
        progress.report({ message: 'Waiting for confirmation…' })
        const choice = await window.showInformationMessage(
          app + ' · Scan this folder and its subfolders? Only file metadata will be measured.', { modal: true, detail: uri.fsPath }, 'Scan')
        if (choice !== 'Scan' || !current()) return false
        stage = 'scanning'
        return true
      }, controller.signal, 30000, (count, seconds) => {
        entries = count
        const unit = count === 1 ? 'entry' : 'entries'
        progress.report({ message: count.toLocaleString() + ' ' + unit + ' checked · ' + seconds + 's' })
      })
      if (current() && !controller.signal.aborted) {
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
        ['confirmation', 'Confirmation expired after two minutes. Start Scan Folder again.'],
        ['deadline', 'Scan reached the five-minute limit. Try a smaller subfolder.'],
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

module.exports = { registerDiagnostics, refresh, measure, folderRows }
