'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { recoveryRows } = require('../recovery')

const record = {
  id: 'a'.repeat(32), kind: 'backup', state: 'quarantined', at: '2026-01-01T00:00:00.123456+00:00',
  path: '/fixture/source', project: 'Orchard', agent: 'Synthetic', hold: true,
  expires: '2026-01-31T00:00:00.123456+00:00'
}
const manifest = { ...record, product: 'agent-custodian', schema: 1,
  host_id: 'b'.repeat(32), plan_id: 'c'.repeat(24), files: {}, retention_days: 30 }
const event = { at: record.at, ok: false, item: { kind: 'branch', owner: 'Bot', repo: 'Demo', path: 'C:\\demo' } }
const rows = (data, query) => recoveryRows(JSON.stringify(data), query)

test('search CLI history by ID, date, kind, project, agent and outcome', () => {
  const data = {items: [record, {...record, kind: 'run', state: 'indexed', project: 'Other'}]}
  for (const term of [record.id, '2026-01', 'SYNTHETIC']) assert.equal(rows(data,term).length, 2)
  for (const term of ['backup',' orchard ','quarantined','held']) assert.equal(rows(data,term).length, 1)
  assert.deepEqual(rows(data,'missing'), [])
})

test('JSONL retains both outcomes across a torn event and ignores result text', () => {
  const text = JSON.stringify(event) + '\r\n{"item":\n' +
    JSON.stringify({...event, ok: true, result: 'hidden'}) + '\n'
  const list = recoveryRows(text)
  assert.match(list[0].label, /not-applied/)
  assert.match(list[0].tooltip, /Demo\nAgent: Bot/)
  assert.match(list[1].label, /Malformed/)
  assert.equal(list[2].label, 'branch · applied')
  assert.doesNotMatch(JSON.stringify(list), /hidden/)
  assert.match(rows({...event,ok:'false'})[0].label, /Malformed/)
})

test('holds and expiry are metadata only, including elapsed deadlines', () => {
  for (const kind of ['artifacts','backup','build-output','archive']) {
    const row = rows({...manifest,kind})[0]
    assert.match(row.description, /held · expiry 2026-01-31/)
    assert.match(row.tooltip, /purge eligibility unknown/)
  }
  assert.match(rows({...manifest,hold:false})[0].description, /no hold reported/)
  for (const expires of ['unknown','2026-02-30T00:00:00Z', null, record.at]) {
    assert.match(rows({...manifest,hold:'false',expires})[0].description, /hold unknown · expiry unknown/)
  }
})

test('raw and summarized interrupted phases require review', () => {
  for (const phase of ['preparing','verified']) {
    for (const data of [{...manifest,state:phase},{items:[{...record,state:'needs-review',phase}]}]) {
      const row = rows(data)[0]
      assert.equal(row.icon,'warning')
      assert.match(row.label,new RegExp('needs-review · phase ' + phase))
    }
  }
})

test('claims never establish liveness', () => {
  const id = record.id + '.json'
  for (const data of [['/fixture'],{items:[{id,state:'claimed',path:'/fixture'}]}]) {
    assert.match(rows(data)[0].label,/active or interrupted/)
    assert.match(rows(data)[0].tooltip,/fixture/)
  }
  assert.equal(rows({items:[{id,state:'unavailable'}]})[0].description,id)
  assert.match(rows(['/fixture',false])[0].label,/Malformed/)
})

test('worktree restore and run digests are reported without verification', () => {
  const tree = rows({...manifest,kind:'worktree',state:'restored',destination:'/alternate',
    git:{branch:'',head:'d'.repeat(40)}})[0]
  assert.match(tree.tooltip,/Destination: \/alternate/)
  assert.match(tree.tooltip,/Commit: d{40}/)
  assert.doesNotMatch(tree.description,/expiry/)
  const run = rows({...manifest,kind:'run',state:'archived',
    package:{receipt_sha256:'e'.repeat(64),sha256:'bad'}})[0]
  assert.match(run.tooltip,/sha256: unknown\nreceipt_sha256: e{64}/)
  assert.match(run.tooltip,/unverified/)
})

test('unknown schema, partial metadata and corrupt inputs stay visible', () => {
  for (const value of [null,42,{items:{}},{...manifest,schema:2},{...manifest,product:'other'}]) {
    assert.equal(rows(value)[0].icon,'warning')
  }
  assert.match(rows({...record,state:'safe',at:'invalid'})[0].label,/Incomplete.*unknown/)
  assert.match(rows({...manifest,host_id:null})[0].label,/Incomplete/)
  assert.match(recoveryRows('{','missing')[0].label,/warning/)
  assert.deepEqual(recoveryRows('  '),[])
})

test('only bounded plain text and fixed icons survive hostile fields', () => {
  const row = rows({...record,kind:'$(zap)\n\u202e', path:'x'.repeat(30000),
    command:'hidden',resourceUri:'hidden',children:[],tooltip:{isTrusted:true}})[0]
  assert.deepEqual(Object.keys(row).sort(),['description','icon','label','tooltip'])
  assert.doesNotMatch(row.label,/\$\(|\n|\u202e/)
  assert.ok(row.tooltip.length < 1024)
  assert.doesNotMatch(JSON.stringify(row),/hidden/)
})

test('input, search, processing and result limits are explicit', () => {
  assert.match(recoveryRows(' '.repeat(2097153))[0].label,/oversized/)
  assert.match(recoveryRows('{}','a'.repeat(257))[0].label,/oversized/)
  const items = Array(200).fill(record)
  assert.equal(rows({items:items.slice(0,100)})[99].icon, 'history')
  items.push({...record,agent:'Last'})
  assert.equal(rows({items},'Last').length,1)
  const result = rows({items})
  assert.equal(result.length,100)
  assert.match(result.at(-1).label,/Partial/)
  assert.match(rows({items:Array(5001).fill(null)},'absent').at(-1).label,/Partial/)
})

test('search includes the end of long paths without expanding displayed rows', () => {
  const path = 'project/'.repeat(32) + 'needle.txt'
  for (const data of [{items:[{...record,path}]}, {...event,item:{...event.item,path}}]) {
    const result = rows(data,'NEEDLE.TXT')
    assert.equal(result.length,1)
    assert.doesNotMatch(result[0].tooltip,/needle/i)
    assert.deepEqual(result,rows(data,'project'))
  }
})
