'use strict'
const path = require('node:path')
const fs = require('node:fs/promises')
const {buildPlan,preview:previewPlan} = require('./plan')
const {supported,trash,recycle} = require('./recycle')

const labels = ['Dependencies', 'Build output', 'Caches', 'Other']
const clean = text => text.replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, '�')
const {history,changes,dashboard,size,delta,date} = require('./dashboard')
function advisoryRows(results, review) {
  const reasons = {metadata:'Directory was changing',missing:'Entry disappeared',denied:'Access denied'}
  const rows = ['Review only · A fresh complete scan is required for cleanup and trends']
  if (review.protected) rows.push('Protection markers observed')
  results.forEach((result,i) => {
    if (results.length > 1) rows.push('Folder '+(i+1)+' of '+results.length)
    if (result.failure) {
      rows.push(result.failure)
      return
    }
    if (result.values.every(value => value === 0) && result.firstGap !== result.lastGap) {
      rows.push('No verified measurements for this folder')
    }
    rows.push(...result.rows.slice(1,-1))
    if (result.retries) rows.push(result.retries+' '+(result.retries === 1 ? 'retry' : 'retries')+' started')
    for (let j = result.firstGap; j < result.lastGap; j++) {
      const gap = review.gaps[j]
      rows.push(reasons[gap.reason]+' · '+clean(gap.path)+' · '+gap.attempts+' '+(gap.attempts === 1 ? 'attempt' : 'attempts'))
    }
  })
  if (review.gapOverflow) rows.push(review.gapOverflow+' additional gaps')
  return rows
}

function localName(dir) {
  const parts = []
  for (let d = dir; d?.parent; d = d.parent) parts.push(d.name)
  return parts.reverse().join(path.sep)
}

function reviewReason(dir, now, days) {
  for (let d = dir; d; d = d.parent) {
    if (d.shared) return 'Shared storage'
    if (d.active) return 'Active marker'
    if (d.keep) return 'Keep marker'
    if (d.protected) return 'Agent, session or recovery data'
  }
  if (dir.containsProtected) return 'Protected or shared files'
  if (dir.skipped) return 'Incomplete measurement'
  if (dir.newest > now - days * 86400000) return 'Changed within '+days+' days'
  return undefined
}

function review(index, now = Date.now()) {
  const candidates = [], excluded = []
  let bytes = 0
  // Only outer category roots participate. Never add nested folder sizes twice.
  for (const dir of index.categories.flat()) {
    if (!dir.bytes) continue
    const reason = reviewReason(dir, now, index.options.staleDays)
    if (reason) excluded.push({dir,reason})
    else { candidates.push(dir); bytes += dir.bytes }
  }
  return {candidates, excluded, bytes}
}

// Create only the visible page of TreeItems, even in directories with tens of
// thousands of children. Sorting never changes the recorded scan order.
function page(list, render, offset = 0) {
  const rows = list.slice(offset, offset + 50).map(render)
  if (offset + 50 < list.length) rows.push({
    label:'More…', description:(list.length-offset-50).toLocaleString()+' remaining',
    children:()=>page(list, render, offset+50)
  })
  return rows
}
const bySize = (a,b) => b.bytes-a.bytes
const note = label => ({label})
const action = (label, icon, command) => ({label,icon,command:{title:label,command}})
const section = (label, icon, description, children) => ({label,icon,description,children})

function reportTree(index, values, snapshot, samples=[]) {
  const root = index.root
  const preview = review(index)
  const entry = (dir, label, other=false) => ({
    label:clean(label || dir.name), icon:'folder', dir,
    description:size(other ? dir.other : dir.bytes),
    tooltip:clean(localName(dir) || dir.name) + '\n' +
      (other ? 'Other only' : dir.files.toLocaleString()+' files') + ' · ' +
      (other ? dir.other : dir.bytes).toLocaleString() + ' bytes\nUse Reveal Folder to locate this folder.',
    children:dir.children.length || dir.direct ? () => contents(dir,other) : undefined
  })
  const folders = (list,other=false,full=false) => {
    const ranked = other ? list.filter(d=>d.other).sort((a,b)=>b.other-a.other) : [...list].sort(bySize)
    return page(ranked, d=>entry(d,full ? localName(d) : d.name,other))
  }
  function contents(dir,other=false) {
    const rows = folders(dir.children,other)
    if (dir.direct) rows.unshift({label:'Files directly here',description:size(dir.direct),icon:'files',dir})
    return rows
  }
  function fileRows(groups,files) {
    const types = [...groups].sort((a,b)=>b[1]-a[1])
    return [
      section('By file type','symbol-class','',()=>types.map(([label,n])=>({label,description:size(n)}))),
      section('Largest files','file','Top '+files.length,()=>files.map(f=>({
        label:clean(f.name), description:size(f.bytes), dir:f.parent, icon:'file',
        tooltip:clean(path.join(localName(f.parent),f.name))+'\nClick to reveal its folder.'
      }))),

    ]
  }
  const {artifactRows}=require('./artifacts')
  const otherRows = () => [...artifactRows(index),...fileRows(index.types,index.largest),...contents(root,true)]
  function category(i) {
    const value = values[i+3]
    return {label:labels[i],icon:['package','tools','database','files'][i],description:size(value),
      tooltip:value.toLocaleString()+' logical bytes'+(i===3 ? '\nFiles outside recognized dependencies, build output and caches. Includes personal and project data. Expand to inspect types and largest files.' : ''),
      children: !value ? undefined : i===3 ? otherRows : ()=>folders(index.categories[i],false,true)}
  }
  function dated(list,artifacts=false) {
    return page([...list].sort((a,b)=>a.newest-b.newest || bySize(a,b)),d=>{
      const age=Math.floor(((index.scannedAt??Date.now())-d.newest)/86400000)
      const last=Number.isFinite(age) && age>=0 ? age+'d ago' : 'Date unknown'
      const row=entry(d,localName(d)||d.name)
      const evidence=index.evidence && require('./evidence').describe(index.evidence,d)
      const description=size(d.bytes)+' · '+last+(d.skipped?' · partial':'')
      return {...row,description:evidence ? evidence.label+' · '+description : description,
        tooltip:row.tooltip+'\nLatest observed modification: '+new Date(d.newest).toLocaleString()+
          '\n'+(evidence?.label || 'Check for unique work and uncommitted changes. Age does not establish disuse.'),
        children:evidence ? ()=>[
          ...evidence.rows,
          ...(artifacts ? dated(d.children,false) : row.children?.()||[]),
          ...(artifacts && d.direct ? [{label:'Files directly here',description:size(d.direct),dir:d}] : [])
        ] : row.children}
    })
  }
  const report = section('Report','custodian',size(root.bytes),()=>[
    action('Export summary as JSON…','export','agentCustodian.exportSummary'),
    action('Overview','graph','agentCustodian.dashboard'),
    ...(index.inaccessible?.length ? [section('Access denied','warning',index.inaccessible.length+' skipped · partial scan',
      ()=>index.inaccessible.map(name=>note(clean(name))))] : []),
    {...entry(root), description:'Measured folder', children:undefined},
    {label:values[0].toLocaleString()+' files',description:values[1].toLocaleString()+' subfolders'},
    section('Storage by category','pie-chart','',()=>labels.map((_,i)=>category(i))),
    ...(index.artifacts?.length ? [section('Local artifact folders','archive',String(index.artifacts.length),()=>dated(index.artifacts,true))] : []),
    largest,
    ...fileRows(index.allTypes,index.allLargest),
    {label:values[2].toLocaleString()+' skipped',description:'Includes links, .git and exclusions',tooltip:snapshot}
  ])
  report.expanded = true
  const largest = section('Largest Folders','list-ordered','',()=>root.children.length || root.direct ? contents(root) : [note('Empty folder')])
  function finishedPlans() {
    if (!index.evidence?.finished) return []
    const {finished,skipped}=index.evidence
    const trees=index.worktrees.filter(d=>finished.has(d))
    const containers=new Set(index.artifacts)
    const artifacts=[...finished].filter(d=>containers.has(d.parent))
    const group=(items,label,icon,command)=>items.length ? [
      {label,icon,command:{title:label,command,arguments:['finished']},description:String(items.length)},
      ...page(items.sort(bySize),item=>({
        label:clean(localName(item)),icon,description:size(item.bytes),
        children:()=>require('./evidence').describe(index.evidence,item).rows
      }))
    ] : []
    return [section('Finished plans','check-all',finished.size+' to check',()=>[
      note(index.evidence.ambiguous?'Ambiguous document path. Check case and rescan.':skipped?'Some documents were skipped. Scan again for a complete check.':
        finished.size?'All listed steps checked. Verify Git status and ownership before cleanup.':'No unchanged paths linked to fully checked plans.'),
      ...group(trees,'Check worktrees from finished plans…','git-branch','agentCustodian.cleanWorktrees'),
      ...group(artifacts,'Check artifacts from finished plans…','archive','agentCustodian.cleanArtifacts')
    ])]
  }
  function generatedReview() {
    const items=require('./evidence').leftovers(index).sort(bySize)
    if (!items.length) return []
    const total=items.reduce((sum,item)=>sum+item.bytes,0)
    const label='Check generated artifacts with Git…'
    return [section('Likely generated leftovers','history',items.length+(items.length===1?' item':' items')+' · '+size(total),()=>[
      note('Only recognizable output files, unchanged for at least '+index.options.staleDays+' days. Verify before recycling.'),
      ...(!index.evidence ? [action('Check Superpowers plans and specs…','book','agentCustodian.checkSuperpowers')] : []),
      {label,icon:'archive',command:{title:label,command:'agentCustodian.cleanArtifacts',arguments:['leftovers']}},
      ...page(items,item=>({label:clean(localName(item)),icon:item.children?'folder':'file',dir:item.children?item:item.parent,
        description:size(item.bytes)+' · '+Math.floor((index.scannedAt-item.newest)/86400000)+'d ago',
        tooltip:item.generatedFiles+' output file(s) matching logs, test reports, numbered screenshots or build outputs. Git status pending.'}))
    ])]
  }
  function activityRows() {
    const rows=index.observations||[]
    return [
      action(index.tracking?'Finish or stop task tracking…':'Manage task tracking…','pulse','agentCustodian.taskActivity'),
      ...(rows.length?[section('Task activity','history',rows.length+' observed',()=>[
        note('Events show timing only. Ownership unverified. Sizes are already included in the report.'),
        ...page(rows,item=>({label:clean(localName(item)),description:(item.activity.hold?'Keep':'Finished')+' · '+item.activity.label+' · '+size(item.bytes),
          tooltip:'First observed '+new Date(item.activity.at).toLocaleString()+' · '+(item.activity.hold?'Overlapping, changed, pre-existing or incomplete.':'Review in Cleanup. Git checks still required.'),
          dir:item.children?item:item.parent}))
      ])]:[])
    ]
  }
  const agents = section('Agents & Worktrees','hubot','',()=>[
    ...activityRows(),
    action('Check Superpowers plans and specs…','book','agentCustodian.checkSuperpowers'),
    ...(index.evidence ? [note(index.evidence.readCount+' documents checked · '+index.evidence.skipped+' skipped · review only')] : []),
    ...finishedPlans(),
    action('Scan Agent Storage…','search','agentCustodian.scanAgent'),
    section('Repository review','repo','',()=>require('./dist/repositories').repositoryRows(index)),
    ...(index.agentRoots.length ? page([...index.agentRoots].sort(bySize),d=>({
      ...entry(d,d.agent+' · '+(localName(d)||d.name))
    })) : [note('No known agent folders detected')]),
    section('Session storage','history',String(index.sessions.length),()=>
      index.sessions.length ? page([...index.sessions].sort(bySize), d=>entry(d,localName(d) || d.name)) : [note('No session folders detected')]),
    section('Possible worktrees','git-branch',String(index.worktrees.length),()=>
      index.worktrees.length ? dated(index.worktrees) : [note('No matching folder conventions')]),
    section('Checkpoint folders','history',String(index.checkpoints.length),()=>
      index.checkpoints.length ? folders(index.checkpoints,false,true) : [note('No known checkpoint folders')]),
    {label:'Possible database sidecars',description:size(index.sidecarBytes),tooltip:'Included in totals. File names ending in -wal, -shm or -journal.'},
    note('Session history is protected. Check linked worktrees under Cleanup.')
  ])
  const tips = ['Verify a lockfile and reinstall procedure. Keep custom packages.',
    'Check for release artifacts and hand-built exports before rebuilding.',
    'Check the owning tool and close active sessions before clearing caches.']
  const cleanup = section('Cleanup','checklist',size(preview.bytes)+' to review',()=>[
    {label:supported ? 'Preview first · Cleanup requires confirmation' : 'Read-only · no cleanup authorized',icon:'shield',
      tooltip:'Logical sizes only. Git status, active processes, holds and recovery are unverified.'},
    ...finishedPlans(),
    ...generatedReview(),
    action('Check and remove merged worktrees…','git-branch','agentCustodian.cleanWorktrees'),
    action('Check and recycle local artifacts…','archive','agentCustodian.cleanArtifacts'),
    ...(index.omittedArtifactFiles ? [note(index.omittedArtifactFiles+' files beyond the 1,000 direct artifact file limit')] : []),
    action('Select items for preview…','checklist','agentCustodian.previewPlan'),
    note('Ordinary previews do not check Git or running processes.'),
    section('Archives and backups','archive',size(index.archiveBytes)+' in files',()=>[
      note('Review only · may contain unique data'),
      {label:'Archive and backup files',description:index.archiveCount.toLocaleString()},
      ...folders(index.backupFolders,false,true)
    ]),
    note('Review threshold · '+index.options.staleDays+' days unchanged'),
    ...labels.slice(0,3).map((label,i)=>{
      const list = preview.candidates.filter(d=>d.group===i).sort(bySize)
      return section(label,['package','tools','database'][i],size(list.reduce((n,d)=>n+d.bytes,0)),()=>[
        {label:'Review guidance',description:tips[i],tooltip:tips[i]},
        ...page(list,d=>({
          ...entry(d,localName(d)),
          tooltip:clean(localName(d))+'\n'+size(d.bytes)+' · Last change '+new Date(d.newest).toLocaleDateString()+'\n'+tips[i]
        }))
      ])
    }),
    section('Excluded from review','lock',String(preview.excluded.length),()=>
      preview.excluded.length ? page(preview.excluded.sort((a,b)=>bySize(a.dir,b.dir)),({dir,reason})=>({
        ...entry(dir,localName(dir)),description:reason,tooltip:reason+' · '+size(dir.bytes)
      })) : [note('No excluded artifact folders')])
  ])
  const [current,previous] = samples
  const trends = section('Storage Trends','graph-line',previous ? delta(current.bytes-previous.bytes) : '',()=>[
    action('Open dashboard','graph','agentCustodian.dashboard'),
    ...(previous ? [
      note('Since '+date(previous.at)),
      ...(current.skipped || previous.skipped ? [note('Skipped entries may affect totals')] : []),
      ...changes(samples)
    ] : [note('Scan the same folder again to compare')]),
    ...samples.map(r=>({label:date(r.at),description:size(r.bytes),tooltip:r.skipped+' skipped'})),
    action('Clear workspace trends','clear-all','agentCustodian.clearTrends')
  ])
  const recovery = section('Recovery & History','history','',()=>[
    verifyAction(),
    action('Review active history file…','history','agentCustodian.importHistory'),
    note('Live recovery status unknown'),
    note('Quarantine and restore unavailable in this preview'),
    action('Show scan diagnostics','output','agentCustodian.showDiagnostics')
  ])
  const runs = section('Runs & Inventory','archive','',()=>[
    action('Import saved JSON report from active editor…','file','agentCustodian.showReport'),
    section('Generated runs','archive','',()=>require('./runs').runRows(index)),
    action('Review archive receipt…','file','agentCustodian.importReceipt'),
    action('Review offline inventory…','list-tree','agentCustodian.importInventory'),
    note('Multica task status unverified'),
    note('Archive and shared changes disabled')
  ])
  return [report,agents,cleanup,recovery,runs,trends]
}

function verifyAction() {
  return action('Verify recovery payload…','history','agentCustodian.verifyRecovery')
}

function createPanel(api,context,notify=()=>{}) {
  const trends = history(context.workspaceState)
  let view, totals, snapshot, samples, scans = []
  let selection, recycling=false, picker=0
  let checking=false
  async function checkSuperpowers() {
    if (!live() || checking || recycling) return
    if (!index || index.agent || !index.documents?.length)
      return api.window.showInformationMessage('Scan the project root with Scan Folder. Include docs/superpowers/plans or specs and the worktrees or local artifacts to compare. Only small local Markdown files qualify.')
    const original=index, batch=scans
    const current=()=>live() && index===original && scans===batch
    checking=true
    try {
      const answer=await api.window.showInformationMessage('Read Superpowers plans and specs for this scan?',
        {modal:true,detail:'Read up to '+index.documents.length+' Markdown files under docs/superpowers locally. Check paths and task boxes. No instructions will run. Results are advisory and stay in this scan.'},'Check Documents')
      if (answer!=='Check Documents' || !current()) return
      const result=await api.window.withProgress({location:api.ProgressLocation.Notification,
        title:'Checking Superpowers documents',cancellable:true},(progress,token)=>
          require('./evidence').analyze(original,()=>current() && !token.isCancellationRequested,
            count=>progress.report({message:count+' checked'})))
      if (!result || !current()) return
      original.evidence=result
      roots=sections()
      targets.clear()
      active=new WeakSet()
      notify()
    } finally { checking=false }
  }
  function tracking() {
    if (!activity.active()) return false
    void api.window.showWarningMessage('Finish task tracking and rescan before cleanup.')
    return true
  }
  async function gitCleanup(tree,scope) {
    if (tracking()) return
    if (!supported || recycling || checking || !live()) return
    if (!index) return api.window.showInformationMessage('Scan your main Git checkout first.')
    const original=index, batch=scans
    recycling=true
    try {
      await require('./gitCleanup').cleanup(api,index,tree,
        ()=>live() && original===index && batch===scans,()=>{
          if (batch===scans) { set([]); notify() }
        },undefined,scope)
    } finally { recycling=false }
  }
  async function recycleSelected() {
    if (tracking()) return
    if (!supported || recycling || checking || !live()) return
    if (selection?.count>10) return api.window.showWarningMessage('Choose up to ten folders for one '+trash+' review.')
    if (!selection?.count || !index) return api.window.showInformationMessage('Choose Cleanup → Select items for preview first.')
    const selected=selection, original=index, batch=scans
    const current=()=>live() && index===original && scans===batch && selection===selected
    recycling=true
    try {
      await recycle(api,original,selected,current,()=>{
        if (batch===scans) { set([]); notify() }
      })
    } finally { recycling=false }
  }
  async function selectItems() {
    if (!live() || !index) return api.window.showInformationMessage('Scan a local folder first.')
    const request = ++picker
    const original = index
    const plan = buildPlan(index,totals)
    const prior = new Set(selection?.selected.map(row=>row.id))
    const options = plan.groups.flatMap(group=>group.findings.filter(r=>r.selectable).map(r=>({
      id:r.id,label:'#'+r.id+' · '+r.path.replaceAll('$(', '＄('),
      description:size(r.bytes)+' · '+r.category,detail:r.reason,picked:prior.has(r.id)
    })))
    if (!options.length) return api.window.showInformationMessage('No measured folders qualify for review. Expand Excluded from review for details.')
    const chosen = await api.window.showQuickPick(options,{
      title:'Review only · no files will change',canPickMany:true,
      placeHolder:'Select folders to preview logical size. Clear all picks to reset.'
    })
    if (!chosen || request!==picker || original!==index || !live()) return
    selection = previewPlan(plan,chosen.map(o=>o.id))
    roots = sections()
    active = new WeakSet()
    targets.clear()
    notify()
  }
  async function switchFolder() {
    if (!live() || scans.length < 2) return
    const choices = scans.map((scan,i)=>({label:clean(scan.inventory.root.name),
      description:clean(scan.inventory.folder),i}))
    const batch = scans
    const choice = await api.window.showQuickPick(choices,{title:'View a measured folder'})
    if (!live() || batch!==scans || !choices.includes(choice)) return
    show(scans[choice.i])
    notify()
  }
  async function exportSummary() {
    if (!live() || !index) return api.window.showInformationMessage('Scan a local folder first.')
    const content = JSON.stringify({
      scope:'folder-summary-v1',at:new Date(samples[0].at).toISOString(),
      files:totals[0],folders:totals[1],skipped:totals[2],
      dependencies:totals[3],build:totals[4],caches:totals[5],other:totals[6],
      depth:index.options.depth,minimum:index.options.minimum,excluded_names:index.options.exclusions.length
    },null,2)
    const doc = await api.workspace.openTextDocument({language:'plaintext',content})
    if (live()) await api.window.showTextDocument(doc)
  }
  function openDashboard() {
    if (!live() || !index) return api.window.showInformationMessage('Scan a local folder to open the dashboard.')
    if (view) return view.reveal()
    view = api.window.createWebviewPanel('custodianOverview','Agent Custodian',api.ViewColumn.Active,
      {enableScripts:true,localResourceRoots:[],enableCommandUris:false})
    view.iconPath = api.Uri.joinPath(context.extensionUri,'icon.png')
    view.onDidDispose(()=>{ view = undefined })
    view.webview.html = dashboard(index,totals,samples)
  }
  async function clearTrends() {
    if (!live()) return
    if (await api.window.showWarningMessage('Clear all Agent Custodian trends in this workspace?',{modal:true},'Clear') !== 'Clear') return
    const saved = trends.clear()
    if (index) {
      for (const scan of scans) scan.samples = scan.samples.slice(0,1)
      samples = samples.slice(0,1)
      roots = sections()
      targets.clear()
      active = new WeakSet()
      if (view) view.webview.html = dashboard(index,totals,samples)
      notify()
    }
    try { await saved } catch { void api.window.showWarningMessage('Could not clear saved trends.') }
  }
  context.subscriptions.push(
    api.commands.registerCommand('agentCustodian.cleanWorktrees',scope=>gitCleanup(true,scope)),
    api.commands.registerCommand('agentCustodian.cleanArtifacts',scope=>gitCleanup(false,scope)),
    api.commands.registerCommand('agentCustodian.checkSuperpowers',checkSuperpowers),
    api.commands.registerCommand('agentCustodian.recycleSelected',recycleSelected),
    api.commands.registerCommand('agentCustodian.previewPlan', selectItems),
    api.commands.registerCommand('agentCustodian.switchFolder',switchFolder),
    api.commands.registerCommand('agentCustodian.exportSummary',exportSummary),
    api.commands.registerCommand('agentCustodian.dashboard',openDashboard),
    api.commands.registerCommand('agentCustodian.clearTrends',clearTrends)
  )
  let roots = [], index
  const targets = new Map()
  let active = new WeakSet()
  let next = 0
  const live = () => api.workspace.isTrusted && !api.env.remoteName && api.env.uiKind===api.UIKind.Desktop
  const activity=require('./activity').tracker(api,context,()=>index,()=>{
    if (!index) return
    index.tracking=activity.active()
    activity.attach(index)
    roots=sections()
    targets.clear()
    active=new WeakSet()
    notify()
  },()=>recycling || checking)
  async function reveal(id) {
    const dir = active.has(id) ? id.dir : targets.get(id)
    if (!dir || !live()) return
    const current = index
    try {
      let target = current.folder
      const chain = []
      for (let d=dir; d; d=d.parent) chain.push(d)
      for (const d of chain.reverse()) {
        if (d.parent) target = path.join(target,d.name)
        const stat = await fs.lstat(target,{bigint:true})
        if (!stat.isDirectory() || stat.isSymbolicLink() || stat.dev!==d.dev || stat.ino!==d.ino ||
            path.relative(target,await fs.realpath(target))!=='') throw new Error('Changed')
      }
      if (index!==current || !live()) return
      const uri = api.Uri.file(target)
      await api.commands.executeCommand(api.workspace.getWorkspaceFolder(uri) ? 'revealInExplorer' : 'revealFileInOS',uri)
    } catch {
      if (index===current) void api.window.showWarningMessage('Cannot reveal this folder. Scan again to refresh the report.')
    }
  }
  context.subscriptions.push(api.commands.registerCommand('agentCustodian.revealFolder',reveal))
  function sections() {
    const result = reportTree(index,totals,snapshot,samples)
    if (selection?.count) {
      const cleanup = result.find(row=>row.label==='Cleanup')
      const children = cleanup.children
      const picked = selection
      cleanup.expanded = true
      cleanup.children = ()=>[
        {...section('Selected for review','checklist',picked.count+' · '+size(picked.bytes),()=>[
          ...(supported ? [action('Move selected folders to '+trash+'…','trash','agentCustodian.recycleSelected')] : []),
          note('Automatic cleanup and purge blocked'),
          ...page(picked.selected,r=>({
            label:'#'+r.id+' · '+r.path,description:size(r.bytes),tooltip:r.reason,
            children:()=>require('./approval').approvalRows({
              selected:[r],count:1,eligible:false,bytes:r.bytes
            })
          }))
        ]),expanded:true},
        ...children()
      ]
    }
    if (scans.length>1) {
      const children = result[0].children
      result[0].children = ()=>[
        action('Switch folder ('+scans.length+')…','folder-opened','agentCustodian.switchFolder'),
        ...children()
      ]
    }
    return result
  }
  function show(scan) {
    targets.clear()
    active = new WeakSet()
    view?.dispose()
    picker++
    selection = undefined
    index = scan?.inventory
    if (index) {index.tracking=activity.active();activity.attach(index)}
    totals = scan?.values
    snapshot = scan?.rows[0]
    samples = scan?.samples
    roots = index ? sections() : []
  }
  let priorSummary
  function summary() {
    const first = scans[0]
    return first ? {
      measuredAt:first.inventory.scannedAt,
      rows:first.rows.slice(1,-1)
    } : priorSummary
  }
  function set(rows, inventory, values, results, previous) {
    priorSummary = previous
    scans = inventory ? results || [{inventory,values,rows}] : []
    for (const scan of scans) {
      const result = trends.record(scan.inventory,scan.values)
      scan.samples = result.samples
      Promise.resolve(result.persisted).catch(()=>api.window.showWarningMessage('Could not save trends for this workspace.'))
    }
    show(scans[0])
    if (!inventory && rows.length) roots = [
      {label:'Report',icon:'custodian',expanded:true,children:()=>rows.map(note)},
      ...(previous?.measuredAt ? [section('Previous complete measurement','history',
        new Date(previous.measuredAt).toLocaleString(),()=>previous.rows.map(note))] : []),
      action('Scan Folder…','folder-opened','agentCustodian.refreshFolder')
    ]
  }
  function showReview(summary, previous = priorSummary) {
    priorSummary = previous
    scans = []
    show()
    const command = (label,icon,id,...args) => {
      const row = action(label,icon,'agentCustodian.'+id)
      row.command.arguments = args
      return row
    }
    const pause = command('Pause scan','debug-pause','pauseScan',summary.id)
    if (summary.status === 'running') {
      roots = [{label:'Measuring folders',icon:'custodian',expanded:true,children:()=>[pause]}]
      return
    }
    const status = {
      paused:'Paused review',partial:'Partial review',complete:'Complete review',
      resumed:'Resumed review',stale:'Stale review'
    }
    const reason = {
      metadata:'Folder changed during measurement. Wait for writes to settle and retry.',
      missing:'Path disappeared. Check that it exists before retrying.',
      denied:'Access denied. Check read permissions before retrying.',
      idle:'No progress for 30 seconds. Choose a smaller local folder.',
      too_large:'Scan reached a size limit. Choose smaller folders.',
      overflow:'Size exceeds the supported range. Choose smaller folders.',
      unsupported:'Unsupported local folder. Choose a project folder.',
      identity_unavailable:'Folder identity unavailable. Choose a stable local folder.',
      identity_changed:'Folder identity changed. Start a fresh scan.',
      redirected:'Folder redirected. Choose a stable local folder outside links.',
      resource:'Scan hit a memory or open-file limit. Close other work or choose smaller folders.'
    }
    const retryIds = [...new Set(summary.gaps.map(gap=>gap.unitId).filter(Boolean))]
    const units = summary.units.filter(unit=>unit.values)
    const actions = []
    if (summary.limited) {
      actions.push(action('Choose smaller folders…','folder-opened','agentCustodian.refreshFolder'))
    } else {
      if (['paused','partial','stale'].includes(summary.status)) actions.push(command('Resume scan','play','resumeScan',summary.id))
      if (retryIds.length) actions.push(command('Retry skipped projects','refresh','retrySkipped',summary.id,retryIds))
    }
    actions.push(action('Show diagnostics','output','agentCustodian.showDiagnostics'),
      action('Start fresh scan…','folder-opened','agentCustodian.refreshFolder'))
    roots = [{
      label:status[summary.status] || 'Folder review',icon:'custodian',expanded:true,children:()=>[
        note('Review only · A fresh complete scan is required for cleanup and trends'),
        ...require('./dashboard').reviewTotals(summary).map(note),
        ...(summary.limited ? [note(summary.unitOverflow
          ? 'Measurement retention limit reached. Choose smaller folders.'
          : 'Scan reached the 1,000,000 entry limit. Choose smaller folders.')] : []),
        ...actions,
        ...(summary.gaps.length ? [section('Known gaps','warning',String(summary.gaps.length),()=>page(summary.gaps,gap=>{
          const label = 'Folder '+gap.root+' · '+clean(gap.path)+' · '+(reason[gap.reason] || 'Unable to measure. Check the folder and retry.')
          return gap.unitId && !summary.limited
            ? command(label,'warning','retrySkipped',summary.id,[gap.unitId]) : note(label)
        }))] : []),
        ...(units.length ? [section('Measurements','list-tree','',()=>page(units,unit=>({
          label:'Folder '+unit.root+' · '+(unit.path==='.' ? 'Direct files' : clean(unit.path)),
          description:size(unit.values.slice(3).reduce((a,b)=>a+b,0)),
          tooltip:'Measured '+date(unit.measuredAt)+' · '+(unit.incomplete ? 'incomplete · ' : '')+'Earlier observations may have changed.'
        })))] : []),
        ...(summary.gapOverflow ? [note(summary.gapOverflow.toLocaleString()+' additional gaps')] : [])
      ]
    }, ...(previous?.measuredAt ? [section('Previous complete measurement','history',
      date(previous.measuredAt),()=>previous.rows.map(note))] : [])]
  }
  function item(row) {
    const state = api.TreeItemCollapsibleState
    const result = new api.TreeItem(row.label, row.children ? (row.expanded ? state.Expanded : state.Collapsed) : state.None)
    result.description = row.description
    result.tooltip = row.tooltip
    if (row.description === "Blocked" && row.tooltip) {
      result.accessibilityInformation = {label:[row.label,row.description,row.tooltip].join(". ")}
    }
    if (row.icon === 'custodian') result.iconPath = api.Uri.joinPath(context.extensionUri,'icon.png')
    else if (row.icon) result.iconPath = new api.ThemeIcon(row.icon)
    if (row.command) result.command = row.command
    if (row.dir) {
      active.add(row)
      result.contextValue = 'custodianFolder'
      if (!row.children) {
        if (!row.id) { row.id = ++next; targets.set(row.id,row.dir) }
        result.command = {command:'agentCustodian.revealFolder',title:'Reveal Folder',arguments:[row.id]}
      }
    }
    return result
  }
  function children(row) {
    if (!row) return roots
    if (!row.children) return []
    return row.cached ??= row.children()
  }
  function importRows(label,rows) {
    roots = [{label,icon:'custodian',expanded:true,children:()=>[
      note('Imported · read-only · status unverified'), ...rows
    ]},action('Scan Folder…','folder-opened','agentCustodian.refreshFolder')]
  }
  function verification(rows) {
    roots = [{label:'Recovery & History',icon:'custodian',expanded:true,children:()=>[
      ...rows, verifyAction()
    ]}]
  }
  return {set,showReview,summary,item,children,importRows,verification,hasScan:()=>!!index}
}

module.exports = {createPanel, reportTree, review, advisoryRows}
