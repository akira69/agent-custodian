'use strict'

const labels = new Map([['ready','Ready for review'],['investigate','Needs investigation'],
  ['unknown','Unknown'],['keep','Keep active']])
const actions = new Map([
  ['remove-local','Remove local branch'],['remove-remote','Delete GitHub branch'],
  ['remove-worktree','Quarantine checkout'],['restore-local','Restore local branch'],
  ['restore-remote','Restore GitHub branch'],['restore-worktree','Restore checkout'],
  ['quarantine','Quarantine output'],['restore-output','Restore output'],
  ['update-agents','Update AGENTS.md'],['archive','Archive and verify'],
  ['retire-cache-file','Retire verified cache file'],
  ['restore-archive','Restore archive'],['retire','Retire verified local copy'],
  ['archive-directory','Archive and verify directory'],['restore-directory','Restore verified directory']
])

function comparison(row) {
  if (row.kind !== 'remote-branch' || !row.default || row.default === row.name) return ''
  if (!Number.isInteger(row.ahead) || row.ahead < 0) return 'unverified'
  return row.ahead === 0 ? 'contained' : 'unique'
}

const diskLabels = new Map([['task','Managed workspaces'],['workspace','Task folders'],
  ['cache-review','Package and build caches'],['older-package','Older packages'],
  ['legacy','Legacy staging'],['storage','Other files'],['cache','Caches'],['generated','Generated runs']])

function allocationKey(row) {
  if (!row.volume || !row.bytes) return ''
  return diskLabels.has(row.kind) ? row.kind : 'other'
}

function cacheCandidate(row) {
  return row.status==='investigate' && ['cache-review','older-package'].includes(row.kind)
}

function totals(items) {
  const volumes = new Map(), unknownRules = new Set()
  const allocation = new Map()
  const remote = {contained:0,unique:0,unverified:0}
  const autoDelete = {enabled:0,disabled:0,unknown:0}
  let bytes = 0, savings = 0, branches = 0, local = 0, cacheReview = 0, duplicateBytes = 0
  for (const row of items) {
    if (['local-branch','remote-branch'].includes(row.kind)) branches++
    if (row.kind === 'local-branch') local++
    if (row.kind === 'github-auto-delete') {
      if (row.delete_branch_on_merge === true) autoDelete.enabled++
      else if (row.delete_branch_on_merge === false) autoDelete.disabled++
      else autoDelete.unknown++
    }
    const result = comparison(row)
    if (result) remote[result]++
    if (row.policy_available === false && row.project) unknownRules.add(row.project)
    savings += row.savings
    if (cacheCandidate(row)) cacheReview += row.bytes
    duplicateBytes += row.duplicate_bytes || 0
    if (!row.volume) continue
    const key = allocationKey(row)
    if (key) allocation.set(key,(allocation.get(key) || 0)+row.bytes)
    const volume = volumes.get(row.volume) || {bytes:0,savings:0}
    volume.bytes += row.bytes
    volume.savings += row.savings
    volumes.set(row.volume,volume)
    bytes += row.bytes
  }
  return {volumes,bytes,savings,branches,local,remote,unknownRules,autoDelete,allocation,cacheReview,duplicateBytes}
}

function matches(row,view) {
  if (view?.startsWith('allocated-')) return allocationKey(row) === view.slice(10)
  switch (view) {
    case 'git': return row.provider === 'git'
    case 'branches': return row.kind === 'remote-branch' || row.kind === 'local-branch'
    case 'storage': return row.provider === 'disk'
    case 'cache-review': return cacheCandidate(row)
    case 'archive': return row.provider === 'archive'
    case 'rules': return row.policy_available === false
    case 'contained': case 'unique': case 'unverified': return comparison(row) === view
    case 'agents': return row.action === 'update-agents'
    default: return !view || row.kind === view
  }
}

function groups(items,{query,view,volume,status,change}) {
  const grouped = new Map(), needle = query?.trim().toLowerCase()
  for (const row of items) {
    if (!matches(row,view) || (status && row.status !== status) || (volume && row.volume !== volume)) continue
    if (change === 'recent' && row.change === 'unchanged') continue
    if (change === 'deferred' && !row.deferred_until) continue
    if (change && !['recent','deferred'].includes(change) && change !== row.change) continue
    if (needle && ![row.name,row.path,row.group,row.kind,row.reason,row.history,row.id,row.project,row.task,
      row.action,row.tip,row.base,row.target,...(row.paths || [])].join(' ').toLowerCase().includes(needle)) continue
    const key = row.group || row.path || row.name
    const group = grouped.get(key) || {key,rows:[],bytes:0,savings:0,duplicate:0}
    group.rows.push(row)
    group.bytes += row.bytes
    group.savings += row.savings
    group.duplicate += row.duplicate_bytes || 0
    grouped.set(key,group)
  }
  const priorities = [...labels.keys()]
  const tier = row => row.deferred_until ? 2 : row.change === 'unchanged' ? 1 : 0
  const impact = item => Math.max(item.bytes,item.duplicate_bytes || item.duplicate || 0)
  // A mixed group inherits its first visible row's activity tier, with totals
  // over all matching rows for comparisons within the same tier.
  const order = (a,b,first=a,second=b) => tier(first)-tier(second) || b.savings-a.savings ||
    priorities.indexOf(first.status)-priorities.indexOf(second.status) || impact(b)-impact(a)
  for (const group of grouped.values()) group.rows.sort(order)
  return [...grouped.values()].sort((a,b)=>order(a,b,a.rows[0],b.rows[0]))
}

const validId = id => typeof id === 'string' && /^[a-f0-9]{20}$/.test(id)
const flags = report => (report.github === true ? ' --github' : '') + (report.remote === true ? ' --remote' : '') +
  (report.multica_live === true ? ' --multica-live' : '')

function guidance(report,row) {
  if (report.advisory) return ''
  if (row.kind==='worktree' && row.reason==='Dirty, untracked or ignored files present')
    return 'Review git status --ignored in this checkout. Save changes and move any files you need to keep, then rescan.'
  if (report.partial!==false || row.status!=='investigate' || row.owner_eligible!==true || !validId(row.id)) return ''
  return 'Only the owner should record completion after delivery. Rescan afterward. This grants no cleanup approval.\n'+
    'python3 -B "$CLI" queue complete --profile "$PROFILE"'+flags(report)+' --id '+row.id
}

function selection(report) {
  // Construct preview arguments from literals and opaque IDs only. The operator
  // supplies the local installation and profile, even when the report names them.
  const selected = new Set()
  const eligible = row => !report.advisory && report.partial === false && row.status === 'ready' &&
    actions.has(row.action) && validId(row.id) &&
    (row.action!=='retire-cache-file' || (row.provider==='disk' && row.kind==='cache-review' && row.cache_verified===true)) &&
    (!row.action.endsWith('-directory') || (row.provider==='archive' && row.format==='directory-v1')) &&
    (!row.action.endsWith('-remote') || (report.github === true && report.remote === true))
  function toggle(row,checked) {
    if (checked && eligible(row)) selected.add(row)
    else selected.delete(row)
  }
  function commands() {
    const result = []
    for (const action of actions.keys()) {
      const rows = [...selected].filter(row=>row.action===action)
      if (rows.length) result.push('python3 -B "$CLI" queue preview --profile "$PROFILE"'+flags(report)+
        ' --action '+action+rows.map(row=>' --id '+row.id).join('')+
        (action==='restore-directory' ? rows.map((_, index)=>' --destination "$DESTINATION_'+(index+1)+'"').join('') : ''))
    }
    return result
  }
  return {eligible,toggle,selected,commands}
}

function storageReview(report,filesystem='') {
  const rows=(report.review || []).filter(row=>!filesystem || (row.filesystems || [row.filesystem_id]).includes(filesystem))
  const view={rows,logical:0,allocated:0,shared:0,eligible:0,reclaimed:0,sharing_unknown:false}
  for (const row of rows) {
    for (const key of ['logical','allocated','shared','eligible']) view[key]+=row[key]
    view.sharing_unknown ||= row.sharing_unknown
  }
  return view
}

function projectReview(report, filesystem=report.selected_volume || '') {
  const block=report.storage_review
  if (block?.version!==1 || !Array.isArray(block.rows) || !Array.isArray(block.volumes)) return null
  return {
    rows:block.rows.filter(row=>!filesystem || row.filesystems.includes(filesystem)),
    volumes:block.volumes.filter(volume=>!filesystem || volume.filesystem_id===filesystem)
  }
}

function checkoutLines(row) {
  if (row.kind!=='worker-checkout') return []
  const {local,archive,remote_default:base,checkpoints={}}=row
  const tip=t=>{
    if (!t?.tip) return 'Unverified'
    const missing=t.missing || []
    const coverage=t.contains==null ? 'Unverified' : t.contains ? 'contains HEAD' : 'lacks HEAD'
    return [t.name,t.tip,coverage,missing.length ? (t.missing_count || missing.length)+' missing · '+missing.join(', ') : '']
      .filter(Boolean).join(' · ')
  }
  const lines=[
    'Local Git · '+(local?.tip || 'Unverified')+' · '+(local?.independent ? 'independent store' : 'independence unverified'),
    'Archive · '+(archive?.verified ? 'Verified restore · '+archive.archive_id+' · '+
      new Date(archive.verified_at*1000).toISOString() : 'Unverified'),
    'Default branch · '+tip(base)
  ]
  const entries=Object.values(checkpoints)
  if (!entries.length) lines.push('Checkpoints · None verified')
  for (const entry of entries) lines.push('Checkpoint · '+tip(entry))
  if (row.checkpoint_count>entries.length) lines.push('Showing '+entries.length+' of '+row.checkpoint_count+' checkpoints')
  return lines
}

function forecastLine(estimate) {
  if (!estimate) return ''
  if (!Number.isFinite(estimate.bytes_per_day))
    return 'Forecast unavailable · '+String(estimate.confidence_reason).replaceAll('_',' ')
  const seconds = value => value == null ? 'unknown' : Math.round(value).toLocaleString()+' s'
  return 'Forecast · '+Math.round(estimate.bytes_per_day).toLocaleString()+' bytes/day drawdown · '+
    estimate.sample_count+' observations · claim minimum in '+seconds(estimate.seconds_to_minimum)+
    ' · target in '+seconds(estimate.seconds_to_target)
}

function capacityLines(capacity) {
  const lines=['Limiting volume among measured filesystems · '+(capacity.limiting_volume ?? 'unknown'),
    capacity.assumption]
  for (const [fs,row] of Object.entries(capacity.volumes)) {
    lines.push(fs+' · '+row.status,
      (row.free ?? 'unknown')+' free · '+(row.headroom ?? 'unknown')+' headroom · '+
      (row.available ?? 'unknown')+' available · '+row.reserved+' reserved · '+row.required+
      ' required · '+(row.shortfall ?? 'unknown')+' shortfall',
      Object.entries(row.writes).map(([kind,value])=>kind+' '+value).join(' · '))
    if (row.claim_min_bytes!=null) lines.push('Disk claim minimum · '+row.claim_min_bytes+' bytes · '+
      (row.can_claim_by_disk==null?'Unknown':row.can_claim_by_disk?'Minimum met':'Below minimum'))
    if (row.allocated!==null) lines.push(row.allocated+' allocated at review'+
      (row.sharing_unknown?' · extent sharing unknown':''))
    if (row.status==='unknown') lines.push('Check current free space, headroom and reservations before dispatch.')
    if (row.stale.length) lines.push('Stale reservations still counted · '+row.stale.join(', '))
    if (row.reusable) lines.push('Could avoid '+row.reusable+' bytes with the verified read-only input for this revision.')
  }
  if (capacity.redundant_clone) lines.push(capacity.reuse_advisory ||
    'Possible redundant clone for the same owner, milestone and revision.')
  lines.push('Share verified read-only inputs by revision. Isolate writable checkouts by owner and milestone.',
    'Keep incremental build outputs outside source. Review archives only after confirmed delivery and all writers stop.',
    'No dispatch, reservation or cleanup is authorized.')
  return lines
}

const monitorReasons = new Map([
  ['first_observation','First observation'],['filesystem_changed','Filesystem changed'],
  ['new_project','First observation of this project'],['host_changed','Host changed'],
  ['scope_changed','Enrolled scope changed'],['coverage_changed','Measurement coverage changed'],
  ['clock_reversed','Clock did not advance'],['sample_gap','Observations are more than seven days apart'],
  ['monitor_unavailable','Local monitor unavailable'],
  ['monitor_busy_or_state_unavailable','Monitor busy or private state unavailable'],
  ['observation_or_state_write_failed','Observation or state write failed'],
  ['last_working_build','Last known working build'],['working_build_unverified','Working build evidence unavailable'],
  ['build_inventory_unavailable','Build inventory unavailable'],['build_enrollment_unverified','Build enrollment unverified'],
  ['build_retention_index_unavailable','Build retention index unavailable'],
  ['overlapping_build_family','Overlaps an enrolled build family'],['newest_builds','Newest builds'],
  ['minimum_age','Minimum retention age'],['active_or_pinned','Active or pinned']
])

function monitorLines(view,size,when) {
  const reason = key => monitorReasons.get(key) || 'Evidence unavailable'
  const delta = value => (value>0?'+':value<0?'−':'')+size(Math.abs(value))
  const elapsed = row => row.elapsed_seconds===null ? '' : ' over '+Math.round(row.elapsed_seconds).toLocaleString()+' s'
  return {
    summary:['Last successful observation · '+when(view.last_observation),
      view.coverage.complete ? view.coverage.roots+' roots · '+view.coverage.entries+' entries measured' :
        reason(view.coverage.reason)],
    projects:view.projects.map(row=>row.project+' · '+size(row.allocated_bytes)+' allocated · '+
      (row.reason || row.growth_bytes===null ? 'Growth unknown · '+reason(row.reason) : 'Growth '+delta(row.growth_bytes))+elapsed(row)),
    volumes:view.volumes.map(row=>'Filesystem '+row.id+' · '+size(row.free_bytes)+' free · '+
      (row.reason || row.free_delta_bytes===null ? 'Change unknown · '+reason(row.reason) :
        'Free-space change '+delta(row.free_delta_bytes))+elapsed(row)+(row.forecast?' · '+forecastLine(row.forecast):'')),
    alerts:view.alerts.map(alert=>(alert.kind==='free'?'Low free space':alert.kind==='forecast'?'Filesystem headroom':'Project growth')+' · '+alert.subject+
      ' · '+(alert.event==='retired'?'Volume changed':alert.event==='recovered'?'Recovered':alert.event==='raised'?'New warning':'Continuing pressure')),
    retention:view.retention.map(row=>[row.family,row.working_build,row.reasons.map(reason).join(' · ')].filter(Boolean).join(' · '))
  }
}

function appendReviewPage(target,rows,el,render) {
  let shown=0
  const more=el('button','Show more')
  more.onclick=()=>{
    more.remove()
    for (const row of rows.slice(shown,shown+6)) {
      target.append(render(row))
      shown++
    }
    if (shown<rows.length) target.append(more)
  }
  more.onclick()
}

function reviewPages(target,rows,el,render) {
  for (const [key,title] of [['eligible','Eligible'],['investigate','Investigate'],
      ['held','Held'],['partial','Incomplete evidence']]) {
    const batch=rows.filter(r=>r.decision===key)
    if (!batch.length) continue
    const group=el('section')
    target.append(group)
    group.append(el('h3',title+' · '+batch.length.toLocaleString()))
    appendReviewPage(group,batch,el,render)
  }
}

function pressureLines(report) {
  const lines=[]
  if (typeof report.claim_warning==='string') lines.push(report.claim_warning)
  const gib=n=>(n/1073741824).toFixed(2)+' GiB'
  for (const v of Array.isArray(report.volume_pressure)?report.volume_pressure:[]) {
    if (!v || !Number.isSafeInteger(v.free_bytes)) continue
    lines.push('Volume '+v.filesystem_id+' · '+gib(v.free_bytes)+' free ('+v.free_bytes+' bytes)'+
      (v.target_bytes!=null?' · target '+gib(v.target_bytes)+' · headroom '+gib(v.headroom_bytes)+' · shortfall '+gib(v.shortfall_bytes):'')+
      ' · measured change '+(Number.isSafeInteger(v.free_delta_bytes)?(v.free_delta_bytes>0?'+':'')+v.free_delta_bytes+' bytes':'unknown'))
    if (Number.isSafeInteger(v.claim_min_bytes)) lines.push('Multica claim minimum '+gib(v.claim_min_bytes)+
      (v.below_claim_minimum?' · Below threshold by '+v.claim_shortfall_bytes+' bytes. An online worker can reject work.':' · Disk minimum met. Other checks still apply.'))
    if (v.forecast) lines.push(forecastLine(v.forecast))
  }
  if (!report.claim_warning && report.multica_live && Array.isArray(report.volume_pressure) && !report.volume_pressure.some(v=>v?.claim_min_bytes!=null))
    lines.push('Multica claim minimum unknown. Online workers can still reject work. Set --multica-min-free.')
  if (Array.isArray(report.system_caches)) {
    lines.push('System cache estimates can overlap folder totals. No cleanup credit.')
    for (const row of report.system_caches) if (row) lines.push((row.filesystem_id||'Volume unknown')+' · '+
      row.provider+' · '+(Number.isSafeInteger(row.bytes)?(row.bytes/1e9).toFixed(2)+' GB / '+gib(row.bytes)+' ('+row.bytes+' bytes)':'unknown')+
      ' · '+(row.path||'')+' · '+row.reason)
  } else if (report.volume_pressure) lines.push('System caches not checked. Add --system-caches to include package and local Docker estimates.')
  const ticket = report.ticket_review
  for (const row of Array.isArray(ticket?.groups)?ticket.groups:[]) {
    if (!row || !Number.isSafeInteger(row.allocated_bytes)) continue
    const label = row.issue || (row.kind === 'shared_volume' ? 'Shared volume allocation' : 'Unknown owner')
    const holds = Array.isArray(row.holds) && row.holds.length ? row.holds.join(', ') : 'none observed'
    const unknowns = Array.isArray(row.unknowns) && row.unknowns.length ? row.unknowns.join(', ') : 'none observed'
    const recovery = Object.entries(row.restore_coverage || {}).map(([state,count])=>state.replaceAll('_',' ')+' '+count).join(', ')
    lines.push(label+' · '+(row.filesystem_id||'Volume unknown')+' · '+row.allocated_bytes+' allocated bytes · '+
      row.shared_bytes+' shared bytes · '+row.dependency_edges+' dependencies · holds '+holds+' · unknowns '+unknowns+' · restore coverage '+(recovery||'none')+' · review only')
  }
  for (const row of !ticket && Array.isArray(report.ticket_groups)?report.ticket_groups:[]) {
    if (!row || !Number.isSafeInteger(row.checkouts)) continue
    lines.push(row.ticket+' · '+row.source+' · '+row.filesystem_id+' · '+gib(row.allocated_bytes)+' observed · '+
      gib(row.shared_bytes)+' shared · shared object files '+(row.shared_objects??'unknown')+
      ' · '+row.dependency_edges+' dependency edges · '+(row.pins??'unknown')+' pins · '+row.verified_restores+'/'+row.checkouts+
      ' checkout restores verified · no cleanup credit')
  }
  if (Array.isArray(report.completed_retention)) {
    lines.push('Completed work retention preview')
    for (const row of report.completed_retention)
      lines.push(row.state+' · '+row.path+' · '+row.reasons.join(', '))
    for (const [reason, bytes] of Object.entries(report.completed_retention_held_bytes || {}))
      lines.push(reason+' · '+bytes+' held bytes')
  }
  return lines
}

if (typeof module !== 'undefined') module.exports = {pressureLines,groups,totals,selection,guidance,storageReview,projectReview,reviewPages,capacityLines,checkoutLines,monitorLines}
else dashboard(JSON.parse(document.getElementById('report').textContent))

function dashboard(report) {
  const get = id => document.getElementById(id)
  const {items} = report
  const stats = totals(items)
  const basket = selection(report)
  const n = value => value.toLocaleString()
  const when = epoch => epoch ? new Date(epoch*1000).toLocaleString() : 'None recorded'
  function size(bytes) {
    const units = ['B','KiB','MiB','GiB','TiB','PiB']
    let i = 0
    while (bytes >= 1024 && i < units.length-1) { bytes /= 1024; i++ }
    return bytes.toLocaleString(undefined,{maximumFractionDigits:2})+' '+units[i]
  }
  function el(tag,text,style) {
    const node = document.createElement(tag)
    if (style) node.className = style
    // Make control characters and bidi overrides in untrusted names visible.
    if (text != null) node.textContent = String(text).replace(/[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/g,
      c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))
    return node
  }
  function button(title,onclick) {
    const node = el('button',title)
    node.onclick = onclick
    return node
  }
  if (report.monitor) {
    const section = get('monitor-view')
    section.hidden = false
    get('queue-view')?.remove()
    section.append(el('h1','Local storage monitor'),el('p','Advisory · '+report.monitor.status))
    const view = monitorLines(report.monitor,size,when)
    for (const text of view.summary) section.append(el('p',text))
    for (const [label,rows] of [['Project growth',view.projects],['Filesystem free space',view.volumes],
      ['Alerts',view.alerts],['Build retention',view.retention]]) {
      if (!rows.length) continue
      const group = el('section')
      group.append(el('h2',label))
      const list = el('ul')
      for (const text of rows) list.append(el('li',text))
      group.append(list)
      section.append(group)
    }
    return
  }
  if (report.capacity) {
    get('scope').textContent='Advisory · '+when(report.scanned_at)
    const section=el('section')
    section.append(el('h2','Peak storage before dispatch · bytes'))
    for (const line of capacityLines(report.capacity)) section.append(el('p',line))
    get('overview').replaceWith(section)
    for (const id of ['coverage','filters','groups','more']) get(id).remove()
    return
  }
  if (report.receipts?.length) {
    const receipts=el('section')
    receipts.append(el('h2','Action receipts'))
    for (const receipt of report.receipts) {
      const details=el('details')
      details.append(el('summary',receipt.action+' · '+receipt.states.join(', ')+' · '+receipt.receipt_id))
      details.append(el('p','Confirmed reclaimed · '+(receipt.confirmed_reclaimed===null
        ? 'Unknown' : receipt.confirmed_reclaimed+' bytes')))
      for (const [volume,v] of Object.entries(receipt.volumes || {})) {
        const staged=v.staging_bytes ?? ('unknown ('+(v.staging_completed_bytes ?? 0)+' completed)')
        details.append(el('p',volume+' · '+v.allocated+' allocated · '+v.shared+' known shared · '+
          v.eligible+' eligible · '+staged+' staged · free '+(v.before ?? 'unknown')+
          ' to '+(v.after ?? 'unknown')+' · net '+(v.net_change ?? 'unknown')+' · reclaimed '+
          (v.confirmed_reclaimed ?? 'unknown')+' bytes'))
      }
      for (const step of receipt.restore_steps) details.append(el('p',step))
      receipts.append(details)
    }
    get('reviews').before(receipts)
  }
  const context=pressureLines(report)
  if (context.length) {
    const section=el('section')
    section.append(el('h2','Volume and ticket review'))
    for (const line of context) section.append(el('p',line))
    get('reviews').before(section)
  }
  const worker=report.sources?.worker?.summary
  if (worker && Number.isSafeInteger(worker.runs)) {
    const summary=el('section')
    summary.append(el('h2','Multica workspace review'),
      el('p',worker.runs+' runs · '+worker.issues+' issues · '+worker.unverified_paths+' unverified paths'))
    if (Number.isSafeInteger(worker.nominated)) summary.append(el('p',
      worker.matching+' of '+worker.nominated+' nominated checkouts match the earlier restore catalogs · '+worker.shallow+' shallow. All remain held.'))
    const release=report.sources.worker.release
    if (release) {
      const labels={
        requested:'Unsigned request created. Awaiting the worker owner.',
        absent:'No worker release supplied.',
        reviewed:'Worker replies and reconstruction verified. Awaiting owner confirmation.',
        confirmed:'Owner confirmed the worker release at scan. Check dependencies and obtain separate removal approval.',
        verified:'Worker owner signature verified at scan. Separate recovery checks and deletion approval required.',
        blocked:'Release blocked. Check the entire batch for changes, writers and incomplete evidence.',
        invalid:'Release unavailable. Check the private paths, signature, expiration and current batch.'
      }
      summary.append(el('p',labels[release.state] || 'Unknown release state. Keep all checkouts.'))
      if (Number.isSafeInteger(release.expires)) summary.append(el('p','Release window ends '+new Date(release.expires*1000).toUTCString()))
    }
    const gaps=el('details')
    gaps.append(el('summary','Evidence gaps by run'))
    for (const [gap,count] of Object.entries(worker.field_gaps || {})) gaps.append(el('p',gap+' · '+count))
    summary.append(gaps)
    get('overview').before(summary)
  }
  const projectView=projectReview(report)
  if (projectView) {
    get('review-title').textContent='Project storage review'
    get('reviews').hidden=false
    const select=get('filesystem')
    for (const volume of projectView.volumes) {
      if (volume.filesystem_id) select.add(new Option(volume.filesystem_id,volume.filesystem_id))
    }
    if (report.selected_volume) select.value=report.selected_volume
    const rank=get('ranked'), pressure=get('project-volumes')
    const labels={hold:'Hold',investigate:'Investigate',rebuildable:'Rebuildable',
      archive_first:'Archive first',ready:'Provider ready'}
    const estimate=row=>row.estimated_bytes===null?'Estimate unknown':size(row.estimated_bytes)+' estimated recoverable'
    select.onchange=()=>{
      const view=projectReview(report,report.selected_volume || select.value)
      pressure.replaceChildren()
      rank.replaceChildren()
      if (!view.rows.length) get('measurements').textContent='No storage findings in this selection.'
      else get('measurements').textContent=view.rows.length.toLocaleString()+' findings · advisory estimates'
      for (const volume of view.volumes) {
        const free=volume.free_fraction===null?'Free space unknown':
          volume.free_fraction.toLocaleString(undefined,{style:'percent',maximumFractionDigits:1})+
          ' free · '+size(volume.free_bytes)+' of '+size(volume.capacity_bytes)
        const entry=el('section',null,'project-volume')
        entry.append(el('h3',volume.filesystem_id || 'Unassigned'),el('p',free),
          el('p',[size(volume.allocated_bytes)+' allocated',size(volume.shared_bytes)+' known shared',
            estimate(volume),volume.unknown_estimates+' unknown estimates',
            size(volume.archive_bytes)+' archive first',size(volume.held_bytes)+' held',
            size(volume.provider_savings)+' provider savings'].join(' · ')))
        pressure.append(entry)
      }
      appendReviewPage(rank,view.rows,el,row=>{
        const box=el('details')
        box.append(el('summary',[row.finding_id,row.project || 'Unassigned',row.filesystem_id || 'Unknown filesystem',
          labels[row.disposition],estimate(row)].join(' · ')))
        box.ontoggle=()=>{
          if (!box.open || box.querySelector('code')) return
          box.append(el('code',row.path || 'Path unavailable'),el('p',row.category+' · '+size(row.allocated_bytes)+' allocated'))
          if (row.duplicate_bytes) box.append(el('p',size(row.duplicate_bytes)+' duplicate content'))
          for (const [label,values] of [['Reason',row.reason_codes],['Hold',row.holds],['Gap',row.gaps],
            ['Recovery',[row.recovery]],['Next check',[row.next_check]]]) {
            for (const value of values) if (value) box.append(el('code',label+' · '+value))
          }
          if (row.evidence) box.append(el('pre',JSON.stringify(row.evidence,null,2),'project-evidence'))
        }
        return box
      })
    }
    select.onchange()
  } else if (report.review?.length) {
    get('reviews').hidden=false
    const select=get('filesystem')
    const names=new Map()
    for (const r of report.review) {
      for (const fs of r.filesystems) if (!names.has(fs) || r.filesystem_id) names.set(fs,r.volume || fs)
    }
    for (const [id,name] of names) {
      if (id && (!report.selected_volume || report.selected_volume===id))
        select.add(new Option(id===name ? id : name+' · '+id,id))
    }
    if (report.selected_volume && names.has(report.selected_volume)) select.value=report.selected_volume
    const measures=r=>[size(r.logical)+' logical',size(r.allocated)+' allocated',
      size(r.shared)+' known shared',r.sharing_unknown?'extent sharing unknown':'',
      size(r.eligible)+' eligible'].filter(Boolean).join(' · ')
    select.onchange=()=>{
      const view=storageReview(report,select.value)
      get('measurements').textContent=measures(view)+' · '+size(view.reclaimed)+' reclaimed'
      const target=get('ranked')
      target.replaceChildren()
      reviewPages(target,view.rows,el,row=>{
        const box=el('details')
        box.append(el('summary',[row.label || row.path || row.owner,row.id,
          size(row.eligible)+' eligible',row.holds[0] || row.next_check].join(' · ')))
        box.ontoggle=()=>{
          if (!box.open || box.querySelector('code')) return
          box.append(el('code',row.filesystems.join(', ')+' · '+when(row.evidence_at)),el('p',measures(row)))
          for (const line of checkoutLines(row)) box.append(el('code',line))
          for (const [label,values] of [['Member',row.members],['Owner',[row.owner || 'Unverified']],['Run',[row.run_id]],
              ['Dependency',row.dependencies.map(d=>d.kind+' · '+d.path)],
              ['Hold',row.holds],['Excluded',row.exclusions],['Missing',row.missing],
              ['Next check',[row.next_check]],['Retained copy',[row.retained || 'Unverified']],
              ['Recovery',[row.recovery || 'Unverified']],['Receipt',row.receipts]]) {
            for (const value of values) if (value) box.append(el('code',label+' · '+value))
          }
        }
        return box
      })
    }
    select.onchange()
  }
  if (report.partial) {
    get('warning').hidden = false
    get('warning').textContent = 'Partial scan. Check source errors and refresh before previewing.'
    get('coverage').open = true
  }
  const coverage = get('sources')
  if (Array.isArray(report.coverage_gaps) && report.coverage_gaps.length) {
    const gaps=el('details')
    gaps.append(el('summary','Coverage notes · '+report.coverage_gaps.length))
    for (const gap of report.coverage_gaps.slice(0,100)) if (gap) gaps.append(el('p',gap.path+' · '+gap.reason))
    if (report.coverage_gaps.length>100) gaps.append(el('p','Showing the first 100. Use the private JSON report for all paths.'))
    coverage.append(gaps)
  }
  const volumeTable = el('table')
  volumeTable.setAttribute('aria-label','Allocated bytes and possible savings by volume')
  const headings = volumeTable.createTHead().insertRow()
  for (const name of ['Volume','Allocated','Possible savings']) headings.append(el('th',name))
  const volumes = volumeTable.createTBody()
  for (const [name,v] of stats.volumes) {
    volumes.insertRow().append(el('td',name),el('td',size(v.bytes)),el('td',size(v.savings)))
    get('volume').add(new Option(name,name))
  }
  if (stats.volumes.size) coverage.append(volumeTable)
  coverage.append(el('p','Duplicate estimates overlap allocations. Shared extents, snapshots and hard links can reduce savings. Branch removal and local quarantine receive no credit.'),
    el('p','Profile · '+report.profile),el('p','GitHub checks '+(report.github?'on':'off')+
      ' · Remote actions '+(report.remote?'enabled':'off')))
  for (const [name,source] of Object.entries(report.sources)) {
    coverage.append(el('p',name+' · '+when(source.at)+' · '+(source.error || 'Complete'),source.error?'unknown':''))
  }
  coverage.append(el('p','Protected paths · '+(report.protected_paths.join(' · ') || 'None configured')),
    el('p','Protected branches · '+(report.protected_branches.join(' · ') || 'None configured')))
  get('coverage').firstElementChild.append(' · Last complete scan '+when(report.last_good))

  const views = [['','All categories'],['git','Git and worktrees'],['branches','All branch tips'],['local-branch','Local branches'],
    ['remote-branch','GitHub branches'],['contained','GitHub · contained'],['unique','GitHub · unique'],
    ['unverified','GitHub · unverified'],['rules','Unknown rules'],['worktree','Worktrees'],
    ['github-auto-delete','GitHub · auto-delete after merge'],
    ['storage','Storage and projects'],['cache-review','Caches to review'],['duplicate','Duplicate files'],['agents','AGENTS.md suggestions'],
    ['archive','NAS and recovery']]
  for (const [key,name] of views) get('view').add(new Option(name,key))
  // Each visual has a text equivalent that doubles as a keyboard-accessible filter.
  function svg(parent,tag,attrs) {
    const node = document.createElementNS('http://www.w3.org/2000/svg',tag)
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value)
    parent.append(node)
    return node
  }
  function linkMark(mark,filter) {
    mark.onclick = ()=>filter.click()
    mark.onmouseenter = ()=>filter.classList.add('hover')
    mark.onmouseleave = ()=>filter.classList.remove('hover')
    const title = svg(mark,'title',{})
    title.textContent = filter.innerText.replace(/\s+/g,' ')
  }
  function strip(parent,parts,filters,units=false) {
    const total = parts.reduce((sum,[,count])=>sum+count,0)
    if (!total) return
    const plot = svg(parent,'svg',{viewBox:'0 0 1000 10',preserveAspectRatio:'none','aria-hidden':true})
    let x = 0
    // Only use one mark per branch when each mark has room at phone widths.
    const discrete = units && total<=48
    for (const [key,count] of parts) {
      if (!count) continue
      const width = (discrete ? 1 : count)*1000/total
      for (let i=0; i<(discrete ? count : 1); i++) {
        const mark = svg(plot,'rect',{x,width:discrete ? width-6 : width,height:10,class:'ink-'+key})
        linkMark(mark,filters.get(key))
        x+=width
      }
    }
  }
  function shortcut(key,text,change='') {
    const control = button(text,()=>{
      reset(key,change)
      get('filters').focus({preventScroll:true})
      get('filters').scrollIntoView({block:'start'})
    })
    control.setAttribute('aria-controls','groups')
    return control
  }
  function swatch(key) {
    const mark = el('span',null,'swatch ink-'+key)
    mark.setAttribute('aria-hidden','true')
    return mark
  }
  const scope = get('scope')
  const space = report.space===true && report.advisory===true
  if (space) {
    scope.textContent = 'Read-only space review'
    if (Array.isArray(report.roots)) for (const path of report.roots) coverage.append(el('code',path))
  } else scope.append(shortcut('branches',n(stats.branches)+' branch tips'),shortcut('local-branch',n(stats.local)+' local'),
    shortcut('remote-branch',n(stats.branches-stats.local)+' GitHub'))
  const disk = get('disk-plot')
  const ring = svg(disk,'svg',{viewBox:'0 0 120 120','aria-hidden':true})
  const center = el('div')
  center.append(el('strong',size(stats.bytes)),el('span','Allocated'))
  disk.append(center)
  const slices = [...stats.allocation].sort((a,b)=>b[1]-a[1])
  const diskFilters = new Map()
  let start = 0
  for (const [key,bytes] of slices) {
    const share = 100*bytes/stats.bytes
    const gap = slices.length>1 ? Math.min(share*.15,.55) : 0
    const arc = svg(ring,'circle',{cx:60,cy:60,r:50,pathLength:100,transform:'rotate(-90 60 60)',
      'stroke-dasharray':(share-gap)+' 100','stroke-dashoffset':-start,class:'ink-'+key})
    start+=share
    const label = diskLabels.get(key) || 'Other allocations'
    get('view').add(new Option('Disk · '+label,'allocated-'+key))
    const filter = shortcut('allocated-'+key,'')
    filter.append(swatch(key),el('span',label),el('strong',size(bytes)))
    filter.onmouseenter = filter.onfocus = ()=>arc.classList.add('highlight')
    filter.onmouseleave = filter.onblur = ()=>arc.classList.remove('highlight')
    get('disk-key').append(filter)
    diskFilters.set(key,filter)
    linkMark(arc,filter)
  }
  const compact = el('div',null,'compact')
  disk.append(compact)
  strip(compact,slices,diskFilters)
  if (!slices.length) {
    svg(ring,'circle',{cx:60,cy:60,r:50,class:'empty'})
    get('disk-key').append(el('p','No allocated files measured. Check scan coverage.'))
  }
  const duplicates = items.filter(row=>row.kind==='duplicate')
  if (space) {
    for (const name of stats.volumes.keys()) {
      const v = report.totals?.volumes?.[name]
      if (Number.isSafeInteger(v?.free) && Number.isSafeInteger(v.capacity))
        get('savings').append(el('strong','Volume '+name+' · '+size(v.free)+' free of '+size(v.capacity)))
    }
  } else get('savings').append(el('strong',size(stats.savings)+' possible savings'))
  if (!space && duplicates.length) get('savings').append(shortcut('duplicate',size(stats.duplicateBytes)+' across '+n(duplicates.length)+' duplicate sets'))
  if (stats.volumes.size===1) get('disk-title').append(el('span','Volume '+[...stats.volumes.keys()][0]))

  const {contained,unique,unverified} = stats.remote
  const remoteCount = contained+unique+unverified
  if (space) {
    get('branch-title').textContent = 'Space to review'
    const panel = get('branch-key')
    panel.classList.add('estimates')
    for (const [key,label,value] of [
      ['cache-review','Caches and older packages',stats.cacheReview],
      ['duplicate','Extra copies · '+n(duplicates.length)+' sets',stats.duplicateBytes]
    ]) {
      const filter = shortcut(key,label)
      filter.append(el('strong',size(value)))
      panel.append(filter)
    }
    get('branch-plot').hidden = true
    get('policies').append(el('p','Estimates may overlap and include protected files. Check each path and its recovery options before cleanup.'))
  } else if (report.github) {
    get('branch-title').append(el('span',n(remoteCount)+' non-default'))
    if (remoteCount) {
      const branchFilters = new Map()
      for (const [key,count,label] of [['contained',contained,'contained'],['unique',unique,'with unique commits'],
        ['unverified',unverified,'unverified']]) {
        if (!count && key==='unverified') continue
        const filter = shortcut(key,'')
        filter.append(swatch(key),el('strong',n(count)),el('span',label))
        get('branch-key').append(filter)
        branchFilters.set(key,filter)
      }
      strip(get('branch-plot'),Object.entries(stats.remote),branchFilters,true)
      if (contained) get('branch-key').after(el('p','Contained tips are already in the target branch’s history.','explanation'))
    } else get('branch-plot').append(el('p','No non-default branches reported.'))
    const policies = get('policies')
    const {enabled,disabled,unknown} = stats.autoDelete
    if (enabled+disabled+unknown) {
      const policy = shortcut('github-auto-delete','Auto-delete after merge')
      policy.append(el('strong',n(enabled)+' on · '+n(disabled)+' off · '+n(unknown)+' unknown'))
      policies.append(policy)
    }
    if (stats.unknownRules.size) {
      const rules = shortcut('rules','Unknown rules')
      rules.className = 'rules'
      rules.append(el('strong',n(stats.unknownRules.size)+(stats.unknownRules.size===1?' repository':' repositories')))
      policies.append(rules)
      coverage.append(el('p','Unknown rules · '+[...stats.unknownRules].sort().join(' · ')))
    }
  } else {
    get('branch-plot').append(el('p','GitHub checks are off for this scan.'))
    get('branch-key').append(shortcut('local-branch',n(stats.local)+' local branches'),
      shortcut('worktree',n(items.filter(row=>row.kind==='worktree').length)+' worktrees'))
  }
  const quick = get('shortcuts')
  get('queue-title').append(el('span',n(items.length)))
  const suggestions = items.filter(row=>row.action==='update-agents')
  const recent = items.filter(row=>row.change!=='unchanged')
  if (suggestions.length) quick.append(shortcut('agents',n(suggestions.length)+' AGENTS.md suggestions'))
  quick.append(shortcut('',n(recent.length)+' new or changed','recent'))

  let status = ''
  const tabs = new Map()
  const distribution = []
  for (const [key,label] of [['','All'],...labels]) {
    const count = items.filter(row=>!key || row.status===key).length
    const tab = button('',()=>{
      status = key
      refresh()
    })
    if (key) {
      distribution.push([key,count])
      tab.append(swatch(key))
    }
    tab.append(el('span',label),el('strong',n(count)))
    tabs.set(key,tab)
    get('statuses').append(tab)
  }
  strip(get('distribution'),distribution,tabs)

  function showSelection() {
    const count = basket.selected.size
    get('basket').hidden = count===0
    get('count').textContent = n(count)+' selected for preview'
    get('commands').replaceChildren(...basket.commands().map(cmd=>el('pre',cmd)))
  }
  function reset(view='',change='') {
    status = get('query').value = get('volume').value = ''
    get('view').value = view
    get('change').value = change
    refresh()
  }
  function badge(row) {
    const label = el('strong',labels.get(row.status) || 'Unknown','badge')
    if (labels.has(row.status)) label.classList.add(row.status)
    return label
  }
  function finding(row) {
    const article = el('article')
    const header = el('div',null,'line')
    header.append(badge(row),el('strong',row.kind+' · '+row.name),el('span',row.change))
    if (row.deferred_until) header.append(el('span','Deferred until '+when(row.deferred_until)))
    article.append(header,el('code',row.path),el('p',row.reason,'reason'))
    const next = guidance(report,row)
    if (next) for (const line of next.split('\n')) article.append(el('pre',line))
    if (row.history) article.append(el('p',row.history))
    if (row.pair) article.append(el('p',[row.project,row.pair,row.policy_available===false?'Rules unknown':'']
      .filter(Boolean).join(' · ')))
    if (row.tip && row.provider==='git') {
      const counts = Number.isInteger(row.ahead) ? ' · '+row.ahead+' ahead · '+row.behind+' behind' : ''
      article.append(el('code','Tip · '+row.tip+counts),el('code','Target · '+(row.target || '?')+' · '+(row.base || '?')))
    }
    for (const pr of row.pulls || []) article.append(el('code',pr.state+' · '+pr.url))
    if (row.volume) article.append(el('p','Volume '+row.volume+' · '+size(row.bytes)+' allocated'+
      (space?'':' · '+size(row.savings)+' possible savings')))
    if (row.paths) {
      article.append(el('p',size(row.duplicate_bytes)+' duplicate estimate · excluded from savings'))
      for (const path of row.paths) article.append(el('code',path))
    }
    if (row.uncertainty) article.append(el('p',row.uncertainty))
    if (row.diff) {
      const diff = el('pre',null,'diff')
      diff.textContent = row.diff
      article.append(diff)
    }
    if (row.format==='directory-v1') {
      if (row.receipt) article.append(el('p','Archive receipt · '+row.receipt))
      article.append(el('p','Archive status · '+row.archive_status),
        el('p','Independent recovery · '+(row.restore_coverage?.reason || row.independent_recovery)),
        el('p','Local retirement · Held'))
      if (row.action==='restore-directory')
        article.append(el('p','Choose an unused local destination per ID. Add --portable to relocate internal links.'))
    }
    if (row.build_retention && Array.isArray(row.build_retention.reasons)) {
      const retention = row.build_retention
      article.append(el('p','Build retention · '+retention.reasons.map(key=>monitorReasons.get(key) || 'Review').join(' · ')))
      if (retention.working_build) article.append(el('p','Working build · '+retention.working_build))
    }
    if (row.recovery) article.append(el('p','Recovery · '+row.recovery))
    const evidence = el('details')
    evidence.append(el('summary','Full evidence · '+row.id))
    evidence.ontoggle = ()=>{
      if (evidence.open && !evidence.querySelector('pre')) {
        const data = el('pre')
        data.textContent = JSON.stringify(row,null,2)
        evidence.append(data)
      }
    }
    article.append(evidence)
    if (basket.eligible(row)) {
      const label = el('label',null,'pick')
      const check = el('input')
      check.type = 'checkbox'
      check.checked = basket.selected.has(row)
      check.onchange = ()=>{
        basket.toggle(row,check.checked)
        showSelection()
      }
      label.append(check,el('span','Preview · '+actions.get(row.action)))
      article.append(label)
    }
    return article
  }

  function groupCard(group) {
    const first = group.rows[0]
    const card = el('details',null,'group')
    const heading = el('summary')
    const title = el('span',null,'subject')
    const types = [...new Set(group.rows.map(row=>row.kind))]
    const context = [types.join(' / '),first.history,first.reason].filter((v,i,a)=>v && a.indexOf(v)===i)
    title.append(el('strong',group.key),el('span',context.join(' · ')))
    const impact = group.savings ? size(group.savings)+' possible' : group.duplicate ?
      size(group.duplicate)+' overlap' : group.bytes ? size(group.bytes)+' allocated' : ''
    const counts = el('span',null,'impact')
    if (impact) counts.append(el('strong',impact))
    if (group.rows.length>1) counts.append(el('span',n(group.rows.length)+' findings'))
    heading.append(badge(first),title,counts)
    card.append(heading)
    let displayed = 0
    const more = button('Show more findings',()=>{
      for (const row of group.rows.slice(displayed,displayed+12)) {
        card.insertBefore(finding(row),more)
        displayed++
      }
      more.hidden = displayed===group.rows.length
    })
    card.append(more)
    card.ontoggle = ()=>{ if (card.open && !displayed) more.click() }
    return card
  }

  function refresh() {
    for (const [key,tab] of tabs) tab.setAttribute('aria-pressed',String(key===status))
    const result = groups(items,{status,query:get('query').value,view:get('view').value,
      change:get('change').value,volume:get('volume').value})
    const rows = result.flatMap(group=>group.rows)
    const target = get('groups')
    target.replaceChildren()
    get('bulk').replaceChildren()
    for (const [key,name] of actions) {
      const eligible = rows.filter(row=>row.action===key && basket.eligible(row) && !row.deferred_until)
      if (eligible.length<2) continue
      get('bulk').append(button('Select '+n(eligible.length)+' for preview · '+name,()=>{
        for (const row of eligible) basket.toggle(row,true)
        showSelection()
        refresh()
      }))
    }
    let displayed = 0
    const more = get('more')
    more.onclick = ()=>{
      for (const group of result.slice(displayed,displayed+24)) {
        target.append(groupCard(group))
        displayed++
      }
      get('results').textContent = rows.length ?
        n(rows.length)+' findings · Showing '+n(displayed)+' of '+n(result.length)+' groups' :
        'No matching findings. Try resetting the filters.'
      more.hidden = displayed===result.length
    }
    more.click()
  }
  for (const id of ['view','volume','change']) get(id).onchange = refresh
  get('query').oninput = refresh
  get('reset').onclick = ()=>reset()
  get('clear').onclick = ()=>{
    basket.selected.clear()
    showSelection()
    refresh()
  }
  refresh()
}
