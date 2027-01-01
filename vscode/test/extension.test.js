const test = require('node:test')
const assert = require('node:assert/strict')
const sample = require('./sample.json')
const { register } = require('../extension')

const createHost = require('./host')
const host = (connect = register) => createHost(connect)

test('replace, focus and clear on invalid retry without echoing input', async () => {
  const h = host()
  await h.command()
  assert.deepEqual(h.focus, ['agentCustodian.report.focus'])
  assert.ok(h.labels().includes('Logical: 1024 bytes'))
  h.doc.text = JSON.stringify({ ...sample, logical_bytes: 512 })
  await h.command()
  assert.ok(h.labels().includes('Logical: 512 bytes'))
  assert.ok(!h.labels().includes('Logical: 1024 bytes'))
  h.doc.text = 'private!'
  await h.command()
  assert.deepEqual(h.labels(), [])
  assert.equal(h.reads(), 3)
  assert.equal(h.warnings.length, 1)
  assert.doesNotMatch(h.warnings[0], /private/)
})

test('retry with an offline share marked complete clears previous rows', async () => {
  const h = host()
  await h.command()
  assert.ok(h.labels().includes('Logical: 1024 bytes'))
  h.doc.text = JSON.stringify({ ...sample, shares_checked: 1, offline_shares: 1, incomplete: false })
  await h.command()
  assert.deepEqual(h.labels(), [])
  assert.equal(h.warnings.length, 1)
})

for (const [name, invalidate] of Object.entries({
  edit: h => h.edit({ document: h.doc }),
  close: h => h.close(h.doc),
  switch: h => h.switchEditor({ document: {} }),
  blur: h => h.switchEditor(undefined)
})) {
  test('invalidate on ' + name, async () => {
    const h = host()
    await h.command()
    h.edit({ document: {} })
    h.close({})
    assert.ok(h.labels().length)
    invalidate(h)
    assert.deepEqual(h.labels(), [])
    assert.equal(h.reads(), 1)
  })
}

for (const [name, restrict] of Object.entries({
  absent: h => { h.api.window.activeTextEditor = undefined },
  virtual: h => { h.doc.uri.scheme = 'untitled' },
  authority: h => { h.doc.uri.authority = 'example' },
  remote: h => { h.api.env.remoteName = 'remote' },
  web: h => { h.api.env.uiKind = 2 },
  restricted: h => { h.api.workspace.isTrusted = false },
  oversized: h => { h.doc.text = ' '.repeat(65537) }
})) {
  test('no buffer read when ' + name, async () => {
    const h = host()
    assert.equal(h.reads(), 0)
    await h.command()
    assert.ok(h.labels().length)
    restrict(h)
    await h.command()
    assert.deepEqual(h.labels(), [])
    assert.equal(h.reads(), 1)
    assert.equal(h.warnings.length, 1)
  })
}

test('desktop entry activates without starting a scan', async () => {
  const { readFileSync } = require('node:fs')
  const { runInNewContext } = require('node:vm')
  const manifest = require('../package.json')
  assert.equal(manifest.capabilities.untrustedWorkspaces.supported, false)
  assert.deepEqual(manifest.contributes.commands.map(c => c.command), ['agentCustodian.taskActivity','agentCustodian.cleanWorktrees','agentCustodian.cleanArtifacts','agentCustodian.checkSuperpowers','agentCustodian.recycleSelected','agentCustodian.importReceipt','agentCustodian.verifyRecovery','agentCustodian.importInventory','agentCustodian.previewPlan','agentCustodian.importHistory','agentCustodian.switchFolder','agentCustodian.exportSummary','agentCustodian.dashboard','agentCustodian.clearTrends','agentCustodian.revealFolder', 'agentCustodian.scanAgent', 'agentCustodian.showDiagnostics', 'agentCustodian.copyDiagnostics', 'agentCustodian.pauseScan', 'agentCustodian.resumeScan', 'agentCustodian.retrySkipped', 'agentCustodian.refreshFolder', 'agentCustodian.showReport','agentCustodian.showQueue','agentCustodian.connectMultica'])
  for (const option of Object.values(manifest.contributes.configuration.properties)) assert.equal(option.scope, 'application')
  assert.equal(manifest.dependencies, undefined)
  assert.equal(manifest.contributes.views.explorer[0].id, 'agentCustodian.report')
  const imports = []
  function load(path, allowed) {
    const module = {}
    const code = readFileSync(require.resolve(path), 'utf8')
    runInNewContext(code, {
      module, Buffer,
      require(name) {
        imports.push(name)
        assert.ok(Object.hasOwn(allowed, name))
        return allowed[name]
      }
    })
    return module.exports
  }
  const h = host((api, context) => {
    const report = load('../report', {})
    load('../' + manifest.main, { './explorer': require('../explorer'), './report': report, vscode: api, './folder': { registerDiagnostics() {} } }).activate(context)
  })
  await h.command()
  assert.deepEqual(imports, ['./explorer', './report', 'vscode', './folder'])
  assert.deepEqual(h.focus, ['agentCustodian.report.focus'])
  assert.ok(h.labels().includes('Expired candidates: 3'))
})

test('offline and history commands use only a current trusted file and invalidate after edits',async ()=>{
  const h=createHost(register)
  h.doc.text=JSON.stringify({version:1,advisory:true,errors:['missing']})
  await h.commands['agentCustodian.importInventory']()
  assert.ok(h.labels().includes('Multica inventory unavailable'))
  h.edit({document:h.doc})
  assert.deepEqual(h.labels(),[])
  h.api.window.showInputBox=async()=>{h.doc.version=2; return ''}
  await h.commands['agentCustodian.importHistory']()
  assert.deepEqual(h.labels(),[])
  assert.equal(h.reads(),1)
  h.api.window.showInputBox=async()=>''
  h.doc.text=JSON.stringify({state:'claimed',path:'test'})
  await h.commands['agentCustodian.importHistory']()
  assert.ok(h.labels().some(l=>l.includes('Claim')))
  h.close(h.doc)
  assert.deepEqual(h.labels(),[])
  h.api.workspace.isTrusted=false
  await h.commands['agentCustodian.importInventory']()
  assert.equal(h.reads(),2)
})

test('receipt viewer checks the active local document and never grants archive actions',async ()=>{
  const h=createHost(register)
  const view=h.commands['agentCustodian.importReceipt']
  h.doc.text='{}'
  await view()
  assert.ok(h.labels().includes('Invalid or unsupported run receipt'))
  h.edit({document:h.doc})
  assert.deepEqual(h.labels(),[])
  h.doc.text=' '.repeat(2*1024*1024+1)
  await view()
  assert.equal(h.reads(),1)
  h.doc.text='{}'
  h.api.workspace.isTrusted=false
  await view()
  assert.equal(h.reads(),1)
})

test('agent scan survives absent, invalid, oversized and cancelled JSON imports',async()=>{
  const {Inventory}=require('../dist/inventory')
  const path=require('node:path')
  const h=host((api,ctx)=>register(api,ctx,async(api,signal,mode,record)=>{
    const index=new Inventory(path.resolve('example'),'Codex')
    index.enter(index.folder,{dev:1n,ino:2n,mtimeMs:0n},3)
    record(index,[0,0,0,0,0,0,0])
    return ['Snapshot']
  }))
  await h.commands['agentCustodian.scanAgent']()
  const roots=h.provider.getChildren()
  assert.equal(roots.length,6)
  h.api.window.activeTextEditor=undefined
  await h.command()
  h.api.window.activeTextEditor={document:h.doc}
  for(const text of ['bad','x'.repeat(65537),JSON.stringify(sample)]){
    h.doc.text=text
    await h.command()
    assert.equal(h.provider.getChildren()[0],roots[0])
  }
  h.api.window.showWarningMessage=()=> 'Replace Scan'
  await h.command()
  assert.ok(h.labels().includes('Logical: 1024 bytes'))
})

test('a delayed partial scan cannot replace a newer review or write trends', async ()=>{
  let resolveOld
  const h = host((api,ctx)=>register(api,ctx,async(api,signal,mode,inventory,review)=>{
    const summary = id=>({id,status:'partial',measuredBytes:1,measuredFiles:1,attempted:1,
      startedAt:0,finishedAt:1,retries:0,reused:0,limited:false,gapOverflow:0,unitOverflow:0,
      units:[{path:id,root:1,values:[1],measuredAt:1}],gaps:[]})
    if (!resolveOld) {
      review.start({id:'old'})
      return new Promise(resolve=>{ resolveOld = ()=>resolve({review:summary('old')}) })
    }
    review.start({id:'new'})
    return {review:summary('new')}
  }))
  const older = h.commands['agentCustodian.refreshFolder']()
  await h.commands['agentCustodian.refreshFolder']()
  resolveOld()
  await older
  const actions = h.provider.getChildren().flatMap(row=>h.provider.getChildren(row))
  assert.ok(actions.some(row=>row.command?.arguments?.[0]==='new'))
  assert.ok(!actions.some(row=>row.command?.arguments?.[0]==='old'))
  assert.equal(h.persistedSamples(),0)
})

test('a real partial batch publishes neither trends nor cleanup and clears on lost trust', async t=>{
  const fs = require('node:fs')
  const os = require('node:os')
  const path = require('node:path')
  const folder = require('../folder')
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'custodian-partial-host-')))
  t.after(()=>fs.rmSync(base,{recursive:true,force:true}))
  const good = path.join(base,'good')
  const missing = path.join(base,'missing')
  fs.mkdirSync(good)
  fs.mkdirSync(path.join(good,'project'))
  fs.writeFileSync(path.join(good,'project','data'),'good')
  const h = host((api,ctx)=>{
    api.ProgressLocation = {Notification:1}
    api.window.withProgress = (_,run)=>run({report(){}},{onCancellationRequested:()=>({dispose(){}})})
    api.window.showOpenDialog = async()=>[good,missing].map(fsPath=>({scheme:'file',fsPath}))
    register(api,ctx,folder.refresh)
  })
  await h.refresh()
  assert.ok(h.labels().some(label=>label.includes('4 B measured')))
  assert.equal(h.persistedSamples(),0)
  assert.equal(h.provider.getChildren().some(row=>row.label==='Cleanup'),false)
  await h.commands['agentCustodian.resumeScan']('different-session')
  assert.ok(h.labels().some(label=>label.includes('4 B measured')))
  h.api.workspace.isTrusted = false
  await h.commands['agentCustodian.resumeScan']()
  assert.deepEqual(h.labels(),[])
  assert.equal(h.persistedSamples(),0)
})
