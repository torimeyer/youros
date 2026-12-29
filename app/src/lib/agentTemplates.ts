/**
 * Recipes yourOS runs by itself: the default for any task, writing handoffs,
 * describing a codebase, and reviewing its own mistakes. They are not
 * something to pick, so no list shows them.
 */
const RUN_BY_YOUROS = new Set(['adhoc default', 'builder', 'handoff', 'init', 'self review'])

export function isPickableTemplate(name: string): boolean {
  return !RUN_BY_YOUROS.has(name.trim().toLowerCase().replace(/[-_]+/g, ' '))
}
