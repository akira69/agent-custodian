'use strict'
const {createHash,randomBytes} = require('node:crypto')
const key = 'custodian.trends.v1'
const categories = ['Dependencies','Build output','Caches','Other']
const date = n => new Date(n).toLocaleString()
function size(bytes) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let n = 0
  while (bytes >= 1024 && n < units.length - 1) { bytes /= 1024; n++ }
  return bytes.toLocaleString(undefined, {maximumFractionDigits: 2}) + ' ' + units[n]
}
const delta = n => n ? (n>0?'+':'−')+size(Math.abs(n)) : 'No change'

// Match both location and directory identity. Only aggregate counters survive reload.
function history(state) {
  let records = state?.get(key,[]) ?? []
  function save(next) {
    records = next
    return state?.update(key,next.length ? records : undefined)
  }
  function record(index,values) {
    const {dev,ino,bytes} = index.root
    const hash = createHash('sha256').update([index.folder,dev,ino,index.agent].join('\0'))
    const {depth,minimum,exclusions} = index.options
    if (depth!==64 || minimum || exclusions.length) hash.update(JSON.stringify([depth,minimum,exclusions]))
    const id = hash.digest('hex')
    const agents = {}
    for (const dir of index.agentRoots) {
      let parent = dir.parent
      while (parent && !parent.agent) parent = parent.parent
      if (!parent) agents[dir.agent] = (agents[dir.agent] || 0) + dir.bytes
    }
    const sample = {id,at:Date.now(),bytes,agents,skipped:values[2],groups:values.slice(3,7)}
    const samples = [sample,...records.filter(r=>r.id===id).slice(0,29)]
    const next = [...samples,...records.filter(r=>r.id!==id)].sort((a,b)=>b.at-a.at).slice(0,120)
    const persisted = save(next)
    return {samples,persisted}
  }
  return {record,clear:()=>save([])}
}

function changes(samples) {
  const [a,b] = samples
  if (!b) return []
  const agents = [...new Set([...Object.keys(a.agents),...Object.keys(b.agents)])]
  return [
    ...categories.map((label,i)=>({label,description:delta(a.groups[i]-b.groups[i])})),
    ...agents.map(label=>({label:'Agent · '+label,description:delta((a.agents[label]||0)-(b.agents[label]||0))}))
  ]
}

function dashboard(index,values,samples) {
  const nonce = randomBytes(16).toString('hex')
  const esc = s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')
  const {kinds,ages,olderGenerated}=require('./artifacts').artifactTables(index)
  const total = Number(index.root.bytes)
  const rows = (id,data,base) => data.map(([label,n],i)=>{
    const row = id+'-'+i
    n = Number(n)
    return '<tr><td id="'+row+'">'+esc(label)+'</td>'+
      '<td><meter aria-labelledby="'+row+' '+id+'-share" value="'+n+'" max="'+(Number(base)||1)+'"></meter></td>'+
      '<td data-n="'+n+'">'+size(n)+'</td></tr>'
  }).join('')
  const sortable = label=>'<th><button>'+label+' <span aria-hidden="true">↕</span></button></th>'
  const table = (label,data,base=total)=>{
    const id = label.toLowerCase().replaceAll(' ','-')
    return '<h2 id="'+id+'">'+label+'</h2><table aria-labelledby="'+id+'"><thead><tr>'+
      sortable('Name')+'<th id="'+id+'-share">Share</th>'+sortable('Size')+
      '</tr></thead><tbody>'+rows(id,data,base)+'</tbody></table>'
  }
  const [a,b] = samples
  const summary = !b ? 'Scan the same folder again to compare.' :
    delta(a.bytes-b.bytes)+' since '+date(b.at)+(a.skipped||b.skipped?' · Skipped entries may affect this comparison.':'')
  const {readFileSync,existsSync} = require('node:fs')
  const {join} = require('node:path')
  const packaged = join(__dirname,'dashboard.html')
  const template = readFileSync(existsSync(packaged) ? packaged :
    join(__dirname,'../skills/cleanup/scripts/dashboard.html'),'utf8')
  const fields = {nonce,timestamp:date(a.at),title:'Storage dashboard',styles:'',
    logo:readFileSync(join(__dirname,'icon.png'),'base64'),
    body:`<h1>${size(total)} measured</h1>
  <p>${Number(values[0]).toLocaleString()} files · ${Number(values[1]).toLocaleString()} folders · ${Number(values[2]).toLocaleString()} skipped</p>
  <p>Logical sizes overlap across tables. They do not predict cleanup savings.</p>
  ${table('Storage by category',categories.map((l,i)=>[l,values[i+3]]))}
  ${kinds.length ? '<h2>What is in Other?</h2><p>Files outside dependencies, build output and caches. Purpose is estimated from names and locations.</p>'+
    (olderGenerated.count ? '<p><strong>'+size(Number(olderGenerated.bytes))+' worth reviewing</strong> · '+Number(olderGenerated.count).toLocaleString()+' likely generated files last modified at least '+Number(olderGenerated.days)+' days ago. Check that you can recreate them.</p>' : '')+
    table('Other by likely purpose',kinds,index.root.other)+table('Other by last modification',ages,index.root.other)+
    '<p>Age does not show last use. Look under Agents &amp; Worktrees for individual worktrees and under Report for local artifact folders.</p>' : ''}
  <h2 id="trends">Storage Trends</h2><p>${summary}</p>
  ${changes(samples).map(r=>esc(r.label)+' &nbsp; '+r.description).join('<br>')}
  <table aria-labelledby="trends"><thead><tr><th>Sample</th><th id="trends-share">Share of peak</th><th>Size</th></tr></thead>
  <tbody>${rows('trends',samples.map((r,i)=>['Sample '+(i+1)+' · '+date(r.at)+' · '+r.skipped+' skipped',r.bytes]),Math.max(...samples.map(r=>r.bytes)))}</tbody></table>
  ${table('Largest top-level folders',index.root.children.slice().sort((a,b)=>b.bytes-a.bytes).slice(0,20).map(d=>[d.name,d.bytes]))}
  ${table('Largest files',index.allLargest.map(f=>[f.name,f.bytes]))}
  ${table('Other by file type',[...index.types],index.root.other)}`,
    script:`
    for(const button of document.querySelectorAll('button')) button.onclick=()=>{
      const table=button.closest('table')
      const body=table.tBodies[0]
      const header=button.parentElement
      const byName=header.cellIndex===0
      const direction=header.getAttribute('aria-sort')==='ascending'?-1:1
      const previous=table.querySelector('th[aria-sort]')
      if(previous && previous!==header) {
        previous.removeAttribute('aria-sort')
        previous.querySelector('span').textContent='↕'
      }
      header.setAttribute('aria-sort',direction===1?'ascending':'descending')
      button.querySelector('span').textContent=direction===1?'↑':'↓'
      body.append(...Array.from(body.rows).sort((a,b)=>direction*(byName?
        a.cells[0].textContent.localeCompare(b.cells[0].textContent):a.cells[2].dataset.n-b.cells[2].dataset.n)))
    }
`}
  return template.replace(/\{\{(\w+)\}\}/g, (_,name)=>fields[name])
}
module.exports={history,changes,dashboard,size,delta,date}
