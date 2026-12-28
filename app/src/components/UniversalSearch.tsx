import { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import Icon from './Icon'
import { useAppStore } from '../stores/app'
import { api } from '../lib/api'
import { reportError } from '../lib/reportError'
import { formatRelative } from '../lib/time'
import { AGENT_MARKETPLACE } from '../data/agentMarketplace'
import { modKeyPrefix } from '../lib/platform'
import { isNativeIos } from '../lib/serverOrigin'

interface TaskResult {
  id: string
  priority: string
  title: string
  status?: string
}

interface ConversationResult {
  session_id: string
  title: string
  snippet: string
  date: string
}

type AnyItem = Record<string, unknown>

export interface UniversalSearchProps {
  open: boolean
  onClose: () => void
}

const modKey = modKeyPrefix()

const priorityColor = (p: string) => {
  if (p === 'P0') return 'text-pink-600 dark:text-pink-400'
  if (p === 'P1') return 'text-orange-600 dark:text-orange-400'
  if (p === 'P3') return 'text-slate-600 dark:text-slate-400'
  return 'text-blue-600 dark:text-blue-400'
}

function Highlight({ text, query }: { text: string; query: string }) {
  if (!query) return <>{text}</>
  const idx = text.toLowerCase().indexOf(query.toLowerCase())
  if (idx === -1) return <>{text}</>
  return (
    <>
      {text.slice(0, idx)}
      <strong className="font-bold">{text.slice(idx, idx + query.length)}</strong>
      {text.slice(idx + query.length)}
    </>
  )
}

function extractLabel(item: AnyItem): string {
  return String(
    item.title ?? item.name ?? item.label ?? item.subject ?? item.id ?? JSON.stringify(item).slice(0, 80)
  )
}

function flattenResponse(resp: unknown): AnyItem[] {
  if (!resp || typeof resp !== 'object') return []
  if (Array.isArray(resp)) return resp as AnyItem[]
  const obj = resp as Record<string, unknown>
  for (const key of ['results', 'items', 'events', 'hits', 'matches', 'entries', 'agents', 'docs', 'files']) {
    if (Array.isArray(obj[key])) return obj[key] as AnyItem[]
  }
  if (obj.title || obj.name || obj.id) return [obj as AnyItem]
  return []
}

interface SearchNavItem {
  id: string
  label: string
  icon: string
  path: string
  keywords?: string[]
  enterpriseOnly?: boolean
}

const NAV_ITEMS: SearchNavItem[] = [
  { id: 'home', label: 'Dashboard', icon: 'dashboard', path: '/' },
  { id: 'tasks', label: 'Tasks', icon: 'checklist', path: '/tasks' },
  { id: 'specs', label: 'Plans', icon: 'description', path: '/specs' },
  { id: 'agents', label: 'Agents', icon: 'smart_toy', path: '/agents' },
  { id: 'chat', label: 'Chat', icon: 'chat', path: '/chat' },
  { id: 'projects', label: 'Projects', icon: 'folder', path: '/projects' },
  { id: 'portfolio', label: 'Portfolio', icon: 'account_tree', path: '/portfolio', enterpriseOnly: true },
  { id: 'executive-summary', label: 'Executive Summary', icon: 'summarize', path: '/executive-summary', enterpriseOnly: true },
  { id: 'slack', label: 'Slack', icon: 'chat', path: '/slack', enterpriseOnly: true },
  { id: 'jira', label: 'Jira', icon: 'bug_report', path: '/jira', enterpriseOnly: true },
  { id: 'confluence', label: 'Confluence', icon: 'menu_book', path: '/confluence', enterpriseOnly: true },
  { id: 'timeline', label: 'Timeline', icon: 'timeline', path: '/timeline' },
  { id: 'activity', label: 'Activity', icon: 'local_activity', path: '/activity' },
  { id: 'costs', label: 'Usage', icon: 'attach_money', path: '/costs' },
  { id: 'releases', label: "What's New", icon: 'new_releases', path: '/releases', keywords: ['releases', 'changelog', 'updates'] },
  { id: 'break', label: 'The Arcade', icon: 'sports_esports', path: '/break' },
  { id: 'settings', label: 'Settings', icon: 'settings', path: '/settings' },
]

function matching(
  items: AnyItem[] | null,
  query: string,
  textOf: (item: AnyItem) => string
): AnyItem[] {
  if (!items || !query) return []
  const lower = query.toLowerCase()
  return items.filter((item) => textOf(item).toLowerCase().includes(lower))
}

const taskRoute = (task: TaskResult) => `/tasks?focus=${encodeURIComponent(task.id)}`
const specRoute = (spec: AnyItem) =>
  spec.path ? `/specs?focus=${encodeURIComponent(String(spec.path))}` : '/specs'
const conversationRoute = (c: ConversationResult) =>
  `/transcripts?session=${encodeURIComponent(c.session_id)}`

export function UniversalSearch({ open, onClose }: UniversalSearchProps) {
  const [query, setQuery] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [tasksLoading, setTasksLoading] = useState(false)
  const [conversationsLoading, setConversationsLoading] = useState(false)
  const [tasksResults, setTasksResults] = useState<TaskResult[]>([])
  const [conversations, setConversations] = useState<ConversationResult[]>([])
  // Agents, specs, and files are short lists, so each is fetched once per
  // opening and filtered here as you type. null means not loaded yet.
  const [agentsList, setAgentsList] = useState<AnyItem[] | null>(null)
  const [specsList, setSpecsList] = useState<AnyItem[] | null>(null)
  const [docsList, setDocsList] = useState<AnyItem[] | null>(null)
  const [failed, setFailed] = useState(false)

  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const toggleChat = useAppStore((s) => s.toggleChat)
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled)

  const q = query.trim()

  const filteredNav = useMemo(() => {
    const nativeIos = isNativeIos()
    const allowed = NAV_ITEMS.filter(
      (n) => (!n.enterpriseOnly || enterpriseEnabled) && (!nativeIos || n.id !== 'break')
    )
    if (!q) return allowed
    const lower = q.toLowerCase()
    return allowed.filter(
      (n) =>
        n.label.toLowerCase().includes(lower) ||
        (n.keywords?.some((kw) => kw.toLowerCase().includes(lower)) ?? false) ||
        'navigate'.startsWith(lower)
    )
  }, [q, enterpriseEnabled])

  const actions = useMemo(
    () => [
      {
        id: 'toggle-chat',
        label: 'Toggle Chat',
        icon: 'chat',
        shortcut: `${modKey}L`,
        fn: () => { toggleChat(); onClose() },
      },
      {
        id: 'new-task',
        label: 'Create New Task',
        icon: 'add_task',
        shortcut: `${modKey}N`,
        fn: () => { navigate('/tasks?new=1'); onClose() },
      },
    ],
    [toggleChat, onClose, navigate]
  )

  const filteredActions = useMemo(() => {
    if (!q) return actions
    const lower = q.toLowerCase()
    return actions.filter(
      (a) => a.label.toLowerCase().includes(lower) || 'actions'.startsWith(lower)
    )
  }, [q, actions])

  // Agent templates that match the query (client-side, instant). Dedupe by
  // name because the same template can appear under several personas.
  const filteredTemplates = useMemo(() => {
    if (!q) return [] as { name: string; description: string; icon: string }[]
    const lower = q.toLowerCase()
    const seen = new Set<string>()
    const out: { name: string; description: string; icon: string }[] = []
    for (const cat of AGENT_MARKETPLACE) {
      for (const tpl of cat.templates) {
        const key = tpl.name.toLowerCase().trim()
        if (seen.has(key)) continue
        if (key.includes(lower) || tpl.description.toLowerCase().includes(lower)) {
          seen.add(key)
          out.push({ name: tpl.name, description: tpl.description, icon: tpl.icon })
        }
      }
    }
    return out
  }, [q])

  const agentsResults = useMemo(
    () => matching(agentsList, q, (a) => `${a.name ?? ''}`),
    [agentsList, q]
  )
  const specsResults = useMemo(
    () => matching(specsList, q, (d) => `${d.title ?? ''} ${d.path ?? ''}`),
    [specsList, q]
  )
  const docsResults = useMemo(
    () => matching(docsList, q, (f) => `${f.name ?? ''} ${f.path ?? ''} ${f.snippet ?? ''}`),
    [docsList, q]
  )

  // Section offsets for flat keyboard navigation
  const actionsOffset = filteredNav.length
  const templatesOffset = actionsOffset + filteredActions.length
  const agentsOffset = templatesOffset + filteredTemplates.length
  const tasksOffset = agentsOffset + agentsResults.length
  const specsOffset = tasksOffset + tasksResults.length
  const docsOffset = specsOffset + specsResults.length
  const conversationsOffset = docsOffset + docsResults.length
  const totalItems = conversationsOffset + conversations.length

  // Tasks and conversations: ask on every pause in typing. Each section fills
  // in as soon as it is ready, and answers to an earlier query are dropped.
  useEffect(() => {
    setSelectedIndex(0)
    setFailed(false)
    if (!open || !q) {
      setTasksResults([])
      setConversations([])
      setTasksLoading(false)
      setConversationsLoading(false)
      return
    }
    let current = true
    setTasksLoading(true)
    setConversationsLoading(true)

    const timer = setTimeout(() => {
      const encoded = encodeURIComponent(q)
      api
        .get<{ tasks?: TaskResult[] }>(`/search?q=${encoded}`)
        .then((res) => {
          if (current) setTasksResults(res?.tasks ?? [])
        })
        .catch((e) => {
          if (!current) return
          reportError('Tasks search failed', e)
          setTasksResults([])
          setFailed(true)
        })
        .finally(() => {
          if (current) setTasksLoading(false)
        })
      api
        .get<{ hits?: ConversationResult[] }>(`/search/recall?q=${encoded}`)
        .then((res) => {
          if (current) setConversations(res?.hits ?? [])
        })
        .catch((e) => {
          if (!current) return
          reportError('Conversation search failed', e)
          setConversations([])
          setFailed(true)
        })
        .finally(() => {
          if (current) setConversationsLoading(false)
        })
    }, 120)

    return () => {
      current = false
      clearTimeout(timer)
    }
  }, [q, open])

  // The short lists: fetched once, when the first letter is typed.
  const listsWanted = open && q !== ''
  useEffect(() => {
    if (!listsWanted) return
    let current = true
    const load = (url: string, name: string, set: (items: AnyItem[]) => void) => {
      api
        .get<unknown>(url)
        .then((res) => {
          if (current) set(flattenResponse(res))
        })
        .catch((e) => {
          if (!current) return
          reportError(`${name} search failed`, e)
          set([])
          setFailed(true)
        })
    }
    load('/agents?user_spawned_only=true&summary=1', 'Agents', setAgentsList)
    load('/specs', 'Specs', setSpecsList)
    load('/docs/recent?limit=30', 'Files', setDocsList)
    return () => {
      current = false
    }
  }, [listsWanted])

  // Reset on open
  useEffect(() => {
    if (open) {
      setQuery('')
      setSelectedIndex(0)
      setAgentsList(null)
      setSpecsList(null)
      setDocsList(null)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open])

  // Clamp selectedIndex when result counts change
  useEffect(() => {
    if (totalItems > 0 && selectedIndex >= totalItems) {
      setSelectedIndex(totalItems - 1)
    }
  }, [totalItems, selectedIndex])

  // Scroll selected item into view
  useEffect(() => {
    if (!listRef.current) return
    const items = listRef.current.querySelectorAll('[data-us-item]')
    items[selectedIndex]?.scrollIntoView?.({ block: 'nearest' })
  }, [selectedIndex])

  const executeSelected = useCallback(() => {
    if (selectedIndex < actionsOffset) {
      navigate(filteredNav[selectedIndex].path)
      onClose()
    } else if (selectedIndex < templatesOffset) {
      filteredActions[selectedIndex - actionsOffset].fn()
    } else if (selectedIndex < tasksOffset) {
      navigate('/agents') // agent templates and running agents
      onClose()
    } else if (selectedIndex < specsOffset) {
      navigate(taskRoute(tasksResults[selectedIndex - tasksOffset]))
      onClose()
    } else if (selectedIndex < docsOffset) {
      navigate(specRoute(specsResults[selectedIndex - specsOffset]))
      onClose()
    } else if (selectedIndex < conversationsOffset) {
      navigate('/projects')
      onClose()
    } else if (selectedIndex < totalItems) {
      navigate(conversationRoute(conversations[selectedIndex - conversationsOffset]))
      onClose()
    }
  }, [
    selectedIndex, actionsOffset, templatesOffset, tasksOffset, specsOffset, docsOffset, conversationsOffset, totalItems,
    filteredNav, filteredActions, tasksResults, specsResults, conversations, navigate, onClose,
  ])

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      switch (e.key) {
        case 'ArrowDown':
          e.preventDefault()
          setSelectedIndex((prev) => (prev + 1) % Math.max(1, totalItems))
          break
        case 'ArrowUp':
          e.preventDefault()
          setSelectedIndex((prev) => (prev - 1 + Math.max(1, totalItems)) % Math.max(1, totalItems))
          break
        case 'Enter':
          e.preventDefault()
          executeSelected()
          break
        case 'Escape':
          e.preventDefault()
          onClose()
          break
      }
    },
    [totalItems, executeSelected, onClose]
  )

  if (!open) return null

  const searching =
    tasksLoading ||
    conversationsLoading ||
    agentsList === null ||
    specsList === null ||
    docsList === null

  const rowCls = (idx: number) =>
    `w-full flex items-center gap-3 px-4 py-2.5 text-sm transition-colors cursor-pointer ${
      idx === selectedIndex
        ? 'bg-blue-500/20 text-blue-900 dark:text-blue-100'
        : 'text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/50'
    }`

  const sectionHeader = (label: string, accent: string, bordered = true) => (
    <div
      className={`px-4 py-1.5 text-[10px] font-bold uppercase tracking-widest ${accent}${
        bordered ? ' border-t border-slate-200 dark:border-slate-800/50 mt-1 pt-2' : ''
      }`}
    >
      {label}
    </div>
  )

  const spinnerRow = (label: string, testId: string) => (
    <div
      className="px-4 py-2 text-xs text-slate-500 flex items-center gap-2 border-t border-slate-200 dark:border-slate-800/50 mt-1 pt-2"
      data-testid={testId}
    >
      <Icon name="refresh" className="text-xs animate-spin" />
      {label}
    </div>
  )

  return (
    <div
      className="fixed inset-0 z-[100] flex items-start justify-center pt-[20vh]"
      onClick={onClose}
      data-testid="universal-search-backdrop"
    >
      <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" />
      <div
        className="relative w-full max-w-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
        data-testid="universal-search"
      >
        {/* Input */}
        <div className="flex items-center gap-3 px-4 py-3 border-b border-slate-200 dark:border-slate-800">
          <Icon name="search" className="text-slate-500" />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={handleKeyDown}
            className="flex-1 bg-transparent text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 outline-none"
            placeholder="Search everywhere..."
            data-testid="universal-search-input"
          />
          <kbd className="hidden sm:inline-flex items-center px-1.5 py-0.5 text-[10px] font-mono text-slate-500 bg-slate-100 dark:bg-slate-800 rounded border border-slate-200 dark:border-slate-700">
            ESC
          </kbd>
        </div>

        {/* Results */}
        <div ref={listRef} className="max-h-96 overflow-y-auto py-2" data-testid="universal-search-list">

          {/* Navigate */}
          {filteredNav.length > 0 && (
            <div data-testid="section-navigate">
              {sectionHeader('Navigate', 'text-blue-600 dark:text-blue-400', false)}
              {filteredNav.map((n, i) => {
                const idx = i
                const sel = idx === selectedIndex
                return (
                  <button
                    key={n.id}
                    data-us-item
                    onClick={() => { navigate(n.path); onClose() }}
                    onMouseEnter={() => setSelectedIndex(idx)}
                    className={rowCls(idx)}
                    data-testid={`nav-item-${n.id}`}
                  >
                    <Icon name={n.icon} className={`text-lg ${sel ? 'text-blue-600 dark:text-blue-400' : 'text-blue-500/60'}`} />
                    <span className="flex-1 text-left">
                      <Highlight text={n.label} query={q} />
                    </span>
                  </button>
                )
              })}
            </div>
          )}

          {/* Actions */}
          {filteredActions.length > 0 && (
            <div data-testid="section-actions">
              {sectionHeader('Actions', 'text-purple-600 dark:text-purple-400', filteredNav.length > 0)}
              {filteredActions.map((a, i) => {
                const idx = actionsOffset + i
                const sel = idx === selectedIndex
                return (
                  <button
                    key={a.id}
                    data-us-item
                    onClick={a.fn}
                    onMouseEnter={() => setSelectedIndex(idx)}
                    className={rowCls(idx)}
                    data-testid={`action-item-${a.id}`}
                  >
                    <Icon name={a.icon} className={`text-lg ${sel ? 'text-purple-600 dark:text-purple-400' : 'text-purple-500/60'}`} />
                    <span className="flex-1 text-left">
                      <Highlight text={a.label} query={q} />
                    </span>
                    <kbd className="text-[10px] font-mono text-slate-500 bg-slate-100 dark:bg-slate-800 rounded px-1.5 py-0.5 border border-slate-200 dark:border-slate-700">
                      {a.shortcut}
                    </kbd>
                  </button>
                )
              })}
            </div>
          )}

          {/* Agent Templates */}
          {filteredTemplates.length > 0 && (
            <div data-testid="section-templates">
              {sectionHeader('Agent Templates', 'text-green-600 dark:text-green-400', filteredNav.length > 0 || filteredActions.length > 0)}
              {filteredTemplates.map((t, i) => {
                const idx = templatesOffset + i
                const sel = idx === selectedIndex
                return (
                  <button
                    key={t.name}
                    data-us-item
                    onClick={() => { navigate('/agents'); onClose() }}
                    onMouseEnter={() => setSelectedIndex(idx)}
                    className={rowCls(idx)}
                    data-testid={`template-item-${t.name.toLowerCase().replace(/\s+/g, '-')}`}
                  >
                    <Icon name={t.icon} className={`text-lg ${sel ? 'text-green-600 dark:text-green-400' : 'text-green-500/60'}`} />
                    <span className="flex-1 text-left">
                      <Highlight text={t.name} query={q} />
                    </span>
                  </button>
                )
              })}
            </div>
          )}

          {/* Running Agents */}
          {q && (
            agentsList === null
              ? spinnerRow('Searching agents...', 'agents-loading')
              : agentsResults.length > 0
                ? (
                  <div data-testid="section-agents">
                    {sectionHeader('Agents', 'text-indigo-600 dark:text-indigo-400')}
                    {agentsResults.map((a, i) => {
                      const idx = agentsOffset + i
                      const sel = idx === selectedIndex
                      const name = String(a.name ?? a.id ?? 'agent')
                      const status = String(a.status ?? '')
                      return (
                        <button
                          key={`${name}-${i}`}
                          data-us-item
                          onClick={() => { navigate('/agents'); onClose() }}
                          onMouseEnter={() => setSelectedIndex(idx)}
                          className={rowCls(idx)}
                          data-testid={`agent-item-${name.toLowerCase().replace(/\s+/g, '-')}`}
                        >
                          <Icon name="smart_toy" className={`text-lg ${sel ? 'text-indigo-600 dark:text-indigo-400' : 'text-indigo-500/60'}`} />
                          <span className="flex-1 text-left">
                            <Highlight text={name} query={q} />
                          </span>
                          {status && (
                            <span className="text-xs font-medium text-slate-500">{status}</span>
                          )}
                        </button>
                      )
                    })}
                  </div>
                )
                : null
          )}

          {/* Tasks */}
          {q && (
            tasksLoading && tasksResults.length === 0
              ? spinnerRow('Searching tasks...', 'tasks-loading')
              : tasksResults.length > 0
                ? (
                  <div data-testid="section-tasks">
                    {sectionHeader('Tasks', 'text-pink-600 dark:text-pink-400')}
                    {tasksResults.map((t, i) => {
                      const idx = tasksOffset + i
                      const sel = idx === selectedIndex
                      return (
                        <button
                          key={t.id}
                          data-us-item
                          onClick={() => { navigate(taskRoute(t)); onClose() }}
                          onMouseEnter={() => setSelectedIndex(idx)}
                          className={rowCls(idx)}
                          data-testid={`task-item-${t.id}`}
                        >
                          <Icon name="checklist" className={`text-lg ${sel ? 'text-pink-600 dark:text-pink-400' : 'text-pink-500/60'}`} />
                          <span className="flex-1 min-w-0 text-left line-clamp-2">
                            <Highlight text={t.title} query={q} />
                          </span>
                          {t.status === 'closed' && (
                            <span className="text-xs text-slate-500">Closed</span>
                          )}
                          <span className="text-xs font-mono text-slate-500">{t.id.replace('→', '#')}</span>
                          <span className={`text-xs font-medium ${priorityColor(t.priority)}`}>
                            {t.priority}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )
                : null
          )}

          {/* Plans */}
          {q && (
            specsList === null
              ? spinnerRow('Searching plans...', 'specs-loading')
              : specsResults.length > 0
                ? (
                  <div data-testid="section-specs">
                    {sectionHeader('Plans', 'text-amber-600 dark:text-amber-400')}
                    {specsResults.map((d, i) => {
                      const idx = specsOffset + i
                      const sel = idx === selectedIndex
                      const label = extractLabel(d)
                      return (
                        <button
                          key={`spec-${i}`}
                          data-us-item
                          onClick={() => { navigate(specRoute(d)); onClose() }}
                          onMouseEnter={() => setSelectedIndex(idx)}
                          className={rowCls(idx)}
                          data-testid={`spec-item-${i}`}
                        >
                          <Icon name="description" className={`text-lg ${sel ? 'text-amber-600 dark:text-amber-400' : 'text-amber-500/60'}`} />
                          <span className="flex-1 text-left">
                            <Highlight text={label} query={q} />
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )
                : null
          )}

          {/* Files & Documents */}
          {q && (
            docsList === null
              ? spinnerRow('Searching files...', 'docs-loading')
              : docsResults.length > 0
                ? (
                  <div data-testid="section-files">
                    {sectionHeader('Files & Documents', 'text-teal-600 dark:text-teal-400')}
                    {docsResults.map((f, i) => {
                      const idx = docsOffset + i
                      const sel = idx === selectedIndex
                      const label = extractLabel(f)
                      return (
                        <button
                          key={`doc-${i}`}
                          data-us-item
                          onClick={() => { navigate('/projects'); onClose() }}
                          onMouseEnter={() => setSelectedIndex(idx)}
                          className={rowCls(idx)}
                          data-testid={`doc-item-${i}`}
                        >
                          <Icon name="folder" className={`text-lg ${sel ? 'text-teal-600 dark:text-teal-400' : 'text-teal-500/60'}`} />
                          <span className="flex-1 text-left">
                            <Highlight text={label} query={q} />
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )
                : null
          )}

          {/* Past conversations */}
          {q && (
            conversationsLoading && conversations.length === 0
              ? spinnerRow('Searching conversations...', 'recall-loading')
              : conversations.length > 0
                ? (
                  <div data-testid="section-recall">
                    {sectionHeader('Recall', 'text-emerald-600 dark:text-emerald-400')}
                    {conversations.map((c, i) => {
                      const idx = conversationsOffset + i
                      const sel = idx === selectedIndex
                      return (
                        <button
                          key={c.session_id}
                          data-us-item
                          onClick={() => { navigate(conversationRoute(c)); onClose() }}
                          onMouseEnter={() => setSelectedIndex(idx)}
                          className={rowCls(idx)}
                          data-testid={`recall-item-${i}`}
                        >
                          <Icon
                            name="record_voice_over"
                            className={`text-lg shrink-0 ${sel ? 'text-emerald-600 dark:text-emerald-400' : 'text-emerald-500/60'}`}
                          />
                          <span className="flex-1 min-w-0 text-left">
                            <span className="block truncate font-medium">
                              <Highlight text={c.title} query={q} />
                            </span>
                            <span className="block text-xs text-slate-500 mt-0.5 line-clamp-2">
                              <Highlight text={c.snippet} query={q} />
                            </span>
                          </span>
                          <span className="shrink-0 text-xs text-slate-500">{formatRelative(c.date)}</span>
                        </button>
                      )
                    })}
                  </div>
                )
                : null
          )}

          {/* Nothing found, or something could not be reached */}
          {q && !searching && (totalItems === 0 || failed) && (
            <div className="px-4 py-6 text-center text-sm text-slate-500" data-testid="search-status">
              {!failed
                ? 'No results'
                : totalItems === 0
                  ? "Search couldn't load. Try again in a moment."
                  : "Some results couldn't load."}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
