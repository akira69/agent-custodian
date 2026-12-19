'use strict'
const {Inventory} = require('./dist/inventory')
const {scan} = require('./dist/scanner')
const {model,html} = require('./summary')

async function main() {
  const folder=process.argv[2]
  if (process.argv.length!==3 || !folder) throw new Error()
  const inventory=new Inventory(folder)
  const totals=await scan(folder,async()=>true,new AbortController().signal,undefined,undefined,inventory)
  process.stdout.write(html(model(inventory,totals)))
}

main().catch(()=>{
  console.error('Cannot scan. Use node summary-cli.js ABSOLUTE_LOCAL_FOLDER and a stable, readable directory.')
  process.exitCode=1
})
