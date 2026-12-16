import type {Directory, Inventory} from './inventory'
import {sep} from 'node:path'

type Hints = Pick<Inventory, 'root' | 'worktrees'> & {repositories?: readonly Directory[]}
type Row = {label:string, description?:string, icon?:string, children?:()=>Row[]}

const checks = [
  'Registration, missing or orphaned status',
  'Ownership and session',
  'Active use and running processes',
  'Tracked, untracked and ignored changes',
  'Local branches and branch importance',
  'Merge status including squash and rebase',
  'Pull requests and remote status',
  'Locks and holds'
]

// A marker belongs to the folder containing .git. Never resolve a gitfile.
export function repositoryRows(index: Hints): Row[] {
  const markers = new Set(index.repositories)
  const conventions = new Set(index.worktrees)
  function inScope(dir: Directory) {
    while (dir.parent) dir = dir.parent
    return dir === index.root
  }
  const dirs = [...new Set([...markers, ...conventions])].filter(inScope)
    .sort((a,b)=>b.bytes-a.bytes)

  function entry(dir: Directory): Row {
    const parts = []
    for (let d = dir; d.parent; d = d.parent) parts.push(d.name)
    const label = (parts.reverse().join(sep) || 'Selected folder')
      .replace(/[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]/g, '�')
    const evidence: string[] = []
    if (markers.has(dir)) evidence.push('.git marker')
    if (conventions.has(dir)) {
      // .git/worktrees/<id> is an administrative hint, not a checkout.
      evidence.push(dir.parent?.parent?.name.toLowerCase() === '.git'
        ? 'Possible worktree metadata' : 'Possible worktree (folder name)')
    }
    return {
      label, icon:markers.has(dir) ? 'repo' : 'git-branch',
      description:evidence.join(' · ') + ' · Review only',
      children:()=>[
        {label:'Logical size', description:dir.bytes.toLocaleString()+' bytes' +
          (dir.skipped ? ' (partial)' : '')},
        ...checks.map(label=>({label, description:'Unknown'})),
        {label:'Cleanup blocked', description:'Checks unavailable'}
      ]
    }
  }

  function page(offset:number): Row[] {
    const next = offset + 50
    const rows = dirs.slice(offset,next).map(entry)
    if (next < dirs.length) rows.push({
      label:'More…', description:(dirs.length-next).toLocaleString()+' remaining',
      children:()=>page(next)
    })
    return rows
  }

  const rows = page(0)
  if (!rows.length) rows.push({label:'No repository or worktree hints recorded'})
  if (!index.repositories) rows.unshift({label:'.git marker inventory unavailable'})
  if (index.root.skipped) rows.unshift({label:'Partial scan', description:'Some entries were skipped'})
  return rows
}
