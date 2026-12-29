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
import { useDemoMode } from '../lib/demoMode'
import {
  loadRecentOpens,
  recordRecentOpen,
  clearRecentOpens,
  type RecentOpenItem,
  type RecentOpenInput,
  type RecentOpenKind,
} from '../lib/recentOpens'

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

type SearchCategory =
  | 'all'
  | 'pages'
  | 'commands'
  | 'tasks'
  | 'plans'
  | 'agents'
  | 'files'
  | 'recall'

const CATEGORY_CHIPS: { id: SearchCategory; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'pages', label: 'Pages' },
  { id: 'commands', label: 'Commands' },
  { id: 'tasks', label: 'Tasks' },
  { id: 'plans', label: 'Plans' },
  { id: 'agents', label: 'Agents' },
  { id: 'files', label: 'Files' },
  { id: 'recall', label: 'Recall' },
]

const modKey = modKeyPrefix()

const priorityColor = (p: string) => {
  if (p === 'P0') return 'text-pink-600 dark:text-pink-400'
  if (p === 'P1') return 'text-orange-600 dark:text-orange-400'
  if (p === 'P3') return 'text-slate-600 dark:text-slate-400'
  return 'text-blue-600 dark:text-blue-400'
}

const recentKindIcon = (kind: RecentOpenKind): string => {
  switch (kind) {
    case 'task':
      return 'checklist'
    case 'plan':
      return 'description'
    case 'agent':
    case 'template':
      return 'smart_toy'
    case 'file':
      return 'folder'
    case 'conversation':
      return 'record_voice_over'
    default:
      return 'history'
  }
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function Highlight({ text, query }: { text: string; query: string }) {
  const trimmed = query.trim()
  if (!trimmed) return <>{text}</>
  const pattern = new RegExp(`(${escapeRegExp(trimmed)})`, 'gi')
  const parts = text.split(pattern)
  if (parts.length === 1) return <>{text}</>
  return (
    <>
      {parts.map((part, i) =>
        i % 2 === 1 ? (
          <mark
            key={i}
            className="bg-amber-200/80 dark:bg-amber-500/30 text-inherit rounded-sm px-0.5 font-semibold"
          >
            {part}
          </mark>
        ) : (
          <span key={i}>{part}</span>
        )
      )}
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

interface SearchActionItem {
  id: string
  label: string
  icon: string
  shortcut: string
  fn: () => void
}

interface SearchTemplateItem {
  name: string
  description: string
  icon: string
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

type VisibleEntry =
  | { kind: 'recent'; flatIndex: number; item: RecentOpenItem; activate: () => void }
  | { kind: 'nav'; flatIndex: number; item: SearchNavItem; activate: () => void }
  | { kind: 'action'; flatIndex: number; item: SearchActionItem; activate: () => void }
  | { kind: 'template'; flatIndex: number; item: SearchTemplateItem; activate: () => void }
  | { kind: 'agent'; flatIndex: number; item: AnyItem; index: number; activate: () => void }
  | { kind: 'task'; flatIndex: number; item: TaskResult; activate: () => void }
  | { kind: 'plan'; flatIndex: number; item: AnyItem; index: number; activate: () => void }
  | { kind: 'file'; flatIndex: number; item: AnyItem; index: number; activate: () => void }
  | { kind: 'recall'; flatIndex: number; item: ConversationResult; index: number; activate: () => void }

interface VisibleSection {
  id: string
  testId: string
  label: string
  accent: string
  entries: VisibleEntry[]
}

export function UniversalSearch({ open, onClose }: UniversalSearchProps) {
  const demoMode = useDemoMode()
  const toggleChat = useAppStore((s) => s.toggleChat)
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled)
  const activeRepoPath = useAppStore((s) => s.activeRepoPath)

  const [query, setQuery] = useState('')
  const [activeCategory, setActiveCategory] = useState<SearchCategory>('all')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const [recentOpens, setRecentOpens] = useState<RecentOpenItem[]>(() =>
    loadRecentOpens(activeRepoPath)
  )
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

  const q = query.trim()

  const openDestination = useCallback(
    (recent: RecentOpenInput) => {
      setRecentOpens(recordRecentOpen(recent, activeRepoPath))
      navigate(recent.to)
      onClose()
    },
    [navigate, onClose, activeRepoPath]
  )

  const selectCategory = useCallback((cat: SearchCategory) => {
    setActiveCategory(cat)
    setSelectedIndex(0)
    inputRef.current?.focus()
  }, [])

  const handleClearRecent = useCallback(() => {
    clearRecentOpens(activeRepoPath)
    setRecentOpens([])
    setSelectedIndex(0)
    inputRef.current?.focus()
  }, [activeRepoPath])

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

  const actions = useMemo<SearchActionItem[]>(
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
    if (!q) return [] as SearchTemplateItem[]
    const lower = q.toLowerCase()
    const seen = new Set<string>()
    const out: SearchTemplateItem[] = []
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

  const showPages = activeCategory === 'all' || activeCategory === 'pages'
  const showCommands = activeCategory === 'all' || activeCategory === 'commands'
  const showAgents = activeCategory === 'all' || activeCategory === 'agents'
  const showTasks = activeCategory === 'all' || activeCategory === 'tasks'
  const showPlans = activeCategory === 'all' || activeCategory === 'plans'
  const showFiles = activeCategory === 'all' || activeCategory === 'files'
  const showRecall = activeCategory === 'all' || activeCategory === 'recall'

  // Single source of truth for rendered rows, keyboard index, and Enter activation
  const { visibleSections, flatItems } = useMemo(() => {
    const sections: VisibleSection[] = []
    const flat: VisibleEntry[] = []

    const pushSection = (
      id: string,
      testId: string,
      label: string,
      accent: string,
      entries: VisibleEntry[]
    ) => {
      if (entries.length === 0) return
      sections.push({ id, testId, label, accent, entries })
    }

    if (!q && activeCategory === 'all' && recentOpens.length > 0) {
      const entries: VisibleEntry[] = recentOpens.map((item) => {
        const entry: VisibleEntry = {
          kind: 'recent',
          flatIndex: flat.length,
          item,
          activate: () =>
            openDestination({
              id: item.id,
              kind: item.kind,
              title: item.title,
              to: item.to,
              subtitle: item.subtitle,
              projectKey: item.projectKey,
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('recent', 'section-recent', 'Recent', 'text-sky-600 dark:text-sky-400', entries)
    }

    if (showPages && filteredNav.length > 0) {
      const entries: VisibleEntry[] = filteredNav.map((item) => {
        const entry: VisibleEntry = {
          kind: 'nav',
          flatIndex: flat.length,
          item,
          activate: () =>
            openDestination({
              id: item.id,
              kind: 'page',
              title: item.label,
              to: item.path,
              subtitle: 'Page',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('navigate', 'section-navigate', 'Navigate', 'text-blue-600 dark:text-blue-400', entries)
    }

    if (showCommands && filteredActions.length > 0) {
      const entries: VisibleEntry[] = filteredActions.map((item) => {
        const entry: VisibleEntry = {
          kind: 'action',
          flatIndex: flat.length,
          item,
          activate: item.fn,
        }
        flat.push(entry)
        return entry
      })
      pushSection('actions', 'section-actions', 'Actions', 'text-purple-600 dark:text-purple-400', entries)
    }

    if (showAgents && filteredTemplates.length > 0) {
      const entries: VisibleEntry[] = filteredTemplates.map((item) => {
        const slug = item.name.toLowerCase().replace(/\s+/g, '-')
        const entry: VisibleEntry = {
          kind: 'template',
          flatIndex: flat.length,
          item,
          activate: () =>
            openDestination({
              id: slug,
              kind: 'template',
              title: item.name,
              to: '/agents',
              subtitle: 'Agent template',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('templates', 'section-templates', 'Agent Templates', 'text-green-600 dark:text-green-400', entries)
    }

    if (q && showAgents && agentsList !== null && agentsResults.length > 0) {
      const entries: VisibleEntry[] = agentsResults.map((item, index) => {
        const name = String(item.name ?? item.id ?? 'agent')
        const entry: VisibleEntry = {
          kind: 'agent',
          flatIndex: flat.length,
          item,
          index,
          activate: () =>
            openDestination({
              id: String(item.id ?? name),
              kind: 'agent',
              title: name,
              to: '/agents',
              subtitle: 'Agent',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('agents', 'section-agents', 'Agents', 'text-indigo-600 dark:text-indigo-400', entries)
    }

    if (q && showTasks && tasksResults.length > 0) {
      const entries: VisibleEntry[] = tasksResults.map((item) => {
        const entry: VisibleEntry = {
          kind: 'task',
          flatIndex: flat.length,
          item,
          activate: () =>
            openDestination({
              id: item.id,
              kind: 'task',
              title: item.title,
              to: taskRoute(item),
              subtitle: `${item.id.replace('→', '#')} · ${item.priority}`,
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('tasks', 'section-tasks', 'Tasks', 'text-pink-600 dark:text-pink-400', entries)
    }

    if (q && showPlans && specsList !== null && specsResults.length > 0) {
      const entries: VisibleEntry[] = specsResults.map((item, index) => {
        const label = extractLabel(item)
        const path = typeof item.path === 'string' && item.path ? item.path : undefined
        const entry: VisibleEntry = {
          kind: 'plan',
          flatIndex: flat.length,
          item,
          index,
          activate: () =>
            openDestination({
              id: path ?? String(item.id ?? label),
              kind: 'plan',
              title: label,
              to: specRoute(item),
              subtitle: path ?? 'Plan',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('specs', 'section-specs', 'Plans', 'text-amber-600 dark:text-amber-400', entries)
    }

    if (q && showFiles && docsList !== null && docsResults.length > 0) {
      const entries: VisibleEntry[] = docsResults.map((item, index) => {
        const label = extractLabel(item)
        const path = typeof item.path === 'string' && item.path ? item.path : undefined
        const entry: VisibleEntry = {
          kind: 'file',
          flatIndex: flat.length,
          item,
          index,
          activate: () =>
            openDestination({
              id: path ?? String(item.id ?? label),
              kind: 'file',
              title: label,
              to: '/projects',
              subtitle: path ?? 'File',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('files', 'section-files', 'Files & Documents', 'text-teal-600 dark:text-teal-400', entries)
    }

    if (q && showRecall && conversations.length > 0) {
      const entries: VisibleEntry[] = conversations.map((item, index) => {
        const entry: VisibleEntry = {
          kind: 'recall',
          flatIndex: flat.length,
          item,
          index,
          activate: () =>
            openDestination({
              id: item.session_id,
              kind: 'conversation',
              title: item.title,
              to: conversationRoute(item),
              subtitle: 'Conversation',
            }),
        }
        flat.push(entry)
        return entry
      })
      pushSection('recall', 'section-recall', 'Recall', 'text-emerald-600 dark:text-emerald-400', entries)
    }

    return { visibleSections: sections, flatItems: flat }
  }, [
    q,
    activeCategory,
    recentOpens,
    showPages,
    showCommands,
    showAgents,
    showTasks,
    showPlans,
    showFiles,
    showRecall,
    filteredNav,
    filteredActions,
    filteredTemplates,
    agentsList,
    agentsResults,
    tasksResults,
    specsList,
    specsResults,
    docsList,
    docsResults,
    conversations,
    openDestination,
  ])

  const totalItems = flatItems.length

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

  // Reload recents and drop stale results when Demo Mode or active project changes
  useEffect(() => {
    setRecentOpens(loadRecentOpens(activeRepoPath))
    setSelectedIndex(0)
    setTasksResults([])
    setConversations([])
    setAgentsList(null)
    setSpecsList(null)
    setDocsList(null)
  }, [demoMode, activeRepoPath])

  // Reset on open
  useEffect(() => {
    if (open) {
      setQuery('')
      setActiveCategory('all')
      setSelectedIndex(0)
      setRecentOpens(loadRecentOpens(activeRepoPath))
      setAgentsList(null)
      setSpecsList(null)
      setDocsList(null)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open, activeRepoPath, demoMode])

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
    flatItems[selectedIndex]?.activate()
  }, [flatItems, selectedIndex])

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

  const searching = q !== '' && (
    (showTasks && tasksLoading) ||
    (showRecall && conversationsLoading) ||
    (showAgents && agentsList === null) ||
    (showPlans && specsList === null) ||
    (showFiles && docsList === null)
  )

  const activeChipLabel =
    CATEGORY_CHIPS.find((c) => c.id === activeCategory)?.label ?? 'All'

  const rowCls = (idx: number) =>
    `w-full flex items-center gap-3 px-4 py-2.5 text-sm transition-colors cursor-pointer ${
      idx === selectedIndex
        ? 'bg-blue-500/20 text-blue-900 dark:text-blue-100'
        : 'text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/50'
    }`

  const sectionHeader = (
    label: string,
    accent: string,
    bordered = true,
    rightAction?: React.ReactNode
  ) => (
    <div
      className={`px-4 py-1.5 flex items-center justify-between text-[10px] font-bold uppercase tracking-widest ${accent}${
        bordered ? ' border-t border-slate-200 dark:border-slate-800/50 mt-1 pt-2' : ''
      }`}
    >
      <span>{label}</span>
      {rightAction}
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

  const renderEntry = (entry: VisibleEntry) => {
    const idx = entry.flatIndex
    const sel = idx === selectedIndex

    switch (entry.kind) {
      case 'recent': {
        const r = entry.item
        return (
          <button
            key={`recent-${r.projectKey ?? 'default'}-${r.kind}-${r.id}`}
            type="button"
            data-us-item
            onClick={entry.activate}
            onMouseEnter={() => setSelectedIndex(idx)}
            className={rowCls(idx)}
            data-testid={`recent-item-${r.kind}-${r.id}`}
          >
            <Icon
              name={recentKindIcon(r.kind)}
              className={`text-lg shrink-0 ${sel ? 'text-sky-600 dark:text-sky-400' : 'text-sky-500/60'}`}
            />
            <span className="flex-1 min-w-0 text-left">
              <span className="block truncate">{r.title}</span>
              {r.subtitle && (
                <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
                  {r.subtitle}
                </span>
              )}
            </span>
          </button>
        )
      }

      case 'nav': {
        const n = entry.item
        return (
          <button
            key={n.id}
            type="button"
            data-us-item
            onClick={entry.activate}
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
      }

      case 'action': {
        const a = entry.item
        return (
          <button
            key={a.id}
            type="button"
            data-us-item
            onClick={entry.activate}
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
      }

      case 'template': {
        const t = entry.item
        return (
          <button
            key={t.name}
            type="button"
            data-us-item
            onClick={entry.activate}
            onMouseEnter={() => setSelectedIndex(idx)}
            className={rowCls(idx)}
            data-testid={`template-item-${t.name.toLowerCase().replace(/\s+/g, '-')}`}
          >
            <Icon name={t.icon} className={`text-lg shrink-0 ${sel ? 'text-green-600 dark:text-green-400' : 'text-green-500/60'}`} />
            <span className="flex-1 min-w-0 text-left">
              <span className="block truncate">
                <Highlight text={t.name} query={q} />
              </span>
              {t.description && (
                <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
                  <Highlight text={t.description} query={q} />
                </span>
              )}
            </span>
          </button>
        )
      }

      case 'agent': {
        const a = entry.item
        const name = String(a.name ?? a.id ?? 'agent')
        const status = String(a.status ?? '')
        return (
          <button
            key={`${name}-${entry.index}`}
            type="button"
            data-us-item
            onClick={entry.activate}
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
      }

      case 'task': {
        const t = entry.item
        return (
          <button
            key={t.id}
            type="button"
            data-us-item
            onClick={entry.activate}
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
      }

      case 'plan': {
        const d = entry.item
        const label = extractLabel(d)
        const path = typeof d.path === 'string' && d.path ? d.path : ''
        return (
          <button
            key={`spec-${entry.index}`}
            type="button"
            data-us-item
            onClick={entry.activate}
            onMouseEnter={() => setSelectedIndex(idx)}
            className={rowCls(idx)}
            data-testid={`spec-item-${entry.index}`}
          >
            <Icon name="description" className={`text-lg shrink-0 ${sel ? 'text-amber-600 dark:text-amber-400' : 'text-amber-500/60'}`} />
            <span className="flex-1 min-w-0 text-left">
              <span className="block truncate">
                <Highlight text={label} query={q} />
              </span>
              {path && (
                <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
                  <Highlight text={path} query={q} />
                </span>
              )}
            </span>
          </button>
        )
      }

      case 'file': {
        const f = entry.item
        const label = extractLabel(f)
        const subtitle = typeof f.path === 'string' && f.path
          ? f.path
          : typeof f.snippet === 'string' && f.snippet
            ? f.snippet
            : ''
        return (
          <button
            key={`doc-${entry.index}`}
            type="button"
            data-us-item
            onClick={entry.activate}
            onMouseEnter={() => setSelectedIndex(idx)}
            className={rowCls(idx)}
            data-testid={`doc-item-${entry.index}`}
          >
            <Icon name="folder" className={`text-lg shrink-0 ${sel ? 'text-teal-600 dark:text-teal-400' : 'text-teal-500/60'}`} />
            <span className="flex-1 min-w-0 text-left">
              <span className="block truncate">
                <Highlight text={label} query={q} />
              </span>
              {subtitle && (
                <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
                  <Highlight text={subtitle} query={q} />
                </span>
              )}
            </span>
          </button>
        )
      }

      case 'recall': {
        const c = entry.item
        return (
          <button
            key={c.session_id}
            type="button"
            data-us-item
            onClick={entry.activate}
            onMouseEnter={() => setSelectedIndex(idx)}
            className={rowCls(idx)}
            data-testid={`recall-item-${entry.index}`}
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
      }
    }
  }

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

        {/* Category filter chips */}
        <div
          className="flex flex-wrap items-center gap-1.5 px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/60"
          role="group"
          aria-label="Filter search results by category"
          data-testid="search-filter-chips"
        >
          {CATEGORY_CHIPS.map((chip) => {
            const active = activeCategory === chip.id
            return (
              <button
                key={chip.id}
                type="button"
                aria-pressed={active}
                onClick={() => selectCategory(chip.id)}
                data-testid={`filter-chip-${chip.id}`}
                className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors cursor-pointer ${
                  active
                    ? 'bg-blue-600 text-white border-blue-600 dark:bg-blue-500 dark:border-blue-500'
                    : 'bg-white dark:bg-slate-800/80 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-slate-100'
                }`}
              >
                {chip.label}
              </button>
            )
          })}
        </div>

        {/* Results */}
        <div ref={listRef} className="max-h-96 overflow-y-auto py-2" data-testid="universal-search-list">
          {visibleSections.map((section, idx) => (
            <div key={section.id} data-testid={section.testId}>
              {sectionHeader(
                section.label,
                section.accent,
                idx > 0,
                section.id === 'recent' ? (
                  <button
                    type="button"
                    onClick={handleClearRecent}
                    data-testid="clear-recent-btn"
                    className="normal-case tracking-normal text-[11px] font-medium text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 cursor-pointer"
                  >
                    Clear recent
                  </button>
                ) : undefined
              )}
              {section.entries.map((entry) => renderEntry(entry))}
            </div>
          ))}

          {/* Loading spinners for active remote sections */}
          {q && showAgents && agentsList === null && spinnerRow('Searching agents...', 'agents-loading')}
          {q && showTasks && tasksLoading && tasksResults.length === 0 && spinnerRow('Searching tasks...', 'tasks-loading')}
          {q && showPlans && specsList === null && spinnerRow('Searching plans...', 'specs-loading')}
          {q && showFiles && docsList === null && spinnerRow('Searching files...', 'docs-loading')}
          {q && showRecall && conversationsLoading && conversations.length === 0 && spinnerRow('Searching conversations...', 'recall-loading')}

          {/* Filtered empty state with Clear filters button */}
          {activeCategory !== 'all' && !searching && totalItems === 0 && (
            <div className="px-4 py-6 text-center text-sm text-slate-500 dark:text-slate-400" data-testid="search-status">
              <p>
                {failed
                  ? "Search couldn't load. Try again in a moment."
                  : q
                    ? `No ${activeChipLabel.toLowerCase()} results`
                    : `Type to search ${activeChipLabel.toLowerCase()}.`}
              </p>
              <button
                type="button"
                onClick={() => selectCategory('all')}
                data-testid="clear-filters-btn"
                className="mt-2.5 inline-flex items-center px-3 py-1 rounded-md text-xs font-medium bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer"
              >
                Clear filters
              </button>
            </div>
          )}

          {/* Nothing found, or something could not be reached */}
          {activeCategory === 'all' && q && !searching && (totalItems === 0 || failed) && (
            <div className="px-4 py-6 text-center text-sm text-slate-500 dark:text-slate-400" data-testid="search-status">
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
