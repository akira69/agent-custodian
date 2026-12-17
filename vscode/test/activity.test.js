'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const path=require('node:path')
const {tracker}=require('../activity')
function setup(t) {
  const root=path.resolve('demo')
  const folder={uri:{scheme:'file',fsPath:root}}
  const actions={},events={},saved=new Map()
  const on=k=>fn=>{ events[k]=fn;return {dispose:()=>delete events[k]} }
  const state={get:k=>saved.get(k),update:async(k,v)=>saved.set(k,v)}
  const context={subscriptions:[],workspaceState:state}
  const host={env:{uiKind:1},UIKind:{Desktop:1},RelativePattern:class{},
    workspace:{isTrusted:true,workspaceFolders:[folder],onDidChangeWorkspaceFolders:on('folders'),
      createFileSystemWatcher:()=>({onDidCreate:on('create'),onDidChange:on('change'),onDidDelete:on('delete'),dispose(){}})},
    tasks:{taskExecutions:[],onDidStartTask:on('start'),onDidEndTaskProcess:on('exit'),onDidEndTask:on('end')},
    window:{showInputBox:async()=> 'Woody IT-42',showQuickPick:async rows=>rows[0],showWarningMessage:()=>{},showInformationMessage:()=>{}},
    commands:{registerCommand:(key,f)=>{actions[key]=f;return {dispose(){}}}}}
  const scan=()=>{
    const rootDir={children:[]},parent={name:'local_artifacts',parent:rootDir,children:[]}
    return {folder:root,root:rootDir,worktrees:[],artifacts:[parent],artifactFiles:[],parent,scannedAt:Date.now()}
  }
  let index=scan()
  const ledger=tracker(host,context,()=>index,()=>{},()=>false)
  t.after(()=>context.subscriptions.forEach(d=>d.dispose()))
  const event=(name,type='create')=>events[type]({scheme:'file',fsPath:path.join(root,name)})
  const command=()=>actions['agentCustodian.taskActivity']()
  const rescan=(fingerprint='abc')=>{
    index=scan()
    const item={name:'job',parent:index.parent,children:[],fingerprint,bytes:10}
    index.parent.children.push(item)
    ledger.attach(index)
    return item
  }
  return {events,host,event,command,rescan,ledger,saved,folder,index}
}
test('one batch per task, no paths or contents stored, changes on later scans hold the item',async t=>{
  const h=setup(t)
  await h.command()
  h.event('local_artifacts/job/private.log')
  h.event('local_artifacts/job/nested/artifacts/second.log')
  h.event('src/private.ts')
  h.event('../local_artifacts/escape')
  assert.equal(h.ledger.count(),1)
  await h.command()
  const item=h.rescan()
  assert.match(item.activity.label,/Woody IT-42/)
  assert.equal(item.activity.hold,false)
  assert.equal(h.rescan('changed').activity.hold,true)
  assert.doesNotMatch(JSON.stringify([...h.saved]),/private|local_artifacts|nested|job|escape/)
})
test('overlapping VS Code tasks hold all observed items and finishing one cannot release them',async t=>{
  const h=setup(t)
  const task={task:{scope:h.folder,name:'Run'}}
  h.host.tasks.taskExecutions=[task]
  await h.command()
  h.event('local_artifacts/job/log')
  h.events.start({execution:{task:{scope:h.folder}}})
  h.events.exit({execution:task,exitCode:0})
  assert.equal(h.rescan().activity.hold,true)
})
test('a second session touching the same batch cannot take ownership',async t=>{
  const h=setup(t)
  for(let i=0;i<2;i++) {
    await h.command()
    h.event('local_artifacts/job/a.log')
    await h.command()
  }
  assert.equal(h.ledger.count(),1)
  assert.equal(h.rescan().activity.hold,true)
})

test('workspace changes end tracking and untrusted windows cannot start it',async t=>{
  const h=setup(t)
  h.host.workspace.isTrusted=false
  await h.command()
  assert.equal(h.ledger.active(),false)
  h.host.workspace.isTrusted=true
  await h.command()
  h.event('local_artifacts/job/file.log')
  h.events.folders()
  assert.equal(h.ledger.active(),false)
  assert.equal(h.events.create,undefined)
  assert.equal(h.rescan().activity.hold,true)
})

test('tasks scoped to a parent or nested folder overlap the same local output',async t=>{
  for(const dir of ['child','..']) {
    const h=setup(t)
    await h.command()
    h.event('local_artifacts/job/log')
    h.events.start({execution:{task:{scope:{uri:{fsPath:path.resolve(h.folder.uri.fsPath,dir)}}}}})
    await h.command()
    assert.equal(h.rescan().activity.hold,true)
  }
})

test('a nonstandard nested checkout owns a single observation including its artifact files',async t=>{
  const h=setup(t)
  const scan=h.index
  const repo={name:'done',parent:{name:'checkouts',parent:scan.root},children:[],fingerprint:'a'}
  scan.repositories=[scan.root,repo]
  await h.command()
  h.event('checkouts/done/local_artifacts/one.log')
  h.event('checkouts/done/local_artifacts/two.log')
  h.event('checkouts/done/source.ts','change')
  await h.command()
  scan.scannedAt=Date.now()
  h.ledger.attach(scan)
  assert.equal(h.ledger.count(),1)
  assert.deepEqual(scan.observations,[repo])
  assert.equal(repo.activity.hold,true)
})

test('a nested task already running at opt-in prevents attribution after successful exit',async t=>{
  const h=setup(t)
  const root={task:{scope:h.folder,name:'A'}}
  const nested={task:{scope:{uri:{fsPath:path.join(h.folder.uri.fsPath,'sub')}},name:'B'}}
  h.host.tasks.taskExecutions=[root,nested]
  await h.command()
  h.event('local_artifacts/job/output.log')
  h.events.exit({execution:nested,exitCode:0})
  h.events.exit({execution:root,exitCode:0})
  assert.equal(h.rescan().activity.hold,true)
})

test('a missed first batch is held once on the next scan and never grants ownership',async t=>{
  const h=setup(t)
  await h.command()
  const newest=Date.now()
  h.event('local_artifacts')
  await h.command()
  const scan={...h.index,measuredAt:Date.now(),scannedAt:Date.now()}
  const make=(name,time)=>({name,parent:scan.parent,children:[],fingerprint:name,bytes:12,newest:time})
  const job=make('new',newest)
  scan.parent.children=[job,make('older',newest-60000),make('later',newest+60000)]
  h.ledger.attach(scan)
  assert.deepEqual(scan.observations,[job])
  assert.equal(job.activity.hold,true)
  assert.match(job.activity.label,/Unconfirmed/)
  h.ledger.attach(scan)
  assert.equal(h.ledger.count(),1)
})
