'use strict'

const {win32, posix} = require('node:path')

// Lexical suggestions only. The caller must check trust and validate the
// selected directory (including links and ownership) before scanning.
function localPath(value, path) {
  if (typeof value !== 'string' || /[\x00-\x1f\x7f\uFFFD]/.test(value) ||
      Buffer.byteLength(value) > 4095 || Buffer.from(value).toString() !== value) return
  const windows = path === win32
  if (windows ? !/^[a-z]:[\\/]/i.test(value) : !/^\/(?!\/)/.test(value)) return
  const parts = value.slice(windows ? 3 : 1).split(windows ? /[\\/]/ : '/').filter(Boolean)
  if (!parts.length || parts.length > 100) return
  for (const part of parts) {
    if (part === '.' || part === '..' || part.toLowerCase() === '.git') return
    if (windows && (/[<>:"|?*]|[ .]$/.test(part) ||
        /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part))) return
  }
  return path.join(path.parse(value).root, ...parts)
}

/**
 * Build QuickPick items on explicit request. Pass additionalRoots from trusted
 * settings. Labels are fixed strings because they also appear in trends.
 * @param {{platform?: string, env?: NodeJS.ProcessEnv, home?: string, additionalRoots?: string[]}} [options]
 * @returns {{label: string, description: string}[]}
 */
function agentOptions({platform = process.platform, env = process.env,
  home = platform === 'win32' ? env.USERPROFILE : env.HOME, additionalRoots = []} = {}) {
  const path = platform === 'win32' ? win32 : posix
  const base = localPath(home, path)
  const seen = new Set()
  const options = []

  function location(value) {
    if (typeof value === 'string' && (value.startsWith('~/') ||
        (path === win32 && value.startsWith('~\\')))) {
      return base && localPath(base + value.slice(1), path)
    }
    return localPath(value, path)
  }

  function add(label, root, ...parts) {
    const folder = location(root)
    if (!folder) return
    const description = localPath(path.join(folder, ...parts), path)
    if (!description) return
    const key = path === win32 ? description.toLowerCase() : description
    if (seen.has(key)) return
    seen.add(key)
    options.push({label, description})
  }

  const config = location(platform === 'win32' ? env.APPDATA || '~/AppData/Roaming' :
    platform === 'darwin' ? '~/Library/Application Support' : env.XDG_CONFIG_HOME || '~/.config')
  const stable = config && path.join(config, 'Code', 'User')
  const insiders = config && path.join(config, 'Code - Insiders', 'User')

  add('Codex', env.CODEX_HOME || '~/.codex')
  add('Claude Code', env.CLAUDE_CONFIG_DIR || '~/.claude')
  add('VS Code', stable, 'workspaceStorage')
  add('Copilot', env.COPILOT_HOME || '~/.copilot')
  add('Cursor', '~/.cursor')
  add('Gemini CLI', '~/.gemini')
  add('OpenCode', env.XDG_DATA_HOME || '~/.local/share', 'opencode')
  add('Conductor', '~/conductor/workspaces')
  add('Multica', '~/.multica')
  if (platform === 'linux') add('Vibe Kanban', '/var/tmp/vibe-kanban/worktrees')

  // workspaceStorage contains per-workspace chatSessions and chatEditingSessions.
  // Never enumerate workspaces just to populate the picker.
  function sessions(label, user) {
    if (!user) return
    if (label !== 'VS Code') add(label, user, 'workspaceStorage') // Stable keeps its original picker position.
    add(label + ' agent sessions', path.dirname(user), 'agentSessionData')
    add(label + ' Copilot', user, 'globalStorage', 'github.copilot-chat')
    add(label + ' empty window chats', user, 'globalStorage', 'emptyWindowChatSessions')
  }
  sessions('VS Code', stable)
  sessions('VS Code Insiders', insiders)
  sessions('VS Code custom', location(env.AGENT_CLEANUP_VSCODE_USER))

  const roots = env.AGENT_CLEANUP_WORKTREE_ROOTS
  if (typeof roots === 'string') {
    for (const root of roots.split(path.delimiter)) add('Additional root', root)
  }
  if (Array.isArray(additionalRoots)) {
    for (const root of additionalRoots) add('Additional root', root)
  }
  return options
}

module.exports = {agentOptions}
