'use strict'
// Loaded only by the explicit cleanup command. Never run a workspace-supplied executable.
const fs = require('node:fs/promises')
const path = require('node:path')
const {promisify} = require('node:util')
const execute = promisify(require('node:child_process').execFile)
const {canonical} = require('./recycle')

const oid = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/
class Keep extends Error {}
function requireState(ok,reason='Git state unavailable') {
  if (!ok) throw new Keep(reason)
}
async function executable() {
  if (process.platform!=='win32') return '/usr/bin/git'
  for (const parent of [process.env.ProgramW6432,process.env.ProgramFiles,
    process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA,'Programs')]) {
    if (!parent || !/^[a-z]:\\/i.test(parent)) continue
    const file=path.join(parent,'Git','cmd','git.exe')
    try { if ((await fs.lstat(file)).isFile()) return file } catch {}
  }
  throw new Keep('Install Git for Windows in its standard location.')
}

async function gitClient(signal) {
  const file=await executable()
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!/^GIT_/i.test(k)))
  Object.assign(env,{GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:process.platform==='win32'?'NUL':'/dev/null',
    GIT_TERMINAL_PROMPT:'0',GIT_NO_LAZY_FETCH:'1',GIT_ALLOW_PROTOCOL:'',LC_ALL:'C'})
  return async (cwd,...args)=>{
    const removing=args[0]==='worktree' && args[1]==='remove'
    if (signal?.aborted) throw new Keep('Cancelled')
    const {stdout,stderr}=await execute(file,['--no-optional-locks','--no-replace-objects','--literal-pathspecs',
      '-c','core.fsmonitor=false','-c','core.untrackedCache=false','-c','core.hooksPath='+env.GIT_CONFIG_GLOBAL,
      '-c','core.trustctime=true','-c','core.checkStat=default',...args],
      {cwd,env,signal:removing?undefined:signal,shell:false,windowsHide:true,timeout:removing?0:30000,maxBuffer:8388608})
    requireState(!stderr && !stdout.includes('\uFFFD'))
    return stdout
  }
}

function same(a,b) {
  return !!a && !!b && canonical(path.resolve(a))===canonical(path.resolve(b))
}
async function registrations(git,root) {
  const data=await git(root,'worktree','list','--porcelain','-z')
  const items=data.split('\0\0').filter(Boolean).map(record=>{
    const fields=record.split('\0')
    const value=key=>fields.find(f=>f.startsWith(key+' '))?.slice(key.length+1)
    return {folder:value('worktree'),head:value('HEAD'),ref:value('branch'),
      locked:fields.some(f=>/^(locked|prunable|bare)( |$)/.test(f))}
  })
  requireState(same(items[0]?.folder,root) && !items[0].locked,'Scan the main checkout of a local Git repository.')
  return items.slice(1)
}

async function repository(root,signal) {
  const marker=path.join(root,'.git')
  requireState((await fs.lstat(marker)).isDirectory() && same(await fs.realpath(marker),marker))
  const git=await gitClient(signal)
  const refs=(await git(root,'for-each-ref','--format=%(refname) %(objectname)','refs/heads')).trim().split('\n')
  const bases=refs.map(r=>r.split(' ')).filter(([ref,id])=>/^refs\/heads\/(main|master|trunk|develop)$/.test(ref)&&oid.test(id))
  return {git,bases,trees:await registrations(git,root)}
}

async function inspectWorktree(git,root,target,record,base) {
  requireState(record && same(record.folder,target),'Unregistered worktree')
  requireState(!record.locked,'Locked or prunable worktree')
  requireState(record.ref?.startsWith('refs/heads/') && oid.test(record.head),'Detached or unknown branch')
  const branch=record.ref.slice(11)
  requireState(!/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/.test(branch))
  await untrackedByParent(git,root,target)
  requireState(!/^(main|master|trunk|develop|production|release)(\/|$)/i.test(branch),'Protected branch')
  requireState(base,'No local base branch')
  const pointer=await fs.lstat(path.join(target,'.git'))
  requireState(pointer.isFile() && pointer.nlink===1 && pointer.size<4096,'Missing linked checkout marker')
  const [top,common,admin]=(await git(target,'rev-parse','--show-toplevel','--path-format=absolute','--git-common-dir','--absolute-git-dir')).trimEnd().split('\n')
  requireState(same(top,target) && same(common,path.join(root,'.git')) &&
    same(path.dirname(admin),path.join(common,'worktrees')) && same(await fs.realpath(admin),admin),'Different repository')
  requireState(same((await fs.readFile(path.join(admin,'gitdir'),'utf8')).trimEnd(),path.join(target,'.git')),'Mismatched Git registration')
  const state=await fs.readdir(admin)
  requireState(!state.some(n=>/^(?:locked|MERGE_HEAD|CHERRY_PICK_HEAD|REVERT_HEAD|BISECT_LOG|rebase-apply|rebase-merge|sequencer)$|\.lock$/.test(n)),'Locked or mid-operation')
  requireState((await git(target,'symbolic-ref','HEAD')).trim()===record.ref &&
    (await git(target,'rev-parse','--verify','HEAD')).trim()===record.head,'Branch changed')
  const config=await git(target,'config','--name-only','--list')
  requireState(!/^(?:filter\..*\.(?:clean|process)|core\.sparsecheckout|extensions\.partialclone|remote\..*\.promisor)$/im.test(config),'Unsupported filters, sparse or partial checkout')
  const files=await git(target,'ls-files','--stage','-v','-z')
  requireState(!files.split('\0').some(s=>s && !/^H 100(?:644|755) [a-f0-9]+ 0\t/.test(s)),'Hidden index changes, link or submodule')
  const status=await git(target,'status','--porcelain=v1','-z','--untracked-files=all','--ignored=matching','--ignore-submodules=none')
  const changes=status.split('\0').filter(Boolean)
  const reasons=[]
  if (changes.some(s=>s.startsWith('??'))) reasons.push('untracked files')
  if (changes.some(s=>s.startsWith('!!'))) reasons.push('ignored files')
  if (changes.some(s=>!['??','!!'].includes(s.slice(0,2)))) reasons.push('staged or unstaged changes')
  requireState(!reasons.length,reasons.join(', '))
  requireState((await git(root,'rev-parse','--verify',base[0])).trim()===base[1],'Base changed')
  const merged=(await git(root,'merge-base',record.head,base[1])).trim()
  requireState(merged===record.head,'Clean but merge into '+base[0].slice(11)+' not proven')
  return branch+' @ '+record.head.slice(0,12)+' · clean · merged into '+base[0].slice(11)+' @ '+base[1].slice(0,12)
}

async function untrackedByParent(git,root,target) {
  const rel=path.relative(root,target).split(path.sep).join('/')
  requireState(!await git(root,'ls-files','-z','--cached','--',rel) &&
    !await git(root,'ls-tree','-r','-z','HEAD','--',rel),'Tracked or staged files')
  return rel
}
async function inspectArtifact(git,root,target) {
  const rel=await untrackedByParent(git,root,target)
  requireState(!await git(root,'ls-files','-z','--others','--exclude-standard','--',rel),'Untracked work outside ignore rules')
  requireState(!!await git(root,'ls-files','-z','--others','--ignored','--exclude-standard','--',rel),'No ignored output')
  return 'Git-ignored local output · confirm it can be regenerated'
}
module.exports={repository,inspectWorktree,inspectArtifact,Keep,same}
