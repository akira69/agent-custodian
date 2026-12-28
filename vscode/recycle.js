'use strict'
const fs = require('node:fs/promises')
const path = require('node:path')
const os = require('node:os')
const {scan} = require('./dist/scanner')
const {Inventory} = require('./dist/inventory')
const {directoryFor} = require('./plan')

const supported=['win32','linux','darwin'].includes(process.platform)
const trash=process.platform==='win32'?'Recycle Bin':'Trash'
const homeScope=process.platform==='win32'?'your Windows profile':'your home directory'
const blocked = /^(?:\.git|\.hg|\.svn|\.shared|\.active|\.keep|\.hold|\.worktrees|worktrees|[._-]?(?:local[._ -]?)?artifacts?|agent-runs|\.multica|\.codex|\.claude|sessions|public|onedrive.*|dropbox.*|google drive|icloud.*|box|shared|recovery|quarantine|backups)$/i
const unsafe = /[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufffd]/
const markers = ['.git','.hg','.svn','.shared','.active','.keep','.hold']
function inside(parent,child,paths=path) {
  const rel=paths.relative(parent,child)
  return rel!=='' && !paths.isAbsolute(rel) && rel!=='..' && !rel.startsWith('..'+paths.sep)
}
function canonical(name) {
  return name.replace(/^[a-z]:/,drive=>drive.toUpperCase())
}
function protectedChild(dir) {
  return dir.children.some(child=>blocked.test(child.name) || protectedChild(child))
}
function personal(pathname,platform=process.platform,home=os.userInfo().homedir,env=process.env) {
  const paths=platform==='win32'?path.win32:path.posix
  if (!home || !paths.isAbsolute(home) || home===paths.parse(home).root || paths.resolve(home)!==home ||
      !paths.isAbsolute(pathname) || paths.resolve(pathname)!==pathname || unsafe.test(pathname)) return false
  if (!inside(home,pathname,paths)) return false
  const overlaps=folder=>folder && (!paths.relative(folder,pathname) || inside(folder,pathname,paths) || inside(pathname,folder,paths))
  if (platform==='win32') {
    const drive=env.SystemDrive
    return /^[a-z]:$/i.test(drive) && paths.parse(home).root.toLowerCase()===drive.toLowerCase()+'\\' &&
      !pathname.split('\\').some(p=>p.toLowerCase()==='appdata') &&
      ![env.OneDrive,env.OneDriveCommercial,env.OneDriveConsumer].some(overlaps)
  }
  if (platform!=='linux' && platform!=='darwin') return false
  const parts=paths.relative(home,pathname).split('/')
  if (parts.some(p=>/^(?:\.Trash(?:es|-\d+)?|public|shared|onedrive.*|dropbox.*|google drive.*|icloud.*|box|cloudstorage|mobile documents)$/i.test(p))) return false
  if (platform==='darwin' && parts[0].toLowerCase()==='library') return false
  return !['.config','.local/share','.local/state',env.XDG_CONFIG_HOME,env.XDG_DATA_HOME,env.XDG_STATE_HOME]
    .some(folder=>folder && overlaps(paths.resolve(home,folder)))
}

// Use the OS account, never a workspace-supplied HOME. A separate home
// volume is fine, but crossing devices below it is not.
async function localTarget(target,expected) {
  const {homedir,uid}=os.userInfo()
  if (!personal(target,process.platform,homedir)) return false
  if (process.platform==='win32') return true
  if (await fs.realpath(homedir)!==homedir) return false
  const parts=path.relative(homedir,target).split(path.sep)
  let p=homedir,device
  for (const part of ['',...parts]) {
    p=path.join(p,part)
    const s=await fs.lstat(p,{bigint:true})
    device??=s.dev
    if (s.isSymbolicLink() || s.dev!==device || s.uid!==BigInt(uid) || (s.mode & 0o022n)) return false
    if (p===target) return s.ino===expected.ino && s.dev===expected.dev
    if (!s.isDirectory()) return false
  }
  return false
}

function available(api,target) {
  // macOS editors can spell the same path with different case or Unicode composition.
  const key=p=>process.platform==='darwin'?p.normalize('NFC').toLowerCase():p
  const overlaps=p=>!path.relative(key(target),key(p)) || inside(key(target),key(p))
  const open=[...api.workspace.textDocuments,...(api.workspace.workspaceFolders||[])]
  return !open.some(({uri})=>uri.scheme==='file' && overlaps(uri.fsPath)) &&
    !api.window.terminals?.some(t=>!t.exitStatus && (!t.shellIntegration?.cwd || overlaps(t.shellIntegration.cwd.fsPath)))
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
  if (!s.isDirectory() || s.isSymbolicLink() || s.ino!==dir.ino || s.dev!==dir.dev ||
      s.ctimeNs!==before.ctimeNs || s.mtimeNs!==before.mtimeNs) throw Error()
}

async function recycle(api,index,picks,current,invalidate,allow=localTarget) {
  const {workspace,window}=api
  let moved=0, attempted=false
  function valid(target) {
    return supported && current() && workspace.isTrusted && !api.env.remoteName &&
      api.env.uiKind===api.UIKind.Desktop && workspace.getConfiguration('files').get('enableTrash')===true &&
      available(api,target)
  }
  try {
    const items=targets(index,picks)
    for (const {target,dir} of items) if (!valid(target) || !await allow(target,dir)) throw Error()
    if (!items.every(({target})=>valid(target))) throw Error()
    if (items.some(({dir})=>protectedChild(dir))) throw Error()
    const yes='Move to '+trash
    const answer=await window.showWarningMessage('Move '+items.length+' selected folders and all their contents to the '+trash+'?',{
      modal:true,detail:items.map(({target,dir})=>target+'  ('+dir.bytes.toLocaleString()+' bytes)').join('\n')+
        '\n\nConfirm these are your local, unshared, regenerable files. Close programs using them first. Your system controls recovery. Space is only freed when items leave the '+trash+'.'
    },yes)
    if (answer!==yes || !current()) return
    await window.withProgress({location:api.ProgressLocation.Notification,title:'Checking selected folders',cancellable:true},async(progress,token)=>{
      const controller=new AbortController()
      const stop=token.onCancellationRequested(()=>controller.abort())
      try {
        for (const item of items) {
          if (token.isCancellationRequested || !valid(item.target)) throw Error()
          progress.report({message:(moved+1)+' of '+items.length})
          await verify(index,item,controller.signal)
          if (!await allow(item.target,item.dir) || token.isCancellationRequested || !valid(item.target)) throw Error()
          attempted=true
          await workspace.fs.delete(api.Uri.file(item.target),{recursive:true,useTrash:true})
          moved++
        }
      } finally { stop.dispose() }
    })
  } catch {
    if (attempted) invalidate()
    return window.showWarningMessage('Stopped after '+moved+' confirmed moves. Check the '+trash+' and rescan. Only unchanged local folders under '+homeScope+' qualify. Close open files and terminals and check for repository, shared or protected paths and disabled trash.')
  }
  invalidate()
  return window.showInformationMessage('Moved '+moved+' folders to the '+trash+'. Scan again for updated totals.')
}
module.exports={recycle,personal,localTarget,available,supported,trash,homeScope,canonical,inside,unsafe}
