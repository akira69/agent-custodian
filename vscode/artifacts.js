'use strict'
const reasons = {
  'Superpowers plans':'Markdown in docs/superpowers/plans may contain implementation decisions. Keep it with the project.',
  'Superpowers specs':'Markdown in docs/superpowers/specs may describe requirements. Keep it with the project.',
  'Possible worktrees':'The path matches a worktree convention. Check for unfinished work and local changes.',
  'Local artifacts':'The folder name suggests local output. Keep evidence and hand-edited material until you verify how it was created.',
  'Agent data':'Agent and history folders can contain conversations, snapshots or recovery data.',
  'Likely generated':'A compiler output suffix or tool folder such as coverage suggests generated output. Verify how to recreate it.',
  'Models and data':'This may contain a model, database or private configuration. Preserve unique data.',
  'Archives and backups':'The name or folder suggests an archive or backup. Verify other copies first.',
  'Source and documents':'The extension suggests source, documents or configuration. Keep unless reviewed.',
  'Unclassified':'No recognized purpose from the name or path. Inspect the file before deciding.'
}
const bands=['Under 30 days','30–89 days','90–364 days','365+ days','Future date','Unknown date']
const clean=s=>s.replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g,'�').replaceAll('$(', '＄(')

function artifactTables(index) {
  const kinds=Array.from(index.kinds || [],([label,bucket])=>[label,bucket.bytes]).sort((a,b)=>b[1]-a[1])
  const ages=bands.filter(k=>index.ages?.has(k)).map(k=>[k,index.ages.get(k).bytes])
  const {count,bytes}=index.olderGenerated || {count:0,bytes:0}
  return {kinds,ages,olderGenerated:{count,bytes,days:index.options?.staleDays ?? 14}}
}

function artifactRows(index) {
  const {size}=require('./dashboard')
  const {kinds,ages,olderGenerated}=artifactTables(index)
  const caution='Last modified dates cannot establish last use. Review only. Select a file to reveal its folder.'
  function sample(file) {
    const parts=[file.name]
    for(let d=file.parent;d?.parent;d=d.parent) parts.unshift(d.name)
    const date=new Date(file.modified)
    const stamp=Number.isFinite(date.valueOf()) ? date.toLocaleDateString() : 'Unknown date'
    const reason=file.kind!=='Likely generated' ? reasons[file.kind]
      : (file.parent.outputFolder ? 'Tool folder '+file.parent.outputFolder : 'Tool output suffix '+file.name.slice(file.name.lastIndexOf('.')))+'. Verify how to recreate this file.'
    return {label:clean(file.name),description:size(file.bytes)+' · '+stamp,dir:file.parent,icon:'file',
      tooltip:[clean(parts.join('/')),file.kind+' · Modified '+stamp,reason,caution].join('\n')}
  }
  function row(label,bucket,reason) {
    return {label,description:size(bucket.bytes)+' · '+bucket.count.toLocaleString()+' files',
      tooltip:reason+'\nShowing up to 20 largest files. '+caution,children:()=>bucket.largest.map(sample)}
  }
  if (!kinds.length) return []
  return [
    ...(olderGenerated.count ? [row('Review generated output · '+olderGenerated.days+'+ days',index.olderGenerated,reasons['Likely generated'])] : []),
    {label:'Likely purpose',icon:'symbol-class',tooltip:'Estimated from folder names and file extensions.',
      children:()=>kinds.map(([label])=>row(label,index.kinds.get(label),reasons[label]))},
    {label:'Last modified',icon:'history',tooltip:caution,
      children:()=>ages.map(([label])=>row(label,index.ages.get(label),'Age at the start of the scan.'))}
  ]
}
module.exports={artifactTables,artifactRows}
