'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {setTimeout: delay} = require('node:timers/promises')
const {scan} = require('../dist/scanner')
const {refresh, progressMessage} = require('../folder')

function setup(t) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-')))
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
  const messages = []
  const api = {
    workspace:{isTrusted:true}, env:{uiKind:1}, UIKind:{Desktop:1},
    ProgressLocation:{Notification:15},
    window:{
      showOpenDialog:async()=>[{scheme:'file',fsPath:dir}],
      showInformationMessage:assert.fail,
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
  assert.ok(messages.includes('0 entries · 0/s · 0 B · 0s'))
  assert.ok(messages.includes('0 entries · 0/s · 0 B · 1s'))
  assert.ok(messages.some(m=>m.startsWith('1 entry · ')))
  assert.match(messages.at(-1),/^3 entries · .+[/]s · 6 B · [0-9]+s$/)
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

test('progress shows the average rate, binary size and elapsed time beyond five minutes',()=>{
  assert.equal(progressMessage(620,310,2,2**30),'620 entries · 2/s · 1 GiB · 310s')
  assert.equal(progressMessage(1,600,1/600,1024),'1 entry · <0.1/s · 1 KiB · 600s')
})

test('skips and folders count toward rate but only measured files contribute bytes',async t=>{
  const {dir}=setup(t)
  fs.mkdirSync(path.join(dir,'build'))
  fs.writeFileSync(path.join(dir,'build','asset'),Buffer.alloc(1024))
  fs.writeFileSync(path.join(dir,'other'),Buffer.alloc(256))
  fs.mkdirSync(path.join(dir,'.git'))
  fs.writeFileSync(path.join(dir,'.git','hidden'),Buffer.alloc(99))
  const events=[]
  const rows=await scan(dir,async()=>true,new AbortController().signal,undefined,
    (n,s,rate,bytes)=>events.push({n,s,rate,bytes}))
  assert.deepEqual(rows,[2,1,1,0,1024,0,256])
  assert.deepEqual(events[0],{n:0,s:0,rate:0,bytes:0})
  const last=events.at(-1)
  assert.equal(last.n,4)
  assert.equal(last.bytes,1280)
  assert.ok(Number.isFinite(last.rate) && last.rate>0)
})

test('the notification Cancel button still aborts an in-flight scan',async t=>{
  const {api}=setup(t)
  let cancel
  let disposed=false
  api.window.withProgress=(opts,run)=>{
    assert.equal(opts.cancellable,true)
    return run({report(){}},{onCancellationRequested(fn){
      cancel=fn
      return {dispose(){disposed=true}}
    }})
  }
  t.mock.method(fs.promises,'opendir',()=>{
    cancel()
    return new Promise(()=>{})
  })
  assert.equal(await refresh(api,new AbortController().signal),undefined)
  assert.equal(disposed,true)
})

for (const partial of [false,true]) {
  test('batch diagnostics retain completed entries on ' + (partial ? 'scan' : 'open') + ' failure', async t=>{
    const {dir,api}=setup(t)
    const first=path.join(dir,'a'), second=path.join(dir,'second')
    fs.mkdirSync(first)
    fs.writeFileSync(path.join(first,'file'),'a')
    if (partial) {
      fs.mkdirSync(second)
      fs.writeFileSync(path.join(second,'file'),'b')
      const read=fs.Dir.prototype.read
      let calls=0
      t.mock.method(fs.Dir.prototype,'read',function(...args) {
        if (this.path===second && ++calls===2) throw new Error('synthetic')
        return read.apply(this,args)
      })
    }
    api.window.showOpenDialog=async()=>[first,second].map(fsPath=>({scheme:'file',fsPath}))
    let text
    api.window.showWarningMessage=async()=>'Copy Diagnostics'
    api.env.clipboard={writeText:value=>{text=value}}
    api.window.showInformationMessage=()=>{}
    await refresh(api,new AbortController().signal,'folder',assert.fail)
    assert.match(text,partial ? /^Entries 2$/m : /^Entries 1$/m)
    assert.match(text,partial ? /^Stage scanning$/m : /^Stage opening$/m)
  })
}

test('a recovered Scan Folder report uses measured totals and publishes no action inventory', async t=>{
  const {dir,api} = setup(t)
  const child=path.join(dir,'build')
  fs.mkdirSync(child)
  fs.writeFileSync(path.join(child,'old'),'12345')
  fs.writeFileSync(path.join(dir,'quiet'),'1234567890')
  api.window.showWarningMessage=assert.fail
  let added=false
  const read=fs.Dir.prototype.read
  t.mock.method(fs.Dir.prototype,'read',async function(...args) {
    const item=await read.apply(this,args)
    if (!item && this.path===child && !added) {
      added=true
      fs.writeFileSync(path.join(child,'new'),'123')
      fs.utimesSync(child,new Date(),new Date(Date.now()+2000))
    }
    return item
  })
  const rows=await refresh(api,new AbortController().signal,'folder',assert.fail)
  assert.match(rows[0],/Review only/)
  assert.ok(rows.includes('Logical size · 18 bytes'))
  assert.ok(rows.includes('1 retry started'))
})

test('unsafe folder is isolated from a quiet selected peer and publishes no inventory', async t => {
  const {dir,api} = setup(t)
  const one=path.join(dir,'one'), two=path.join(dir,'two')
  fs.mkdirSync(one)
  fs.mkdirSync(two)
  fs.writeFileSync(path.join(two,'quiet'),'12345')
  api.window.showOpenDialog=async()=>[one,two].map(fsPath=>({scheme:'file',fsPath}))
  api.window.showWarningMessage=()=>{}
  const stat=fs.promises.lstat
  let seen=0
  t.mock.method(fs.promises,'lstat',async (file,...args)=>{
    const value=await stat(file,...args)
    if (file===one && ++seen===2) value.ino+=1n
    return value
  })
  const rows=await refresh(api,new AbortController().signal,'folder',assert.fail)
  assert.match(rows[0],/Review only/)
  assert.ok(rows.some(row=>/identity could not be verified/i.test(row)))
  assert.ok(rows.includes('Logical size · 5 bytes'))
})
