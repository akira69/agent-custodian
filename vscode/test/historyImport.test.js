'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const host = require('./host')
const { register } = require('../extension')
const review = require('../restoreReview')
const verifier = require('../verifyRecovery')

const manifest = {
  product:'agent-custodian', schema:1, id:'a'.repeat(32), nonce:'b'.repeat(32),
  host_id:'c'.repeat(32), plan_id:'d'.repeat(24), files:{}, permissions:{},
  at:'2026-01-01T00:00:00Z', expires:'2026-01-31T00:00:00Z', hold:true,
  path:'/private/original', destination:'command:private', kind:'backup',
  state:'needs-review', project:'Orchard'
}
const encode = JSON.stringify
function desktop(t) {
  const h = host(register)
  h.doc.uri.fsPath = '/fixture/manifest.json'
  h.doc.text = encode(manifest)
  h.api.window.showInputBox = async () => ''
  h.api.window.showOpenDialog = assert.fail
  const verify = t.mock.method(verifier, 'verifyRecovery', assert.fail)
  const restore = t.mock.method(review, 'restoreRows')
  t.after(() => assert.equal(verify.mock.callCount(), 0))
  return {
    ...h, calls:() => restore.mock.callCount(),
    history:h.commands['agentCustodian.importHistory'],
    offline:h.commands['agentCustodian.importInventory']
  }
}

test('selected manifest shows inert historical guidance only, then invalidates on edit', async t => {
  const h = desktop(t)
  assert.equal(h.reads(), 0)
  h.api.window.showInputBox = async () => ' orchard '
  await h.history('ignored')
  assert.equal(h.calls(), 1)
  const [root] = h.provider.getChildren()
  assert.equal(root.label, 'Recovery & History')
  const rows = h.provider.getChildren(root).map(h.provider.getTreeItem)
  assert.ok(rows.every(row => !row.command))
  const shown = JSON.stringify(rows)
  for (const phrase of ['Historical metadata only', 'restore, hold changes and purge blocked',
    'hold blocks purge', manifest.expires, 'interruption', 'NEW_PATH', 'Purge eligibility unknown']) {
    assert.ok(shown.includes(phrase), phrase)
  }
  assert.doesNotMatch(shown, /private|SHA-256 matches/)
  h.edit({document:h.doc})
  assert.deepEqual(h.labels(), [])
  h.api.window.showInputBox = async () => 'no match'
  await h.history()
  assert.equal(h.calls(), 1)
  assert.ok(h.labels().includes('1 warning(s) outside search results'))
})

test('lists, one-element exports, claims, summaries and JSONL retain history and filtering', async t => {
  const h = desktop(t)
  h.doc.text = encode({items:[manifest]})
  await h.history()
  assert.ok(h.labels().includes('backup · needs-review'))
  h.doc.text = encode({items:Array(110).fill(manifest)})
  await h.history()
  assert.ok(h.labels().at(-1).startsWith('Partial history'))
  h.doc.text = encode(['/fixture'])
  await h.history()
  assert.ok(h.labels().includes('Claim · active or interrupted'))
  h.doc.text = encode({kind:'backup', state:'restored', id:manifest.id, path:'old', at:manifest.at})
  await h.history()
  assert.ok(h.labels().includes('backup · restored'))
  const event = {at:manifest.at, item:{kind:'branch', path:'test'}, ok:false}
  h.doc.text = [encode(event), '{', encode({...event,ok:true})].join('\n')
  await h.history()
  assert.deepEqual(h.labels().slice(1), ['branch · not-applied','Malformed record · unavailable','branch · applied'])
  h.api.window.showInputBox = async () => 'not-applied'
  await h.history()
  assert.deepEqual(h.labels().slice(1), ['branch · not-applied','1 warning(s) outside search results'])
  assert.equal(h.calls(), 0)
})

test('duplicate manifest fields remain invalid and original text reaches the review', async t => {
  const h = desktop(t)
  h.doc.text = h.doc.text.replace('{','{"hold":false,')
  await h.history()
  assert.equal(h.calls(), 1)
  assert.ok(h.labels().at(-1).startsWith('Invalid'))
  assert.ok(!h.labels().includes('Recorded expiry'))
  h.close(h.doc)
  assert.deepEqual(h.labels(), [])
})

test('cancelled, changed, untrusted, remote and shared editors never reach the reader', async t => {
  const h = desktop(t)
  h.api.window.showInputBox = async () => undefined
  await h.history()
  h.api.window.showInputBox = async () => { h.doc.version = 2; return '' }
  await h.history()
  h.api.window.showInputBox = async () => { h.api.workspace.isTrusted = false; return '' }
  await h.history()
  await h.history()
  h.api.workspace.isTrusted = true
  h.api.env.remoteName = 'ssh'
  await h.history()
  delete h.api.env.remoteName
  h.api.window.showInputBox = async () => ''
  for (const uri of [{scheme:'remote'}, {scheme:'file',authority:'server'},
    {scheme:'file',fsPath:'//server/share/manifest.json'}, {scheme:'file',query:'x'}]) {
    h.doc.uri = uri
    await h.history()
  }
  assert.equal(h.reads(), 0)
  assert.equal(h.calls(), 0)
})

test('both character and UTF-8 limits apply before review', async t => {
  const h = desktop(t)
  h.doc.text = encode({...manifest, agent:'x'.repeat(2*1024*1024)})
  await h.history()
  assert.equal(h.reads(), 0)
  h.doc.text = encode({...manifest, agent:'界'.repeat(750000)})
  await h.history()
  assert.equal(h.reads(), 1)
  assert.equal(h.warnings.length, 2)
  assert.equal(h.calls(), 0)
})

test('late filter cannot replace an offline report or publish after disposal', async t => {
  const h = desktop(t)
  let release
  h.api.window.showInputBox = () => new Promise(resolve => { release = resolve })
  const pending = h.history()
  h.doc.text = encode({schema:1, host:manifest.id, project:'demo', at:1,
    runs:[{alias:'build', count:3, bytes:128, hold:false}]})
  await h.offline()
  h.doc.text = encode(manifest)
  release('')
  await pending
  assert.ok(h.labels().includes('Shared inventory'))
  assert.ok(h.labels().includes('Run build'))
  const next = h.history()
  h.subscriptions.forEach(item => item.dispose())
  release('')
  await next
  assert.deepEqual(h.labels(), [])
  assert.equal(h.reads(), 1)
  assert.equal(h.calls(), 0)
})
