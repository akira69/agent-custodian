'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const path=require('node:path')
const fs=require('node:fs')
const os=require('node:os')
const {Inventory}=require('../dist/inventory')
const {scan}=require('../dist/scanner')
const {artifactRows,artifactTables}=require('../artifacts')
const day=86400000

test('Other accounts for work, Superpowers conventions and generated output exactly once',async t=>{
  const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'ac-artifacts-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  for(const [file,n] of Object.entries({
    'Docs/Superpowers/Plans/2026-01-01-feature.md':1,'docs/superpowers/specs/a-design.MD':2,
    '.worktrees/topic/coverage/report.html':3,'.codex/sessions/a.jsonl':4,
    'coverage/lcov.info':5,'docs/proposal.md':6,'backup.zip':7,'weights.gguf':8,'misc.unknown':9,
    'node_modules/sub/file.js.map':99,'build/cache.pyc':55,'.cache/out':12
  })){
    const name=path.join(root,file)
    fs.mkdirSync(path.dirname(name),{recursive:true})
    fs.writeFileSync(name,Buffer.alloc(n))
    fs.utimesSync(name,new Date(),new Date(Date.now()-100*day))
  }
  const index=new Inventory(root)
  const values=await scan(root,async()=>true,new AbortController().signal,30000,undefined,index)
  const {kinds,ages,olderGenerated}=artifactTables(index)
  assert.deepEqual(Object.fromEntries(kinds),{'Superpowers plans':1,'Superpowers specs':2,'Possible worktrees':3,'Agent data':4,
    'Likely generated':5,'Source and documents':6,'Archives and backups':7,'Models and data':8,'Unclassified':9})
  assert.deepEqual(ages,[['90–364 days',45]])
  assert.equal(values[6],45)
  assert.deepEqual(olderGenerated,{count:1,bytes:5,days:14})
  const [review]=artifactRows(index)
  const [file]=review.children()
  assert.match(file.label,/lcov.info/)
  assert.match(file.tooltip,/coverage/i)
  assert.equal(file.dir.name,'coverage')
  assert.equal(file.command,undefined)
})

test('age uses the scan clock, handles unknown dates and bounds ranked samples',()=>{
  const index=new Inventory('sample')
  const root=index.enter(index.folder,{dev:1n,ino:1n,mtimeMs:0n},3)
  const times=[0,29,30,89,90,364,365,-1,NaN]
  times.forEach((d,i)=>index.file(root,i+'.txt',1,{mtimeMs:index.measuredAt-d*day,nlink:1n}))
  assert.deepEqual(Object.fromEntries(artifactTables(index).ages),{
    'Under 30 days':2,'30–89 days':2,'90–364 days':2,'365+ days':1,'Future date':1,'Unknown date':1})
  for(let n=1;n<=200;n++) index.file(root,n+'.pyc',n,{mtimeMs:index.measuredAt-14*day,nlink:1n})
  const rows=artifactRows(index)[0].children()
  assert.equal(rows.length,20)
  assert.equal(rows[0].label,'200.pyc')
  assert.equal(artifactTables(index).olderGenerated.count,200)
})

test('even old files in session storage or backups stay out of the generated review',()=>{
  for(const [folder,kind] of [['.codex/sessions','Agent data'],['project/backups','Archives and backups'],['worktrees/example','Possible worktrees']]){
    const index=new Inventory(path.join(folder,'coverage'))
    const root=index.enter(index.folder,{dev:1n,ino:1n,mtimeMs:0n},3)
    index.file(root,'output.pyc',10,{mtimeMs:index.measuredAt-100*day,nlink:1n})
    assert.deepEqual(artifactTables(index).kinds,[[kind,10]])
    assert.equal(artifactTables(index).olderGenerated.count,0)
  }
})

for (const [ancestor,kind] of [
  ['project.worktrees','Possible worktrees'],['workspaces','Possible worktrees'],
  ['db-backups','Archives and backups'],['local_artifacts','Local artifacts']
]) test('starting below '+ancestor+' preserves protection and purpose',()=>{
  const index=new Inventory(path.join(ancestor,'topic','coverage'))
  const stat={dev:1n,ino:1n,mtimeMs:1n,nlink:1n}
  const root=index.enter(index.folder,stat,3)
  index.file(root,'x.pyc',1,stat)
  const dir=index.enter('dist',stat,1,root)
  index.file(dir,'x',1,stat)
  index.finish(dir)
  index.finish(root)
  const plan=require('../plan').buildPlan(index,[2,1,0,0,1,0,1])
  assert.equal(plan.groups[1].findings[0].selectable,false)
  assert.deepEqual(artifactTables(index).kinds,[[kind,1]])
  assert.equal(index.olderGenerated.count,0)
})

for (const file of ['snapshot.gz','saved.sqlite3','model.gguf','private.pfx'])
  test(file+' stays protected inside build output',()=>{
    const index=new Inventory('project')
    const stat={dev:1n,ino:1n,mtimeMs:1n,nlink:1n}
    const root=index.enter(index.folder,stat,3)
    const dir=index.enter('build',stat,1,root)
    index.file(dir,file,1,stat)
    assert.equal(dir.containsProtected,true)
  })
