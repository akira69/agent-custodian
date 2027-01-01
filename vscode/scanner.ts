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

export async function scan(folder: string, canStart: () => Promise<boolean>, signal: AbortSignal,
  timeout = 30000, progress: (count: number, seconds: number, entriesPerSecond: number, bytes: number) => void = () => {},
  inventory?: Inventory, fingerprint = false, limit = 1_000_000) {
  if (signal.aborted) throw new Error('Unsupported folder')
  const {root, parts} = selection(folder)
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
  function check() {
    if (finished || signal.aborted) throw new Error('cancelled')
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
    if (finished || signal.aborted || (lastCount === count() && lastSecond === seconds)) return
    lastCount = count()
    lastSecond = seconds
    const rate = elapsed > 0 ? lastCount / elapsed : 0
    progress(lastCount, seconds, rate, bytes)
  }

  async function verify(path: string, before: BigIntStats) {
    check()
    if (relative(path, await realpath(path)) !== '') throw changed('redirected')
    check()
    const after = await lstat(path, {bigint:true})
    verifyIdentity(before, after)
    if (changeKind(before, after, true) === 'metadata') throw changed('metadata')
    check()
  }

  const excluded = new Set(inventory?.options.exclusions)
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
    skip(path)
    inventory?.inaccessible.push(relative(folder, path))
  }
  async function visit(path: string, before: BigIntStats, depth: number, group: number, parent?: Directory, inheritDigest = false) {
    let dir
    try {
      await verify(path, before)
      dir = await opendir(path, {bufferSize: 64})
    } catch (error) {
      denied(error, path)
      return false
    }
    try {
      await verify(path, before)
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
        const item = await dir.read().catch(error => denied(error, path))
        check()
        if (!item) break
        if (count() >= limit) throw new Error('too_large')
        const key = item.name.toLowerCase()
        // Observe protection markers even when the caller filters them out.
        if (detail) {
          if (key === '.archive-ready') detail.ready = 'invalid'
          if (key === '.hold' || key === '.hg' || key === '.svn' || key === '.git') detail.containsProtected = true
          if (key === '.keep' || key === '.hold') detail.keep = true
          if (key === '.shared') detail.shared = true
          if (key === '.active') detail.active = true
          if (detail.keep || detail.shared || detail.active) detail.containsProtected = true
        }
        if (detail && key === '.git') inventory!.repositories.push(detail)
        if (excluded.has(key) || key === '.git' || item.isSymbolicLink() || !validName(item.name)) {
          skip(join(path,item.name))
        } else {
          const child = join(path, item.name)
          const stat = await lstat(child, {bigint: true}).catch(error => denied(error, child))
          if (!stat) continue
          check()
          if (stat.isSymbolicLink() || stat.dev !== before.dev) {
            skip(child)
          } else if (stat.isFile()) {
            const size = Number(stat.size)
            if (size < 0 || !Number.isSafeInteger(bytes + size)) throw new Error('overflow')
            if (detail && item.name === '.archive-ready' && size === 0 && stat.nlink === 1n) detail.ready = true
            if (size < (inventory?.options.minimum ?? 0)) {
              skip(child)
              if (count() === 1) report()
              continue
            }
            bytes += size
            totals[group] += size
            files++
            record(item.name,stat)
            if (detail) inventory!.file(detail, item.name, size, stat)
          } else if (stat.isDirectory() && depth < (inventory?.options.depth ?? 64)) {
            const index = groups.findIndex(names => names.has(key))
            if (!await visit(child, stat, depth+1, group === 3 && index >= 0 ? index : group, detail, !!digest)) continue
            if (digest && detail) {
              record(item.name,stat)
              digest.update(detail.children[detail.children.length-1].fingerprint!)
            }
          } else {
            skip(child)
          }
        }
        if (count() === 1) report()
      }
      await verify(path, before)
      if (detail) {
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
    const original = await chain()
    if (process.platform === 'linux' && folder === '/var/tmp/vibe-kanban/worktrees') {
      const uid = process.getuid?.()
      if (uid === undefined || original.slice(-2).some(stat =>
        stat.uid !== BigInt(uid) || (stat.mode & 0o022n) !== 0n)) throw new Error('Unsupported folder')
    }
    check()
    if (!await canStart()) throw new Error('cancelled')
    check()
    stage = 'measurement'
    started = performance.now()
    report()
    ticker = setInterval(report, 250)
    await chain(original)
    await visit(folder, original[original.length-1], 0, 3)
    await chain(original)
    check()
    report()
    if (inventory) inventory.scannedAt = Date.now()
    return [files, folders, skipped, ...totals]
  }

  try {
    return await Promise.race([run(), interrupted])
  } catch (err) {
    const error = err as NodeJS.ErrnoException & {detail?: string}
    const reason = ['idle','cancelled','changed','overflow','too_large'].includes(error.message)
      ? error.message : stage
    const detail = error.detail ?? (['idle','cancelled','overflow','too_large'].includes(reason)
      ? reason : systemDetail(error.code))
    throw Object.assign(new Error(reason), {code: error.code, detail, entries: count(), limit,
      idleMs: Math.round(performance.now() - lastActivity)})
  } finally {
    finished = true
    clearTimeout(timer)
    clearInterval(ticker)
    signal.removeEventListener('abort', cancel)
  }
}
