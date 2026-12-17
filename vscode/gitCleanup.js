'use strict'
const path=require('node:path')
const fs=require('node:fs/promises')
const {repository,inspectWorktree,inspectArtifact,Keep,same}=require('./gitChecks')
const {personal,inside,unsafe,canonical}=require('./recycle')
const {Inventory}=require('./dist/inventory')
const {scan}=require('./dist/scanner')
const {size}=require('./dashboard')
const holds=['.keep','.active','.shared','.hold','.hg','.svn']
const forbidden=/^(?:agent-runs|sessions|archived_sessions|quarantine|backups?|recovery|\.codex|\.claude|\.multica|\.cursor|\.copilot|\.git|shared|onedrive.*|dropbox|icloud.*|google drive)$/i
function check(ok,message='Changed since scan') { if (!ok) throw new Keep(message) }
function relative(item) {
  const names=[]
  for (let d=item;d?.parent;d=d.parent) names.unshift(d.name)
  return names.join(path.sep)
}
async function absent(file) {
  try { await fs.lstat(file);return false } catch(e) { if(e.code==='ENOENT') return true;throw e }
}
function available(api,target) {
  const open=[...api.workspace.textDocuments,...(api.workspace.workspaceFolders||[])]
  return !open.some(({uri})=>uri.scheme==='file' && (same(target,uri.fsPath)||inside(target,uri.fsPath))) &&
    !api.window.terminals?.some(t=>!t.exitStatus && (!t.shellIntegration?.cwd ||
      same(target,t.shellIntegration.cwd.fsPath)||inside(target,t.shellIntegration.cwd.fsPath)))
}
async function identity(index,item,tree) {
  for(let d=item;d;d=d.parent) check(!d.activity?.hold,'Unresolved task activity. Review before cleanup')
  if (tree) for (const observed of index.observations||[]) {
    if (!observed.activity?.hold) continue
    for (let d=observed.parent;d;d=d.parent) check(d!==item,'Unresolved task activity inside checkout')
  }
  const target=path.join(index.folder,relative(item))
  check(inside(index.folder,target) && !unsafe.test(target) && !target.split(path.sep).some(p=>forbidden.test(p)),'Protected location')
  check(!index.agent && !index.root.protected && !index.root.active && !index.root.shared && !index.root.keep,'Protected scan root')
  for(let p=path.dirname(index.folder);;p=path.dirname(p)) {
    const stat=await fs.lstat(p,{bigint:true})
    check(stat.isDirectory() && !stat.isSymbolicLink() &&
      (process.platform!=='win32' || stat.dev===index.root.dev),'Nonlocal or linked ancestor')
    for (const marker of holds) check(await absent(path.join(p,marker)),'Active, shared or held ancestor')
    if (p===path.dirname(p)) break
  }
  const chain=[]
  for(let d=item;d;d=d.parent) chain.unshift(d)
  let p=index.folder
  for(const d of chain) {
    if (d.parent) p=path.join(p,d.name)
    const stat=await fs.lstat(p,{bigint:true})
    check(stat.ino && stat.ino===d.ino && stat.dev===d.dev && stat.dev===index.root.dev && !stat.isSymbolicLink() &&
      same(p,await fs.realpath(p)))
    if (stat.isFile()) { check(d===item && !tree && !d.children && stat.nlink===1n);continue }
    check(stat.isDirectory())
    if (!tree && d===item) check(!d.protected,'Protected artifact directory')
    for (const marker of holds) check(await absent(path.join(p,marker)),'Active, shared or held folder')
    if (d!==index.root && !(tree && d===item)) check(await absent(path.join(p,'.git')),'Nested checkout')
    check(!d.agent && !d.active && !d.keep && !d.shared,'Agent, active or shared location')
    if (d!==item && d.protected && !(!tree && d===item.parent && index.artifacts.includes(d)) &&
        !(tree && d===item.parent && d.name.toLowerCase().endsWith('.worktrees'))) throw new Keep('Protected parent')
  }
  return target
}
function evidence(index,item) {
  const links=index.evidence?.linked
  check(!index.evidence?.ambiguous,'Ambiguous document path. Check case and rescan')
  if (!links) return ''
  const refs=links.get(item) || (!item.children && links.get(item.parent)) || []
  if (item.parent && (links.get(item.parent)||[]).some(e=>e.explicit?.has(item.parent) && (!e.plan || e.open)))
    throw new Keep('Parent referenced by a spec or unfinished plan')
  check(!refs.some(e=>!e.plan || e.open),'Referenced by a spec or unfinished plan')
  if (index.evidence?.finished?.has(item)) return ' · finished plan'
  if (!refs.length) return ''
  if (links.has(item)) return ' · plan reference'
  return refs.some(e=>e.explicit?.has(item.parent)) ? ' · plan references parent folder' :
    ' · plan mentions another path in this folder'
}
async function snapshot(index,item,tree,signal) {
  const target=await identity(index,item,tree)
  const fresh=new Inventory(target)
  if (!item.children) {
    const stat=await fs.lstat(target,{bigint:true})
    check(stat.isFile() && stat.size===BigInt(item.bytes) && stat.nlink===1n && stat.ino===item.ino)
    check(stat.mtimeNs===item.mtimeNs && stat.ctimeNs===item.ctimeNs,'File changed since scan. Scan again')
    const root=fresh.enter(target,stat,3)
    fresh.file(root,item.name,item.bytes,stat)
    check(!root.containsProtected && !item.name.startsWith('.') && !/\.(?:md|rst|docx?|xlsx?|pptx?|pdf)$/i.test(item.name),'Sensitive or document file')
    return [stat.ino,stat.size,stat.mtimeNs,stat.ctimeNs].join(':')
  }
  await scan(target,async()=>true,signal,30000,undefined,fresh,true)
  const d=fresh.root
  check(d.ino===item.ino && d.dev===item.dev && d.files===item.files && d.bytes===item.bytes)
  if (!tree || index.evidence?.finished?.has(item))
    check(item.fingerprint && d.fingerprint===item.fingerprint,'Folder changed since scan. Scan again')
  check(!d.active && !d.keep && !d.shared,'Active or shared folder')
  if (tree) {
    check(d.skipped===1 && fresh.repositories.length===1 && fresh.repositories[0]===d,'Links, incomplete scan or nested repository')
    // The checkout may contain committed copies of project artifacts. Git must
    // account for every file. Explicit holds still win even when tracked.
    const held=node=>node.active || node.keep || node.shared || node.agent ||
      holds.includes(node.name.toLowerCase()) || node.children.some(held)
    check(!held(d),'Protected contents')
  } else {
    check(!d.skipped && !d.containsProtected,'Protected contents or incomplete scan')
  }
  return d.fingerprint
}
function candidates(index,repo,tree) {
  if (!tree) return [...index.artifacts.flatMap(d=>d.children),...index.artifactFiles]
  const registered=new Set(repo.trees.map(t=>canonicalPath(t.folder)))
  return Array.from(new Set([...index.worktrees,...index.repositories.filter(d=>d!==index.root &&
    registered.has(canonicalPath(path.join(index.folder,relative(d)))))]))
}
const canonicalPath=p=>canonical(path.resolve(p))

async function inspect(api,index,repo,item,base,tree,signal) {
  const target=await identity(index,item,tree)
  const why=evidence(index,item)
  if (index.evidence?.checked?.length)
    check(await require('./evidence').unchanged(index,signal),'Plan changed or unavailable. Scan again')
  check(available(api,target),'Close editors, workspaces and active terminals first')
  const fingerprint=await snapshot(index,item,tree,signal)
  const record=tree && repo.trees.find(t=>same(t.folder,target))
  const detail=tree ? await inspectWorktree(repo.git,index.folder,target,record,base)
                    : await inspectArtifact(repo.git,index.folder,target)
  await identity(index,item,tree)
  return {item,target,detail:detail+why,fingerprint,head:record?.head,ref:record?.ref}
}
function reason(error) {
  return error instanceof Keep ? error.message : 'Could not verify local Git or filesystem state'
}

async function cleanup(api,index,tree,current,invalidate,allow=personal,scope) {
  const {window,workspace}=api
  const root=index.folder
  const valid=()=>current() && workspace.isTrusted && !api.env.remoteName && api.env.uiKind===api.UIKind.Desktop
  let attempted=false, moved=0
  const progress=(title,task)=>window.withProgress({location:api.ProgressLocation.Notification,title,cancellable:true},async(p,token)=>{
    const controller=new AbortController()
    const sub=token.onCancellationRequested(()=>controller.abort())
    try { return await task(controller.signal,p,()=>valid()&&!token.isCancellationRequested) }
    finally { sub.dispose() }
  })
  try {
    check(valid() && !index.agent && !index.root.protected && index.repositories.includes(index.root),'Scan the main checkout of a trusted local repository first.')
    const s=await fs.lstat(root,{bigint:true})
    check(s.isDirectory() && s.dev===index.root.dev && s.ino===index.root.ino && same(root,await fs.realpath(root)))
    const repo=await repository(root)
    if (!valid()) return
    const subset=scope==='finished' ? index.evidence?.finished :
      scope==='leftovers' && !tree ? new Set(require('./evidence').leftovers(index)) : undefined
    if (scope==='finished' && !subset) throw new Keep('Check Superpowers documents first')
    const list=candidates(index,repo,tree).filter(item=>!subset || subset.has(item))
    if (!list.length) return window.showInformationMessage(tree?'No worktrees inside this scan.':'No local artifact files or subfolders in this scan.')
    let base
    if (tree) {
      check(repo.bases.length,'No local main, master, trunk or develop branch. Merge status unknown.')
      const choices=repo.bases.map(pair=>({label:pair[0].slice(11),description:pair[1].slice(0,12),pair}))
      base=choices.length===1?choices[0].pair:(await window.showQuickPick(choices,{title:'Choose the local branch to verify merges against'}))?.pair
      if (!base || !valid()) return
    }
    const options=list.map(item=>({item,label:relative(item).replaceAll('$(', '＄('),description:size(item.bytes)+(item.activity?' · '+(item.activity.hold?'Keep · ':'')+item.activity.label:'')+(index.evidence?.finished?.has(item)?' · finished plan':'')}))
    const selected=await window.showQuickPick(options,{canPickMany:true,
      title:tree?'Check worktrees against local '+base[0].slice(11):'Check local artifacts against Git',
      placeHolder:'Choose up to 10 items to check. Nothing is removed at this step.'})
    if (!selected?.length || !valid()) return
    check(selected.length<=10 && new Set(selected).size===selected.length && selected.every(o=>options.includes(o)),'Choose up to ten items.')
    const checked=await progress('Checking local Git state',async(signal,p,live)=>{
      const rows=[]
      for (const o of selected) {
        if (!live()) return
        p.report({message:(rows.length+1)+' of '+selected.length})
        try {
          const result=await inspect(api,index,repo,o.item,base,tree,signal)
          check(allow(result.target),result.detail+' · review only outside local Windows profile')
          rows.push({...o,detail:result.detail,result})
        } catch(e) { rows.push({...o,detail:'Keep · '+reason(e)}) }
      }
      return live()?rows:undefined
    })
    if (!checked || !valid()) return
    const kept=checked.filter(o=>!o.result)
    const eligible=checked.filter(o=>o.result)
    if (kept.length) {
      const response=await window.showWarningMessage('Keeping '+kept.length+(kept.length===1?' item':' items'),{modal:true,
        detail:kept.map(o=>o.label+' — '+o.detail).join('\n')},...(eligible.length?['Review Eligible Items']:[]))
      if (response!=='Review Eligible Items') return
    }
    if (!eligible.length || !valid()) return
    const picks=await window.showQuickPick(eligible,{canPickMany:true, title:tree?'Clean, merged worktrees':'Ignored local artifacts',
      placeHolder:'Choose exactly which items to remove. You will confirm the full paths next.'})
    if (!picks?.length || !valid()) return
    check(new Set(picks).size===picks.length && picks.every(o=>eligible.includes(o)))
    const yes=tree?'Remove Worktrees':'Move to Recycle Bin'
    const detail=picks.map(o=>o.result.target+'\n'+o.detail+' · '+size(o.item.bytes)).join('\n\n')
    const warning=tree?'Git permanently removes these checkouts and their registrations. Branches stay. No Recycle Bin or undo.':
      'Windows controls Recycle Bin recovery. Ignored files can still be unique. Confirm these outputs can be recreated.'
    const answer=await window.showWarningMessage(yes+' · '+picks.length+' selected?',{modal:true,
      detail:detail+'\n\n'+warning+' Close other tools. Confirm these are private, inactive local items.'},yes)
    if (answer!==yes || !valid()) return
    await progress('Rechecking selection',async(signal,p,live)=>{
      for (const {item,result} of picks) {
        check(live(),'Cancelled')
        p.report({message:(moved+1)+' of '+picks.length})
        const fresh=await repository(root,signal)
        const now=await inspect(api,index,fresh,item,base,tree,signal)
        check(now.target===result.target && now.fingerprint===result.fingerprint && now.detail===result.detail &&
          now.ref===result.ref && now.head===result.head && allow(now.target))
        check(available(api,now.target) && live(),'Selection cancelled or now active')
        if (!tree) check(workspace.getConfiguration('files').get('enableTrash')===true,'Trash disabled')
        attempted=true
        if (tree) await fresh.git(root,'worktree','remove','--',now.target)
        else await workspace.fs.delete(api.Uri.file(now.target),{recursive:!!item.children,useTrash:true})
        moved++
      }
    })
    if (attempted) invalidate()
    return window.showInformationMessage((tree?'Removed worktrees: ':'Sent to Recycle Bin: ')+moved+'. Scan again to update totals.')
  } catch(e) {
    if (attempted) invalidate()
    return window.showWarningMessage('Stopped. '+reason(e)+'. Completed: '+moved+'. Check the folders and rescan.')
  }
}
module.exports={cleanup,inspect,candidates}
