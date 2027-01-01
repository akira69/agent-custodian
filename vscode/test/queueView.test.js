const test = require('node:test')
const assert = require('node:assert/strict')
const {register} = require('../extension')
const host = require('./host')
const sample = {
  version:1,scanned_at:1750000000,partial:false,github:true,remote:false,
  protected_paths:[],protected_branches:[],sources:{git:{at:1750000000,error:''}},
  items:[{kind:'local-branch',name:'</script><img src=x>{{nonce}}',path:'/app',group:'task',
    volume:'',status:'ready',reason:'contained',action:'remove-local',id:'a'.repeat(20),
    bytes:0,savings:0,provider:'git',change:'new'}]
}

test('show the CLI queue as an isolated snapshot and invalidate it on edit or close',()=>{
  const h = host(register)
  h.doc.text=JSON.stringify(sample)
  h.api.ViewColumn = {Beside:2}
  let panel
  h.api.window.createWebviewPanel = (id,title,column,options)=>{
    assert.equal(column,2)
    assert.equal(options.enableCommandUris,false)
    assert.deepEqual(options.localResourceRoots,[])
    return panel={webview:{},onDidDispose(fn){this.close=fn},dispose(){this.closed=true;this.close()}}
  }
  const open = h.commands['agentCustodian.showQueue']
  open()
  assert.deepEqual(h.warnings,[])
  const html=panel.webview.html
  assert.match(html,/id="branch-plot"/)
  assert.match(html,/default-src 'none'/)
  assert.ok(!html.includes(sample.items[0].name))
  const data=JSON.parse(html.match(/<script type="application\/json" id="report">(.*?)<\/script>/s)[1])
  assert.deepEqual(data.items,sample.items)
  assert.equal(data.advisory,true)
  h.edit({document:h.doc})
  assert.ok(panel.closed)
  open()
  h.close(h.doc)
  assert.ok(panel.closed)
})

test('queue viewer refuses untrusted, remote, oversized and invalid snapshots',()=>{
  const h=host(register)
  const open=h.commands['agentCustodian.showQueue']
  h.api.workspace.isTrusted=false
  open()
  h.api.workspace.isTrusted=true
  h.api.env.remoteName='ssh'
  open()
  h.api.env.remoteName=undefined
  h.doc.text=' '.repeat(8*1024*1024+1)
  open()
  assert.equal(h.reads(),0)
  for(const report of [{...sample,version:2},{...sample,items:[null]}, {...sample,items:[{...sample.items[0],bytes:-1}]}]){
    h.doc.text=JSON.stringify(report)
    open()
  }
  assert.equal(h.warnings.length,6)
  assert.equal(h.reads(),3)
})

test('Orbit review shows only escaped display fields and never offers removal',()=>{
  const {queueDashboard} = require('../dashboard')
  const row = {id:'18446744073709551610',cache:'/graphs/one',checkout:'/work/<script>demo</script>',allocated_bytes:4096}
  const preview = {kind:'orbit',version:1,scanned_at:1750000000,approval:'private-approval',
    eligible:[{...row,evidence:'private-digest'}],allocated_bytes:4096,
    held:[{id:'456',cache:'/graphs/two',checkout:'/work/live',reason:'<pending>'}],removed:[]}
  const html = queueDashboard(JSON.stringify(preview))
  for (const label of ['Orbit cache review','4 KiB',row.id,'&lt;script&gt;demo','&lt;pending&gt;','/graphs/one'])
    assert.ok(html.includes(label),label)
  assert.doesNotMatch(html,/private-approval|private-digest|<script>demo|<button/)
  for (const bad of [{version:2},{removed:[row.id]},{allocated_bytes:7},{eligible:[row,row]},
    {eligible:[{...row,allocated_bytes:-1}]},{held:[{...row,reason:'busy'}]}])
    assert.throws(()=>queueDashboard(JSON.stringify({...preview,...bad})))
})

test('packaged and standalone storage reviews preserve ordered IDs and totals safely',()=>{
  const {queueDashboard} = require('../dashboard')
  const {existsSync} = require('node:fs')
  const {join} = require('node:path')
  const shipped = join(__dirname,'../queue.js')
  const {projectReview} = require(existsSync(shipped) ? shipped : '../../skills/cleanup/scripts/queue.js')
  const hostile = '</script><img src=x>'
  const rows = ['b','a'].map((letter,i)=>({
    finding_id:letter.repeat(20),project:'/fixture/'+hostile, path:'/fixture/'+letter,
    filesystem_id:i?'outer':'inner', filesystems:[i?'outer':'inner'], category:'cache-review',
    disposition:i?'hold':'rebuildable',reason_codes:[],gaps:[],holds:[],allocated_bytes:4096,
    shared_bytes:0,estimated_bytes:i?null:4096,recovery:'',next_check:'Review build evidence',
    duplicate_bytes:0,provider_savings:0
  }))
  const volumes = rows.map((row,i)=>({
    filesystem_id:row.filesystem_id,free_bytes:i?50:5,capacity_bytes:100,free_fraction:i?.5:.05,
    allocated_bytes:4096,estimated_bytes:i?0:4096,unknown_estimates:i,shared_bytes:0,
    archive_bytes:0,held_bytes:i?4096:0,provider_savings:0
  }))
  const report = {...sample,partial:true,items:rows.map(row=>({...sample.items[0],id:row.finding_id})),
    storage_review:{version:1,rows,volumes}}
  const html = queueDashboard(JSON.stringify(report))
  const embedded = JSON.parse(html.match(/<script type="application\/json" id="report">(.*?)<\/script>/s)[1])
  assert.equal(embedded.advisory,true)
  assert.ok(!html.includes(hostile))
  assert.deepEqual(projectReview(embedded),projectReview(report))
  assert.deepEqual(projectReview(embedded).rows.map(r=>r.finding_id),['b'.repeat(20),'a'.repeat(20)])
  assert.equal(projectReview(embedded).volumes[0].estimated_bytes,4096)
  assert.equal(projectReview(embedded,'outer').rows.length,1)
  for (const bad of [{finding_id:'x'.repeat(20)}, {allocated_bytes:-1}, {disposition:'execute'}]) {
    assert.throws(()=>queueDashboard(JSON.stringify({...report,
      storage_review:{...report.storage_review,rows:[{...rows[0],...bad},rows[1]]}})))
  }
})

const emptyMonitor = {
  version:1,status:'incomplete',sampled_at:1750000000,last_observation:null,
  coverage:{complete:false,reason:'monitor_unavailable'}, alerts:[], projects:[], volumes:[], retention:[]
}

test('monitor snapshots open with no action controls and invalid monitor rows fail closed',()=>{
  const {queueDashboard} = require('../dashboard')
  const monitor = {...emptyMonitor,retention:[{family:'<script>demo',reasons:['working_build_unverified'],working_build:null}]}
  const report = {...sample,monitor,items:[],partial:true,advisory:true,github:false}
  for (const event of ["raised","recovered","retired",""]) {
    const alert = {kind:"forecast", subject:"0123456789ab", active:!["retired","recovered"].includes(event), event}
    assert.doesNotThrow(()=>queueDashboard(JSON.stringify({...report,monitor:{...monitor,alerts:[alert]}})))
  }
  const html = queueDashboard(JSON.stringify(report))
  assert.match(html,/id="monitor-view"/)
  assert.doesNotMatch(html,/id="basket"|id="filters"|<script>demo/)
  assert.throws(()=>queueDashboard(JSON.stringify({...report,items:sample.items})))
  assert.throws(()=>queueDashboard(JSON.stringify({...report,monitor:{...monitor,alerts:[{
    kind:'free',event:'raised',active:true,subject:'/private/path'
  }]}})))
})

test('an incomplete monitor shows the last successful observation when the clock moved backwards',()=>{
  const {queueDashboard} = require('../dashboard')
  const monitor = {...emptyMonitor,last_observation:emptyMonitor.sampled_at+1}
  const report = {...sample,monitor,items:[],partial:true,advisory:true,github:false}
  assert.ok(queueDashboard(JSON.stringify(report)).includes('id="monitor-view"'))
  assert.throws(()=>queueDashboard(JSON.stringify({...report,partial:false,monitor:{
    ...monitor,status:'healthy',coverage:{complete:true,reason:'',roots:1,entries:1}
  }})))
})

const {existsSync,readFileSync} = require('node:fs')
const {join} = require('node:path')
for (const [filename, title] of [
  ['monitor.json','real monitor output'],
  ['monitor-clock.json','real clock-reversal output']
]) {
  const monitorFixture = join(process.cwd(),filename)
  test('Show Cleanup Review opens '+title+' from the installed VSIX', {skip:!existsSync(monitorFixture)}, ()=>{
    const h = host(register)
    h.doc.text = readFileSync(monitorFixture,'utf8')
    const report = JSON.parse(h.doc.text)
    if (filename==='monitor-clock.json') {
      assert.equal(report.monitor.coverage.reason,'clock_reversed')
      assert.equal(report.partial,true)
      assert.ok(report.monitor.last_observation>report.monitor.sampled_at)
    }
    h.api.ViewColumn = {Beside:2}
    const panel = {webview:{},onDidDispose(){},dispose(){}}
    h.api.window.createWebviewPanel = () => panel
    h.commands['agentCustodian.showQueue']()
    assert.deepEqual(h.warnings,[])
    assert.match(panel.webview.html,/id="monitor-view"/)
    assert.doesNotMatch(panel.webview.html,/id="basket"|command:/)
    const data = JSON.parse(panel.webview.html.match(/<script type="application\/json" id="report">(.*?)<\/script>/s)[1])
    assert.deepEqual(data.monitor,report.monitor)
  })
}
