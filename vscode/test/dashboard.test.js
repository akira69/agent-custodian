'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const {dashboard} = require('../dashboard')

const hostile = '</td></tr></table><script>alert(1)</script>&'
const html = dashboard({root:{bytes:1036,children:[]},types:[],
  allLargest:[{name:hostile,bytes:2}]},[1,0,0,10,2,1024,0],[{at:0,bytes:1036,skipped:0}])

test('the read-only header includes the packaged Custodian icon offline',()=>{
  const icon = require('node:fs').readFileSync(require.resolve('../icon.png'),'base64')
  assert.ok(html.includes('data:image/png;base64,'+icon))
  assert.ok(html.includes('img-src data:;'))
})

test('sortable headers start neutral and synthetic labels stay inert',()=>{
  assert.doesNotMatch(html, /<th\b[^>]*aria-sort/)
  assert.equal(html.match(/<button>/g).length,8)
  assert.ok(!html.includes(hostile))
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;&amp;'))
  const nonce = html.match(/script-src 'nonce-(\w+)'/)[1]
  assert.ok(html.includes("default-src 'none'"))
  assert.ok(html.includes('<script nonce="'+nonce+'">'))
  assert.equal(html.match(/<script\b/g).length,1)
})

// Exercise the shipped inline handler with a small DOM double. No keyboard emulation.
function fixture() {
  const buttons = []
  function table() {
    const body = {
      rows:[['b',2],['a',1024],['c',10]].map(([textContent,n])=>({
        cells:[{textContent},{},{dataset:{n:String(n)}}]
      })),
      append(...rows){this.rows=rows}
    }
    const headers = [0,1,2].map(cellIndex=>{
      const attrs = new Map()
      return {cellIndex,getAttribute:key=>attrs.get(key) ?? null,
        setAttribute:(key,value)=>attrs.set(key,value),removeAttribute:key=>attrs.delete(key)}
    })
    const table = {tBodies:[body],querySelector:()=>headers.find(h=>h.getAttribute('aria-sort'))}
    for(const i of [0,2]) {
      const icon = {textContent:'↕'}
      headers[i].querySelector=()=>icon
      const button = {parentElement:headers[i],closest:()=>table,dataset:{},querySelector:()=>icon}
      headers[i].firstElementChild=button
      buttons.push(button)
    }
    return {
      name:headers[0].firstElementChild,size:headers[2].firstElementChild,
      check(order,name=null,size=null) {
        assert.equal(body.rows.map(r=>r.cells[0].textContent).join(''),order)
        assert.deepEqual(headers.map(h=>h.getAttribute('aria-sort')),[name,null,size])
        const arrow = direction=>direction==='ascending'?'↑':direction==='descending'?'↓':'↕'
        assert.equal(this.name.querySelector('span').textContent,arrow(name))
        assert.equal(this.size.querySelector('span').textContent,arrow(size))
      }
    }
  }
  const first=table(), second=table()
  vm.runInNewContext(html.match(/<script nonce="\w+">([\s\S]*?)<\/script>/)[1],
    {document:{querySelectorAll:()=>buttons}})
  return [first,second]
}

test('Name and numeric Size toggle, clearing the previous column on switch',()=>{
  const [t]=fixture()
  t.name.onclick()
  t.check('abc','ascending')
  t.name.onclick()
  t.check('cba','descending')
  t.size.onclick()
  t.check('bca',null,'ascending')
  t.size.onclick()
  t.check('acb',null,'descending')
  t.name.onclick()
  t.check('abc','ascending')
})

test('activating another table leaves the first table sorted',()=>{
  const [first,second]=fixture()
  first.size.onclick()
  second.check('bac')
  second.name.onclick()
  first.check('bca',null,'ascending')
  second.check('abc','ascending')
})

const sample = {at:0,bytes:10,skipped:0,groups:[0,0,0,10],agents:{}}
const full = dashboard({root:{bytes:10,other:10,children:[{name:'a',bytes:10}]},
  kinds:[['Unclassified',{bytes:10}]],ages:new Map([['Under 30 days',{bytes:10}]]),
  types:[['.txt',10]],allLargest:[{name:'" <x> &',bytes:10}]},
  [1,1,0,0,0,0,10],[sample,{...sample,bytes:20}])

test('each table references its own heading and each meter its row and share header',()=>{
  const ids = [...full.matchAll(/ id="([^"]+)"/g)].map(m=>m[1])
  assert.equal(new Set(ids).size,ids.length)
  const tables = [...full.matchAll(/<table aria-labelledby="([^"]+)">([\s\S]*?)<\/table>/g)]
  assert.equal(tables.length,7)
  assert.equal(new Set(tables.map(m=>m[1])).size,7)
  for(const [,id,body] of tables) {
    assert.ok(full.includes('<h2 id="'+id+'">'))
    const share = body.match(/<th id="([^"]+)">Share/)[1]
    for(const [,row] of body.matchAll(/<tr>(<td.*?)<\/tr>/g)) {
      const label = row.match(/<td id="([^"]+)">/)[1]
      assert.ok(row.includes('aria-labelledby="'+label+' '+share+'"'))
    }
  }
  assert.ok(full.includes('" &lt;x&gt; &amp;'))
  assert.equal(full.match(/<meter /g).length,11)
})

test('Trends distinguishes equal timestamps and compares against the largest sample without controls',()=>{
  const trends = full.split('Storage Trends</h2>')[1].split('</table>')[0]
  assert.match(trends,/<thead><tr><th>Sample<\/th><th [^>]+>Share of peak<\/th><th>Size<\/th>/)
  assert.match(trends,/Sample 1 · .*?value="10" max="20"/)
  assert.match(trends,/Sample 2 · .*?value="20" max="20"/)
  assert.doesNotMatch(trends,/button|aria-sort|tabindex/)
  assert.equal(full.match(/<button>/g).length,12)
})

test('keyboard focus uses the host border with a visible fallback',()=>{
  assert.ok(full.includes('button:focus-visible{outline:1px solid var(--vscode-focusBorder, currentColor)}'))
})

test('forged measurements cannot introduce markup or bypass the shared shell',()=>{
  const value = '"><img src="bad">{{nonce}}'
  const page = dashboard({root:{bytes:value,children:[]},types:[],
    allLargest:[{name:'{{script}}',bytes:value}]},[value,0,0,0,0,0,0],[{at:0,bytes:value,skipped:0}])
  assert.ok(!page.includes('<img'))
  assert.ok(page.includes('{{script}}'))
  assert.equal(page.match(/<script\b/g).length,1)
})
