import { randomUUID } from 'node:crypto'
import { isAbsolute, relative, sep } from 'node:path'
import { Inventory } from './inventory'
import { scan, type ReviewProgress, type ScanCheckpoint } from './scanner'

const ENTRY_LIMIT = 1_000_000
const UNIT_LIMIT = 4096
const GAP_LIMIT = 1000
const PATH_LIMIT = 4 * 1024 * 1024

type Unit = {
  id: string, root: number, path: string, stamp: string,
  values?: number[], measuredAt?: number, incomplete?: boolean
}
type Gap = {
  unitId?: string, root: number, path: string, reason: string, attempts: number
}
type Root = { id: string, path: string, index: number, stamp?: string, units: Map<string,Unit>, gaps: Gap[] }
type Status = 'paused' | 'partial' | 'complete' | 'resumed' | 'stale' | 'cancelled'
type Settings = Inventory['options']
type RunOptions = {
  settings?: Settings
  current?: () => boolean
  progress?: (count: number, seconds: number, rate: number, bytes: number) => void
  retainInventory?: boolean
  onComplete?: (inventory: Inventory, values: number[]) => void
}
export type Summary = {
  id: string, status: Status, measuredBytes: number, measuredFiles: number, attempted: number,
  startedAt: number, finishedAt: number, retries: number, reused: number, limited: boolean,
  gapOverflow: number, unitOverflow: number, gaps: Gap[], units: Omit<Unit,'stamp'>[]
}
export type ScanSession = {
  id: string, settingsKey: string,
  pause(): void,
  resume(signal: AbortSignal, options?: RunOptions): Promise<Summary>,
  retry(ids: string[], signal: AbortSignal, options?: RunOptions): Promise<Summary>
}

export function createSession(roots: string[], settingsKey: string): ScanSession {
  const id = randomUUID()
  const startedAt = Date.now()
  const selected: Root[] = []
  let rootPathBytes = 0
  let rootOverflow = 0
  for (const path of [...roots].sort((a,b)=>a.length-b.length)) {
    if (selected.some(root=>{
      const rel = relative(root.path,path)
      return !rel || (!isAbsolute(rel) && rel !== '..' && !rel.startsWith('..'+sep))
    })) continue
    const bytes = Buffer.byteLength(path)
    if (selected.length >= UNIT_LIMIT || rootPathBytes + bytes > PATH_LIMIT) {
      rootOverflow++
      continue
    }
    rootPathBytes += bytes
    selected.push({id:randomUUID(),path,index:selected.length+1,units:new Map(),gaps:[]})
  }
  let running: AbortController | undefined
  let stopping = false
  let limited = false
  let attempted = 0
  let retries = 0
  let reused = 0
  let unitOverflow = rootOverflow
  let gapOverflow = 0
  let started = false

  function summary(status: Status): Summary {
    const units = selected.flatMap(root=>[...root.units.values()].map(({stamp,...unit})=>({
      ...unit, values:unit.values?.slice()
    })))
    let measuredBytes = 0
    let measuredFiles = 0
    for (const unit of units) {
      measuredFiles += unit.values?.[0] ?? 0
      measuredBytes += unit.values?.slice(3).reduce((a,b)=>a+b,0) ?? 0
    }
    return {
      id,status,measuredBytes,measuredFiles,attempted,startedAt,finishedAt:Date.now(),
      retries,reused,limited:limited || rootOverflow > 0,unitOverflow,gapOverflow,units,gaps:selected.flatMap(root=>root.gaps.map(gap=>({...gap})))
    }
  }

  async function run(signal: AbortSignal, options: RunOptions = {}, ids?: string[]) {
    const targets = new Set(ids)
    const current = () => !signal.aborted && (options.current?.() ?? true)
    if (running || !current()) return summary('cancelled')
    if (limited) return summary('partial')
    if (ids && (!ids.length || ids.some(target=>!selected.some(root=>root.gaps.some(gap=>gap.unitId===target) || [...root.units.values()].some(unit=>unit.id===target))))) {
      return {...summary('stale'),reused:0}
    }
    const controller = new AbortController()
    running = controller
    stopping = false
    const cancel = () => controller.abort()
    signal.addEventListener('abort',cancel,{once:true})
    const resumed = started
    started = true
    attempted = 0
    reused = 0
    retries += targets.size
    let autoRetries = 0
    let invalidTarget = false
    try {
      let pathBytes = selected.reduce((bytes,root)=>bytes+Buffer.byteLength(root.path)+
        [...root.units.values()].reduce((sum,unit)=>sum+Buffer.byteLength(unit.path),0)+
        root.gaps.reduce((sum,gap)=>sum+Buffer.byteLength(gap.path),0),0)
      let unitCount = selected.reduce((count,root)=>count+root.units.size,0)
      let gapCount = selected.reduce((count,root)=>count+root.gaps.length,0)
      function forget(root: Root) {
        for (const unit of root.units.values()) pathBytes -= Buffer.byteLength(unit.path)
        for (const gap of root.gaps) pathBytes -= Buffer.byteLength(gap.path)
        unitCount -= root.units.size
        gapCount -= root.gaps.length
        root.units.clear()
        root.gaps = []
      }
      for (const root of selected) {
        if (controller.signal.aborted || !current() || limited) break
        // Visit only selected roots for a targeted retry. Resuming checks all root stamps.
        if (ids && !targets.has(root.id) && ![...root.units.values()].some(unit=>targets.has(unit.id))) continue
        const hasCredit = () => !controller.signal.aborted && current()
        function addGap(gap: Gap) {
          const length = Buffer.byteLength(gap.path)
          if (gapCount >= GAP_LIMIT || pathBytes + length > PATH_LIMIT) {
            gapOverflow++
            return
          }
          root.gaps.push(gap)
          gapCount++
          pathBytes += length
        }
        const review: ReviewProgress = {attempted:0,retries:0,retryLimit:64-autoRetries,gaps:[],advisoryOnly:false}
        let opened = false
        const ensureUnit = (path: string, stamp: string) => {
          const old = root.units.get(path)
          if (old?.stamp === stamp) return old
          if (!old && (unitCount >= UNIT_LIMIT || pathBytes + Buffer.byteLength(path) > PATH_LIMIT)) {
            unitOverflow++
            throw new Error('too_large')
          }
          if (!old) {
            unitCount++
            pathBytes += Buffer.byteLength(path)
          }
          const unit: Unit = {id:randomUUID(),root:root.index,path,stamp}
          root.units.set(path,unit)
          return unit
        }
        const checkpoint: ScanCheckpoint = {
          options:options.settings,
          root(stamp) {
            if (!hasCredit()) return
            if (root.stamp !== stamp) {
              if (ids && root.stamp !== undefined && !targets.has(root.id)) invalidTarget = true
              forget(root)
            }
            root.stamp = stamp
            opened = true
            ensureUnit('.',stamp)
          },
          project(path,stamp) {
            if (!hasCredit()) return true
            const previous = root.units.get(path)
            const unit = ensureUnit(path,stamp)
            if (ids && !targets.has(root.id)) {
              if (previous && previous !== unit && targets.has(previous.id)) invalidTarget = true
              if (!targets.has(unit.id)) {
                if (unit.values && !unit.incomplete) reused++
                return true
              }
            } else if (unit.values && !unit.incomplete && !targets.has(unit.id)) {
              reused++
              return true
            }
            return false
          },
          measured(path,values,incomplete) {
            if (!hasCredit()) return
            const unit = root.units.get(path)!
            if (ids && path==='.' && !targets.has(root.id) && !targets.has(unit.id)) return
            const matches = (gap: Gap) => gap.unitId === unit.id || gap.path.split(sep)[0] === path
            root.gaps = root.gaps.filter(gap=>{
              if (!matches(gap)) return true
              gapCount--
              pathBytes -= Buffer.byteLength(gap.path)
              return false
            })
            Object.assign(unit,{values,measuredAt:Date.now(),incomplete})
          }
        }
        try {
          const inventory = !resumed && options.retainInventory ? new Inventory(root.path,undefined,options.settings) : undefined
          const values = await scan(root.path, async ()=>hasCredit(), controller.signal, 30000,
            (count,seconds,rate,bytes)=>options.progress?.(attempted+count,seconds,rate,bytes),
            inventory,false,ENTRY_LIMIT-attempted,review,checkpoint)
          if (hasCredit()) {
            root.gaps = root.gaps.filter(gap=>{
              if (gap.unitId !== root.id) return true
              gapCount--
              pathBytes -= Buffer.byteLength(gap.path)
              return false
            })
            if (inventory && !review.advisoryOnly) options.onComplete?.(inventory,values)
          }
        } catch (error) {
          if (!hasCredit()) break
          const failure = error as {message?: string, detail?: string}
          const reason = failure.detail ?? failure.message ?? 'io'
          if (['unsupported','identity_unavailable','identity_changed','redirected'].includes(reason)) {
            forget(root)
            root.stamp = undefined
            addGap({root:root.index,path:'.',reason,attempts:1})
            continue
          }
          if (!opened) forget(root)
          if (reason === 'too_large') limited = true
          addGap({root:root.index,path:'.',reason,attempts:1,unitId:root.id})
        } finally {
          attempted += review.attempted
          retries += review.retries
          autoRetries += review.retries
          gapOverflow += review.gapOverflow ?? 0
          if (current() && root.stamp) for (const gap of review.gaps) {
            const unit = root.units.get(gap.path.split(sep)[0]) ?? root.units.get('.')
            addGap({...gap,root:root.index,unitId:unit?.id})
          }
        }
      }
      if (!current()) {
        for (const root of selected) {root.units.clear(); root.gaps=[]}
        return summary('cancelled')
      }
      if (stopping) return summary('paused')
      if (invalidTarget && !limited) return summary('stale')
      const partial = limited || rootOverflow || gapOverflow || selected.some(root=>root.gaps.length || !root.units.size ||
        [...root.units.values()].some(unit=>!unit.values || unit.incomplete))
      return summary(partial ? 'partial' : resumed ? 'resumed' : 'complete')
    } finally {
      signal.removeEventListener('abort',cancel)
      running = undefined
    }
  }

  return {
    id,settingsKey,resume:run,retry:(ids,signal,options)=>run(signal,options,ids),
    pause() { if (running) { stopping = true; running.abort() } }
  }
}
