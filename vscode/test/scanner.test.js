'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {scan} = require('../dist/scanner')

function tree(t) {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-')))
  t.after(() => fs.rmSync(base, {recursive:true,force:true}))
  const dir = path.join(base, 'Test Ω')
  fs.mkdirSync(dir)
  return dir
}

const yes = async () => true
const signal = new AbortController().signal

test('counts ordinary files, excludes links and .git, and groups by outermost match', async t => {
  const dir = tree(t)
  for (const [file,size] of [['node_modules/dist/b',11],['.cache/a',3],['.git/private',20],['d',5],['build/e',2]]) {
    const name = path.join(dir,file)
    fs.mkdirSync(path.dirname(name), {recursive:true})
    fs.writeFileSync(name,Buffer.alloc(size))
  }
  fs.symlinkSync(path.dirname(dir),path.join(dir,'cycle'),'junction')
  assert.deepEqual(await scan(dir,yes,signal),[4,4,2,11,2,3,5])
})

test('refuses linked ancestors, linked root, drive root, git metadata and relative paths before starting', async t => {
  const dir = tree(t)
  const link = dir+'-link'
  fs.mkdirSync(path.join(dir,'nested'))
  fs.symlinkSync(dir,link,'junction')
  for (const candidate of [link,path.join(link,'nested'),path.parse(dir).root,path.join(dir,'.git'),'relative']) {
    let prompted = false
    await assert.rejects(scan(candidate,async()=>{prompted=true;return true},signal))
    assert.equal(prompted,false)
  }
})

test('a folder replaced by a junction before traversal cannot be scanned', async t => {
  const dir = tree(t)
  await assert.rejects(scan(dir,async()=>{
    fs.renameSync(dir, dir+'-old')
    fs.symlinkSync(dir+'-old',dir,'junction')
    return true
  },signal),/changed/)
})

test('cancel, retry, and stop at the depth boundary', async t => {
  const dir = tree(t)
  fs.mkdirSync(path.join(dir,...Array(65).fill('x')),{recursive:true})
  const c = new AbortController()
  await assert.rejects(scan(dir,yes,c.signal,30000,n=>{if(n===1)c.abort()}),/cancelled/)
  assert.deepEqual(await scan(dir,yes,signal),[0,64,1,0,0,0,0])
})

test('refuses unsafe integer totals', async t => {
  const dir = tree(t)
  fs.writeFileSync(path.join(dir,'data'),'x')
  const original = fs.promises.lstat
  t.mock.method(fs.promises,'lstat',async (...args)=>{
    const stat = await original(...args)
    if (stat.isFile()) stat.size = 9007199254740992n
    return stat
  })
  await assert.rejects(scan(dir,yes,signal),/overflow/)
})

test('denied children are listed locally and block cleanup without losing readable siblings', async t => {
  const root = tree(t)
  const {Inventory} = require('../dist/inventory')
  const index = new Inventory(root)
  const cache = path.join(root,'.cache')
  for (const name of ['open','resolve','stat']) {
    const target = path.join(cache,name)
    fs.mkdirSync(target,{recursive:true})
    const op = {open:'opendir',resolve:'realpath',stat:'lstat'}[name]
    const original = fs.promises[op]
    t.mock.method(fs.promises,op,async (file,...args)=>{
      if (file === target) throw Object.assign(Error(),{code:name==='open'?'EACCES':'EPERM'})
      return original(file,...args)
    })
  }
  fs.writeFileSync(path.join(cache,'ok'),'abc')
  const values = await scan(root,yes,signal,30000,undefined,index)
  assert.deepEqual(values,[1,1,3,0,0,3,0])
  const report = require('../explorer').reportTree(index,values,'')[0]
  const denied = report.children().find(row=>row.label==='Access denied')
  assert.deepEqual(denied.children().map(row=>row.label).sort(),
    ['open','resolve','stat'].map(name=>path.join('.cache',name)))
  const plan = require('../plan').buildPlan(index,values,Date.now()+30*86400000)
  assert.equal(plan.groups[2].findings[0].selectable,false)
  await assert.rejects(scan(root,yes,signal,30000,undefined,new Inventory(root),true),{code:/^E(ACCES|PERM)$/})
  await assert.rejects(scan(path.join(cache,'open'),yes,signal),{code:'EACCES'})
})

test('a denied directory read closes the handle and other I/O errors still stop the scan', async t => {
  const root = tree(t)
  const target = path.join(root,'blocked')
  fs.mkdirSync(target)
  fs.writeFileSync(path.join(root,'ok'),'x')
  const original = fs.promises.opendir
  let code = 'EACCES', closed = 0
  t.mock.method(fs.promises,'opendir',async (file,...args)=>file === target ? {
    async read() { throw Object.assign(Error(),{code}) },
    async close() { closed++ }
  } : original(file,...args))
  assert.deepEqual(await scan(root,yes,signal),[1,1,1,0,0,0,1])
  code = 'EIO'
  await assert.rejects(scan(root,yes,signal),{code})
  assert.equal(closed,2)
})

test('stops at the scan limit, includes skipped entries and never publishes a truncated inventory', async t => {
  const dir = tree(t)
  for (const name of ['.git','a','b']) fs.writeFileSync(path.join(dir,name),'x')
  const {Inventory} = require('../dist/inventory')
  const inventory = new Inventory(dir)
  await assert.rejects(scan(dir,yes,signal,30000,undefined,inventory,false,2),
    e=>e.message==='too_large' && e.entries===2 && e.limit===2)
  assert.ok(!inventory.scannedAt)
  assert.equal((await scan(dir,yes,signal,30000,undefined,undefined,false,3))[0],2)
})

test('distinguishes timestamp churn from an unsafe directory identity', t => {
  const {changeKind} = require('../dist/scanner')
  const dir = fs.lstatSync(tree(t),{bigint:true})
  const altered = patch => Object.assign(Object.create(Object.getPrototypeOf(dir)),dir,patch)
  assert.equal(changeKind(dir,dir,true),'stable')
  assert.equal(changeKind(dir,altered({mtimeNs:dir.mtimeNs+1n}),true),'metadata')
  assert.equal(changeKind(dir,altered({ino:0n}),true),'unsafe')
  assert.equal(changeKind(dir,dir,false),'unsafe')
})

for (const variant of ['once','busy','strict','missing','missing-directory','denied','cancel','substituted']) {
  test('directory measurement with ' + variant, async t => {
    const dir = tree(t)
    const child = path.join(dir,'build')
    const quiet = path.join(dir,'quiet')
    const nested = path.join(child,'nested')
    fs.mkdirSync(child)
    fs.mkdirSync(quiet)
    if (variant==='missing-directory') fs.mkdirSync(nested)
    fs.writeFileSync(path.join(quiet,'stable'),Buffer.alloc(10))
    fs.writeFileSync(path.join(child,'old'),Buffer.alloc(5))
    const {Inventory} = require('../dist/inventory')
    const index = new Inventory(dir,undefined,{depth:64,minimum:0,staleDays:14,exclusions:['.hold']})
    const review = {attempted:0,retries:0,gaps:[],advisoryOnly:false}
    const controller = new AbortController()
    const open = fs.promises.opendir
    const stat = fs.promises.lstat
    let childVisits=0, quietVisits=0
    t.mock.method(fs.promises,'lstat',async (file,...args)=>{
      if (file===child && variant==='denied') throw Object.assign(Error(),{code:'EPERM'})
      if (file===path.join(child,'old') && variant==='missing' && childVisits===1) fs.unlinkSync(file)
      if (file===child && variant==='substituted' && review.advisoryOnly && !fs.lstatSync(child).isSymbolicLink()) {
        const moved = child+'-old'
        fs.renameSync(child,moved)
        fs.symlinkSync(quiet,child,'junction')
      }
      return stat(file,...args)
    })
    t.mock.method(fs.promises,'opendir',async (file,...args)=>{
      if (file===quiet) quietVisits++
      if (file===nested && variant==='missing-directory') fs.rmdirSync(nested)
      const handle = await open(file,...args)
      if (file!==child) return handle
      childVisits++
      const read = handle.read.bind(handle)
      handle.read = async ()=>{
        const result = await read()
        if (!result && (variant==='busy' || childVisits===1) && variant!=='missing' && variant!=='missing-directory') {
          fs.writeFileSync(path.join(child,'.hold'),variant)
          fs.utimesSync(child,new Date(),new Date(Date.now()+childVisits*2000))
          if (variant==='cancel') queueMicrotask(()=>controller.abort())
        }
        return result
      }
      return handle
    })
    const result = scan(dir,yes,controller.signal,30000,undefined,index,
      variant==='strict',1_000_000,review)
    if (variant==='strict' || variant==='cancel' || variant==='substituted') {
      await assert.rejects(result,variant==='cancel'?/cancelled/:/changed/)
      assert.equal(index.scannedAt,undefined)
      if (variant==='strict') assert.equal(review.retries,0)
      if (variant==='substituted') assert.equal(childVisits,1)
      return
    }
    const values = await result
    assert.equal(index.scannedAt,undefined)
    assert.equal(review.advisoryOnly,true)
    assert.equal(quietVisits,1)
    assert.equal(values.slice(3).reduce((a,b)=>a+b),variant==='once'||variant==='missing-directory'?15:10)
    assert.equal(review.retries,variant==='denied'?0:variant==='busy'?2:1)
    assert.equal(review.gaps.length,variant==='busy'||variant==='denied'?1:0)
    if (variant==='once') assert.equal(review.protected,true)
  })
}

test('late permission loss rolls back the child, retaining its quiet sibling', async t => {
  const root = tree(t)
  const child = path.join(root,'child')
  fs.mkdirSync(child)
  fs.writeFileSync(path.join(root,'quiet'),'quiet')
  fs.writeFileSync(path.join(child,'wip'),'wip')
  const realpath = fs.promises.realpath
  let checks = 0
  t.mock.method(fs.promises,'realpath',async (file,...args)=>{
    if (file===child && ++checks>=3) throw Object.assign(Error(),{code:'EPERM'})
    return realpath(file,...args)
  })
  const review = {attempted:0,retries:0,gaps:[],advisoryOnly:false}
  const values = await scan(root,yes,signal,undefined,undefined,undefined,false,1_000_000,review)
  assert.deepEqual(values,[1,0,0,0,0,0,5])
  assert.deepEqual(review.gaps,[{path:'child',reason:'denied',attempts:1}])
})

for (const mode of ['recovered','cap','limit']) {
  test('parent retry rolls back nested gaps and respects '+mode, async t => {
    const root = tree(t)
    const child = path.join(root,'nested')
    fs.mkdirSync(child)
    fs.writeFileSync(path.join(child,'file'),'abc')
    let childDenied = true
    const realpath = fs.promises.realpath
    t.mock.method(fs.promises,'realpath',async (file,...args)=>{
      if (file===child && childDenied) throw Object.assign(Error(),{code:'EACCES'})
      return realpath(file,...args)
    })
    const read = fs.Dir.prototype.read
    t.mock.method(fs.Dir.prototype,'read',async function(...args) {
      const item = await read.apply(this,args)
      if (!item && this.path===root && childDenied) {
        childDenied = false
        fs.utimesSync(root,new Date(),new Date(Date.now()+2000))
      }
      return item
    })
    const review = {attempted:0,retries:mode==='cap'?64:0,gaps:[],advisoryOnly:false,
      gapPathBytes:4194303,gapOverflow:7}
    const result = scan(root,yes,signal,undefined,undefined,undefined,false,mode==='limit'?1:1_000_000,review)
    if (mode==='limit') {
      await assert.rejects(result,{message:'too_large',entries:1})
      assert.equal(review.retries,0)
      return
    }
    const values = await result
    assert.equal(review.reasonCounts.denied,1)
    if (mode==='cap') {
      assert.equal(review.retries,64)
      assert.equal(values[0],0)
      assert.deepEqual(review.gaps,[{path:'.',reason:'metadata',attempts:1}])
    } else {
      assert.equal(review.retries,1)
      assert.equal(values[0],1)
      assert.deepEqual(review.gaps,[])
    }
    assert.equal(review.gapOverflow,7)
  })
}
