import { createElement } from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import {
  isDemoMode,
  enterDemoMode,
  exitDemoMode,
  resetDemoState,
  subscribeDemoMode,
  demoStorageGuard,
} from './demoMode'
import {
  handleDemoApiFetch,
  createDemoChatTurn,
} from './demoFixtures'
import { DemoModeBanner } from '../components/DemoModeBanner'
import { FALLBACK_CHAT_OPTIONS } from '../components/ChatModelPicker'
import { parseMemoryItems } from '../components/MemoryDrawer'
import { parseApprovalRequest } from '../components/ToolApprovalCard'
import { loadCachedUsage, saveCachedUsage, removeOldUsageCaches } from '../pages/usage/usageCache'

function snapshotLocalStorage(): Record<string, string> {
  const out: Record<string, string> = {}
  for (let i = 0; i < window.localStorage.length; i += 1) {
    const key = window.localStorage.key(i)
    if (key !== null) {
      out[key] = window.localStorage.getItem(key) ?? ''
    }
  }
  return out
}

describe('Demo Mode (strictly in-memory)', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    window.localStorage.clear()
    window.localStorage.setItem('sentinel-user-pref', '{"theme":"dark"}')
    exitDemoMode()
    fetchSpy = vi.spyOn(window, 'fetch').mockImplementation(() => {
      throw new Error('window.fetch must never be called in Demo Mode')
    })
  })

  afterEach(() => {
    exitDemoMode()
    vi.useRealTimers()
    fetchSpy.mockRestore()
  })

  it('tracks enter, exit, and subscribers in memory without touching localStorage or fetch', () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    const seen: boolean[] = []
    const unsub = subscribeDemoMode((active) => seen.push(active))

    expect(isDemoMode()).toBe(false)
    enterDemoMode()
    expect(isDemoMode()).toBe(true)
    exitDemoMode()
    expect(isDemoMode()).toBe(false)
    unsub()

    expect(seen).toEqual([true, false])
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('supports full interactive lifecycle with zero fetch calls and byte-for-byte unchanged localStorage', async () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())

    // 1. Enter Demo Mode
    enterDemoMode()
    expect(isDemoMode()).toBe(true)

    // 2. Check health, session, settings, dashboard, agents, specs, notifications, time
    const healthRes = await handleDemoApiFetch('/api/health')
    expect(healthRes.status).toBe(200)
    expect((await healthRes.json()).status).toBe('ok')

    const sessionRes = await handleDemoApiFetch('/api/remote-access/session')
    expect((await sessionRes.json()).authenticated).toBe(true)

    const settingsRes = await handleDemoApiFetch('/api/settings')
    const settings = await settingsRes.json()
    expect(settings.onboarded).toBe(true)

    const dashRes = await handleDemoApiFetch('/api/dashboard')
    const dash = await dashRes.json()
    expect(dash.counts.open).toBeGreaterThan(0)

    const agentsRes = await handleDemoApiFetch('/api/agents')
    const agentsBody = await agentsRes.json()
    expect(Array.isArray(agentsBody.agents)).toBe(true)
    expect(agentsBody.agents.length).toBeGreaterThanOrEqual(2)

    const specsRes = await handleDemoApiFetch('/api/specs')
    const specsBody = await specsRes.json()
    expect(Array.isArray(specsBody.docs)).toBe(true)
    expect(specsBody.docs.length).toBe(2)

    const notifsRes = await handleDemoApiFetch('/api/notifications')
    const notifs = await notifsRes.json()
    expect(Array.isArray(notifs)).toBe(true)
    expect(notifs.length).toBeGreaterThan(0)

    const timeRes = await handleDemoApiFetch('/api/time/estimate/chat')
    expect(typeof (await timeRes.json()).estimate_sec).toBe('number')

    // 3. Create, complete, reopen, and delete a task in memory
    const tasksBefore = (await (await handleDemoApiFetch('/api/tasks')).json()).tasks
    const createdRes = await handleDemoApiFetch('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ title: 'Review companion release checklist', priority: 'P1' }),
    })
    expect(createdRes.status).toBe(200)
    const createdTask = await createdRes.json()
    expect(createdTask.title).toBe('Review companion release checklist')
    expect(createdTask.status).toBe('open')

    const closeRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}/close?source=user`, {
      method: 'POST',
    })
    expect((await closeRes.json()).status).toBe('closed')

    const reopenRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}/reopen`, {
      method: 'POST',
    })
    expect((await reopenRes.json()).status).toBe('open')

    const delRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}`, {
      method: 'DELETE',
    })
    expect(delRes.status).toBe(200)
    const tasksAfter = (await (await handleDemoApiFetch('/api/tasks')).json()).tasks
    expect(tasksAfter.length).toBe(tasksBefore.length)

    // 4. Approve the interactive pending tool approval card
    const approvalsRes = await handleDemoApiFetch('/api/chat/tool-approvals')
    const approvalsBody = await approvalsRes.json()
    expect(approvalsBody.approvals.length).toBe(1)
    const approvalId = approvalsBody.approvals[0].id
    expect(approvalsBody.approvals[0].status).toBe('pending')

    // Also verify chat history embeds the parseable approval marker for ToolApprovalCard
    const historyBody = await (await handleDemoApiFetch('/api/chat/history')).json()
    const historyToolResult = historyBody.tabs[0].messages
      .flatMap((m: { toolCalls?: Array<{ result?: string }> }) => m.toolCalls ?? [])
      .map((tc: { result?: string }) => parseApprovalRequest(tc.result))
      .find(Boolean)
    expect(historyToolResult?.approvalId).toBe(approvalId)

    const approveRes = await handleDemoApiFetch(`/api/chat/tool-approvals/${approvalId}/approve`, {
      method: 'POST',
    })
    expect(approveRes.status).toBe(200)
    expect((await approveRes.json()).status).toBe('approved')

    // Re-approving an already decided approval returns 409
    const duplicateApprove = await handleDemoApiFetch(
      `/api/chat/tool-approvals/${approvalId}/approve`,
      { method: 'POST' },
    )
    expect(duplicateApprove.status).toBe(409)

    // 5. Add, forget, and restore a memory fact
    const memInitial = await (await handleDemoApiFetch('/api/memory')).json()
    const parsedInitial = parseMemoryItems(memInitial.content)
    expect(parsedInitial.length).toBeGreaterThanOrEqual(2)

    await handleDemoApiFetch('/api/memory/bullet', {
      method: 'POST',
      body: JSON.stringify({ section: 'Facts', text: 'Ship release notes on Tuesdays' }),
    })
    const memAfterAdd = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterAdd.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(true)

    const addedItem = memAfterAdd.find((item) => item.text === 'Ship release notes on Tuesdays')!
    await handleDemoApiFetch('/api/memory/user/remove-bullet', {
      method: 'POST',
      body: JSON.stringify({ bullet_text: addedItem.text, line_index: addedItem.lineIndex }),
    })
    const memAfterForget = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterForget.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(false)

    await handleDemoApiFetch('/api/memory/restore', { method: 'POST' })
    const memAfterRestore = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterRestore.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(true)

    // 6. Check chat models shape
    const modelsBody = await (await handleDemoApiFetch('/api/chat/models')).json()
    expect(modelsBody.models.map((m: { key: string }) => m.key)).toEqual(['claude', 'codex', 'gemini'])

    // 7. Run a streamed demo chat turn (including approval prompt when asking to run a command)
    vi.useFakeTimers()
    const events: Array<Record<string, unknown>> = []
    const cancel = createDemoChatTurn('Please run the test suite', 'claude-sonnet', (ev) => {
      events.push(ev)
    })
    vi.runAllTimers()
    cancel()

    const eventTypes = events.map((e) => e.type)
    expect(eventTypes).toContain('thinking')
    expect(eventTypes).toContain('model_label')
    expect(eventTypes).toContain('tool_use')
    expect(eventTypes).toContain('tool_result')
    expect(eventTypes).toContain('token')
    expect(eventTypes[eventTypes.length - 1]).toBe('done')

    const toolResultEv = events.find((e) => e.type === 'tool_result')
    const toolResultData = toolResultEv?.data as { result?: string } | undefined
    expect(parseApprovalRequest(toolResultData?.result)).not.toBeNull()

    // 8. Exit and re-enter Demo Mode: state resets cleanly
    exitDemoMode()
    expect(isDemoMode()).toBe(false)
    enterDemoMode()
    const approvalsReset = await (await handleDemoApiFetch('/api/chat/tool-approvals')).json()
    expect(approvalsReset.approvals[0].status).toBe('pending')

    // Zero fetch calls and zero localStorage mutations throughout!
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('renders DemoModeBanner as a slim full-width top bar, sets --demo-banner-offset, and exits Demo Mode when Pair your computer is clicked', () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    const onPairMac = vi.fn()
    enterDemoMode()

    const { unmount } = render(createElement(DemoModeBanner, { onPairMac }))
    const banner = screen.getByTestId('demo-mode-banner')
    expect(banner).toHaveTextContent('Demo Mode')
    expect(banner.className).toContain('fixed')
    expect(banner.className).toContain('top-0')
    expect(banner.className).toContain('left-0')
    expect(banner.className).toContain('right-0')
    expect(banner.className).toContain('h-[calc(2rem+env(safe-area-inset-top,0px))]')
    expect(banner.className).toContain('pt-[env(safe-area-inset-top,0px)]')
    expect(document.documentElement.style.getPropertyValue('--demo-banner-offset')).toBe('2rem')

    fireEvent.click(screen.getByTestId('demo-mode-pair-button'))
    expect(isDemoMode()).toBe(false)
    expect(onPairMac).toHaveBeenCalledTimes(1)

    unmount()
    expect(document.documentElement.style.getPropertyValue('--demo-banner-offset')).toBe('')
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('supports denying approvals, cancelling streamed chat turns, and switching demo models', async () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    enterDemoMode()

    // Deny the initial pending approval
    const denyRes = await handleDemoApiFetch('/api/chat/tool-approvals/demo-approval-1/deny', {
      method: 'POST',
    })
    expect(denyRes.status).toBe(200)
    expect((await denyRes.json()).status).toBe('denied')

    // Stream a regular turn with Codex and Gemini 2.5 Pro
    vi.useFakeTimers()
    const codexEvents: Array<Record<string, unknown>> = []
    createDemoChatTurn('Summarize open tasks', 'codex', (ev) => codexEvents.push(ev))
    vi.runAllTimers()
    expect(codexEvents.find((e) => e.type === 'model_label')?.provider).toBe('codex')
    expect(codexEvents[codexEvents.length - 1]?.type).toBe('done')

    // Cancelling immediately suppresses all further events
    const cancelledEvents: Array<Record<string, unknown>> = []
    const cancel = createDemoChatTurn('Check status', 'gemini-2.5-pro', (ev) =>
      cancelledEvents.push(ev),
    )
    cancel()
    vi.runAllTimers()
    expect(cancelledEvents).toHaveLength(0)

    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('never leaks pre-seeded private localStorage data and never reads or writes localStorage in Demo Mode', async () => {
    window.localStorage.setItem(
      'myos-tasks-cache',
      JSON.stringify([{ id: 'priv-1', title: 'PRIVATE_TASK_SECRET' }]),
    )
    window.localStorage.setItem(
      'myos-agents-cache',
      JSON.stringify([{ name: 'PRIVATE_AGENT_SECRET', status: 'running' }]),
    )
    window.localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([{ id: 'priv-m', role: 'user', content: 'PRIVATE_CHAT_SECRET' }]),
    )
    const beforeStorage = JSON.stringify(snapshotLocalStorage())

    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem')
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem')
    const removeItemSpy = vi.spyOn(Storage.prototype, 'removeItem')
    const clearSpy = vi.spyOn(Storage.prototype, 'clear')

    enterDemoMode()
    expect(demoStorageGuard.isBlocked()).toBe(true)
    expect(demoStorageGuard.readLocalStorage('myos-tasks-cache')).toBeNull()
    expect(demoStorageGuard.writeLocalStorage('demo-write-attempt', 'blocked')).toBe(false)
    expect(demoStorageGuard.removeLocalStorage('myos-tasks-cache')).toBe(false)

    const endpoints = [
      '/api/health',
      '/api/remote-access/session',
      '/api/settings',
      '/api/dashboard',
      '/api/dashboard/compounds',
      '/api/coordination/dashboard',
      '/api/tasks',
      '/api/agents',
      '/api/specs',
      '/api/chat/history',
      '/api/chat/models',
      '/api/chat/memory',
      '/api/memory',
      '/api/memory/count',
      '/api/decisions/ledger',
      '/api/decisions/cli-links',
      '/api/upgrade/status',
      '/api/notifications',
      '/api/chat/tool-approvals',
      '/api/time/estimate/chat',
      '/api/sessions/coordination',
      '/api/sessions/digest',
      '/api/locks',
      '/api/my-setup/summary',
      '/api/my-setup/export?format=json',
      '/api/my-setup/export?format=markdown',
      '/api/setup',
      '/api/secrets',
      '/api/secrets/key-status',
      '/api/review-gate/status',
      '/api/agents/release-notes-drafter/review',
      '/api/agents/release-notes-drafter/review/diff',
      '/api/webhooks',
      '/api/secret-proxy/rules',
      '/api/briefing',
      '/api/briefing/wrapup',
      '/api/usage',
      '/api/usage/model-limits',
      '/api/costs?period=week&scope=all',
      '/api/costs/savings?period=week',
      '/api/costs/kernel-cache?period=week',
      '/api/backlog',
      '/api/calendar/auth/status',
      '/api/calendar/events?days=14',
    ]

    const payloads: string[] = []
    for (const endpoint of endpoints) {
      const res = await handleDemoApiFetch(endpoint)
      expect(res.status).toBe(200)
      payloads.push(await res.text())
    }

    vi.useFakeTimers()
    const chatEvents: Array<Record<string, unknown>> = []
    createDemoChatTurn('Show me all my tasks and chats', 'claude-sonnet', (ev) =>
      chatEvents.push(ev),
    )
    vi.runAllTimers()
    payloads.push(JSON.stringify(chatEvents))

    const combined = payloads.join('\n')
    expect(combined).not.toContain('PRIVATE_TASK_SECRET')
    expect(combined).not.toContain('PRIVATE_AGENT_SECRET')
    expect(combined).not.toContain('PRIVATE_CHAT_SECRET')

    // Assert zero localStorage reads/writes WHILE Demo Mode is active
    // (exiting Demo Mode intentionally re-hydrates the user's real preferences from storage).
    expect(getItemSpy).not.toHaveBeenCalled()
    expect(setItemSpy).not.toHaveBeenCalled()
    expect(removeItemSpy).not.toHaveBeenCalled()
    expect(clearSpy).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()

    resetDemoState()
    exitDemoMode()
    expect(demoStorageGuard.isBlocked()).toBe(false)

    // Exiting Demo Mode must never mutate or overwrite pre-seeded storage
    expect(setItemSpy).not.toHaveBeenCalled()
    expect(removeItemSpy).not.toHaveBeenCalled()
    expect(clearSpy).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()

    getItemSpy.mockRestore()
    setItemSpy.mockRestore()
    removeItemSpy.mockRestore()
    clearSpy.mockRestore()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('serves complete realistic shapes for /api/sessions*, /api/locks*, /api/my-setup*, /api/briefing*, /api/usage*, /api/costs*, and /api/backlog*', async () => {
    enterDemoMode()

    // Sessions coordination + digest (exact shapes expected by Sessions.tsx and TodayDigestPanel.tsx)
    const coord = await (await handleDemoApiFetch('/api/sessions/coordination')).json()
    expect(Array.isArray(coord.sessions)).toBe(true)
    expect(coord.sessions.length).toBeGreaterThan(0)
    expect(Array.isArray(coord.locks)).toBe(true)
    expect(Array.isArray(coord.events)).toBe(true)
    expect(Array.isArray(coord.conflicts)).toBe(true)

    const digest = await (await handleDemoApiFetch('/api/sessions/digest')).json()
    expect(Array.isArray(digest.sessions)).toBe(true)
    expect(Array.isArray(digest.closed_tasks_today)).toBe(true)
    expect(typeof digest.generated_at).toBe('string')

    // Locks
    const locks = await (await handleDemoApiFetch('/api/locks')).json()
    expect(Array.isArray(locks.locks)).toBe(true)
    expect(locks.locks.length).toBeGreaterThan(0)

    // My Setup summary + markdown/json exports (exact shapes expected by MySetup.tsx)
    const setupSummary = await (await handleDemoApiFetch('/api/my-setup/summary')).json()
    expect(typeof setupSummary.provider).toBe('string')
    expect(typeof setupSummary.model).toBe('string')
    expect(Array.isArray(setupSummary.connected_tools)).toBe(true)
    expect(typeof setupSummary.connected_tools_count).toBe('number')
    expect(Array.isArray(setupSummary.top_skills)).toBe(true)
    expect(typeof setupSummary.agents_created).toBe('number')
    expect(typeof setupSummary.agentfiles_count).toBe('number')

    const exportMdRes = await handleDemoApiFetch('/api/my-setup/export?format=markdown')
    expect(exportMdRes.status).toBe(200)
    expect(await exportMdRes.text()).toContain('# My AI Setup')

    // Briefing + wrapup + dismiss/undismiss
    const briefing = await (await handleDemoApiFetch('/api/briefing')).json()
    expect(briefing.show).toBe(true)
    expect(typeof briefing.briefing).toBe('string')

    await handleDemoApiFetch('/api/briefing/dismiss', { method: 'POST' })
    expect((await (await handleDemoApiFetch('/api/briefing')).json()).show).toBe(false)

    await handleDemoApiFetch('/api/briefing/undismiss', { method: 'POST' })
    expect((await (await handleDemoApiFetch('/api/briefing')).json()).show).toBe(true)

    const wrapup = await (await handleDemoApiFetch('/api/briefing/wrapup')).json()
    expect(Array.isArray(wrapup.closed_today)).toBe(true)
    expect(Array.isArray(wrapup.carry_over_tasks)).toBe(true)

    // Usage + costs + backlog + secrets
    const usage = await (await handleDemoApiFetch('/api/usage')).json()
    expect(usage.claude.connection_state).toBe('ready')
    expect(usage.gemini.connection_state).toBe('ready')
    expect(usage.codex.connection_state).toBe('ready')
    expect(usage.claude.quota_windows.length).toBeGreaterThanOrEqual(2)
    expect(usage.codex.quota_windows.length).toBeGreaterThanOrEqual(2)
    expect(Array.isArray(usage.claude.model_limits)).toBe(true)
    expect(Array.isArray(usage.gemini.model_limits)).toBe(true)
    expect(Array.isArray(usage.codex.model_limits)).toBe(true)
    expect(usage.claude.model_limits.map((m: { model_id: string }) => m.model_id)).toEqual(
      FALLBACK_CHAT_OPTIONS.claude.models.map((m) => m.id),
    )
    expect(usage.gemini.model_limits.map((m: { model_id: string }) => m.model_id)).toEqual(
      FALLBACK_CHAT_OPTIONS.gemini.models.map((m) => m.id),
    )
    expect(usage.codex.model_limits.map((m: { model_id: string }) => m.model_id)).toEqual(
      FALLBACK_CHAT_OPTIONS.codex.models.map((m) => m.id),
    )

    const modelLimits = await (await handleDemoApiFetch('/api/usage/model-limits')).json()
    expect(typeof modelLimits.ledger_revision).toBe('number')
    expect(modelLimits.claude.quota_windows.length).toBeGreaterThanOrEqual(2)
    expect(modelLimits.claude.model_limits.length).toBe(FALLBACK_CHAT_OPTIONS.claude.models.length)
    expect(modelLimits.gemini.model_limits.length).toBe(FALLBACK_CHAT_OPTIONS.gemini.models.length)
    expect(modelLimits.codex.quota_windows.length).toBeGreaterThanOrEqual(2)
    expect(modelLimits.codex.model_limits.length).toBe(FALLBACK_CHAT_OPTIONS.codex.models.length)

    const costs = await (await handleDemoApiFetch('/api/costs?period=week&scope=all')).json()
    expect(Array.isArray(costs.by_model)).toBe(true)
    expect(Array.isArray(costs.by_date)).toBe(true)
    expect(Array.isArray(costs.by_type)).toBe(true)
    expect(Array.isArray(costs.agents)).toBe(true)

    const backlog = await (await handleDemoApiFetch('/api/backlog')).json()
    expect(Array.isArray(backlog.docs)).toBe(true)
    expect(Array.isArray(backlog.tasks)).toBe(true)

    const secrets = await (await handleDemoApiFetch('/api/secrets/key-status')).json()
    expect(typeof secrets.anthropic).toBe('boolean')

    // usageCache must not touch localStorage in Demo Mode
    const getSpy = vi.spyOn(Storage.prototype, 'getItem')
    const setSpy = vi.spyOn(Storage.prototype, 'setItem')
    const remSpy = vi.spyOn(Storage.prototype, 'removeItem')
    expect(loadCachedUsage('week', 'all')).toBeNull()
    saveCachedUsage('week', 'all', costs)
    removeOldUsageCaches()
    expect(getSpy).not.toHaveBeenCalled()
    expect(setSpy).not.toHaveBeenCalled()
    expect(remSpy).not.toHaveBeenCalled()
    getSpy.mockRestore()
    setSpy.mockRestore()
    remSpy.mockRestore()
  })

  it('supports interactive Demo Mode review gate, inline diff, visual preview data URLs, webhooks, and scoped secret proxy rules', async () => {
    enterDemoMode()

    const status = await (await handleDemoApiFetch('/api/review-gate/status')).json()
    expect(status.enabled).toBe(true)
    expect(status.playwright_available).toBe(true)

    const review = await (await handleDemoApiFetch('/api/agents/keyboard-preview-ui/review')).json()
    expect(review.state).toBe('needs_you')
    const latestRound = review.rounds[review.rounds.length - 1]
    expect(latestRound.requirements.some((r: { result: string }) => r.result === 'cannot_tell')).toBe(true)
    expect(latestRound.previews.length).toBeGreaterThanOrEqual(2)
    for (const preview of latestRound.previews) {
      expect(String(preview.data_url)).toMatch(/^data:image\/png;base64,/)
    }

    const diff = await (
      await handleDemoApiFetch('/api/agents/keyboard-preview-ui/review/diff')
    ).json()
    expect(Array.isArray(diff.files)).toBe(true)
    expect(diff.files.length).toBeGreaterThan(0)
    expect(diff.files[0].hunks.length).toBeGreaterThan(0)
    expect(diff.files[0].path).toBe('src/keyboard/configurator.ts')
    expect(diff.files[0].hunks[0].diff).toContain('calculateTotal(next)')

    const cannotTellReq = latestRound.requirements.find(
      (r: { result: string }) => r.result === 'cannot_tell',
    )
    const confirmRes = await handleDemoApiFetch(
      '/api/agents/keyboard-preview-ui/review/confirm-requirement',
      {
        method: 'POST',
        body: JSON.stringify({
          requirement_id: cannotTellReq.id,
          note: 'Checked mobile screenshot at 390px.',
          head_sha: latestRound.head_sha,
          requirements_hash: latestRound.requirements_hash,
          round_index: review.rounds.length - 1,
          confirm: true,
        }),
      },
    )
    expect(confirmRes.status).toBe(200)
    const confirmedReview = await confirmRes.json()
    expect(confirmedReview.state).toBe('approved')

    // Webhooks CRUD + dry-run test
    const webhooksInitial = await (await handleDemoApiFetch('/api/webhooks')).json()
    expect(Array.isArray(webhooksInitial.webhooks)).toBe(true)
    expect(webhooksInitial.webhooks.length).toBeGreaterThan(0)

    const createdWh = await (
      await handleDemoApiFetch('/api/webhooks', {
        method: 'POST',
        body: JSON.stringify({
          name: 'Release alert',
          source: 'github',
          event_filter: 'workflow_run',
          conclusion_filter: 'failure',
          action: 'create_task',
          confirm: true,
        }),
      })
    ).json()
    expect(createdWh.webhook.name).toBe('Release alert')
    expect(typeof createdWh.secret).toBe('string')
    expect(createdWh.secret.length).toBeGreaterThan(8)

    const testWh = await (
      await handleDemoApiFetch(`/api/webhooks/${createdWh.webhook.id}/test`, { method: 'POST' })
    ).json()
    expect(testWh.dry_run).toBe(true)
    expect(testWh.ok).toBe(true)

    const toggledWh = await (
      await handleDemoApiFetch(`/api/webhooks/${createdWh.webhook.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: false, confirm: true }),
      })
    ).json()
    expect(toggledWh.enabled).toBe(false)

    const deletedWh = await handleDemoApiFetch(`/api/webhooks/${createdWh.webhook.id}`, {
      method: 'DELETE',
    })
    expect(deletedWh.status).toBe(200)

    // Scoped secret proxy rules CRUD + /api/secrets names-only list
    const secretsList = await (await handleDemoApiFetch('/api/secrets')).json()
    expect(secretsList.secrets.map((s: { name: string }) => s.name)).toEqual(
      expect.arrayContaining(['GITHUB_TOKEN', 'SENTRY_AUTH_TOKEN']),
    )

    const rulesInitial = await (await handleDemoApiFetch('/api/secret-proxy/rules')).json()
    expect(Array.isArray(rulesInitial.rules)).toBe(true)
    expect(rulesInitial.rules.length).toBeGreaterThan(0)

    const createdRule = await (
      await handleDemoApiFetch('/api/secret-proxy/rules', {
        method: 'POST',
        body: JSON.stringify({
          name: 'sentry-read',
          secret_name: 'SENTRY_AUTH_TOKEN',
          allowed_hosts: ['sentry.io'],
          allowed_methods: ['GET'],
          inject_header: 'Authorization',
          inject_prefix: 'Bearer ',
          confirm: true,
        }),
      })
    ).json()
    expect(createdRule.rule.name).toBe('sentry-read')

    const toggledRule = await (
      await handleDemoApiFetch(`/api/secret-proxy/rules/${createdRule.rule.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: false, confirm: true }),
      })
    ).json()
    expect(toggledRule.enabled).toBe(false)

    const deletedRule = await handleDemoApiFetch(`/api/secret-proxy/rules/${createdRule.rule.id}`, {
      method: 'DELETE',
    })
    expect(deletedRule.status).toBe(200)

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('serves connected providers, named locks, and populated Recall transcripts in Demo Mode', async () => {
    enterDemoMode()

    // Connected AI providers & import sources
    const backendStatus = await (await handleDemoApiFetch('/api/settings/chat-backend-status')).json()
    expect(backendStatus.claude_code_available).toBe(true)
    expect(backendStatus.gemini_cli_available).toBe(false)
    expect(backendStatus.antigravity).toBe('ready')
    expect(backendStatus.codex_installed).toBe(true)
    expect(backendStatus.codex_signed_in).toBe(true)

    const chatgptStatus = await (await handleDemoApiFetch('/api/chatgpt/status')).json()
    expect(chatgptStatus.state).toBe('ready')

    const geminiStatus = await (await handleDemoApiFetch('/api/gemini/status')).json()
    expect(geminiStatus.available).toBe(true)

    const importSources = await (await handleDemoApiFetch('/api/import/sources')).json()
    expect(importSources.sources).toHaveLength(3)
    for (const src of importSources.sources) {
      expect(src.available).toBe(true)
      expect(src.item_count).toBeGreaterThan(0)
    }

    // Named locks for both Agents (/api/agents/locks) and Sessions (/api/sessions/coordination)
    const locksBody = await (await handleDemoApiFetch('/api/agents/locks')).json()
    expect(locksBody.locks.length).toBeGreaterThan(0)
    for (const lock of locksBody.locks) {
      expect(typeof lock.name).toBe('string')
      expect(lock.name.trim().length).toBeGreaterThan(0)
      expect(typeof lock.holder).toBe('string')
      expect(lock.holder.trim().length).toBeGreaterThan(0)
      expect(typeof lock.lock_name).toBe('string')
      expect(lock.lock_name.trim().length).toBeGreaterThan(0)
    }

    // Recall transcripts list, detail, and search
    const transcriptsBody = await (await handleDemoApiFetch('/api/transcripts')).json()
    expect(transcriptsBody.transcripts.length).toBeGreaterThanOrEqual(3)
    expect(transcriptsBody.total).toBe(transcriptsBody.transcripts.length)

    const firstId = transcriptsBody.transcripts[0].session_id
    const detailBody = await (await handleDemoApiFetch(`/api/transcripts/${firstId}?limit=200`)).json()
    expect(detailBody.session_id).toBe(firstId)
    expect(detailBody.messages.length).toBeGreaterThan(0)

    const filteredBody = await (await handleDemoApiFetch('/api/transcripts?search=keyboard')).json()
    expect(filteredBody.transcripts.length).toBeGreaterThan(0)

    const recallHits = await (await handleDemoApiFetch('/api/search/recall?q=keyboard')).json()
    expect(recallHits.hits.length).toBeGreaterThan(0)

    const taskSearch = await (await handleDemoApiFetch('/api/search?q=keyboard')).json()
    expect(taskSearch.tasks.length).toBeGreaterThan(0)

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('uses fresh relative timestamps, populates /specs/recent, aligns 3 open / 1 closed tasks, and excludes running agents from wrap-up completed list', async () => {
    enterDemoMode()
    const nowMs = Date.now()

    // 1. Running agent spawned_at is ~12 minutes ago (well under 1 hour, never a fixed April 2026 date)
    const agentsBody = await (await handleDemoApiFetch('/api/agents')).json()
    const runningAgent = agentsBody.agents.find((a: { status: string }) => a.status === 'running')
    expect(runningAgent?.name).toBe('keyboard-preview-ui')
    const runningAgeMs = nowMs - Date.parse(runningAgent.spawned_at)
    expect(runningAgeMs).toBeGreaterThanOrEqual(10 * 60_000)
    expect(runningAgeMs).toBeLessThan(60 * 60_000)

    // 2. Running agent current_step does not duplicate session coordination activity
    const coordBody = await (await handleDemoApiFetch('/api/sessions/coordination')).json()
    const agentSession = coordBody.sessions.find((s: { name: string }) => s.name === 'keyboard-preview-ui')
    expect(agentSession).toBeTruthy()
    expect(agentSession.activity).not.toBe(runningAgent.current_step)

    // 3. Wrap-up lists only the 2 genuinely completed agents, never the running agent
    const wrapupBody = await (await handleDemoApiFetch('/api/briefing/wrapup')).json()
    const completedNames = wrapupBody.agent_runs_today.map((a: { name: string }) => a.name)
    expect(completedNames).toEqual(['codex-pricing-review', 'legend-contrast-audit'])
    expect(completedNames).not.toContain('keyboard-preview-ui')

    // 4. Dashboard Recent Specs (/api/specs/recent) returns 2 sample specs with fresh timestamps
    const recentSpecsBody = await (await handleDemoApiFetch('/api/specs/recent')).json()
    expect(recentSpecsBody.docs).toHaveLength(2)
    expect(nowMs - Date.parse(recentSpecsBody.docs[0].created_at)).toBeLessThan(24 * 60 * 60_000)

    // 5. Tasks default GET returns strictly 3 open tasks with compact IDs and closed_count = 1
    const tasksDefault = await (await handleDemoApiFetch('/api/tasks')).json()
    expect(tasksDefault.tasks).toHaveLength(3)
    expect(tasksDefault.tasks.map((t: { id: string }) => t.id)).toEqual(['T-1', 'T-2', 'T-3'])
    expect(tasksDefault.closed_count).toBe(1)

    const tasksAll = await (await handleDemoApiFetch('/api/tasks?include_closed=true')).json()
    expect(tasksAll.tasks).toHaveLength(4)
    const closedTask = tasksAll.tasks.find((t: { status: string }) => t.status === 'closed')
    expect(closedTask?.id).toBe('T-4')
    expect(nowMs - Date.parse(closedTask.closed_at)).toBeLessThan(6 * 60 * 60_000)

    const taskCounts = await (await handleDemoApiFetch('/api/tasks/counts')).json()
    expect(taskCounts).toEqual({ open: 3, closed: 1, total: 4 })

    // 6. Chat approval message omits stale "below" wording and includes a second sample tab
    const historyBody = await (await handleDemoApiFetch('/api/chat/history')).json()
    expect(historyBody.tabs.length).toBeGreaterThanOrEqual(2)
    expect(historyBody.tabs.map((t: { id: string }) => t.id)).toContain('demo-tab-2')
    expect(historyBody.tabs[0].name).toBe('KeyCraft 65 keyboard studio')
    const assistantMsg = historyBody.tabs[0].messages.find((m: { role: string }) => m.role === 'assistant')
    expect(assistantMsg.content).toContain('paused for your approval')
    expect(assistantMsg.content).not.toContain('below')

    // 7. Short crisp titles for live chats (including antigravity, older, and background) and Recall transcripts
    const liveChats = await (await handleDemoApiFetch('/api/sessions/chats')).json()
    expect(liveChats.chats.map((c: { title: string }) => c.title)).toEqual([
      'Build 65% keyboard studio',
      'Review 48-combo pricing math',
      'Audit mobile swatch contrast',
      'Check PBT legend contrast',
      'Tune Web Audio switch clicks',
      'Nightly 48-build matrix check',
    ])
    expect(liveChats.chats.some((c: { source: string }) => c.source === 'antigravity')).toBe(true)
    expect(liveChats.chats.some((c: { source: string }) => c.source === 'gemini-cli')).toBe(false)
    expect(liveChats.chats.some((c: { state: string }) => c.state === 'earlier')).toBe(true)
    expect(liveChats.chats.some((c: { background: boolean }) => c.background === true)).toBe(true)

    const transcripts = await (await handleDemoApiFetch('/api/transcripts')).json()
    expect(transcripts.transcripts.map((t: { friendly_title: string }) => t.friendly_title)).toEqual([
      'KeyCraft 65 keyboard studio',
      'Colorway surcharge & plate reset fix',
      'Keycap legend WCAG contrast audit',
    ])

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('serves unified local and task plans, tracks a plan as a spec, and previews markdown files in Demo Mode', async () => {
    enterDemoMode()

    // 1. GET /specs/plans?include_all=true returns both local repo plans and task plans with markdown bodies
    const plansRes = await (await handleDemoApiFetch('/api/specs/plans?include_all=true')).json()
    expect(Array.isArray(plansRes.plans)).toBe(true)
    expect(Array.isArray(plansRes.task_plans)).toBe(true)
    expect(plansRes.plans.map((p: { path: string }) => p.path)).toEqual([
      'plans/keycraft-65-studio-plan.md',
      'plans/switch-sound-plate-guide-plan.md',
    ])
    expect(plansRes.task_plans.map((p: { path: string }) => p.path)).toEqual([
      'transcripts/plan-101.md',
    ])
    expect(plansRes.plans[0].plan_type).toBe('repo_plan')
    expect(plansRes.plans[0].title).toBe('KeyCraft 65 Custom Keyboard Studio')
    expect(plansRes.plans[0].body).toContain('# KeyCraft 65 Custom Keyboard Studio')
    expect(plansRes.task_plans[0].plan_type).toBe('task_plan')
    expect(plansRes.task_plans[0].task_id).toBe('T-2')
    expect(plansRes.task_plans[0].body).toContain('# Centralized 48-Combination calculateTotal() Fix')

    // 2. POST /specs/from-plan marks the local plan as tracked and adds a new spec to /specs
    const trackedRes = await (
      await handleDemoApiFetch('/api/specs/from-plan', {
        method: 'POST',
        body: JSON.stringify({ plan_path: 'plans/switch-sound-plate-guide-plan.md' }),
      })
    ).json()
    expect(trackedRes.spec_id).toBeTruthy()
    expect(trackedRes.status).toBe('draft')
    expect(trackedRes.title).toBe('Switch Sound & Plate Engraving Guide Plan')

    const plansAfter = await (await handleDemoApiFetch('/api/specs/plans?include_all=true')).json()
    const soundGuidePlan = plansAfter.plans.find(
      (p: { path: string }) => p.path === 'plans/switch-sound-plate-guide-plan.md',
    )
    expect(soundGuidePlan.already_tracked_spec_id).toBe(trackedRes.spec_id)

    const specsAfter = await (await handleDemoApiFetch('/api/specs')).json()
    expect(specsAfter.docs.some((s: { spec_id: string }) => s.spec_id === trackedRes.spec_id)).toBe(true)

    // 3. GET /chat/preview returns valid WorkspaceFilePreview objects for local plans and task plans
    const localPreview = await (
      await handleDemoApiFetch('/api/chat/preview?path=plans%2Fkeycraft-65-studio-plan.md')
    ).json()
    expect(localPreview.kind).toBe('markdown')
    expect(localPreview.name).toBe('keycraft-65-studio-plan.md')
    expect(localPreview.path).toBe('plans/keycraft-65-studio-plan.md')
    expect(localPreview.content).toContain('# KeyCraft 65 Custom Keyboard Studio')
    expect(localPreview.size).toBe(localPreview.content.length)
    expect(localPreview.truncated).toBe(false)

    const taskPreview = await (
      await handleDemoApiFetch('/api/chat/preview?path=transcripts%2Fplan-101.md')
    ).json()
    expect(taskPreview.kind).toBe('markdown')
    expect(taskPreview.name).toBe('plan-101.md')
    expect(taskPreview.path).toBe('transcripts/plan-101.md')
    expect(taskPreview.content).toContain('# Centralized 48-Combination calculateTotal() Fix')
    expect(taskPreview.truncated).toBe(false)

    // 4. Demo tab 2 includes a clickable link to plans/keycraft-65-studio-plan.md
    const historyBody = await (await handleDemoApiFetch('/api/chat/history')).json()
    const tab2 = historyBody.tabs.find((t: { id: string }) => t.id === 'demo-tab-2')
    const tab2Assistant = tab2.messages.find((m: { role: string }) => m.role === 'assistant')
    expect(tab2Assistant.content).toContain('[keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md)')

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('supports Project Decisions ledger list, save, supersede, pin, retire, and resetDemoFixtures', async () => {
    enterDemoMode()

    // 1. Seeded KeyCraft 65 decisions: 2 active (1 pinned) + 1 superseded with pinned ISO dates.
    const initial = await (await handleDemoApiFetch('/api/decisions/ledger')).json()
    expect(initial.active_count).toBe(2)
    expect(initial.superseded_count).toBe(1)
    expect(initial.retired_count).toBe(0)
    expect(initial.history_count).toBe(1)
    expect(initial.active.filter((d: { pinned?: boolean }) => d.pinned)).toHaveLength(1)
    expect(initial.active[0].pinned).toBe(true)
    expect(initial.mirror_path).toContain('DECISIONS.md')
    expect(initial.superseded[0].timestamp).toContain('2026-12-18')
    expect(initial.active.some((d: { timestamp?: string }) => d.timestamp?.includes('2026-12-28'))).toBe(true)

    // 2. Save a new decision.
    const created = await (
      await handleDemoApiFetch('/api/decisions', {
        method: 'POST',
        body: JSON.stringify({
          key: 'Email provider',
          value: 'Use Postmark for custom build receipts',
          reason: 'Higher deliverability',
          source_provider: 'claude',
        }),
      })
    ).json()
    expect(created.ok).toBe(true)
    expect(created.superseded_previous).toBe(false)
    expect(created.decision.normalized_key).toBe('email-provider')

    // 3. Supersede an existing decision by key.
    const superseded = await (
      await handleDemoApiFetch('/api/decisions', {
        method: 'POST',
        body: JSON.stringify({
          key: 'Email provider',
          value: 'Use Resend for custom build receipts',
          source_provider: 'codex',
        }),
      })
    ).json()
    expect(superseded.ok).toBe(true)
    expect(superseded.superseded_previous).toBe(true)
    expect(superseded.previous_value).toBe('Use Postmark for custom build receipts')

    const afterSupersede = await (await handleDemoApiFetch('/api/decisions/ledger')).json()
    expect(afterSupersede.active_count).toBe(3)
    expect(afterSupersede.superseded_count).toBe(2)

    // 4. Pin the new decision.
    const pinRes = await (
      await handleDemoApiFetch('/api/decisions/pin', {
        method: 'POST',
        body: JSON.stringify({ key: 'Email provider', pinned: true }),
      })
    ).json()
    expect(pinRes.ok).toBe(true)
    expect(pinRes.active.some((d: { normalized_key: string; pinned?: boolean }) => d.normalized_key === 'email-provider' && d.pinned)).toBe(true)

    // 5. Retire the decision.
    const retireRes = await (
      await handleDemoApiFetch('/api/decisions/retire', {
        method: 'POST',
        body: JSON.stringify({ key: 'Email provider' }),
      })
    ).json()
    expect(retireRes.ok).toBe(true)
    expect(retireRes.retired_key).toBe('email-provider')
    expect(retireRes.active_count).toBe(2)
    expect(retireRes.history_count).toBe(3)

    // 5b. Undo the retirement restores the previous decision in Demo Mode.
    const undoRes = await (
      await handleDemoApiFetch('/api/decisions/undo', {
        method: 'POST',
        body: JSON.stringify({
          key: 'Email provider',
          expected_current_id: retireRes.retired_id,
          previous_entry: {
            id: superseded.decision.id,
            key: 'Email provider',
            value: 'Use Resend for custom build receipts',
            pinned: true,
            status: 'active',
          },
        }),
      })
    ).json()
    expect(undoRes.ok).toBe(true)
    const afterUndo = await (await handleDemoApiFetch('/api/decisions/ledger')).json()
    expect(afterUndo.active_count).toBe(3)

    // 6. resetDemoFixtures restores initial seeded state.
    resetDemoState()
    const reset = await (await handleDemoApiFetch('/api/decisions/ledger')).json()
    expect(reset.active_count).toBe(2)
    expect(reset.superseded_count).toBe(1)
    expect(reset.retired_count).toBe(0)
    expect(reset.history_count).toBe(1)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('serves /api/upgrade/status and interactive /api/decisions/cli-links in Demo Mode', async () => {
    enterDemoMode()

    const upgradeRes = await handleDemoApiFetch('/api/upgrade/status?force=true')
    expect(upgradeRes.status).toBe(200)
    const upgradeBody = await upgradeRes.json()
    expect(upgradeBody.youros.mode).toBe('desktop')
    expect(upgradeBody.youros.check_status).toBe('success')
    expect(upgradeBody.youros.behind).toBe(false)
    expect(upgradeBody.ostk.behind).toBe(false)

    const linksInitial = await (await handleDemoApiFetch('/api/decisions/cli-links')).json()
    expect(linksInitial.repo_root).toBe('/demo/keycraft-65')
    expect(linksInitial.mirror_path).toBe('.ostk/DECISIONS.md')
    expect(linksInitial.display_mirror_path).toBe('.ostk/DECISIONS.md')
    expect(linksInitial.is_portable).toBe(true)
    expect(linksInitial.portability_warning).toBeNull()
    expect(linksInitial.links).toBeUndefined()
    expect(Array.isArray(linksInitial.providers)).toBe(true)
    const findProvider = (
      body: { providers: Array<{ id: string; label: string; filename: string; exists: boolean; linked: boolean; managed_linked: boolean }> },
      filename: string,
    ) => body.providers.find((p) => p.filename === filename)
    expect(findProvider(linksInitial, 'CLAUDE.md')).toMatchObject({
      id: 'claude',
      label: 'Claude Code',
      filename: 'CLAUDE.md',
      linked: true,
    })
    expect(findProvider(linksInitial, 'AGENTS.md')).toMatchObject({
      id: 'codex',
      label: 'Codex',
      filename: 'AGENTS.md',
      linked: false,
    })
    expect(findProvider(linksInitial, 'GEMINI.md')).toMatchObject({
      id: 'gemini',
      label: 'Gemini CLI',
      filename: 'GEMINI.md',
      linked: false,
    })

    const linkAgentsRes = await handleDemoApiFetch('/api/decisions/cli-links', {
      method: 'POST',
      body: JSON.stringify({ target: 'AGENTS.md', action: 'link' }),
    })
    expect(linkAgentsRes.status).toBe(200)
    const linkAgentsBody = await linkAgentsRes.json()
    expect(linkAgentsBody.ok).toBe(true)
    expect(linkAgentsBody.repo_root).toBe('/demo/keycraft-65')
    expect(linkAgentsBody.links).toBeUndefined()
    expect(findProvider(linkAgentsBody, 'AGENTS.md')?.linked).toBe(true)
    expect(findProvider(linkAgentsBody, 'AGENTS.md')?.managed_linked).toBe(true)

    const unlinkClaudeRes = await handleDemoApiFetch('/api/decisions/cli-links', {
      method: 'POST',
      body: JSON.stringify({ target: 'CLAUDE.md', action: 'unlink' }),
    })
    expect(unlinkClaudeRes.status).toBe(200)
    const unlinkClaudeBody = await unlinkClaudeRes.json()
    expect(unlinkClaudeBody.links).toBeUndefined()
    expect(findProvider(unlinkClaudeBody, 'CLAUDE.md')?.linked).toBe(false)

    const invalidTarget = await handleDemoApiFetch('/api/decisions/cli-links', {
      method: 'POST',
      body: JSON.stringify({ target: 'README.md', action: 'link' }),
    })
    expect(invalidTarget.status).toBe(400)

    resetDemoState()
    const linksReset = await (await handleDemoApiFetch('/api/decisions/cli-links')).json()
    expect(findProvider(linksReset, 'CLAUDE.md')?.linked).toBe(true)
    expect(findProvider(linksReset, 'AGENTS.md')?.linked).toBe(false)
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
