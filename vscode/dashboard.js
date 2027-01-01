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
function reviewTotals(summary) {
  const projects = summary.units.filter(unit=>unit.path!=='.')
  const measured = projects.filter(unit=>unit.values && !unit.incomplete).length
  const seconds = Math.max(0,Math.round((summary.finishedAt-summary.startedAt)/1000))
  return [
    measured.toLocaleString()+' of '+projects.length.toLocaleString()+' projects measured'+
      (['paused','partial','stale'].includes(summary.status) || summary.limited ? ' among projects found so far' : ''),
    size(summary.measuredBytes)+' measured · '+summary.measuredFiles.toLocaleString()+' files',
    summary.attempted.toLocaleString()+' entries checked in the last pass · '+seconds+'s since start',
    summary.retries.toLocaleString()+' retries · '+(summary.gaps.length + summary.gapOverflow).toLocaleString()+' gaps',
    ...(summary.reused ? [summary.reused.toLocaleString()+' earlier observations retained'] : [])
  ]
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

function asset(name) {
  const {readFileSync,existsSync} = require('node:fs')
  const {join} = require('node:path')
  const packaged = join(__dirname,name)
  return readFileSync(existsSync(packaged) ? packaged :
    join(__dirname,'../skills/cleanup/scripts',name),name==='icon.png'?'base64':'utf8')
}

function render(fields) {
  fields.nonce = randomBytes(16).toString('hex')
  fields.logo = asset('icon.png')
  return asset('dashboard.html').replace(/\{\{(\w+)\}\}/g, (_,name)=>fields[name])
}

const esc = s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')

// Render only the reviewed fields. Never forward approval tokens or evidence.
function orbitDashboard(data) {
  const valid = n => Number.isSafeInteger(n) && n>=0
  const ids = new Set()
  let total = 0
  function table(rows, held) {
    if (!Array.isArray(rows)) throw new Error('Invalid Orbit list')
    if (!rows.length) return '<p>None</p>'
    const body = rows.map(row=>{
      if (!row || typeof row.id!=='string' || !/^[0-9]{1,20}$/.test(row.id) || ids.has(row.id) ||
          typeof row.checkout!=='string' || typeof row.cache!=='string' ||
          (held ? typeof row.reason!=='string' : !valid(row.allocated_bytes))) {
        throw new Error('Invalid Orbit graph')
      }
      ids.add(row.id)
      if (!held) total += row.allocated_bytes
      return '<tr><td><strong>'+esc(row.checkout)+'</strong><br><code>'+esc(row.cache)+
        '</code></td><td>'+row.id+'</td><td>'+(held ? esc(row.reason) : size(row.allocated_bytes))+'</td></tr>'
    }).join('')
    return '<table><thead><tr><th>Checkout and cache</th><th>Graph ID</th><th>'+
      (held ? 'Reason' : 'Allocated')+'</th></tr></thead><tbody>'+body+'</tbody></table>'
  }
  if (data.version!==1 || !valid(data.scanned_at) || !Array.isArray(data.removed) || data.removed.length)
    throw new Error('Expected an Orbit preview')
  const eligible = table(data.eligible, false)
  const held = table(data.held, true)
  if (!valid(total) || data.allocated_bytes!==total) throw new Error('Invalid Orbit total')
  return render({title:'Orbit cache review',timestamp:new Date(data.scanned_at*1000).toISOString(),
    styles:'td,th{vertical-align:top} code{color:var(--vscode-descriptionForeground)}',script:'',
    body:'<h1>Orbit cache review</h1><p>Saved preview. Recheck on the original Linux host before removal.</p>'+
      '<h2>Eligible · '+data.eligible.length+' graphs · '+size(total)+'</h2>'+eligible+
      '<h2>Held · '+data.held.length+'</h2>'+held+
      (data.worker_correlation && Object.keys(data.worker_correlation).length ?
        '<p>Worker correlation held pending a trusted record of exact checkout retirement.</p>' : '')})
}

function queueDashboard(text) {
  const data = JSON.parse(text)
  if (data?.kind==='orbit') return orbitDashboard(data)
  const strings = values => Array.isArray(values) && values.every(v=>typeof v==='string')
  const bytes = value => Number.isSafeInteger(value) && value>=0
  const validRow = row => row && strings([row.kind,row.name,row.path,row.group,row.volume,row.reason,row.action]) &&
    ['keep','investigate','unknown','ready'].includes(row.status) && bytes(row.bytes) && bytes(row.savings) &&
    (row.duplicate_bytes===undefined || bytes(row.duplicate_bytes)) &&
    (row.paths===undefined || strings(row.paths)) &&
    (row.pulls===undefined || (Array.isArray(row.pulls) && row.pulls.every(pr=>pr && typeof pr==='object')))
  const validMeasurements = volumes => volumes && typeof volumes==='object' && !Array.isArray(volumes) &&
    Object.values(volumes).every(v=>v && [v.allocated,v.shared,v.eligible].every(bytes) &&
      (v.staging_bytes===null || bytes(v.staging_bytes)) &&
      (v.staging_completed_bytes===undefined || bytes(v.staging_completed_bytes)) &&
      [v.before,v.after,v.confirmed_reclaimed].every(n=>n===null || bytes(n)) &&
      (v.net_change===null || Number.isSafeInteger(v.net_change)))
  const validReceipt = row => row && strings([row.receipt_id,row.action]) && /^[a-f0-9]{64}$/.test(row.receipt_id) &&
    (row.volumes===undefined || validMeasurements(row.volumes)) &&
    strings(row.restore_steps) && strings(row.states) && row.states.every(v=>['complete','untouched','uncertain'].includes(v)) &&
    (row.confirmed_reclaimed===null || bytes(row.confirmed_reclaimed))
  const record = value => value && typeof value==='object' && !Array.isArray(value)
  const validWorkers = w => record(w) && [w.runs,w.issues,w.unverified_paths].every(bytes) &&
    record(w.field_gaps) && Object.values(w.field_gaps).every(n=>bytes(n) && n<=w.runs) &&
    (w.nominated===undefined || ([w.nominated,w.matching,w.shallow].every(bytes) &&
      w.shallow<=w.matching && w.matching<=w.nominated))
  const validRelease = r => record(r) && (
    ['absent','invalid','blocked'].includes(r.state) ||
    (['requested','verified','reviewed','confirmed'].includes(r.state) && bytes(r.issued) && bytes(r.expires) &&
      r.expires===r.issued+900 && typeof r.batch==='string' && /^[0-9a-f]{64}$/.test(r.batch)))
  const validCapacity = c => record(c) && typeof c.assumption==='string' && typeof c.redundant_clone==='boolean' &&
    record(c.volumes) && Object.keys(c.volumes).length>0 &&
    (c.limiting_volume===null || (typeof c.limiting_volume==='string' && Object.hasOwn(c.volumes,c.limiting_volume))) &&
    Object.values(c.volumes).every(row=>record(row) && strings(row.stale) && record(row.writes) &&
      Object.values(row.writes).every(bytes) && ['fits','unknown','insufficient'].includes(row.status) &&
      [row.reserved,row.required,row.reusable].every(bytes) && typeof row.sharing_unknown==='boolean' &&
      [row.free,row.headroom,row.available,row.shortfall,row.allocated].every(n=>n===null || bytes(n)))
  const validTip = tip => record(tip) && (tip.contains===null || typeof tip.contains==='boolean') &&
    (tip.tip===undefined || strings([tip.name,tip.tip])) && strings(tip.missing) && bytes(tip.missing_count)
  const validCheckout = row => record(row.local) && typeof row.local.independent==='boolean' &&
    (row.local.tip===null || typeof row.local.tip==='string') && record(row.archive) &&
    typeof row.archive.verified==='boolean' && (!row.archive.verified ||
      (/^[a-f0-9]{32}$/.test(row.archive.archive_id) && Number.isFinite(row.archive.verified_at) &&
       Number.isFinite(new Date(row.archive.verified_at*1000).getTime()))) &&
    validTip(row.remote_default) && record(row.checkpoints) && Object.values(row.checkpoints).every(validTip) &&
    bytes(row.checkpoint_count)
  const validReview = row => row && (row.label===undefined || typeof row.label==='string') && /^[a-f0-9]{20}$/.test(row.id) &&
    strings([row.id,row.kind,row.path,row.volume,row.filesystem_id,row.owner,row.run_id,row.retained,row.recovery,row.next_check]) &&
    [row.holds,row.members,row.missing,row.exclusions,row.receipts,row.filesystems].every(strings) &&
    (row.kind!=='worker-checkout' || (['local','archive','remote_default','checkpoints','checkpoint_count']
      .every(k=>row[k]===undefined) || validCheckout(row))) &&
    Array.isArray(row.dependencies) && row.dependencies.every(d=>d && strings([d.kind,d.path])) &&
    ['eligible','investigate','held','partial'].includes(row.decision) &&
    [row.logical,row.allocated,row.shared,row.eligible,row.proof].every(bytes) &&
    row.eligible+row.shared<=row.allocated && typeof row.sharing_unknown==='boolean' &&
    Number.isFinite(row.evidence_at) && (row.decision==='eligible')===(row.eligible>0) &&
    !(row.eligible && (row.holds.length || row.missing.length || data.partial))
  const nullableBytes = n => n===null || bytes(n)
  const validProjectRow = row => record(row) && /^[a-f0-9]{20}$/.test(row.finding_id) &&
    strings([row.finding_id,row.project,row.path,row.filesystem_id,row.category,row.recovery,row.next_check]) &&
    [row.filesystems,row.reason_codes,row.gaps,row.holds].every(strings) &&
    ['hold','investigate','rebuildable','archive_first','ready'].includes(row.disposition) &&
    [row.allocated_bytes,row.shared_bytes,row.duplicate_bytes,row.provider_savings].every(bytes) &&
    row.shared_bytes<=row.allocated_bytes && nullableBytes(row.estimated_bytes) &&
    (row.estimated_bytes===null || row.estimated_bytes<=row.allocated_bytes-row.shared_bytes) &&
    (row.evidence===undefined || record(row.evidence))
  const validProjectVolume = volume => record(volume) && typeof volume.filesystem_id==='string' &&
    [volume.allocated_bytes,volume.shared_bytes,volume.estimated_bytes,volume.unknown_estimates,
      volume.archive_bytes,volume.held_bytes,volume.provider_savings].every(bytes) &&
    nullableBytes(volume.free_bytes) && nullableBytes(volume.capacity_bytes) &&
    (volume.free_fraction===null ? volume.free_bytes===null && volume.capacity_bytes===null :
      bytes(volume.free_bytes) && bytes(volume.capacity_bytes) && volume.capacity_bytes>0 &&
      volume.free_bytes<=volume.capacity_bytes && volume.free_fraction===volume.free_bytes/volume.capacity_bytes)
  const validProjects = block => record(block) && block.version===1 &&
    Array.isArray(block.rows) && block.rows.every(validProjectRow) &&
    Array.isArray(block.volumes) && block.volumes.every(validProjectVolume)
  const epoch = value => Number.isFinite(value) && value>0 && Number.isFinite(new Date(value*1000).getTime())
  const interval = value => value===null || Number.isFinite(value) && value>0
  const change = (row,field) => typeof row.reason==='string' && interval(row.elapsed_seconds) &&
    (row[field]===null || !row.reason && Number.isSafeInteger(row[field]))
  const monitorId = id => typeof id==='string' && /^[a-f0-9]{12}$/.test(id)
  const validMonitorRows = m => record(m) && m.version===1 && m.sampled_at===data.scanned_at &&
    epoch(m.sampled_at) && (m.last_observation===null ||
      epoch(m.last_observation) && (data.partial || m.last_observation<=m.sampled_at)) &&
    ['healthy','warning','incomplete'].includes(m.status) &&
    data.partial===(m.status==='incomplete') && record(m.coverage) &&
    m.coverage.complete===!data.partial && typeof m.coverage.reason==='string' &&
    (!m.coverage.complete || bytes(m.coverage.roots) && bytes(m.coverage.entries)) &&
    Array.isArray(m.projects) && m.projects.every(row=>record(row) && monitorId(row.id) &&
      typeof row.project==='string' && bytes(row.allocated_bytes) && change(row,'growth_bytes')) &&
    Array.isArray(m.volumes) && m.volumes.every(row=>record(row) && monitorId(row.id) &&
      bytes(row.free_bytes) && change(row,'free_delta_bytes')) &&
    Array.isArray(m.alerts) && m.alerts.every(row=>record(row) && monitorId(row.subject) &&
      ['free','growth','forecast'].includes(row.kind) && (['','raised','recovered'].includes(row.event) ||
        row.kind==='forecast' && row.event==='retired' && row.active===false) &&
      typeof row.active==='boolean') &&
    Array.isArray(m.retention) && m.retention.every(row=>record(row) && typeof row.family==='string' &&
      (row.working_build===null || typeof row.working_build==='string') && strings(row.reasons))
  if (data?.version!==1 || typeof data.partial!=='boolean' || !Number.isFinite(data.scanned_at) ||
      typeof data.github!=='boolean' || typeof data.remote!=='boolean' ||
      !Array.isArray(data.items) || !data.items.every(validRow) ||
      (data.sources?.worker?.release!==undefined && !validRelease(data.sources.worker.release)) ||
      (data.sources?.worker?.summary!==undefined && !validWorkers(data.sources.worker.summary)) ||
      (data.monitor!==undefined && (data.items.length || data.github || data.remote || !validMonitorRows(data.monitor))) ||
      (data.capacity!==undefined && (data.items.length || !validCapacity(data.capacity))) ||
      (data.receipts!==undefined && (!Array.isArray(data.receipts) || !data.receipts.every(validReceipt))) ||
      (data.review!==undefined && (!Array.isArray(data.review) || !data.review.every(validReview))) ||
      (data.storage_review!==undefined && !validProjects(data.storage_review)) ||
      !strings(data.protected_paths) || !strings(data.protected_branches) ||
      !data.sources || typeof data.sources!=='object' || Array.isArray(data.sources) ||
      !Object.values(data.sources).every(source=>source && typeof source.error==='string')) {
    throw new Error('Invalid queue snapshot')
  }
  if (data.review) {
    const ids=new Set(data.items.map(row=>row.id))
    if (data.review.some(row=>!ids.delete(row.id))) throw new Error('Invalid queue snapshot')
  }
  if (data.storage_review) {
    const ids=new Set(data.items.map(row=>row.id))
    const volumes=new Set(data.storage_review.volumes.map(volume=>volume.filesystem_id))
    if (data.storage_review.rows.some(row=>!ids.delete(row.finding_id)) ||
        volumes.size!==data.storage_review.volumes.length ||
        (data.selected_volume && !volumes.has(data.selected_volume))) throw new Error('Invalid project review')
  }
  data.advisory = true
  const json = JSON.stringify(data).replaceAll('<','\\u003c')
  const timestamp = new Date(data.scanned_at*1000).toISOString().slice(0,16).replace('T',' ')+' UTC'
  return render({title:data.monitor?'Local storage monitor':'Cleanup review',timestamp,
    styles:asset('queue.css'),script:asset('queue.js'),
    body:(data.monitor ? '<section id="monitor-view" aria-label="Local storage monitor"></section>' :
      '<p>Saved snapshot. Use a fresh CLI scan to preview actions.</p>'+asset('queue.html'))+
      '<script type="application/json" id="report">'+json+'</script>'})
}

function dashboard(index,values,samples) {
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
  const fields = {timestamp:date(a.at),title:'Storage dashboard',styles:'',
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
  return render(fields)
}
module.exports={reviewTotals,history,changes,dashboard,queueDashboard,size,delta,date}
