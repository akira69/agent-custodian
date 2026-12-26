'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { connect } = require('../multica')

function fixture() {
  const file = name => ({scheme:'file', fsPath:path.resolve(name)})
  const h = { calls:[], errors:[], picks:[0,0,1,2], output:file('private.json'), confirm:'Save Profile', linux:true }
  h.api = {
    workspace:{ isTrusted:true, workspaceFolders:[{uri:file('project')}] },
    Uri:{file}, env:{uiKind:1}, UIKind:{Desktop:1}, ProgressLocation:{Notification:1},
    window:{
      withProgress:(_, run) => run(),
      showQuickPick:async rows => rows[h.picks.shift()],
      showSaveDialog:async () => h.output,
      showOpenDialog:async () => [file('worker')],
      showInformationMessage:async (_, options) => {
        if (options?.modal) {
          h.detail = options.detail
          h.beforeSave?.()
          return h.confirm
        }
      },
      showErrorMessage:async message => { h.errors.push(message); return h.retry?.() }
    }
  }
  h.run = () => connect(h.api, async (_, data) => {
    h.calls.push(data)
    if (h.fail) throw new Error('Run multica login')
    return {
      discover:{account:{id:'a',name:'Alice'}, workspaces:[{id:'w',name:'Workspace'}], linux:h.linux},
      runtimes:[{id:'r',name:'Runtime'}],
      folder:{path:data.path, role:data.role, mount:'volume'},
      save:data.path
    }[data.action]
  })
  return h
}

test('explicit review binds the selected account, workspace, runtime and verified folder', async () => {
  const h = fixture()
  await h.run()
  assert.deepEqual(h.errors, [])
  assert.deepEqual(h.calls.map(c => c.action), ['discover','runtimes','folder','save'])
  assert.deepEqual(h.calls.at(-1), {action:'save', path:h.output.fsPath,
    pin:{account_id:'a', workspace_id:'w', runtime_id:'r'},
    roots:[{role:'scratch',path:path.resolve('worker'), mount:'volume'}]})
  for (const word of ['Alice','Workspace','Runtime','scratch','private.json']) assert.ok(h.detail.includes(word))
})

test('cancel at each picker or confirmation leaves profiles alone', async () => {
  for (const change of [{picks:[]}, {picks:[0]}, {picks:[0,0]}, {output:null}, {confirm:undefined}]) {
    const h = Object.assign(fixture(), change)
    await h.run()
    assert.ok(!h.calls.some(c => c.action === 'save'))
    assert.deepEqual(h.errors, [])
  }
})

test('remote, untrusted, trust lost before saving, and project destinations are refused', async () => {
  for (const change of [
    h => { h.api.env.remoteName = 'ssh' },
    h => { h.api.workspace.isTrusted = false },
    h => { h.beforeSave = () => { h.api.workspace.isTrusted = false } },
    h => { h.output = h.api.Uri.file('project/private.json') },
    h => { h.output.authority = 'remote' }
  ]) {
    const h = fixture()
    change(h)
    await h.run()
    if (!h.beforeSave && (!h.api.workspace.isTrusted || h.api.env.remoteName)) assert.equal(h.calls.length, 0)
    assert.ok(!h.calls.some(c => c.action === 'save'))
    assert.equal(h.errors.length, 1)
  }
})

test('sign-in retry and connection-only profiles need no Linux folders', async () => {
  const h = fixture()
  h.linux = false
  h.fail = true
  h.retry = () => { h.fail = false; h.retry = undefined; return 'Retry' }
  await h.run()
  assert.deepEqual(h.errors, ['Run multica login'])
  assert.match(h.detail, /Connection only/)
  assert.deepEqual(h.calls.at(-1).roots, [])
})
