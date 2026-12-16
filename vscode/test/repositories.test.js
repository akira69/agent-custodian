'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const {Inventory} = require('../dist/inventory')
const {repositoryRows} = require('../dist/repositories')

function fixture() {
  const index = new Inventory('synthetic')
  index.repositories = []
  const enter = (name,parent)=>index.enter(name,{dev:1n,ino:2n,mtimeMs:0n},3,parent)
  const root = enter('selected')
  return {index,root,enter}
}

test('empty, legacy and partial inventories do not assert absence',()=>{
  const {index,root} = fixture()
  assert.match(repositoryRows(index)[0].label,/No .* hints recorded/)
  delete index.repositories
  root.skipped = 1
  assert.deepEqual(repositoryRows(index).slice(0,2).map(r=>r.label),
    ['Partial scan','.git marker inventory unavailable'])
})

test('root marker cannot establish Git state or authorize an action',()=>{
  const {index,root} = fixture()
  index.repositories.push(root)
  root.skipped = 1
  const [,row] = repositoryRows(index)
  assert.equal(row.label,'Selected folder')
  assert.match(row.description,/\.git marker/)
  const details = row.children()
  assert.match(details[0].description,/partial/)
  for (const key of ['Registration','Ownership','Active','Tracked','branches','Merge','remote','Locks']) {
    assert.equal(details.find(d=>d.label.includes(key)).description,'Unknown')
  }
  assert.equal(details.at(-1).label,'Cleanup blocked')
  for (const item of [row,...details]) assert.ok(!item.command && !item.dir)
})

test('combine overlapping evidence by identity and keep same-name folders distinct',()=>{
  const {index,root,enter} = fixture()
  const a = enter('topic',enter('project.worktrees',root))
  const b = enter('topic',enter('workspaces',root))
  b.bytes = 42
  index.repositories.push(a,a)
  Object.freeze(index.worktrees)
  const rows = repositoryRows(index)
  assert.deepEqual(rows.map(r=>r.label),[path.join('workspaces','topic'),path.join('project.worktrees','topic')])
  assert.doesNotMatch(rows[0].description,/\.git/)
  assert.match(rows[1].description,/\.git marker.*Possible worktree/)
  assert.equal(rows[0].children()[0].description,'42 bytes')
})

test('administrative worktree names stay tentative and labels stay local',()=>{
  const {index,root,enter} = fixture()
  enter('x\n\u202ey',enter('worktrees',enter('.git',root)))
  index.repositories.push(fixture().root)
  const rows = repositoryRows(index)
  assert.equal(rows.length,1)
  assert.match(rows[0].description,/Possible worktree metadata/)
  assert.doesNotMatch(rows[0].label,/selected|\n|\u202e/)
})

test('page large marker inventories without reordering scanner records',()=>{
  const {index,root,enter} = fixture()
  for (let i=0;i<101;i++) {
    const dir = enter(String(i),root)
    dir.bytes = i
    index.repositories.push(dir)
  }
  const rows = repositoryRows(index)
  assert.equal(rows.length,51)
  assert.equal(rows[0].label,'100')
  assert.deepEqual(rows[50].children()[50].children().map(r=>r.label),['0'])
  assert.equal(index.repositories[0].name,'0')
})
