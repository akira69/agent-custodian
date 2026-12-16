'use strict'

const fs = require('node:fs/promises')
const { constants } = require('node:fs')
const { createHash } = require('node:crypto')
const path = require('node:path')

const hex = (value, length) => typeof value === 'string' && value.length === length && /^[a-f0-9]+$/.test(value)
const id = value => hex(value, 32)
const digest = value => createHash('sha256').update(value).digest('hex')
const object = value => value !== null && typeof value === 'object'
const single = value => object(value) && Object.keys(value).length === 1 && Object.hasOwn(value, '.')

function check(ok) {
  if (!ok) throw new Error('Unverified recovery')
}

// Only the object, string, integer and boolean subset emitted for file records.
// JSON.parse alone loses both duplicate keys and precision in mtime_ns on Node 20.
function parseManifest(bytes) {
  const text = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true}).decode(bytes)
  const token = /[ \t\r\n]*("(?:[^"\\\x00-\x1f]|\\.)*"|-?(?:0|[1-9]\d{0,18})|true|false|[{}:,])/y
  function next() {
    const match = token.exec(text)
    check(match)
    return match[1]
  }
  function read(depth) {
    const value = next()
    if (value !== '{') return /^-?\d/.test(value) ? BigInt(value) : JSON.parse(value)
    check(depth <= 2)
    const result = Object.create(null)
    let key = next()
    if (key === '}') return result
    for (;;) {
      check(key.startsWith('"') && next() === ':')
      const name = JSON.parse(key)
      check(!Object.hasOwn(result, name))
      result[name] = read(depth + 1)
      const end = next()
      if (end === '}') return result
      check(end === ',')
      key = next()
    }
  }
  const record = read(0)
  check(!/[^ \t\r\n]/.test(text.slice(token.lastIndex)))
  return record
}

// Match recovery.py _key (json.dumps with sort_keys and ensure_ascii).
function canonical(value) {
  if (typeof value === 'bigint') return String(value)
  if (object(value)) {
    return '{' + Object.keys(value).sort().map(k => canonical(k) + ': ' + canonical(value[k])).join(', ') + '}'
  }
  return JSON.stringify(value).replace(/[\x7f-\uffff]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))
}

function parts(folder) {
  check(typeof folder === 'string' && Buffer.byteLength(folder) <= 4095 &&
    Buffer.from(folder).toString() === folder && path.isAbsolute(folder))
  const root = path.parse(folder).root
  if (process.platform === 'win32') {
    check(/^[a-z]:\\$/i.test(root) && root.slice(0, 2).toUpperCase() === process.env.SystemDrive?.toUpperCase())
  }
  const names = folder.slice(root.length).split(path.sep)
  check(names.length <= 100 && names.every(name => name && !/[\\/:*?"<>|\p{Cc}\p{Cf}\uFFFD]|[ .]$/u.test(name) &&
    !/^(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)/i.test(name) &&
    name.toLowerCase() !== '.git'))
  return {root, names}
}

function timestamp(value) {
  check(typeof value === 'string' && /^\d{4}-\d\d-\d\dT[0-2]\d:\d\d:\d\d(?:\.\d{6})?\+00:00$/.test(value))
  const time = Date.parse(value)
  check(new Date(time).toISOString().slice(0, 19) === value.slice(0, 19))
  return time
}

function inspect(record, key, payload) {
  const {nonce, host_id, path:original, files, permissions, plan_id, kind, at, retention_days, expires} = record
  check(record.product === 'agent-custodian' && record.schema === 1n && record.id === key &&
    id(nonce) && id(host_id) && hex(plan_id, 24) &&
    ['archive','backup','artifacts','build-output'].includes(kind) &&
    ['quarantined','restored','verified','needs-review'].includes(record.state))
  const immutable = {nonce, host_id, path:original, files, permissions, plan_id, kind, at}
  const allowed = new Set([...Object.keys(immutable), 'product','schema','id','state','project','agent',
    'hold','hold_changed','expires','retention_days','destination'])
  check(Object.keys(record).every(k => allowed.has(k)))
  for (const field of ['project','agent']) {
    if (field in record) check(typeof record[field] === 'string' && record[field].length <= 4095)
  }
  // Validate spelling only. Neither path participates in filesystem operations.
  parts(original)
  if ('destination' in record) parts(record.destination)
  check(typeof record.hold === 'boolean')
  if ('hold_changed' in record) timestamp(record.hold_changed)
  const days = retention_days ?? 30n
  check(typeof days === 'bigint' && days > 0n && timestamp(expires) - timestamp(at) === Number(days) * 86400000 &&
    expires.slice(19) === at.slice(19))
  if (retention_days !== undefined) Object.assign(immutable, {retention_days, expires})
  check(single(files) && object(permissions) && (process.platform === 'win32'
    ? single(permissions) && hex(permissions['.'], 64) : !Object.keys(permissions).length))
  const file = files['.']
  check(object(file) && Object.keys(file).length === 4 && hex(file.sha256, 64) &&
    file.mode === payload.mode && file.mtime_ns === payload.mtimeNs && file.size === payload.size)
  check(digest(canonical(immutable)).slice(0, 32) === key)
  return file.sha256
}

const options = {bigint:true}
// Allow common local Linux filesystems when /home or /tmp is a separate volume.
// Reject other device transitions, including shares mounted below the selection.
const localTypes = new Set([0xef53, 0x58465342, 0x9123683e, 0x2fc12fc1, 0x01021994, 0x794c7630])

async function checkVolume(current, parent, stat) {
  if (parent.dev === stat.dev) return
  if (process.platform === 'darwin') {
    // macOS presents these top-level directories on the writable data volume.
    check(current === '/Users' || current === '/private')
    return
  }
  check(process.platform === 'linux' && localTypes.has((await fs.statfs(current)).type >>> 0))
}

function unchanged(before, after) {
  check(['dev','ino','mode','nlink','size','ctimeNs','mtimeNs'].every(k => before[k] === after[k]))
}

async function openFile(name, directory) {
  const before = await fs.lstat(name, options)
  check(before.isFile() && before.ino && before.nlink === 1n && before.dev === directory.dev &&
    !(before.mode & 0o7000n))
  const handle = await fs.open(name, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  async function verify() {
    unchanged(before, await handle.stat(options))
    unchanged(before, await fs.lstat(name, options))
  }
  try {
    await verify()
    return {handle, before, verify}
  } catch (error) {
    await handle.close()
    throw error
  }
}

async function consume(file, buffer, update, signal) {
  let remaining = file.before.size
  while (remaining > 0n) {
    check(!signal?.aborted)
    const {bytesRead} = await file.handle.read(buffer, 0, Math.min(buffer.length, Number(remaining)))
    check(bytesRead > 0)
    update(buffer.subarray(0, bytesRead))
    remaining -= BigInt(bytesRead)
  }
  check(!(await file.handle.read(buffer, 0, 1)).bytesRead)
  await file.verify()
}

// Caller supplies an explicitly selected, trusted local folder. Like scanner.ts,
// identity checks detect changes but cannot make path-based opens atomic.
async function verifyRecovery(folder, signal) {
  try {
    const {root, names} = parts(folder)
    const key = names.at(-1)
    check(id(key) && !signal?.aborted)
    if (process.platform === 'darwin') check(!/^(volumes|network|net|home)$/i.test(names[0]))
    const base = await fs.lstat(root, options)
    const chain = []
    async function validate() {
      let current = root
      for (const [i, name] of names.entries()) {
        check(!signal?.aborted)
        current = path.join(current, name)
        const stat = await fs.lstat(current, options)
        check(stat.isDirectory() && stat.ino)
        if (chain[i]) {
          check(chain[i].dev === stat.dev && chain[i].ino === stat.ino)
          if (current === folder) unchanged(chain[i], stat)
        } else {
          await checkVolume(current, chain.at(-1) ?? base, stat)
          chain.push(stat)
        }
      }
      check(path.relative(folder, await fs.realpath(folder)) === '')
    }
    await validate()
    const entries = await fs.opendir(folder, {bufferSize:3})
    const expected = new Set(['manifest.json','payload'])
    for await (const entry of entries) check(expected.delete(entry.name))
    check(!expected.size)
    await validate()
    const directory = chain.at(-1)
    let result
    const manifest = await openFile(path.join(folder, 'manifest.json'), directory)
    try {
      check(manifest.before.size > 0n && manifest.before.size <= 65536n)
      const chunks = []
      await consume(manifest, Buffer.alloc(65536), chunk => chunks.push(Buffer.from(chunk)), signal)
      const record = parseManifest(Buffer.concat(chunks))
      await validate()
      const payload = await openFile(path.join(folder, 'payload'), directory)
      try {
        const expectedHash = inspect(record, key, payload.before)
        const hash = createHash('sha256')
        await consume(payload, Buffer.alloc(256 * 1024), chunk => hash.update(chunk), signal)
        check(hash.digest('hex') === expectedHash)
        await validate()
        await manifest.verify()
        await payload.verify()
        check(!signal?.aborted)
        result = [{label:'Payload SHA-256 matches · restore blocked', icon:'history',
          description:record.kind + ' · ' + record.state + ' · ' + payload.before.size + ' bytes',
          tooltip:'Local file content only. Host, permissions and restore conflicts unverified.'}]
      } finally { await payload.handle.close() }
    } finally { await manifest.handle.close() }
    check(!signal?.aborted)
    return result
  } catch {
    return [{label:(signal?.aborted ? 'Cancelled' : 'Payload unverified') + ' · restore blocked', icon:'warning'}]
  }
}

module.exports = { verifyRecovery }
