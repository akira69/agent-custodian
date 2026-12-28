'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const os=require('node:os')
const {execFileSync}=require('node:child_process')
const {Inventory}=require('../dist/inventory')
const {scan}=require('../dist/scanner')
const {cleanup,inspect,candidates}=require('../gitCleanup')
const {repository}=require('../gitChecks')

async function project(t,worktree=true) {
  const box=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'ac-git-')))
  t.after(()=>fs.rmSync(box,{recursive:true,force:true}))
  const root=path.join(box,'test project')
  fs.mkdirSync(root)
  const tree=path.join(root,'.worktrees','done')
  const artifacts=path.join(root,'local_artifacts')
  const git=(...args)=>execFileSync('git',['-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
    '-c','commit.gpgSign=false','-c','core.hooksPath='+path.join(root,'empty-hooks'),...args],
    {cwd:root,encoding:'utf8',stdio:['ignore','pipe','pipe']}).trim()
  const write=(file,text)=>{fs.mkdirSync(path.dirname(file),{recursive:true});fs.writeFileSync(file,text)}
  git('init','-b','main')
  write(path.join(root,'.gitignore'),'.worktrees/\nlocal_artifacts/output/\nlocal_artifacts/*.log\n*.temp\n')
  write(path.join(root,'source.txt'),'baseline')
  write(path.join(artifacts,'record.txt'),'tracked')
  git('add','.')
  git('commit','-m','baseline')
  if(worktree) git('worktree','add','-b','feature',tree)
  write(path.join(artifacts,'output','render.bin'),'generated')
  write(path.join(artifacts,'trace.log'),'generated')
  write(path.join(artifacts,'draft.txt'),'unknown')
  const measure=async()=>{
    const index=new Inventory(root)
    await scan(root,async()=>true,new AbortController().signal,30000,undefined,index)
    return index
  }
  const h={root,tree,artifacts,git,write,measure,live:true,trash:[],messages:[],confirm:true}
  h.api={env:{uiKind:1},UIKind:{Desktop:1},Uri:{file:fsPath=>({scheme:'file',fsPath})},ProgressLocation:{Notification:1},
    workspace:{isTrusted:true,textDocuments:[],workspaceFolders:[],getConfiguration:()=>({get:()=>true}),
      fs:{delete:async(uri,options)=>h.trash.push({uri,options})}},
    window:{showInformationMessage:m=>h.messages.push(m),
      showWarningMessage:async(m,opts,yes)=>{h.messages.push(m,opts?.detail);if(yes==='Review Eligible Items')return yes;if(yes){h.modal=opts;await h.before?.();return h.confirm?yes:undefined}},
      showQuickPick:(items,opts)=>opts.canPickMany?items.filter(o=>!h.pick||h.pick.includes(o.item.name)):items[0],
      withProgress:(_,run)=>run({report(){}},{isCancellationRequested:false,onCancellationRequested:()=>({dispose(){}})})}}
  h.run=async isTree=>cleanup(h.api,await measure(),isTree,()=>h.live,()=>{h.invalidated=true},p=>p.startsWith(root+path.sep))
  return h
}

test('approved clean merged linked worktree removal keeps branch and primary checkout',async t=>{
  const h=await project(t)
  h.git('-C',h.tree,'commit','--allow-empty','-m','work')
  h.git('merge','--ff-only','feature')
  const original=h.git('rev-parse','feature')
  await h.run(true)
  assert.equal(fs.existsSync(h.tree),false,h.messages.join(' '))
  assert.equal(h.git('rev-parse','feature'),original)
  assert.equal(h.git('worktree','list','--porcelain').split('worktree ').length,2)
  assert.equal(h.invalidated,true)
  assert.ok(h.modal.modal && h.modal.detail.includes(h.tree))
  assert.match(h.modal.detail,process.platform==='win32'?/No Recycle Bin or undo/:/No Trash or undo/)
  assert.equal(h.trash.length,0)
})

test('native Git cleanup enforces the user home for both actions and rechecks it after consent',
  {skip:process.platform==='win32'},async t=>{
    const h=await project(t)
    const user=os.userInfo()
    let home=path.dirname(h.root)
    t.mock.method(os,'userInfo',()=>({...user,homedir:home}))
    const run=async tree=>cleanup(h.api,await h.measure(),tree,()=>true,()=>{})
    for(const tree of [true,false]) {
      h.pick=tree?['done']:['trace.log']
      home=h.root+'-other'
      h.modal=undefined
      await run(tree)
      assert.equal(h.modal,undefined)
      home=path.dirname(h.root)
      h.before=()=>{home=h.root+'-other'}
      await run(tree)
      assert.ok(h.modal?.modal,h.messages.join(' '))
      if(tree) assert.ok(fs.existsSync(h.tree))
      assert.deepEqual(h.trash,[])
      home=path.dirname(h.root)
      h.before=undefined
      await run(tree)
      if(tree) {
        assert.equal(fs.existsSync(h.tree),false)
        assert.ok(h.git('rev-parse','feature'))
      } else {
        assert.equal(h.trash.length,1)
        assert.deepEqual(h.trash[0].options,{recursive:false,useTrash:true})
        assert.match(h.messages.join(' '),/Move to Trash/)
      }
    }
  })

test('dirty, locked, unmerged, ignored and hidden changes stay protected',async t=>{
  const h=await project(t)
  const file=path.join(h.tree,'source.txt')
  const verify=async pattern=>{
    h.messages=[]
    await h.run(true)
    assert.ok(fs.existsSync(h.tree))
    assert.match(h.messages.join(' '),pattern)
    assert.equal(h.modal,undefined)
  }
  h.git('worktree','lock',h.tree)
  await verify(/Locked/)
  h.git('worktree','unlock',h.tree)
  h.write(path.join(h.tree,'local.temp'),'ignored')
  await verify(/ignored files/)
  fs.unlinkSync(path.join(h.tree,'local.temp'))
  h.write(path.join(h.tree,'other'),'new')
  await verify(/untracked files/)
  fs.unlinkSync(path.join(h.tree,'other'))
  h.write(file,'changed')
  await verify(/unstaged/)
  h.git('-C',h.tree,'update-index','--assume-unchanged','source.txt')
  await verify(/Hidden index/)
  h.git('-C',h.tree,'update-index','--no-assume-unchanged','source.txt')
  h.git('-C',h.tree,'add','source.txt')
  await verify(/staged/)
  h.git('-C',h.tree,'commit','-m','unmerged')
  await verify(/merge.*not proven/)
})

test('decline, superseded scan, open editor and late ignored file prevent removal',async t=>{
  const h=await project(t)
  h.confirm=false
  await h.run(true)
  assert.ok(h.modal)
  h.confirm=true
  h.before=()=>{h.live=false}
  await h.run(true)
  assert.ok(fs.existsSync(h.tree))
  h.live=true
  h.api.workspace.textDocuments.push({uri:h.api.Uri.file(path.join(h.tree,'source.txt'))})
  h.modal=undefined
  await h.run(true)
  assert.equal(h.modal,undefined)
  h.api.workspace.textDocuments=[]
  h.before=()=>h.write(path.join(h.tree,'late.temp'),'local')
  await h.run(true)
  assert.ok(fs.existsSync(path.join(h.tree,'late.temp')))
  assert.equal(h.invalidated,undefined)
})

test('only selected ignored artifact files and subfolders go to simulated trash',async t=>{
  const h=await project(t,false)
  h.pick=['trace.log','output','record.txt','draft.txt']
  await h.run(false)
  assert.match(h.messages.join(' '),/Tracked or staged/)
  assert.match(h.messages.join(' '),/Untracked work/)
  assert.deepEqual(h.trash.map(r=>path.basename(r.uri.fsPath)).sort(),['output','trace.log'],h.messages.join(' '))
  assert.ok(h.trash.every(r=>r.options.useTrash))
  assert.ok(!h.modal.detail.includes('draft.txt'))
  assert.ok(h.invalidated)
})

test('ignored artifact folders protect nested documents and hidden files like individual files',async t=>{
  const h=await project(t,false)
  h.pick=['output']
  for (const name of ['brief.PDF','changes.docx','README.md','.settings']) {
    const file=path.join(h.artifacts,'output','nested',name)
    h.write(file,'personal')
    const index=await h.measure()
    assert.ok(index.artifacts[0].children.find(d=>d.name==='output').containsProtected)
    await h.run(false)
    assert.equal(h.modal,undefined)
    assert.deepEqual(h.trash,[])
    fs.unlinkSync(file)
  }
})

test('disabled Trash or a provider refusal stops artifact cleanup without permanent deletion',async t=>{
  const h=await project(t,false)
  h.pick=['output','trace.log']
  let enabled=true
  h.api.workspace.getConfiguration=()=>({get:()=>enabled})
  h.before=()=>{enabled=false}
  await h.run(false)
  assert.ok(h.modal?.modal)
  assert.deepEqual(h.trash,[])
  h.before=undefined
  enabled=true
  h.api.workspace.fs.delete=(uri,options)=>{h.trash.push(options);throw Error('Unavailable')}
  await h.run(false)
  assert.equal(h.trash.length,1)
  assert.equal(h.trash[0].useTrash,true)
  assert.ok(h.invalidated)
  for(const name of h.pick) assert.ok(fs.existsSync(path.join(h.artifacts,name)))
})

test('changes, new tracked files and an open Superpowers plan block artifact moves',async t=>{
  const h=await project(t,false)
  h.pick=['output']
  const file=path.join(h.artifacts,'output','render.bin')
  h.before=()=>h.write(file,'changed')
  await h.run(false)
  assert.ok(h.modal)
  assert.deepEqual(h.trash,[])
  const index=await h.measure()
  const repo=await repository(h.root)
  const item=candidates(index,repo,false).find(d=>d.name==='output')
  index.evidence={linked:new Map([[item,[{plan:true,open:1}]]])}
  await assert.rejects(inspect(h.api,index,repo,item,null,false,new AbortController().signal),/unfinished/)
  h.git('add','-f',file)
  await h.run(false)
  assert.deepEqual(h.trash,[])
  assert.match(h.messages.join(' '),/Tracked or staged/)
})

test('a new shared marker above the repository blocks both confirmed actions',async t=>{
  const h=await project(t)
  const marker=path.join(path.dirname(h.root),'.shared')
  for(const tree of [true,false]){
    h.pick=tree?['done']:['trace.log']
    h.modal=undefined
    h.before=()=>h.write(marker,'hold')
    await h.run(tree)
    assert.ok(h.modal)
    assert.ok(fs.existsSync(h.tree))
    assert.deepEqual(h.trash,[])
    assert.match(h.messages.join(' '),/shared or held ancestor/)
    fs.unlinkSync(marker)
  }
})

test('protected directories directly inside local artifacts never reach confirmation or trash',async t=>{
  const h=await project(t)
  h.pick=['file-history','session-state','checkpoints']
  for(const name of h.pick) {
    const folder=path.join(h.artifacts,name)
    fs.mkdirSync(folder)
    h.write(path.join(folder,'case.temp'),'protected')
  }
  await h.run(false)
  assert.equal(h.modal,undefined,h.messages.join(' '))
  assert.deepEqual(h.trash,[])
})

test('finished plan picker isolates the named file and rechecks the plan before trash',async t=>{
  const h=await project(t)
  const plan=path.join(h.root,'docs','superpowers','plans','complete.md')
  h.write(plan,'- [x] local_artifacts/trace.log\n- [x] .worktrees/done')
  const index=await h.measure()
  index.evidence=await require('../evidence').analyze(index,()=>true,()=>{})
  const run=tree=>cleanup(h.api,index,tree,()=>true,()=>{},()=>true,'finished')
  assert.equal(index.evidence.finished.size,2)
  h.write(path.join(h.tree,'source.txt'),'dirty')
  await run(true)
  assert.equal(h.modal,undefined)
  assert.ok(fs.existsSync(h.tree))
  h.before=()=>h.write(plan,'- [ ] local_artifacts/trace.log')
  await run(false)
  assert.match(h.modal.detail,/trace.log/)
  assert.doesNotMatch(h.modal.detail,/render.bin|draft.txt|record.txt/)
  assert.deepEqual(h.trash,[])
  assert.match(h.messages.join(' '),/Plan changed/)
})

test('leftovers filter offers only stale generated output and keeps the final confirmation',async t=>{
  const h=await project(t,false)
  const index=await h.measure()
  index.scannedAt+=31*86400000
  h.confirm=false
  const offered=[]
  const pick=h.api.window.showQuickPick
  h.api.window.showQuickPick=(items,opts)=>{
    offered.push(items.map(o=>o.item.name))
    return pick(items,opts)
  }
  await cleanup(h.api,index,false,()=>true,()=>{},()=>true,'leftovers')
  assert.deepEqual(offered,[['trace.log'],['trace.log']])
  assert.match(h.modal.detail,/trace.log/)
  assert.deepEqual(h.trash,[])
})

test('same-size rewrites after scanning invalidate direct logs and generated batches',async t=>{
  const h=await project(t,false)
  const batch=path.join(h.artifacts,'batch','job.log')
  const file=path.join(h.artifacts,'trace.log')
  h.write(batch,'generated')
  const index=await h.measure()
  index.scannedAt+=31*86400000
  for(const f of [file,batch]) {
    h.write(f,'different')
    fs.utimesSync(f,1,1)
  }
  await cleanup(h.api,index,false,()=>true,()=>{},()=>true,'leftovers')
  assert.equal(h.modal,undefined)
  assert.deepEqual(h.trash,[])
  assert.match(h.messages.join(' '),/changed since scan/)
})

test('a reopened parent plan blocks selected output even with a separate finished plan',async t=>{
  const h=await project(t,false)
  const docs=path.join(h.root,'docs','superpowers','plans')
  h.write(path.join(docs,'file.md'),'- [x] local_artifacts/trace.log')
  const parent=path.join(docs,'parent.md')
  h.write(parent,'- [x] `local_artifacts`')
  const index=await h.measure()
  index.evidence=await require('../evidence').analyze(index,()=>true,()=>{})
  h.before=()=>h.write(parent,'- [ ] `local_artifacts`')
  await cleanup(h.api,index,false,()=>true,()=>{},()=>true,'finished')
  assert.ok(h.modal)
  assert.deepEqual(h.trash,[])
  assert.match(h.messages.join(' '),/Plan changed/)
})

test('conflicting task observations stop worktree and artifact checks before confirmation',async t=>{
  const h=await project(t)
  const index=await h.measure()
  for(const item of [...index.worktrees,...index.artifactFiles]) item.activity={label:'Two tasks',hold:true}
  h.pick=['done','trace.log']
  for(const tree of [true,false]) await cleanup(h.api,index,tree,()=>true,()=>{},()=>true)
  assert.match(h.messages.join(' '),/Unresolved task activity/)
  assert.equal(h.modal,undefined)
  assert.ok(fs.existsSync(h.tree))
  assert.deepEqual(h.trash,[])
})

for (const [reference,suffix] of [
  ['local_artifacts/worker.log',' · plan reference'],
  ['local_artifacts/',' · plan references parent folder'],
  ['local_artifacts/trace.log',' · plan mentions another path in this folder'],
  ['unrelated/file.log','']
]) test('artifact review detail for '+reference,async t=>{
  const h=await project(t,false)
  const file=path.join(h.artifacts,'worker.log')
  h.write(file,'generated')
  const old=new Date(Date.now()-40*86400000)
  fs.utimesSync(file,old,old)
  // Leave the direct reference without a checklist to exercise the non-finished label.
  const sibling=reference==='local_artifacts/trace.log'
  h.write(path.join(h.root,'docs','superpowers','plans','review.md'),(sibling?'- [x] ':'')+reference)
  const index=await h.measure()
  index.evidence=await require('../evidence').analyze(index,()=>true,()=>{})
  h.pick=['worker.log']
  await cleanup(h.api,index,false,()=>true,()=>{},()=>false,sibling?'leftovers':undefined)
  assert.ok(h.messages.some(m=>m?.endsWith('worker.log — Keep · Git-ignored local output · confirm it can be regenerated'+
    suffix+' · requires an unshared local path under '+require('../recycle').homeScope)),h.messages.join(' '))
  assert.equal(h.modal,undefined)
  assert.deepEqual(h.trash,[])
})

test('indirect open plan and ambiguous links still block artifact review',async t=>{
  const h=await project(t,false)
  h.write(path.join(h.artifacts,'worker.log'),'generated')
  h.write(path.join(h.root,'docs','superpowers','plans','open.md'),'- [ ] local_artifacts/trace.log')
  const index=await h.measure()
  index.evidence=await require('../evidence').analyze(index,()=>true,()=>{})
  const repo=await repository(h.root)
  const item=index.artifactFiles.find(f=>f.name==='worker.log')
  const review=()=>inspect(h.api,index,repo,item,null,false,new AbortController().signal)
  await assert.rejects(review(),/unfinished plan/)
  index.evidence.ambiguous=true
  await assert.rejects(review(),/Ambiguous document path/)
})

for (const count of [1,2]) test('finished plan confirmation shows status once per path, count '+count,async t=>{
  const h=await project(t,false)
  h.confirm=false
  h.write(path.join(h.artifacts,'worker.log'),'generated output')
  h.write(path.join(h.root,'docs','superpowers','plans','complete.md'),
    '- [x] local_artifacts/trace.log\n- [x] local_artifacts/worker.log')
  const index=await h.measure()
  index.evidence=await require('../evidence').analyze(index,()=>true,()=>{})
  const sizes={'trace.log':'9 B','worker.log':'16 B'}
  const picks=[]
  h.api.window.showQuickPick=items=>{
    const selected=items.filter(o=>count===2 || o.item.name==='trace.log')
    picks.push(selected.map(o=>[o.item.name,o.description]))
    return selected
  }
  await cleanup(h.api,index,false,()=>true,()=>{},()=>true,'finished')
  assert.equal(picks.length,2)
  assert.equal(picks[0].length,count)
  assert.deepEqual(picks[1],picks[0])
  const rows=picks[0].map(([name,description])=>{
    assert.equal(description,sizes[name]+' · finished plan')
    return path.join(h.artifacts,name)+'\nGit-ignored local output · confirm it can be regenerated · finished plan · '+sizes[name]
  })
  const bin=process.platform==='win32'?'Recycle Bin':'Trash'
  assert.equal(h.modal.detail,rows.join('\n\n')+'\n\nYour system controls '+bin+' recovery. Ignored files can still be unique. '+
    'Confirm these outputs can be recreated. Close other tools. Confirm these are private, inactive local items.')
  assert.deepEqual(h.trash,[])
})
