'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const os=require('node:os')
const {execFileSync}=require('node:child_process')
const {Inventory}=require('../dist/inventory')
const {scan}=require('../dist/scanner')
const {model,html}=require('../summary')
const day=86400000

function fixture(t) {
  const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'summary-')))
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}))
  const tree=path.join(root,'worktrees','redesign')
  fs.mkdirSync(path.join(tree,'node_modules'),{recursive:true})
  for(const [name,days] of [['main.ts',100],['node_modules/app.js',1],['.git',0]]) {
    const file=path.join(tree,name)
    fs.writeFileSync(file,'abc')
    const time=new Date(Date.now()-days*day-60000)
    fs.utimesSync(file,time,time)
  }
  return {root,tree}
}

async function measure(root) {
  const index=new Inventory(root)
  const totals=await scan(root,async()=>true,new AbortController().signal,30000,undefined,index)
  return model(index,totals)
}

test('CLI and editor data match, including rebuild and separate directory metadata',async t=>{
  const {root}=fixture(t)
  const data=await measure(root)
  const [row]=data.rows
  assert.equal(Math.floor((data.at-row.source)/day),100)
  assert.equal(Math.floor((data.at-row.any)/day),1)
  assert.ok(row.directory>row.any)
  assert.equal(row.git,1)
  assert.equal(row.bytes,6)
  const page=execFileSync(process.execPath,[path.join(__dirname,'../summary-cli.js'),root],{encoding:'utf8'})
  const cli=JSON.parse(page.match(/id="snapshot">(.+?)<\/script>/s)[1])
  assert.equal(html({...data,at:cli.at}),page)
  const logo=page.match(/<header><img src="data:image\/png;base64,([^"]+)"/)
  assert.ok(logo)
  assert.deepEqual(Buffer.from(logo[1],'base64'),fs.readFileSync(path.join(__dirname,'../icon.png')))
  assert.ok(page.includes('img-src data:;'))
})

test('unclassified content prevents a source inference only',async t=>{
  const {root,tree}=fixture(t)
  fs.writeFileSync(path.join(tree,'unknown.zzz'),'x')
  const [row]=(await measure(root)).rows
  assert.equal(row.source,null)
  assert.ok(row.any)
  assert.equal(row.bytes,7)
})

test('denied entry keeps observations and invalidates maxima and totals',async t=>{
  const {root,tree}=fixture(t)
  const deny=path.join(tree,'private')
  fs.mkdirSync(deny)
  const open=fs.promises.opendir
  t.mock.method(fs.promises,'opendir',async (p,...args)=>{
    if(p===deny) throw Object.assign(Error(),{code:'EACCES'})
    return open(p,...args)
  })
  const data=await measure(root)
  const [row]=data.rows
  assert.equal(row.gaps,1)
  assert.deepEqual([row.any,row.source,row.bytes,data.bytes],[null,null,null,null])
  assert.equal(row.details.length,2)
  assert.ok(row.observedSource<row.observedAny)
})

test('late source survives the sample limit across 463694 synthetic observations',()=>{
  const index=new Inventory('worktrees')
  const stat={mtimeMs:1n,dev:1n,ino:1n,nlink:1n}
  const root=index.enter('worktrees',stat,3)
  const dir=index.enter('worktrees/redesign',stat,3,root)
  for(let n=1;n<=463694;n++) {
    stat.mtimeMs=BigInt(n)
    index.file(dir,n===1?'</script><img src=x>.ts':'code.ts',1,stat)
  }
  index.finish(dir)
  const data=model(index,[463694,1,0,0,0,0,463694])
  assert.equal(data.rows[0].source,463694)
  assert.equal(data.rows[0].details.length,32)
  assert.equal(data.rows[0].files,463694)
  const page=html(data)
  const icon=fs.readFileSync(path.join(__dirname,'../icon.png'),'base64')
  const expected=`<img src="data:image/png;base64,${icon}" alt="" width="64" height="64">`
  assert.ok(page.includes(expected))
  assert.doesNotMatch(page.replace(expected,''),/<img|https?:\/\//)
  assert.ok(page.length-icon.length<24000)
})

// Minimal DOM double exercises the emitted script without an installed browser.
test('sort controls keep unknowns last, stable ties, aria state and combined filters',()=>{
  const at=200*day
  const rows=['z','a','b','c'].map((id,i)=>({
    id,name:i<2?'same':id,source:[1,1,160*day,null][i],any:[5,5,2,null][i],bytes:[1,1,2,null][i],details:[]
  }))
  const page=html({at,folder:'test',rows,sections:[]})
  const script=page.match(/<script>(.*)<\/script>/s)[1]
  assert.ok(page.includes('sha256-'+require('node:crypto').createHash('sha256').update(script).digest('base64')))
  class Element {
    children=[]
    value=''
    append(node){ this.children.push(node); this.firstChild=this.children[0] }
    setAttribute(k,v){ this[k]=v }
    removeAttribute(k){ delete this[k] }
    insertRow(){ const row=new Element(); this.append(row); return row }
    insertCell(){ return this.insertRow() }
    replaceChildren(){ this.children=[] }
  }
  const elements={}
  const get=id=>elements[id]??=new Element()
  get('snapshot').textContent=page.match(/id="snapshot">(.+?)<\/script>/s)[1]
  require('node:vm').runInNewContext(script,{document:{getElementById:get,createElement:()=>new Element()}})
  const names=()=>get('trees').children.map(row=>row.firstChild.firstChild.textContent)
  const headers=get('columns').children
  function checkTies() {
    assert.deepEqual(get('trees').children.map(r=>r.firstChild.firstChild.title).filter(id=>id==='a'||id==='z'),['a','z'])
  }
  assert.deepEqual(names(),['same','same','b','c'])
  for(const i of [1,2,3,0]) {
    if(i!==1) headers[i].firstChild.onclick()
    checkTies()
    assert.equal(headers[i]['aria-sort'],'ascending')
    assert.deepEqual(names(),[['b','c','same','same'],['same','same','b','c'],['b','same','same','c'],['same','same','b','c']][i])
    headers[i].firstChild.onclick()
    checkTies()
    assert.equal(headers[i]['aria-sort'],'descending')
    assert.deepEqual(names(),[['same','same','c','b'],['b','same','same','c'],['same','same','b','c'],['b','same','same','c']][i])
  }
  get('age').value='90'
  get('query').value='SAM'
  get('query').oninput()
  assert.deepEqual(names(),['same','same'])
  get('query').value=''
  get('age').value='unknown'
  get('age').onchange()
  assert.deepEqual(names(),['c'])
})
