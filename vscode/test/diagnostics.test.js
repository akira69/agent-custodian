'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { record, warn, registerDiagnostics } = require('../diagnostics')

test('diagnostics are local, allowlisted and tied to the warning that was clicked', async () => {
  const commands = {}
  let shown, copied, click
  const api = {
    version: '1.100.0',
    commands: { registerCommand(id, fn) { commands[id] = fn } },
    env: { clipboard: { writeText(text) { copied = text } } },
    window: {
      createOutputChannel() { return { replace(text) { shown = text }, show() {} } },
      showWarningMessage() { return new Promise(resolve => { click = resolve }) },
      showInformationMessage() {}
    }
  }
  registerDiagnostics(api, {subscriptions: []})
  const err = Object.assign(new Error('PRIVATE_FILENAME'), {
    name: 'PRIVATE_EXCEPTION', code: 'PRIVATE_CODE', path: '/PRIVATE_PATH',
    exitCode: -1073741790, entries: 31, idleMs: 75
  })
  const text = record(api,'opening','open',performance.now(),0,err)
  assert.doesNotMatch(text, /PRIVATE/)
  assert.match(text,/Helper exit 0xc0000022/)
  assert.match(text,/Entries 31/)
  const pending = warn(api,'test',text)
  const newer = record(api,'scanning','complete',performance.now(),100)
  assert.equal(copied, undefined)
  click('Copy Diagnostics')
  await pending
  assert.equal(copied,text)
  await commands['agentCustodian.showDiagnostics']()
  assert.equal(shown.trim(),newer)
  await commands['agentCustodian.copyDiagnostics']()
  assert.equal(copied,newer)
})
