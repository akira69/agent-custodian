'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {createSession} = require('../dist/scanSession')

test('pause and retry retain disjoint measurements without rewalking a quiet project', async t => {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-session-')))
  t.after(() => fs.rmSync(root, {recursive:true,force:true}))
  for (const [name, size] of [['project-a',10],['project-b',20]]) {
    fs.mkdirSync(path.join(root,name))
    fs.writeFileSync(path.join(root,name,'asset'),Buffer.alloc(size))
  }
  const session = createSession([root], 'default')
  const open = fs.promises.opendir
  let first, pausedOnce = false, quietCalls = 0
  t.mock.method(fs.promises,'opendir',async (folder,...args) => {
    if (folder !== root) {
      if (!first) first = folder
      else if (folder !== first && !pausedOnce) { pausedOnce = true; session.pause() }
      if (folder === first) quietCalls++
    }
    return open(folder,...args)
  })
  const signal = new AbortController().signal
  const paused = await session.resume(signal)
  assert.equal(paused.status,'paused')
  assert.ok([10,20].includes(paused.measuredBytes))
  const resumed = await session.resume(signal)
  assert.equal(resumed.measuredBytes,30)
  const project = resumed.units.find(unit => unit.path === path.basename(first))
  const other = resumed.units.find(unit => unit.id !== project.id && unit.path !== '.')
  for (let i = 0; i < 2; i++) {
    const retried = await session.retry([other.id],signal)
    assert.equal(retried.measuredBytes,30)
  }
  assert.equal(quietCalls,1)
  const replacement = createSession([root], 'changed')
  assert.equal((await replacement.retry([project.id],signal)).reused,0)
})

test('missing and unsafe roots preserve the direct files measured on another root', async t => {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-roots-')))
  t.after(() => fs.rmSync(base,{recursive:true,force:true}))
  const good = path.join(base,'good')
  const missing = path.join(base,'missing')
  const unsafe = path.join(base,'unsafe')
  fs.mkdirSync(good)
  fs.writeFileSync(path.join(good,'direct'),Buffer.alloc(17))
  fs.symlinkSync(good,unsafe,'junction')
  const session = createSession([good,missing,unsafe],'default')
  const signal = new AbortController().signal
  const review = await session.resume(signal)
  assert.equal(review.status,'partial')
  assert.equal(review.measuredBytes,17)
  assert.equal(review.measuredFiles,1)
  assert.deepEqual(review.gaps.map(gap=>gap.reason).sort(),['missing','redirected'])
  assert.equal(review.gaps.some(gap=>gap.path.includes(base)),false)
  fs.mkdirSync(missing)
  fs.writeFileSync(path.join(missing,'new'),'abc')
  const retry = await session.retry([review.gaps.find(gap=>gap.reason==='missing').unitId],signal)
  assert.equal(retry.measuredBytes,20)
})

test('the next attempt stops at the entry cap and leaves an advisory size warning', async t=>{
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-entry-cap-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  const {scan} = require('../dist/scanner')
  let reads = 0
  let length = 4
  const entry = {name:'.git'}
  t.mock.method(fs.promises,'opendir',async ()=>({
    read:async ()=>reads++ < length ? entry : null, close:async ()=>{}
  }))
  const signal = new AbortController().signal
  const tracker = () => ({attempted:0,retries:0,gaps:[],advisoryOnly:false})
  const small = tracker()
  await assert.rejects(scan(root,async()=>true,signal,undefined,undefined,undefined,false,3,small),
    {message:'too_large',entries:3})
  assert.equal(reads,4)
  reads = 0
  length = 1_000_000
  const exact = tracker()
  await scan(root,async()=>true,signal,undefined,undefined,undefined,false,1_000_000,exact)
  assert.equal(exact.attempted,1_000_000)
  reads = 0
  length = 1_000_001
  const session = createSession([root],'default')
  const review = await session.resume(signal)
  assert.equal(review.status,'partial')
  assert.equal(review.limited,true)
  assert.equal(review.attempted,1_000_000)
  assert.equal(reads,1_000_001)
  assert.equal(review.gaps.at(-1).reason,'too_large')
})

test('persistent root failure replaces its prior gap after each targeted retry',async t=>{
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-root-gap-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  t.mock.method(fs.promises,'opendir',async ()=>{
    throw Object.assign(new Error('synthetic denial'),{code:'EACCES'})
  })
  const session = createSession([root],'default')
  const signal = new AbortController().signal
  const first = await session.resume(signal)
  const id = first.gaps[0].unitId
  for (let i = 0; i < 2; i++) {
    const next = await session.retry([id],signal)
    assert.deepEqual(next.gaps,first.gaps)
    assert.equal(next.measuredBytes,0)
  }
})

test('targeted retry revalidates an unselected root before retaining its bytes',async t=>{
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-targeted-')))
  t.after(()=>fs.rmSync(base,{recursive:true,force:true}))
  const target = path.join(base,'target')
  const sibling = path.join(base,'second')
  const stable = path.join(base,'stable')
  for (const root of [target,sibling,stable]) {
    fs.mkdirSync(path.join(root,'project'),{recursive:true})
    fs.writeFileSync(path.join(root,'project','file'),'123')
  }
  const session = createSession([target,sibling,stable],'default')
  const signal = new AbortController().signal
  const initial = await session.resume(signal)
  assert.equal(initial.measuredBytes,9)
  const open = fs.promises.opendir
  t.mock.method(fs.promises,'opendir',async (folder,...args)=>{
    assert.notEqual(folder,path.join(stable,'project'))
    return open(folder,...args)
  })
  fs.renameSync(sibling,path.join(base,'retired'))
  fs.mkdirSync(sibling)
  const attempt = await session.retry([initial.units.find(unit=>unit.root===1 && unit.path==='project').id],signal)
  assert.equal(attempt.measuredBytes,6)
  assert.equal(attempt.status,'stale')
})

test('pause waits for the directory handle to close after an in-flight read',async t=>{
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-pause-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  const session = createSession([root],'default')
  let finishRead, readStarted, closed = false
  const entered = new Promise(resolve=>{readStarted=resolve})
  t.mock.method(fs.promises,'opendir',async ()=>({
    read:()=>new Promise(resolve=>{finishRead=resolve;readStarted()}),
    close:async()=>{closed=true}
  }))
  const result = session.resume(new AbortController().signal)
  await entered
  session.pause()
  setImmediate(()=>finishRead(null))
  assert.equal((await result).status,'paused')
  assert.equal(closed,true)
})

test('a repaired direct-file pass clears overflowing and duplicate gaps',async t=>{
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-gaps-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  fs.mkdirSync(path.join(root,'project'))
  for (let i=0;i<1001;i++) fs.writeFileSync(path.join(root,'denied'+i),'x')
  const lstat = fs.promises.lstat
  let denied = true
  t.mock.method(fs.promises,'lstat',async (file,...args)=>{
    if (denied && path.basename(file).startsWith('denied')) {
      throw Object.assign(new Error('synthetic denied'),{code:'EACCES'})
    }
    return lstat(file,...args)
  })
  const session = createSession([root],'default')
  const signal = new AbortController().signal
  const initial = await session.resume(signal)
  assert.equal(initial.gaps.length,1000)
  assert.equal(initial.gapOverflow,1)
  const project = initial.units.find(unit=>unit.path==='project')
  const retried = await session.retry([project.id],signal)
  assert.equal(retried.gapOverflow,1)
  assert.deepEqual(retried.gaps,initial.gaps)
  denied = false
  const repaired = await session.resume(signal)
  assert.equal(repaired.gapOverflow,0)
  assert.equal(repaired.gaps.length,0)
  assert.equal(repaired.measuredBytes,1001)
})

test('aggregate size overflow leaves prior exact observations and a gap',async t=>{
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-sum-')))
  t.after(()=>fs.rmSync(base,{recursive:true,force:true}))
  const first = path.join(base,'first')
  const next = path.join(base,'other')
  for (const folder of [first,next]) {
    fs.mkdirSync(folder)
    fs.writeFileSync(path.join(folder,'file'),'x')
  }
  const stat = fs.promises.lstat
  t.mock.method(fs.promises,'lstat',async (file,...args)=>{
    const info = await stat(file,...args)
    if (file === path.join(first,'file')) info.size = BigInt(Number.MAX_SAFE_INTEGER)
    return info
  })
  const session = createSession([first,next],'default')
  const result = await session.resume(new AbortController().signal)
  assert.equal(result.measuredBytes,Number.MAX_SAFE_INTEGER)
  assert.equal(result.status,'partial')
  assert.equal(result.gaps[0].reason,'overflow')
})
