'use strict'
const path=require('node:path')
const {createHash,randomUUID}=require('node:crypto')
const hash=value=>createHash('sha256').update(value).digest('hex')
const fold=p=>p.normalize('NFC').toUpperCase()
const storage='custodian.taskActivity.v1'
const limit=1000

// Key the outermost review target once, even for nested tool output.
function nameOf(item) {
  const parts=[]
  for(let d=item;d?.parent;d=d.parent) parts.unshift(d.name)
  return parts.join(path.sep)
}
function items(index) {
  return new Set([...index.worktrees,...index.artifacts.flatMap(d=>d.children),...index.artifactFiles,
    ...(index.repositories||[]).filter(d=>d!==index.root)])
}
function checkouts(index) {
  return new Set((index.repositories||[]).filter(d=>d!==index.root).map(d=>fold(nameOf(d))))
}
function within(root,file) {
  const rel=path.relative(fold(root),fold(file))
  return !path.isAbsolute(rel) && rel!=='..' && !rel.startsWith('..'+path.sep)
}
function target(root,file,repos) {
  const rel=path.relative(root,file)
  if (!rel || path.isAbsolute(rel)) return
  const parts=rel.split(path.sep)
  if (parts.includes('..') || parts.some(p=>p.toLowerCase()==='.git')) return
  const i=parts.findIndex(p=>/^(?:worktrees|workspaces|.*\.worktrees|[._-]?(?:local[._ -]?)?artifacts?)$/i.test(p))
  let name=i>=0 && parts[i+1]?parts.slice(0,i+2).join(path.sep):undefined
  if (repos.size) {
    let prefix=''
    for(const part of parts) {
      prefix=prefix?prefix+path.sep+part:part
      if (repos.has(fold(prefix))) { name=prefix;break }
      if (prefix===name) break
    }
  }
  if (!name) return
  return {id:hash(fold(path.join(root,name))),name}
}

function tracker(api,context,current,refresh,busy) {
  const {workspace,window,tasks}=api
  const state=context.workspaceState
  const records=new Map(state?.get?.(storage)??[])
  const pending=new Map()
  let session,dialog=false,disposed=false
  const valid=()=>!disposed && workspace.isTrusted && !api.env.remoteName && api.env.uiKind===api.UIKind.Desktop
  const save=()=>Promise.resolve(state.update(storage,[...records])).catch(()=>window.showWarningMessage('Could not save local task observations.'))
  function attach(index) {
    if (!index || !valid()) return
    for (const item of index.observations||[]) delete item.activity
    index.observations=[]
    // Some watchers coalesce an entire new directory into its parent event.
    // Timing can only place a hold. It cannot establish task ownership.
    const rootKey=hash(fold(index.folder))
    const windows=pending.get(rootKey)||[]
    const ready=windows.filter(w=>w.before.deref()!==index && index.measuredAt>=w.end)
    if (!records.size && !ready.length) return
    const seen=new Map()
    let changed=false
    const repos=checkouts(index)
    const candidates=items(index)
    if (ready.length) {
      if (ready.length===windows.length) pending.delete(rootKey)
      else pending.set(rootKey,windows.filter(w=>!ready.includes(w)))
      for (const item of candidates) {
        const key=target(index.folder,path.join(index.folder,nameOf(item)),repos)
        if (!key || records.has(key.id) || records.size>=limit) continue
        if (!ready.some(w=>item.newest>=w.start && item.newest<=w.end && !w.prior.has(key.id))) continue
        records.set(key.id,{hold:true,label:'Unconfirmed activity',at:item.newest})
        changed=true
      }
    }
    // A checkout can first appear on the rescan. Roll any earlier descendant
    // observations into a single held checkout rather than losing the hold.
    for (const item of candidates) {
      const name=nameOf(item)
      const file=path.join(index.folder,name)
      const key=target(index.folder,file,repos)
      const id=hash(fold(file))
      if (!key || key.id===id || !records.has(id)) continue
      const owner=records.get(key.id) || records.get(id)
      owner.hold=true
      owner.label='Nested activity'
      records.set(key.id,owner)
      records.delete(id)
      changed=true
    }
    for (const item of candidates) {
      const name=nameOf(item)
      const key=target(index.folder,path.join(index.folder,name),repos)
      if (key?.name!==name) continue
      const r=records.get(key.id)
      if (!r) continue
      const stamp=item.fingerprint || (item.mtimeNs!=null && hash([item.dev,item.ino,item.mtimeNs,item.ctimeNs].join('/')))
      if (seen.has(key.id)) {
        seen.get(key.id).activity.hold=true
        r.hold=true
        changed=true
      }
      seen.set(key.id,item)
      if (!session && r.finished && index.scannedAt>=r.finished && stamp) {
        if (!r.stamp) {r.stamp=stamp;changed=true}
        else if (r.stamp!==stamp) {r.hold=true;changed=true}
      }
      const hold=!!(session || r.hold || !r.finished || !stamp || r.stamp!==stamp || index.scannedAt<r.finished)
      item.activity={label:r.label,hold,at:r.at}
      index.observations.push(item)
    }
    if (changed) void save()
  }
  function finish(ok) {
    const s=session
    if (!s) return
    session=undefined
    for(const d of s.listeners) d.dispose()
    for (const r of records.values()) if (r.run===s.id) {
      r.hold ||= !ok || s.overlap || s.full
      if (s.overlap) r.label='Overlapping tasks'
      if (ok) r.finished=Date.now()
    }
    if (!disposed && valid()) {
      const windows=pending.get(s.rootKey)||[]
      pending.set(s.rootKey,[...windows.slice(-7),{start:s.start,end:Date.now(),prior:s.prior,before:s.before}])
    }
    if (!disposed) {
      refresh()
      window.showInformationMessage('Tracking stopped. Scan again to match observed paths to current items.')
    }
    return save()
  }
  function start(index,folder,execution,label) {
    const root=index.folder
    const watcher=workspace.createFileSystemWatcher(new api.RelativePattern(folder,'**/*'))
    const s=session={id:randomUUID(),listeners:[watcher],execution,overlap:false,full:false}
    s.start=Date.now()
    s.rootKey=hash(fold(root))
    s.before=new WeakRef(index)
    const prior=s.prior=new Set()
    const repos=checkouts(index)
    for (const item of items(index)) prior.add(hash(fold(path.join(root,nameOf(item)))))
    const affected=e=>{
      const folder=e.task.scope?.uri?.fsPath
      return !folder || within(root,folder) || within(folder,root)
    }
    s.overlap=tasks.taskExecutions.some(e=>e!==execution && affected(e))
    function observe(uri,kind) {
      if (session!==s) return
      if (!valid()) return void finish(false)
      if (uri.scheme!=='file' || uri.authority) return
      const key=target(root,uri.fsPath,repos)
      if (!key) return
      let r=records.get(key.id)
      if (!r) {
        if (records.size>=limit) {
          if (!s.full) window.showWarningMessage('Task history full. Clear observations before another session.')
          s.full=true
          return
        }
        r={label,run:s.id,at:Date.now(),hold:kind!=='create' || prior.has(key.id)}
        records.set(key.id,r)
      }
      if (r.run!==s.id) {r.hold=true;r.label='Multiple sessions'}
      if (kind==='delete') r.hold=true
      r.last=Date.now()
    }
    s.listeners.push(watcher.onDidCreate(u=>observe(u,'create')),watcher.onDidChange(u=>observe(u,'change')),
      watcher.onDidDelete(u=>observe(u,'delete')),workspace.onDidChangeWorkspaceFolders(()=>finish(false)),
      tasks.onDidStartTask(({execution:e})=>{if (e!==execution && affected(e)) s.overlap=true}),
      tasks.onDidEndTaskProcess(e=>{if (e.execution===execution) finish(e.exitCode===0)}),
      tasks.onDidEndTask(e=>{if (e.execution===execution) finish(false)}))
    refresh()
  }
  async function manage() {
    if (dialog || busy() || !valid()) return
    dialog=true
    try {
      const index=current()
      if (session) {
        const s=session
        const options=s.execution?['Stop as incomplete']:['Mark task finished','Stop as incomplete']
        const result=await window.showQuickPick(options,{title:'Task activity · '+records.size+' observed paths in this workspace'})
        if (result && session===s) await finish(valid() && result==='Mark task finished')
        return
      }
      const folder=workspace.workspaceFolders?.find(f=>f.uri.scheme==='file' && !f.uri.authority && f.uri.fsPath===index?.folder)
      const choices=folder && !index.agent && !index.root.protected ? [
        ...tasks.taskExecutions.filter(e=>e.task.scope===folder).map(execution=>({label:'Link running task · '+execution.task.name,execution})),
        {label:'Track a manual agent task'}] : []
      if (records.size || pending.size) choices.push({label:'Clear local task observations',clear:true})
      if (!choices.length) return window.showInformationMessage('Scan an open local workspace root first.')
      const pick=await window.showQuickPick(choices,{title:'Task activity · watch worktrees and local artifacts only'})
      if (!pick || !valid() || busy()) return
      if (pick.clear) {
        if (await window.showWarningMessage('Clear task observations for this workspace?',{modal:true},'Clear')!=='Clear') return
        pending.clear()
        records.clear()
        await save()
        refresh()
        return
      }
      const label=await window.showInputBox({title:'Start task tracking',prompt:'Local label, e.g. Woody IT-42. Stored with hashed paths and times. No secrets. Events cannot prove authorship.',ignoreFocusOut:true})
      if (!label || !valid() || busy() || current()!==index || !workspace.workspaceFolders.includes(folder)) return
      if (!/^[\p{L}\p{N}][\p{L}\p{N} ._-]{0,63}$/u.test(label))
        return window.showWarningMessage('Use a short task label with letters, numbers, spaces, dots, dashes or underscores.')
      if (pick.execution && !tasks.taskExecutions.includes(pick.execution)) return window.showWarningMessage('Task already ended.')
      start(index,folder,pick.execution,label)
    } finally {dialog=false}
  }
  context.subscriptions.push(api.commands.registerCommand('agentCustodian.taskActivity',manage),
    {dispose(){ disposed=true;return finish(false) }})
  return {attach,count:()=>records.size,active:()=>!!session}
}
module.exports={tracker}
