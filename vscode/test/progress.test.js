'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {setTimeout: delay} = require('node:timers/promises')
const {scan} = require('../dist/scanner')
const {refresh} = require('../folder')

function setup(t) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-')))
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
  const messages = []
  const api = {
    workspace:{isTrusted:true}, env:{uiKind:1}, UIKind:{Desktop:1},
    ProgressLocation:{Notification:15},
    window:{
      showOpenDialog:async()=>[{scheme:'file',fsPath:dir}],
      showInformationMessage:async()=> 'Scan',
      withProgress:(_,run)=>run({report: v=>messages.push(v.message)},
        {onCancellationRequested:()=>({dispose(){}})})
    }
  }
  return {dir,api,messages}
}

test('small folder shows initial, elapsed, first and final count',async t=>{
  const {dir,api,messages} = setup(t)
  for(const n of ['a','b','c']) fs.writeFileSync(path.join(dir,n),'ab')
  const original=fs.promises.opendir
  t.mock.method(fs.promises,'opendir',async (...args)=>{
    await delay(1450)
    return original(...args)
  })
  const rows=await refresh(api,new AbortController().signal)
  assert.ok(rows.includes('Logical size · 6 bytes'))
  assert.ok(messages.includes('0 entries checked · 0s'))
  assert.ok(messages.includes('0 entries checked · 1s'))
  assert.ok(messages.some(m=>m.startsWith('1 entry checked')))
  assert.match(messages.at(-1),/^3 entries checked/)
})

test('UI ticks do not extend a blocked filesystem call or continue after timeout',async t=>{
  const {dir}=setup(t)
  t.mock.method(fs.promises,'opendir',()=>new Promise(()=>{}))
  const events=[]
  await assert.rejects(scan(dir,async()=>true,new AbortController().signal,1500,
    (n,s)=>events.push([n,s])),/idle/)
  await delay(800)
  assert.deepEqual(events,[[0,0],[0,1]])
})

test('EPERM is a folder error and the progress popup closes before the warning', {timeout:2000},async t=>{
  const {api}=setup(t)
  let warning
  api.window.showWarningMessage=m=>{warning=m;return new Promise(()=>{})}
  t.mock.method(fs.promises,'lstat', async()=>{throw Object.assign(new Error('private'),{code:'EPERM'})})
  await refresh(api,new AbortController().signal)
  assert.match(warning,/access denied/)
  assert.doesNotMatch(warning,/private/)
})
