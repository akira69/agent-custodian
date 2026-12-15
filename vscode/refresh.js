'use strict'

const { spawn } = require('node:child_process')
const path = require('node:path')
const { MAX_BYTES } = require('./report')

// Private pipe format. Require the helper's exact serialization to reject
// duplicate fields, rounded numbers and any unexpected output.
function folderRows(text) {
  const { scope, at, incomplete, logical_bytes: bytes } = JSON.parse(text)
  if (scope !== 'direct-files-v1' || incomplete !== true ||
      typeof at !== 'string' || !/^(?!0000)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$/.test(at) ||
      new Date(at).toISOString() !== at.slice(0, 19) + '.000Z' ||
      !Number.isSafeInteger(bytes) || bytes < 0 ||
      text !== JSON.stringify({
        scope, at, incomplete, logical_bytes: bytes, protected_bytes: null,
        checkpoints: null, holds: null, expired_candidates: null,
        failed_restores: null, shares_checked: null, offline_shares: null
      }) + '\n') throw new Error('Invalid folder snapshot')
  return [
    'Partial results · snapshot may be stale',
    'Immediate regular files only · excludes links and subfolders',
    'Reported at: ' + at,
    'Logical: ' + bytes + ' bytes',
    'Protection and sessions unavailable',
    'Checkpoints, holds, expiry and restores unavailable',
    'Share availability unavailable',
    'No cleanup authorization'
  ]
}

function measure(folder, confirm, signal, timeout = 30000) {
  return new Promise((resolve, reject) => {
    if (signal.aborted || process.platform !== 'linux' || process.arch !== 'x64' ||
        !path.isAbsolute(folder) || Buffer.from(folder).toString() !== folder ||
        Buffer.byteLength(folder) > 4095 || /[\x00-\x1f\x7f]/.test(folder)) {
      throw new Error('Unsupported folder')
    }
    const child = spawn('/usr/bin/python3',
      ['-I', '-S', '-B', path.join(__dirname, 'folder.py'), '--root', folder],
      { cwd: '/', env: {}, shell: false })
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
      output += chunk.toString('latin1')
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
  const { window, workspace } = api
  if (!trusted(api)) throw new Error('Local desktop required')
  const picked = await window.showWorkspaceFolderPick({ placeHolder: 'Measure immediate files' })
  if (!picked || signal.aborted) return
  const uri = picked.uri
  const current = () => !signal.aborted && trusted(api) &&
    workspace.workspaceFolders?.some(f => f.uri.toString() === uri.toString())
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
          'Measure immediate regular files in this folder?', { modal: true, detail: uri.fsPath }, 'Measure')
        return choice === 'Measure' && current()
      }, controller.signal)
      if (current() && !controller.signal.aborted) return result
    } finally {
      listener.dispose()
      signal.removeEventListener('abort', cancel)
    }
  })
}

module.exports = { refresh, measure, folderRows }
