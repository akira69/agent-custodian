'use strict'
const fs = require('node:fs/promises')
const path = require('node:path')
const os = require('node:os')
const {scan} = require('./dist/scanner')
const {Inventory} = require('./dist/inventory')
const {directoryFor} = require('./plan')

const blocked = /^(?:\.git|\.hg|\.svn|\.shared|\.active|\.keep|\.hold|\.worktrees|worktrees|[._-]?(?:local[._ -]?)?artifacts?|agent-runs|\.multica|\.codex|\.claude|sessions|public|onedrive.*|dropbox.*|google drive|icloud.*|box|shared|recovery|quarantine|backups)$/i
const unsafe = /[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufffd]/
const markers = ['.git','.hg','.svn','.shared','.active','.keep','.hold']
function inside(parent,child) {
  const rel=path.relative(parent,child)
  return rel!=='' && !path.isAbsolute(rel) && rel!=='..' && !rel.startsWith('..'+path.sep)
}
function canonical(name) {
  return name.replace(/^[a-z]:/,drive=>drive.toUpperCase())
}
function protectedChild(dir) {
  return dir.children.some(child=>blocked.test(child.name) || protectedChild(child))
}
function personal(pathname) {
  if (process.platform!=='win32') return false
  const home=os.userInfo().homedir
  const drive=process.env.SystemDrive
  return /^[a-z]:$/i.test(drive) && path.parse(home).root.toLowerCase()===drive.toLowerCase()+'\\' &&
    inside(home,pathname) && !pathname.split(path.sep).some(p=>p.toLowerCase()==='appdata') && ![process.env.OneDrive,process.env.OneDriveCommercial,process.env.OneDriveConsumer]
      .some(folder=>folder && (!path.relative(folder,pathname) || inside(folder,pathname) || inside(pathname,folder)))
}

function targets(index,picks) {
  if (index.agent || !picks.count || picks.count>10 || picks.count!==picks.selected.length) throw Error()
  return picks.selected.map(row=>{
    const dir=directoryFor(row)
    if (!row.selectable || !dir?.fingerprint || !dir.ino || dir.skipped || dir.bytes!==row.bytes) throw Error()
    const parts=[]
    for (let d=dir; d!==index.root; d=d.parent) parts.unshift(d.name)
    const target=path.join(index.folder,...parts)
    if (!inside(index.folder,target) || unsafe.test(target) || target.split(path.sep).some(part=>blocked.test(part))) throw Error()
    return {dir,target}
  })
}

// Recheck path identity, protection markers and the entire selected tree without scan filters.
async function verify(index,{dir,target},signal) {
  const chain=new Map()
  for (let d=dir, p=target; d; d=d.parent,p=path.dirname(p)) chain.set(p,d)
  const parents=[]
  for (let p=target; ;p=path.dirname(p)) {
    parents.unshift(p)
    if (p===path.dirname(p)) break
  }
  async function ancestors() {
    for (const p of parents) {
      const s=await fs.lstat(p,{bigint:true})
      const old=chain.get(p)
      if (s.isSymbolicLink() || !s.isDirectory() || (process.platform==='win32' && s.dev!==dir.dev) || !s.ino ||
          (old && (old.dev!==s.dev || old.ino!==s.ino)) || canonical(await fs.realpath(p))!==canonical(p)) throw Error()
      for (const name of markers) {
        try { await fs.lstat(path.join(p,name)); throw Error() }
        catch (error) { if (error.code!=='ENOENT') throw error }
      }
    }
  }
  await ancestors()
  const before=await fs.lstat(target,{bigint:true})
  const fresh=new Inventory(target)
  await scan(target,async()=>true,signal,30000,undefined,fresh,true)
  const root=fresh.root
  if (protectedChild(root) || root.skipped || root.containsProtected || root.keep || root.protected || root.shared || root.active ||
      root.fingerprint!==dir.fingerprint || root.files!==dir.files || root.bytes!==dir.bytes ||
      root.newest>Date.now()-index.options.staleDays*86400000) throw Error()
  await ancestors()
  const s=await fs.lstat(target,{bigint:true})
  if (!s.isDirectory() || s.isSymbolicLink() || s.ino!==dir.ino || (process.platform==='win32' && s.dev!==dir.dev) ||
      s.ctimeNs!==before.ctimeNs || s.mtimeNs!==before.mtimeNs) throw Error()
}

async function recycle(api,index,picks,current,invalidate,allow=personal) {
  const {workspace,window}=api
  let moved=0, attempted=false
  function available(target) {
    return current() && allow(target) && workspace.isTrusted && !api.env.remoteName &&
      api.env.uiKind===api.UIKind.Desktop && workspace.getConfiguration('files').get('enableTrash')===true &&
      ![...workspace.textDocuments,...(workspace.workspaceFolders||[])].some(({uri})=>
        uri.scheme==='file' && (!path.relative(target,uri.fsPath) || inside(target,uri.fsPath)))
  }
  try {
    const items=targets(index,picks)
    if (!items.every(({target})=>available(target))) throw Error()
    if (items.some(({dir})=>protectedChild(dir))) throw Error()
    const yes='Move to Recycle Bin'
    const answer=await window.showWarningMessage('Move '+items.length+' selected folders and all their contents to the Windows Recycle Bin?',{
      modal:true,detail:items.map(({target,dir})=>target+'  ('+dir.bytes.toLocaleString()+' bytes)').join('\n')+
        '\n\nConfirm these are your local, unshared, regenerable files. Close programs using them first. Windows controls recovery and space is only freed when items leave the bin.'
    },yes)
    if (answer!==yes || !current()) return
    await window.withProgress({location:api.ProgressLocation.Notification,title:'Checking selected folders',cancellable:true},async(progress,token)=>{
      const controller=new AbortController()
      const stop=token.onCancellationRequested(()=>controller.abort())
      try {
        for (const item of items) {
          if (token.isCancellationRequested || !available(item.target)) throw Error()
          progress.report({message:(moved+1)+' of '+items.length})
          await verify(index,item,controller.signal)
          if (token.isCancellationRequested || !available(item.target)) throw Error()
          attempted=true
          await workspace.fs.delete(api.Uri.file(item.target),{recursive:true,useTrash:true})
          moved++
        }
      } finally { stop.dispose() }
    })
  } catch {
    if (attempted) invalidate()
    return window.showWarningMessage('Stopped after '+moved+' confirmed moves. Check the Recycle Bin and rescan. Only unchanged local folders under your Windows profile qualify. Close open files and check for repository, shared or protected paths and disabled trash.')
  }
  invalidate()
  return window.showInformationMessage('Moved '+moved+' folders to the Recycle Bin. Scan again for updated totals.')
}
module.exports={recycle,personal,canonical,inside,unsafe}
