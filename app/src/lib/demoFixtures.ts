import type { AgentInfo } from './agentUtils'
import type { ChatModel } from './chatModels'
import type { Task } from './tasks'
import type { Notification } from '../stores/notificationsStore'
import { demoLiveChatPage, demoLiveChats } from './demoLiveChats'

export interface DemoToolApproval {
  id: string
  tool: string
  input: Record<string, unknown>
  status: 'pending' | 'approved' | 'denied'
  created_at: string
}

export interface DemoMemoryItem {
  id: string
  section: string
  text: string
  added_at: string
}

export interface DemoSpec {
  path: string
  filename: string
  title: string
  spec_id: string
  status: 'draft' | 'ready' | 'in-progress' | 'complete'
  created_at: string
  promoted_at: string
  body: string
  task_summary: { total: number; open: number; closed: number }
  acceptance_criteria: Array<{ text: string; checked: boolean }>
  task_ids: string[]
  clear_to_build: boolean
  is_promoted: boolean
}

export interface DemoChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  model?: string
  model_id?: string
  model_label?: string
  execution_providers?: string[]
  toolCalls?: Array<{
    id: string
    tool: string
    input: Record<string, unknown>
    result?: string
    actor?: string
  }>
  timestamp: string
}

export interface DemoChatTab {
  id: string
  name: string
  messages: DemoChatMessage[]
  updatedAt: string
}

interface DemoWorkspaceState {
  nextTaskSeq: number
  nextMemorySeq: number
  nextApprovalSeq: number
  settings: Record<string, unknown>
  tasks: Task[]
  agents: AgentInfo[]
  specs: DemoSpec[]
  memories: DemoMemoryItem[]
  removedMemories: DemoMemoryItem[]
  notifications: Notification[]
  approvals: DemoToolApproval[]
  chatTabs: DemoChatTab[]
  activeTabId: string
}

const DEMO_MODELS: ChatModel[] = [
  { key: 'claude', label: 'Claude', company: 'Anthropic', state: 'ready' },
  { key: 'codex', label: 'Codex', company: 'OpenAI', state: 'ready' },
  { key: 'gemini', label: 'Gemini', company: 'Google', state: 'ready' },
]

const DEMO_MODEL_OPTIONS = {
  claude: {
    default: 'claude-sonnet',
    models: [{ id: 'claude-sonnet', label: 'Claude Sonnet', tier: 'sonnet' }],
  },
  codex: {
    default: 'codex',
    models: [{ id: 'codex', label: 'Codex', tier: 'default' }],
  },
  gemini: {
    default: 'gemini-2.5-pro',
    models: [{ id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', tier: 'pro' }],
  },
}

function createInitialState(): DemoWorkspaceState {
  const nowIso = new Date().toISOString()
  return {
    nextTaskSeq: 5,
    nextMemorySeq: 4,
    nextApprovalSeq: 2,
    settings: {
      onboarded: true,
      os_name: 'yourOS',
      instance_name: 'Demo Workspace',
      instance_mode: 'personal',
      default_chat_model: 'claude',
      mobile_nav_pins: ['chat', 'agents', 'tasks', 'settings', 'more'],
      side_by_side_enabled: false,
      briefing_enabled: true,
      briefing_wrapup_enabled: true,
      briefing_evening_time: '17:30',
      demo_mode: true,
    },
    tasks: [
      {
        id: 'demo-task-1',
        title: 'Prepare launch notes for the companion release',
        status: 'open',
        priority: 'P0',
        created_at: '2026-04-14T15:00:00Z',
        description: 'Summarize key improvements in plain language before shipping.',
        tags: ['release'],
        label_ids: [],
        clear_to_build: true,
      },
      {
        id: 'demo-task-2',
        title: 'Audit webhook retry timing under slow connections',
        status: 'open',
        priority: 'P1',
        created_at: '2026-04-15T10:30:00Z',
        description: 'Verify exponential backoff caps cleanly at 16 seconds.',
        tags: ['reliability'],
        label_ids: [],
        clear_to_build: true,
      },
      {
        id: 'demo-task-3',
        title: 'Refresh onboarding checklist copy',
        status: 'open',
        priority: 'P2',
        created_at: '2026-04-16T09:15:00Z',
        description: 'Keep every setup step short, scannable, and jargon-free.',
        tags: ['docs'],
        label_ids: [],
        clear_to_build: true,
      },
      {
        id: 'demo-task-4',
        title: 'Archive completed Q1 migration logs',
        status: 'closed',
        priority: 'P2',
        created_at: '2026-04-10T11:00:00Z',
        closed_at: '2026-04-13T16:45:00Z',
        closed_reason: 'Completed',
        description: 'Moved logs into compressed storage after verification.',
        tags: ['ops'],
        label_ids: [],
        clear_to_build: true,
      },
    ],
    agents: [
      {
        name: 'release-notes-drafter',
        status: 'running',
        source: 'user',
        model: 'claude-sonnet',
        pid: 41204,
        spawned_at: '2026-04-16T14:00:00Z',
        last_heartbeat_at: nowIso,
        tokens_used: 14200,
        token_limit: 100000,
        token_usage_pct: 14,
        task: 'Draft weekly release summary from merged changes',
        description: 'Draft weekly release summary from merged changes',
        current_step: 'Grouping merged changes into plain-language highlights',
      },
      {
        name: 'dependency-audit',
        status: 'completed',
        source: 'user',
        model: 'codex',
        spawned_at: '2026-04-16T12:10:00Z',
        last_heartbeat_at: '2026-04-16T12:18:00Z',
        tokens_used: 8900,
        token_limit: 100000,
        token_usage_pct: 9,
        badge: 'clean',
        task: 'Check outdated packages and summarize security updates',
        description: 'Check outdated packages and summarize security updates',
        actionable_doc: 'All production packages are up to date with zero critical advisories.',
      },
    ],
    specs: [
      {
        path: 'docs/spec/companion-sync.md',
        filename: 'companion-sync.md',
        title: 'Companion status sync',
        spec_id: 'demo-spec-1',
        status: 'ready',
        created_at: '2026-04-12T09:00:00Z',
        promoted_at: '2026-04-14T11:00:00Z',
        body: '# Companion status sync\n\nKeep tasks, agents, and chat synchronized over an encrypted connection.',
        task_summary: { total: 3, open: 2, closed: 1 },
        acceptance_criteria: [
          { text: 'Tasks refresh automatically when returning to the app', checked: true },
          { text: 'Pending tool approvals show an inline approve or deny card', checked: true },
          { text: 'Offline banner appears cleanly when connection drops', checked: false },
        ],
        task_ids: ['demo-task-1', 'demo-task-2'],
        clear_to_build: true,
        is_promoted: true,
      },
      {
        path: 'docs/spec/weekly-digest.md',
        filename: 'weekly-digest.md',
        title: 'Weekly workspace digest',
        spec_id: 'demo-spec-2',
        status: 'complete',
        created_at: '2026-04-05T08:00:00Z',
        promoted_at: '2026-04-06T10:00:00Z',
        body: '# Weekly workspace digest\n\nDeliver a concise summary of closed tasks, completed agents, and upcoming milestones.',
        task_summary: { total: 2, open: 0, closed: 2 },
        acceptance_criteria: [
          { text: 'Digest lists completed tasks and agent highlights', checked: true },
          { text: 'Digest can be dismissed or reopened at any time', checked: true },
        ],
        task_ids: ['demo-task-4'],
        clear_to_build: true,
        is_promoted: true,
      },
    ],
    memories: [
      {
        id: 'demo-mem-1',
        section: 'Facts',
        text: 'Prefer concise status updates with bullet points',
        added_at: '2026-04-10T09:00:00Z',
      },
      {
        id: 'demo-mem-2',
        section: 'Facts',
        text: 'Keep production releases scheduled on Tuesday mornings',
        added_at: '2026-04-12T14:30:00Z',
      },
      {
        id: 'demo-mem-3',
        section: 'Facts',
        text: 'Summarize pull requests in plain language before merging',
        added_at: '2026-04-15T11:15:00Z',
      },
    ],
    removedMemories: [],
    notifications: [
      {
        id: 'demo-notif-1',
        type: 'agent',
        title: 'Dependency audit finished',
        body: 'All production packages passed with zero critical advisories.',
        action_label: 'View agents',
        action_url: '/agents',
        read: false,
        created_at: '2026-04-16T12:18:00Z',
      },
      {
        id: 'demo-notif-2',
        type: 'spec_complete',
        title: 'Weekly workspace digest ready',
        body: 'Review the completed checklist and launch notes in Specs.',
        action_label: 'Open specs',
        action_url: '/specs',
        read: true,
        created_at: '2026-04-15T17:00:00Z',
      },
    ],
    approvals: [
      {
        id: 'demo-approval-1',
        tool: 'run_command',
        input: { command: 'npm test -- --run' },
        status: 'pending',
        created_at: '2026-04-16T14:05:00Z',
      },
    ],
    chatTabs: [
      {
        id: 'demo-tab-1',
        name: 'Workspace check-in',
        updatedAt: '2026-04-16T14:05:00Z',
        messages: [
          {
            id: 'demo-msg-1',
            role: 'user',
            content: 'Give me a quick status check and run the test suite before we ship.',
            timestamp: '2026-04-16T14:04:00Z',
          },
          {
            id: 'demo-msg-2',
            role: 'assistant',
            model: 'claude',
            model_id: 'claude-sonnet',
            model_label: 'Claude Sonnet',
            execution_providers: ['claude'],
            content:
              'Here is your demo workspace snapshot: 3 open tasks, 1 active agent drafting weekly release notes, and 2 specs tracked. I prepared the test run below and paused for your approval.',
            toolCalls: [
              {
                id: 'demo-tc-1',
                tool: 'list_tasks',
                input: { status: 'open' },
                result: '3 open tasks (1 P0, 1 P1, 1 P2)',
                actor: 'claude',
              },
              {
                id: 'demo-tc-2',
                tool: 'run_command',
                input: { command: 'npm test -- --run' },
                result: '[approval_required tool=run_command approval_id=demo-approval-1]',
                actor: 'claude',
              },
            ],
            timestamp: '2026-04-16T14:05:00Z',
          },
        ],
      },
    ],
    activeTabId: 'demo-tab-1',
  }
}

let state: DemoWorkspaceState = createInitialState()

export function resetDemoFixtures(): void {
  state = createInitialState()
}

function serializeMemoryMarkdown(): string {
  const bySection = new Map<string, DemoMemoryItem[]>()
  for (const item of state.memories) {
    const section = item.section || 'Facts'
    const list = bySection.get(section) ?? []
    list.push(item)
    bySection.set(section, list)
  }

  const lines: string[] = ['# Memory', '']
  for (const [section, items] of bySection.entries()) {
    lines.push(`## ${section}`)
    for (const item of items) {
      lines.push(`- ${item.text} <!-- added ${item.added_at} -->`)
    }
    lines.push('')
  }
  return lines.join('\n')
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function parseBody(init?: RequestInit): Record<string, unknown> {
  if (!init?.body) return {}
  if (typeof init.body === 'string') {
    try {
      const parsed = JSON.parse(init.body)
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {}
    } catch {
      return {}
    }
  }
  return {}
}

function parseUrlPath(rawPath: string): { pathname: string; searchParams: URLSearchParams } {
  try {
    const url = new URL(rawPath, 'https://demo.local')
    let pathname = url.pathname
    if (pathname.startsWith('/api/')) {
      pathname = pathname.slice(4)
    } else if (pathname === '/api') {
      pathname = '/'
    }
    return { pathname, searchParams: url.searchParams }
  } catch {
    return { pathname: rawPath.replace(/^\/api/, '') || '/', searchParams: new URLSearchParams() }
  }
}

function buildDashboardData() {
  const openTasks = state.tasks.filter((t) => t.status !== 'closed')
  const closedTasks = state.tasks.filter((t) => t.status === 'closed')
  const p0 = openTasks.filter((t) => t.priority === 'P0').length
  const p1 = openTasks.filter((t) => t.priority === 'P1').length
  const p2 = openTasks.filter((t) => t.priority === 'P2').length
  return {
    counts: {
      open: openTasks.length,
      closed: closedTasks.length,
      p0,
      p1,
      p2,
    },
    focus: openTasks.slice(0, 3).map((t) => ({
      id: t.id,
      title: t.title,
      priority: t.priority,
    })),
    recent_tasks: state.tasks.slice(0, 5).map((t) => ({
      id: t.id,
      title: t.title,
      priority: t.priority,
    })),
    hay_count: state.memories.length,
    ostk_status: 'demo',
  }
}

export async function handleDemoApiFetch(path: string, init?: RequestInit): Promise<Response> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const { pathname, searchParams } = parseUrlPath(path)
  const body = parseBody(init)

  // Health & session
  if (pathname === '/health') {
    return jsonResponse({ status: 'ok', demo: true, version: '1.0.0' })
  }
  if (pathname === '/remote-access/session') {
    return jsonResponse({
      is_remote: false,
      authenticated: true,
      enabled: true,
      permission: 'control',
      label: 'Demo Workspace',
      demo: true,
    })
  }

  // Settings
  if (pathname === '/settings') {
    if (method === 'PATCH' || method === 'PUT') {
      state.settings = { ...state.settings, ...body }
    }
    return jsonResponse(state.settings)
  }

  // Dashboard & coordination
  if (pathname === '/dashboard') {
    return jsonResponse(buildDashboardData())
  }
  if (pathname === '/dashboard/compounds') {
    return jsonResponse({ top: null, all: [] })
  }
  if (pathname === '/coordination/dashboard') {
    const runningAgents = state.agents.filter((a) => a.status === 'running').length
    const openTasks = state.tasks.filter((t) => t.status !== 'closed').length
    return jsonResponse({
      agents_count: runningAgents,
      tasks_count: openTasks,
      last_sync_at: new Date().toISOString(),
    })
  }

  // Tasks
  if (pathname === '/tasks' && method === 'GET') {
    const statusFilter = searchParams.get('status')
    const filtered = statusFilter
      ? state.tasks.filter((t) => t.status === statusFilter)
      : state.tasks
    return jsonResponse({ tasks: filtered, total: filtered.length })
  }
  if (pathname === '/tasks' && method === 'POST') {
    const title = typeof body.title === 'string' && body.title.trim() ? body.title.trim() : 'Untitled task'
    const priority = typeof body.priority === 'string' && body.priority ? body.priority : 'P1'
    const created: Task = {
      id: `demo-task-${state.nextTaskSeq++}`,
      title,
      status: 'open',
      priority,
      created_at: new Date().toISOString(),
      description: typeof body.description === 'string' ? body.description : '',
      tags: Array.isArray(body.tags) ? body.tags.map(String) : [],
      label_ids: [],
      clear_to_build: true,
    }
    state.tasks = [created, ...state.tasks]
    return jsonResponse(created)
  }
  if (pathname === '/tasks/next') {
    const next = state.tasks.find((t) => t.status !== 'closed')
    return jsonResponse({
      message: next ? `Suggested next task: ${next.title}` : 'All demo tasks are complete.',
    })
  }
  if (pathname === '/tasks/waves/assignments') {
    return jsonResponse({ assignments: {} })
  }
  const taskActionMatch = /^\/tasks\/([^/]+)\/(close|reopen|shelve|unshelve)$/.exec(pathname)
  if (taskActionMatch && method === 'POST') {
    const taskId = decodeURIComponent(taskActionMatch[1])
    const action = taskActionMatch[2]
    const task = state.tasks.find((t) => t.id === taskId)
    if (!task) return jsonResponse({ detail: 'Task not found' }, 404)
    if (action === 'close') {
      task.status = 'closed'
      task.closed_at = new Date().toISOString()
    } else if (action === 'reopen' || action === 'unshelve') {
      task.status = 'open'
      task.closed_at = null
    } else if (action === 'shelve') {
      task.status = 'shelved'
    }
    return jsonResponse(task)
  }
  const taskItemMatch = /^\/tasks\/([^/]+)$/.exec(pathname)
  if (taskItemMatch) {
    const taskId = decodeURIComponent(taskItemMatch[1])
    const idx = state.tasks.findIndex((t) => t.id === taskId)
    if (idx === -1) return jsonResponse({ detail: 'Task not found' }, 404)
    if (method === 'PATCH') {
      const target = state.tasks[idx]
      state.tasks[idx] = {
        ...target,
        ...(typeof body.title === 'string' ? { title: body.title } : {}),
        ...(typeof body.priority === 'string' ? { priority: body.priority } : {}),
        ...(typeof body.status === 'string' ? { status: body.status } : {}),
        ...(typeof body.description === 'string' ? { description: body.description } : {}),
      }
      return jsonResponse(state.tasks[idx])
    }
    if (method === 'DELETE') {
      const [removed] = state.tasks.splice(idx, 1)
      return jsonResponse({ deleted: true, id: removed.id })
    }
    return jsonResponse(state.tasks[idx])
  }

  // Agents
  if (pathname === '/sessions/chats') {
    return jsonResponse(demoLiveChats())
  }
  if (pathname.startsWith('/sessions/chats/')) {
    const page = demoLiveChatPage(decodeURIComponent(pathname.split('/').pop() ?? ''))
    return page ? jsonResponse(page) : jsonResponse({ detail: 'Chat not found' }, 404)
  }
  if (pathname === '/agents' && method === 'GET') {
    return jsonResponse({ agents: state.agents })
  }
  if (pathname === '/agents/templates') {
    return jsonResponse({ templates: [] })
  }
  if (pathname === '/agents/grants') {
    return jsonResponse({ grants: [] })
  }
  if (pathname === '/agents/locks') {
    return jsonResponse({ locks: [] })
  }
  const agentCancelMatch = /^\/agents\/([^/]+)\/(cancel|kill)$/.exec(pathname)
  if (agentCancelMatch && method === 'POST') {
    const name = decodeURIComponent(agentCancelMatch[1])
    const agent = state.agents.find((a) => a.name === name)
    if (!agent) return jsonResponse({ detail: 'Agent not found' }, 404)
    agent.status = 'cancelled'
    return jsonResponse(agent)
  }
  const agentDeleteMatch = /^\/agents\/([^/]+)$/.exec(pathname)
  if (agentDeleteMatch && method === 'DELETE') {
    const name = decodeURIComponent(agentDeleteMatch[1])
    state.agents = state.agents.filter((a) => a.name !== name)
    return jsonResponse({ deleted: true, name })
  }

  // Specs
  if (pathname === '/specs' && method === 'GET') {
    return jsonResponse({ docs: state.specs })
  }
  if (pathname.startsWith('/specs/') && method === 'PATCH') {
    return jsonResponse({ ok: true })
  }
  if (pathname.startsWith('/specs/') && method === 'DELETE') {
    const targetPath = decodeURIComponent(pathname.slice('/specs/'.length))
    state.specs = state.specs.filter((s) => s.path !== targetPath)
    return jsonResponse({ deleted: true })
  }

  // Chat models
  if (pathname === '/chat/models') {
    return jsonResponse({ models: DEMO_MODELS, options: DEMO_MODEL_OPTIONS })
  }

  // Chat history
  if (pathname === '/chat/history') {
    if (method === 'PUT' || method === 'POST') {
      if (Array.isArray(body.tabs)) {
        state.chatTabs = body.tabs as DemoChatTab[]
      }
      if (typeof body.active_tab_id === 'string') {
        state.activeTabId = body.active_tab_id
      }
      return jsonResponse({ ok: true })
    }
    if (method === 'DELETE') {
      state.chatTabs = [
        {
          id: 'demo-tab-fresh',
          name: 'New Chat',
          messages: [],
          updatedAt: new Date().toISOString(),
        },
      ]
      state.activeTabId = 'demo-tab-fresh'
      return jsonResponse({ ok: true })
    }
    return jsonResponse({
      tabs: state.chatTabs,
      active_tab_id: state.activeTabId,
    })
  }
  const deleteTabMatch = /^\/chat\/history\/tabs\/([^/]+)$/.exec(pathname)
  if (deleteTabMatch && method === 'DELETE') {
    const tabId = decodeURIComponent(deleteTabMatch[1])
    state.chatTabs = state.chatTabs.filter((t) => t.id !== tabId)
    return jsonResponse({ ok: true })
  }

  // Tool approvals
  if (pathname === '/chat/tool-approvals' && method === 'GET') {
    return jsonResponse({ approvals: state.approvals })
  }
  const approvalActionMatch = /^\/chat\/tool-approvals\/([^/]+)\/(approve|deny)$/.exec(pathname)
  if (approvalActionMatch && method === 'POST') {
    const approvalId = decodeURIComponent(approvalActionMatch[1])
    const action = approvalActionMatch[2]
    const approval = state.approvals.find((a) => a.id === approvalId)
    if (!approval) {
      return jsonResponse({ detail: 'Approval request not found' }, 404)
    }
    if (approval.status !== 'pending') {
      return jsonResponse({ detail: 'Approval request was already decided' }, 409)
    }
    approval.status = action === 'approve' ? 'approved' : 'denied'
    return jsonResponse({ ok: true, id: approval.id, status: approval.status })
  }

  // Memory (/api/memory* and /api/chat/memory*)
  if (pathname === '/memory/count') {
    return jsonResponse({ bullet_count: state.memories.length, file_exists: true })
  }
  if (pathname === '/memory' || pathname === '/chat/memory') {
    if (method === 'POST') {
      const text = typeof body.text === 'string' ? body.text.trim() : ''
      const section = typeof body.section === 'string' && body.section.trim() ? body.section.trim() : 'Facts'
      if (!text) return jsonResponse({ detail: 'Memory text is required' }, 400)
      const item: DemoMemoryItem = {
        id: `demo-mem-${state.nextMemorySeq++}`,
        section,
        text,
        added_at: new Date().toISOString(),
      }
      state.memories = [...state.memories, item]
      return jsonResponse({
        ok: true,
        item,
        content: serializeMemoryMarkdown(),
        bullet_count: state.memories.length,
      })
    }
    return jsonResponse({
      content: serializeMemoryMarkdown(),
      items: state.memories,
      bullet_count: state.memories.length,
      file_exists: true,
    })
  }
  if (pathname === '/memory/bullet' && method === 'POST') {
    const text = typeof body.text === 'string' ? body.text.trim() : ''
    const section = typeof body.section === 'string' && body.section.trim() ? body.section.trim() : 'Facts'
    if (!text) return jsonResponse({ detail: 'Memory text is required' }, 400)
    const item: DemoMemoryItem = {
      id: `demo-mem-${state.nextMemorySeq++}`,
      section,
      text,
      added_at: new Date().toISOString(),
    }
    state.memories = [...state.memories, item]
    return jsonResponse({
      ok: true,
      item,
      content: serializeMemoryMarkdown(),
      bullet_count: state.memories.length,
    })
  }
  if (pathname === '/memory/user/remove-bullet' && method === 'POST') {
    const bulletText = typeof body.bullet_text === 'string' ? body.bullet_text.trim() : ''
    const idx = state.memories.findIndex((m) => m.text === bulletText)
    if (idx === -1) return jsonResponse({ detail: 'Memory item not found' }, 404)
    const [removed] = state.memories.splice(idx, 1)
    state.removedMemories.push(removed)
    return jsonResponse({
      ok: true,
      removed,
      content: serializeMemoryMarkdown(),
      bullet_count: state.memories.length,
    })
  }
  if (pathname === '/memory/restore' && method === 'POST') {
    const last = state.removedMemories.pop()
    if (!last) return jsonResponse({ detail: 'Nothing to restore' }, 404)
    state.memories = [...state.memories, last]
    return jsonResponse({
      ok: true,
      restored: last,
      content: serializeMemoryMarkdown(),
      bullet_count: state.memories.length,
    })
  }
  const memoryDeleteMatch = /^\/(?:chat\/)?memory\/([^/]+)$/.exec(pathname)
  if (memoryDeleteMatch && method === 'DELETE') {
    const idOrText = decodeURIComponent(memoryDeleteMatch[1])
    const idx = state.memories.findIndex((m) => m.id === idOrText || m.text === idOrText)
    if (idx === -1) return jsonResponse({ detail: 'Memory item not found' }, 404)
    const [removed] = state.memories.splice(idx, 1)
    state.removedMemories.push(removed)
    return jsonResponse({
      ok: true,
      removed,
      content: serializeMemoryMarkdown(),
      bullet_count: state.memories.length,
    })
  }

  // Notifications
  if (pathname === '/notifications' && method === 'GET') {
    return jsonResponse(state.notifications)
  }
  if (pathname === '/notifications/read' && method === 'POST') {
    state.notifications = state.notifications.map((n) => ({ ...n, read: true }))
    return jsonResponse({ ok: true })
  }
  const notifReadMatch = /^\/notifications\/([^/]+)\/read$/.exec(pathname)
  if (notifReadMatch && method === 'POST') {
    const notifId = decodeURIComponent(notifReadMatch[1])
    state.notifications = state.notifications.map((n) =>
      n.id === notifId ? { ...n, read: true } : n,
    )
    return jsonResponse({ ok: true })
  }

  // Time
  if (pathname.startsWith('/time/estimate/')) {
    return jsonResponse({ estimate_sec: 4 })
  }
  if (pathname === '/time' || pathname.startsWith('/time/')) {
    return jsonResponse({ now: new Date().toISOString(), estimate_sec: 4 })
  }

  // Safe fallback for any other route while in Demo Mode
  return jsonResponse({ ok: true, demo: true })
}

function resolveProviderFromModel(model: string): {
  provider: 'claude' | 'codex' | 'gemini'
  modelId: string
  modelLabel: string
} {
  const normalized = (model || '').trim().toLowerCase()
  if (normalized.includes('codex') || normalized.includes('gpt')) {
    return { provider: 'codex', modelId: 'codex', modelLabel: 'Codex' }
  }
  if (normalized.includes('gemini')) {
    return { provider: 'gemini', modelId: 'gemini-2.5-pro', modelLabel: 'Gemini 2.5 Pro' }
  }
  return { provider: 'claude', modelId: 'claude-sonnet', modelLabel: 'Claude Sonnet' }
}

const ACTION_INTENT_RE = /\b(run|execute|edit|write|commit|deploy|delete|command|test)\b/i

export function createDemoChatTurn(
  prompt: string,
  model: string,
  onEvent: (ev: Record<string, unknown>) => void,
): () => void {
  const timers: Array<ReturnType<typeof setTimeout>> = []
  let cancelled = false

  const emit = (delayMs: number, event: Record<string, unknown>) => {
    const timer = setTimeout(() => {
      if (!cancelled) {
        onEvent(event)
      }
    }, delayMs)
    timers.push(timer)
  }

  const { provider, modelId, modelLabel } = resolveProviderFromModel(model)
  const trimmedPrompt = prompt.trim()
  const needsApproval = ACTION_INTENT_RE.test(trimmedPrompt)
  const toolCallId = `demo-call-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`

  emit(10, { type: 'thinking' })
  emit(30, {
    type: 'model_label',
    provider,
    model_id: modelId,
    model_label: modelLabel,
    data: provider,
  })

  if (needsApproval) {
    const approvalId = `demo-approval-${state.nextApprovalSeq++}`
    const command = trimmedPrompt.toLowerCase().includes('test')
      ? 'npm test -- --run'
      : 'git status --short'
    state.approvals = [
      ...state.approvals,
      {
        id: approvalId,
        tool: 'run_command',
        input: { command },
        status: 'pending',
        created_at: new Date().toISOString(),
      },
    ]

    emit(70, {
      type: 'tool_use',
      data: {
        id: toolCallId,
        tool: 'run_command',
        input: { command },
        actor: provider,
      },
    })
    emit(140, {
      type: 'tool_result',
      data: {
        id: toolCallId,
        result: `[approval_required tool=run_command approval_id=${approvalId}]`,
        actor: provider,
      },
    })

    const chunks = [
      'I prepared that command in your demo workspace ',
      'and paused for your approval above. ',
      'Tap Approve or Deny to try the interactive tool guard.',
    ]
    chunks.forEach((chunk, i) => {
      emit(210 + i * 50, { type: 'token', data: chunk })
    })
    emit(400, {
      type: 'done',
      execution_providers: [provider],
      usage: { input_tokens: 140, output_tokens: 42 },
    })
  } else {
    const openCount = state.tasks.filter((t) => t.status !== 'closed').length
    const runningCount = state.agents.filter((a) => a.status === 'running').length

    emit(70, {
      type: 'tool_use',
      data: {
        id: toolCallId,
        tool: 'list_tasks',
        input: { status: 'open' },
        actor: provider,
      },
    })
    emit(140, {
      type: 'tool_result',
      data: {
        id: toolCallId,
        result: `${openCount} open tasks, ${runningCount} active agent(s)`,
        actor: provider,
      },
    })

    const chunks = [
      `Demo reply from ${modelLabel}: `,
      `your sample workspace currently has ${openCount} open tasks `,
      `and ${runningCount} active agent running. `,
      'Pair your Mac anytime to chat with your real projects and files.',
    ]
    chunks.forEach((chunk, i) => {
      emit(210 + i * 50, { type: 'token', data: chunk })
    })
    emit(440, {
      type: 'done',
      execution_providers: [provider],
      usage: { input_tokens: 120, output_tokens: 58 },
    })
  }

  return () => {
    cancelled = true
    for (const timer of timers) {
      clearTimeout(timer)
    }
    timers.length = 0
  }
}
