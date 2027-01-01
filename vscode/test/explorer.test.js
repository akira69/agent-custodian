'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { refresh } = require('../folder')
const { createPanel, review } = require('../explorer')

async function fixture(t, files, mode='folder') {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'ac-explorer-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  for (const [name,n] of Object.entries(files)) {
    const target = path.join(root,name)
    fs.mkdirSync(path.dirname(target),{recursive:true})
    fs.writeFileSync(target, Buffer.alloc(n))
  }
  const commands = {}, called = [], warnings = []
  const api = {
    env:{uiKind:1}, UIKind:{Desktop:1}, ProgressLocation:{Notification:1},
    Uri:{file:fsPath=>({scheme:'file',fsPath}),joinPath:path.join},
    TreeItemCollapsibleState:{None:0,Collapsed:1,Expanded:2},
    TreeItem: class { constructor(label,state){this.label=label;this.collapsibleState=state} },
    ThemeIcon: class { constructor(id){this.id=id} },
    workspace:{isTrusted:true,getWorkspaceFolder:()=>true},
    commands:{registerCommand:(id,fn)=>{commands[id]=fn},executeCommand:(...args)=>called.push(args)},
    window:{
      showOpenDialog:async()=>[api.Uri.file(root)],
      showQuickPick:async options=>({...options[0],description:root}),
      showWarningMessage:m=>warnings.push(m),
      withProgress:(_,run)=>run({report(){}},{onCancellationRequested:()=>({dispose(){}})})
    }
  }
  const panel = createPanel(api,{extensionUri:root,subscriptions:[]})
  let index, values
  const rows = await refresh(api,new AbortController().signal,mode,(i,v)=>{index=i;values=v})
  assert.ok(rows)
  panel.set(rows,index,values)
  const get=(...labels)=>labels.reduce((row,label)=> {
    const found=panel.children(row).find(item=>item.label===label)
    assert.ok(found,label)
    return found
  },undefined)
  return {panel,root,index,get,called,warnings,api,commands,reveal:commands['agentCustodian.revealFolder']}
}

test('categories roll up without overlap and Other has file types and largest files',async t=>{
  const {panel,get,index}=await fixture(t,{
    'app/node_modules/pkg/build/out':11,'app/report.db':20,'app/src/index.ts':3,
    'app/.cache/a':4,'misc/model.gguf':100,'readme.md':2,'misc/.git/private':500
  })
  assert.equal(index.root.bytes,140)
  assert.equal(index.root.other,125)
  assert.equal(get('Report','Storage by category','Dependencies').description,'11 B')
  assert.equal(get('Report','Storage by category','Other','app').description,'23 B')
  assert.equal(get('Report','Storage by category','Other','By file type','Source and text').description,'5 B')
  assert.equal(panel.children(get('Report','Storage by category','Other','Largest files'))[0].label,'model.gguf')
  assert.equal(get('Report','Largest Folders','app').description,'38 B')
  assert.deepEqual(panel.children(get('Report','Largest Folders')).slice(1).map(r=>r.label),['misc','app'])
  assert.equal(panel.item(get('Report')).iconPath.endsWith('icon.png'),true)
})

test('preview excludes marked, protected, incomplete and recent items and never sums nested artifacts twice',async t=>{
  const {index,get}=await fixture(t,{
    'a/node_modules/pkg/build/file':9, 'b/.keep':0,'b/dist/file':13,
    '.codex/worktrees/test/.cache/log':12,'.codex/sessions/a.jsonl':18,
    'c/build/.git/ref':2,'c/build/b':3,'e/.cache/.env':1
  })
  assert.equal(review(index).bytes,0)
  const older=review(index,Date.now()+16*86400000)
  assert.equal(older.bytes,9)
  assert.equal(older.candidates.length,1)
  assert.equal(older.excluded.length,4)
  assert.equal(get('Agents & Worktrees','Session storage').description,'1')
  assert.equal(get('Agents & Worktrees','Possible worktrees').description,'1')
  assert.equal(get('Cleanup','Excluded from review').description,'5')
})

test('agent picker marks the selected storage as protected', async t=>{
  const {index}=await fixture(t,{'project/build/a':10},'agent')
  assert.equal(index.root.agent,'Codex')
  assert.equal(review(index,Date.now()+20*86400000).bytes,0)
})

test('reveal validates the selected folder and rejects arbitrary, stale and replaced paths',async t=>{
  const {panel,root,get,called,reveal,warnings}=await fixture(t,{'nested/item':42})
  const row=get('Report','Largest Folders','nested')
  panel.item(row)
  await reveal({dir:row.dir})
  assert.equal(called.length,0)
  await reveal(row)
  assert.equal(called[0][0],'revealInExplorer')
  assert.equal(called[0][1].fsPath,path.join(root,'nested'))
  fs.renameSync(path.join(root,'nested'),path.join(root,'old'))
  fs.symlinkSync(path.join(root,'old'),path.join(root,'nested'),'junction')
  await reveal(row)
  assert.equal(warnings.length,1)
  panel.set([])
  await reveal(row)
  assert.equal(called.length,1)
})

test('wide trees page by size and cap the saved largest file names',async t=>{
  const {panel,get,index}=await fixture(t,Object.fromEntries(Array.from({length:120},(_,i)=>['d'+i+'/f',i+1])))
  const rows=panel.children(get('Report','Largest Folders'))
  assert.equal(rows.length,51)
  assert.equal(rows[0].label,'d119')
  assert.equal(panel.children(rows[50])[0].label,'d69')
  assert.equal(index.largest.length,20)
})

const {history,changes,dashboard} = require('../dashboard')

test('six sections and whole-scan rankings include files outside Other',async t=>{
  const {panel,get}=await fixture(t,{'node_modules/big.js':500,'a.csv':25})
  assert.deepEqual(panel.children().map(r=>r.label),
    ['Report','Agents & Worktrees','Cleanup','Recovery & History','Runs & Inventory','Storage Trends'])
  assert.deepEqual(panel.children().filter(r=>r.expanded).map(r=>r.label),['Report'])
  assert.equal(get('Report','Largest files','big.js').description,'500 B')
  assert.equal(get('Report','By file type','Source and text').description,'500 B')
  assert.equal(get('Report','Overview').command.command,'agentCustodian.dashboard')
  assert.equal(get('Recovery & History','Verify recovery payload…').command.command, 'agentCustodian.verifyRecovery')
})

test('workspace history survives reload, compares only matching scopes and excludes names',async t=>{
  const {index}=await fixture(t,{'.codex/a.csv':5,'private-name':3})
  const totals=[2,1,0,0,0,0,8]
  let data
  const state={get:(_,fallback)=>data??fallback,update:(_,value)=>{data=value}}
  history(state).record(index,totals)
  assert.ok(!JSON.stringify(data).includes('private-name'))
  assert.ok(!JSON.stringify(data).includes(index.folder))
  const h=history(state)
  index.agentRoots[0].bytes+=2
  index.root.bytes+=2
  totals[6]+=2
  totals[2]=1
  const {samples}=h.record(index,totals)
  assert.equal(samples.length,2)
  assert.equal(changes(samples).find(r=>r.label==='Other').description,'+2 B')
  assert.equal(changes(samples).find(r=>r.label==='Agent · Codex').description,'+2 B')
  index.allLargest[0].name='<b>unsafe & text</b>'
  const html=dashboard(index,totals,samples)
  assert.ok(html.includes('&lt;b&gt;unsafe &amp; text&lt;/b&gt;'))
  assert.ok(html.includes('Skipped entries may affect'))
  assert.ok(html.includes("default-src 'none'"))
  assert.equal(h.record({...index,folder:index.folder+'2'},totals).samples.length,1)
  assert.equal(h.record({...index,agent:'Codex'},totals).samples.length,1)
  const replaced={...index,root:{...index.root,ino:index.root.ino+1n}}
  assert.equal(h.record(replaced,totals).samples.length,1)
  for(let i=0;i<40;i++) h.record(index,totals)
  assert.equal(h.record(index,totals).samples.length,30)
  for(let i=0;i<150;i++) h.record({...index,folder:'root'+i},totals)
  assert.equal(data.length,120)
  h.clear()
  assert.equal(data,undefined)
  assert.equal(h.record(index,totals).samples.length,1)
})

test('multi-root navigation, filters, metadata and private summary round trip',async t=>{
  const {reportRows}=require('../report')
  const {api,panel,root,get,commands}=await fixture(t,{
    'a/small':3,'a/file':10,'a/IGNORE':30,'a/.git/config':12,'a/test.db-wal':11,
    'a/checkpoints/x':7,'a/sub/deep/file':8,'b/file':41
  })
  api.workspace.getConfiguration=()=>({get:k=>({maxDepth:1,minBytes:5,excludeNames:['ignore'],staleDays:21})[k]})
  api.window.showOpenDialog=()=>['a/sub','a','b','b'].map(name=>api.Uri.file(path.join(root,name)))
  let scans
  const rows=await refresh(api,new AbortController().signal,'folder',(_,__,results)=>{scans=results})
  assert.equal(scans.length,2)
  const {inventory,values}=scans[0]
  assert.equal(inventory.repositories.length,1)
  assert.equal(inventory.repositories[0],inventory.root)
  assert.equal(inventory.checkpoints.length,1)
  assert.equal(inventory.sidecarBytes,11)
  assert.equal(inventory.root.bytes,28)
  assert.equal(values[2],4)
  panel.set(rows,inventory,values,scans)
  assert.ok(get('Agents & Worktrees','Repository review','Selected folder','Cleanup blocked'))
  assert.ok(get('Cleanup','Review threshold · 21 days unchanged'))
  let json
  api.workspace.openTextDocument=async doc=>{ assert.equal(doc.language,'plaintext');return doc }
  api.window.showTextDocument=async doc=>{json=doc.content}
  await commands['agentCustodian.exportSummary']()
  assert.ok(!json.includes(root))
  assert.ok(reportRows(json).includes('Logical: 28 bytes'))
  assert.throws(()=>reportRows(json.replace('"files": 3','"files": -1')))
  api.window.showQuickPick=choices=>choices[1]
  await commands['agentCustodian.switchFolder']()
  assert.equal(get('Report').description,'41 B')
  assert.equal(get('Storage Trends').description,'')
})

test('cancel before the second root completes leaves no batch for history',async t=>{
  const {api,root}=await fixture(t,{'a/one':1,'b/two':1})
  api.window.showOpenDialog=()=>['a','b'].map(name=>api.Uri.file(path.join(root,name)))
  const controller=new AbortController()
  api.window.withProgress=(_,run)=>run({report({message}){if(message.startsWith('2/2')) controller.abort()}},
    {onCancellationRequested:()=>({dispose(){}})})
  let recorded=false
  assert.equal(await refresh(api,controller.signal,'folder',()=>{recorded=true}),undefined)
  assert.equal(recorded,false)
})

test('shared and active markers protect sibling artifacts even after the age threshold',async t=>{
  const {index}=await fixture(t,{'run/.shared':0,'run/build/file':9,'task/.active':0,
    'task/node_modules/file':7,'archive/.archive-ready':0})
  const result=review(index,Date.now()+100*86400000)
  assert.equal(result.bytes,0)
  assert.deepEqual(result.excluded.map(r=>r.reason).sort(),['Active marker','Shared storage'])
  assert.ok(index.root.children.find(d=>d.name==='archive').runMarkers.ready)
})

test('archives found within artifacts are review-only and never counted as disposable',async t=>{
  const {index,get}=await fixture(t,{'build/output.zip':88,'build/db.dump':10,'db-backups/a.bak':1})
  assert.equal(index.archiveCount,3)
  assert.equal(index.archiveBytes,99)
  assert.equal(index.backupFolders.length,1)
  assert.equal(get('Cleanup','Archives and backups','Archive and backup files').description,'3')
  assert.equal(review(index,Date.now()+100*86400000).bytes,0)
})

test('read-only selections exclude active work and reset on new scans',async t=>{
  const {index,commands,api,panel,get}=await fixture(t,{'a/build/out':27,'b/.active':0,'b/build/other':30})
  index.categories[1].forEach(dir=>{dir.newest=1})
  api.window.showQuickPick=async options=>{assert.equal(options.length,1);return options}
  await commands['agentCustodian.previewPlan']()
  const selected=get('Cleanup','Selected for review')
  assert.equal(selected.description,'1 · 27 B')
  const action=panel.children(selected).find(row=>row.command?.command==='agentCustodian.recycleSelected')
  assert.match(action.label,process.platform==='win32'?/Recycle Bin/:/Trash/)
  const checks=panel.children(panel.children(selected).find(r=>r.label.startsWith('#')))
  assert.equal(checks.length,11)
  assert.match(panel.item(checks[0]).accessibilityInformation.label,/Blocked.*expiry/)
  assert.ok(checks.every(row=>row.description==='Blocked' && !panel.item(row).command))
  panel.set([])
  assert.deepEqual(panel.children(),[])
})

test('all cleanup commands are enabled on the three trusted local desktops',()=>{
  const {commands,menus}=require('../package.json').contributes
  for(const id of ['recycleSelected','cleanWorktrees','cleanArtifacts']) {
    const entry=commands.find(c=>c.command==='agentCustodian.'+id)
    assert.equal(entry.enablement,'isWorkspaceTrusted && !remoteName && !isWeb && (isWindows || isLinux || isMac)')
    assert.ok(!menus.commandPalette.some(c=>c.command===entry.command))
  }
})

test('desktop Trash command uses the current selection and invalidates it after a move',
  {skip:process.platform==='win32'},async t=>{
    const {root,api,panel,get,commands}=await fixture(t,{'build/out':27})
    const target=path.join(root,'build')
    const old=new Date('2020-01-01')
    for(const p of [path.join(target,'out'),target]) fs.utimesSync(p,old,old)
    const user=os.userInfo()
    t.mock.method(os,'userInfo',()=>({...user,homedir:root}))
    const calls=[]
    Object.assign(api.workspace,{textDocuments:[],fs:{delete:(uri,opts)=>calls.push([uri.fsPath,opts])}})
    let index,values
    const rows=await refresh(api,new AbortController().signal,'folder',(i,v)=>{index=i;values=v})
    panel.set(rows,index,values)
    api.workspace.getConfiguration=()=>({get:key=>key==='enableTrash'})
    api.window.showQuickPick=options=>options
    api.window.showInformationMessage=()=>{}
    await commands['agentCustodian.previewPlan']()
    const action=get('Cleanup','Selected for review','Move selected folders to Trash…')
    const dialogs=[]
    api.window.showWarningMessage=(message,options,yes)=>{
      dialogs.push({message,options})
      return dialogs.length===2?yes:undefined
    }
    const run=commands[action.command.command]
    await run()
    assert.deepEqual(calls,[])
    assert.equal(dialogs[0].options.modal,true)
    assert.ok(dialogs[0].options.detail.includes(target))
    await run()
    assert.deepEqual(calls,[[target,{recursive:true,useTrash:true}]])
    assert.deepEqual(panel.children(),[])
  })

test('generated runs only accept an empty marker and preserve shared holds',async t=>{
  const {get}=await fixture(t,{'agent-runs/job/a/.archive-ready':0,'agent-runs/job/a/.shared':0,
    'agent-runs/job/b/.archive-ready':5,'agent-runs/job/c/.archive-ready':0})
  const run=name=>get('Runs & Inventory','Generated runs','agent-runs/job',name).description
  assert.match(run('a'),/shared/)
  assert.match(run('b'),/Invalid/)
  assert.match(run('c'),/Recent/)
})

test('local artifacts and worktrees are dated review groups distinct from generated output',async t=>{
  const {get,index}=await fixture(t,{
    'local_artifacts/requirements.pdf':71,'local_artifacts/build/evidence':37,
    '.worktrees/story/docs/plan.md':11,'docs/superpowers/plans/plan.md':61
  })
  assert.equal(index.kinds.get('Local artifacts').bytes,71)
  assert.equal(index.kinds.get('Superpowers plans').bytes,61)
  assert.equal(index.artifacts[0].protected,true)
  assert.match(get('Report','Local artifact folders','local_artifacts').description,/108 B · \d+d ago/)
  assert.match(get('Agents & Worktrees','Possible worktrees',path.join('.worktrees','story')).description,/11 B · \d+d ago/)
  assert.ok(get('Report','Storage by category','Other','Likely purpose','Local artifacts'))
  const html=require('../dashboard').dashboard(index,[4,7,0,0,37,0,143],[{at:0,bytes:180,skipped:0}])
  assert.match(html,/Other by last modification/)
  assert.match(html,/Superpowers plans/)
})

test('document check is opt-in and cancelled evidence cannot replace a scan',async t=>{
  const {index,commands,api,panel,get}=await fixture(t,{'docs/superpowers/plans/feature.md':8,'.worktrees/feature/a':2})
  const check=commands['agentCustodian.checkSuperpowers']
  assert.equal(index.evidence,undefined)
  api.window.showInformationMessage=()=>undefined
  await check()
  assert.equal(index.evidence,undefined)
  api.window.showInformationMessage=()=> 'Check Documents'
  await check()
  assert.equal(index.evidence.readCount,1)
  assert.match(get('Agents & Worktrees','Possible worktrees',path.join('.worktrees','feature')).description,/name only/)
  api.window.showInformationMessage=()=>{panel.set([]);return 'Check Documents'}
  await check()
  assert.deepEqual(panel.children(),[])
})

test('a late picker cannot restore a selection cleared by a newer picker',async t=>{
  const {index,commands,api,panel,get}=await fixture(t,{'build/file':3})
  index.categories[1][0].newest=1
  const pick=commands['agentCustodian.previewPlan']
  let finish
  api.window.showQuickPick=options=>new Promise(resolve=>{finish=()=>resolve(options)})
  const stale=pick()
  api.window.showQuickPick=async()=>[]
  await pick()
  finish()
  await stale
  assert.equal(panel.children(get('Cleanup')).some(row=>row.label==='Selected for review'),false)
})

test('partial review describes measured coverage and offers a narrower scope without cleanup',async t=>{
  const {panel} = await fixture(t,{'a/file':10})
  panel.showReview({
    id:'review',status:'partial',measuredBytes:30,measuredFiles:2,attempted:1000000,
    startedAt:0,finishedAt:2000,retries:1,reused:0,limited:true,gapOverflow:0,unitOverflow:0,
    units:[{path:'a',values:[1]},{path:'b',values:[1]},{path:'c'}],
    gaps:[{root:1,path:'c',reason:'too_large',attempts:1}]
  })
  const rows = panel.children().flatMap(row=>[row,...panel.children(row)])
  const text = rows.map(row=>row.label).join('\n')
  assert.match(text,/2 of 3 projects measured/)
  assert.match(text,/1,000,000|1000000/)
  assert.match(text,/Choose smaller folders/)
  assert.equal(rows.filter(row=>/clean|recycle|previewPlan/i.test(row.command?.command ?? '')).length,0)
})

test('review-only report keeps the dated prior summary without action rows', async t=>{
  const {panel,index,get}=await fixture(t,{'build/item':8})
  const previous=panel.summary()
  panel.set([])
  panel.set(['Review only · scan again','Logical size · 5 bytes'],undefined,undefined,undefined,previous)
  const prior=get('Previous complete measurement')
  assert.equal(prior.description,new Date(index.scannedAt).toLocaleString())
  assert.ok(panel.children(prior).some(row=>row.label==='Logical size · 8 bytes'))
  assert.ok(panel.children(prior).every(row=>!row.command && !row.dir))
  assert.equal(panel.hasScan(),false)
  assert.equal(panel.children().some(row=>row.label==='Cleanup'),false)
})
