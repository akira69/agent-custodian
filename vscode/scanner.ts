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

function stable(a: BigIntStats, b: BigIntStats) {
  return same(a,b) && b.isDirectory() && !b.isSymbolicLink() &&
    a.mtimeNs === b.mtimeNs && a.ctimeNs === b.ctimeNs
}

export async function scan(folder: string, confirm: () => Promise<boolean>, signal: AbortSignal,
  timeout = 30000, progress: (count: number, seconds: number) => void = () => {}) {
  if (signal.aborted) throw new Error('Unsupported folder')
  const {root, parts} = selection(folder)
  const totals = [0, 0, 0, 0]
  let files = 0, folders = 0, skipped = 0
  let lastActivity = performance.now()
  let stage = 'open'
  let finished = false
  let timer: NodeJS.Timeout | undefined
  let ticker: NodeJS.Timeout | undefined
  let deadline: NodeJS.Timeout | undefined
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

  // Recheck all selected ancestors after the modal and before publishing.
  async function chain(previous?: BigIntStats[]) {
    const pathStats: BigIntStats[] = []
    let current = root
    for (const part of parts) {
      check()
      current = join(current, part)
      const stat = await lstat(current, {bigint: true})
      if (!stat.isDirectory() || stat.isSymbolicLink() || !stat.ino ||
          (previous && !same(previous[pathStats.length], stat))) throw new Error('changed')
      pathStats.push(stat)
    }
    check()
    if (relative(folder, await realpath(folder)) !== '') throw new Error('changed')
    return pathStats
  }

  let started = 0, lastCount = -1, lastSecond = -1
  function report() {
    const seconds = Math.floor((performance.now() - started) / 1000)
    if (finished || signal.aborted || (lastCount === count() && lastSecond === seconds)) return
    lastCount = count()
    lastSecond = seconds
    progress(lastCount, seconds)
  }

  async function verify(path: string, before: BigIntStats) {
    check()
    if (relative(path, await realpath(path)) !== '') throw new Error('changed')
    check()
    if (!stable(before, await lstat(path, {bigint:true}))) throw new Error('changed')
    check()
  }

  async function visit(path: string, before: BigIntStats, depth: number, group: number) {
    await verify(path, before)
    const dir = await opendir(path, {bufferSize: 64})
    try {
      await verify(path, before)
      for (;;) {
        check()
        const item = await dir.read()
        check()
        if (!item) break
        const key = item.name.toLowerCase()
        if (key === '.git' || item.isSymbolicLink() || !validName(item.name)) {
          skipped++
        } else {
          const child = join(path, item.name)
          const stat = await lstat(child, {bigint: true})
          check()
          if (stat.isSymbolicLink() || stat.dev !== before.dev) {
            skipped++
          } else if (stat.isFile()) {
            const size = Number(stat.size)
            if (size < 0 || !Number.isSafeInteger(totals[group] + size)) throw new Error('overflow')
            totals[group] += size
            files++
          } else if (stat.isDirectory() && depth < 64) {
            const index = groups.findIndex(names => names.has(key))
            folders++
            if (count() === 1) report()
            await visit(child, stat, depth+1, group === 3 && index >= 0 ? index : group)
          } else {
            skipped++
          }
        }
        if (count() === 1) report()
      }
    } finally {
      await dir.close()
    }
    await verify(path, before)
  }

  async function run() {
    timer = setTimeout(idle, timeout)
    const original = await chain()
    check()
    clearTimeout(timer)
    timer = undefined
    stage = 'confirmation'
    deadline = setTimeout(() => interrupt(new Error('confirmation')), 120000)
    if (!await confirm()) throw new Error('cancelled')
    check()
    clearTimeout(deadline)
    stage = 'measurement'
    deadline = setTimeout(() => interrupt(new Error('deadline')), 300000)
    timer = setTimeout(idle, timeout)
    started = performance.now()
    report()
    ticker = setInterval(report, 250)
    await chain(original)
    await visit(folder, original[original.length-1], 0, 3)
    await chain(original)
    check()
    if (!Number.isSafeInteger(totals.reduce((a,b) => a+b))) throw new Error('overflow')
    report()
    return [files, folders, skipped, ...totals]
  }

  try {
    return await Promise.race([run(), interrupted])
  } catch (err) {
    const error = err as NodeJS.ErrnoException
    const reason = ['idle','confirmation','cancelled','deadline','changed','overflow'].includes(error.message)
      ? error.message : stage
    throw Object.assign(new Error(reason), {code: error.code, entries: count(),
      idleMs: Math.round(performance.now() - lastActivity)})
  } finally {
    finished = true
    clearTimeout(timer)
    clearTimeout(deadline)
    clearInterval(ticker)
    signal.removeEventListener('abort', cancel)
  }
}
