import {setTimeout as delay} from 'node:timers/promises'
import {createHash} from 'node:crypto'
import { Inventory, Directory } from './inventory'
import { lstat, opendir, realpath } from 'node:fs/promises'
import type { BigIntStats } from 'node:fs'
import { join, parse, relative, sep, isAbsolute } from 'node:path'

const groups = [
  new Set(['node_modules', '.venv', 'venv', 'vendor']),
  new Set(['dist', 'build', 'target', 'out', '.next']),
  new Set(['.cache', '__pycache__', '.pytest_cache', '.turbo'])
]

function validName(name: string) {
  if (!name || name === '.' || name === '..' || name.includes('\uFFFD') ||
      name.includes('/') || name.includes('\0')) return false
  return process.platform !== 'win32' || (!/[\\:*?"<>|\x00-\x1f]|[ .]$/.test(name) &&
    !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name))
}

function selection(folder: string) {
  const root = parse(folder).root
  const parts = folder.slice(root.length).split(sep)
  if (!isAbsolute(folder) || (process.platform === 'win32' && !/^[A-Za-z]:\\$/.test(root)) ||
      Buffer.byteLength(folder) > 4095 || Buffer.from(folder).toString() !== folder ||
      parts.length > 100 || parts.some(p => !validName(p) || p.toLowerCase() === '.git')) {
    throw new Error('Unsupported folder')
  }
  return {root, parts}
}

function same(a: BigIntStats, b: BigIntStats) {
  return a.dev === b.dev && a.ino === b.ino && a.ino !== 0n
}

export function changeKind(before: BigIntStats, after: BigIntStats, canonical: boolean) {
  if (!canonical || !same(before, after) || !before.isDirectory() || !after.isDirectory() ||
      before.isSymbolicLink() || after.isSymbolicLink()) return 'unsafe'
  return before.mtimeNs === after.mtimeNs && before.ctimeNs === after.ctimeNs ? 'stable' : 'metadata'
}

function changed(detail: string) {
  return Object.assign(new Error('changed'), {detail})
}

function systemDetail(code: string | undefined) {
  if (code === 'ENOENT') return 'missing'
  if (code === 'EPERM' || code === 'EACCES') return 'denied'
  if (code === 'ENOMEM' || code === 'EMFILE' || code === 'ENFILE') return 'resource'
  return 'io'
}

function verifyIdentity(before: BigIntStats, after: BigIntStats) {
  if (!before.ino || !after.ino) throw changed('identity_unavailable')
  if (after.isSymbolicLink()) throw changed('redirected')
  if (changeKind(before, after, true) === 'unsafe') throw changed('identity_changed')
}

export type GapReason = 'metadata' | 'missing' | 'denied'

export interface ReviewProgress {
  attempted: number
  retries: number
  retryLimit?: number
  gaps: {path: string, reason: GapReason, attempts: number}[]
  advisoryOnly: boolean
  protected?: boolean
  gapOverflow?: number
  gapPathBytes?: number
  reasonCounts?: Partial<Record<GapReason, number>>
}

export interface ScanCheckpoint {
  options?: Inventory['options']
  root(stamp: string): void
  project(path: string, stamp: string): boolean
  measured(path: string, values: number[], incomplete: boolean, gapOverflow: number): void
  unreadable?(path: string): void
  paused?(): boolean
}

function stamp(stats: BigIntStats[], membership: boolean) {
  const identities = stats.map(stat => [stat.dev, stat.ino])
  const last = stats[stats.length-1]
  return [...identities.flat(), ...(membership ? [last.mtimeNs,last.ctimeNs] : [])].join(':')
}

type Ancestor = {path: string, stat: BigIntStats, parent?: Ancestor}

export async function scan(folder: string, canStart: () => Promise<boolean>, signal: AbortSignal,
  timeout = 30000, progress: (count: number, seconds: number, entriesPerSecond: number, bytes: number) => void = () => {},
  inventory?: Inventory, fingerprint = false, limit = 1_000_000, review?: ReviewProgress, checkpoint?: ScanCheckpoint) {
  if (signal.aborted) throw new Error('Unsupported folder')
  if (fingerprint) { review = undefined; checkpoint = undefined }
  let selected
  try { selected = selection(folder) } catch {
    throw Object.assign(new Error('Unsupported folder'), {detail:'unsupported'})
  }
  const {root, parts} = selected
  const options = inventory?.options ?? checkpoint?.options
  let attempted = 0
  let original: BigIntStats[]
  const totals = [0, 0, 0, 0]
  let files = 0, folders = 0, skipped = 0, bytes = 0
  let lastActivity = performance.now()
  let stage = 'open'
  let finished = false
  let timer: NodeJS.Timeout | undefined
  let ticker: NodeJS.Timeout | undefined
  let interrupt!: (error: Error) => void
  const interrupted = new Promise<never>((_, reject) => { interrupt = reject })
  const cancel = () => interrupt(new Error('cancelled'))
  const idle = () => interrupt(new Error('idle'))
  signal.addEventListener('abort', cancel, {once: true})
  const count = () => files + folders + skipped
  const checked = () => review ? attempted : count()
  const values = () => [files,folders,skipped,...totals]
  const gapCount = () => (review?.gaps.length ?? 0) + (review?.gapOverflow ?? 0)
  const direct = [0,0,0,0,0,0,0]
  let directIncomplete = false
  let directOverflow = 0
  function charge() {
    if (checked() >= limit) throw new Error('too_large')
    if (review) {
      attempted++
      review.attempted++
    }
  }
  function abandon(reason: GapReason) {
    if (!review) return
    inventory = undefined
    review.advisoryOnly = true
    const counts = review.reasonCounts ??= {}
    counts[reason] = (counts[reason] ?? 0) + 1
  }
  function gap(path: string, reason: GapReason, attempts: number) {
    if (!review) return
    const name = relative(folder,path) || '.'
    const pathBytes = (review.gapPathBytes ?? 0) + Buffer.byteLength(name)
    if (review.gaps.length >= 1000 || pathBytes > 4*1024*1024) {
      review.gapOverflow = (review.gapOverflow ?? 0) + 1
      return
    }
    review.gapPathBytes = pathBytes
    review.gaps.push({path:name,reason,attempts})
  }
  function check() {
    if (finished || signal.aborted) throw new Error('cancelled')
    if (checkpoint?.paused?.()) throw new Error('paused')
    lastActivity = performance.now()
    timer?.refresh()
  }

  // Recheck all selected ancestors before traversal and before publishing.
  async function chain(previous?: BigIntStats[]) {
    const pathStats: BigIntStats[] = []
    let current = root
    for (const part of parts) {
      check()
      current = join(current, part)
      const stat = await lstat(current, {bigint: true})
      verifyIdentity(previous?.[pathStats.length] ?? stat, stat)
      pathStats.push(stat)
    }
    check()
    if (relative(folder, await realpath(folder)) !== '') throw changed('redirected')
    return pathStats
  }

  let started = 0, lastCount = -1, lastSecond = -1
  function report() {
    const elapsed = (performance.now() - started) / 1000
    const seconds = Math.floor(elapsed)
    if (finished || signal.aborted || (lastCount === checked() && lastSecond === seconds)) return
    lastCount = checked()
    lastSecond = seconds
    const rate = elapsed > 0 ? lastCount / elapsed : 0
    progress(lastCount, seconds, rate, bytes)
  }

  async function identity(path: string, before: BigIntStats) {
    check()
    const after = await lstat(path, {bigint:true})
    verifyIdentity(before, after)
    if (relative(path, await realpath(path)) !== '') throw changed('redirected')
    check()
    return after
  }

  async function verify(path: string, before: BigIntStats) {
    const after = await identity(path,before)
    if (changeKind(before, after, true) === 'metadata') throw changed('metadata')
  }

  async function revalidate(path: string, before: BigIntStats, ancestor?: Ancestor) {
    await chain(original)
    const parents: Ancestor[] = []
    for (let p = ancestor; p && p.path !== folder; p = p.parent) parents.push(p)
    for (const p of parents.reverse()) await identity(p.path,p.stat)
    return identity(path,before)
  }

  const excluded = new Set(options?.exclusions)
  function skip(path: string) {
    skipped++
    // A filtered document or its missing parent makes completion evidence incomplete.
    if (inventory && /(?:^|\/)docs(?:\/superpowers(?:\/(?:plans|specs)(?:\/[^/]+\.md)?)?)?$/i.test(path.split(sep).join('/')))
      inventory.omittedDocuments++
  }
  function denied(error: unknown, path: string) {
    const code = (error as NodeJS.ErrnoException)?.code
    // Root access and cleanup verification must still fail closed.
    if (path === folder || fingerprint || (code !== 'EPERM' && code !== 'EACCES')) throw error
    check()
    if (review) {
      abandon('denied')
      gap(path,'denied',1)
    }
    skip(path)
    inventory?.inaccessible.push(relative(folder, path))
  }
  async function visit(path: string, before: BigIntStats, depth: number, group: number,
    parent?: Directory, inheritDigest = false, ancestor?: Ancestor): Promise<boolean> {
    if (!review) return measure(path,before,depth,group,parent,inheritDigest,ancestor)
    const snapshot = [files,folders,skipped,bytes,...totals]
    const gapLength = review.gaps.length
    const gapOverflow = review.gapOverflow
    const gapPathBytes = review.gapPathBytes
    let stat = before
    for (let attempts = 1; ; attempts++) {
      try {
        if (checkpoint && !depth && attempts > 1) {
          direct.fill(0)
          directIncomplete = false
          directOverflow = 0
          checkpoint.root(stamp([...original.slice(0,-1),stat],true))
        }
        return await measure(path,stat,depth,group,parent,inheritDigest,ancestor)
      } catch (error) {
        const failure = error as {detail?: string, unit?: string}
        if (signal.aborted) throw new Error('cancelled')
        const reason = failure.detail
        if (failure.unit !== path || (reason !== 'metadata' && reason !== 'missing' && reason !== 'denied')) throw error
        abandon(reason)
        ;[files,folders,skipped,bytes] = snapshot
        for (let i = 0; i < totals.length; i++) totals[i] = snapshot[i+4]
        review.gaps.length = gapLength
        review.gapOverflow = gapOverflow
        review.gapPathBytes = gapPathBytes
        if (reason !== 'denied' && attempts <= 2 && review.retries < (review.retryLimit ?? 64)) {
          await delay(attempts === 1 ? 50 : 200, undefined, {signal})
          stat = await revalidate(path,before,ancestor)
          charge()
          review.retries++
          continue
        }
        if (reason === 'denied' && ancestor) {
          await revalidate(ancestor.path,ancestor.stat,ancestor.parent)
          try { await identity(path,before) } catch (error) {
            if (systemDetail((error as NodeJS.ErrnoException).code) !== 'denied') throw error
          }
        } else {
          await revalidate(path,before,ancestor)
        }
        gap(path,reason,attempts)
        return false
      }
    }
  }

  async function measure(path: string, before: BigIntStats, depth: number, group: number,
    parent?: Directory, inheritDigest = false, ancestor?: Ancestor) {
    function missingUnit(error: unknown) {
      if (review && ancestor && (error as NodeJS.ErrnoException).code === 'ENOENT') {
        throw Object.assign(new Error('missing'), {code:'ENOENT',detail:'missing',unit:ancestor.path})
      }
    }
    async function verifyUnit(opened = false) {
      try { await verify(path,before) } catch (error) {
        missingUnit(error)
        if (opened && review && ancestor && systemDetail((error as NodeJS.ErrnoException).code) === 'denied') {
          throw Object.assign(error as Error, {detail:'denied',unit:path})
        }
        if ((error as {detail?: string}).detail !== 'metadata') throw error
        throw Object.assign(changed('metadata'), {unit:path})
      }
    }
    let dir
    try {
      await verifyUnit()
      dir = await opendir(path, {bufferSize: 64})
    } catch (error) {
      missingUnit(error)
      denied(error, path)
      return false
    }
    try {
      await verifyUnit(true)
      if (depth) folders++
      if (count() === 1) report()
      const detail = inventory?.enter(path, before, group, parent)
      // Stream metadata for cleanup candidates. A changed traversal order fails closed.
      const digest = detail && (group < 3 || fingerprint || inheritDigest || detail.purpose==='Local artifacts' || detail.purpose==='Possible worktrees') ? createHash('sha256') : undefined
      function record(name:string, s:BigIntStats) {
        digest?.update(JSON.stringify([name,String(s.dev),String(s.ino),String(s.size),
          String(s.mode),String(s.nlink),String(s.mtimeNs),String(s.ctimeNs)]))
      }
      record('',before)
      const skippedBefore = skipped
      for (;;) {
        check()
        const item = await dir.read().catch(error => {
          missingUnit(error)
          if (review && depth && systemDetail(error.code) === 'denied') {
            throw Object.assign(error, {detail:'denied',unit:path})
          }
          return denied(error,path)
        })
        check()
        if (!item) break
        charge()
        const key = item.name.toLowerCase()
        const skippedAtEntry = skipped
        if (review && ['.hold','.keep','.shared','.active','.git','.hg','.svn'].includes(key)) {
          review.protected = true
        }
        // Observe protection markers even when the caller filters them out.
        if (inventory && detail) {
          if (key === '.archive-ready') detail.ready = 'invalid'
          if (key === '.hold' || key === '.hg' || key === '.svn' || key === '.git') detail.containsProtected = true
          if (key === '.keep' || key === '.hold') detail.keep = true
          if (key === '.shared') detail.shared = true
          if (key === '.active') detail.active = true
          if (detail.keep || detail.shared || detail.active) detail.containsProtected = true
        }
        if (inventory && detail && key === '.git') inventory.repositories.push(detail)
        if (excluded.has(key) || key === '.git' || item.isSymbolicLink() || !validName(item.name)) {
          skip(join(path,item.name))
        } else {
          const child = join(path, item.name)
          const overflowBefore = review?.gapOverflow ?? 0
          const stat = await lstat(child, {bigint: true}).catch(error => {
            if (review && error.code === 'ENOENT') {
              throw Object.assign(error, {detail:'missing',unit:path})
            }
            return denied(error,child)
          })
          if (!stat) {
            if (!depth && checkpoint) {
              checkpoint.unreadable?.(item.name)
              directIncomplete = true
              directOverflow += (review?.gapOverflow ?? 0) - overflowBefore
              direct[2] += skipped - skippedAtEntry
            }
            continue
          }
          check()
          if (review && item.isDirectory() && stat.isSymbolicLink()) throw changed('redirected')
          if (stat.isSymbolicLink() || stat.dev !== before.dev) {
            skip(child)
          } else if (stat.isFile()) {
            const size = Number(stat.size)
            if (size < 0 || !Number.isSafeInteger(bytes + size)) throw new Error('overflow')
            if (inventory && detail && item.name === '.archive-ready' && size === 0 && stat.nlink === 1n) detail.ready = true
            if (size < (options?.minimum ?? 0)) {
              skip(child)
              if (!depth && checkpoint) direct[2] += skipped - skippedAtEntry
              if (count() === 1) report()
              continue
            }
            bytes += size
            totals[group] += size
            files++
            if (!depth && checkpoint) {
              direct[0]++
              direct[group+3] += size
            }
            if (inventory) record(item.name,stat)
            if (detail && inventory) inventory.file(detail, item.name, size, stat)
          } else if (stat.isDirectory() && depth < (options?.depth ?? 64)) {
            const index = groups.findIndex(names => names.has(key))
            const childGroup = group === 3 && index >= 0 ? index : group
            const project = !depth ? checkpoint : undefined
            const saved = project?.project(item.name,stamp([stat],true))
            if (saved) {
              // Reused observations are advisory. Internal counters track this invocation.
              await identity(child,stat)
              continue
            }
            const start = project ? values() : []
            const oldGaps = gapCount()
            const oldOverflow = review?.gapOverflow ?? 0
            // A retained unit is published only after rechecking its parent chain.
            const measured = await visit(child, stat, depth+1, childGroup, detail, !!digest, {path,stat:before,parent:ancestor})
            if (project) {
              await chain(original)
              await verifyUnit()
              check()
              project.measured(item.name,values().map((n,i)=>n-start[i]),!measured || gapCount() !== oldGaps, (review?.gapOverflow ?? 0) - oldOverflow)
            }
            if (!measured) continue
            if (inventory && digest && detail) {
              record(item.name,stat)
              digest.update(detail.children[detail.children.length-1].fingerprint!)
            }
            if (!depth && checkpoint) {
              if (count() === 1) report()
              continue
            }
          } else {
            skip(child)
          }
        }
        if (!depth && checkpoint) direct[2] += skipped - skippedAtEntry
        if (count() === 1) report()
      }
      await verifyUnit(true)
      if (inventory && detail) {
        detail.runMarkers = {ready:detail.ready,shared:detail.shared,active:detail.active}
        detail.fingerprint = digest?.digest("hex")
        detail.skipped = skipped - skippedBefore
        inventory!.finish(detail)
      }
      return true
    } finally {
      await dir.close()
    }
  }

  async function run() {
    timer = setTimeout(idle, timeout)
    original = await chain()
    if (process.platform === 'linux' && folder === '/var/tmp/vibe-kanban/worktrees') {
      const uid = process.getuid?.()
      if (uid === undefined || original.slice(-2).some(stat =>
        stat.uid !== BigInt(uid) || (stat.mode & 0o022n) !== 0n)) throw new Error('Unsupported folder')
    }
    check()
    checkpoint?.root(stamp(original,true))
    if (!await canStart()) throw new Error('cancelled')
    check()
    stage = 'measurement'
    started = performance.now()
    report()
    ticker = setInterval(report, 250)
    await chain(original)
    const measured = await visit(folder, original[original.length-1], 0, 3)
    await chain(original)
    check()
    if (checkpoint && measured) checkpoint.measured('.',direct,directIncomplete,directOverflow)
    report()
    if (inventory) inventory.scannedAt = Date.now()
    return values()
  }

  try {
    return await Promise.race([run(), interrupted])
  } catch (err) {
    const error = err as NodeJS.ErrnoException & {detail?: string}
    const reason = signal.aborted ? 'cancelled' : ['idle','cancelled','paused','changed','overflow','too_large'].includes(error.message)
      ? error.message : stage
    const detail = error.detail ?? (['idle','cancelled','paused','overflow','too_large'].includes(reason)
      ? reason : systemDetail(error.code))
    throw Object.assign(new Error(reason), {code: error.code, detail, entries: checked(), limit,
      idleMs: Math.round(performance.now() - lastActivity)})
  } finally {
    finished = true
    clearTimeout(timer)
    clearInterval(ticker)
    signal.removeEventListener('abort', cancel)
  }
}
