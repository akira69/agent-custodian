'use strict'

const app = 'Agent Custodian ' + require('./package.json').version
const { record, warn, registerDiagnostics } = require('./diagnostics')
const path = require('node:path')
const os = require('node:os')
const { Inventory } = require('./dist/inventory')
const { scan } = require('./dist/scanner')

function folderRows(text) {
  const values = JSON.parse(text)
  if (!Array.isArray(values) || values.length !== 7 ||
      values.some(n => !Number.isSafeInteger(n) || n < 0) ||
      JSON.stringify(values) + '\n' !== text) throw new Error('Invalid snapshot')
  const [files, folders, skipped, ...groups] = values
  const total = groups.reduce((a, b) => a + b)
  if (!Number.isSafeInteger(total) || !Number.isSafeInteger(files + folders + skipped)) throw new Error('Invalid totals')
  function format(bytes) {
    const exact = bytes.toLocaleString() + ' bytes'
    return bytes < 1048576 ? exact : (bytes / 1048576).toFixed(1) + ' MiB · ' + exact
  }
  return [
    'Advisory snapshot · ' + new Date().toLocaleTimeString(),
    'Logical size · ' + format(total),
    files + ' files · ' + folders + ' subfolders',
    ...['Dependencies', 'Build output', 'Caches', 'Other'].map((name, i) => name + ' · ' + format(groups[i])),
    skipped + ' entries skipped · excludes links and .git',
    'Protection and recovery status unknown · no cleanup authorization'
  ]
}

async function measure(...args) {
  const values = await scan(...args)
  return folderRows(JSON.stringify(values) + '\n')
}

function progressMessage(count, seconds, rate, bytes) {
  const size = require('./dashboard').size(bytes)
  const speed = rate > 0 && rate < 0.1 ? '<0.1' :
    rate.toLocaleString(undefined, { maximumFractionDigits: rate < 10 ? 1 : 0 })
  const label = count === 1 ? ' entry' : ' entries'
  return count.toLocaleString() + label + ' · ' + speed + '/s · ' + size + ' · ' + seconds + 's'
}

function trusted(api) {
  return api.workspace.isTrusted && !api.env.remoteName &&
    api.env.uiKind === api.UIKind.Desktop
}

async function pickAgent(api) {
  const additionalRoots = api.workspace.getConfiguration?.('agentCustodian')?.get('additionalRoots')
  const options = require('./discovery').agentOptions({home:os.homedir(),additionalRoots})
  const chosen = await api.window.showQuickPick(options, {
    title:'Scan Agent Storage', placeHolder:'Choose one local data folder to measure. Use Scan Folder for other locations.'
  })
  return chosen && {uri:api.Uri.file(chosen.description), agent:chosen.label}
}

function readSettings(api) {
  const config = api.workspace.getConfiguration?.('agentCustodian')
  const number = (key,fallback,min,max) => {
    const n = config?.get(key)
    return Number.isSafeInteger(n) && n >= min && n <= max ? n : fallback
  }
  const names = config?.get('excludeNames')
  return {
    depth:number('maxDepth',64,0,64),
    minimum:number('minBytes',0,0,Number.MAX_SAFE_INTEGER),
    staleDays:number('staleDays',14,1,36500),
    exclusions:[...new Set(Array.isArray(names) ? names.filter(n=>typeof n==='string').map(n=>n.toLowerCase()) : [])].sort()
  }
}

function distinctRoots(uris) {
  const selected = []
  for (const uri of [...uris].sort((a,b)=>a.fsPath.length-b.fsPath.length)) {
    if (selected.some(parent=>{
      const rel = path.relative(parent.fsPath,uri.fsPath)
      return !rel || (!path.isAbsolute(rel) && rel!=='..' && !rel.startsWith('..'+path.sep))
    })) continue
    selected.push(uri)
  }
  return selected
}

const settingsKey = api => JSON.stringify(readSettings(api))

async function reviewProgress(api, session, signal, ids, onInventory) {
  if (!trusted(api) || session.settingsKey !== settingsKey(api) || signal.aborted) return
  const settings = readSettings(api)
  return api.window.withProgress({
    location:api.ProgressLocation.Notification,title:'Measuring folders',cancellable:true
  },async (progress,token)=>{
    const controller = new AbortController()
    const cancel = () => controller.abort()
    const listener = token.onCancellationRequested(cancel)
    signal.addEventListener('abort',cancel,{once:true})
    try {
      if (token.isCancellationRequested || signal.aborted) return
      const started = performance.now()
      progress.report({message:'Opening folders…'})
      const options = {
        current:()=>trusted(api) && session.settingsKey === settingsKey(api),
        settings,retainInventory:!!onInventory,onComplete:onInventory,
        progress:(...counts)=>progress.report({message:progressMessage(...counts)})
      }
      const summary = ids ? await session.retry(ids,controller.signal,options) :
        await session.resume(controller.signal,options)
      if (controller.signal.aborted || !options.current() || summary.status === 'cancelled') return
      require('./diagnostics').recordReview(api,started,summary)
      return summary
    } finally {
      listener.dispose()
      signal.removeEventListener('abort',cancel)
    }
  })
}

async function refresh(api, signal, mode = 'folder', onInventory, reviewSession) {
  const { window } = api
  if (!trusted(api)) throw new Error('Local desktop required')
  const agent = mode === 'agent' ? await pickAgent(api) : undefined
  const picked = mode === 'agent' ? agent && [agent.uri] : await window.showOpenDialog({
    title: app + ' · Scan Folder', openLabel: 'Scan Folder',
    canSelectFiles: false, canSelectFolders: true, canSelectMany: true,
    availableFileSystems: ['file']
  })
  if (!picked?.length || signal.aborted) return
  const current = () => !signal.aborted && trusted(api)
  if (!current() || picked.some(uri=>uri.scheme !== 'file' || uri.authority || uri.query || uri.fragment)) {
    throw new Error('Invalid folder')
  }
  const roots = distinctRoots(picked)
  if (mode === 'folder' && reviewSession) {
    const {createSession} = require('./dist/scanSession')
    const session = createSession(roots.map(uri=>uri.fsPath),settingsKey(api))
    reviewSession.start(session)
    const results = []
    const summary = await reviewProgress(api,session,signal,undefined,(inventory,values)=>{
      results.push({inventory,values,rows:folderRows(JSON.stringify(values)+'\n')})
    })
    if (!summary) return
    if (summary.status !== 'complete' || results.length !== roots.length) return {review:summary}
    const first = results[0]
    onInventory?.(first.inventory,first.values,results)
    return first.rows
  }
  const options = readSettings(api)
  return window.withProgress({
    location: api.ProgressLocation.Notification, title: 'Measuring folder', cancellable: true
  }, async (progress, token) => {
    let stage = 'opening', activeRoot
    let entries = 0, completed = 0
    const review = mode === 'folder' ? {attempted:0,retries:0,gaps:[],advisoryOnly:false} : undefined
    const started = performance.now()
    const controller = new AbortController()
    const cancel = () => controller.abort()
    const listener = token.onCancellationRequested(cancel)
    signal.addEventListener('abort', cancel)
    try {
      if (!current() || token.isCancellationRequested) return
      progress.report({ message: 'Opening folder…' })
      const results = []
      for (const uri of roots) {
        activeRoot = uri
        stage = 'opening'
        completed = entries
        const prefix = roots.length>1 ? (results.length+1)+'/'+roots.length+' · ' : ''
        let inventory = new Inventory(uri.fsPath,agent?.agent,options)
        const firstGap = review?.gaps.length
        const retries = review?.retries
        const gapPathBytes = review?.gapPathBytes
        const gapOverflow = review?.gapOverflow
        const values = await scan(uri.fsPath, async () => {
          if (!current() || controller.signal.aborted) return false
          stage = 'scanning'
          return true
        }, controller.signal, 30000, (count, seconds, rate, bytes) => {
          entries = completed + count
          progress.report({ message: prefix + progressMessage(count, seconds, rate, bytes) })
        }, inventory, false, 1_000_000 - completed, review).catch(error => {
          if (!review || roots.length === 1 || !['identity_unavailable','identity_changed','redirected'].includes(error.detail)) throw error
          review.advisoryOnly = true
          review.gaps.length = firstGap
          review.gapPathBytes = gapPathBytes
          review.gapOverflow = gapOverflow
          const counts = review.reasonCounts ??= {}
          counts[error.detail] = (counts[error.detail] ?? 0) + 1
          inventory = undefined
          return undefined
        })
        if (review?.advisoryOnly) inventory = undefined
        if (review) entries = review.attempted
        if (!current() || controller.signal.aborted) return
        if (!values) {
          results.push({failure:'Folder identity could not be verified'})
          continue
        }
        const rows = folderRows(JSON.stringify(values) + '\n')
        results.push({inventory,values,rows,firstGap,lastGap:review?.gaps.length,
          retries:review ? review.retries - retries : 0})
      }
      if (review?.advisoryOnly) {
        for (const result of results) result.inventory = undefined
        record(api, stage, 'review-only', started, entries, undefined, review.reasonCounts)
        return require('./explorer').advisoryRows(results, review)
      }
      const first = results[0]
      onInventory?.(first.inventory,first.values,results)
      record(api, stage, 'complete', started, entries)
      return first.rows
    } catch (error) {
      if (!current() || controller.signal.aborted || error.message === 'cancelled') return
      const count = Number.isSafeInteger(error.entries) ? error.entries : entries - completed
      const reasons = new Map([
        ['too_large', 'Folder selection too large for one scan. Reached the 1,000,000 entry limit. Scan smaller subfolders separately.'],
        ['changed', 'Folder identity could not be verified. Choose a stable local folder outside links.'],
        ['overflow', 'The measured size exceeds the supported range. Choose a smaller folder.'],
        ['open', 'Cannot open this folder. Choose an accessible local folder outside links or synced placeholders.'],
        ['Unsupported folder', 'Choose a local project folder below the drive root.'],
        ['idle', 'Scan timed out after 30 seconds without progress ('+count.toLocaleString()+' entries checked). Try a smaller local subfolder.'],
        ['measurement', 'A directory changed or could not be measured. Pause writes or try a smaller subfolder.']
      ])
      const code = reasons.has(error.message) ? error.message : 'unexpected'
      if (Number.isSafeInteger(error.entries)) error.entries += completed
      const reasonCounts = review?.reasonCounts
      if (reasonCounts && error.detail) reasonCounts[error.detail] = (reasonCounts[error.detail] ?? 0) + 1
      const text = record(api, stage, code, started, entries, error, reasonCounts)
      let reason = reasons.get(code) || 'Could not measure this local folder.'
      if (error.detail === 'metadata') reason = 'Folder contents changed during measurement. Try a fresh scan.'
      if (['EPERM','EACCES'].includes(error.code)) reason = 'Folder access denied. Choose a folder you have permission to read.'
      if (['ENOMEM','EMFILE','ENFILE'].includes(error.code)) reason = 'Scan hit a memory or open-file limit. Close other work or scan a smaller folder.'
      if (roots.length > 1) reason = 'Folder '+(roots.indexOf(activeRoot)+1)+' of '+roots.length+'. '+reason
      if (error.code === 'ENOENT') reason = 'A folder or file disappeared. Retry on a stable local project.'
      // An undismissed warning must not keep the progress notification running.
      void warn(api, app + ' · ' + reason, text)
    } finally {
      listener.dispose()
      signal.removeEventListener('abort', cancel)
    }
  })
}

module.exports = { progressMessage, registerDiagnostics, refresh, measure, folderRows, reviewProgress, settingsKey, trusted }
