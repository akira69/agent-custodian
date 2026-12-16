'use strict'

// run_archive.py receipt_for / _read_package. Only the supplied metadata is available.
const maxMembers = 200000
const maxBytes = 64 * 1024 ** 3
const maxReceipt = 64 * 1024 ** 2
const emptyHash = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)

function check(condition) {
  if (!condition) throw new Error('Invalid receipt')
}

// Read only objects, strings, null and unsigned integers. JSON.parse on the
// whole document would silently overwrite duplicate keys and round decimals.
function parse(text) {
  let pos = 0
  function whitespace() {
    while (pos < text.length && ' \t\r\n'.includes(text[pos])) pos++
  }

  function take(token) {
    whitespace()
    if (text[pos] !== token) return false
    pos++
    return true
  }

  function string() {
    check(take('"'))
    const start = pos - 1
    while (pos < text.length && text[pos] !== '"') {
      pos += text[pos] === '\\' ? 2 : 1
    }
    check(pos < text.length)
    return JSON.parse(text.slice(start, ++pos))
  }

  const integer = /0|[1-9][0-9]*/y
  function value(depth, field) {
    if (take('{')) {
      check(depth === 0 || (depth === 1 && field === 'files') || depth === 2)
      const result = new Map()
      if (take('}')) return result
      do {
        const key = string()
        check(!result.has(key) && result.size < [7, maxMembers, 3][depth])
        check(take(':'))
        result.set(key, value(depth + 1, key))
      } while (take(','))
      check(take('}'))
      return result
    }
    if (text[pos] === '"') return string()
    if (text.startsWith('null', pos)) {
      pos += 4
      return null
    }
    integer.lastIndex = pos
    const match = integer.exec(text)
    check(match && match[0].length <= 11)
    pos = integer.lastIndex
    return Number(match[0])
  }

  const result = value(0)
  whitespace()
  check(pos === text.length)
  return result
}

function portable(part) {
  if (!part || /[ .]$|[\\/:*?"<>|\x00-\x1f\p{Cs}]/u.test(part) || part.toLowerCase() === '.git') return false
  const stem = part.split('.', 1)[0].trimEnd().toUpperCase()
  return !/^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(COM|LPT)[0-9¹²³])$/.test(stem)
}

// Uppercase after lowercasing to unify final sigma and expand case pairs
// such as ß/SS, retaining dotless i as distinct under default Unicode folding.
function canonical(path) {
  const lower = path.normalize('NFC').toLowerCase()
  return lower.includes('ı') ? lower.replace(/[^ı]+/gu, part => part.toUpperCase()) : lower.toUpperCase()
}

function summary(files) {
  check(files instanceof Map && files.get('.')?.get('sha256') === null)
  check(files.get('.archive-ready')?.get('sha256') === emptyHash)
  const seen = new Set()
  let bytes = 0
  let directories = 0
  for (const [path, entry] of files) {
    if (path !== '.') {
      const parts = path.split('/', 128)
      check(parts.length < 128 && parts.every(portable))
      parts.pop()
      check(files.get(parts.join('/') || '.')?.get('sha256') === null)
    }
    const key = canonical(path)
    check(!seen.has(key))
    seen.add(key)
    check(entry instanceof Map && entry.size === 3)
    const size = entry.get('size')
    const mode = entry.get('mode')
    const hash = entry.get('sha256')
    check(Number.isInteger(mode) && mode <= 0o7777 && Number.isInteger(size))
    if (hash === null) {
      check(size === 0)
      directories++
    } else {
      check(digest(hash) && (size === 0) === (hash === emptyHash))
      bytes += size
      check(bytes <= maxBytes)
    }
  }
  return [files.size - directories, directories, bytes]
}

function receiptRows(text) {
  const caution = {label:'Archive and contents unverified · receipt only', icon:'warning'}
  try {
    check(typeof text === 'string' && text.length <= maxReceipt && Buffer.byteLength(text) <= maxReceipt)
    const data = parse(text)
    check(data instanceof Map && data.size === 7 && data.get('product') === 'agent-custodian'
      && data.get('kind') === 'run' && data.get('schema') === 1 && data.get('archive') === 'run.tar.gz'
      && digest(data.get('sha256')))
    const name = data.get('name')
    check(typeof name === 'string' && portable(name))
    const [files, directories, bytes] = summary(data.get('files'))
    const display = name.slice(0, 160).replace(/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu, '�')
      .replaceAll('$(', '＄(') + (name.length > 160 ? '…' : '')
    return [
      caution,
      {label:'Run · ' + display, description:'Schema 1 · metadata checks passed'},
      {label:'Declared inventory', description:files+' files · '+directories+' directories including root · '+bytes+' bytes'},
      {label:'Declared run.tar.gz SHA-256', description:data.get('sha256')}
    ]
  } catch {
    return [{label:'Invalid or unsupported run receipt', icon:'warning'}, caution]
  }
}

module.exports = {receiptRows}
