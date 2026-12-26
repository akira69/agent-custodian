'use strict'

const path = require('node:path')
const fs = require('node:fs')
const os = require('node:os')
const { local, trustedDesktop } = require('./dist/recoverySelection')
const title = 'Connect Multica'
const pythonHelp = 'Setup needs Python 3.9+ on the desktop PATH. Check Python and restart VS Code.'
const message = 'Open a trusted local desktop window to connect Multica.'

function outside(api, filename) {
  return !(api.workspace.workspaceFolders ?? []).some(({uri}) => {
    const rel = path.relative(uri.fsPath, filename)
    return !path.isAbsolute(rel) && rel !== '..' && !rel.startsWith('..' + path.sep)
  })
}

function executable(api, name, help) {
  for (const dir of (process.env.PATH ?? '').split(path.delimiter)) {
    if (!path.isAbsolute(dir) || /^[\\/]{2}/.test(dir)) continue
    const candidate = path.join(dir, name)
    try {
      const real = fs.realpathSync(candidate)
      if (/^[\\/]{2}/.test(real) || !outside(api, candidate) || !outside(api, real)) continue
      fs.accessSync(candidate, fs.constants.X_OK)
      if (fs.statSync(candidate).isFile()) return candidate
    } catch { /* Skip unavailable PATH entries. */ }
  }
  throw new Error(help)
}

// No shell, executable settings, webview messages or user-supplied command arguments.
function request(api, data) {
  const win = process.platform === 'win32'
  const python = executable(api, win ? 'python.exe' : 'python3', pythonHelp)
  const cli = executable(api, win ? 'multica.exe' : 'multica',
    'Install the Multica CLI on the desktop PATH, run multica login and restart VS Code.')
  const args = ['-I', '-B', '-S', path.join(__dirname, 'multica_bridge.py'), cli]
  return new Promise((resolve, reject) => {
    const child = require('node:child_process').execFile(python, args, {
      cwd:__dirname, shell:false, windowsHide:true, timeout:60000, maxBuffer:4 * 1024 * 1024
    }, (err, stdout) => {
      if (err) return reject(new Error(err.killed ? 'Multica setup timed out. Check your connection.' : pythonHelp))
      try {
        const result = JSON.parse(stdout)
        if (result.error) reject(new Error(result.error))
        else resolve(result.value)
      } catch { reject(new Error('Invalid setup response. Check your installation.')) }
    })
    child.stdin.on('error', () => reject(new Error(pythonHelp)))
    child.stdin.end(JSON.stringify(data))
  })
}

async function wizard(api, send) {
  const { window } = api
  function guard() {
    if (!trustedDesktop(api)) throw new Error(message)
  }
  const run = (action, fields = {}) => {
    guard()
    return window.withProgress({ location:api.ProgressLocation.Notification,
      title: action === 'save' ? 'Checking and saving Multica profile…' : 'Checking Multica connection…'
    }, () => {
      guard()
      return send(api, {action, ...fields})
    })
  }
  function pick(rows, placeHolder) {
    guard()
    return window.showQuickPick(rows.map(row => ({label:row.name, description:row.id, row})),
      { title, placeHolder, matchOnDescription:true }).then(choice => choice?.row)
  }

  const { account, workspaces, linux } = await run('discover')
  const space = await pick(workspaces, 'Signed in as ' + account.name + ' · Choose a workspace')
  if (!space) return
  const runtimes = await run('runtimes', { account:account.id, workspace:space.id })
  const runtime = await pick(runtimes, 'Choose an online runtime you own in ' + space.name)
  if (!runtime) return
  const pin = { account_id:account.id, workspace_id:space.id, runtime_id:runtime.id }
  const roots = []
  while (linux) {
    guard()
    const choice = await window.showQuickPick([
      {label:'Add system folder', description:'Worker checkouts on the system drive', role:'system'},
      {label:'Add scratch folder', description:'Worker checkouts on a data drive', role:'scratch'},
      {label:roots.length ? 'Review profile' : 'Continue without folders', description:roots.length ? roots.map(r => r.path).join(', ') : 'Connection check only'}
    ], { title, placeHolder:'Select local worker folders for ' + runtime.name })
    if (!choice) return
    if (!choice.role) break
    guard()
    const [uri] = await window.showOpenDialog({ title, canSelectFiles:false, canSelectFolders:true,
      canSelectMany:false, openLabel:'Verify worker folder' }) ?? []
    if (!uri) return
    if (!local(uri)) throw new Error('Select a local worker folder.')
    roots.push(await run('folder', { path:uri.fsPath, role:choice.role }))
  }
  guard()
  const name = 'multica-' + space.id.slice(0, 8) + '-' + runtime.id.slice(0, 8) + '.json'
  const uri = await window.showSaveDialog({ title:'Choose a new private profile outside your projects',
    defaultUri:api.Uri.file(path.join(os.homedir(), name)), filters:{'Custodian profile':['json']} })
  if (!uri) return
  if (!local(uri) || !outside(api, uri.fsPath)) throw new Error('Choose a local profile outside the workspace.')
  const detail = [
    'Account  ' + account.name + '  ' + account.id,
    'Workspace  ' + space.name + '  ' + space.id,
    'Runtime  ' + runtime.name + '  ' + runtime.id,
    ...roots.map(r => r.role + '  ' + r.path + '  (mount ' + r.mount + ')'),
    roots.length ? '' : 'Connection only. Live checkout review requires worker folders on Linux.',
    uri.fsPath, '', 'Saves IDs and any folder identities. No credentials, cleanup or change to Multica defaults.'
  ].join('\n')
  guard()
  const confirm = await window.showInformationMessage('Save this Multica profile?', {modal:true, detail}, 'Save Profile')
  if (confirm !== 'Save Profile') return
  await run('save', {pin, roots, path:uri.fsPath})
  await window.showInformationMessage('Multica verified. Profile saved to ' + uri.fsPath +
    (roots.length ? '. Use it with queue scan --multica-live --profile in the CLI.' : '. Use it with queue multica-check --profile in the CLI.'))
}

async function connect(api, send = request) {
  for (;;) {
    try { return await wizard(api, send) }
    catch (error) {
      if (!trustedDesktop(api)) return api.window.showErrorMessage(message)
      if (await api.window.showErrorMessage(error.message, 'Retry') !== 'Retry') return
    }
  }
}

module.exports = { connect }
