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
  fingerprint?: string
  purpose?: string
  outputFolder?: string
  generatedFiles = 0
  gitMetadata = 0
  activityDates?: ActivityDates
  withinTree = false
  generatedPath = false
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
              readonly group: number, readonly dev: bigint, readonly ino: bigint, readonly modified: number) {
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
  return family
}

type Artifact = FileSample & {modified:number,kind:string}
class Bucket {
  count = 0
  bytes = 0
  largest: Artifact[] = []
  add(parent:Directory,name:string,bytes:number,modified:number,kind:string) {
    this.count++
    this.bytes += bytes
    if (this.largest.length===20 && bytes<=this.largest[19].bytes) return
    this.largest.push({parent,name,bytes,modified,kind})
    this.largest.sort((a,b)=>b.bytes-a.bytes || a.modified-b.modified)
    if (this.largest.length>20) this.largest.pop()
  }
}

const day = 86400000
function ageBand(age:number) {
  if (!Number.isFinite(age)) return 'Unknown date'
  if (age<0) return 'Future date'
  if (age<30) return 'Under 30 days'
  if (age<90) return '30–89 days'
  if (age<365) return '90–364 days'
  return '365+ days'
}

const artifactFolder = /^[._-]?(?:local[._ -]?)?artifacts?$/i
const backupFolder = /(?:^backups?$|-backups?$|\.old$|\.bak-)/
const worktreeParent = (name:string) => name==='worktrees' || name==='workspaces' || name.endsWith('.worktrees')
const generated = new Set(['coverage','.nyc_output','playwright-report','test-results','.mypy_cache',
  '.ruff_cache','.parcel-cache','.pytest_cache','__pycache__','.turbo','.gradle'])
function purpose(path:string, dir:Directory) {
  const parts=path.toLowerCase().split(sep)
  const last=parts.slice(-3).join('/')
  if (last==='docs/superpowers/plans') return 'Superpowers plans'
  if (last==='docs/superpowers/specs') return 'Superpowers specs'
  if (parts.some(worktreeParent)) return 'Possible worktrees'
  if (parts.some(part=>backupFolder.test(part)||part==='snapshots'||part==='snapshot')) return 'Archives and backups'
  if (dir.agent || parts.some(part=>agents.has(part) || protectedNames.has(part))) return 'Agent data'
  if (parts.some(part=>artifactFolder.test(part))) return 'Local artifacts'
  dir.outputFolder=parts.find(part=>generated.has(part))
  if (dir.outputFolder) return 'Likely generated'
}

function privateData(name:string,family:string) {
  return family==='Databases' || family==='Models and weights' ||
    /^(?:\.env(?:\..*)?|.*\.(?:key|pem|pfx|pbix|db|sqlite3?))$/i.test(name)
}

const generatedFile = /\.(?:pyc|pyo|tsbuildinfo|js\.map|css\.map|class|o|pdb|gcda|gcno)$/i

class ActivityDates {
  source: number | null = null
  any: number | null = null
  unknown = 0
  invalid = 0
  details: {name:string, role:string, modified:number|null, bytes:number}[] = []

  observe(role:string, time:number) {
    if (role==='Unknown') this.unknown++
    if (!Number.isFinite(new Date(time).getTime())) {
      this.invalid++
      return null
    }
    this.any = Math.max(this.any ?? time,time)
    if (role==='Source') this.source = Math.max(this.source ?? time,time)
    return time
  }
}

function classify(dir:Directory,name:string,family:string) {
  if (dir.purpose==='Possible worktrees' || dir.purpose==='Agent data') return dir.purpose
  if (dir.purpose?.startsWith('Superpowers') && /\.md$/i.test(name)) return dir.purpose
  if (family==='Archives and backups' || dir.purpose==='Archives and backups') return 'Archives and backups'
  if (privateData(name,family)) return 'Models and data'
  if (dir.purpose==='Local artifacts') return dir.purpose
  if (dir.purpose==='Likely generated' || generatedFile.test(name)) return 'Likely generated'
  if (family==='Source and text' || family==='Data and documents') return 'Source and documents'
  return 'Unclassified'
}

export class Inventory {
  readonly inaccessible: string[] = []
  readonly measuredAt = Date.now()
  documents: {dir:Directory,name:string,stat:BigIntStats}[] = []
  omittedDocuments = 0
  kinds = new Map<string,Bucket>()
  ages = new Map<string,Bucket>()
  olderGenerated = new Bucket()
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
  private detailBudget = 4096
  worktrees: Directory[] = []
  artifacts: Directory[] = []
  artifactFiles: {parent:Directory,name:string,bytes:number,newest:number,mtimeNs:bigint,ctimeNs:bigint,generatedFiles:number,protected:boolean,dev:bigint,ino:bigint}[] = []
  omittedArtifactFiles = 0
  sessions: Directory[] = []
  types = new Map<string,number>()
  largest: {name:string, bytes:number, parent:Directory}[] = []

  constructor(readonly folder: string, readonly agent?: string,
      readonly options = {depth:64, minimum:0, staleDays:14, exclusions:[] as string[]}) {}

  enter(path: string, stat: BigIntStats, group: number, parent?: Directory) {
    const dir = new Directory(basename(path), parent, group, stat.dev, stat.ino, Number(stat.mtimeMs))
    const key = dir.name.toLowerCase()
    dir.withinTree = !!parent?.withinTree
    dir.generatedPath = group < 3 || !!parent?.generatedPath || generated.has(key) || artifactFolder.test(key)
    if (group===3) dir.purpose = this.agent ? 'Agent data' : purpose(path,dir)
    if (!parent) {
      this.root = dir
      dir.agent = this.agent || dir.agent
      dir.protected ||= !!this.agent || path.toLowerCase().split(sep).some(p => agents.has(p) || protectedNames.has(p) ||
        worktreeParent(p) || backupFolder.test(p) || artifactFolder.test(p) || /\.(?:app|photoslibrary)$/.test(p))
    }
    if (artifactFolder.test(key)) {
      this.artifacts.push(dir)
      dir.protected=true
    }
    if (dir.agent) this.agentRoots.push(dir)
    if (/\.(?:app|photoslibrary)$/.test(key)) dir.protected = true
    if (backupFolder.test(key)) {
      dir.protected = true
      this.backupFolders.push(dir)
    }
    if (['checkpoints','snapshot','snapshots'].includes(key)) this.checkpoints.push(dir)
    if (['sessions','archived_sessions','session-state','chatsessions','chateditingsessions','agentsessiondata','file-history','github.copilot-chat'].includes(key)) this.sessions.push(dir)
    if (parent && worktreeParent(parent.name.toLowerCase())) {
      dir.withinTree = true
      dir.activityDates = new ActivityDates()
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
    if ((dir.purpose==='Superpowers plans' || dir.purpose==='Superpowers specs') && /\.md$/i.test(name)) {
      if (this.documents.length<128 && stat.nlink===1n && size<=256*1024 && stat.ino)
        this.documents.push({dir,name,stat})
      else this.omittedDocuments++
    }
    dir.direct += size
    dir.files++
    dir.newest = Math.max(dir.newest, Number(stat.mtimeMs))
    const family = recordFile(this.allTypes, this.allLargest, name, size, dir)
    const role = dir.generatedPath || generatedFile.test(name) ? 'Generated / dependency'
      : (family==='Source and text' || family==='Data and documents') && !privateData(name,family) ? 'Source' : 'Unknown'
    let relative = name
    for (let d: Directory | undefined = dir; d?.withinTree; d=d.parent) {
      const dates = d.activityDates
      if (dates) {
        const modified = dates.observe(role,Number(stat.mtimeMs))
        if (dates.details.length < 32 && this.detailBudget && relative.length <= 1024) {
          dates.details.push({name:relative,role,modified,bytes:size})
          this.detailBudget--
        }
      }
      if (this.detailBudget && relative.length <= 1024) relative = d.name+'/'+relative
    }
    const output = (dir.purpose==='Local artifacts' || artifactFolder.test(dir.name)) &&
      (/\.(?:log|pyc|pyo|tsbuildinfo|js\.map|css\.map|gcda|gcno)$/i.test(name) ||
       /^(?:test-results?|junit|coverage|playwright-report|lcov)(?:[-_.][\w.-]+)?\.(?:xml|json|html|info)$/i.test(name) ||
       /^(?:screenshot|test-failed|playwright-screenshot)[-_][\dT_.-]+\.(?:png|jpe?g|webp)$/i.test(name))
    if (output) dir.generatedFiles++
    if (artifactFolder.test(dir.name)) {
      if (this.artifactFiles.length<1000) this.artifactFiles.push({parent:dir,name,bytes:size,dev:stat.dev,ino:stat.ino,
        mtimeNs:stat.mtimeNs,ctimeNs:stat.ctimeNs,generatedFiles:Number(output),newest:Number(stat.mtimeMs),protected:family==='Archives and backups' || privateData(name,family) || stat.nlink>1n || name.startsWith('.') ||
          /\.(?:md|rst|docx?|xlsx?|pptx?|pdf|zip|tar|tar\.gz|tgz|bak|dump|sql|7z|rar)$/i.test(name)})
      else this.omittedArtifactFiles++
    }
    if (stat.nlink > 1n || family==='Archives and backups' || privateData(name,family)) dir.containsProtected = true
    if (/\.(?:zip|tar|tar\.gz|tgz|bak|dump|sql|7z|rar)$/i.test(name)) {
      this.archiveBytes += size
      this.archiveCount++
      dir.containsProtected = true
    }
    if (/-(wal|shm|journal)$/i.test(name)) {
      this.sidecarBytes += size
      dir.containsProtected = true
    }
    if (dir.group !== 3) return
    const kind = classify(dir,name,recordFile(this.types, this.largest, name, size, dir))
    const modified = Number(stat.mtimeMs)
    const age = (this.measuredAt-modified)/day
    const band = ageBand(age)
    if (!this.kinds.has(kind)) this.kinds.set(kind,new Bucket())
    if (!this.ages.has(band)) this.ages.set(band,new Bucket())
    this.kinds.get(kind)!.add(dir,name,size,modified,kind)
    this.ages.get(band)!.add(dir,name,size,modified,kind)
    if (kind==='Likely generated' && Number.isFinite(age) && age>=this.options.staleDays)
      this.olderGenerated.add(dir,name,size,modified,kind)
  }

  finish(dir: Directory) {
    dir.bytes += dir.direct
    if (dir.group === 3) dir.other += dir.direct
    const parent = dir.parent
    if (!parent) return
    parent.gitMetadata += dir.gitMetadata
    parent.bytes += dir.bytes
    parent.other += dir.other
    parent.files += dir.files
    parent.generatedFiles += dir.generatedFiles
    parent.newest = Math.max(parent.newest, dir.newest)
    parent.containsProtected ||= dir.keep || dir.shared || dir.active || dir.protected || dir.containsProtected
  }
}
