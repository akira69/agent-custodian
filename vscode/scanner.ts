import {spawn} from 'node:child_process'
import {join, isAbsolute} from 'node:path'
import {createInterface} from 'node:readline'

const groups = [
  new Set(['node_modules', '.venv', 'venv', 'vendor']),
  new Set(['dist', 'build', 'target', 'out', '.next']),
  new Set(['.cache', '__pycache__', '.pytest_cache', '.turbo'])
]

function check(valid: unknown): asserts valid {
  if (!valid) throw new Error('Invalid or incomplete folder measurement')
}

// Consume a depth-first directory cursor. Only request descent after checking
// the entry limit, depth and exclusions. Names never enter the result.
export class Scan {
  private stack = [3]
  private totals = [0, 0, 0, 0]
  private files = 0
  private folders = 0
  private skipped = 0
  private complete = false

  accept(line: string): 'Y' | 'N' | undefined {
    check(!this.complete)
    if (line === 'E') {
      check(!this.stack.length)
      this.complete = true
      return
    }
    const group = this.stack.at(-1)
    check(group !== undefined)
    if (line === 'U') {
      this.stack.pop()
      return
    }
    if (line === 'S') {
      this.skipped++
    } else if (/^F(0|[1-9]\d{0,15})$/.test(line)) {
      this.totals[group] += Number(line.slice(1))
      check(Number.isSafeInteger(this.totals[group]))
      this.files++
    } else {
      check(/^D(?:[a-f0-9]{2}){1,1024}$/.test(line))
      const name = Buffer.from(line.slice(1), 'hex').toString('utf8').toLowerCase()
      if (name === '.git' || this.stack.length > 64) {
        this.skipped++
        return 'N'
      }
      const index = groups.findIndex(set => set.has(name))
      this.stack.push(group === 3 && index >= 0 ? index : group)
      this.folders++
      return 'Y'
    }
  }

  result(): number[] {
    check(this.complete && Number.isSafeInteger(this.totals.reduce((a,b) => a+b)))
    return [this.files, this.folders, this.skipped, ...this.totals]
  }
}

export async function scan(folder: string, confirm: () => Promise<boolean>, signal: AbortSignal, timeout = 30000, progress: (count: number, seconds: number) => void = () => {}) {
  const win = process.platform === 'win32'
  if (signal.aborted || !isAbsolute(folder) || (win && !/^[A-Za-z]:\\[^\\]/.test(folder)) ||
      (!win && (!/^\/[^/]/.test(folder) || folder.split('/').some(p => ['.', '..', '.git'].includes(p.toLowerCase())))) ||
      Buffer.from(folder).toString() !== folder || Buffer.byteLength(folder)>4095 || /[\x00-\x1f\x7f]/.test(folder)) {
    throw new Error('Unsupported folder')
  }
  // Windows can deny launch before spawn returns a ChildProcess.
  let child
  try {
    child = spawn(join(__dirname, win ? 'list.exe' : 'list'), [folder], {
      cwd: __dirname, env: win ? { SystemRoot: process.env.SystemRoot } : {},
      windowsHide: true, shell: false
    })
  } catch (error) {
    const code = (error as NodeJS.ErrnoException)?.code
    throw Object.assign(new Error('launch'), { code, entries: 0 })
  }
  const scan = new Scan()
  let stopped = false
  const stop = () => {
    stopped = true
    child.kill('SIGKILL')
  }
  let failure = 'open'
  let helperError: string | undefined
  let lastActivity = performance.now()
  let count = 0
  let lastCount = -1
  let lastSecond = -1
  let startedAt = 0
  let ticker: NodeJS.Timeout | undefined
  // UI ticks never refresh the idle timeout. Only helper output does.
  const report = () => {
    if (stopped || signal.aborted) return
    const seconds = Math.floor((performance.now() - startedAt) / 1000)
    if (count === lastCount && seconds === lastSecond) return
    lastCount = count
    lastSecond = seconds
    progress(count, seconds)
  }
  let deadline: NodeJS.Timeout | undefined
  let idle = setTimeout(() => { failure = 'idle'; stop() }, timeout)
  const started = () => {
    failure = 'measurement'
    startedAt = performance.now()
    report()
    ticker = setInterval(report, 250)
    deadline = setTimeout(() => { failure = 'deadline'; stop() }, 300000)
  }
  child.on('error', (err: NodeJS.ErrnoException) => { failure = 'launch'; helperError = err.code })
  signal.addEventListener('abort', stop, { once: true })
  const closed = new Promise<boolean>(resolve => child.once('close', code => resolve(code === 0)))
  for (const stream of [child, child.stdin, child.stdout, child.stderr]) stream.on('error', stop)
  child.stderr.on('data', stop)
  const lines = createInterface({input: child.stdout, crlfDelay: Infinity})
  let ready = false
  try {
    for await (const line of lines) {
      check(!stopped)
      lastActivity = performance.now()
      idle.refresh()
      if (!ready) {
        check(line === 'R')
        clearTimeout(idle)
        const choiceTimer = setTimeout(() => { failure = 'confirmation'; stop() }, 120000)
        try {
          const choice = await Promise.race([confirm(), closed.then(() => false)])
          check(!stopped)
          if (!choice) throw new Error('cancelled')
        } finally {
          clearTimeout(choiceTimer)
        }
        idle = setTimeout(() => { failure = 'idle'; stop() }, timeout)
        started()
        child.stdin.write('Y')
        ready = true
      } else {
        const answer = scan.accept(line)
        if (line !== 'U' && line !== 'E' && ++count === 1) report()
        if (answer) child.stdin.write(answer)
      }
    }
    check(await closed && !stopped && ready)
    const result = scan.result()
    report()
    return result
  } catch (error) {
    if (signal.aborted) throw new Error("cancelled")
    if (error instanceof Error && error.message === 'cancelled') throw error
    throw Object.assign(new Error(failure), {
      exitCode: child.exitCode, code: helperError, entries: count,
      idleMs: Math.round(performance.now() - lastActivity)
    })
  } finally {
    clearTimeout(idle)
    clearTimeout(deadline)
    clearInterval(ticker)
    signal.removeEventListener('abort', stop)
    lines.close()
    if (child.exitCode === null) stop()
  }
}
