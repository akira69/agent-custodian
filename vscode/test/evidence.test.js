'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs/promises')
const os=require('node:os')
const path=require('node:path')
const {Inventory}=require('../dist/inventory')
const {scan}=require('../dist/scanner')
const {analyze,describe}=require('../evidence')

async function fixture(t,files) {
  const root=await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'ac-doc-')))
  t.after(()=>fs.rm(root,{recursive:true,force:true}))
  for(const [name,text] of Object.entries(files)){
    const f=path.join(root,name)
    await fs.mkdir(path.dirname(f),{recursive:true})
    await fs.writeFile(f,text)
  }
  const index=new Inventory(root)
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
