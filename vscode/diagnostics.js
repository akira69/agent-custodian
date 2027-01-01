'use strict'

const version = require('./package.json').version
const copy = 'Copy Diagnostics'
const show = 'Show Diagnostics'
const systemCodes = new Set(['ENOENT','EACCES','EPERM','EPIPE','EINVAL','ENOMEM','EMFILE','ENFILE','EBUSY','ENOSPC'])
const details = ['metadata','missing','denied','identity_unavailable','identity_changed','redirected',
  'io','idle','too_large','overflow','resource','cancelled','unsupported']
let latest
let output

// Build the report only from fixed labels, counters and known codes. Never
// serialize exception text, stack traces, stderr, URIs or the environment.
function record(api, stage, outcome, started, count, error, reasonCounts) {
  const lines = [
    'Agent Custodian ' + version,
    'VS Code ' + (/^\d+\.\d+\.\d+$/.test(api.version) ? api.version : 'unknown'),
    'Platform ' + process.platform + '-' + process.arch,
    'UTC ' + new Date().toISOString(),
    'Stage ' + stage, 'Result ' + outcome,
    'Elapsed ms ' + Math.round(performance.now() - started),
    'Entries ' + (Number.isSafeInteger(error?.entries) ? error.entries : count)
  ]
  if (Number.isSafeInteger(error?.idleMs)) lines.push('Last activity ms ago ' + error.idleMs)
  if (systemCodes.has(error?.code)) lines.push('System code ' + error.code)
  for (const detail of details) {
    const count = reasonCounts?.[detail] ?? Number(error?.detail === detail)
    if (Number.isSafeInteger(count) && count > 0) lines.push('Reason ' + detail + ' · ' + count)
  }
  if (error) lines.push('Error type ' + (['TypeError','RangeError','SyntaxError'].includes(error.name) ? error.name : 'Error'))
  latest = lines.join('\n')
  return latest
}

function recordReview(api, started, summary) {
  const reasons = {}
  for (const {reason} of summary.gaps) {
    if (details.includes(reason)) reasons[reason] = (reasons[reason] ?? 0) + 1
  }
  if (summary.limited) reasons.too_large ??= 1
  return record(api,'scanning',summary.status,started,summary.attempted,undefined,reasons)
}

async function display(api, action, text) {
  if (!text) return api.window.showInformationMessage('No scan diagnostics yet. Run Scan Folder first.')
  if (action === show) {
    output.replace(text + '\n')
    output.show(true)
  } else if (action === copy) {
    try {
      await api.env.clipboard.writeText(text)
      void api.window.showInformationMessage('Agent Custodian diagnostics copied. Review before sharing.')
    } catch {
      void api.window.showWarningMessage('Clipboard unavailable. Use Agent Custodian · Show Diagnostics.')
    }
  }
}

function registerDiagnostics(api, context) {
  output = api.window.createOutputChannel('Agent Custodian Diagnostics')
  context.subscriptions.push(output,
    api.commands.registerCommand('agentCustodian.showDiagnostics', () => display(api, show, latest)),
    api.commands.registerCommand('agentCustodian.copyDiagnostics', () => display(api, copy, latest)))
}

async function warn(api, message, text) {
  const action = await api.window.showWarningMessage(message, show, copy)
  if (action === show || action === copy) await display(api, action, text)
}

module.exports = { record, recordReview, warn, registerDiagnostics }
