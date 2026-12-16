const assert = require('node:assert/strict')
const test = require('node:test')
const {Scan} = require('../dist/scanner')

const directory = name => 'D' + Buffer.from(name).toString('hex')

test('outermost match wins, links and .git excluded, complete stream required', () => {
  const s = new Scan()
  assert.equal(s.accept(directory('.GIT')), 'N')
  assert.equal(s.accept(directory('Node_Modules')), 'Y')
  for (const line of [directory('build'),'F11','U','U','S','F0','U']) s.accept(line)
  assert.throws(() => s.result())
  s.accept('E')
  assert.deepEqual(s.result(), [2,2,2,11,0,0,0])
  assert.throws(() => s.accept('F1'))
})

test('reject malformed records, overflows, and unbalanced completion', () => {
  for (const line of ['D','Dff1','F-1','F2.0','F9007199254740992','E','R']) {
    assert.throws(() => new Scan().accept(line))
  }
  const s = new Scan()
  for (let i=0; i<250000; i++) s.accept('F0')
  s.accept('F1')
  s.accept('U')
  s.accept('E')
  assert.deepEqual(s.result(), [250001,0,0,0,0,0,1])
})

test('depth limit stops descent without losing previously counted files', () => {
  const s = new Scan()
  for (let i=0; i<64; i++) assert.equal(s.accept(directory('x')), 'Y')
  s.accept('F5')
  assert.equal(s.accept(directory('x')), 'N')
  for (let i=0; i<65; i++) s.accept('U')
  s.accept('E')
  assert.deepEqual(s.result(), [1,64,1,0,0,0,5])
})
