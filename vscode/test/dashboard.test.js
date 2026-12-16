'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const {dashboard} = require('../dashboard')

const hostile = '</td></tr></table><script>alert(1)</script>&'
const html = dashboard({root:{bytes:1036,children:[]},types:[],
  allLargest:[{name:hostile,bytes:2}]},[1,0,0,10,2,1024,0],[{at:0,bytes:1036,skipped:0}])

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
