'use strict'
const path=require('node:path')
const fs=require('node:fs/promises')
const {constants}=require('node:fs')
const {TextDecoder}=require('node:util')

function check(condition) {
  if (!condition) throw Error('Document unavailable')
}

// Only open files recorded in the scan. Document references are never opened.
async function validate(index,doc,current) {
  const chain=[]
  for (let d=doc.dir;d;d=d.parent) chain.unshift(d)
  check(chain[0]===index.root)
  let folder=index.folder
  for (const d of chain) {
    if (d.parent) folder=path.join(folder,d.name)
    const s=await fs.lstat(folder,{bigint:true})
    check(s.isDirectory() && s.ino===d.ino && s.dev===d.dev && !d.shared)
  }
  const file=path.join(folder,doc.name)
  const same=s=>s.isFile() && s.nlink===1n && ['ino','dev','mtimeNs','ctimeNs','size'].every(k=>s[k]===doc.stat[k])
  check(same(await fs.lstat(file,{bigint:true})) && !path.relative(file,await fs.realpath(file)) && current())
  return {file,same}
}

async function read(index,doc,current) {
  const {file,same}=await validate(index,doc,current)
  const handle=await fs.open(file,constants.O_RDONLY | (constants.O_NOFOLLOW||0) | (constants.O_NONBLOCK||0))
  try {
    check(same(await handle.stat({bigint:true})) && current())
    const buffer=Buffer.alloc(Number(doc.stat.size))
    let offset=0
    while(offset<buffer.length) {
      const {bytesRead}=await handle.read(buffer,offset,buffer.length-offset,offset)
      check(bytesRead && current())
      offset+=bytesRead
    }
    check(same(await handle.stat({bigint:true})) && same(await fs.lstat(file,{bigint:true})))
    return new TextDecoder('utf-8',{fatal:true}).decode(buffer)
  } finally { await handle.close() }
}

function topic(name) {
  return name.toLowerCase().replace(/\.md$/,'').replace(/^\d{4}-\d\d-\d\d-/,'')
    .replace(/[-_](design|plan|spec)$/,'').replace(/[ _]+/g,'-')
}

// Hold conflicting paths even on a case-sensitive host. A case-only
// approximation may block a recommendation but never creates one.
const keyOf=name=>name.normalize('NFC').toUpperCase()
function addChild(map,child) {
  const key=keyOf(child.name)
  map.set(key,map.has(key)?null:child)
}
function children(lookup,dir) {
  if (!lookup.has(dir)) {
    const map=new Map()
    for (const child of dir.children) addChild(map,child)
    lookup.set(dir,map)
  }
  return lookup.get(dir)
}

function references(text,project,entry,lookup,targets) {
  let fence=''
  const paths=new Set()
  for (const line of text.split(/\r?\n/)) {
    const mark=line.match(/^ {0,3}(```+|~~~+)/)?.[1]
    if (mark) {
      if (!fence) fence=mark
      else if (mark.startsWith(fence)) fence=''
      continue
    }
    if (!fence && entry.plan) {
      const step=line.match(/^\s*(?:[-*+]|\d+[.)])\s+\[([ xX])\](?:\s|$)/)
      if (step) step[1]===' ' ? entry.open++ : entry.done++
    }
    // Accept project-relative paths in code spans, Markdown links and plain text.
    const tokens=line.replaceAll('\\','/').matchAll(/`([^`\n]{1,512})`|[^\s`"'()<>\[\]]+/g)
    for (const match of tokens) {
      const token=(match[1]||match[0]).replace(/^\.\//,'').replace(/[.,:;]+$/,'')
      if ((!match[1] && !token.includes('/')) || !token || token.length>512 || token.startsWith('/') || token.includes(':')) continue
      const parts=token.replace(/\/$/,'').split('/')
      if (parts.includes('..') || parts.length>65) continue
      let d=project, exact=true
      for (const [i,part] of parts.entries()) {
        if (!part || !d.children) break
        d=children(lookup,d).get(keyOf(part))
        if (d===null) entry.ambiguous=true
        if (!d) break
        exact &&= d.name===part
        if (!exact && targets.has(d)) entry.aliases.add(d)
        if (!targets.has(d)) continue
        if (i===parts.length-1) entry.explicit.add(d)
        if (d.children || i===parts.length-1) paths.add(d)
      }
    }
  }
  return paths
}

async function analyze(index,current,report) {
  const targets=new Set(index.worktrees)
  for (const d of index.artifacts) {
    targets.add(d)
    for (const child of d.children) targets.add(child)
  }
  const checked=[]
  const linked=new Map(), lookup=new Map(), topics=new Map()
  for (const file of index.artifactFiles) {
    const parent=file.parent
    addChild(children(lookup,parent),file)
    targets.add(file)
  }
  let ambiguous=false, skipped=index.omittedDocuments, readCount=0, budget=4*1024*1024
  for (const doc of index.documents) {
    if (!current()) return
    const project=doc.dir.parent?.parent?.parent
    if (!project || Number(doc.stat.size)>budget) { skipped++; continue }
    budget-=Number(doc.stat.size)
    let text
    try { text=await read(index,doc,current) }
    catch { skipped++; continue }
    if (!current()) return
    checked.push(doc)
    const entry={doc,plan:doc.dir.purpose==='Superpowers plans',open:0,done:0,explicit:new Set(),aliases:new Set()}
    const refs=references(text,project,entry,lookup,targets)
    ambiguous ||= !!entry.ambiguous
    for (const d of refs) {
      if (!linked.has(d)) linked.set(d,[])
      linked.get(d).push(entry)
    }
    if (!topics.has(project)) topics.set(project,new Map())
    const map=topics.get(project), key=topic(doc.name)
    if (!map.has(key)) map.set(key,[])
    map.get(key).push(entry)
    report(++readCount)
  }
  if (!current()) return
  const finished=new Set()
  const trees=new Set(index.worktrees)
  const containers=new Set(index.artifacts)
  if (!skipped && !ambiguous) for (const [item,refs] of linked) {
    const tree=trees.has(item)
    if (!tree && (!containers.has(item.parent) || item.protected || item.containsProtected || item.skipped)) continue
    if (tree && item.skipped>1) continue
    if (!tree && (linked.get(item.parent)||[]).some(e=>e.explicit.has(item.parent) && (!e.plan || e.open || !e.done))) continue
    if (!refs.every(e=>e.plan && e.done>0 && !e.open && !e.aliases.has(item) && item.newest<=Number(e.doc.stat.mtimeMs))) continue
    if (!held(item)) finished.add(item)
  }
  return {linked,topics,readCount,skipped,finished,checked,ambiguous}
}

function describe(result,d) {
  const direct=result.linked.get(d)||[]
  const matches=[]
  for(let p=d.parent;p;p=p.parent) {
    if (result.topics.has(p)) {
      for(const entry of result.topics.get(p).get(topic(d.name))||[]) {
        if(!direct.includes(entry)) matches.push(entry)
      }
      break
    }
  }
  const entries=direct.concat(matches)
  let label='Unknown · no matching document'
  if (direct.some(e=>e.open)) label='Keep · linked plan has open steps'
  else if (direct.some(e=>!e.plan)) label='Keep · referenced by a spec'
  else if (direct.some(e=>!e.done)) label='Review · plan status unknown'
  else if (direct.length) label=d.newest>Math.max(...direct.map(e=>Number(e.doc.stat.mtimeMs))) ?
    'Review · changed after plan' : 'Review · listed steps checked'
  else if (matches.length) label='Possible link · name only'
  if (result.skipped) label+=' · partial'
  const rows=entries.map(e=>{
    const steps=e.plan ? (e.open+e.done ? e.open+' open, '+e.done+' checked' : 'No checklist') : 'Spec'
    const kind=direct.includes(e)?'Path reference':'Similar name'
    return {label:e.doc.name.replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g,'�').replaceAll('$(', '＄('),
      dir:e.doc.dir,description:kind+' · '+steps,tooltip:'Select to reveal the document folder. Counts cover the whole plan.'}
  })
  rows.push({label:'Check for unique files and unmerged changes before cleanup.'})
  return {label,rows}
}
function held(item) {
  for(let d=item;d;d=d.parent)
    if (d.activity?.hold || d.active || d.shared || d.keep || d.agent || (d.protected && d!==item && d!==item.parent)) return true
  return false
}

function leftovers(index) {
  if (!index.artifacts?.length || index.evidence?.skipped || index.evidence?.ambiguous) return []
  const cutoff=index.scannedAt-index.options.staleDays*86400000
  const links=index.evidence?.linked
  return [...index.artifacts.flatMap(d=>d.children),...index.artifactFiles].filter(item=>
    item.generatedFiles && item.generatedFiles===(item.files??1) && item.newest<=cutoff &&
    !item.protected && !item.containsProtected && !item.skipped && !held(item) &&
    !links?.has(item) && !links?.get(item.parent)?.some(e=>e.explicit.has(item.parent)))
}

// An edited plan can start referencing a previously unrelated target.
async function unchanged(index,signal) {
  try {
    for (const doc of index.evidence.checked) {
      if (signal.aborted) return false
      await validate(index,doc,()=>!signal.aborted)
    }
    return true
  } catch { return false }
}
module.exports={analyze,describe,unchanged,leftovers}
