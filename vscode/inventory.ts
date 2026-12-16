import type {BigIntStats} from 'node:fs'
import {basename, extname, sep} from 'node:path'

const agents = new Map([
  ['.codex','Codex'], ['.claude','Claude Code'], ['.cursor','Cursor'],
  ['.copilot','Copilot'], ['.gemini','Gemini CLI'], ['opencode','OpenCode'],
  ['.multica','Multica'], ['vibe-kanban','Vibe Kanban'], ['conductor','Conductor'],
  ['agentsessiondata','VS Code'], ['chatsessions','VS Code']
])
const protectedNames = new Set(['sessions','archived_sessions','chatsessions',
  'session-state','sessionstorage','file-history','worktrees','.worktrees','checkpoints',
  'quarantine','recovery','backups','snapshot','snapshots','chateditingsessions','github.copilot-chat','archived-sessions'])
const types = new Map<string,string>()
for (const [label, extensions] of Object.entries({
  'Archives and backups': 'zip gz bz2 tgz tar xz 7z rar bak old dump zst',
  'Databases': 'sqlite sqlite3 db sql mdb parquet',
  'Images and media': 'jpg jpeg png gif webp svg mov mp4 wav mp3 avi psd',
  'Models and weights': 'gguf safetensors ckpt onnx pt pth',
  'Logs and traces': 'log jsonl trace',
  'Source and text': 'ts tsx js jsx py go rs java cs cpp c h md txt html css sh ps1',
  'Data and documents': 'json xml yaml yml csv pdf docx xlsx pbix',
  'Binaries': 'dll exe so dylib wasm bin lib pdb'
})) for (const ext of extensions.split(' ')) types.set(ext,label)

export class Directory {
  children: Directory[] = []
  bytes = 0
  other = 0
  direct = 0
  files = 0
  skipped = 0
  newest: number
  keep = false
  containsProtected = false
  agent?: string
  active = false
  shared = false
  ready: boolean | 'invalid' = false
  runMarkers?: {ready:boolean | 'invalid',shared:boolean,active:boolean}
  protected: boolean
  constructor(readonly name: string, readonly parent: Directory | undefined,
              readonly group: number, readonly dev: bigint, readonly ino: bigint, modified: number) {
    this.newest = modified
    const key = name.toLowerCase()
    this.agent = agents.get(key)
    this.protected = !!this.agent || protectedNames.has(key)
    parent?.children.push(this)
  }
}

type FileSample = {name:string, bytes:number, parent:Directory}

function recordFile(groups:Map<string,number>, top:FileSample[], name:string, bytes:number, parent:Directory) {
  const ext = extname(name).slice(1).toLowerCase()
  const family = types.get(ext) ?? (ext ? 'Other formats' : 'No extension')
  groups.set(family, (groups.get(family) ?? 0) + bytes)
  if (bytes && (top.length < 20 || bytes > top[19].bytes)) {
    top.push({name, bytes, parent})
    top.sort((a,b) => b.bytes - a.bytes)
    if (top.length > 20) top.pop()
  }
}

export class Inventory {
  allTypes = new Map<string,number>()
  allLargest: FileSample[] = []
  root!: Directory
  categories: Directory[][] = [[],[],[]]
  scannedAt?: number
  repositories: Directory[] = []
  checkpoints: Directory[] = []
  sidecarBytes = 0
  archiveBytes = 0
  archiveCount = 0
  backupFolders: Directory[] = []
  agentRoots: Directory[] = []
  worktrees: Directory[] = []
  sessions: Directory[] = []
  types = new Map<string,number>()
  largest: {name:string, bytes:number, parent:Directory}[] = []

  constructor(readonly folder: string, readonly agent?: string,
      readonly options = {depth:64, minimum:0, staleDays:14, exclusions:[] as string[]}) {}

  enter(path: string, stat: BigIntStats, group: number, parent?: Directory) {
    const dir = new Directory(basename(path), parent, group, stat.dev, stat.ino, Number(stat.mtimeMs))
    const key = dir.name.toLowerCase()
    if (!parent) {
      this.root = dir
      dir.agent = this.agent || dir.agent
      dir.protected ||= !!this.agent || path.toLowerCase().split(sep).some(p => agents.has(p) || protectedNames.has(p))
    }
    if (dir.agent) this.agentRoots.push(dir)
    if (/\.(?:app|photoslibrary)$/.test(key)) dir.protected = true
    if (/(?:^backups?$|-backups?$|\.old$|\.bak-)/.test(key)) {
      dir.protected = true
      this.backupFolders.push(dir)
    }
    if (['checkpoints','snapshot','snapshots'].includes(key)) this.checkpoints.push(dir)
    if (['sessions','archived_sessions','session-state','chatsessions','chateditingsessions','agentsessiondata','file-history','github.copilot-chat'].includes(key)) this.sessions.push(dir)
    if (parent && (['worktrees','.worktrees','workspaces'].includes(parent.name.toLowerCase()) ||
        parent.name.toLowerCase().endsWith('.worktrees'))) {
      this.worktrees.push(dir)
      dir.protected = true
    }
    if (group < 3 && parent?.group === 3) this.categories[group].push(dir)
    if (key.endsWith('.worktrees')) dir.protected = true
    if (key === '.keep') dir.keep = true
    dir.shared = parent?.shared || key === '.shared'
    dir.active = parent?.active || key === '.active'
    if (!parent) {
      const ancestors = path.toLowerCase().split(sep)
      dir.shared ||= ancestors.includes('.shared')
      dir.active ||= ancestors.includes('.active')
      dir.keep ||= ancestors.includes('.keep')
    }
    return dir
  }

  file(dir: Directory, name: string, size: number, stat: BigIntStats) {
    dir.direct += size
    dir.files++
    dir.newest = Math.max(dir.newest, Number(stat.mtimeMs))
    if (stat.nlink > 1n || /^(\.env($|\.)|session-store\.db|.*\.(pem|key|sqlite|db))$/i.test(name)) dir.containsProtected = true
    if (/\.(?:zip|tar|tar\.gz|tgz|bak|dump|sql|7z|rar)$/i.test(name)) {
      this.archiveBytes += size
      this.archiveCount++
      dir.containsProtected = true
    }
    if (/-(wal|shm|journal)$/i.test(name)) {
      this.sidecarBytes += size
      dir.containsProtected = true
    }
    recordFile(this.allTypes, this.allLargest, name, size, dir)
    if (dir.group === 3) recordFile(this.types, this.largest, name, size, dir)
  }

  finish(dir: Directory) {
    dir.bytes += dir.direct
    if (dir.group === 3) dir.other += dir.direct
    const parent = dir.parent
    if (!parent) return
    parent.bytes += dir.bytes
    parent.other += dir.other
    parent.files += dir.files
    parent.newest = Math.max(parent.newest, dir.newest)
    parent.containsProtected ||= dir.keep || dir.shared || dir.active || dir.protected || dir.containsProtected
  }
}
