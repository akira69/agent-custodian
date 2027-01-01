'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const extension = path.resolve(process.env.CUSTODIAN_EXTENSION || path.join(__dirname,'..'))
const {scan} = require(path.join(extension,'dist','scanner'))
const {Inventory} = require(path.join(extension,'dist','inventory'))

function fixture(t) {
  // Match fs.promises.realpath in the scanner, including Windows short-name expansion.
  const scratch = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-live-')))
  t.after(()=>fs.rmSync(scratch,{recursive:true,force:true}))
  const root = path.join(scratch,'Selected')
  const child = path.join(root,'Build')
  fs.mkdirSync(child,{recursive:true})
  const old = path.join(child,'MixedCase-'+ 'x'.repeat(196)+'.bin')
  fs.writeFileSync(old,'abc')
  return {scratch,root,child,old}
}

async function measurement(root) {
  const index = new Inventory(root)
  const review = {attempted:0,retries:0,gaps:[],advisoryOnly:false}
  const result = scan(root,async()=>true,new AbortController().signal,undefined,undefined,
    index,false,1_000_000,review)
  return {index,review,result}
}

for (const operation of ['create','rename','delete','deny']) {
  test('live ' + operation + ' preserves quiet rescan totals', async t => {
    const {root,child,old} = fixture(t)
    const control = await measurement(root)
    const totals = await control.result.catch(error => {
      assert.fail('Quiet control failed with ' + error.message + ' (' + error.detail + ')')
    })
    assert.equal(totals[0],1)
    assert.ok(control.index.scannedAt)
    const read = fs.Dir.prototype.read
    let changed = false
    t.mock.method(fs.Dir.prototype,'read',async function(...args) {
      const item = await read.apply(this,args)
      if (!item && this.path===child && !changed) {
        changed = true
        if (operation==='deny') throw Object.assign(Error(),{code:'EPERM'})
        if (operation==='create') fs.writeFileSync(path.join(child,'Added.log'),'12345')
        if (operation==='rename') fs.renameSync(old,path.join(child,'mixedcase-renamed.bin'))
        if (operation==='delete') fs.unlinkSync(old)
        // Filesystem timestamp precision varies. Advance the metadata by a known amount.
        fs.utimesSync(child,new Date(),new Date(Date.now()+2000))
      }
      return item
    })
    const live = await measurement(root)
    const expected = {create:2,rename:1,delete:0,deny:0}[operation]
    const values = await live.result
    assert.equal(values[0],expected)
    assert.equal(live.review.retries,operation==='deny'?0:1)
    assert.equal(live.review.advisoryOnly,true)
    assert.equal(live.index.scannedAt,undefined)
    if (operation==='deny') assert.deepEqual(live.review.gaps,[{path:'Build',reason:'denied',attempts:1}])
    const quiet = await measurement(root)
    assert.equal((await quiet.result)[0],operation==='deny'?1:expected)
    assert.equal(quiet.review.advisoryOnly,false)
    assert.ok(quiet.index.scannedAt)
  })
}

test('ENOENT between enumeration and stat retries the containing directory', async t => {
  const {root,old} = fixture(t)
  const lstat = fs.promises.lstat
  let disappeared = false
  t.mock.method(fs.promises,'lstat',async (file,...args) => {
    if (file===old && !disappeared) {
      disappeared = true
      fs.unlinkSync(file)
    }
    return lstat(file,...args)
  })
  const live = await measurement(root)
  assert.equal((await live.result)[0],0)
  assert.equal(disappeared,true)
  assert.equal(live.review.retries,1)
  assert.equal(live.review.reasonCounts.missing,1)
  assert.equal(live.index.scannedAt,undefined)
})

test('native Windows case variations preserve the selected identity',
  {skip: process.platform !== 'win32'}, async t => {
    const {scratch} = fixture(t)
    const quiet = await measurement(path.join(scratch,'sELECTED'))
    assert.equal((await quiet.result)[0],1)
    assert.ok(quiet.index.scannedAt)
  })

for (const target of ['child','ancestor']) {
  test('real junction replacing the '+target+' aborts a retry before reading the target', async t => {
    const {scratch,root,child} = fixture(t)
    const external = path.join(scratch,'external')
    fs.mkdirSync(path.join(external,'Build'),{recursive:true})
    fs.writeFileSync(path.join(external,'secret.bin'),'outside')
    let externalReads = 0, changed = false, substituted = false
    const read = fs.Dir.prototype.read
    const open = fs.promises.opendir
    const lstat = fs.promises.lstat
    t.mock.method(fs.Dir.prototype,'read',async function(...args) {
      const item = await read.apply(this,args)
      if (!item && this.path===child && !changed) {
        changed = true
        fs.writeFileSync(path.join(child,'live.log'),'write')
        fs.utimesSync(child,new Date(),new Date(Date.now()+2000))
      }
      return item
    })
    t.mock.method(fs.promises,'opendir',async (name,...args) => {
      const canonical = await fs.promises.realpath(name)
      if (canonical===external || canonical.startsWith(external+path.sep)) externalReads++
      return open(name,...args)
    })
    const selected = target==='child'?child:root
    const live = await measurement(root)
    t.mock.method(fs.promises,'lstat',async (name,...args) => {
      if (!substituted && live.review.advisoryOnly && name===selected) {
        substituted = true
        fs.renameSync(selected,selected+'-old')
        fs.symlinkSync(external,selected,'junction')
      }
      return lstat(name,...args)
    })
    await assert.rejects(live.result,{message:'changed',detail:'redirected'})
    assert.equal(substituted,true)
    assert.equal(live.index.scannedAt,undefined)
    assert.equal(externalReads,0)
  })
}
