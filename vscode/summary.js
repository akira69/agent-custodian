'use strict'
const {createHash} = require('node:crypto')

function relative(dir) {
  const parts = []
  for (let d=dir; d?.parent; d=d.parent) parts.push(d.name)
  return parts.reverse().join('/')
}

function model(index, totals, samples=[], reveal=false) {
  const [files,folders,skipped,...storage] = totals
  const root = index.root
  const missing = skipped-root.gitMetadata
  const rows = []
  const limit = 2048
  for (const d of index.worktrees.slice(0,limit)) {
    const a = d.activityDates
    const gaps = d.skipped-d.gitMetadata
    const uncertain = gaps || a.invalid
    rows.push({id:relative(d), name:d.name, directory:d.modified, gaps, git:d.gitMetadata,
      source:uncertain || a.unknown ? null : a.source, any:uncertain ? null : a.any,
      observedSource:a.source, observedAny:a.any,
      bytes:gaps ? null : d.bytes, observed:d.bytes, files:d.files,
      details:a.details, unknown:a.unknown, invalid:a.invalid})
  }
  const largest = []
  for (const child of root.children) {
    largest.push(child)
    largest.sort((a,b)=>b.bytes-a.bytes)
    if (largest.length>10) largest.pop()
  }
  const categories = ['Dependencies','Build output','Caches','Other']
  const {kinds,ages} = require('./artifacts').artifactTables(index)
  const breakdown = entries=>entries.length ? entries.map(([name,n])=>name+' · '+n+' observed bytes') : ['Unavailable · no observations']
  const previous = samples[1]
  const evidence = index.evidence
  const sections = [
    ['Report · storage by category', ...storage.map((v,i)=>categories[i]+' · '+v+' observed bytes'),
      index.inaccessible.length+' access failures · '+root.gitMetadata+' .git entries outside scope',
      'Depth '+index.options.depth+' · minimum '+index.options.minimum+' bytes · '+index.options.exclusions.length+' exclusion names'],
    ['Largest folders', ...largest.map(d=>d.name+' · '+d.bytes+' observed bytes'),
      (root.children.length-largest.length)+' more folders beyond the top ten · '+root.direct+' bytes directly in root'],
    ['File types & largest files', ...Array.from(index.allTypes,([type,n])=>type+' · '+n+' bytes'),
      ...index.allLargest.map(f=>f.name+' · '+f.bytes+' bytes'),
      (files-index.allLargest.length)+' outside the top 20 nonempty files'],
    ['Other by likely purpose', ...breakdown(kinds)],
    ['Other by last modification', ...breakdown(ages)],
    ['Other by file type', ...breakdown([...index.types])],
    ['Agents & worktrees', index.agentRoots.length+' agent folders · '+index.repositories.length+' repository markers · '+index.worktrees.length+' possible worktrees',
      index.sessions.length+' session folders · '+index.checkpoints.length+' checkpoints · '+index.sidecarBytes+' possible sidecar bytes',
      index.artifacts.length+' artifact folders · '+index.archiveCount+' archives and backups',
      evidence ? evidence.readCount+' documents checked · '+evidence.skipped+' skipped · '+evidence.finished.size+' finished matches' : 'Finished plans unavailable · documents not checked',
      index.observations ? index.observations.length+' task observations' : 'Task activity unavailable'],
    ['Storage trends', previous ? 'Change since previous sample · '+(root.bytes-previous.bytes)+' observed bytes' : 'Comparison unavailable · no previous sample',
      ...require('./dashboard').changes(samples).map(r=>r.label+' · '+r.description),
      ...samples.slice(1).map(s=>new Date(s.at).toISOString()+' · '+s.bytes+' observed bytes · '+s.skipped+' skipped')],
    ['Cleanup', index.olderGenerated.count+' older generated files outside storage categories · '+index.olderGenerated.bytes+' observed bytes',
      'Selections and Git checks unavailable here. Verify ownership and uncommitted work locally.'],
    ['Recovery & history', 'Recovery state and imported history unavailable in a folder snapshot.'],
    ['Runs & inventory', ...require('./runs').runRows(index).map(r=>[r.label,r.description].filter(Boolean).join(' · ')),
      'External inventory, receipts and Multica status unavailable.']
  ]
  return {at:index.measuredAt,folder:root.name,files,folders,missing,bytes:missing ? null : root.bytes,
    rows,omitted:index.worktrees.length-rows.length,sections,reveal}
}

// This function runs identically in the sandboxed editor and a local browser.
function mount(data) {
  const get = id=>document.getElementById(id)
  const bridge = data.reveal && typeof acquireVsCodeApi==='function' && acquireVsCodeApi()
  const day = 86400000
  const age = t=>Math.floor((data.at-t)/day)
  const exact = t=>new Date(t).toISOString().replace('T',' ')
  const date = t=>t==null || !Number.isFinite(new Date(t).getTime()) ? 'Unknown' : (t>data.at?'After scan':age(t)+'d ago')+' · '+exact(t)
  const size = n=>n==null ? 'Unknown' : n.toLocaleString('en-US')+' B'
  function add(parent,tag,text) {
    const node=document.createElement(tag)
    if (text!=null) node.textContent=String(text).replace(/[\p{Cc}\p{Cf}]/gu,'�')
    parent.append(node)
    return node
  }
  get('scope').textContent=data.folder.replace(/[\p{Cc}\p{Cf}]/gu,'�')+'  /  '+exact(data.at)+' UTC'
  get('stats').textContent=data.files+' files observed  ·  '+data.folders+' folders  ·  Total '+size(data.bytes)+
    '  ·  '+(data.missing?'Partial coverage · '+data.missing+' skipped beyond .git':'Complete within scope')
  if (data.omitted) get('limit').textContent=data.omitted+' worktrees omitted after the snapshot limit. Scan a smaller folder. Sorting and filters apply to included rows.'
  for (const [title,...lines] of data.sections) {
    const box=add(get('results'),'details')
    add(box,'summary',title)
    for (const line of lines) add(box,'p',line)
  }
  let key='source', direction=1, page=0
  const columns={name:'Worktree',source:'Newest source',any:'Newest file',bytes:'Size'}
  const compare=(a,b)=>a<b?-1:a>b?1:0
  function order(a,b) {
    const x=a[key], y=b[key]
    const diff=x==null || y==null ? Number(x==null)-Number(y==null) : direction*compare(x,y)
    return diff || compare(a.id,b.id)
  }
  function expand(row,item,button) {
    const open=button.getAttribute('aria-expanded')==='true'
    button.setAttribute('aria-expanded',String(!open))
    if (open) return row.nextElementSibling.remove()
    const extra=row.parentNode.insertRow(row.sectionRowIndex+1)
    const cell=extra.insertCell()
    cell.colSpan=4
    add(cell,'strong',item.id)
    add(cell,'p','Directory metadata only · '+date(item.directory)+' · '+item.git+' .git entries outside scope')
    add(cell,'p',item.files+' files observed · '+size(item.observed)+' observed · '+item.gaps+' skipped · '+item.unknown+' unknown roles · '+item.invalid+' invalid dates')
    if (item.gaps || item.unknown || item.invalid)
      add(cell,'p','Observed only · source '+date(item.observedSource)+' · any file '+date(item.observedAny))
    add(cell,'p',item.gaps || item.unknown || item.invalid ? 'Missing observations or uncertain roles can hide edits. Check the files locally.' :
      item.source==null ? 'No recognized source files.' : item.any>item.source ? 'Newer output can reflect a rebuild. Compare the two dates.' : 'Check the branch and local changes before deciding whether work has finished.')
    if (bridge) add(cell,'button','Reveal in Explorer').onclick=()=>bridge.postMessage({id:item.id})
    const list=add(cell,'ul')
    for (const file of item.details) add(list,'li',[file.name,file.role,date(file.modified),size(file.bytes)].join(' · '))
    const omitted=item.files-item.details.length
    if (omitted) add(cell,'p',omitted+' observed files omitted for display only (32 per tree, 4096 per scan, paths up to 1024 characters).')
  }
  const headers={}
  for (const [field,label] of Object.entries(columns)) {
    const th=headers[field]=add(get('columns'),'th')
    th.scope='col'
    add(th,'button',label).onclick=()=>{
      direction=field===key?-direction:1
      key=field
      reset()
    }
  }
  function reset(){ page=0; render() }
  function render() {
    for (const [field,th] of Object.entries(headers)) {
      th.removeAttribute('aria-sort')
      if (field===key) th.setAttribute('aria-sort',direction===1?'ascending':'descending')
    }
    const query=get('query').value.toLowerCase(), band=get('age').value
    const rows=data.rows.filter(r=>r.name.toLowerCase().includes(query) &&
      (!band || (band==='unknown'?r.source==null:r.source!=null && age(r.source)>=Number(band)))).sort(order)
    const start=page*50
    get('count').textContent=rows.length?(start+1)+'–'+Math.min(start+50,rows.length)+' of '+rows.length+' matches':'No matching worktrees'
    get('prev').disabled=!page
    get('next').disabled=start+50>=rows.length
    const body=get('trees')
    body.replaceChildren()
    for (const item of rows.slice(start,start+50)) {
      const row=body.insertRow()
      const name=row.insertCell()
      const button=add(name,'button',item.name)
      button.title=item.id
      button.setAttribute('aria-expanded','false')
      button.onclick=()=>expand(row,item,button)
      if (item.gaps) add(name,'small','Partial · '+item.gaps+' skipped')
      else if (item.unknown) add(name,'small','Unclassified files')
      for (const value of [date(item.source),date(item.any),size(item.bytes)]) add(row,'td',value)
    }
  }
  get('query').oninput=get('age').onchange=reset
  get('prev').onclick=()=>{ page--; render() }
  get('next').onclick=()=>{ page++; render() }
  get('copy').onclick=async()=>{
    const question=get('question')
    try {
      await navigator.clipboard.writeText(question.value)
      get('notice').textContent='Copied locally'
    } catch {
      question.focus()
      question.select()
      get('notice').textContent='Use Ctrl+C or ⌘C to copy.'
    }
  }
  render()
}

function html(data) {
  const logo = require('node:fs').readFileSync(require('node:path').join(__dirname, 'icon.png'), 'base64')
  const json=JSON.stringify(data).replaceAll('<','\\u003c').replaceAll('&','\\u0026')
  const script='('+mount.toString()+')(JSON.parse(document.getElementById("snapshot").textContent))'
  const hash=createHash('sha256').update(script.replace(/\r\n/g,'\n')).digest('base64')
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'sha256-${hash}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Agent Custodian · Summary</title><style>
:root{color-scheme:light dark;--accent:var(--vscode-textLink-foreground,light-dark(#005c65,#72dbcd));--line:color-mix(in srgb,currentColor 20%,transparent)}
body{font:14px/1.55 var(--vscode-font-family,system-ui);margin:32px auto;padding:0 3%;max-width:1250px;overflow-wrap:anywhere}
header{display:flex;align-items:center;gap:16px}header img{flex:none}
h1,h2{letter-spacing:-.03em;margin:20px 0 4px}h1{font-size:30px}small,#scope{display:block;color:var(--accent)}
button,input,select,textarea{font:inherit;color:inherit;background:transparent;border:1px solid var(--line);padding:6px 10px;border-radius:5px}
button,summary{cursor:pointer;font-weight:600;color:var(--accent)}button:disabled{opacity:.55;cursor:default}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px}button:hover,summary:hover,thead,#stats{background:color-mix(in srgb,currentColor 7%,transparent)}
nav,#stats{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 0}#stats{padding:12px 16px;border-left:4px solid var(--accent)}
table{width:100%;table-layout:fixed;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:12px;border-bottom:1px solid var(--line)}
th:last-child{width:15%}td button,th button{border:none;padding:2px 0;text-align:left;overflow-wrap:anywhere}
[aria-sort=ascending] button:after{content:' ↑'}[aria-sort=descending] button:after{content:' ↓'}
[aria-expanded=false]:before{content:'+ '}[aria-expanded=true]:before{content:'− '}
details{padding:12px;border-bottom:1px solid var(--line)}textarea{display:block;width:90%;margin:10px 0}
</style></head><body><header><img src="data:image/png;base64,${logo}" alt="" width="64" height="64"><div><strong>Agent Custodian</strong> / Worktree summary<span id="scope"></span></div></header>
<p id="stats"></p><main><h1>Which worktrees need a closer look?</h1>
Compare source changes with rebuilds. Dates are UTC at scan time. Age alone never authorizes removal.
<nav aria-label="Filter worktrees"><label>Name <input type="search" id="query"></label>
<label>Source age <select id="age"><option value="">All ages</option><option value="30">30+ days</option><option value="90">90+ days</option><option value="180">180+ days</option><option value="unknown">Unknown</option></select></label>
<span role="status" id="count"></span><button id="prev">Previous</button><button id="next">Next</button></nav>
<p id="limit"></p><table aria-label="Possible worktrees"><thead><tr id="columns"></tr></thead><tbody id="trees"></tbody></table>
<details><summary>Ask AI · Preview a path-free question</summary>Nothing is sent. Review before sharing.
<textarea id="question" aria-label="Question for AI">How can I check for uncommitted work and distinguish old source from a recent dependency rebuild without changing files?</textarea>
<button id="copy">Copy question</button> <span role="status" id="notice"></span></details>
<h2>Other results from this scan</h2><p>Counts and sizes reflect observations only. Skipped entries can hide additional results.</p>
<section id="results"></section></main><script type="application/json" id="snapshot">${json}</script><script>${script}</script></body></html>`
}

module.exports={model,html}
