'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const path = '../../skills/cleanup/scripts/queue.js'
const api = () => require(path)
const branch = {name:'topic',group:'app#topic',provider:'git',kind:'remote-branch',default:'main',
  status:'ready',reason:'ok',project:'team/app',path:'/repo',bytes:0,savings:0,volume:'',
  action:'remove-remote',id:'a'.repeat(20),ahead:0,policy_available:true}
const local = {...branch,kind:'local-branch',id:'b'.repeat(20),action:'remove-local'}
const held = {name:'large',path:'/art/large',provider:'disk',kind:'cache',group:'art',status:'keep',
  bytes:8192,savings:0,volume:'A',action:'',reason:'Busy',id:'c'.repeat(20)}
const report = {partial:false,github:true,remote:true,profile:'/tmp/$evil; true',items:[local,branch,held]}

test('imported queue snapshots cannot offer preview or completion commands',()=>{
  const {selection,guidance}=api()
  const imported={...report,advisory:true}
  assert.equal(selection(imported).eligible(branch),false)
  assert.equal(guidance(imported,{...held,owner_eligible:true,status:'investigate'}),'')
})

test('allocation slices match their filters, excluding duplicate and retirement estimates',()=>{
  const {groups,totals} = api()
  const items = [held,{...held,volume:'B',bytes:2048},{...held,kind:'task',bytes:10},
    {...held,kind:'duplicate',volume:'',bytes:0,duplicate_bytes:4096},
    {...held,kind:'retire',bytes:0,savings:4096},local,branch]
  const stats = totals(items)
  assert.deepEqual([...stats.allocation],[['cache',10240],['task',10]])
  assert.equal(stats.local,1)
  assert.equal(stats.branches,2)
  assert.equal(groups(items,{view:'branches'}).flatMap(group=>group.rows).length,2)
  for (const [category,bytes] of stats.allocation) {
    assert.equal(groups(items,{view:'allocated-'+category}).reduce((sum,g)=>sum+g.bytes,0),bytes)
  }
  assert.deepEqual([...totals([]).allocation],[])
})

test('filter before grouping and keep duplicate estimates out of volume totals',()=>{
  const dup = {...held,kind:'duplicate',bytes:0,paths:['/art/large','/other/match'],duplicate_bytes:8192}
  const ready = {...held,group:'run',status:'ready',volume:'B',bytes:32,savings:32}
  const items = [...report.items,dup,ready]
  const {groups,totals} = api()
  const all = groups(items,{})
  assert.deepEqual(all.map(g=>g.key),['run','app#topic','art'])
  assert.equal(all[1].rows.length,2)
  assert.deepEqual(groups(items,{query:'MATCH'})[0].rows,[dup])
  assert.deepEqual(groups(items,{volume:'A',status:'keep',view:'duplicate'})[0].rows,[dup])
  assert.equal(groups(items,{volume:'B',status:'keep'}).length,0)
  assert.deepEqual(totals(items).volumes.get('A'),{bytes:8192,savings:0})
  assert.deepEqual(totals(items).volumes.get('B'),{bytes:32,savings:32})
  assert.equal(totals(items).branches,2)
})

test('non-default containment is independent of PR evidence, rules and action eligibility',()=>{
  const {groups,totals} = api()
  const merged = {...branch,status:'unknown',policy_available:false,history:'PR merged (#22)'}
  const unique = {...merged,name:'work',ahead:1,history:'Unique commits'}
  const items = [local,{...branch,name:'main'},merged,unique,{...branch,ahead:undefined}]
  assert.deepEqual(groups(items,{view:'contained'})[0].rows,[merged])
  assert.deepEqual(groups(items,{view:'unique'})[0].rows,[unique])
  assert.equal(totals(items).unknownRules.size,1)
  assert.deepEqual(totals(items).remote,{contained:1,unique:1,unverified:1})
})

test('GitHub auto-delete checks are separate from branch counts and filters',()=>{
  const {groups,totals} = api()
  const settings = [true,false,null].map((value,i)=>({...held,provider:'git',kind:'github-auto-delete',
    group:'project'+i,delete_branch_on_merge:value}))
  const items = [branch,...settings]
  assert.deepEqual(totals(items).autoDelete,{enabled:1,disabled:1,unknown:1})
  assert.equal(totals(items).branches,1)
  assert.equal(groups(items,{view:'github-auto-delete'}).length,3)
})

test('preview selection is initially empty, independent by action and never interpolates paths',()=>{
  const selection = api().selection(report)
  assert.deepEqual(selection.commands(),[])
  selection.toggle(branch,true)
  selection.toggle(local,true)
  assert.equal(selection.commands().length,2)
  selection.toggle(branch,false)
  assert.deepEqual(selection.commands(),[
    'python3 -B "$CLI" queue preview --profile "$PROFILE" --github --remote --action remove-local --id bbbbbbbbbbbbbbbbbbbb'
  ])
})

test('no preview for forged actions, ids, advisory or incomplete results, or missing remote scope',()=>{
  const {selection} = api()
  for(const override of [{remote:false},{github:false},{partial:true}]) {
    const basket = selection({...report,...override})
    basket.toggle(branch,true)
    assert.deepEqual(basket.commands(),[])
  }
  for(const row of [held,{...branch,status:'unknown'},{...branch,action:'remove-local; whoami'},
    {...branch,id:'a'.repeat(20)+'\nwhoami'},{...branch,action:'__proto__'}]){
    const basket = selection({...report,items:[row]})
    basket.toggle(row,true)
    assert.deepEqual(basket.commands(),[])
  }
})

test('a deferred result stays findable but sorts after current findings',()=>{
  const {groups} = api()
  const deferred = {...local,deferred_until:234567,change:'unchanged'}
  const items = [deferred,{...held,change:'changed'}]
  assert.deepEqual(groups(items,{}).map(g=>g.key),['art','app#topic'])
  assert.deepEqual(groups(items,{change:'deferred'})[0].rows,[deferred])
  assert.deepEqual(groups(items,{change:'recent'}).map(g=>g.key),['art'])
})

test('new and changed findings lead across statuses, then savings order groups and their rows',()=>{
  const {groups} = api()
  const large = {...held,status:'ready',change:'unchanged',savings:8192}
  const small = {...held,group:'small',status:'investigate',change:'changed',bytes:8}
  const previous = {...large,group:'mixed',bytes:128,savings:128}
  const fresh = {...small,group:'mixed',status:'ready',change:'new'}
  const changed = {...fresh,status:'keep',change:'changed',savings:4}
  const deferred = {...large,group:'later',deferred_until:234567}
  const result = groups([large,small,previous,fresh,changed,deferred],{})
  assert.deepEqual(result.map(g=>g.key),['mixed','small','art','later'])
  assert.deepEqual(result[0].rows,[changed,fresh,previous])
})

test('overall savings also reflect credits with no identified volume, separately from allocations',()=>{
  const {totals} = api()
  assert.equal(totals([{...held,volume:'',savings:4096}]).savings,4096)
})

test('owner guidance uses a checked ID and never selects an action',()=>{
  const {guidance,selection} = api()
  const row = {...held,kind:'worktree',status:'investigate',owner_eligible:true}
  assert.match(guidance(report,row), /queue complete --profile "\$PROFILE" --github --remote --id c{20}/)
  assert.match(guidance(report,{...row,kind:'cache'}), /queue complete/)
  assert.match(guidance({...report,multica_live:true},row), /--github --remote --multica-live --id/)
  assert.equal(guidance(report,{...row,id:'x; echo'}),'')
  assert.equal(guidance({...report,partial:true},row),'')
  assert.equal(guidance(report,{...row,status:'ready',action:'remove-worktree'}),'')
  assert.match(guidance(report,{...held,kind:'worktree',reason:'Dirty, untracked or ignored files present'}),/rescan/i)
  assert.deepEqual(selection({...report,items:[row]}).commands(),[])
})

test('cache review and overlapping duplicate estimates stay separate from savings',()=>{
  const {totals,groups} = api()
  const rows = [{...held,status:'investigate',kind:'older-package'},
    {...held,kind:'duplicate',bytes:0,volume:'',duplicate_bytes:2048},
    {...held,kind:'cache-review'}]
  const stats = totals(rows)
  assert.equal(stats.cacheReview,8192)
  assert.equal(stats.duplicateBytes,2048)
  assert.equal(stats.savings,0)
  assert.equal(groups(rows,{view:'cache-review'})[0].rows.length,1)
})

test('review keeps scan order, separates volumes and never credits an archive',()=>{
  const entry={id:held.id,filesystem_id:'one',allocated:120,logical:256,eligible:0,shared:0,
    sharing_unknown:true,decision:'held',holds:['writer'],receipts:['archive-only']}
  const data={...report,advisory:true,review:[entry,{...entry,id:branch.id,filesystem_id:'two'}]}
  const view=api().storageReview(data,'one')
  assert.equal(view.reclaimed, 0)
  assert.deepEqual(view.rows,[entry])
  assert.equal(view.allocated,120)
  assert.equal(view.eligible,0)
  assert.equal(api().selection(data).eligible(branch),false)
})

test('reject invalid new review data in imported queue snapshots',()=>{
  const dashboard=require('../dashboard')
  const data={...report,version:1,scanned_at:1234,protected_paths:[],protected_branches:[],sources:{}}
  for (const review of [{},[null],[{id:held.id,eligible:-1}]]){
    assert.throws(()=>dashboard.queueDashboard(JSON.stringify({...data,review})),/Invalid queue snapshot/)
  }
})

test('each review decision paginates under its own heading',()=>{
  const el=(tag,text)=>({tag,text,children:[],
    append(child){child.parent=this;this.children.push(child)},
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(c=>c!==this)}})
  const target=el('div')
  const entries=['eligible','held'].flatMap(decision=>
    Array.from({length:7},(_,i)=>({decision,id:decision+i})))
  api().reviewPages(target,entries,el,row=>el('details',row.id))
  const [eligibleGroup,heldGroup]=target.children
  assert.match(eligibleGroup.children[0].text,/Eligible/)
  assert.match(heldGroup.children[0].text,/Held/)
  const ids=group=>group.children.filter(child=>child.tag==='details').map(child=>child.text)
  assert.equal(ids(eligibleGroup).length,6)
  eligibleGroup.children.at(-1).onclick()
  assert.deepEqual(ids(eligibleGroup),entries.slice(0,7).map(r=>r.id))
  assert.equal(ids(heldGroup).length,6)
  heldGroup.children.at(-1).onclick()
  assert.deepEqual(ids(heldGroup),entries.slice(7).map(r=>r.id))
  assert.equal(target.children.length,2)
})

test('receipt summaries stay inert and require typed restore instructions',()=>{
  const dashboard=require('../dashboard.js')
  const data={...report,version:1,scanned_at:1,protected_paths:[],protected_branches:[],sources:{},totals:{branches:2,savings:0,volumes:{}}}
  const receipt={receipt_id:'d'.repeat(64),action:'retire-cache-file',states:['complete'],
    restore_steps:['Restore synthetic file'],confirmed_reclaimed:null}
  assert.throws(()=>dashboard.queueDashboard(JSON.stringify({...data,receipts:[{...receipt,restore_steps:3}]})),
    /Invalid queue snapshot/)
  assert.match(dashboard.queueDashboard(JSON.stringify({...data,receipts:[receipt]})),/Restore synthetic file/)
})

test('cache previews retain live evidence and reject untyped offers',()=>{
  const typed={...held,kind:'cache-review',action:'retire-cache-file',status:'ready',cache_verified:true}
  const select=api().selection({...report,multica_live:true})
  select.toggle(typed,true)
  assert.match(select.commands()[0],/--multica-live --action retire-cache-file/)
  assert.equal(select.eligible({...typed,kind:'cache'}),false)
  assert.equal(select.eligible({...typed,cache_verified:false}),false)
})

test('capacity dashboard shows the limiting volume, baseline and reuse without any action',()=>{
  const dashboard=require('../dashboard')
  const capacity={assumption:'All writes overlap',limiting_volume:'work',redundant_clone:true,
    volumes:{work:{writes:{build:500},free:1000,headroom:200,available:800,reserved:400,
      required:900,shortfall:100,status:'insufficient',stale:['job'],reusable:500,allocated:null,sharing_unknown:true}}}
  const lines=api().capacityLines(capacity).join(' ')
  for (const part of [/Limiting volume.*work/,/overlap/,/900 required/,/100 shortfall/,/build 500/,
    /500.*read-only/,/stale.*job/i,/redundant clone/i,/owner.*milestone/,/outside source/,/delivery.*writers/])
    assert.match(lines,part)
  const data={...report,version:1,items:[],scanned_at:1,protected_paths:[],protected_branches:[],sources:{},capacity}
  assert.match(dashboard.queueDashboard(JSON.stringify(data)),/All writes overlap/)
  assert.throws(()=>dashboard.queueDashboard(JSON.stringify({...data,capacity:{...capacity,volumes:{work:null}}})),
    /Invalid queue snapshot/)
})

test('an obsolete volume still shows stale reservations when only the current volume has requested writes',()=>{
  const current={writes:{build:500},free:1000,headroom:200,available:800,reserved:0,
    required:500,shortfall:0,status:'fits',stale:[],reusable:0,allocated:null,sharing_unknown:true}
  const obsolete={...current,writes:{build:0},free:null,headroom:null,available:null,reserved:400,
    required:400,shortfall:null,status:'unknown',stale:['expired']}
  const capacity={assumption:'All writes overlap',limiting_volume:'current',redundant_clone:false,
    volumes:{current,obsolete}}
  const lines=api().capacityLines(capacity).join(' ')
  assert.match(lines,/current · fits.*obsolete · unknown.*400 reserved.*400 required.*build 0.*Stale.*expired/)
  const data={...report,version:1,items:[],partial:true,scanned_at:1,protected_paths:[],protected_branches:[],
    sources:{},capacity}
  assert.match(require('../dashboard').queueDashboard(JSON.stringify(data)),/"obsolete"/)
})

test('Multica summary keeps unknown evidence visible and rejects impossible match counts',()=>{
  const {queueDashboard}=require('../dashboard')
  const summary={runs:900,issues:90,unverified_paths:20,nominated:3,matching:2,shallow:1,
    field_gaps:{missing_runtime_host:900}}
  const data={...report,version:1,items:[],partial:true,scanned_at:1,protected_paths:[],protected_branches:[],
    sources:{worker:{error:'Incomplete evidence',summary}}}
  const view=()=>queueDashboard(JSON.stringify(data))
  assert.match(view(),/missing_runtime_host/)
  data.sources.worker.release={state:'verified',issued:1,expires:901,batch:'a'.repeat(64)}
  assert.match(view(),/Worker owner signature verified at scan/)
  data.sources.worker.release.state='reviewed'
  assert.match(view(),/Awaiting owner confirmation/)
  data.sources.worker.release.state='confirmed'
  assert.match(view(),/Owner confirmed the worker release/)
  data.sources.worker.release.expires=902
  assert.throws(view,/Invalid queue snapshot/)
  delete data.sources.worker.release
  summary.matching=4
  assert.throws(view,/Invalid queue snapshot/)
  summary.matching=2
  summary.field_gaps={missing_runtime_host:'unknown'}
  assert.throws(view,/Invalid queue snapshot/)
})

test('directory restore previews keep destination choices in ID order and do not interpolate report paths', () => {
  const basket = api().selection(report)
  const first = {...held, status:'ready', provider:'archive', action:'restore-directory', format:'directory-v1'}
  const second = {...first, id:'d'.repeat(20), path:'/private/$(unexpected)'}
  basket.toggle(first, true)
  basket.toggle(second, true)
  basket.toggle({...second, id:'e'.repeat(20), provider:'disk'}, true)
  assert.deepEqual(basket.commands(), [
    'python3 -B "$CLI" queue preview --profile "$PROFILE" --github --remote --action restore-directory'+
    ' --id '+first.id+' --id '+second.id+' --destination "$DESTINATION_1" --destination "$DESTINATION_2"'
  ])
})

test('pressure separates builder estimates from volume changes and warns about online workers',()=>{
  assert.ok(api().pressureLines({claim_warning:"Check --claim-volume"}).includes("Check --claim-volume"))
  const lines=api().pressureLines({
    volume_pressure:[{filesystem_id:'disk', free_bytes:877395968,claim_min_bytes:5368709120,
      below_claim_minimum:true,claim_shortfall_bytes:4491313152,target_bytes:8589934592,headroom_bytes:-7712538624,shortfall_bytes:7712538624,free_delta_bytes:-1024}],
    system_caches:[{provider:'Docker builder',bytes:4700000000,filesystem_id:'disk',reason:'estimate'}],
    ticket_groups:[{ticket:'IT-506',checkouts:370,verified_restores:2,pins:3,shared_objects:null,
      filesystem_id:'disk',shared_bytes:0,allocated_bytes:1024,dependency_edges:1,source:'worker'}]
  }).join(' ')
  assert.match(lines,/4.70 GB/)
  assert.match(lines,/4.38 GiB/)
  assert.match(lines,/5.00 GiB/)
  assert.match(lines,/online/)
  assert.match(lines,/4491313152 bytes/)
  assert.match(lines,/IT-506/)
  assert.match(lines,/2\/370/)
  assert.match(lines,/-1024/)
})
