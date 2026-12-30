'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const {createHash} = require('node:crypto')
const {receiptRows} = require('../receipt')

const hash = text => createHash('sha256').update(text).digest('hex')
const dir = () => ({size:0, mode:0o755, sha256:null})
const file = (text = '') => ({size:Buffer.byteLength(text), mode:0o600, sha256:hash(text)})
function fixture() {
  return {product:'agent-custodian', schema:1, kind:'run', name:'review-01', archive:'run.tar.gz',
    sha256:hash('declared'), files:{'.':dir(), '.archive-ready':file(), output:dir(), 'output/log':file('é')}}
}

function reject(text) {
  const rows = receiptRows(text)
  assert.match(rows[0].label, /Invalid/)
  assert.match(rows[1].label, /unverified/)
  assert.equal(rows.length, 2)
}

function invalid(change) {
  const data = fixture()
  change(data, data.files, data.files['output/log'])
  reject(JSON.stringify(data))
}

test('schema 1 summary counts logical bytes, root and marker without actions or member names', () => {
  const data = fixture()
  const rows = receiptRows(JSON.stringify(data, null, 2) + '\n')
  assert.match(rows[0].label, /Archive and contents unverified/)
  assert.equal(rows[1].label, 'Run · review-01')
  assert.equal(rows[2].description, '2 files · 2 directories including root · 2 bytes')
  assert.equal(rows[3].description, data.sha256)
  assert.doesNotMatch(JSON.stringify(rows), /output|log|archive-ready/)
  for (const row of rows) for (const [key, value] of Object.entries(row)) {
    assert.ok(['label','icon','description'].includes(key))
    assert.equal(typeof value, 'string')
  }
})

test('display bounds and neutralizes bidi, line separators and icon syntax', () => {
  const data = fixture()
  data.name = '$(check)\u202e\u2028' + 'x'.repeat(200)
  const rows = receiptRows(JSON.stringify(data))
  assert.match(rows[1].label, /^Run · ＄\(check\)��x+…$/)
  assert.ok(rows[1].label.length < 170)
})

test('rejects malformed, oversized, duplicate and ambiguous documents without leaking input', () => {
  const text = JSON.stringify(fixture())
  for (const value of [undefined, {}, null, '', '[]', 'null', text+'{}', text.slice(0,-1),
    text.replace('1,','1.00000000000000001,'), text.replace('1,','01,'), text.replace('1,','1e0,'),
    text.replace('"kind"', '"k\\u0069nd":"run","kind"'), text.replace('"output"', '"output":null,"output"'),
    text.replace('"size"', '"size":123,"size"'), '{"files":'.repeat(10000), 'é'.repeat(32*1024**2+1)]) reject(value)
  assert.doesNotMatch(JSON.stringify(receiptRows('private')), /private/)
})

test('requires exact format and ignores no unknown fields or legacy paths', () => {
  for (const key of Object.keys(fixture())) invalid(data => delete data[key])
  for (const change of [{schema:true},{product:'other'},{kind:'backup'},{archive:'../run.tar.gz'},
    {source:'private'},{sha256:'f'.repeat(63)},{sha256:'F'.repeat(64)},{files:[]}]) {
    invalid(data => Object.assign(data, change))
  }
  reject(JSON.stringify({source:'private', archive:'run.tar.gz', sha256:hash('archive')}))
})

test('requires directories, exact parents and the regular empty marker', () => {
  for (const path of ['.', '.archive-ready', 'output']) invalid((_, files) => delete files[path])
  for (const marker of [dir(), file('x'), {...file(), size:1}]) invalid((_, files) => files['.archive-ready'] = marker)
  invalid((_, files) => files.output = file())
  invalid((_, files) => files['.'] = file())
  invalid((_, files) => files.output.size = 1)
  invalid((_, files) => files['Output/new'] = file())
})

test('validates member types, digest, permission bits and total expanded size', () => {
  for (const change of [{size:-1},{mode:4096},{mode:-1},{size:true},{mode:'644'},{sha256:'bad'},
    {sha256:hash('')},{sha256:null},{size:0},{link:'target'},{size:undefined},{size:1.5}]) {
    invalid((_, files, entry) => Object.assign(entry, change))
  }
  const data = fixture()
  data.files['output/log'].mode = 0o7777
  data.files['output/log'].size = 64*1024**3
  assert.equal(receiptRows(JSON.stringify(data)).length, 4)
  data.files.extra = file('a')
  reject(JSON.stringify(data))
})

test('enforces portable names on run and members', () => {
  for (const name of ['', '.', '..', '../x', '/x', 'x//y', 'a\\b', 'x:', 'a*', 'x?', 'x|', 'x<', 'x>', 'x"',
    'x.', 'x ', 'x\0', 'x\n', '\ud800', '.Git', 'CON .txt', 'NUL', 'com0', 'LPT³.txt', 'conout$']) {
    invalid(data => data.name = name)
    invalid((_, files) => files['output/'+name] = file())
  }
})

test('rejects NFC and case collisions while handling object-like filenames', () => {
  for (const [a,b] of [['a','A'],['é','e\u0301'],['ß','SS'],['ς','Σ']]) {
    invalid((_, files) => { files[a] = file(); files[b] = file() })
  }
  const data = fixture()
  data.files = {...data.files, ['__proto__']:file(), constructor:file()}
  assert.equal(receiptRows(JSON.stringify(data)).length, 4)
})

test('counts the run root toward the 128 component limit', () => {
  const data = fixture()
  for (let n=1; n<=127; n++) data.files['x/'.repeat(n-1)+'x'] = dir()
  assert.equal(receiptRows(JSON.stringify(data)).length, 4)
  data.files['x/'.repeat(127)+'x'] = file()
  reject(JSON.stringify(data))
})

test('directory-v1 queue receipts have no legacy run authority', () => {
  reject(JSON.stringify({
    version:1, format:'directory-v1', status:'verified', package:'a'.repeat(32)+'.directory.gpg',
    source:'/private/release', inventory:hash('directory'), ciphertext_sha256:hash('opaque'),
    signature:hash('signature')
  }))
})
