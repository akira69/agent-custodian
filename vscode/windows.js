'use strict'

const { spawn } = require('node:child_process')
const path = require('node:path')
const { MAX_BYTES } = require('./report')

function folderRows(text) {
  const values = JSON.parse(text)
  if (!Array.isArray(values) || values.length !== 7 ||
      values.some(n => !Number.isSafeInteger(n) || n < 0) ||
      JSON.stringify(values) + '\n' !== text) throw new Error('Invalid snapshot')
  const [files, folders, skipped, ...groups] = values
  const total = groups.reduce((a, b) => a + b)
  if (!Number.isSafeInteger(total) || files + folders + skipped > 250000) throw new Error('Invalid totals')
  function format(bytes) {
    const exact = bytes.toLocaleString() + ' bytes'
    return bytes < 1048576 ? exact : (bytes / 1048576).toFixed(1) + ' MiB · ' + exact
  }
  return [
    'Advisory snapshot · ' + new Date().toLocaleTimeString(),
    'Logical size · ' + format(total),
    files + ' files · ' + folders + ' subfolders',
    ...['Dependencies', 'Build output', 'Caches', 'Other'].map((name, i) => name + ' · ' + format(groups[i])),
    skipped + ' entries skipped · excludes links, offline items and .git',
    'Protection and recovery status unknown · no cleanup authorization'
  ]
}

function measure(folder, confirm, signal, timeout = 30000) {
  return new Promise((resolve, reject) => {
    if (signal.aborted || process.platform !== 'win32' || process.arch !== 'x64' ||
        !/^[A-Za-z]:\\[^\\]/.test(folder) || Buffer.from(folder).toString() !== folder ||
        Buffer.byteLength(folder) > 4095 || /[\x00-\x1f\x7f]/.test(folder)) {
      throw new Error('Unsupported folder')
    }
    const child = spawn(path.join(__dirname, 'runtime', 'python.exe'),
      ['-I', '-S', '-B', path.join(__dirname, 'windows.py'), folder],
      { cwd: __dirname, env: { SystemRoot: process.env.SystemRoot }, windowsHide: true, shell: false })
    let output = ''
    let size = 0
    let ready = false
    let confirmed = false
    let stopped = false
    function stop() {
      if (stopped) return
      stopped = true
      child.kill('SIGKILL')
      reject(new Error('Folder measurement stopped'))
    }
    const timer = setTimeout(stop, timeout)
    signal.addEventListener('abort', stop, { once: true })
    for (const stream of [child, child.stdin, child.stdout, child.stderr]) {
      stream.on('error', stop)
    }
    child.stderr.on('data', stop)
    child.stdout.on('data', chunk => {
      size += chunk.length
      if (size > MAX_BYTES || stopped) return stop()
      output += chunk.toString('latin1').replaceAll('\r', '')
      if (ready || output.length < 6) return
      if (output !== 'ready\n') return stop()
      ready = true
      output = ''
      Promise.resolve().then(confirm).then(ok => {
        if (!ok || stopped) return stop()
        confirmed = true
        child.stdin.end('yes\n')
      }).catch(stop)
    })
    child.once('close', code => {
      clearTimeout(timer)
      signal.removeEventListener('abort', stop)
      if (stopped || !confirmed || code !== 0) return stop()
      try { resolve(folderRows(output)) } catch (error) { reject(error) }
    })
  })
}

function trusted(api) {
  return api.workspace.isTrusted && !api.env.remoteName &&
    api.env.uiKind === api.UIKind.Desktop
}

async function refresh(api, signal) {
  const { window } = api
  if (!trusted(api)) throw new Error('Local desktop required')
  const picked = await window.showOpenDialog({
    title: 'Agent Custodian · Scan Folder', openLabel: 'Select folder',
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
  }, async (_, token) => {
    const controller = new AbortController()
    const cancel = () => controller.abort()
    const listener = token.onCancellationRequested(cancel)
    signal.addEventListener('abort', cancel)
    try {
      if (!current() || token.isCancellationRequested) return
      const result = await measure(uri.fsPath, async () => {
        if (!current() || controller.signal.aborted) return false
        const choice = await window.showInformationMessage(
          'Scan this folder and its subfolders? Only file metadata will be measured.', { modal: true, detail: uri.fsPath }, 'Scan')
        return choice === 'Scan' && current()
      }, controller.signal)
      if (current() && !controller.signal.aborted) return result
    } finally {
      listener.dispose()
      signal.removeEventListener('abort', cancel)
    }
  })
}

module.exports = { refresh, measure, folderRows }
