'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {offlineRows} = require('../offline')

const now = Math.floor(Date.now() / 1000)
const notice = {
  advisory:true, authorizes_changes:false,
  warning:'Advisory only. Reports may be stale or incomplete. They cannot prove freshness, absence or ownership and cannot authorize any action.'
}
const run = {alias:'build', count:3, bytes:128, hold:false}
const shared = {schema:1, host:'a'.repeat(32), project:'demo', at:now, runs:[run]}
const counts = {protected:1, unknown:0, local_work:0, missing:0, review:0}
const totals = {counts, measured:1, logical_bytes:128, allocated_bytes:null}
const report = {version:1, advisory:true, errors:[], runner:'runner-1', references:1, observed:now, totals}
const task = {
  agent:'agent', task:'private', path:'secret', runtime:'local', session:'private', issue:'private',
  status:'running', activity:now, pending:false, retry:false, handoff:false, hold:false, review_open:false, retained:false
}
const page = {agent:'agent', before:null, next:null, ok:true, snapshot:'private', rows:[task]}
const snapshot = {
  version:1, cli:'0.16.0', snapshot:'private', runtimes:{local:'runner-2'}, expected:{agent:['private']},
  fresh:true, online:true, roster_complete:true, lifecycle_complete:true, pages:[page]
}

function view(data) {
  const rows = offlineRows(typeof data === 'string' ? data : JSON.stringify(data))
  assert.match(rows[0].label, /no changes authorized/)
  for (const r of rows) {
    assert.deepEqual(Object.keys(r), ['label','description'])
    for (const s of Object.values(r)) {
      assert.equal(typeof s, 'string')
      assert.ok(s.length < 256)
      assert.doesNotMatch(s, /secret|private|command:|\$\(|[\r\n\u202e]/)
    }
  }
  return rows.map(r => r.label + ' ' + r.description).join('\n')
}

function invalid(data) {
  assert.match(view(data), /Invalid, duplicate/)
}

test('shared export, legacy snapshot and list retain host provenance and holds', () => {
  assert.match(view(shared), /legacy/)
  const other = {...shared, ...notice, host:'b'.repeat(32), runs:[{...run, hold:true}]}
  const result = view({...notice, reports:[{...shared, ...notice}, other]})
  assert.match(result, /demo \/ a{32}/)
  assert.match(result, /demo \/ b{32}/)
  assert.match(result, /3 files · 128 bytes/)
  assert.match(result, /Held · protected/)
  assert.match(view({...notice, reports:[]}), /0 reports · coverage unverified/)
})

test('shared age boundary is inclusive, future timestamps are flagged', t => {
  t.mock.method(Date, 'now', () => now * 1000)
  assert.match(view({...shared, at:now-900}), /Within 15 minutes, unverified/)
  assert.match(view({...shared, at:now-901}), /Stale/)
  assert.match(view({...shared, at:now+1}), /Future timestamp/)
})

test('duplicate host reports, aliases and escaped JSON keys are refused', () => {
  invalid({...notice, reports:[shared,shared]})
  invalid({...shared, runs:[run,run]})
  invalid(JSON.stringify(shared).replace('"bytes"', '"by\\u0074es":42,"bytes"'))
})

test('invalid notice, aliases, counts, schema and host cannot supply display text', () => {
  for (const change of [{...notice, authorizes_changes:true}, {...notice, warning:'secret'},
    {schema:2}, {project:'$(check)'}, {host:'secret'}, {runs:[]}, {runs:Array(257).fill(run)}]) {
    invalid({...shared,...change})
  }
  for (const change of [{alias:'command:secret'}, {hold:0}, {bytes:-1}, {count:2**53}, {command:'secret'}]) {
    invalid({...shared, runs:[{...run,...change}]})
  }
  invalid(JSON.stringify(shared).replace('128','128.000000000000001'))
})

test('malformed, deeply nested and oversized input fails closed', () => {
  for (const text of [null, '', '[]', '{}', 'true', '{', '[[['.repeat(50), '['.repeat(20)+']'.repeat(20),
    ' '.repeat(65536)+JSON.stringify(shared), ' '.repeat(262144)+JSON.stringify(report)]) invalid(text)
  assert.equal(offlineRows({}).length, 2)
})

test('bounded display explicitly marks omitted rows', () => {
  const runs = Array.from({length:256}, (_,i) => ({...run, alias:'r'+i}))
  const data = {...notice, reports:[{...shared,runs}, {...shared,project:'other'}]}
  assert.match(view(data), /Partial display/)
  assert.equal(offlineRows(JSON.stringify(data)).length, 258)
})

test('task snapshot summarizes ownership and activity without task identifiers', () => {
  assert.match(view(snapshot), /runner-2[\s\S]*Reported fresh, unverified.*\nTasks 1 of 1 expected · 1 in flight/)
  assert.match(view({...snapshot, fresh:false, pages:[]}), /Stale Partial coverage\nTasks 0 of 1/)
  assert.match(view({...snapshot, runtimes:{local:'secret'}}), /Host alias unknown/)
  assert.match(view({...snapshot, online:false}), /Partial coverage/)
})

test('incomplete cursor chains and inconsistent snapshot provenance are visible', () => {
  for (const change of [{next:'more'}, {ok:false}, {snapshot:'other'}]) {
    assert.match(view({...snapshot, pages:[{...page,...change}]}), /Partial coverage/)
  }
  invalid({...snapshot, pages:[page,page]})
  invalid({...snapshot, pages:[{...page, rows:[task,task]}]})
  invalid({...snapshot, expected:{agent:['private'], other:['private']}})
  invalid({...snapshot, runtimes:{local:'runner-1', second:'runner-2'}})
})

test('runner projections retain reported times, null sizes and positional aliases', () => {
  const reports = Array.from({length:4}, (_,i) => ({...report, runner:'runner-'+(i+1)}))
  assert.match(view(reports), /runner-4 .*Freshness unknown/)
  assert.match(view([report]), /Partial coverage/)
  assert.match(view(report), /128 logical bytes · unknown allocated bytes/)
  invalid([report,report])
  invalid(reports.reverse())
  assert.match(view({...report, runner:null}), /Unknown runner/)
})

test('combined output with unavailable runners never forwards totals or imported strings for those runners', () => {
  const data = {version:1, advisory:true, errors:['secret'], totals:null, runners:[
    {...report, alias:'runner-1', coverage:'reported'},
    {alias:'runner-2', coverage:'unknown', totals:null}
  ]}
  assert.match(view(data), /Partial coverage[\s\S]*runner-2 Coverage unknown · totals withheld/)
  assert.doesNotMatch(view({...report, errors:['secret']}), /128 logical/)
  assert.match(view({version:1, advisory:true, errors:['unsupported_or_invalid']}), /inventory unavailable/)
  assert.match(view({...report, command:'command:secret', warning:'secret', workspaces:[task]}), /runner-1/)
})

test('impossible measurements and false advisory claims are refused', () => {
  invalid({...report, advisory:false})
  invalid({...report, authorizes_changes:true})
  invalid({...report, references:0})
  for (const change of [{measured:2}, {logical_bytes:null}, {allocated_bytes:false}, {counts:{}}]) {
    invalid({...report, totals:{...totals,...change}})
  }
})


test('shared task storage stays protected and unavailable lifecycle evidence is visible', () => {
  assert.match(view({...snapshot, storage:'shared', lifecycle_complete:false}), /Shared or unknown · protected\n.*Partial/)
  invalid(JSON.stringify(shared).replace('128', '128e0'))
})

test('project review is optional and never enables selection on a partial import',()=>{
  const {projectReview,selection} = require('../../skills/cleanup/scripts/queue')
  const historical = {version:1,items:[]}
  assert.equal(projectReview(historical),null)
  const injected = {...historical,partial:true,advisory:true,
    items:[{id:'a'.repeat(20),status:'ready',action:'quarantine'}],
    storage_review:{version:1,rows:[{finding_id:'a'.repeat(20),action:'quarantine',disposition:'ready'}],volumes:[]}}
  const basket = selection(injected)
  basket.toggle(injected.items[0],true)
  assert.deepEqual(basket.commands('/unsafe'),[])
})

test('offline monitor shows unknown growth, volume pressure and redacted transitions',()=>{
  const {monitorLines} = require('../../skills/cleanup/scripts/queue.js')
  const view = monitorLines({
    status:'warning', last_observation:now, coverage:{complete:true,reason:''},
    projects:[{project:'build',allocated_bytes:4096,growth_bytes:4096,reason:'filesystem_changed',elapsed_seconds:60}],
    volumes:[{id:'abcdeffedcba',free_bytes:1024,free_delta_bytes:-4096,reason:'',elapsed_seconds:60}],
    alerts:[{kind:'free',subject:'abcdeffedcba',active:true,event:'raised',path:'/private/source'}],
    retention:[{family:'demo',working_build:'last-working',reasons:['last_working_build']}]
  }, value=>value+' bytes', value=>String(value))
  assert.match(view.projects[0],/Growth unknown/)
  assert.doesNotMatch(view.projects[0],/\+4096/)
  assert.match(view.volumes[0],/−4096 bytes.*60 s/)
  assert.match(view.alerts[0],/abcdeffedcba/)
  assert.doesNotMatch(view.alerts[0],/private\/source/)
  assert.match(view.retention[0],/last-working/)
})
