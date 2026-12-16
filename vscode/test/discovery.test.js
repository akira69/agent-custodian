'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const vm = require('node:vm')
const {agentOptions} = require('../discovery')

const windows = {platform:'win32', env:{USERPROFILE:'C:/Test User'}}
const linux = {platform:'linux', env:{HOME:'/fixture'}}
const byLabel = options => Object.fromEntries(agentOptions(options).map(o => [o.label, o.description]))

test('Windows preserves all nine existing labels and folder choices', () => {
  const items = agentOptions(windows)
  const paths = {
    Codex:'.codex', 'Claude Code':'.claude', 'VS Code':'AppData/Roaming/Code/User/workspaceStorage',
    Copilot:'.copilot', Cursor:'.cursor', 'Gemini CLI':'.gemini', OpenCode:'.local/share/opencode',
    Conductor:'conductor/workspaces', Multica:'.multica'
  }
  assert.deepEqual(items.slice(0, 9), Object.entries(paths).map(([label, suffix]) =>
    ({label, description:('C:/Test User/' + suffix).replaceAll('/', '\\')})))
  assert.equal(items.length, 16)
  assert.ok(!byLabel(windows)['Vibe Kanban'])
})

test('stable, Insiders and custom User directories each expose four session locations', () => {
  const paths = byLabel({...windows, env:{APPDATA:'D:/Apps', AGENT_CLEANUP_VSCODE_USER:'E:/Private/User'}})
  for (const [label, root] of [['VS Code','D:\\Apps\\Code'], ['VS Code Insiders','D:\\Apps\\Code - Insiders'],
    ['VS Code custom','E:\\Private']]) {
    assert.equal(paths[label], root + '\\User\\workspaceStorage')
    assert.equal(paths[label + ' agent sessions'], root + '\\agentSessionData')
    assert.equal(paths[label + ' Copilot'], root + '\\User\\globalStorage\\github.copilot-chat')
    assert.equal(paths[label + ' empty window chats'], root + '\\User\\globalStorage\\emptyWindowChatSessions')
  }
})

test('client overrides replace defaults without resolving against the working directory', () => {
  const paths = byLabel({...linux, home:'/fixture', env:{CODEX_HOME:'/alt/codex', CLAUDE_CONFIG_DIR:'~/cfg',
    COPILOT_HOME:'/alt/copilot', XDG_DATA_HOME:'/data', XDG_CONFIG_HOME:'/config'}})
  assert.equal(paths.Codex, '/alt/codex')
  assert.equal(paths['Claude Code'], '/fixture/cfg')
  assert.equal(paths.Copilot, '/alt/copilot')
  assert.equal(paths.OpenCode, '/data/opencode')
  assert.equal(paths['VS Code'], '/config/Code/User/workspaceStorage')
  assert.equal(paths['Vibe Kanban'], '/var/tmp/vibe-kanban/worktrees')
  assert.equal(byLabel(linux)['VS Code Insiders'], '/fixture/.config/Code - Insiders/User/workspaceStorage')
})

test('macOS uses Application Support and omits shared Linux worktrees', () => {
  const paths = byLabel({platform:'darwin', env:{HOME:'/fixture', XDG_CONFIG_HOME:'/other'}})
  assert.equal(paths['VS Code agent sessions'], '/fixture/Library/Application Support/Code/agentSessionData')
  assert.equal(paths['VS Code Insiders'], '/fixture/Library/Application Support/Code - Insiders/User/workspaceStorage')
  assert.ok(!paths['Vibe Kanban'])
})

test('additional roots respect platform delimiters and deduplicate without leaking paths into labels', () => {
  function extras(options, roots, additionalRoots) {
    return agentOptions({...options, env:{...options.env, AGENT_CLEANUP_WORKTREE_ROOTS:roots}, additionalRoots})
      .filter(o => o.label === 'Additional root').map(o => o.description)
  }
  assert.deepEqual(extras(windows, 'D:/One/;;E:/Two;~/.codex', ['d:\\ONE','C:/Three']),
    ['D:\\One','E:\\Two','C:\\Three'])
  assert.deepEqual(extras(linux, '/a::/b:~/extra', ['/a/', '/A', null, 3]), ['/a','/b','/fixture/extra','/A'])
})

test('invalid overrides and ambiguous paths produce no selectable fallback', () => {
  assert.deepEqual(agentOptions({platform:'win32', env:{USERPROFILE:'//server/share', APPDATA:'relative',
    CODEX_HOME:'C:relative', CLAUDE_CONFIG_DIR:'C:/a/../b', COPILOT_HOME:'C:/bad\nname'},
  additionalRoots:['C:/','/current','\\\\?\\C:\\test','C:/a/.git/b','C:/nul.txt','C:/bad:stream','C:/bad.']}), [])
  assert.deepEqual(agentOptions({platform:'darwin', env:{}, additionalRoots:[
    'relative','//server/path','/','/a/./b','/a/../b','/x\0','/x\ud800','/a'.repeat(101),'/'+'x'.repeat(4095)
  ]}), [])
})

test('module load and zero-argument picker require only path operations and synthetic environment', () => {
  const source = readFileSync(require.resolve('../discovery'), 'utf8')
  const sandbox = {module:{}, Buffer, process:windows, require(id) {
    assert.equal(id, 'node:path')
    return require(id)
  }}
  vm.runInNewContext(source, sandbox)
  const items = sandbox.module.exports.agentOptions()
  assert.equal(items[0].description, 'C:\\Test User\\.codex')
  items.pop()
  assert.equal(sandbox.module.exports.agentOptions().length, 16)
})
