'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { PassThrough } = require('node:stream')
const { setTimeout: delay } = require('node:timers/promises')
const childProcess = require('node:child_process')
const { scan } = require('../dist/scanner')
const { refresh } = require('../folder')

function cursor(t, start) {
  const child = Object.assign(new EventEmitter(), {
    stdin: new PassThrough(), stdout: new PassThrough(), stderr: new PassThrough(),
    exitCode: null,
    kill() { this.finish(1) },
    finish(code = 0) {
      if (this.exitCode !== null) return
      this.exitCode = code
      this.stdout.end()
      this.emit('close', code)
    }
  })
  t.mock.method(childProcess, 'spawn', () => {
    child.stdin.once('data', () => start(child))
    child.stdout.write('R\n')
    return child
  })
  return child
}

test('notification shows counts below 1000, elapsed time while paused and final count', async t => {
  let first
  const waiting = new Promise(resolve => { first = resolve })
  const child = cursor(t, c => c.stdout.write('F5\nS\nD616263\n'))
  const messages = []
  const api = {
    workspace: { isTrusted: true }, env: { uiKind: 1 }, UIKind: { Desktop: 1 },
    ProgressLocation: { Notification: 15 },
    window: {
      showOpenDialog: async () => [{ scheme: 'file', fsPath: process.cwd() }],
      showInformationMessage: async () => 'Scan',
      withProgress: (_, run) => run({ report({message}) {
        messages.push(message)
        if (message.startsWith('3 entries checked · 1s')) first()
      } }, { onCancellationRequested: () => ({ dispose() {} }) })
    }
  }
  const pending = refresh(api, new AbortController().signal)
  const timeout = setTimeout(() => child.finish(1), 4000)
  try {
    await Promise.race([waiting, pending])
    child.stdout.write('F2\nU\nU\nE\n')
    child.finish()
    const rows = await pending
    assert.ok(rows.includes('Logical size · 7 bytes'))
    assert.ok(messages.includes('0 entries checked · 0s'))
    assert.ok(messages.includes('1 entry checked · 0s'))
    assert.ok(messages.includes('3 entries checked · 1s'))
    assert.match(messages.at(-1), /^4 entries checked/)
  } finally { clearTimeout(timeout) }
})

test('elapsed ticks cannot keep a stalled scanner alive', async t => {
  cursor(t, () => {})
  const updates = []
  await assert.rejects(scan(process.cwd(), async () => true, new AbortController().signal,
    1450, (n, s) => updates.push([n, s])), /idle/)
  assert.deepEqual(updates, [[0,0], [0,1]])
  await delay(800)
  assert.equal(updates.length, 2)
})

test('progress closes on failure while the warning is still open', { timeout: 2000 }, async t => {
  cursor(t, c => c.finish(2))
  let warning, finished = false
  const api = {
    workspace: { isTrusted: true }, env: { uiKind: 1 }, UIKind: { Desktop: 1 },
    ProgressLocation: { Notification: 15 },
    window: {
      showOpenDialog: async () => [{ scheme: 'file', fsPath: process.cwd() }],
      showInformationMessage: async () => 'Scan',
      showWarningMessage: message => { warning = message; return new Promise(() => {}) },
      withProgress: async (_, run) => {
        await run({ report() {} }, { onCancellationRequested: () => ({ dispose() {} }) })
        finished = true
      }
    }
  }
  await refresh(api, new AbortController().signal)
  assert.match(warning, /could not be measured/)
  assert.ok(finished)
})

test('synchronous EPERM launching the helper is distinct from folder access', async t => {
  t.mock.method(childProcess, 'spawn', () => {
    throw Object.assign(new Error('spawn PRIVATE_PATH EPERM'), { code: 'EPERM' })
  })
  await assert.rejects(scan(process.cwd(), async () => true, new AbortController().signal),
    { message: 'launch', code: 'EPERM', entries: 0 })
})
