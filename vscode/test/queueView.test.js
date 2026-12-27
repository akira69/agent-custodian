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
