'use strict'

// Inventory extension contract (metadata only):
// index.scannedAt = epoch milliseconds. Set dir.runEffort for a selected
// nonstandard effort. Otherwise recognize agent-runs/<effort> automatically.
// dir.runMarkers = {ready, active, shared}. Capture direct entries before
// exclusions. Only an exact empty regular single-link .archive-ready is true.
// Use false for confirmed absence, 'invalid' for a bad ready marker, and
// undefined for unknown. Count any form of .active or .shared as present.
// Fold app/Photos bundles, repositories and other pins into containsProtected.
const WEEK = 7 * 86400000
const unavailable = 'Git tracking, link targets, external pins, open files and destination unavailable. Archive blocked.'

function label(name) {
  return name.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu,'�').replace(/\$\(/g,'＄(').trim() || '(unnamed)'
}

function page(items, render, start = 0) {
  const rows = items.slice(start,start+50).map(render)
  if (start+50 < items.length) rows.push({
    label:'More…', description:(items.length-start-50)+' remaining',
    children:()=>page(items,render,start+50)
  })
  return rows
}

function protections(dir, reasons) {
  if (dir.keep || /^\.keep$/i.test(dir.name)) reasons.add('.keep')
  if (dir.protected || /^(\.git|.*\.(app|photoslibrary))$/i.test(dir.name)) reasons.add('Protected folder')
  for (const key of ['active','shared']) {
    const value = dir.runMarkers?.[key]
    if (value === true || dir.name.toLowerCase() === '.'+key) reasons.add('.'+key)
    else if (value !== false) reasons.add('Marker evidence unknown')
  }
}

function inspect(dir, inherited, now) {
  const reasons = new Set(inherited)
  if (dir.name.startsWith('.')) reasons.add('Hidden folder')
  const ready = dir.runMarkers?.ready
  if (dir.children.some(child=>child.name.toLowerCase() === '.archive-ready')) reasons.add('Invalid .archive-ready')
  else if (ready !== true) reasons.add(ready === false ? 'Missing .archive-ready' :
    ready === 'invalid' ? 'Invalid .archive-ready' : '.archive-ready unknown')

  function visit(node) {
    protections(node,reasons)
    if (node.containsProtected) reasons.add('Protected contents')
    if (node.skipped) reasons.add('Partial scan')
    for (const child of node.children) visit(child)
  }
  visit(dir)
  const newest = dir.newest
  if (!Number.isSafeInteger(now) || !Number.isSafeInteger(newest) || newest > now)
    reasons.add('Age unknown')

  // Recent runs still occupy retention slots. Other exclusions never do.
  const rankable = reasons.size === 0
  if (!reasons.has('Age unknown') && newest >= now-WEEK) reasons.add('Recent (≤ 7 days)')
  return {dir,reasons,rankable}
}

function effortRows(effort, now) {
  const inherited = new Set()
  for (let node = effort; node; node = node.parent) protections(node,inherited)
  const runs = effort.children.map(dir=>inspect(dir,inherited,now))
  const ranked = runs.filter(run=>run.rankable).sort((a,b)=>b.dir.newest-a.dir.newest)
  // Hold ties conservatively because Inventory timestamps lose sub-ms precision.
  const boundary = ranked[1]?.dir.newest ?? -Infinity
  for (const run of ranked) {
    if (run.dir.newest >= boundary) run.reasons.add('Newest two (including ties)')
  }
  const rows = page(runs, ({dir,reasons})=>{
    const description = reasons.size ? 'Hold · '+[...reasons].join(' · ') : 'Older · eligibility unknown'
    return {
      label:label(dir.name), description, icon:'lock',
      tooltip:description+'\n'+dir.bytes.toLocaleString()+' logical bytes measured\n'+unavailable
    }
  })
  if (!rows.length) rows.push({label:'No run folders observed'})
  if (effort.skipped) rows.unshift({label:'Partial effort · retention order unverified'})
  return rows
}

function runRows(index) {
  if (!index?.root) return [{label:'Generated runs unavailable · no folder scan'}]
  const efforts = []
  function find(dir, path) {
    if (dir.runEffort === true || dir.parent?.name.toLowerCase() === 'agent-runs') {
      efforts.push({dir,path})
      return // Do not reclassify nested output as a second effort.
    }
    for (const child of dir.children) find(child,path ? path+'/'+label(child.name) : label(child.name))
  }
  find(index.root,'')
  const rows = [
    {label:'Generated runs · read-only',description:'Hold newest two per effort and changes within 7 days'},
    {label:unavailable}
  ]
  if (index.root.skipped) rows.push({label:'Partial scan · runs or references may be missing'})
  if (!efforts.length) rows.push({label:'No effort identified · run evidence unavailable'})
  return rows.concat(page(efforts,({dir,path})=>({
    label:path || label(dir.name), description:dir.children.length+' run folders',
    children:()=>effortRows(dir,index.scannedAt)
  })))
}

module.exports = {runRows}
