'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const {buildPlan, preview} = require('../plan')
const {approvalRows} = require('../approval')

function sample(count = 2) {
  const root = {group:3, files:count, skipped:0, other:0, bytes:count, children:[]}
  for (let i = 0; i < count; i++) {
    root.children.push({name:'private-' + i, parent:root, group:2, bytes:1, newest:0, children:[]})
  }
  const index = {root, categories:[[], [], root.children], options:{staleDays:14}}
  const plan = buildPlan(index, [count,count,0,0,0,count,0], 30 * 86400000)
  return preview(plan, root.children.map((_, i) => count - i))
}

function inspect(input) {
  const rows = approvalRows(input)
  assert.ok(rows.length && rows.length <= 120)
  for (const row of rows) {
    assert.deepEqual(Object.keys(row).sort(), ['description','icon','label','tooltip'])
    assert.equal(row.description, 'Blocked')
    assert.ok(Object.isFrozen(row))
    for (const value of Object.values(row)) {
      assert.equal(typeof value, 'string')
      assert.ok(value.length < 160)
      assert.doesNotMatch(value, /private-|command:|[\r\n]/)
    }
  }
  return rows
}

test('real plan picks explain every gap independently and never authorize', () => {
  const input = sample()
  const rows = inspect(input)
  for (const id of [1,2]) {
    const gaps = rows.filter(r => r.label.startsWith('Item ' + id + ' · ')).map(r => r.tooltip).join(' ')
    for (const check of ['expiry','Imported','Git','Ownership','open-file','ACLs','exclusive',
      'quarantine','restore','rollback','file identity','exact picks','separate manual confirmation']) {
      assert.ok(gaps.includes(check), check)
    }
  }
  assert.deepEqual(approvalRows(input), rows)
  assert.deepEqual(inspect(JSON.parse(JSON.stringify(input))), rows)
})

test('invalid, missing, inconsistent and duplicate picks reject the entire selection', () => {
  const p = sample()
  const [a,b] = p.selected
  for (const input of [null, undefined, {}, {...p, eligible:undefined}, {...p, eligible:true},
    {...p, bytes:3}, {...p, count:1}, {...p, selected:[a,a]}, {...p, selected:[b,a]},
    {...p, selected:[a,undefined]}, {...p, selected:[a,{...b, id:Infinity}]},
    {...p, selected:[a,{...b, bytes:-1}]}]) {
    assert.match(inspect(input)[0].label, /Invalid or expired/)
  }
})

test('forbidden flags, missing evidence and asserted approvals stay blocked', () => {
  const p = sample(1)
  const pick = p.selected[0]
  for (const key of ['shared','protected','remote','active','expired','imported']) {
    assert.match(inspect({...p,[key]:true})[0].label, /Excluded/)
    assert.match(inspect({...p,selected:[{...pick,[key]:true}]})[0].label, /Excluded/)
  }
  for (const changes of [{status:'protected'}, {eligible:undefined}, {selectable:false}]) {
    assert.match(inspect({...p,selected:[{...pick,...changes}]})[0].label, /Excluded/)
  }
  assert.deepEqual(inspect({...p, approved:true, verified:true, active:false}), inspect(p))
})

test('empty and oversized picks never imply partial approval', () => {
  assert.match(inspect(sample(0))[0].label, /No items/)
  assert.equal(inspect(sample(10)).length, 110)
  assert.match(inspect(sample(11))[0].label, /too large/)
})

test('no accessors, proxy traps or supplied labels reach the view', () => {
  const p = sample(1)
  const trap = () => assert.fail('unexpected access')
  inspect({get selected() { return trap() }})
  inspect({...p, selected:new Proxy([], {get:trap})})
  inspect({...p, selected:[{...p.selected[0], path:'command:private-', get reason() { return trap() }}]})
})
