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

test('refuses linked ancestors, linked root, drive root, git metadata and relative paths before confirmation', async t => {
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

test('a folder replaced by a junction during confirmation cannot be scanned', async t => {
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
