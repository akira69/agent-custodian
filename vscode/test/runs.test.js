'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const {Inventory} = require('../dist/inventory')
const {runRows} = require('../runs')

const now = Date.UTC(2026,11,16)
const day = 86400000
function fixture() {
  const index = new Inventory('private-root')
  index.scannedAt = now
  function add(parent,name,age=30) {
    const dir = index.enter(name,{mtimeMs:now-age*day,dev:1n,ino:1n},3,parent)
    dir.runMarkers = {ready:true,active:false,shared:false}
    return dir
  }
  const root = add(undefined,'agent-runs')
  const effort = add(root,'review')
  const rows = ()=>runRows(index).find(row=>row.label==='review').children()
  return {index,root,effort,add,rows}
}

test('retention is per effort, independent of scan order, with inclusive seven-day cutoff',()=>{
  const {index,root,effort,add,rows} = fixture()
  for (const age of [20,7,1,3]) add(effort,String(age),age)
  add(add(root,'other'),'only',100)
  const before = effort.children.slice()
  const [old,edge,first,second] = rows()
  assert.match(old.description,/Older .*unknown/)
  assert.match(edge.description,/Recent/)
  assert.doesNotMatch(edge.description,/Newest/)
  for (const row of [first,second]) assert.match(row.description,/Recent.*Newest/)
  assert.match(runRows(index).at(-1).children()[0].description,/Newest/)
  assert.deepEqual(effort.children,before)
})

test('nested changes and marker mtimes count, including ties at the second slot',()=>{
  const {index,effort,add,rows} = fixture()
  const run = add(effort,'a')
  const nested = add(run,'output')
  index.file(nested,'trace',4,{mtimeMs:now-day})
  index.finish(nested)
  const b = add(effort,'b')
  index.file(b,'.archive-ready',0,{mtimeMs:now-10*day})
  add(effort,'c',10)
  add(effort,'d',11)
  const result = rows()
  assert.match(result[0].description,/Recent/)
  for (const row of result.slice(0,3)) assert.match(row.description,/Newest/)
  assert.match(result[3].description,/Older/)
})

test('excluded siblings never consume either retention slot',()=>{
  const {effort,add,rows} = fixture()
  add(effort,'shared',1).runMarkers.shared = true
  add(add(effort,'pinned',1),'deep').keep = true
  add(add(effort,'busy',1),'deep').runMarkers.active = true
  add(effort,'partial',1).skipped = 1
  add(effort,'invalid',1).runMarkers.ready = 'invalid'
  add(effort,'incomplete',1).runMarkers.ready = false
  add(effort,'.hidden',1)
  add(effort,'hardlink',1).containsProtected = true
  add(effort,'old',40)
  add(effort,'older',50)
  const result = rows()
  const expected = [/\.shared/,/\.keep/,/\.active/,/Partial/,/Invalid/,/Missing/,/Hidden/,/Protected/,/Newest/,/Newest/]
  expected.forEach((reason,i)=>assert.match(result[i].description,reason))
  for (const row of result.slice(0,8)) assert.doesNotMatch(row.description,/Newest/)
})

test('ancestor and nested protections remain visible alongside missing evidence',()=>{
  const {index,root,effort,add,rows} = fixture()
  root.keep = true
  root.skipped = 1
  effort.runMarkers.shared = true
  const run = add(effort,'run')
  delete run.runMarkers
  add(run,'library.photoslibrary')
  for (const reason of [/\.keep/,/\.shared/,/unknown/,/Protected/]) assert.match(rows()[0].description,reason)
  assert.ok(runRows(index).some(row=>row.label.includes('Partial')))
})

test('unavailable clocks, marker hints and future dates cannot imply eligibility',()=>{
  const {index,effort,add,rows} = fixture()
  add(effort,'future',-1)
  add(effort,'unknown').runMarkers.shared = undefined
  assert.match(rows()[0].description,/Age unknown/)
  assert.match(rows()[1].description,/Marker evidence unknown/)
  delete index.scannedAt
  assert.ok(rows().every(row=>row.description.includes('Age unknown')))
})

test('legacy Inventory, absent scans, explicit effort and unrelated roots',()=>{
  assert.match(runRows()[0].label,/unavailable/)
  const index = new Inventory('private-root')
  const root = index.enter('work',{mtimeMs:now},3)
  index.enter('build',{mtimeMs:now},3,root)
  assert.match(runRows(index).at(-1).label,/No effort/)
  root.runEffort = true
  assert.match(runRows(index).at(-1).children()[0].description,/unknown/)
})

test('plain inert rows, bounded pages and no absolute inventory path',()=>{
  const {index,effort,add,rows} = fixture()
  for (let i=0;i<52;i++) add(effort,'$(check)\n\u202e'+i)
  const first = rows()
  assert.equal(first.length,51)
  assert.equal(first.at(-1).children().length,2)
  function verify(list) {
    for (const row of list) {
      assert.doesNotMatch(row.label,/\$\(|\n|\u202e/)
      assert.doesNotMatch(JSON.stringify(row),/private-root/)
      for (const key of Object.keys(row)) assert.ok(['label','description','tooltip','icon','children'].includes(key))
      if (row.children) verify(row.children())
    }
  }
  verify(runRows(index))
  assert.match(first[0].tooltip,/open files.*unavailable.*blocked/)
})

test('partial efforts disclose uncertain ranking and directories cannot certify readiness',()=>{
  const {effort,add,rows} = fixture()
  effort.skipped = 1
  add(add(effort,'invalid'),'.archive-ready')
  const [warning,run] = rows()
  assert.match(warning.label,/Partial effort/)
  assert.match(run.description,/Invalid/)
  assert.doesNotMatch(run.description,/Newest/)
})
