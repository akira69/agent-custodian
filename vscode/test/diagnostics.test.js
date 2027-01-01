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
    entries: 31, idleMs: 75
  })
  const text = record(api,'opening','open',performance.now(),0,err)
  assert.doesNotMatch(text, /PRIVATE/)
  assert.match(text,/Last activity ms ago 75/)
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

test('reason counts omit unrecognized keys and locations', () => {
  const text = record({version:'1.100.0'},'scanning','complete',performance.now(),2,
    {detail:'metadata'}, {metadata:2, 'C:\\privateProject':1, fixtureSecret:7})
  assert.match(text,/Reason metadata · 2/)
  assert.doesNotMatch(text,/privateProject|fixtureSecret|[A-Z]:\\/i)
})
