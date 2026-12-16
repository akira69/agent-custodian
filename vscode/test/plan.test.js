'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const {Inventory} = require('../dist/inventory')
const {scan} = require('../dist/scanner')
const {buildPlan, preview} = require('../plan')

const now = Date.UTC(2026, 11, 16)
const cutoff = now - 14 * 86400000
const stat = {dev:1n, ino:1n, mtimeMs:BigInt(cutoff), nlink:1n}

function fixture() {
  const index = new Inventory('fixture')
  const root = index.enter('fixture', stat, 3)
  const add = (name, group, bytes) => {
    const dir = index.enter(name, stat, group, root)
    index.file(dir, 'data', bytes, stat)
    index.finish(dir)
    return dir
  }
  const deps = add('node_modules', 0, 10)
  const build = add('build', 1, 20)
  const cache = add('.cache', 2, 30)
  const values = [3,3,0,10,20,30,0]
  return {index, root, deps, build, cache, values, plan: () => buildPlan(index, values, now)}
}

test('real scanner counts only outer roots, ordered by category and relative path', async t => {
  const folder = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'custodian-plan-')))
  t.after(() => fs.rmSync(folder, {recursive:true, force:true}))
  const files = ['z/node_modules/dist/a','a/vendor/b','target/c','.cache/d','archive.zip']
  files.forEach((file,i) => {
    const name = path.join(folder, file)
    fs.mkdirSync(path.dirname(name), {recursive:true})
    fs.writeFileSync(name, Buffer.alloc(2 ** i))
  })
  const index = new Inventory(folder)
  const values = await scan(folder, async () => true, new AbortController().signal, 30000, undefined, index)
  const plan = buildPlan(index, values, Date.now() + 15 * 86400000)
  assert.deepEqual(plan.groups.map(g => [g.category,g.bytes]), [
    ['Dependencies',3], ['Build output',4], ['Caches',8]])
  const result = preview(plan, [4,2,3,1])
  assert.deepEqual(result.selected.map(r => [r.id,r.path]), [
    [1,'a/vendor'],[2,'z/node_modules'],[3,'target'],[4,'.cache']])
  assert.equal(result.bytes, 15)
  assert.equal(plan.otherBytes, 16)
  assert.equal(result.bytes + plan.otherBytes, plan.bytes)
  assert.deepEqual(files.map(f => fs.readFileSync(path.join(folder,f)).length), [1,2,4,8,16])
})

test('empty selection, cutoff and decisions remain investigation only', () => {
  const plan = fixture().plan()
  assert.equal(preview(plan, []).bytes, 0)
  const result = preview(plan, [1,3])
  assert.equal(result.count, 2)
  assert.equal(result.bytes, 40)
  assert.equal(result.eligible, false)
  assert.ok(result.selected.every(row => row.status === 'decision' && !row.eligible && row.reason))
  assert.match(plan.checks.join(' '), /Git.*unavailable/)
  assert.match(plan.checks.join(' '), /Process.*unavailable/)
})

test('rejects malformed, duplicate, absent and mixed IDs atomically', () => {
  const plan = fixture().plan()
  for (const ids of [null, '1', {}, [1,1], [1,4], ['1'], [true], [0], [-1], [1.5], [NaN], Array(1)]) {
    assert.throws(() => preview(plan, ids))
  }
  assert.equal(preview(plan,[1]).bytes, 10)
})

test('detached frozen snapshots resist changed source and fabricated plans', () => {
  const f = fixture()
  const plan = f.plan()
  const result = preview(plan,[1])
  f.deps.bytes = 900
  assert.deepEqual(preview(plan,[1]), result)
  assert.throws(() => { result.selected[0].bytes = 100 })
  assert.throws(() => plan.groups[0].findings.pop())
  assert.throws(() => preview({...plan}, [1]))
  assert.doesNotThrow(() => JSON.stringify(plan))
})

test('protects ancestors, marked trees and sensitive contents', () => {
  for (const [target,key] of [['root','keep'],['root','protected'],['deps','containsProtected'],['deps','keep']]) {
    const f = fixture()
    f[target][key] = true
    const plan = f.plan()
    assert.equal(plan.groups[0].findings[0].status, 'protected')
    assert.throws(() => preview(plan,[2,1]), /Excluded/)
  }
})

test('explicit activity, recency and incomplete coverage have distinct exclusions', () => {
  const f = fixture()
  f.deps.active = true
  f.build.newest = cutoff + 1
  f.cache.skipped = f.root.skipped = f.values[2] = 1
  const plan = f.plan()
  assert.deepEqual(plan.groups.map(g => g.findings[0].status), ['active','recent','unavailable'])
  for (const id of [1,2,3]) assert.throws(() => preview(plan,[id]), /Excluded/)
  f.build.newest = NaN
  assert.throws(() => preview(f.plan(),[2]), /Excluded/)
})

test('rejects mismatched summaries and overlapping category inputs', () => {
  const f = fixture()
  assert.throws(() => buildPlan(f.index, [3,3,0,20,10,30,0]), /Category/)
  assert.throws(() => buildPlan(f.index, []), /totals/)
  f.index.categories[0].push(f.deps)
  assert.throws(f.plan, /Invalid/)
  const other = fixture()
  other.build.parent = other.deps
  assert.throws(other.plan, /Invalid inventory/)
})

test('activity below a category root excludes the whole pick but leaves siblings independent', () => {
  const f = fixture()
  const nested = f.index.enter('dist', stat, 0, f.deps)
  nested.active = true
  f.values[1]++
  const plan = f.plan()
  assert.throws(() => preview(plan, [1]), /Excluded/)
  assert.equal(preview(plan,[2]).bytes, 20)
})

test('empty inventory yields no implied picks', () => {
  const index = new Inventory('empty')
  index.enter('empty', stat, 3)
  const plan = buildPlan(index, Array(7).fill(0))
  assert.equal(preview(plan, []).count, 0)
  assert.throws(() => preview(plan,[1]), /Unknown/)
})
