'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs/promises')
const os=require('node:os')
const path=require('node:path')
const {Inventory}=require('../dist/inventory')
const {scan}=require('../dist/scanner')
const {analyze,describe}=require('../evidence')

async function fixture(t,files,options) {
  const root=await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'ac-doc-')))
  t.after(()=>fs.rm(root,{recursive:true,force:true}))
  for(const [name,text] of Object.entries(files)){
    const f=path.join(root,name)
    await fs.mkdir(path.dirname(f),{recursive:true})
    await fs.writeFile(f,text)
  }
  const index=new Inventory(root,undefined,options)
  await scan(root,async()=>true,new AbortController().signal,30000,undefined,index)
  return index
}
const check=index=>analyze(index,()=>true,()=>{})
test('exact local paths link worktrees and artifact batches. Markdown instructions and fenced checkboxes stay inert',async t=>{
  const index=await fixture(t,{
    'docs/superpowers/plans/2026-12-01-launch.md':'- [X] Save `local_artifacts/batch/report.json`\n~~~\n- [ ] example\n~~~\nprivate-content',
    'docs/superpowers/plans/test.md':'- [ ] Finish .worktrees\\feature\\src',
    'docs/superpowers/specs/keep.md':'[retain](local_artifacts/evidence/ledger.txt)',
    'local_artifacts/batch/report.json':'1','local_artifacts/evidence/ledger.txt':'2',
    '.worktrees/feature/src/index.js':'3','.worktrees/launch/notes':'4','.worktrees/other/notes':'5'
  })
  const result=await check(index)
  assert.equal(result.readCount,3)
  const show=name=>describe(result,[...index.worktrees,...index.artifacts[0].children].find(d=>d.name===name))
  assert.match(show('feature').label,/Keep.*open/)
  assert.match(show('launch').label,/name only/)
  assert.match(show('other').label,/Unknown/)
  assert.match(show('batch').rows[0].description,/0 open, 1 checked/)
  assert.match(show('evidence').label,/Keep.*spec/)
  assert.ok(!JSON.stringify(show('batch').rows.map(r=>r.label)).includes('private-content'))
  assert.equal(index.artifacts[0].protected,true)
})
test('paths are project-scoped. Parent traversal and absolute paths give no direct link',async t=>{
  const index=await fixture(t,{
    'a/docs/superpowers/plans/first.md':'- [ ] ../b/local_artifacts/test\n- [ ] /local_artifacts/test\n- [ ] local_artifacts/test123',
    'b/docs/superpowers/plans/second.md':'- [x] local_artifacts/test',
    'a/local_artifacts/test/a':'a','b/local_artifacts/test/b':'b'
  })
  const result=await check(index)
  for(const d of index.artifacts) {
    const child=d.children[0]
    child.newest=Date.now()+60000
    assert.match(describe(result,child).label,d.parent.name==='a'?/Unknown/:/changed after plan/)
  }
})
test('a filtered open plan suppresses completion and leftover suggestions',async t=>{
  for(const minimum of [100,0]){
    const index=await fixture(t,{
      'local_artifacts/trace.log':'x'.repeat(120),
      'docs/superpowers/plans/open.md':'- [ ] local_artifacts/trace.log',
      'docs/superpowers/plans/done.md':'- [x] local_artifacts/trace.log\n'+'x'.repeat(120)
    },{minimum,depth:64,staleDays:0,exclusions:minimum?[]:['open.md']})
    index.evidence=await check(index)
    assert.equal(index.evidence.readCount,1)
    assert.equal(index.evidence.skipped,1)
    assert.equal(index.evidence.finished.size,0)
    assert.deepEqual(require('../evidence').leftovers(index),[])
  }
})

test('oversized and changed docs are skipped, cancellation does not publish partial results',async t=>{
  const index=await fixture(t,{'docs/superpowers/plans/big.md':'x'.repeat(262145),
    'docs/superpowers/plans/change.md':'before','local_artifacts/folder/data':'a'})
  await fs.writeFile(path.join(index.folder,'docs/superpowers/plans/change.md'),'after')
  const result=await check(index)
  assert.equal(result.skipped,2)
  assert.equal(result.readCount,0)
  assert.match(describe(result,index.artifacts[0]).label,/Unknown.*partial/)
  assert.equal(await analyze(index,()=>false,()=>{}),undefined)
})

test('cancellation while the last document opens discards the result',async t=>{
  const index=await fixture(t,{'docs/superpowers/plans/change.md':'- [ ] unfinished'})
  let active=true
  const open=fs.open
  t.mock.method(fs,'open',async(...args)=>{
    const handle=await open(...args)
    active=false
    return handle
  })
  assert.equal(await analyze(index,()=>active,()=>{}),undefined)
})

test('numbered open tasks override checked bullet steps and fenced examples',async t=>{
  const index=await fixture(t,{'docs/superpowers/plans/mixed.md':'- [x] Check .worktrees/demo/code\n1. [ ] finish\n2) [ ] validate\n~~~\n- [x] sample\n~~~',
    '.worktrees/demo/code':'retain'})
  const result=describe(await check(index),index.worktrees[0])
  assert.match(result.label,/Keep/)
  assert.match(result.rows[0].description,/2 open, 1 checked/)
})

test('finished plans shortlist exact paths only, with no open, newer, protected or partial evidence',async t=>{
  const index=await fixture(t,{
    'docs/superpowers/plans/release.md':'- [x] .worktrees/merged local_artifacts/batch local_artifacts/out.log local_artifacts/checkpoints local_artifacts/new local_artifacts/shared local_artifacts/spec',
    'docs/superpowers/plans/pending.md':'- [ ] local_artifacts/shared',
    'docs/superpowers/plans/empty.md':'local_artifacts/unknown',
    'docs/superpowers/specs/retain.md':'local_artifacts/spec',
    '.worktrees/merged/src':'a','.worktrees/release/src':'b',
    'local_artifacts/batch/a':'c','local_artifacts/out.log':'d','local_artifacts/unrelated.log':'e',
    'local_artifacts/checkpoints/a':'f','local_artifacts/new/a':'g','local_artifacts/shared/a':'h',
    'local_artifacts/spec/a':'i','local_artifacts/unknown/a':'j'
  })
  for (const item of [...index.worktrees,...index.artifacts[0].children,...index.artifactFiles])
    item.newest=item.name==='new'?Date.now()+60000:1
  index.evidence=await check(index)
  assert.deepEqual([...index.evidence.finished].map(d=>d.name).sort(),['batch','merged','out.log'])
  const rows=require('../explorer').reportTree(index,[0,0,0,0,0,0,0],'')
  const section=rows.find(r=>r.label==='Cleanup').children().find(r=>r.label==='Finished plans')
  assert.equal(section.description,'3 to check')
  assert.deepEqual(section.children().filter(r=>r.command).map(r=>r.command.arguments),[['finished'],['finished']])
  index.omittedDocuments++
  assert.equal((await check(index)).finished.size,0)
})

test('old output uses every file, skips mixed folders, holds, recent changes and unfinished references',async t=>{
  const index=await fixture(t,{
    'local_artifacts/run-7/worker.log':'a','local_artifacts/run-7/screenshot-2.png':'b',
    'local_artifacts/mixed/render.log':'c','local_artifacts/mixed/client.md':'d',
    'local_artifacts/saved/photo.png':'e','local_artifacts/fresh.log':'f',
    'local_artifacts/held/.keep':'g','local_artifacts/held/log.log':'h',
    'local_artifacts/test-results.xml':'i','local_artifacts/tasks/job.log':'j',
    'docs/superpowers/plans/task.md':'- [ ] local_artifacts/tasks/job.log'
  })
  const {leftovers}=require('../evidence')
  assert.equal(leftovers(index).length,0)
  index.scannedAt+=31*86400000
  index.artifactFiles.find(f=>f.name==='fresh.log').newest=index.scannedAt
  assert.deepEqual(leftovers(index).map(d=>d.name).sort(),['run-7','tasks','test-results.xml'])
  index.evidence=await check(index)
  assert.deepEqual(leftovers(index).map(d=>d.name).sort(),['run-7','test-results.xml'])
  const rows=require('../explorer').reportTree(index,[0,0,0,0,0,0,0],'')
  const review=rows.find(r=>r.label==='Cleanup').children().find(r=>r.label==='Likely generated leftovers')
  assert.match(review.description,/2 items.*3 B/)
  assert.deepEqual(review.children().find(r=>r.command).command.arguments,['leftovers'])
})

test('case aliases for open references block both lists',async t=>{
  const index=await fixture(t,{
    'docs/superpowers/plans/done.md':'- [x] local_artifacts/trace.log .worktrees/job',
    'docs/superpowers/plans/open.md':'- [ ] LOCAL_ARTIFACTS/TRACE.LOG .WORKTREES/JOB local_ARTIFACTS/OLD.LOG',
    '.worktrees/job/a':'1','local_artifacts/trace.log':'2','local_artifacts/old.log':'3'
  })
  index.scannedAt+=31*86400000
  for(const item of [...index.worktrees,...index.artifactFiles]) item.newest=1
  index.evidence=await check(index)
  assert.equal(index.evidence.finished.size,0)
  assert.deepEqual(require('../evidence').leftovers(index),[])
  for(const item of [...index.worktrees,...index.artifactFiles]) assert.match(describe(index.evidence,item).label,/Keep/)
})
