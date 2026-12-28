'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs/promises')
const os=require('node:os')
const path=require('node:path')
const {scan}=require('../dist/scanner')
const {Inventory}=require('../dist/inventory')
const {buildPlan,preview}=require('../plan')
const {recycle,personal}=require('../recycle')

async function setup(t) {
  const root=await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'custodian-test-')))
  t.after(()=>fs.rm(root,{recursive:true,force:true}))
  const when=new Date('2020-01-01')
  const dirs=['.cache','dist'].map(name=>path.join(root,name))
  for (const dir of dirs) {
    const nested=path.join(dir,'inner')
    await fs.mkdir(nested,{recursive:true})
    const file=path.join(nested,'x')
    await fs.writeFile(file,'abc')
    for (const p of [file,nested,dir]) await fs.utimes(p,when,when)
  }
  const index=new Inventory(root)
  const values=await scan(root,async()=>true,new AbortController().signal,30000,undefined,index)
  const picks=preview(buildPlan(index,values),[1,2])
  const calls=[],messages=[]
  const state={live:true,confirmed:true,enabled:true,invalidated:false,dirs,calls,messages,index,picks,root}
  const api=state.api={
    UIKind:{Desktop:1},env:{uiKind:1},Uri:{file:fsPath=>({scheme:'file',fsPath})},
    workspace:{isTrusted:true,textDocuments:[],getConfiguration:()=>({get:()=>state.enabled}),
      fs:{delete:async(uri,options)=>{calls.push({uri,options});if(state.fail===calls.length)throw Error('private')}}},
    ProgressLocation:{Notification:1},
    window:{showWarningMessage:async(message,opts,yes)=>{
      messages.push(message)
      if (opts) {
        state.dialog=opts
        await state.onConfirm?.()
        return state.confirmed ? yes : undefined
      }
    },showInformationMessage:message=>messages.push(message),
    withProgress:(_,run)=>run({report(){}},{isCancellationRequested:state.cancel,onCancellationRequested:()=>({dispose(){}})})}
  }
  state.run=()=>recycle(api,index,state.picks,()=>state.live,()=>{state.invalidated=true},p=>dirs.includes(p))
  return state
}
test('exact selected trash requests only after a modal with full paths',async t=>{
  const h=await setup(t)
  h.picks=preview(buildPlan(h.index,[2,4,0,0,3,3,0]),[1])
  await h.run()
  assert.equal(h.dialog.modal,true)
  assert.ok(h.dialog.detail.includes(h.dirs[1]))
  assert.ok(!h.dialog.detail.includes(h.dirs[0]))
  assert.deepEqual(h.calls,[{uri:h.api.Uri.file(h.dirs[1]),options:{recursive:true,useTrash:true}}])
  assert.equal(h.invalidated,true)
  assert.match(h.messages[0],process.platform==='win32'?/Recycle Bin/:/Trash/)
})

for (const platform of ['linux','darwin']) test(platform+' permits only private home paths',()=>{
  const home=platform==='linux'?'/home/dev':'/Users/dev'
  const allowed=p=>personal(p,platform,home,{XDG_DATA_HOME:home+'/state'})
  assert.ok(allowed(home+'/src/my project/.worktrees/done'))
  assert.ok(allowed(home+'/src/local_artifacts/trace.log'))
  assert.ok(allowed(home+'/src/.cache'))
  for (const p of [home,home+'2/build','/tmp/build','build',home+'/../dev/build',
    ...['.Trash','.Trash-501','.local/share/Trash','Public','Shared','Dropbox (Company)',
      'OneDrive - Dev','Google Drive','iCloud Drive'].map(d=>home+'/'+d+'/build')])
    assert.equal(allowed(p),false,p)
  if(platform==='darwin') assert.equal(allowed(home+'/Library/CloudStorage/Box/src/build'),false)
  else assert.equal(allowed(home+'/state/Trash/files/build'),false)
  assert.equal(personal('/build',platform,'/',{}),false)
  assert.equal(personal(home+'/build','freebsd',home,{}),false)
})

test('Windows scope still requires a personal system-drive path outside app and sync data',()=>{
  const home='C:\\Users\\dev'
  const allowed=p=>personal(p,'win32',home,{SystemDrive:'C:',OneDrive:home+'\\Cloud'})
  assert.ok(allowed(home+'\\project\\build'))
  for(const p of [home,home+'2\\build',home+'\\AppData\\build',home+'\\Cloud\\build','D:\\build'])
    assert.equal(allowed(p),false,p)
})

test('native home guard rechecks ownership and permissions after confirmation',
  {skip:process.platform==='win32'},async t=>{
    const h=await setup(t)
    const user=os.userInfo()
    let uid=user.uid
    t.mock.method(os,'userInfo',()=>({...user,uid,homedir:h.root}))
    const run=()=>recycle(h.api,h.index,h.picks,()=>true,()=>{})
    h.onConfirm=()=>fs.chmod(h.root,0o777)
    await run()
    assert.ok(h.dialog?.modal)
    assert.deepEqual(h.calls,[])
    await fs.chmod(h.root,0o700)
    h.onConfirm=()=>{uid++}
    await run()
    assert.deepEqual(h.calls,[])
    uid=user.uid
    h.onConfirm=()=>fs.chmod(h.root,0o770)
    await run()
    assert.deepEqual(h.calls,[])
    await fs.chmod(h.root,0o700)
    h.onConfirm=undefined
    await run()
    assert.equal(h.calls.length,2)
    assert.ok(h.calls.every(c=>c.options.useTrash))
  })
for (const [reason,change] of Object.entries({
  dismiss:h=>h.confirmed=false,
  disabled:h=>h.enabled=false,
  remote:h=>h.api.env.remoteName='ssh',
  trust:h=>h.api.workspace.isTrusted=false,
  agent:h=>h.index.agent='Codex',
  stale:h=>h.onConfirm=()=>h.live=false,
  cancel:h=>h.cancel=true,
  open:h=>h.api.workspace.textDocuments.push({uri:h.api.Uri.file(path.join(h.dirs[1],'inner','x'))}),
  terminal:h=>h.api.window.terminals=[{shellIntegration:{cwd:h.api.Uri.file(h.dirs[1])}}],
  unknownTerminal:h=>h.api.window.terminals=[{}],
  lateDisabled:h=>h.onConfirm=()=>{h.enabled=false},
  lateRemote:h=>h.onConfirm=()=>{h.api.env.remoteName='ssh'},
  forged:h=>h.picks=JSON.parse(JSON.stringify(h.picks)),
  nested:h=>fs.writeFile(path.join(h.dirs[1],'inner','.hold'),''),
  share:h=>fs.writeFile(path.join(h.root,'.shared'),''),
  worktree:h=>fs.mkdir(path.join(h.root,'.git')),
  hold:h=>fs.writeFile(path.join(h.dirs[1],'.keep'),''),
  replaced:h=>h.onConfirm=()=>fs.rename(h.dirs[1],path.join(h.root,'old')),
  content:h=>h.onConfirm=async()=>{
    const file=path.join(h.dirs[1],'inner','x')
    await fs.writeFile(file,'xyz')
    await fs.utimes(file,new Date('2020-01-01'),new Date('2020-01-01'))
  }
})) test('no trash request on '+reason,async t=>{
  const h=await setup(t)
  await change(h)
  await h.run()
  assert.deepEqual(h.calls,[])
})
test('provider refusal stops batch without a permanent fallback',async t=>{
  const h=await setup(t)
  h.fail=1
  await h.run()
  assert.equal(h.calls.length,1)
  assert.equal(h.calls[0].options.useTrash,true)
  assert.equal(h.invalidated,true)
  assert.doesNotMatch(h.messages.join(' '),/private/)
})

test('drive case is normalized without accepting directory aliases',()=>{
  const {canonical}=require('../recycle')
  assert.equal(canonical('c:/Users/Test'),'C:/Users/Test')
  assert.notEqual(canonical('c:/users/Test'),'C:/Users/Test')
})

test('cancellation after the first request invalidates the batch and stops the second',async t=>{
  const h=await setup(t)
  const token={isCancellationRequested:false,onCancellationRequested:()=>({dispose(){}})}
  h.api.window.withProgress=(_,run)=>run({report(){}},token)
  const request=h.api.workspace.fs.delete
  h.api.workspace.fs.delete=async(...args)=>{
    await request(...args)
    token.isCancellationRequested=true
  }
  await h.run()
  assert.equal(h.calls.length,1)
  assert.equal(h.invalidated,true)
  assert.match(h.messages.at(-1),/Stopped after 1 confirmed/)
})
