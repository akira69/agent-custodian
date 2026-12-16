// @ts-check
'use strict'

/** @typedef {import('./inventory').Directory & {active?: boolean}} Directory */
/** @typedef {'protected'|'active'|'recent'|'unavailable'|'decision'} Status */

const categories = ['Dependencies', 'Build output', 'Caches']
const decisions = [
  'Confirm dependency sources and any local edits.',
  'Check for unique artifacts mixed with generated output.',
  'Confirm cache ownership and whether its contents can be regenerated.'
]
const checks = Object.freeze([
  'Known activity excludes an item. Recency alone does not establish activity.',
  'Process and open-file checks, session activity and holds are unavailable.',
  'Git branch, merge and dirty state, tool checks and target revalidation are unavailable.',
  'Unknown checks block actions. Logical bytes are for investigation only.'
])

/** @param {Directory} dir @returns {boolean} */
function hasActivity(dir) {
  return dir.active === true || dir.children.some(hasActivity)
}

/** @param {Directory} dir @param {number} now @returns {[Status, string]} */
function classify(dir, now, days=14) {

  for (let d = dir; ; d = d.parent) {
    if (d.shared) return ['protected', 'Shared storage']
    if (d.keep) return ['protected', 'A .keep marker protects this tree.']
    if (d.protected) return ['protected', 'Protected agent, worktree, session or recovery tree.']
    if (d !== dir && d.active === true) return ['active', 'Known activity in this tree.']
    if (!d.parent) break
  }
  if (hasActivity(dir)) return ['active', 'Known activity in this tree.']
  if (dir.containsProtected) return ['protected', 'Contains protected data, markers or shared files.']
  if (dir.skipped) return ['unavailable', 'Skipped entries leave this measurement incomplete.']
  if (!Number.isFinite(dir.newest)) return ['unavailable', 'Modification time unavailable.']
  if (dir.newest > now - days * 86400000) return ['recent', 'Changed within '+days+' days or dated in the future.']
  return ['decision', decisions[dir.group]]
}

/** @param {Directory} dir @param {Directory} root */
function relativeName(dir, root) {
  const parts = []
  for (let d = dir; d !== root; d = d.parent) {
    if (!d.parent || d.parent.group !== 3) throw new Error('Detached or nested category')
    parts.push(d.name)
  }
  return parts.reverse().join('/').replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, '�')
}

const plans = new WeakSet()
/** @type {WeakMap<object, Directory>} */
const directories = new WeakMap()
const advisory = 'Read-only snapshot. No action is authorized.'

/**
 * IDs belong only to this in-memory plan. Clear picks on every rescan.
 * @param {import('./inventory').Inventory} index
 * @param {readonly number[]} values
 * @param {number} now
 */
function buildPlan(index, values, now = Date.now()) {
  const {root} = index
  if (!root || !Number.isFinite(now) || values.length !== 7 ||
      !Array.from(values).every(n => Number.isSafeInteger(n) && n >= 0) ||
      root.files !== values[0] || root.skipped !== values[2] || root.other !== values[6] ||
      !Number.isSafeInteger(root.bytes) || root.bytes !== values.slice(3).reduce((a,b) => a+b, 0)) {
    throw new Error('Inventory and scan totals disagree')
  }

  // Inventory assigns every subtree to its outermost matching directory.
  // Other is a residual total, never a selectable parent or a list of sampled files.
  const outer = new Set()
  let folders = 0
  /** @param {Directory} parent */
  function visit(parent) {
    for (const child of parent.children) {
      if (++folders > values[1] || child.parent !== parent) throw new Error('Invalid inventory tree')
      if (parent.group === 3 && child.group !== 3) outer.add(child)
      visit(child)
    }
  }
  visit(root)
  if (folders !== values[1]) throw new Error('Folder count mismatch')
  let id = 0
  const groups = categories.map((category, group) => {
    let bytes = 0
    const entries = index.categories[group].map(dir => {
      if (!outer.delete(dir) || dir.group !== group || !Number.isSafeInteger(dir.bytes) || dir.bytes < 0) {
        throw new Error('Invalid category entry')
      }
      bytes += dir.bytes
      return {dir, path: relativeName(dir, root)}
    })
    if (bytes !== values[group + 3]) throw new Error('Category total mismatch')
    entries.sort((a,b) => a.path < b.path ? -1 : a.path > b.path ? 1 : 0)
    const findings = entries.map(({dir, path}) => {
      const [status, reason] = classify(dir, now, index.options.staleDays)
      const finding = Object.freeze({id: ++id, category, path, bytes: dir.bytes, status, reason,
        selectable: status === 'decision' && dir.bytes > 0, eligible: false})
      directories.set(finding,dir)
      return finding
    })
    return Object.freeze({category, bytes, findings: Object.freeze(findings)})
  })
  if (outer.size) throw new Error('Missing category entry')
  const plan = Object.freeze({advisory, checks, groups: Object.freeze(groups),
    bytes: root.bytes, skipped: root.skipped, otherBytes: root.other,
    otherReason: 'Other includes uncategorized files. Archive samples cannot establish eligibility.'})
  plans.add(plan)
  return plan
}

/** @param {ReturnType<typeof buildPlan>} plan @param {readonly number[]} ids */
function preview(plan, ids) {
  if (!plans.has(plan) || !Array.isArray(ids)) throw new TypeError('Expected a live plan and ID array')
  const pending = new Set(ids)
  if (pending.size !== ids.length) throw new RangeError('Duplicate ID')
  let bytes = 0
  const selected = plan.groups.flatMap(group => group.findings.filter(row => {
    if (!pending.delete(row.id)) return false
    if (!row.selectable) throw new RangeError('Excluded finding')
    bytes += row.bytes
    return true
  }))
  if (pending.size) throw new RangeError('Unknown ID')
  return Object.freeze({advisory, eligible: false, bytes, count: selected.length,
    selected: Object.freeze(selected)})
}

module.exports = {buildPlan, preview, directoryFor: directories.get.bind(directories)}
