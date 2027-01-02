import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { flushSync } from 'react-dom'
import { useInRouterContext, useLocation, useNavigate } from 'react-router-dom'
import ParkedTaskPill, { type ParkedTask } from './ParkedTaskPill'
import TackAutocomplete from './TackAutocomplete'
import Icon from './Icon'
import ConfirmModal from './ConfirmModal'
import { useConfirm } from '../hooks/useConfirm'
import { SwitchNotice } from './SwitchNotice'
import { ClaudeLimitSwitchPrompt } from './ClaudeLimitSwitchPrompt'
import {
  ChatModelPicker,
  CLAUDE_PATHWAY_STORAGE_KEY,
  GEMINI_PATHWAY_STORAGE_KEY,
  claudeTierFromModelId,
  getModelStorageKey,
  isClaudePathway,
  isGeminiPathway,
  isPickerProvider,
  resolveModelDisplayLabel,
  type ClaudePathway,
  type ClaudeTier,
  type GeminiPathway,
} from './ChatModelPicker'
import {
  DEFAULT_CHAT_MODELS,
  describeModel,
  isChatModel,
  modelsForAll,
  useChatModels,
  type ChatModel,
} from '../lib/chatModels'
import { useAppStore } from '../stores/app'
import { useNotificationStore } from '../stores/notifications'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { useMemoryToastStore } from '../stores/memoryToast'
import { useWebSocket, type WSMessage } from '../hooks/useWebSocket'
import { apiFetch } from '../lib/remoteCsrf'
import { getServerOrigin, isNativeIos } from '../lib/serverOrigin'
import { isVoiceCaptureSupported } from '../lib/desktopBridge'
import { isDemoMode, useDemoMode } from '../lib/demoMode'
import { privacyEpoch } from '../lib/privacyEpoch'
import { createDemoChatTurn } from '../lib/demoFixtures'
import { renderMarkdown, renderTextWithMarkdown } from '../lib/markdown'
import { PRReviewCard, type PRReviewData } from './PRReviewCard'
import { formatTime, formatElapsed, formatTokenCount } from '../lib/time'
import { api } from '../lib/api'
import { onClaudeChoice } from '../lib/claudeChoice'
import { claimFollowUp, deniedMessage, followUpMessage, listFollowUps, onApprovalFinished } from '../lib/approvals'
import { ToolApprovalCard, parseApprovalRequest, type ApprovalRequest } from './ToolApprovalCard'
import ChatUsagePill from './ChatUsagePill'
import ChatWorkspacePane, {
  parsePreviewableFilePath,
  type WorkspaceFileTab,
} from './ChatWorkspacePane'
import { bumpAgents, bumpCalendar } from '../lib/sidebarBus'
import {
  isRoadmapToTasksRequest,
  type RoadmapToTasksResponse,
} from '../lib/roadmapChatCommand'
import { isPeerChatIntent } from '../lib/peerChatIntentDetector'
import { PlanBanner } from './PlanBanner'
import { TodoListPanel, LiveTaskPlan, type TaskPlan } from './TodoListPanel'
import FileChangesPanel, { type FileChange } from './FileChangesPanel'
import AttachmentPicker, { type AttachmentFile } from './AttachmentPicker'
import { PeerChatTurnsPicker } from './PeerChatTurnsPicker'
import { StructuredPicker } from './StructuredPicker'
import { InlineTextPrompt } from './InlineTextPrompt'
import SlashCommandPopover from './SlashCommandPopover'
import QuickAddTaskModal from './QuickAddTaskModal'
import SpecWizard from './SpecWizard'
import MemoryDrawer, { type DecisionPrefill } from './MemoryDrawer'
import ReceiptsPill, { type ReceiptsStatus } from './ReceiptsPill'
import { copyTextToClipboard } from '../lib/clipboard'
import { createSlashCommands, filterCommands } from '../lib/slashCommands'
import { ChatSessionsBar, type ChatSessionItem } from './ChatSessionsBar'
import { ChatList, formatDisplayTitle } from './ChatList'
import LiveChatView, { type AntigravityArtifact } from './LiveChatView'
import MobileChatTopBar from './MobileChatTopBar'
import MobileChatsDrawer from './MobileChatsDrawer'
import MobileChatFiles from './MobileChatFiles'
import { PlanCard } from './NativeChatWork'
import { useEdgeSwipe } from '../hooks/useEdgeSwipe'
import { useLiveChats } from '../hooks/useLiveChats'
import { useOlderChats } from '../hooks/useOlderChats'
import type { LiveChat, LiveChatMessage, LiveChatPage, Provider } from '../lib/liveChats'
import { buildContinuedChatDraft, type ContinuedFromMeta } from '../lib/continueChat'
import type { ModelLimitsResponse } from '../pages/usage/types'
import { useMobileKeyboardOpen } from '../hooks/useMobileKeyboardOpen'

// Local cache key. The server is the source of truth for chat history.
// We still mirror to localStorage so the very first paint after a hard
// refresh shows messages instantly while the server fetch is in flight.
// Remote / native iOS pairings namespace the cache by Mac origin so messages
// from Mac A can never load on or be uploaded to Mac B.
const CHAT_CACHE_KEY = 'myos-chat-messages'
const CHAT_CACHE_PREFIX = 'myos-chat-messages:'

function getActiveChatCacheOrigin(): string | null {
  const nativeOrigin = getServerOrigin()
  if (nativeOrigin) return nativeOrigin
  if (isNativeIos()) return null
  return 'local'
}

function getChatCacheKeyForOrigin(origin: string): string {
  return origin === 'local' ? CHAT_CACHE_KEY : `${CHAT_CACHE_PREFIX}${origin}`
}

function clearAllChatCacheKeys(): void {
  if (isDemoMode() || typeof localStorage === 'undefined') return
  try {
    const keysToRemove: string[] = [CHAT_CACHE_KEY]
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i)
      if (key && key.startsWith(CHAT_CACHE_PREFIX)) {
        keysToRemove.push(key)
      }
    }
    for (const key of keysToRemove) {
      localStorage.removeItem(key)
    }
  } catch {
    // ignore storage access errors
  }
}

// localStorage key for the id of the most recent feature-live notification
// the All pill has already pulsed for. Prevents the pulse from re-firing
// on every ChatPanel mount after the feature has already landed.
const ALL_PILL_PULSE_KEY = 'myos-ephemeral-all-pill-pulsed-for'

// How long the All pill pulses + shows the "New" badge after a Build-it
// landing. 5 seconds matches the auto-dismiss window of the toast.
const ALL_PILL_PULSE_MS = 5000

// Demo Mode safe storage wrappers: never touch localStorage or sessionStorage while Demo Mode is active.
function safeChatLsGet(key: string): string | null {
  if (isDemoMode() || typeof localStorage === 'undefined') return null
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function safeChatLsSet(key: string, value: string): void {
  if (isDemoMode() || typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(key, value)
  } catch {
    // ignore quota or storage access errors
  }
}

function safeChatLsRemove(key: string): void {
  if (isDemoMode() || typeof localStorage === 'undefined') return
  try {
    localStorage.removeItem(key)
  } catch {
    // ignore storage access errors
  }
}

function safeChatSsGet(key: string): string | null {
  if (isDemoMode() || typeof sessionStorage === 'undefined') return null
  try {
    return sessionStorage.getItem(key)
  } catch {
    return null
  }
}

function safeChatSsSet(key: string, value: string): void {
  if (isDemoMode() || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.setItem(key, value)
  } catch {
    // ignore storage access errors
  }
}

function safeChatSsRemove(key: string): void {
  if (isDemoMode() || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.removeItem(key)
  } catch {
    // ignore storage access errors
  }
}

interface ComposerDraftEntry {
  text: string
  images: string[]
  attachment: AttachmentFile | null
}

// Per-origin store for unsent chat drafts (text, pictures, and file attachment)
// so switching chats or leaving Chat for another page keeps unsent work intact.
// Tied to a lightweight epoch marker in localStorage so clearing site data (or
// test resets) starts clean without stale drafts bleeding across sessions.
const COMPOSER_DRAFT_EPOCH_KEY = 'myos-chat-draft-epoch'
const COMPOSER_DRAFT_SS_PREFIX = 'myos-chat-drafts:'
const MAX_STORED_DRAFT_TABS = 40
const COMPOSER_DRAFT_MIRROR_DEBOUNCE_MS = 400
let composerDraftEpoch: string | null = null
const composerDraftsByOrigin = new Map<string, Record<string, ComposerDraftEntry>>()
const demoComposerDrafts: Record<string, ComposerDraftEntry> = {}
let pendingDraftMirrorTimer: ReturnType<typeof setTimeout> | null = null
let pendingDraftMirrorArgs: { origin: string; bucket: Record<string, ComposerDraftEntry> } | null = null

function cancelPendingDraftMirror(): void {
  if (pendingDraftMirrorTimer !== null) {
    clearTimeout(pendingDraftMirrorTimer)
    pendingDraftMirrorTimer = null
  }
  pendingDraftMirrorArgs = null
}

function areDraftImagesEqual(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false
  }
  return true
}

function areDraftAttachmentsEqual(
  a: AttachmentFile | null,
  b: AttachmentFile | null,
): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return a.id === b.id && a.name === b.name && a.source === b.source
}

function isValidAttachmentFile(value: unknown): value is AttachmentFile {
  if (!value || typeof value !== 'object') return false
  const rec = value as Record<string, unknown>
  return (
    typeof rec.id === 'string' &&
    typeof rec.name === 'string' &&
    (rec.source === 'agent' || rec.source === 'upload' || rec.source === 'drive')
  )
}

function getComposerDraftBucket(): { origin: string | null; bucket: Record<string, ComposerDraftEntry> } {
  if (isDemoMode()) {
    return { origin: null, bucket: demoComposerDrafts }
  }
  const origin = getActiveChatCacheOrigin()
  if (!origin) {
    return { origin: null, bucket: {} }
  }
  const storedEpoch = safeChatLsGet(COMPOSER_DRAFT_EPOCH_KEY)
  if (!storedEpoch) {
    cancelPendingDraftMirror()
    composerDraftsByOrigin.clear()
    composerDraftEpoch = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    safeChatLsSet(COMPOSER_DRAFT_EPOCH_KEY, composerDraftEpoch)
    safeChatSsRemove(`${COMPOSER_DRAFT_SS_PREFIX}${origin}`)
  } else if (composerDraftEpoch !== storedEpoch) {
    cancelPendingDraftMirror()
    composerDraftEpoch = storedEpoch
    composerDraftsByOrigin.clear()
    const raw = safeChatSsGet(`${COMPOSER_DRAFT_SS_PREFIX}${origin}`)
    if (raw) {
      try {
        const parsed = JSON.parse(raw) as Record<string, unknown>
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          const restored: Record<string, ComposerDraftEntry> = {}
          for (const [tabId, val] of Object.entries(parsed)) {
            if (!val || typeof val !== 'object') continue
            const rec = val as Record<string, unknown>
            const text = typeof rec.text === 'string' ? rec.text : ''
            const images = Array.isArray(rec.images)
              ? rec.images.filter((img): img is string => typeof img === 'string').slice(0, MAX_PENDING_IMAGES)
              : []
            const attachment = isValidAttachmentFile(rec.attachment) ? rec.attachment : null
            if (text || images.length > 0 || attachment) {
              restored[tabId] = { text, images, attachment }
            }
          }
          composerDraftsByOrigin.set(origin, restored)
        }
      } catch {
        // Ignore corrupted sessionStorage payload.
      }
    }
  }
  let bucket = composerDraftsByOrigin.get(origin)
  if (!bucket) {
    bucket = {}
    composerDraftsByOrigin.set(origin, bucket)
  }
  return { origin, bucket }
}

function mirrorComposerDraftsToSessionStorage(
  origin: string | null,
  bucket: Record<string, ComposerDraftEntry>,
): void {
  if (!origin || isDemoMode()) return
  if (Object.keys(bucket).length === 0) {
    safeChatSsRemove(`${COMPOSER_DRAFT_SS_PREFIX}${origin}`)
    return
  }
  // Best-effort mirror for tab reloads; full-size images remain in memory even if quota is hit.
  safeChatSsSet(`${COMPOSER_DRAFT_SS_PREFIX}${origin}`, JSON.stringify(bucket))
}

function flushComposerDraftsToSessionStorage(): void {
  const pending = pendingDraftMirrorArgs
  cancelPendingDraftMirror()
  if (pending) {
    mirrorComposerDraftsToSessionStorage(pending.origin, pending.bucket)
  }
}

function scheduleComposerDraftsMirror(
  origin: string | null,
  bucket: Record<string, ComposerDraftEntry>,
): void {
  if (!origin || isDemoMode()) return
  pendingDraftMirrorArgs = { origin, bucket }
  if (pendingDraftMirrorTimer !== null) {
    clearTimeout(pendingDraftMirrorTimer)
  }
  pendingDraftMirrorTimer = setTimeout(() => {
    flushComposerDraftsToSessionStorage()
  }, COMPOSER_DRAFT_MIRROR_DEBOUNCE_MS)
}

function readAllComposerDrafts(): Record<string, ComposerDraftEntry> {
  const { bucket } = getComposerDraftBucket()
  const copy: Record<string, ComposerDraftEntry> = {}
  for (const [tabId, entry] of Object.entries(bucket)) {
    copy[tabId] = { text: entry.text, images: [...entry.images], attachment: entry.attachment }
  }
  return copy
}

function readComposerDraft(tabId: string): ComposerDraftEntry | null {
  if (!tabId) return null
  const { bucket } = getComposerDraftBucket()
  const entry = bucket[tabId]
  if (!entry) return null
  return { text: entry.text, images: [...entry.images], attachment: entry.attachment }
}

function writeComposerDraft(
  tabId: string,
  entry: ComposerDraftEntry,
  options?: { immediate?: boolean },
): void {
  if (!tabId) return
  const { origin, bucket } = getComposerDraftBucket()
  if (!entry.text && entry.images.length === 0 && !entry.attachment) {
    if (tabId in bucket) {
      delete bucket[tabId]
      cancelPendingDraftMirror()
      mirrorComposerDraftsToSessionStorage(origin, bucket)
    }
    return
  }
  const prev = bucket[tabId]
  const nextImages = entry.images.slice(0, MAX_PENDING_IMAGES)
  const mediaChanged =
    !prev ||
    !areDraftImagesEqual(prev.images, nextImages) ||
    !areDraftAttachmentsEqual(prev.attachment, entry.attachment)
  bucket[tabId] = {
    text: entry.text,
    images: nextImages,
    attachment: entry.attachment,
  }
  const keys = Object.keys(bucket)
  if (keys.length > MAX_STORED_DRAFT_TABS) {
    for (const staleKey of keys.slice(0, keys.length - MAX_STORED_DRAFT_TABS)) {
      if (staleKey !== tabId) delete bucket[staleKey]
    }
  }
  if (options?.immediate || mediaChanged) {
    cancelPendingDraftMirror()
    mirrorComposerDraftsToSessionStorage(origin, bucket)
  } else {
    scheduleComposerDraftsMirror(origin, bucket)
  }
}

function deleteComposerDraft(tabId: string): void {
  if (!tabId) return
  const { origin, bucket } = getComposerDraftBucket()
  if (tabId in bucket) {
    delete bucket[tabId]
    cancelPendingDraftMirror()
    mirrorComposerDraftsToSessionStorage(origin, bucket)
  }
}

function moveComposerDraftKey(oldId: string, newId: string): void {
  if (!oldId || !newId || oldId === newId) return
  const { origin, bucket } = getComposerDraftBucket()
  if (!(oldId in bucket)) return
  bucket[newId] = bucket[oldId]
  delete bucket[oldId]
  cancelPendingDraftMirror()
  mirrorComposerDraftsToSessionStorage(origin, bucket)
}

function clearAllComposerDrafts(): void {
  cancelPendingDraftMirror()
  if (isDemoMode()) {
    for (const key of Object.keys(demoComposerDrafts)) delete demoComposerDrafts[key]
    return
  }
  const origin = getActiveChatCacheOrigin()
  if (origin) {
    composerDraftsByOrigin.delete(origin)
    safeChatSsRemove(`${COMPOSER_DRAFT_SS_PREFIX}${origin}`)
  }
}

type AiConsentCompanyKey = 'anthropic' | 'google' | 'openai'

interface AiConsentProviderInfo {
  companyKey: AiConsentCompanyKey
  companyName: string
  assistantLabel: string
}

const AI_CONSENT_PROVIDERS: Record<string, AiConsentProviderInfo> = {
  claude: { companyKey: 'anthropic', companyName: 'Anthropic', assistantLabel: 'Claude' },
  gemini: { companyKey: 'google', companyName: 'Google', assistantLabel: 'Gemini' },
  codex: { companyKey: 'openai', companyName: 'OpenAI', assistantLabel: 'Codex' },
}

const AI_CONSENT_LS_PREFIX = 'youros_ai_consent_'
const AI_MODEL_MENTION_GLOBAL_RE = /(?:^|\s)@(claude|gemini|codex|all|both|everyone)\b/gi
const AI_SINGLE_MODEL_MENTION_RE = /(?:^|\s)@(claude|gemini|codex)\b/i

function resolveAiConsentProviders(opts: {
  text: string
  modelOverride?: string
  replyTargetModel: string | null
  defaultModel: string
  effectiveSideBySide: boolean
  allModelKeys: string[]
}): AiConsentProviderInfo[] {
  const keys: string[] = []
  const allKeys = opts.allModelKeys.length > 0 ? opts.allModelKeys : ['claude', 'gemini']

  if (opts.modelOverride) {
    keys.push(opts.modelOverride)
  } else {
    let hasExplicitMention = false
    for (const match of opts.text.matchAll(AI_MODEL_MENTION_GLOBAL_RE)) {
      const token = (match[1] ?? '').toLowerCase()
      if (!token) continue
      hasExplicitMention = true
      if (token === 'all' || token === 'both' || token === 'everyone') {
        keys.push(...allKeys)
      } else {
        keys.push(token)
      }
    }

    if (isPeerChatIntent(opts.text)) {
      const peerKeys: string[] = []
      if (/\b(?:claude|anthropic|sonnet|opus|haiku)\b/i.test(opts.text)) peerKeys.push('claude')
      if (/\bgemini\b/i.test(opts.text)) peerKeys.push('gemini')
      if (/\b(?:codex|openai|gpt)\b/i.test(opts.text)) peerKeys.push('codex')
      if (peerKeys.length >= 2) {
        keys.push(...peerKeys)
      } else if (peerKeys.length === 1) {
        keys.push(peerKeys[0], opts.defaultModel)
        if (peerKeys[0] === opts.defaultModel.toLowerCase()) {
          keys.push(...allKeys)
        }
      } else {
        keys.push(...allKeys)
      }
    }

    if (opts.effectiveSideBySide) {
      keys.push(...allKeys)
    } else if (!hasExplicitMention && keys.length === 0) {
      keys.push(opts.replyTargetModel ?? opts.defaultModel)
    }
  }

  const seen = new Set<AiConsentCompanyKey>()
  const providers: AiConsentProviderInfo[] = []
  for (const rawKey of keys) {
    const info = AI_CONSENT_PROVIDERS[rawKey.trim().toLowerCase()]
    if (info && !seen.has(info.companyKey)) {
      seen.add(info.companyKey)
      providers.push(info)
    }
  }
  return providers
}

function formatConsentCompanyList(providers: AiConsentProviderInfo[]): string {
  const names = providers.map((p) => p.companyName)
  if (names.length <= 1) return names[0] ?? 'this AI provider'
  if (names.length === 2) return `${names[0]} and ${names[1]}`
  return `${names.slice(0, -1).join(', ')}, and ${names[names.length - 1]}`
}

interface ChatHistoryPayload {
  tabs: ChatTab[]
  active_tab_id: string
  deleted_tab_ids?: Record<string, string>
  cleared_at?: string
}

const MODEL_COLORS: Record<string, string> = {
  claude: 'text-blue-600 dark:text-blue-400',
  gemini: 'text-emerald-700 dark:text-emerald-400',
  codex: 'text-amber-700 dark:text-amber-400',
}

const ASSISTANT_BUBBLE_FALLBACK =
  'bg-slate-100/80 dark:bg-slate-800/60 border border-slate-200/90 dark:border-slate-700/70'

const ASSISTANT_BUBBLE_STYLES: Record<string, string> = {
  claude:
    'bg-violet-500/[0.07] dark:bg-violet-500/[0.11] border border-violet-500/20 dark:border-violet-400/25',
  gemini:
    'bg-emerald-500/[0.07] dark:bg-emerald-500/[0.11] border border-emerald-500/20 dark:border-emerald-400/25',
  codex:
    'bg-amber-500/[0.08] dark:bg-amber-500/[0.11] border border-amber-500/20 dark:border-amber-400/25',
}

function getAssistantBubbleStyle(provider?: string): string {
  const key = (provider || '').trim().toLowerCase()
  return ASSISTANT_BUBBLE_STYLES[key] ?? ASSISTANT_BUBBLE_FALLBACK
}

const LEGACY_CLAUDE_TIER_MODELS: Record<ClaudeTier, string> = {
  haiku: 'claude-haiku-5-5',
  sonnet: 'claude-sonnet-5-5',
  opus: 'claude-opus-5-5',
}

const PROVIDER_ICON: Record<string, string> = {
  claude: 'auto_awesome',
  codex: 'terminal',
  gemini: 'auto_awesome',
}

function appendExecutionProvider(
  existing: string[] | undefined,
  actor: string | undefined,
): string[] | undefined {
  const normalized = typeof actor === 'string' ? actor.trim().toLowerCase() : ''
  if (!normalized) return existing
  if (existing?.includes(normalized)) return existing
  return [...(existing ?? []), normalized]
}

function mergeExecutionProviders(
  existing: string[] | undefined,
  incoming: string[] | undefined,
): string[] | undefined {
  if (!incoming || incoming.length === 0) return existing
  let next = existing
  for (const item of incoming) {
    next = appendExecutionProvider(next, item)
  }
  return next
}

function formatProviderName(provider: string): string {
  const normalized = (provider || '').trim().toLowerCase()
  if (normalized === 'claude') return 'Claude'
  if (normalized === 'gemini') return 'Gemini'
  if (normalized === 'codex') return 'Codex'
  return (
    describeModel(normalized)?.label ??
    (normalized ? normalized.charAt(0).toUpperCase() + normalized.slice(1) : '')
  )
}

const TOOL_LABELS: Record<string, string> = {
  read_file: 'Read file',
  write_file: 'Write file',
  edit_file: 'Edit file',
  run_command: 'Run command',
  list_directory: 'Browse folder',
  search_files: 'Search files',
  list_tasks: 'List tasks',
  create_task: 'Create task',
  close_task: 'Close task',
  check_agents: 'Check agents',
  spawn_agent: 'Spawn agent',
  web_search: 'Web search',
  web_fetch: 'Read web page',
  git_status: 'Check for changes',
  git_diff: 'Compare changes',
  git_commit: 'Save changes',
  delegate_to_model: 'Delegate to model',
}

const MCP_TOOL_LABELS: Record<string, string> = {
  bash: 'Run command',
  read: 'Read file',
  fs_ops: 'Edit file',
  search: 'Search',
  spawn: 'Spawn agent',
  lock: 'Acquire lock',
  session: 'Session',
  help: 'Get help',
  tack: 'Run tack',
  interact: 'Interact with process',
}

const REACTION_EMOJIS = ['👍', '❤️', '😂', '😮', '🔥', '👎']

interface ToolCall {
  id: string
  tool: string
  input: Record<string, unknown>
  /** Raw partial JSON accumulated from streaming input_json_delta events.
   *  The backend forwards each Anthropic input_json_delta fragment as a
   *  tool_use_delta websocket message. We append the fragment here and
   *  try to parse it into `input` once the JSON becomes well-formed.
   *  Never appended to the bubble's text body; kept solely inside the
   *  collapsed tool pill so the chat never shows raw JSON by default. */
  inputJsonRaw?: string
  result?: string
  isMcp?: boolean
  mcpServer?: string
  /** Provider key that ran this tool call (e.g. "claude", "gemini", "codex"). */
  actor?: string
  /** Originating provider key when this step ran via cross-model delegation. */
  delegatedBy?: string
}

interface Message {
  server_saved?: boolean
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  model?: string
  /** Explicit model ID stamped at send / model_label time so switching the
   *  picker later never retroactively rewrites older message labels. */
  model_id?: string
  /** Resolved human-readable model label stamped for this message. */
  model_label?: string
  /** Unique provider keys that executed tools during this turn. */
  execution_providers?: string[]
  toolCalls?: ToolCall[]
  replyTo?: string
  /** thread_id is the id of the root message that started this thread.
   *  null / undefined means the message lives in the root conversation. */
  thread_id?: string | null
  gifUrl?: string
  imageUrl?: string
  imageUrls?: string[]
  images?: string[]
  reactions?: Record<string, number>
  /** True when this bubble is rendering a WebSocket-level error. The UI
   *  shows an inline Retry button that re-sends the last user turn so
   *  the user never has to re-type their question after a mid-turn
   *  socket drop. */
  isError?: boolean
  /** Set when a provider usage limit stopped this reply (L2). */
  usageLimitNotice?: string
  /** Shown as a small line instead of the full text, for messages the app wrote. */
  note?: string
  /** What a failed action printed. Shown here, never sent on as something the assistant said. */
  detail?: string
  /** Set when the backend receipts gate detected a completion claim ("done",
   *  "fixed", etc.) with no supporting evidence. Rendered as a yellow warning
   *  strip pinned below the bubble. */
  receiptsWarning?: string
  /** Receipts gate status from the new receipts_check event (→1534).
   *  "missing" → amber pill, "present" → green pill, undefined → nothing. */
  receiptsStatus?: ReceiptsStatus
  /** Turn UUID from the backend audit trail. Present on assistant turns that
   *  wrote files so the FileChangesPanel can call undo endpoints. */
  turn_id?: string
  /** File changes recorded during this turn. Non-empty only on turns where the
   *  model wrote files tracked by the ostk gen_table. */
  fileChanges?: FileChange[]
  /** ISO timestamp of when this message was created, used for →1734 bubble timestamps. */
  timestamp?: string
  /** Structured PR review payload from the pr_review WebSocket message type. */
  prReview?: PRReviewData
}

interface GiphyResult {
  id: string
  url: string
  preview: string
  title: string
}

// Older clients omitted the assistant ID. Keep the browser bubble (and
// its reactions) when the only other reply in that turn is its server copy.
// Never hide a message that another thread or reply points to.
function reconcileLegacyReplies(messages: Message[]): Message[] {
  const referenced = new Set(messages.flatMap(m => [m.replyTo, m.thread_id]))
  return messages.filter((msg, i) => {
    if (!msg.server_saved || !msg.id?.startsWith('srv-') || msg.role !== 'assistant' ||
        !msg.content || !msg.model || referenced.has(msg.id)) return true
    const before = messages[i - 1]
    const after = messages[i + 1]
    const client = before?.role === 'user' ? after : before
    const start = client === after ? i - 1 : i - 2
    if (messages[start]?.role !== 'user' || messages[start + 3]?.role === 'assistant') return true
    return !(client?.role === 'assistant' && !client.server_saved &&
      client.model === msg.model && client.content === msg.content &&
      (client.thread_id ?? null) === (msg.thread_id ?? null))
  })
}

function removeMessages(tab: ChatTab, removed: Message[]): ChatTab {
  const deleted = { ...tab.deleted_message_ids }
  const now = new Date().toISOString()
  for (const m of removed) if (m.id) deleted[m.id] = now
  return { ...tab, updatedAt: now, deleted_message_ids: deleted,
    messages: tab.messages.filter(m => !Object.hasOwn(deleted, m.id)) }
}

export interface ChatTab {
  deleted_message_ids?: Record<string, string>
  id: string
  name: string
  messages: Message[]
  /** ISO timestamp of the last message or tab creation. Used to prune old tabs. */
  updatedAt?: string
  /** Server-managed monotonic version used to avoid clobbering newer metadata on another device. */
  revision?: number
  /** When true, the conversation is hidden from the main list but preserved in history. */
  archived?: boolean
  /** Metadata set when this chat was continued from an outside AI app. */
  continued_from?: ContinuedFromMeta | null
}

function normalizeMessageMetadata(msg: Message): Message {
  const raw = msg as Message & {
    modelId?: string
    modelLabel?: string
    executionProviders?: string[]
  }
  const normalizedModel =
    typeof raw.model === 'string' && raw.model.trim()
      ? raw.model.trim().toLowerCase()
      : raw.model
  const model_id = raw.model_id ?? raw.modelId
  const model_label = raw.model_label ?? raw.modelLabel
  const rawExec = raw.execution_providers ?? raw.executionProviders
  const execution_providers = Array.isArray(rawExec)
    ? Array.from(
        new Set(
          rawExec
            .map((p) => (typeof p === 'string' ? p.trim().toLowerCase() : ''))
            .filter(Boolean),
        ),
      )
    : undefined
  const hasLegacyKeys =
    'modelId' in raw || 'modelLabel' in raw || 'executionProviders' in raw
  if (
    !hasLegacyKeys &&
    normalizedModel === raw.model &&
    execution_providers === raw.execution_providers
  ) {
    return msg
  }
  const cleaned: Message = {
    ...msg,
    ...(normalizedModel !== undefined ? { model: normalizedModel } : {}),
    ...(model_id ? { model_id } : {}),
    ...(model_label ? { model_label } : {}),
    ...(execution_providers && execution_providers.length > 0
      ? { execution_providers }
      : {}),
  }
  delete (cleaned as unknown as Record<string, unknown>).modelId
  delete (cleaned as unknown as Record<string, unknown>).modelLabel
  delete (cleaned as unknown as Record<string, unknown>).executionProviders
  return cleaned
}

function normalizeMessages(messages: Message[]): Message[] {
  return reconcileLegacyReplies(messages.map(normalizeMessageMetadata))
}

function getMessageImages(msg: Pick<Message, 'imageUrl' | 'imageUrls'>): string[] {
  if (msg.imageUrls && msg.imageUrls.length > 0) return msg.imageUrls
  return msg.imageUrl ? [msg.imageUrl] : []
}

function isInlineBase64Image(value: unknown): boolean {
  if (typeof value !== 'string') return true
  const trimmed = value.trim()
  return trimmed.startsWith('data:') || trimmed.length > 4096
}

function stripMessageImages(msg: Message): Message {
  const rawImages = Array.isArray(msg.images) ? msg.images : undefined
  const hasInlineImages = Boolean(rawImages?.some(isInlineBase64Image))
  if (!msg.imageUrl && !msg.imageUrls?.length && !hasInlineImages) return msg
  const keptImages = rawImages ? rawImages.filter((item) => !isInlineBase64Image(item)) : undefined
  return {
    ...msg,
    imageUrl: undefined,
    imageUrls: undefined,
    ...(rawImages ? { images: keptImages && keptImages.length > 0 ? keptImages : undefined } : {}),
  }
}

const MAX_PENDING_IMAGES = 10

function mergeTabMessages(localMessages: Message[], serverMessages: Message[]): Message[] {
  const reconciledServer = normalizeMessages(serverMessages)
  const reconciledLocal = normalizeMessages(localMessages)
  if (reconciledLocal.length === 0) return reconciledServer
  if (reconciledServer.length === 0) return reconciledLocal

  const seenIds = new Set<string>()
  const merged: Message[] = []
  const localById = new Map(reconciledLocal.map(m => [m.id, m]))

  for (const srvMsg of reconciledServer) {
    seenIds.add(srvMsg.id)
    const localMatch = localById.get(srvMsg.id)
    // Prefer server message when it has content, preserving any local-only fields.
    if (localMatch) {
      merged.push({
        ...srvMsg,
        ...(localMatch.imageUrl && !srvMsg.imageUrl ? { imageUrl: localMatch.imageUrl } : {}),
        ...(localMatch.imageUrls?.length && !srvMsg.imageUrls?.length ? { imageUrls: localMatch.imageUrls } : {}),
        ...(localMatch.model_id && !srvMsg.model_id ? { model_id: localMatch.model_id } : {}),
        ...(localMatch.model_label && !srvMsg.model_label ? { model_label: localMatch.model_label } : {}),
        ...(localMatch.execution_providers?.length && !srvMsg.execution_providers?.length
          ? { execution_providers: localMatch.execution_providers }
          : {}),
      })
    } else {
      merged.push(srvMsg)
    }
  }

  for (const localMsg of reconciledLocal) {
    if (!seenIds.has(localMsg.id)) {
      // Avoid duplicating an empty placeholder if server already saved a completed reply
      // after the same user message.
      const isEmptyAssistant =
        localMsg.role === 'assistant' &&
        !localMsg.content?.trim() &&
        !localMsg.toolCalls?.length &&
        !localMsg.gifUrl &&
        getMessageImages(localMsg).length === 0
      if (isEmptyAssistant) {
        const lastMerged = merged[merged.length - 1]
        if (lastMerged && lastMerged.role === 'assistant' && lastMerged.content?.trim()) {
          continue
        }
      }
      merged.push(localMsg)
      seenIds.add(localMsg.id)
    }
  }

  return reconcileLegacyReplies(merged)
}

function mergeServerHistoryTabs(
  localTabs: ChatTab[],
  serverTabs: ChatTab[],
  closedTabIds: Record<string, string>,
  streamingByTab: Record<string, boolean>,
  renamedHere?: Map<string, string>,
  archivedHere?: Map<string, boolean>,
): ChatTab[] {
  const localById = new Map(localTabs.map(t => [t.id, t]))
  const merged: ChatTab[] = []
  const seenTabIds = new Set<string>()

  for (const srvTab of serverTabs) {
    if (srvTab.id in closedTabIds) continue
    seenTabIds.add(srvTab.id)
    const localTab = localById.get(srvTab.id)
    const deleted = { ...srvTab.deleted_message_ids, ...localTab?.deleted_message_ids }
    const keep = (m: Message) => !Object.hasOwn(deleted, m.id)
    if (!localTab) {
      merged.push({
        ...srvTab,
        messages: normalizeMessages(srvTab.messages ?? []).filter(keep),
      })
      continue
    }
    const srvTime = srvTab.updatedAt ? new Date(srvTab.updatedAt).getTime() : 0
    const localTime = localTab.updatedAt ? new Date(localTab.updatedAt).getTime() : 0
    const useLocalMeta = localTime > srvTime
    const srvHasCustomName = Boolean(srvTab.name?.trim() && srvTab.name.trim() !== 'New Chat')
    const hasPendingRename = Boolean(renamedHere?.has(srvTab.id))
    const serverChangedName = hasPendingRename && srvTab.name !== renamedHere!.get(srvTab.id)
    const mergedName = hasPendingRename
      ? (useLocalMeta || !serverChangedName ? localTab.name : (srvTab.name || localTab.name))
      : useLocalMeta
        ? (!renamedHere ? localTab.name : (srvHasCustomName ? srvTab.name : (localTab.name || srvTab.name)))
        : (srvTab.name || localTab.name)
    const hasPendingArchive = Boolean(archivedHere?.has(srvTab.id))
    const serverChangedArchive = hasPendingArchive && Boolean(srvTab.archived) !== archivedHere!.get(srvTab.id)
    const mergedArchived = hasPendingArchive
      ? (useLocalMeta || !serverChangedArchive ? localTab.archived : (srvTab.archived ?? localTab.archived))
      : useLocalMeta
        ? (!archivedHere ? localTab.archived : (srvTab.archived ?? localTab.archived))
        : (srvTab.archived ?? localTab.archived)
    const mergedRevision =
      srvTab.revision !== undefined || localTab.revision !== undefined
        ? Math.max(localTab.revision ?? 0, srvTab.revision ?? 0)
        : undefined
    if (streamingByTab[srvTab.id]) {
      // Do not clobber an actively streaming local tab's messages, while still
      // preserving a server-side custom rename or archive flag unless changed locally.
      merged.push({
        ...localTab,
        deleted_message_ids: deleted,
        messages: localTab.messages.filter(keep),
        ...(mergedRevision !== undefined ? { revision: mergedRevision } : {}),
        name: mergedName,
        archived: mergedArchived,
      })
      continue
    }
    const mergedMessages = mergeTabMessages(localTab.messages, srvTab.messages ?? [])
    merged.push({
      ...srvTab,
      ...localTab,
      ...(mergedRevision !== undefined ? { revision: mergedRevision } : {}),
      name: mergedName,
      archived: mergedArchived,
      updatedAt: useLocalMeta ? localTab.updatedAt : (srvTab.updatedAt ?? localTab.updatedAt),
      deleted_message_ids: deleted,
      messages: mergedMessages.filter(keep),
    })
  }

  // Keep any local tabs not yet persisted on the server.
  for (const localTab of localTabs) {
    if (!seenTabIds.has(localTab.id) && !(localTab.id in closedTabIds)) {
      merged.push(localTab)
    }
  }

  return merged.length > 0 ? merged : localTabs
}

function genId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(16)
    crypto.getRandomValues(bytes)
    bytes[6] = (bytes[6] & 0x0f) | 0x40
    bytes[8] = (bytes[8] & 0x3f) | 0x80
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
  }
  return `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function deriveTabName(messages: Message[]): string {
  const firstUserMsg = messages.find(m => m.role === 'user' && m.content.trim())
  if (!firstUserMsg) return 'New Chat'
  const cleaned = formatDisplayTitle(firstUserMsg.content)
  if (!cleaned || cleaned === 'New chat') return 'New Chat'
  return cleaned.length > 24 ? cleaned.slice(0, 24) + '...' : cleaned
}

/**
 * Returns true when the latest assistant turn in a tab contains at least one
 * tool approval request that has not been approved, denied, or followed up on
 * by a subsequent user message.
 */
function tabHasUnresolvedApproval(
  tab: ChatTab,
  resolvedApprovalIds: ReadonlySet<string>,
): boolean {
  const messages = tab.messages
  for (let i = messages.length - 1; i >= 0; i--) {
    const msg = messages[i]
    if (msg.role === 'user') {
      return false
    }
    if (msg.role === 'assistant' && Array.isArray(msg.toolCalls)) {
      for (const tc of msg.toolCalls) {
        const req = parseApprovalRequest(tc.result)
        if (req && !resolvedApprovalIds.has(req.approvalId)) {
          return true
        }
      }
    }
  }
  return false
}

const OLD_APPROVAL_TEXT = /^I approved it in the app\. Go ahead and call /

/** The short line to show for a message the app wrote on the person's behalf. */
function noteFor(msg: Message): string | null {
  if (msg.role !== 'user') return null
  if (msg.note) return msg.note
  return OLD_APPROVAL_TEXT.test(msg.content ?? '') ? 'Approved' : null
}

/** Extract readable text from a WebSocket memory event payload. */
function extractMemoryEventText(data: unknown): string {
  if (typeof data === 'string') return data.trim()
  if (data && typeof data === 'object') {
    const rec = data as Record<string, unknown>
    for (const key of ['text', 'bullet', 'content', 'summary']) {
      if (typeof rec[key] === 'string' && rec[key].trim()) {
        return rec[key].trim()
      }
    }
  }
  return ''
}

/** Resolve a tool call's best-known input object.
 *  Prefers the structured `input` field; falls back to parsing
 *  `inputJsonRaw` once the streamed JSON becomes well-formed. Keeps the
 *  collapsed pill's one-line summary populated while input_json_delta
 *  fragments are still arriving, without ever rendering the raw JSON
 *  fragments in the assistant bubble body. */
function resolveToolInput(call: ToolCall): Record<string, unknown> {
  if (call.input && Object.keys(call.input).length > 0) return call.input
  if (call.inputJsonRaw) {
    try {
      const parsed = JSON.parse(call.inputJsonRaw)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>
      }
    } catch {
      // Still mid-stream; JSON isn't valid yet. Fall through.
    }
  }
  return call.input ?? {}
}

function getToolCallLabel(call: ToolCall): string {
  return call.isMcp
    ? (MCP_TOOL_LABELS[call.tool] ?? `${call.mcpServer}: ${call.tool}`)
    : (TOOL_LABELS[call.tool] ?? call.tool)
}

function ToolCallBlock({ call }: { call: ToolCall }) {
  const [expanded, setExpanded] = useState(false)
  const label = getToolCallLabel(call)

  const resolvedInput = resolveToolInput(call)
  let summary = ''
  const batchOps = resolvedInput.ops as Array<{ method?: string; path?: string }> | undefined
  if (resolvedInput.path) summary = String(resolvedInput.path)
  else if (resolvedInput.cmd) summary = String(resolvedInput.cmd).slice(0, 80)
  else if (resolvedInput.command) summary = String(resolvedInput.command)
  else if (resolvedInput.query) summary = String(resolvedInput.query)
  else if (resolvedInput.pattern) summary = String(resolvedInput.pattern)
  else if (Array.isArray(batchOps) && batchOps.length > 0) {
    const firstPath = batchOps.find(op => op.path)?.path
    if (firstPath) summary = String(firstPath)
  }
  else if (resolvedInput.title) summary = String(resolvedInput.title)
  else if (resolvedInput.task_id) summary = String(resolvedInput.task_id)
  else if (resolvedInput.target) summary = String(resolvedInput.target)
  else if (resolvedInput.task) summary = String(resolvedInput.task).slice(0, 80)

  const labelColor = call.isMcp ? 'text-purple-600 dark:text-purple-400' : 'text-amber-600 dark:text-amber-400'
  const actorKey = call.actor?.trim().toLowerCase() || ''
  const delegatedByKey = call.delegatedBy?.trim().toLowerCase() || ''
  const showDelegatedTag = Boolean(delegatedByKey && actorKey && delegatedByKey !== actorKey)

  // Pretty-print the assembled arguments for the expanded view so power
  // users can inspect what the tool was called with. Prefer the parsed
  // structured input; fall back to the raw streamed JSON if parse failed
  // (e.g. the stream was truncated before the closing brace). Never shown
  // in the bubble body, only in the collapsed-by-default pill.
  let prettyArgs = ''
  if (Object.keys(resolvedInput).length > 0) {
    try {
      prettyArgs = JSON.stringify(resolvedInput, null, 2)
    } catch {
      prettyArgs = call.inputJsonRaw ?? ''
    }
  } else if (call.inputJsonRaw) {
    prettyArgs = call.inputJsonRaw
  }

  return (
    <div className="rounded-md overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        aria-expanded={expanded}
        className="w-full min-h-[36px] flex items-center gap-2 px-2 py-1.5 text-left text-xs text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 hover:bg-slate-100/80 dark:hover:bg-slate-800/60 rounded-md transition-colors cursor-pointer"
        data-testid="tool-call-pill"
      >
        <Icon name={expanded ? 'expand_more' : 'chevron_right'} className="text-sm shrink-0 text-slate-400 dark:text-slate-500" />
        <span className={`font-medium shrink-0 ${labelColor}`}>{label}</span>
        {actorKey && (
          <span
            data-testid="tool-call-actor"
            className={`inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 shrink-0 ${MODEL_COLORS[actorKey] ?? 'text-slate-600 dark:text-slate-300'}`}
          >
            {formatProviderName(actorKey)}
          </span>
        )}
        {showDelegatedTag && (
          <span
            data-testid="tool-call-delegated"
            className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-purple-500/10 border border-purple-500/30 text-purple-700 dark:text-purple-300 shrink-0"
          >
            Delegated
          </span>
        )}
        {summary && (
          <span className="text-slate-500 dark:text-slate-400 min-w-0 flex-1 truncate">{summary}</span>
        )}
        {call.result !== undefined && (
          <Icon name="check_circle" className="text-green-500 text-sm shrink-0 ml-auto" />
        )}
        {call.result === undefined && (
          <span className="ml-auto shrink-0 inline-block w-3 h-3 border-2 border-blue-400/30 border-t-blue-400 rounded-full animate-spin" />
        )}
      </button>
      {expanded && (
        <div className="mt-1 mb-1.5 rounded-md border border-slate-200/80 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/50 px-3 py-2 max-h-64 overflow-y-auto">
          {prettyArgs && (
            <div className="mb-2" data-testid="tool-call-args">
              <div className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Arguments</div>
              <pre className="text-[11px] text-slate-700 dark:text-slate-300 whitespace-pre-wrap font-mono leading-relaxed">
                {prettyArgs}
              </pre>
            </div>
          )}
          {call.result !== undefined && (
            <div data-testid="tool-call-result">
              <div className="text-[10px] uppercase tracking-wide text-slate-500 mb-1">Result</div>
              <pre className="text-[11px] text-slate-600 dark:text-slate-400 whitespace-pre-wrap font-mono leading-relaxed">
                {call.result}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function ToolCallGroup({
  calls,
  msgId,
  onApprovalDecided,
}: {
  calls: ToolCall[]
  msgId: string
  onApprovalDecided?: (decision: 'approve' | 'deny', request: ApprovalRequest, call: ToolCall) => void
}) {
  const [open, setOpen] = useState(false)
  const runningCall = [...calls].reverse().find((c) => c.result === undefined)
  const firstLabel = calls.length > 0 ? getToolCallLabel(calls[0]) : 'tools'
  const activeLabel = runningCall ? getToolCallLabel(runningCall) : firstLabel
  const summaryLabel = runningCall
    ? `${activeLabel}... (${calls.length})`
    : calls.length === 1
      ? `Used ${firstLabel} (1)`
      : `Used ${firstLabel} and ${calls.length - 1} more (${calls.length})`

  return (
    <div className="mb-2 py-0.5">
      {onApprovalDecided && calls.map((tc) => {
        const request = parseApprovalRequest(tc.result)
        if (!request) return null
        return (
          <ToolApprovalCard
            key={`approval-${tc.id}`}
            request={request}
            input={resolveToolInput(tc)}
            onDecided={(decision, req) => onApprovalDecided(decision, req, tc)}
          />
        )
      })}
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        data-testid={`tool-calls-toggle-${msgId}`}
        className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-700 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-200 transition-colors cursor-pointer max-w-full"
      >
        <Icon name={open ? 'expand_more' : 'chevron_right'} className="text-sm shrink-0 text-slate-400 dark:text-slate-500" />
        {runningCall && (
          <span className="inline-block w-3 h-3 border-2 border-blue-400/30 border-t-blue-400 rounded-full animate-spin shrink-0" />
        )}
        <span className="truncate">{summaryLabel}</span>
      </button>
      {open && (
        <div className="mt-1.5 ml-2 border-l-2 border-slate-200 dark:border-slate-800 pl-3 space-y-1">
          {calls.map((tc) => <ToolCallBlock key={tc.id} call={tc} />)}
        </div>
      )}
    </div>
  )
}

function ThinkingDots({ etaSeconds }: { etaSeconds?: number | null } = {}) {
  return (
    <span
      data-testid="thinking-dots"
      className="inline-flex items-center gap-2 py-1 text-slate-600 dark:text-slate-400 text-xs"
    >
      <span className="inline-flex items-center gap-1">
        <span className="w-2 h-2 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '0ms' }} />
        <span className="w-2 h-2 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
        <span className="w-2 h-2 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
      </span>
      <span data-testid="thinking-label">{etaSeconds != null ? `Thinking · ~${etaSeconds}s` : 'Thinking'}</span>
    </span>
  )
}

export function CollapsibleText({ text, isLast, streaming }: { text: string; isLast: boolean; streaming: boolean }) {
  const [expanded, setExpanded] = useState(false)
  const isLong = text.length > 300
  const isActivelyStreaming = streaming && isLast

  // Track whether this bubble was JUST streaming on the previous render.
  // The streaming-to-done handoff is when the bubble swaps from plain text
  // to parsed markdown. Even though both state updates commit together,
  // the DOM mutation from a <div whitespace-pre-wrap> holding raw text
  // like "**bold**" to a <div> holding <strong>bold</strong> can briefly
  // paint the plain-text view if the browser begins painting before the
  // full DOM reconciliation lands. We hide that flash by rendering the
  // parsed markdown behind a short opacity transition: the plain-text
  // version fades out while the styled version fades in, so there is no
  // moment where raw markdown is visible.
  const wasStreamingRef = useRef(isActivelyStreaming)
  const [justFinished, setJustFinished] = useState(false)
  useEffect(() => {
    if (wasStreamingRef.current && !isActivelyStreaming) {
      // We just transitioned from streaming to done. Play the fade.
      setJustFinished(true)
      const timer = setTimeout(() => setJustFinished(false), 220)
      wasStreamingRef.current = isActivelyStreaming
      return () => clearTimeout(timer)
    }
    wasStreamingRef.current = isActivelyStreaming
  }, [isActivelyStreaming])

  // While the bubble is still actively streaming, render the raw text with
  // whitespace preserved rather than parsed markdown. Parsing markdown on
  // every new token causes the rendered tree to flicker: a half-written
  // fenced code block collapses into a <pre>, a partial [link](url) shifts
  // layout when the closing ) arrives, and so on. Plain text with
  // whitespace-pre-wrap gives a stable, monotonically growing view. The
  // final markdown render happens once streaming ends.
  //
  // We also deliberately do NOT slice to the last 200 characters here. The
  // old behavior computed `text.slice(-200)` and then trimmed to the next
  // ". " boundary, which meant the visible text would jump backwards every
  // time a new sentence finished inside the sliding window. That looked
  // exactly like "types a sentence then deletes it".
  if (isActivelyStreaming) {
    return (
      <div className="chat-bubble-content whitespace-pre-wrap break-words">
        {text}
      </div>
    )
  }

  // Class applied on the first paint after streaming ends. CSS transitions
  // opacity from 0 to 1 over ~200ms so any paint race at the handoff is
  // hidden behind the fade instead of flashing raw markdown at the user.
  const fadeClass = justFinished ? 'opacity-0 animate-fade-in-fast' : ''

  if (!streaming && isLong && !expanded) {
    // After streaming is done, show first 300 chars with expand option
    return (
      <div>
        <div className={`chat-bubble-content ${fadeClass}`}>{renderMarkdown(text.slice(0, 300))}...</div>
        <button onClick={() => setExpanded(true)} className="text-[10px] text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 mt-1">
          Show more
        </button>
      </div>
    )
  }
  return (
    <div className={`chat-bubble-content ${fadeClass}`}>
      <MemoMarkdown text={text} />
      {isLong && expanded && (
        <button onClick={() => setExpanded(false)} className="block text-[10px] text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 mt-1">
          Show less
        </button>
      )}
    </div>
  )
}

// Memoize the full markdown render so a settled bubble does not rebuild its
// virtual DOM every time an unrelated piece of ChatPanel state changes. Keyed
// purely on the text content, which is the only input that changes the output.
function MemoMarkdown({ text }: { text: string }) {
  const nodes = useMemo(() => renderMarkdown(text), [text])
  return <>{nodes}</>
}

function ReplyPreview({ message, onClick }: { message: Message | undefined; onClick?: () => void }) {
  if (!message) return null
  const sender = message.role === 'user' ? 'You' : (message.model || 'Assistant')
  const preview = message.gifUrl
    ? 'GIF'
    : message.content.length > 50
      ? message.content.slice(0, 50) + '...'
      : message.content
  return (
    <button
      onClick={onClick}
      className="flex items-center gap-1.5 mb-1 pl-2 border-l-2 border-blue-500/50 text-left w-full"
    >
      <span className="text-[10px] font-medium text-blue-600 dark:text-blue-400">{sender}</span>
      <span className="text-[10px] text-slate-500 truncate">{preview}</span>
    </button>
  )
}

const GIPHY_DEBOUNCE_MS = 250
const GIPHY_TIMEOUT_MS = 8000

function GiphyPicker({ initialSearch, onSelect, onClose }: {
  initialSearch?: string
  onSelect: (url: string) => void
  onClose: () => void
}) {
  const [search, setSearch] = useState(initialSearch || '')
  const [results, setResults] = useState<GiphyResult[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const requestIdRef = useRef(0)

  useEffect(() => {
    inputRef.current?.focus()
  }, [])

  useEffect(() => {
    const requestId = ++requestIdRef.current
    const trimmed = search.trim()
    if (!trimmed) {
      setResults([])
      setError(null)
      setLoading(false)
      return
    }

    const controller = new AbortController()
    let timedOut = false
    let timeoutId: ReturnType<typeof setTimeout> | null = null

    const timer = setTimeout(async () => {
      if (requestId !== requestIdRef.current) return
      setLoading(true)
      setError(null)
      timeoutId = setTimeout(() => {
        timedOut = true
        controller.abort()
      }, GIPHY_TIMEOUT_MS)

      try {
        const resp = await apiFetch(
          `/api/giphy/search?q=${encodeURIComponent(trimmed)}&limit=12`,
          { signal: controller.signal },
        )
        if (requestId !== requestIdRef.current) return

        if (!resp.ok) {
          let detail = 'GIF search failed. Please try again.'
          try {
            const errBody = await resp.json()
            if (errBody && typeof errBody.detail === 'string' && errBody.detail.trim()) {
              detail = errBody.detail.trim()
            }
          } catch {
            // Non-JSON error body; keep plain-English fallback.
          }
          setResults([])
          setError(detail)
          return
        }

        if (resp.headers?.get?.('x-giphy-status') === 'unconfigured') {
          setResults([])
          setError('GIF search is not configured yet (set GIPHY_API_KEY).')
          return
        }

        const data = await resp.json()
        if (requestId !== requestIdRef.current) return
        if (!Array.isArray(data)) {
          setResults([])
          setError('GIF search returned an unexpected response.')
          return
        }
        setResults(data)
        setError(null)
      } catch (err) {
        if (requestId !== requestIdRef.current) return
        if (timedOut) {
          setResults([])
          setError('GIF search timed out. Please try again.')
        } else if ((err as { name?: string })?.name === 'AbortError') {
          return
        } else {
          setResults([])
          setError('Could not load GIFs right now. Please try again.')
        }
      } finally {
        if (timeoutId !== null) clearTimeout(timeoutId)
        if (requestId === requestIdRef.current) {
          setLoading(false)
        }
      }
    }, GIPHY_DEBOUNCE_MS)

    return () => {
      clearTimeout(timer)
      if (timeoutId !== null) clearTimeout(timeoutId)
      controller.abort()
      setLoading(false)
    }
  }, [search])

  return (
    <div className="border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/95 p-3">
      <div className="flex items-center gap-2 mb-2">
        <input
          ref={inputRef}
          value={search}
          onChange={e => setSearch(e.target.value)}
          onKeyDown={e => { if (e.key === 'Escape') onClose() }}
          className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-700 dark:text-slate-300 outline-none focus:ring-2 focus:ring-blue-500/50"
          placeholder="Search GIFs..."
        />
        <button onClick={onClose} className="p-1 text-slate-600 dark:text-slate-400 hover:text-white transition-colors">
          <Icon name="close" className="text-sm" />
        </button>
      </div>
      {loading && (
        <div className="flex justify-center py-4" role="status" aria-label="Searching GIFs">
          <span className="inline-block w-5 h-5 border-2 border-blue-400/30 border-t-blue-400 rounded-full animate-spin" />
        </div>
      )}
      {!loading && error && (
        <p role="alert" className="text-center text-amber-600 dark:text-amber-400 text-xs py-3">
          {error}
        </p>
      )}
      {!loading && !error && results.length > 0 && (
        <div className="grid grid-cols-3 gap-1.5 max-h-52 overflow-y-auto">
          {results.map(gif => (
            <button
              key={gif.id}
              onClick={() => onSelect(gif.url)}
              className="rounded-lg overflow-hidden hover:ring-2 hover:ring-blue-500 transition-all"
              title={gif.title}
            >
              <img src={gif.preview || gif.url} alt={gif.title} className="w-full h-24 object-cover" loading="lazy" />
            </button>
          ))}
        </div>
      )}
      {!loading && !error && search.trim() && results.length === 0 && (
        <p className="text-center text-slate-500 text-xs py-3">No GIFs found</p>
      )}
      {!search.trim() && !loading && !error && (
        <p className="text-center text-slate-600 text-xs py-3">Type to search for GIFs</p>
      )}
      <p className="text-[10px] text-slate-600 mt-2 text-right">Powered by GIPHY</p>
    </div>
  )
}

/** Left-to-right order when several models answer. Matches the buttons. */
const MODEL_ORDER = { claude: 0, gemini: 1, codex: 2 }

const PILL_COLORS: Record<string, string> = {
  claude: 'bg-blue-500/15 border-blue-500/40 text-blue-700 dark:text-blue-300',
  gemini: 'bg-emerald-500/15 border-emerald-500/40 text-emerald-700 dark:text-emerald-300',
  codex: 'bg-amber-500/15 border-amber-500/40 text-amber-800 dark:text-amber-300',
}

const MODEL_LIMITS_CACHE_TTL_MS = 60_000

const PROVIDER_COMPANY_LABEL: Record<Provider, string> = {
  claude: 'Claude (Anthropic)',
  codex: 'Codex (OpenAI)',
  gemini: 'Gemini (Google)',
}

const PROVIDER_SHORT_LABEL: Record<Provider, string> = {
  claude: 'Claude',
  codex: 'Codex',
  gemini: 'Gemini',
}

export interface ChatPanelProps {
  fullPage?: boolean
}

function ChatFileQueryBridge({
  onOpenFile,
}: {
  onOpenFile: (href: string) => boolean
}) {
  const location = useLocation()
  const navigate = useNavigate()

  useEffect(() => {
    const params = new URLSearchParams(location.search)
    const fileParam = params.get('file')
    if (!fileParam) return
    onOpenFile(fileParam)
    params.delete('file')
    const nextSearch = params.toString()
    navigate(
      {
        pathname: location.pathname,
        search: nextSearch ? `?${nextSearch}` : '',
      },
      { replace: true },
    )
  }, [location.pathname, location.search, navigate, onOpenFile])

  return null
}

/**
 * Opens the chat a link points at, once, and then takes it out of the address.
 * Left there, it would pull the person back to that chat after a refresh. The
 * chat can take a while to arrive. Anyone who chose something else meanwhile
 * keeps their choice.
 */
function ChatSelectionQueryBridge({
  tabs,
  activeTabId,
  historyHydrated,
  externalChats,
  loadingOlder,
  picks,
  openExternalKey,
  onNeedDays,
  onSelectTab,
  onSelectExternalChat,
}: {
  tabs: ChatTab[]
  activeTabId: string
  historyHydrated: boolean
  externalChats: LiveChat[]
  loadingOlder: boolean
  /** Counts what the person themselves opened, started or sent. */
  picks: { current: number }
  /** The outside chat that is open, so choosing one is noticed right away. */
  openExternalKey: string | null
  /** False when those days are here already, so there is nothing to wait for. */
  onNeedDays: (days: number) => boolean
  onSelectTab: (tabId: string) => void
  onSelectExternalChat: (key: string) => void
}) {
  const location = useLocation()
  const navigate = useNavigate()
  const link = useRef<{ key: string; picks: number; opened: boolean; older: 'not asked' | 'asked' | 'loading' } | null>(null)

  useEffect(() => {
    const params = new URLSearchParams(location.search)
    const tabParam = params.get('tab')?.trim()
    const liveParam = params.get('live')?.trim()
    if (!tabParam && !liveParam) {
      link.current = null
      return
    }
    if (link.current?.key !== location.key) {
      link.current = { key: location.key, picks: picks.current, opened: false, older: 'not asked' }
    }
    const here = link.current
    const done = () => {
      params.delete('tab')
      params.delete('live')
      const rest = params.toString()
      navigate({ pathname: location.pathname, search: rest ? `?${rest}` : '' }, { replace: true })
    }
    if (picks.current !== here.picks) return done()

    if (tabParam) {
      const match = tabs.find((t) => t.id === tabParam)
      // Open it from the chats saved on this device, and once more when the
      // full history arrives, because that brings its own open chat.
      if (match && (historyHydrated || !here.opened)) {
        here.opened = true
        onSelectTab(match.id)
      }
      if (historyHydrated) done()
      return
    }
    const match = externalChats.find((c) => c.key === liveParam || `${c.source}:${c.id}` === liveParam)
    if (match) {
      onSelectExternalChat(match.key)
      done()
    } else if (here.older === 'not asked') {
      here.older = loadingOlder ? 'loading' : 'asked'
      if (!onNeedDays(LINK_LOOKS_BACK_DAYS)) done()
    } else if (loadingOlder) {
      here.older = 'loading'
    } else if (here.older === 'loading') {
      done() // looked everywhere, and it is not there
    }
  }, [
    location.key,
    location.pathname,
    location.search,
    tabs,
    activeTabId,
    historyHydrated,
    externalChats,
    loadingOlder,
    picks,
    openExternalKey,
    onNeedDays,
    onSelectTab,
    onSelectExternalChat,
    navigate,
  ])

  return null
}

const LINK_LOOKS_BACK_DAYS = 30

function ChatExpandButton({
  activeExternalChat,
  activeTabId,
}: {
  activeExternalChat: LiveChat | null
  activeTabId: string
}) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      onClick={() => {
        if (activeExternalChat) {
          navigate(`/chat?live=${encodeURIComponent(`${activeExternalChat.source}:${activeExternalChat.id}`)}`)
        } else if (activeTabId) {
          navigate(`/chat?tab=${encodeURIComponent(activeTabId)}`)
        } else {
          navigate('/chat')
        }
      }}
      aria-label="Expand chat"
      title="Expand to full Chat view"
      data-testid="expand-chat-button"
      className="hidden lg:inline-flex p-1 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
    >
      <Icon name="open_in_full" className="text-base" />
    </button>
  )
}

const CHAT_SOCKET_OPTIONS = { repliesSurviveDrops: true }

/** A message typed while a reply is still being written. */
interface QueuedMessage {
  id?: string
  retry?: { user: Message; failed: Message }
  replyTo?: string | null
  text: string
  images: string[]
  attachment: AttachmentFile | null
  /** Set for messages the app writes itself, shown as a small note. */
  note?: string
  /** The approved action this message reports on. */
  followUpOf?: string
  /** Consented provider/model snapshot preserved while waiting in the queue. */
  targetProvider?: string
  targetModel?: string | null
  effectiveSideBySide?: boolean
  claudePathwayOverride?: ClaudePathway
  claudeTierOverride?: ClaudeTier
}

export function ChatPanel({ fullPage = false }: ChatPanelProps = {}) {
  const inRouter = useInRouterContext()
  // →2982: ChatPanel is always mounted inside Layout, so it must subscribe
  // with narrow selectors. A bare useAppStore() re-rendered this whole panel
  // on every app-store write from any page or polling feed.
  const chatOpen = useAppStore((s) => s.chatOpen)
  const toggleChat = useAppStore((s) => s.toggleChat)
  const chatWidth = useAppStore((s) => s.chatWidth)
  const setChatWidth = useAppStore((s) => s.setChatWidth)
  const chatStepsWideOverride = useAppStore((s) => s.chatStepsWideOverride)
  const setChatStepsWideOverride = useAppStore((s) => s.setChatStepsWideOverride)
  const sidebarWidth = useAppStore((s) => s.sidebarWidth)
  const effectiveChatWidth = chatStepsWideOverride ?? chatWidth
  const isResizing = useAppStore((s) => s.isResizing)
  const setIsResizing = useAppStore((s) => s.setIsResizing)
  const defaultChatModel = useAppStore((s) => s.defaultChatModel)
  const setDefaultChatModel = useAppStore((s) => s.setDefaultChatModel)
  const sideBySideEnabled = useAppStore((s) => s.sideBySideEnabled)
  const setSideBySideEnabled = useAppStore((s) => s.setSideBySideEnabled)
  const chatPrefill = useAppStore((s) => s.chatPrefill)
  const setChatPrefill = useAppStore((s) => s.setChatPrefill)
  const sidebarPosition = useAppStore((s) => s.sidebarPosition)
  const displayOsName = useAppStore((s) => s.displayOsName())

  const CHAT_LIST_DEFAULT_WIDTH = 260
  const CHAT_LIST_MIN_WIDTH = 200
  const CHAT_LIST_MAX_WIDTH = 440
  // Below 768px the list floats over the conversation, so it starts closed there.
  const [chatListOpen, setChatListOpen] = useState<boolean>(() => typeof window === 'undefined' || window.innerWidth >= 768)
  const [sessionsSheetOpen, setSessionsSheetOpen] = useState<boolean>(false)
  useEffect(() => {
    if (!chatOpen && !fullPage) {
      setSessionsSheetOpen(false)
    }
  }, [chatOpen, fullPage])
  const [chatListWidth, setChatListWidth] = useState<number>(() => {
    const saved = Number(safeChatLsGet('myos-chat-list-width'))
    if (Number.isFinite(saved) && saved >= CHAT_LIST_MIN_WIDTH && saved <= CHAT_LIST_MAX_WIDTH) {
      return saved
    }
    return CHAT_LIST_DEFAULT_WIDTH
  })
  const handleChatListResizeMouseDown = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    const startX = e.clientX
    const startW = chatListWidth
    let latestW = startW
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    const onMove = (ev: MouseEvent) => {
      const next = Math.min(
        CHAT_LIST_MAX_WIDTH,
        Math.max(CHAT_LIST_MIN_WIDTH, Math.round(startW + (ev.clientX - startX)))
      )
      latestW = next
      setChatListWidth(next)
    }
    const onUp = () => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      safeChatLsSet('myos-chat-list-width', String(latestW))
    }
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  }, [chatListWidth])

  const WORKSPACE_DEFAULT_WIDTH = 420
  const WORKSPACE_MIN_WIDTH = 320
  const WORKSPACE_MAX_WIDTH = 640
  const [workspaceOpen, setWorkspaceOpen] = useState<boolean>(() => {
    // On a phone the reader covers the whole chat, so it never reopens by itself.
    if (typeof window !== 'undefined' && window.innerWidth < 1024) return false
    const saved = safeChatLsGet('myos-chat-workspace-open')
    return saved === 'true'
  })
  const [workspaceWidth, setWorkspaceWidth] = useState<number>(() => {
    const saved = Number(safeChatLsGet('myos-chat-workspace-width'))
    if (Number.isFinite(saved) && saved >= WORKSPACE_MIN_WIDTH && saved <= WORKSPACE_MAX_WIDTH) {
      return saved
    }
    return WORKSPACE_DEFAULT_WIDTH
  })
  const [workspaceTabsByChat, setWorkspaceTabsByChat] = useState<Record<string, WorkspaceFileTab[]>>({})
  const [workspaceActiveTabByChat, setWorkspaceActiveTabByChat] = useState<Record<string, string>>({})
  const workspaceScopeRef = useRef<string>('tab:default')
  const [externalAntigravityArtifacts, setExternalAntigravityArtifacts] = useState<AntigravityArtifact[]>([])
  const [viewportWidth, setViewportWidth] = useState<number>(() =>
    typeof window !== 'undefined' ? window.innerWidth : 1280
  )
  useEffect(() => {
    if (typeof window === 'undefined') return
    const handleViewportResize = () => setViewportWidth(window.innerWidth)
    window.addEventListener('resize', handleViewportResize)
    return () => window.removeEventListener('resize', handleViewportResize)
  }, [])
  const isCompactViewport = viewportWidth < 1024
  // Phone and small-tablet Chat layout. Gated on window.innerWidth only, never
  // on matchMedia alone (Sprint2ChatLayout tests fake a phone media query at 1024px).
  const mobileChatLayout = isCompactViewport
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false)
  const [mobileFilesOpen, setMobileFilesOpen] = useState(false)
  const [mobileTools, setMobileTools] = useState(false)
  const closeReader = () => {
    setWorkspaceOpen(false)
    setMobileFilesOpen(true)
  }
  const chatSwipe = useEdgeSwipe({
    enabled: mobileChatLayout && !mobileDrawerOpen,
    onSwipeRight: () => {
      if (workspaceOpen) closeReader()
      else if (mobileFilesOpen) setMobileFilesOpen(false)
      else setMobileDrawerOpen(true)
    },
  })
  const activeRepoPath = useAppStore((s) => s.activeRepoPath)
  const activeProjectName = activeRepoPath ? activeRepoPath.split(/[\\/]/).filter(Boolean).pop() ?? '' : ''

  const toggleWorkspacePane = useCallback(() => {
    setWorkspaceOpen((prev) => {
      const next = !prev
      safeChatLsSet('myos-chat-workspace-open', String(next))
      return next
    })
  }, [])

  const handleWorkspaceWidthChange = useCallback((next: number) => {
    const clamped = Math.min(WORKSPACE_MAX_WIDTH, Math.max(WORKSPACE_MIN_WIDTH, Math.round(next)))
    setWorkspaceWidth(clamped)
    safeChatLsSet('myos-chat-workspace-width', String(clamped))
  }, [])

  const setWorkspaceActiveTabId = useCallback((next: string | ((cur: string) => string)) => {
    const scope = workspaceScopeRef.current
    setWorkspaceActiveTabByChat((prev) => {
      const cur = prev[scope] ?? 'steps'
      const resolved = typeof next === 'function' ? next(cur) : next
      if (resolved === cur) return prev
      return { ...prev, [scope]: resolved }
    })
  }, [])

  const openFileInWorkspace = useCallback((href: string): boolean => {
    const parsed = parsePreviewableFilePath(href)
    if (!parsed) return false
    const scope = workspaceScopeRef.current
    const tabId = `file:${parsed.path}`
    setWorkspaceTabsByChat((prev) => {
      const list = prev[scope] ?? []
      if (list.some((t) => t.id === tabId)) return prev
      return {
        ...prev,
        [scope]: [...list, { id: tabId, path: parsed.path, name: parsed.name, kind: parsed.kind }],
      }
    })
    setWorkspaceActiveTabByChat((prev) => ({ ...prev, [scope]: tabId }))
    setWorkspaceOpen(true)
    safeChatLsSet('myos-chat-workspace-open', 'true')
    return true
  }, [])

  const openAntigravityArtifactsInWorkspace = useCallback(
    (artifacts: AntigravityArtifact[], options?: { autoOpenDesktop?: boolean; scopeKey?: string }) => {
      if ((!fullPage && !isCompactViewport) || artifacts.length === 0) return
      const scope = options?.scopeKey ?? workspaceScopeRef.current
      const nextTabs: WorkspaceFileTab[] = artifacts.map((artifact) => ({
        id: `file:${artifact.path}`,
        path: artifact.path,
        name: artifact.name,
        kind: artifact.kind,
      }))
      setWorkspaceTabsByChat((prev) => {
        const list = prev[scope] ?? []
        const existingIds = new Set(list.map((tab) => tab.id))
        const toAdd = nextTabs.filter((tab) => !existingIds.has(tab.id))
        return toAdd.length > 0 ? { ...prev, [scope]: [...list, ...toAdd] } : prev
      })
      const artifactIds = new Set(nextTabs.map((tab) => tab.id))
      setWorkspaceActiveTabByChat((prev) => {
        const cur = prev[scope] ?? 'steps'
        const nextActive = artifactIds.has(cur) ? cur : nextTabs[0].id
        if (nextActive === cur) return prev
        return { ...prev, [scope]: nextActive }
      })
      const userClosedWorkspace = safeChatLsGet('myos-chat-workspace-open') === 'false'
      if ((options?.autoOpenDesktop ?? true) && !isCompactViewport && !userClosedWorkspace) {
        setWorkspaceOpen(true)
        safeChatLsSet('myos-chat-workspace-open', 'true')
      }
    },
    [fullPage, isCompactViewport],
  )

  const handleExternalArtifactsChange = useCallback(
    (artifacts: AntigravityArtifact[]) => {
      setExternalAntigravityArtifacts(artifacts)
      if (artifacts.length > 0) {
        openAntigravityArtifactsInWorkspace(artifacts, { autoOpenDesktop: true })
      }
    },
    [openAntigravityArtifactsInWorkspace],
  )

  const handleCloseWorkspaceTab = useCallback((tabId: string) => {
    const scope = workspaceScopeRef.current
    setWorkspaceTabsByChat((prev) => {
      const list = prev[scope] ?? []
      const next = list.filter((t) => t.id !== tabId)
      setWorkspaceActiveTabByChat((activePrev) => {
        const cur = activePrev[scope] ?? 'steps'
        if (cur !== tabId) return activePrev
        return { ...activePrev, [scope]: next.length > 0 ? next[next.length - 1].id : 'steps' }
      })
      return { ...prev, [scope]: next }
    })
  }, [])

  const handleWorkspaceLinkClick = useCallback((e: React.MouseEvent<HTMLDivElement>) => {
    if (!fullPage && !isCompactViewport) return
    const target = e.target as HTMLElement | null
    const anchor = target?.closest('a[href]') as HTMLAnchorElement | null
    if (!anchor) return
    const href = anchor.getAttribute('href') || ''
    if (openFileInWorkspace(href)) {
      e.preventDefault()
      e.stopPropagation()
    }
  }, [fullPage, isCompactViewport, openFileInWorkspace])

  // One-time "New" pulse on the All pill after a Build-it feature lands.
  // Reads lastFeatureLive from the notifications store (set when the
  // TopBar poll picks up a spec_complete row). Fires for ALL_PILL_PULSE_MS
  // and then settles. Dedup'd in localStorage on the notification id so
  // re-mounting the panel on a later page visit does not re-pulse.
  const lastFeatureLive = useNotificationStore((s) => s.lastFeatureLive)
  const [allPillPulse, setAllPillPulse] = useState(false)
  useEffect(() => {
    if (!lastFeatureLive) return
    const alreadyPulsed = safeChatLsGet(ALL_PILL_PULSE_KEY)
    if (alreadyPulsed === lastFeatureLive.id) return
    setAllPillPulse(true)
    safeChatLsSet(ALL_PILL_PULSE_KEY, lastFeatureLive.id)
    const t = window.setTimeout(() => setAllPillPulse(false), ALL_PILL_PULSE_MS)
    return () => window.clearTimeout(t)
  }, [lastFeatureLive])

  const demoMode = useDemoMode()
  const [demoLastMessage, setDemoLastMessage] = useState<WSMessage | null>(null)
  const demoTurnCancelRef = useRef<(() => void) | null>(null)
  const demoConsentedProvidersRef = useRef<Set<AiConsentCompanyKey>>(new Set())
  const [pendingAiConsent, setPendingAiConsent] = useState<
    | {
        kind: 'message'
        text: string
        options?: {
          modelOverride?: string
          forceSingleModel?: boolean
          queued?: QueuedMessage
          note?: string
          followUpOf?: string
          claudePathwayOverride?: ClaudePathway
          claudeTierOverride?: ClaudeTier
        }
        providers: AiConsentProviderInfo[]
        targetProvider: string
        targetModel?: string | null
        effectiveSideBySide: boolean
        fromComposer?: boolean
        fromQueue?: boolean
      }
    | {
        kind: 'gif'
        gifUrl: string
        providers: AiConsentProviderInfo[]
        targetProvider: string
        targetModel?: string | null
        effectiveSideBySide: boolean
      }
    | null
  >(null)

  // --- Tab state ---
  // Tabs hydrated from localStorage cache on mount, and tabs where the user
  // actually sent a message in this session. Used so a server-side Clear
  // History (cleared_at > 0) drops legacy cached conversations that have no
  // saved tabId instead of resurrecting them under a fresh random ID.
  const cacheHydratedTabIdsRef = useRef<Set<string>>(new Set())
  const cacheHydratedMessageIdsRef = useRef<Set<string>>(new Set())
  const legacyCacheTabIdsRef = useRef<Set<string>>(new Set())
  const sentInSessionTabIdsRef = useRef<Set<string>>(new Set())
  // First paint reads cached messages from localStorage (scoped by Mac origin)
  // so the panel is never blank, then hydrateChatHistory below fetches the
  // authoritative copy from the server and replaces it.
  const [tabs, setTabs] = useState<ChatTab[]>(() => {
    try {
      const origin = getActiveChatCacheOrigin()
      if (!origin) {
        return [{ id: genId(), name: 'New Chat', messages: [] }]
      }
      const cacheKey = getChatCacheKeyForOrigin(origin)
      const saved = safeChatLsGet(cacheKey)
      let msgs: Message[] = []
      let savedTabId: string | null = null
      if (saved) {
        const parsed = JSON.parse(saved)
        if (origin === 'local' && Array.isArray(parsed)) {
          msgs = normalizeMessages(parsed)
        } else if (
          parsed &&
          typeof parsed === 'object' &&
          parsed.origin === origin &&
          Array.isArray(parsed.messages)
        ) {
          msgs = normalizeMessages(parsed.messages)
          if (typeof parsed.tabId === 'string' && parsed.tabId.trim()) {
            savedTabId = parsed.tabId.trim()
          }
        } else {
          safeChatLsRemove(cacheKey)
        }
      }
      const tabId = savedTabId && savedTabId.trim() ? savedTabId.trim() : genId()
      if (msgs.length > 0) {
        cacheHydratedTabIdsRef.current.add(tabId)
        if (!savedTabId) {
          legacyCacheTabIdsRef.current.add(tabId)
        }
        for (const msg of msgs) {
          if (msg.id) {
            cacheHydratedMessageIdsRef.current.add(msg.id)
          }
        }
      }
      const firstTab: ChatTab = { id: tabId, name: deriveTabName(msgs), messages: msgs }
      return [firstTab]
    } catch {
      return [{ id: genId(), name: 'New Chat', messages: [] }]
    }
  })
  const [activeTabId, setActiveTabId] = useState<string>(() => tabs[0]?.id ?? '')
  const [historyHydrated, setHistoryHydrated] = useState(false)
  // Closed tabs, sent with every save. The server merges tabs from all devices,
  // so a tab that is only missing from a save would come back on refresh.
  const closedTabIdsRef = useRef<Record<string, string>>({})

  const activeTab = tabs.find(t => t.id === activeTabId) ?? tabs[0]
  const messages = activeTab?.messages ?? []
  const activeTabIdRef = useRef(activeTabId)
  activeTabIdRef.current = activeTabId
  const [historyTrimNoticeByTab, setHistoryTrimNoticeByTab] = useState<Record<string, string>>({})
  const activeHistoryTrimNotice = historyTrimNoticeByTab[activeTabId] ?? null
  const [clearHistoryError, setClearHistoryError] = useState<string | null>(null)

  const setMessages = useCallback((updater: Message[] | ((prev: Message[]) => Message[])) => {
    setTabs(prev => prev.map(tab => {
      if (tab.id !== activeTabId) return tab
      const newMessages = typeof updater === 'function' ? updater(tab.messages) : updater
      const newName = tab.name === 'New Chat' ? deriveTabName(newMessages) : tab.name
      return { ...tab, messages: newMessages, name: newName, updatedAt: new Date().toISOString() }
    }))
  }, [activeTabId])

  // Route messages to a specific tab by ID, regardless of which tab is active.
  // Used by the WS handler to preserve streaming responses for background tabs.
  const setMessagesForTab = useCallback((tabId: string, updater: Message[] | ((prev: Message[]) => Message[])) => {
    setTabs(prev => prev.map(tab => {
      if (tab.id !== tabId) return tab
      const newMessages = typeof updater === 'function' ? updater(tab.messages) : updater
      const newName = tab.name === 'New Chat' ? deriveTabName(newMessages) : tab.name
      return { ...tab, messages: newMessages, name: newName, updatedAt: new Date().toISOString() }
    }))
  }, [])

  const [input, setInput] = useState<string>(() => readComposerDraft(activeTabId)?.text ?? '')
  const inputValueRef = useRef<string>(input)
  inputValueRef.current = input
  // UAT item 11: visible mirror of turnQueueRef so messages typed while a turn
  // is streaming show up as queued chips (like Claude Code / Gemini CLI). The
  // ref stays the source of truth for draining; this state is display-only.
  const [queuedMessages, setQueuedMessages] = useState<QueuedMessage[]>([])
  const [queuePausedByTab, setQueuePausedByTab] = useState<Record<string, boolean>>({})
  const queuePausedByTabRef = useRef<Record<string, boolean>>({})
  const awaitingStopForSendNowRef = useRef<Record<string, boolean>>({})
  const providerPillsRef = useRef<HTMLDivElement | null>(null)
  const modelPickerContainerRef = useRef<HTMLDivElement | null>(null)
  // Chats whose reply is still being written while this device is offline.
  const [reconnecting, setReconnecting] = useState(false)

  useEffect(() => {
    const seed = safeChatLsGet('myos-onboarding-seed')
    if (seed) {
      setInput(seed)
      safeChatLsRemove('myos-onboarding-seed')
      return
    }
    const pending = safeChatSsGet('chat_pending_input')
    if (pending) {
      setInput(pending)
      safeChatSsRemove('chat_pending_input')
    }
  }, [])

  useEffect(() => {
    if (!chatPrefill) return
    setInput(chatPrefill)
    setChatPrefill(null)
  }, [chatPrefill, setChatPrefill])

  const [isListening, setIsListening] = useState(false)
  const speechRecRef = useRef<SpeechRecognition | null>(null)
  const [speechSupported] = useState(() =>
    !isNativeIos() &&
    isVoiceCaptureSupported() &&
    typeof window !== 'undefined' &&
    ('SpeechRecognition' in window || 'webkitSpeechRecognition' in window)
  )
  const mobileKeyboardOpen = useMobileKeyboardOpen()
  const [streamingByTab, setStreamingByTab] = useState<Record<string, boolean>>({})
  const streamingByTabRef = useRef<Record<string, boolean>>({})
  streamingByTabRef.current = streamingByTab
  const [queuedByTab, setQueuedByTab] = useState<Record<string, boolean>>({})
  const queuedByTabRef = useRef<Record<string, boolean>>({})
  queuedByTabRef.current = queuedByTab
  // Gate for the "instant thinking dots" indicator, tracked per tab so
  // switching tabs never loses a pending turn's indicator.
  const [awaitingServerByTab, setAwaitingServerByTab] = useState<Record<string, boolean>>({})
  const awaitingServerByTabRef = useRef<Record<string, boolean>>({})
  awaitingServerByTabRef.current = awaitingServerByTab
  const [progressByTab, setProgressByTab] = useState<Record<string, { step: number; maxSteps: number } | null>>({})
  const [modelByTab, setModelByTab] = useState<Record<string, string | null>>({})
  const modelByTabRef = useRef<Record<string, string | null>>({})
  modelByTabRef.current = modelByTab
  const [draftByTab, setDraftByTab] = useState<Record<string, string>>(() => {
    const all = readAllComposerDrafts()
    const texts: Record<string, string> = {}
    for (const [tabId, entry] of Object.entries(all)) {
      if (entry.text) texts[tabId] = entry.text
    }
    return texts
  })
  const draftByTabRef = useRef<Record<string, string>>({})
  draftByTabRef.current = draftByTab
  /** Unsent pictures and file per chat, so switching chats keeps them with their draft. */
  const attachmentDraftByTabRef = useRef<Record<string, { images: string[]; attachment: AttachmentFile | null }> | null>(null)
  if (attachmentDraftByTabRef.current === null) {
    const all = readAllComposerDrafts()
    const restored: Record<string, { images: string[]; attachment: AttachmentFile | null }> = {}
    for (const [tabId, entry] of Object.entries(all)) {
      if (entry.images.length > 0 || entry.attachment) {
        restored[tabId] = { images: [...entry.images], attachment: entry.attachment }
      }
    }
    attachmentDraftByTabRef.current = restored
  }

  const isStreaming = Boolean(streamingByTab[activeTabId])
  const isQueued = Boolean(queuedByTab[activeTabId])
  const placeholderAwaitingServer = Boolean(awaitingServerByTab[activeTabId])
  const stepProgress = progressByTab[activeTabId] ?? null
  const currentModel = modelByTab[activeTabId] ?? null

  // The reply each chat is waiting for. Stop and rejoining use this name, so it
  // is kept through a lost connection and forgotten when the reply ends.
  const replyIdByTabRef = useRef<Record<string, string>>({})
  const rejoinTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({})
  // Last outgoing user-turn payload per tab so a single lost send during a
  // brief disconnect can be resent automatically once without an error flash.
  const pendingOutgoingPayloadRef = useRef<
    Record<string, { assistantMessageId: string; payload: Record<string, unknown> }>
  >({})
  const autoRetriedReplyIdsRef = useRef<Set<string>>(new Set())

  const setTabStreaming = useCallback((tabId: string, value: boolean) => {
    if (!value) {
      delete awaitingStopForSendNowRef.current[tabId]
      if (!queuedByTabRef.current[tabId]) delete replyIdByTabRef.current[tabId]
    }
    setStreamingByTab(prev => {
      if (Boolean(prev[tabId]) === value) return prev
      if (!value) {
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: true }
    })
  }, [])

  const setTabQueued = useCallback((tabId: string, value: boolean) => {
    setQueuedByTab(prev => {
      if (Boolean(prev[tabId]) === value) return prev
      if (!value) {
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: true }
    })
  }, [])

  const setTabAwaitingServer = useCallback((tabId: string, value: boolean) => {
    setAwaitingServerByTab(prev => {
      if (Boolean(prev[tabId]) === value) return prev
      if (!value) {
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: true }
    })
  }, [])

  const setTabProgress = useCallback((tabId: string, value: { step: number; maxSteps: number } | null) => {
    setProgressByTab(prev => {
      if (value === null) {
        if (!(tabId in prev)) return prev
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: value }
    })
  }, [])

  const setTabModel = useCallback((tabId: string, value: string | null) => {
    setModelByTab(prev => {
      if (value === null) {
        if (!(tabId in prev)) return prev
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: value }
    })
  }, [])

  const setIsStreaming = useCallback((value: boolean) => {
    setTabStreaming(activeTabIdRef.current, value)
  }, [setTabStreaming])

  const setPlaceholderAwaitingServer = useCallback((value: boolean) => {
    setTabAwaitingServer(activeTabIdRef.current, value)
  }, [setTabAwaitingServer])

  const [activeTemplate, setActiveTemplate] = useState<{ name: string; description?: string } | null>(null)
  // Which pathway is powering this response per tab (Claude subscription,
  // Anthropic API, Codex, Gemini, etc.). Updated from backend_active events.
  const [backendByTab, setBackendByTab] = useState<Record<string, { name: string; label: string } | null>>({})
  const activeBackend = backendByTab[activeTabId] ?? null
  const setTabBackend = useCallback((tabId: string, value: { name: string; label: string } | null) => {
    setBackendByTab(prev => {
      if (value === null) {
        if (!(tabId in prev)) return prev
        const next = { ...prev }
        delete next[tabId]
        return next
      }
      return { ...prev, [tabId]: value }
    })
  }, [])
  // In-chat Memory drawer state + per-tab subtle notes shown only on turns where memory or a decision was updated.
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState(false)
  const [memoryDrawerInitialTab, setMemoryDrawerInitialTab] = useState<'memory' | 'decisions'>('memory')
  const [memoryDrawerPrefill, setMemoryDrawerPrefill] = useState<DecisionPrefill | null>(null)
  const [memoryNoteByTab, setMemoryNoteByTab] = useState<Record<string, string>>({})
  const [decisionNoteByTab, setDecisionNoteByTab] = useState<
    Record<
      string,
      {
        kind: 'saved' | 'retired' | 'ambiguous'
        action?: 'save' | 'retire'
        label: string
        key?: string
        currentId?: string
        previousEntry?: Record<string, unknown> | null
        repoRoot?: string
        candidate?: { key: string; value: string; reason?: string }
        matches?: Array<{ id: string; key: string; normalized_key: string; value: string }>
        matchCount?: number
        exactKeyMatch?: boolean
        error?: string | null
        busy?: boolean
      }
    >
  >({})
  const activeMemoryNote = Object.prototype.hasOwnProperty.call(memoryNoteByTab, activeTabId)
    ? memoryNoteByTab[activeTabId]
    : null
  const activeDecisionNote = Object.prototype.hasOwnProperty.call(decisionNoteByTab, activeTabId)
    ? decisionNoteByTab[activeTabId]
    : null
  // Copy button feedback state ("Copied" for 2 seconds).
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null)
  const copyResetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => {
    return () => {
      if (copyResetTimerRef.current !== null) {
        clearTimeout(copyResetTimerRef.current)
      }
    }
  }, [])
  const handleSaveDecisionFromMessage = useCallback((content: string, sourceProvider?: string) => {
    const lines = content
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line.length > 0 && !/^#{1,6}\s+/.test(line) && !/^```/.test(line))
    const raw = (lines[0] ?? content.trim())
      .replace(/^[-*+]\s+/, '')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/[*`~]/g, '')
      .replace(/(^|[^\w])_([^_]+)_(?=[^\w]|$)/g, '$1$2')
      .replace(/\s+/g, ' ')
      .trim()
    const sentenceMatch = raw.match(/^(.+?[.!?])(?:\s|$)/)
    const draft = (sentenceMatch ? sentenceMatch[1] : raw).slice(0, 200).trim()
    setMemoryDrawerInitialTab('decisions')
    setMemoryDrawerPrefill({
      value: draft,
      sourceProvider,
    })
    setMemoryDrawerOpen(true)
  }, [])

  const handleCopyMessage = useCallback(async (msgId: string, content: string) => {
    const ok = await copyTextToClipboard(content)
    if (!ok) return
    setCopiedMsgId(msgId)
    if (copyResetTimerRef.current !== null) {
      clearTimeout(copyResetTimerRef.current)
    }
    copyResetTimerRef.current = setTimeout(() => {
      setCopiedMsgId(curr => (curr === msgId ? null : curr))
      copyResetTimerRef.current = null
    }, 2000)
  }, [])
  // Multi-AI conversation status. When two models are talking to each
  // other, the backend emits multi_ai_status events bracketed by
  // multi_ai_turn_start and multi_ai_turn_end so we can render one bubble
  // per turn with a live thinking pill above the latest assistant row.
  // Null whenever no multi-AI exchange is in flight.
  const [multiAiStatus, setMultiAiStatus] = useState<{
    phase: 'starting' | 'thinking' | 'speaking' | 'complete'
    model?: string
    round?: number
    models?: string[]
    rounds?: number
  } | null>(null)
  // Pending peer-chat turn selection. Set when the backend sends
  // peer_chat_turns_required instead of starting the AI-to-AI
  // conversation immediately. Cleared when the user picks a count.
  const [peerChatPending, setPeerChatPending] = useState<{
    pendingId: string
    participants: string[]
    prompt: string
  } | null>(null)
  // When peer_chat_turns_required arrives, if the user pre-selected a count
  // before sending, auto-confirm instead of showing the picker again.
  const preSelectedTurnsRef = useRef<number | null>(null)
  // When the user submits a peer-chat intent prompt, we defer dispatch here
  // and show the turns picker first. Cleared after the user picks turns.
  const [pendingPeerChatText, setPendingPeerChatText] = useState<string | null>(null)
  const [pendingStructuredPicker, setPendingStructuredPicker] = useState<{
    question: string
    options: Array<{ label: string; description?: string }>
    multiSelect?: boolean
  } | null>(null)
  const [inlinePrompt, setInlinePrompt] = useState<{ label: string; placeholder: string; prefix: string } | null>(null)
  // Each chat's own plan waiting for an answer.
  const [planToAnswer, setPlanToAnswer] = useState<Record<string, { id: string; plan: string }>>({})
  const [plans, setPlans] = useState<Record<string, TaskPlan>>({})

  // Per-provider explicit model selections (persisted to localStorage and /settings).
  const selectedModelsUserEditedRef = useRef<Set<string>>(new Set())
  const [selectedModels, setSelectedModels] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = { claude: '', gemini: '', codex: '' }
    const savedClaude = safeChatLsGet(getModelStorageKey('claude'))
    if (savedClaude) {
      initial.claude = savedClaude
    } else {
      const legacyTier = safeChatSsGet('chatClaudeTier') as ClaudeTier | null
      if (legacyTier && legacyTier in LEGACY_CLAUDE_TIER_MODELS) {
        initial.claude = LEGACY_CLAUDE_TIER_MODELS[legacyTier]
      }
    }
    const savedGemini = safeChatLsGet(getModelStorageKey('gemini'))
    if (savedGemini) initial.gemini = savedGemini
    const savedCodex = safeChatLsGet(getModelStorageKey('codex'))
    if (savedCodex) initial.codex = savedCodex
    return initial
  })

  // Keep claudeTier derived cleanly from the selected Claude model for backwards compatibility.
  const [claudeTier, setClaudeTier] = useState<ClaudeTier>(() => {
    const savedClaude = safeChatLsGet(getModelStorageKey('claude'))
    if (savedClaude) return claudeTierFromModelId(savedClaude)
    const legacy = safeChatSsGet('chatClaudeTier') as ClaudeTier | null
    if (legacy === 'haiku' || legacy === 'sonnet' || legacy === 'opus') return legacy
    return 'sonnet'
  })

  const handleSelectModel = (modelId: string, tier?: string) => {
    const provider = defaultChatModel
    if (provider === 'claude' && activeTabId in tabClaudePathwayOverrideRef.current) {
      setTabClaudeModelOverride((prev) => ({ ...prev, [activeTabId]: modelId }))
      return
    }
    selectedModelsUserEditedRef.current.add(provider)
    setSelectedModels((prev) => ({ ...prev, [provider]: modelId }))
    if (provider === 'claude') {
      const derivedTier = claudeTierFromModelId(modelId, tier)
      setClaudeTier(derivedTier)
      safeChatSsSet('chatClaudeTier', derivedTier)
      setTabClaudeModelOverride((prev) => {
        if (!(activeTabId in prev)) return prev
        const next = { ...prev }
        delete next[activeTabId]
        return next
      })
    }
  }

  // In-chat Claude pathway selection. Persists via ChatModelPicker to localStorage and /settings.
  const claudePathwayUserEditedRef = useRef(false)
  const [claudePathway, setClaudePathway] = useState<ClaudePathway>(() => {
    const saved = safeChatLsGet(CLAUDE_PATHWAY_STORAGE_KEY)
    return isClaudePathway(saved) ? saved : 'auto'
  })
  // Per-chat Claude overrides (used when switching a single chat to Google plan on a Claude limit).
  // Kept strictly per tab without overwriting localStorage or /settings global defaults.
  const [tabClaudePathwayOverride, setTabClaudePathwayOverride] = useState<
    Record<string, ClaudePathway>
  >({})
  const tabClaudePathwayOverrideRef = useRef<Record<string, ClaudePathway>>({})
  tabClaudePathwayOverrideRef.current = tabClaudePathwayOverride
  const [tabClaudeModelOverride, setTabClaudeModelOverride] = useState<
    Record<string, string>
  >({})
  const effectiveClaudePathway: ClaudePathway =
    tabClaudePathwayOverride[activeTabId] ?? claudePathway
  const effectiveClaudeModelId: string =
    tabClaudeModelOverride[activeTabId] ?? selectedModels.claude ?? ''
  const effectiveClaudeTier: ClaudeTier = tabClaudeModelOverride[activeTabId]
    ? claudeTierFromModelId(tabClaudeModelOverride[activeTabId])
    : claudeTier
  const getSelectedModelForProvider = (providerKey: string): string =>
    providerKey === 'claude' ? effectiveClaudeModelId : (selectedModels[providerKey] || '')

  const handleSetClaudePathway = (p: ClaudePathway) => {
    claudePathwayUserEditedRef.current = true
    setClaudePathway(p)
    if (activeTabId in tabClaudePathwayOverrideRef.current) {
      const nextRef = { ...tabClaudePathwayOverrideRef.current }
      delete nextRef[activeTabId]
      tabClaudePathwayOverrideRef.current = nextRef
    }
    setTabClaudePathwayOverride((prev) => {
      if (!(activeTabId in prev)) return prev
      const next = { ...prev }
      delete next[activeTabId]
      return next
    })
    setTabClaudeModelOverride((prev) => {
      if (!(activeTabId in prev)) return prev
      const next = { ...prev }
      delete next[activeTabId]
      return next
    })
  }
  // Settings changes this too.
  useEffect(() => onClaudeChoice(({ pathway }) => {
    if (!pathway) return
    claudePathwayUserEditedRef.current = true
    setClaudePathway(pathway)
    safeChatLsSet(CLAUDE_PATHWAY_STORAGE_KEY, pathway)
  }), [])

  // In-chat Gemini pathway selection. Persists via ChatModelPicker to localStorage and /settings.
  const geminiPathwayUserEditedRef = useRef(false)
  const [geminiPathway, setGeminiPathway] = useState<GeminiPathway>(() => {
    const saved = safeChatLsGet(GEMINI_PATHWAY_STORAGE_KEY)
    return isGeminiPathway(saved) ? saved : 'auto'
  })
  const handleSetGeminiPathway = (p: GeminiPathway) => {
    geminiPathwayUserEditedRef.current = true
    setGeminiPathway(p)
  }

  const [continueMenuOpen, setContinueMenuOpen] = useState(false)
  const continueMenuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!continueMenuOpen) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setContinueMenuOpen(false)
      }
    }
    const handleMouseDown = (event: MouseEvent) => {
      if (
        continueMenuRef.current &&
        !continueMenuRef.current.contains(event.target as Node)
      ) {
        setContinueMenuOpen(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('mousedown', handleMouseDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('mousedown', handleMouseDown)
    }
  }, [continueMenuOpen])

  // Per-tab id of the assistant bubble currently receiving streaming tokens.
  // Kept per chat so switching tabs never wipes a background group reply's
  // bubble routing.
  const currentBubbleIdByTabRef = useRef<Record<string, string | null>>({})
  // Turn queue: if a second message is sent while the first is still
  // streaming, it goes here and fires after the done event clears the
  // in-flight flag. Prevents two simultaneous turns from colliding on
  // the shared bubble pointer and routing tokens to the wrong bubble.
  // Kept per chat, so switching chats never throws a waiting message away.
  const turnQueuesRef = useRef<Record<string, QueuedMessage[]>>({})
  const turnInFlightRef = useRef(false)
  // Stable ref to the latest sendMessage so the done-handler drain can
  // call it without capturing a stale closure.
  const sendMessageRef = useRef<
    (
      text: string,
      options?: {
        modelOverride?: string
        forceSingleModel?: boolean
        skipConsentCheck?: boolean
        fromComposer?: boolean
        fromQueue?: boolean
        targetProvider?: string
        targetModel?: string | null
        effectiveSideBySide?: boolean
        queued?: QueuedMessage
        note?: string
        followUpOf?: string
      },
    ) => boolean
  >(() => false)
  const tackKeyHandlerRef = useRef<((e: React.KeyboardEvent) => boolean) | null>(null)
  // Per-tab map from model name ("claude", "gemini") to the bubble id
  // currently receiving that model's tokens. Populated on multi_ai_turn_start
  // and cleared on multi_ai_turn_end / turn completion / tab close.
  const bubbleIdByModelByTabRef = useRef<Record<string, Map<string, string>>>({})
  // Tracks optimistic broadcast placeholder bubble IDs: `all` holds every
  // pre-created placeholder for the turn, while `unopened` holds those not yet
  // confirmed by multi_ai_turn_start or tokens so done can prune untouched
  // columns (e.g. if a provider was not configured on the backend).
  const unopenedPlaceholderIdsByTabRef = useRef<
    Record<string, { all: Set<string>; unopened: Set<string> }>
  >({})
  const getBubbleMapForTab = (tabId: string): Map<string, string> => {
    let map = bubbleIdByModelByTabRef.current[tabId]
    if (!map) {
      map = new Map()
      bubbleIdByModelByTabRef.current[tabId] = map
    }
    return map
  }
  const clearBubbleTrackingForTab = (tabId: string) => {
    delete currentBubbleIdByTabRef.current[tabId]
    delete bubbleIdByModelByTabRef.current[tabId]
    delete unopenedPlaceholderIdsByTabRef.current[tabId]
  }
  const findBubbleIndexForTab = (
    msgs: Message[],
    tabId: string,
    model?: string,
  ): number => {
    const normalizedModel = model?.trim().toLowerCase()
    const map = bubbleIdByModelByTabRef.current[tabId]
    const mappedId =
      (model && map?.get(model)) ||
      (normalizedModel && map?.get(normalizedModel)) ||
      undefined
    if (mappedId) {
      const idx = msgs.findIndex(m => m.id === mappedId)
      if (idx !== -1) return idx
    }
    if (normalizedModel) {
      for (let i = msgs.length - 1; i >= 0; i--) {
        if (msgs[i].role === 'assistant' && msgs[i].model?.trim().toLowerCase() === normalizedModel) {
          return i
        }
      }
    }
    const currentId = currentBubbleIdByTabRef.current[tabId]
    if (currentId) {
      const idx = msgs.findIndex(m => m.id === currentId)
      if (idx !== -1) return idx
    }
    return msgs.length - 1
  }
  // State-backed mirror of the active tab's bubbleIdByModelByTabRef so bubble
  // renders can show a thinking indicator for every model currently in flight.
  const [activeStreamingBubbleIds, setActiveStreamingBubbleIds] = useState<Set<string>>(new Set())
  const [replyingTo, setReplyingTo] = useState<string | null>(null)
  // Set of thread root ids that are currently collapsed.
  const [collapsedThreads, setCollapsedThreads] = useState<Set<string>>(new Set())
  const toggleThread = useCallback((threadRootId: string) => {
    setCollapsedThreads(prev => {
      const next = new Set(prev)
      if (next.has(threadRootId)) {
        next.delete(threadRootId)
      } else {
        next.add(threadRootId)
      }
      return next
    })
  }, [])
  const [showGiphy, setShowGiphy] = useState(false)
  const [giphyInitialSearch, setGiphyInitialSearch] = useState('')
  const [pendingImages, setPendingImages] = useState<string[]>(() => readComposerDraft(activeTabId)?.images ?? [])
  const pendingImagesRef = useRef<string[]>(pendingImages)
  pendingImagesRef.current = pendingImages
  // Slash command popover state
  const [slashQuery, setSlashQuery] = useState<string | null>(null) // null = closed, '' = open with no filter
  const [slashActiveIndex, setSlashActiveIndex] = useState(0)
  const [showNeedleModal, setShowNeedleModal] = useState(false)
  const [showSpecWizard, setShowSpecWizard] = useState(false)
  // Cache ratio for the most recent turn: cache_read / (cache_read + cache_creation).
  // null = no data (first turn or non-caching backend). Cleared on each new send.
  const [lastCacheRatio, setLastCacheRatio] = useState<number | null>(null)
  const [showAttachmentPicker, setShowAttachmentPicker] = useState(false)
  const [pendingAttachment, setPendingAttachment] = useState<AttachmentFile | null>(
    () => readComposerDraft(activeTabId)?.attachment ?? null,
  )
  const pendingAttachmentRef = useRef<AttachmentFile | null>(pendingAttachment)
  pendingAttachmentRef.current = pendingAttachment

  const syncTabDraft = useCallback(
    (tabId: string, text: string, images: string[], attachment: AttachmentFile | null) => {
      if (!tabId) return
      writeComposerDraft(tabId, { text, images, attachment })
      setDraftByTab((prev) => {
        if (!text) {
          if (!(tabId in prev)) return prev
          const next = { ...prev }
          delete next[tabId]
          return next
        }
        if (prev[tabId] === text) return prev
        return { ...prev, [tabId]: text }
      })
      const currentAtt = attachmentDraftByTabRef.current ?? {}
      if (images.length > 0 || attachment) {
        attachmentDraftByTabRef.current = {
          ...currentAtt,
          [tabId]: { images: [...images], attachment },
        }
      } else if (tabId in currentAtt) {
        const next = { ...currentAtt }
        delete next[tabId]
        attachmentDraftByTabRef.current = next
      }
    },
    [],
  )

  const loadTabDraftIntoComposer = useCallback((tabId: string) => {
    const persisted = readComposerDraft(tabId)
    const text = persisted?.text ?? draftByTabRef.current[tabId] ?? ''
    const att = persisted
      ? { images: persisted.images, attachment: persisted.attachment }
      : attachmentDraftByTabRef.current?.[tabId]
    const images = att?.images ? [...att.images] : []
    const attachment = att?.attachment ?? null
    inputValueRef.current = text
    pendingImagesRef.current = images
    pendingAttachmentRef.current = attachment
    setInput(text)
    setPendingImages(images)
    setPendingAttachment(attachment)
  }, [])

  const clearTabDraft = useCallback((tabId: string) => {
    if (!tabId) return
    deleteComposerDraft(tabId)
    setDraftByTab((prev) => {
      if (!(tabId in prev)) return prev
      const next = { ...prev }
      delete next[tabId]
      return next
    })
    const currentAtt = attachmentDraftByTabRef.current ?? {}
    if (tabId in currentAtt) {
      const next = { ...currentAtt }
      delete next[tabId]
      attachmentDraftByTabRef.current = next
    }
  }, [])

  const setPendingImagesForActiveTab = useCallback(
    (updater: string[] | ((prev: string[]) => string[])) => {
      const nextImages = typeof updater === 'function' ? updater(pendingImagesRef.current) : updater
      pendingImagesRef.current = nextImages
      setPendingImages(nextImages)
      syncTabDraft(activeTabIdRef.current, inputValueRef.current, nextImages, pendingAttachmentRef.current)
    },
    [syncTabDraft],
  )

  const setPendingAttachmentForActiveTab = useCallback(
    (nextAttachment: AttachmentFile | null) => {
      pendingAttachmentRef.current = nextAttachment
      setPendingAttachment(nextAttachment)
      syncTabDraft(activeTabIdRef.current, inputValueRef.current, pendingImagesRef.current, nextAttachment)
    },
    [syncTabDraft],
  )

  // Flush the active tab's unsent draft when ChatPanel unmounts (for example,
  // navigating away to Plans or Tasks) or when the browser tab unloads so
  // nothing typed or attached is lost while typing remains debounced.
  useEffect(() => {
    const flushOnHide = () => {
      flushComposerDraftsToSessionStorage()
    }
    window.addEventListener('pagehide', flushOnHide)
    window.addEventListener('beforeunload', flushOnHide)
    return () => {
      window.removeEventListener('pagehide', flushOnHide)
      window.removeEventListener('beforeunload', flushOnHide)
      const tabId = activeTabIdRef.current
      if (tabId) {
        writeComposerDraft(
          tabId,
          {
            text: inputValueRef.current,
            images: pendingImagesRef.current,
            attachment: pendingAttachmentRef.current,
          },
          { immediate: true },
        )
      }
      flushComposerDraftsToSessionStorage()
    }
  }, [])

  /** Counts what the person themselves opened, started or sent. */
  const picksRef = useRef(0)
  // Chats started or written in since this screen opened, before or after the
  // saved ones arrived.
  const usedHereRef = useRef<Set<string>>(new Set())
  const renamedHereRef = useRef<Map<string, string>>(new Map())
  const archivedHereRef = useRef<Map<string, boolean>>(new Map())
  const rejoinReplyRef = useRef<(tabId: string) => void>(() => {})
  const revOnlyTabsRef = useRef<{ tabs: ChatTab[]; activeTabId: string } | null>(null)
  // Alias map from an old deleted cached tab ID to its rescued fresh ID so
  // any in-flight WebSocket frames tagged with the old tab_id still land cleanly.
  const rekeyedTabIdRef = useRef<Record<string, string>>({})
  const draftsRef = useRef<{ writing: boolean; tabIds: string[] }>({ writing: false, tabIds: [] })
  draftsRef.current = {
    writing: Boolean(input || pendingImages.length > 0 || pendingAttachment),
    tabIds: [...new Set([...Object.keys(draftByTab), ...Object.keys(attachmentDraftByTabRef.current ?? {})])],
  }

  /**
   * Reconciles chats saved on the server with local state for both startup
   * hydration and live reconnect sync. Respects server-side deleted_tab_ids:
   * untouched deleted tabs are dropped (even when serverTabs is empty), while
   * touched ones (draft, unsaved local activity, or active stream) are rescued
   * onto a fresh ID so the server tombstone never drops them.
   */
  const applyServerHistory = useCallback((
    data: ChatHistoryPayload,
    options: { initial: boolean; picksBefore?: number },
  ) => {
    const serverTabs = Array.isArray(data?.tabs) ? data.tabs : []
    const serverDeleted =
      data?.deleted_tab_ids && typeof data.deleted_tab_ids === 'object'
        ? data.deleted_tab_ids
        : {}
    const clearedAtMs = data?.cleared_at ? new Date(data.cleared_at).getTime() : 0
    const historyWasCleared = Number.isFinite(clearedAtMs) && clearedAtMs > 0
    const { writing, tabIds } = draftsRef.current
    const open = activeTabIdRef.current
    const localTabs = tabsRef.current

    const moveRecordKey = <T,>(rec: Record<string, T>, from: string, to: string): Record<string, T> => {
      if (!(from in rec)) return rec
      const next = { ...rec, [to]: rec[from] }
      delete next[from]
      return next
    }

    const rekeyTabState = (oldId: string, freshId: string) => {
      const wasStreaming = Boolean(streamingByTabRef.current[oldId])
      const hadReplyId = Boolean(replyIdByTabRef.current[oldId])
      rekeyedTabIdRef.current[oldId] = freshId
      if (usedHereRef.current.has(oldId)) {
        usedHereRef.current.delete(oldId)
        usedHereRef.current.add(freshId)
      }
      if (cacheHydratedTabIdsRef.current.has(oldId)) {
        cacheHydratedTabIdsRef.current.delete(oldId)
        cacheHydratedTabIdsRef.current.add(freshId)
      }
      if (legacyCacheTabIdsRef.current.has(oldId)) {
        legacyCacheTabIdsRef.current.delete(oldId)
        legacyCacheTabIdsRef.current.add(freshId)
      }
      if (sentInSessionTabIdsRef.current.has(oldId)) {
        sentInSessionTabIdsRef.current.delete(oldId)
        sentInSessionTabIdsRef.current.add(freshId)
      }
      if (oldId in pendingOutgoingPayloadRef.current) {
        const entry = pendingOutgoingPayloadRef.current[oldId]
        delete pendingOutgoingPayloadRef.current[oldId]
        pendingOutgoingPayloadRef.current[freshId] = {
          assistantMessageId: entry.assistantMessageId,
          payload: { ...entry.payload, tab_id: freshId },
        }
      }
      if (renamedHereRef.current.has(oldId)) {
        const prevName = renamedHereRef.current.get(oldId)!
        renamedHereRef.current.delete(oldId)
        renamedHereRef.current.set(freshId, prevName)
      }
      if (archivedHereRef.current.has(oldId)) {
        const prevArchived = archivedHereRef.current.get(oldId)!
        archivedHereRef.current.delete(oldId)
        archivedHereRef.current.set(freshId, prevArchived)
      }
      draftByTabRef.current = moveRecordKey(draftByTabRef.current, oldId, freshId)
      setDraftByTab(prev => moveRecordKey(prev, oldId, freshId))
      attachmentDraftByTabRef.current = moveRecordKey(attachmentDraftByTabRef.current ?? {}, oldId, freshId)
      moveComposerDraftKey(oldId, freshId)
      streamingByTabRef.current = moveRecordKey(streamingByTabRef.current, oldId, freshId)
      setStreamingByTab(prev => moveRecordKey(prev, oldId, freshId))
      queuedByTabRef.current = moveRecordKey(queuedByTabRef.current, oldId, freshId)
      setQueuedByTab(prev => moveRecordKey(prev, oldId, freshId))
      awaitingServerByTabRef.current = moveRecordKey(awaitingServerByTabRef.current, oldId, freshId)
      setAwaitingServerByTab(prev => moveRecordKey(prev, oldId, freshId))
      setProgressByTab(prev => moveRecordKey(prev, oldId, freshId))
      modelByTabRef.current = moveRecordKey(modelByTabRef.current, oldId, freshId)
      setModelByTab(prev => moveRecordKey(prev, oldId, freshId))
      setBackendByTab(prev => moveRecordKey(prev, oldId, freshId))
      setHistoryTrimNoticeByTab(prev => moveRecordKey(prev, oldId, freshId))
      setPlanToAnswer(prev => moveRecordKey(prev, oldId, freshId))
      replyIdByTabRef.current = moveRecordKey(replyIdByTabRef.current, oldId, freshId)
      currentBubbleIdByTabRef.current = moveRecordKey(currentBubbleIdByTabRef.current, oldId, freshId)
      bubbleIdByModelByTabRef.current = moveRecordKey(bubbleIdByModelByTabRef.current, oldId, freshId)
      turnQueuesRef.current = moveRecordKey(turnQueuesRef.current, oldId, freshId)
      receivedAnyServerEventByTabRef.current = moveRecordKey(receivedAnyServerEventByTabRef.current, oldId, freshId)
      if (pendingCancelAcksRef.current.has(oldId)) {
        pendingCancelAcksRef.current.set(freshId, pendingCancelAcksRef.current.get(oldId)!)
        pendingCancelAcksRef.current.delete(oldId)
      }
      if (wasStreaming && hadReplyId) {
        rejoinReplyRef.current(freshId)
      }
      const hadRejoinTimer = Boolean(rejoinTimersRef.current[oldId])
      if (hadRejoinTimer) {
        clearTimeout(rejoinTimersRef.current[oldId])
        delete rejoinTimersRef.current[oldId]
        rejoinTimersRef.current[freshId] = setTimeout(() => rejoinReplyRef.current(freshId), 3000)
      }
    }

    const isTouched = (tabId: string) =>
      tabIds.includes(tabId) ||
      (writing && tabId === open) ||
      usedHereRef.current.has(tabId) ||
      Boolean(
        streamingByTabRef.current[tabId] ||
        queuedByTabRef.current[tabId] ||
        awaitingServerByTabRef.current[tabId],
      )

    const rescuedMap = new Map<string, string>()
    const clearedEmptyRescuedIds = new Set<string>()
    const clearedPostClearRescuedIds = new Set<string>()
    const clearedCacheStrippedIds = new Set<string>()
    const cachedMsgIdsToStrip = new Set(cacheHydratedMessageIdsRef.current)
    const droppedDeletedIds = new Set<string>()
    for (const tab of localTabs) {
      const isCacheHydratedSentBeforeClear =
        historyWasCleared &&
        cacheHydratedTabIdsRef.current.has(tab.id) &&
        sentInSessionTabIdsRef.current.has(tab.id)
      const isCacheHydratedCleared =
        historyWasCleared &&
        cacheHydratedTabIdsRef.current.has(tab.id) &&
        !sentInSessionTabIdsRef.current.has(tab.id)
      if (!(tab.id in serverDeleted) && !isCacheHydratedCleared && !isCacheHydratedSentBeforeClear) continue
      if (tab.id in closedTabIdsRef.current) {
        droppedDeletedIds.add(tab.id)
      } else if (isCacheHydratedSentBeforeClear) {
        clearedCacheStrippedIds.add(tab.id)
        let targetId = tab.id
        if (tab.id in serverDeleted) {
          const freshId = genId()
          rescuedMap.set(tab.id, freshId)
          rekeyTabState(tab.id, freshId)
          targetId = freshId
          cacheHydratedTabIdsRef.current.delete(freshId)
        }
        cacheHydratedTabIdsRef.current.delete(tab.id)
        if (targetId in pendingOutgoingPayloadRef.current) {
          const entry = pendingOutgoingPayloadRef.current[targetId]
          if (Array.isArray(entry.payload.messages)) {
            pendingOutgoingPayloadRef.current[targetId] = {
              ...entry,
              payload: {
                ...entry.payload,
                messages: entry.payload.messages.filter((m: unknown) => {
                  const id = (m as { id?: unknown })?.id
                  return typeof id !== 'string' || !cachedMsgIdsToStrip.has(id)
                }),
              },
            }
          }
        }
      } else if (historyWasCleared) {
        const hasDraft = tabIds.includes(tab.id) || (writing && tab.id === open)
        const isActiveReply = Boolean(
          streamingByTabRef.current[tab.id] ||
          queuedByTabRef.current[tab.id] ||
          awaitingServerByTabRef.current[tab.id],
        )
        const hasPostClearReply =
          isActiveReply &&
          tab.messages.some((m) => Boolean(m.timestamp) && new Date(m.timestamp!).getTime() > clearedAtMs)
        if (hasPostClearReply) {
          const freshId = genId()
          rescuedMap.set(tab.id, freshId)
          clearedPostClearRescuedIds.add(tab.id)
          rekeyTabState(tab.id, freshId)
        } else if (hasDraft) {
          const freshId = genId()
          rescuedMap.set(tab.id, freshId)
          clearedEmptyRescuedIds.add(tab.id)
          draftByTabRef.current = moveRecordKey(draftByTabRef.current, tab.id, freshId)
          setDraftByTab(prev => moveRecordKey(prev, tab.id, freshId))
          attachmentDraftByTabRef.current = moveRecordKey(attachmentDraftByTabRef.current ?? {}, tab.id, freshId)
          moveComposerDraftKey(tab.id, freshId)
          usedHereRef.current.delete(tab.id)
          usedHereRef.current.add(freshId)
          cacheHydratedTabIdsRef.current.delete(tab.id)
          renamedHereRef.current.delete(tab.id)
          archivedHereRef.current.delete(tab.id)
        } else {
          droppedDeletedIds.add(tab.id)
          cacheHydratedTabIdsRef.current.delete(tab.id)
        }
      } else if (!isTouched(tab.id)) {
        droppedDeletedIds.add(tab.id)
        cacheHydratedTabIdsRef.current.delete(tab.id)
      } else {
        const freshId = genId()
        rescuedMap.set(tab.id, freshId)
        rekeyTabState(tab.id, freshId)
      }
    }
    for (const st of serverTabs) {
      cacheHydratedTabIdsRef.current.delete(st.id)
    }
    legacyCacheTabIdsRef.current.clear()

    const mapRescuedTab = (t: ChatTab): ChatTab => {
      const freshId = rescuedMap.get(t.id)
      if (clearedCacheStrippedIds.has(t.id)) {
        const keptMessages = t.messages.filter(m => !cachedMsgIdsToStrip.has(m.id))
        const nextId = freshId ?? t.id
        const nextName = renamedHereRef.current.has(nextId) ? t.name : deriveTabName(keptMessages)
        return { ...t, id: nextId, name: nextName, messages: keptMessages, updatedAt: new Date().toISOString() }
      }
      if (!freshId) return t
      if (clearedEmptyRescuedIds.has(t.id)) {
        return { id: freshId, name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
      }
      if (clearedPostClearRescuedIds.has(t.id)) {
        const postClearMessages = t.messages.filter(
          (m) => Boolean(m.timestamp) && new Date(m.timestamp!).getTime() > clearedAtMs,
        )
        return { id: freshId, name: 'New Chat', messages: postClearMessages, updatedAt: new Date().toISOString() }
      }
      return { ...t, id: freshId }
    }

    const effectiveOpen = rescuedMap.get(open) ?? open
    if (effectiveOpen !== open) {
      activeTabIdRef.current = effectiveOpen
    }

    if (serverTabs.length === 0) {
      if (rescuedMap.size === 0 && droppedDeletedIds.size === 0 && clearedCacheStrippedIds.size === 0) {
        return
      }
      const remaining = localTabs
        .filter(t => !droppedDeletedIds.has(t.id))
        .map(mapRescuedTab)
      const fallbackTab: ChatTab | null =
        remaining.length === 0
          ? { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
          : null
      setTabs(prev => {
        const next = prev
          .filter(t => !droppedDeletedIds.has(t.id))
          .map(mapRescuedTab)
        return next.length > 0
          ? next
          : [fallbackTab ?? { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }]
      })
      if (fallbackTab) {
        activeTabIdRef.current = fallbackTab.id
        setActiveTabId(fallbackTab.id)
        loadTabDraftIntoComposer(fallbackTab.id)
      } else if (droppedDeletedIds.has(open)) {
        const nextId = remaining[0].id
        activeTabIdRef.current = nextId
        setActiveTabId(nextId)
        loadTabDraftIntoComposer(nextId)
      } else if (effectiveOpen !== open) {
        setActiveTabId(effectiveOpen)
      }
      return
    }

    const used = new Set([
      ...usedHereRef.current,
      ...tabIds.map(id => rescuedMap.get(id) ?? id),
      ...(writing ? [effectiveOpen] : []),
      ...rescuedMap.values(),
    ])

    // On startup, if the opening tab isn't in serverTabs (e.g. legacy cached
    // bare-array messages with a temporary random ID) and the user only typed a
    // draft without sending/renaming/archiving, re-point it to the matching
    // server tab instead of forking a duplicate chat.
    let matchedCachedServerId: string | null = null
    if (
      options.initial &&
      !rescuedMap.has(open) &&
      !droppedDeletedIds.has(open) &&
      !serverTabs.some(t => t.id === open) &&
      !usedHereRef.current.has(open)
    ) {
      const openTab = localTabs.find(t => t.id === open)
      const cachedMsgIds = new Set((openTab?.messages ?? []).map(m => m.id).filter(Boolean))
      if (cachedMsgIds.size > 0) {
        const activeServer = serverTabs.find(t => t.id === data.active_tab_id && t.messages.some(m => cachedMsgIds.has(m.id)))
        const anyServer = activeServer ?? serverTabs.find(t => t.messages.some(m => cachedMsgIds.has(m.id)))
        if (anyServer && !(anyServer.id in closedTabIdsRef.current)) {
          matchedCachedServerId = anyServer.id
        }
      }
    }
    if (matchedCachedServerId) {
      used.delete(open)
      draftByTabRef.current = moveRecordKey(draftByTabRef.current, open, matchedCachedServerId)
      setDraftByTab(prev => moveRecordKey(prev, open, matchedCachedServerId!))
      attachmentDraftByTabRef.current = moveRecordKey(attachmentDraftByTabRef.current ?? {}, open, matchedCachedServerId)
      moveComposerDraftKey(open, matchedCachedServerId)
    }

    setTabs(prev => {
      const normalizedPrev = prev
        .filter(t => !droppedDeletedIds.has(t.id))
        .map(mapRescuedTab)
      return mergeServerHistoryTabs(
        options.initial ? normalizedPrev.filter(t => used.has(t.id)) : normalizedPrev,
        serverTabs,
        closedTabIdsRef.current,
        streamingByTabRef.current,
        renamedHereRef.current,
        archivedHereRef.current,
      )
    })

    if (matchedCachedServerId) {
      activeTabIdRef.current = matchedCachedServerId
      setActiveTabId(matchedCachedServerId)
      return
    }

    if (options.initial) {
      const isThere = (id?: string) =>
        Boolean(id) &&
        !(id! in closedTabIdsRef.current) &&
        !droppedDeletedIds.has(id!) &&
        (used.has(id!) || serverTabs.some(t => t.id === id))
      if (isThere(effectiveOpen) && (used.has(effectiveOpen) || picksRef.current !== (options.picksBefore ?? picksRef.current))) {
        if (effectiveOpen !== open) {
          setActiveTabId(effectiveOpen)
        }
        return
      }
      const nextActive = isThere(data.active_tab_id)
        ? data.active_tab_id!
        : (serverTabs.find(t => isThere(t.id)) ?? serverTabs[0]).id
      activeTabIdRef.current = nextActive
      setActiveTabId(nextActive)
      if (nextActive !== open) {
        loadTabDraftIntoComposer(nextActive)
      }
      return
    }

    if (effectiveOpen !== open) {
      setActiveTabId(effectiveOpen)
    } else if (droppedDeletedIds.has(open)) {
      const isAvailable = (id?: string) =>
        Boolean(id) && !(id! in closedTabIdsRef.current) && !droppedDeletedIds.has(id!)
      const rawNext =
        (isAvailable(data.active_tab_id) && serverTabs.some(t => t.id === data.active_tab_id)
          ? data.active_tab_id
          : serverTabs.find(t => isAvailable(t.id))?.id) ??
        localTabs.find(t => isAvailable(t.id))?.id
      const nextActive = rawNext ? (rescuedMap.get(rawNext) ?? rawNext) : undefined
      if (nextActive) {
        activeTabIdRef.current = nextActive
        setActiveTabId(nextActive)
        if (nextActive !== open) {
          loadTabDraftIntoComposer(nextActive)
        }
      }
    }
  }, [loadTabDraftIntoComposer])

  const takeSavedChats = useCallback(
    (data: ChatHistoryPayload, picksBefore: number) => {
      applyServerHistory(data, { initial: true, picksBefore })
    },
    [applyServerHistory],
  )

  /** Nothing that was running or waiting carries over to another computer or the demo. */
  const forgetReplies = useCallback(() => {
    Object.values(rejoinTimersRef.current).forEach(clearTimeout)
    rejoinTimersRef.current = {}
    replyIdByTabRef.current = {}
    stoppedRepliesRef.current.clear()
    currentBubbleIdByTabRef.current = {}
    bubbleIdByModelByTabRef.current = {}
    pendingCancelAcksRef.current.clear()
    usedHereRef.current.clear()
    cacheHydratedTabIdsRef.current.clear()
    cacheHydratedMessageIdsRef.current.clear()
    legacyCacheTabIdsRef.current.clear()
    sentInSessionTabIdsRef.current.clear()
    pendingOutgoingPayloadRef.current = {}
    autoRetriedReplyIdsRef.current.clear()
    renamedHereRef.current.clear()
    archivedHereRef.current.clear()
    rekeyedTabIdRef.current = {}
    setPlanToAnswer({})
    setReconnecting(false)
  }, [])
  const [commandHistory, setCommandHistory] = useState<string[]>([])
  const [historyIndex, setHistoryIndex] = useState(-1)
  const lastEscRef = useRef(0)
  const lastUpRef = useRef(0)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const imageFileInputRef = useRef<HTMLInputElement>(null)
  // Grace-window state for the "Done." fallback.
  // When `done` arrives we do not immediately show "Done." because some
  // providers (notably Gemini) send a `done` event before the last text
  // tokens have been flushed through the WebSocket. Instead we start a
  // 500ms timer per message. If a token lands within that window the
  // timer is cancelled and "Done." never flashes. Only after the timer
  // fires with no new tokens do we mark the message as confirmed-final.
  // confirmedDoneIds drives the fallback render so the bubble is never
  // blank on a genuine tool-only turn, but also never shows "Done."
  // while Gemini's text is still on its way.
  const doneGraceTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map())
  const [confirmedDoneIds, setConfirmedDoneIds] = useState<Set<string>>(new Set())
  // Track which bubble IDs received at least one text token. When the
  // grace window fires and 0 tokens were received, we know the model
  // produced no content and should show a retry prompt, not "Done.".
  const bubbleGotTokensRef = useRef<Set<string>>(new Set())
  // Track per-tab whether we have received any real server event (token,
  // thinking, tool_use, multi_ai_status, etc.) for the current turn. This
  // prevents the dead-backend timer from firing after the server has started
  // responding but before text tokens have landed.
  const receivedAnyServerEventByTabRef = useRef<Record<string, boolean>>({})
  // ETA tracking for the countdown shown during AI response generation.
  // turnStartRef: timestamp when the current send fired.
  // turnDurationHistoryRef: rolling last-5 completed turn durations (ms).
  // etaMs: estimated total duration for this turn, set on each send.
  // etaSeconds: countdown display value, ticked via setInterval.
  const turnStartRef = useRef<number | null>(null)
  const turnDurationHistoryRef = useRef<number[]>([])
  const [etaMs, setEtaMs] = useState<number | null>(null)
  const [etaSeconds, setEtaSeconds] = useState<number | null>(null)
  // Deduplicate lastMessage processing. The useEffect depends on
  // [lastMessage, currentModel]. When sendMessage sets currentModel the
  // effect re-runs with the stale lastMessage from the previous turn,
  // causing a phantom `done` to fire against the new turn's assistant
  // bubble. By tracking the last-processed reference we skip the
  // duplicate. This ref is NOT reset when a new turn starts because
  // the new turn's first real event will be a different object reference.
  // Per-tab count of Stop presses whose server ack (done, cancelled:true)
  // has not arrived yet.
  const pendingCancelAcksRef = useRef<Map<string, number>>(new Map())
  /** Takes one answer to a Stop off the list. False when none was expected. */
  const heardAboutStop = (tabId: string): boolean => {
    const pending = pendingCancelAcksRef.current.get(tabId) ?? 0
    if (pending > 1) pendingCancelAcksRef.current.set(tabId, pending - 1)
    else pendingCancelAcksRef.current.delete(tabId)
    return pending > 0
  }
  // Replies the person stopped. Their last words may still arrive.
  const stoppedRepliesRef = useRef<Set<string>>(new Set())
  const processedMessageRef = useRef<unknown>(null)
  // Tracked background agents spawned from chat via the spawn_agent
  // tool. Each entry is polled every ~30s; on a terminal transition
  // we append a plain-language bubble and drop the entry so the
  // effect stops polling. Without this the chat goes silent after the
  // "Spawn agent" card until the user asks manually, which was the
  // feedback regression seen on optimize-inline-chat-speed.
  type TrackedAgent = { name: string }
  const [trackedAgents, setTrackedAgents] = useState<TrackedAgent[]>([])
  const [parkedTasks, setParkedTasks] = useState<ParkedTask[]>([])
  // →1733: live status during streaming
  const [liveElapsedSec, setLiveElapsedSec] = useState<number | null>(null)
  const [liveStreamedChars, setLiveStreamedChars] = useState(0)

  // Push-fed running set from useRunningAgentsStore. When a tracked
  // agent disappears from this set, the banner hides instantly.
  // lastTerminatedAgent is set by the WS delta handler in useRunningAgentsFeed
  // when the backend pushes a terminal event with feedback, replacing the 30s poll.
  const runningAgentsList = useRunningAgentsStore(s => s.agents)
  const runningAgentsConnected = useRunningAgentsStore(s => s.connected)
  const lastTerminatedAgent = useRunningAgentsStore(s => s.lastTerminatedAgent)
  // Names we've confirmed in a running snapshot at least once. Without
  // this gate, an agent spawned right after a snapshot would be dropped
  // before it ever appeared in the next push.
  const seenRunningRef = useRef<Set<string>>(new Set())

  const { connect, reconnect, disconnect, send, lastMessage: wsLastMessage, isConnected: wsConnected } = useWebSocket('/ws/chat', false, CHAT_SOCKET_OPTIONS)
  const [historySaveError, setHistorySaveError] = useState(false)
  const lastMessage = demoMode ? demoLastMessage : wsLastMessage
  const isConnected = demoMode ? true : wsConnected
  const { confirm, confirmProps } = useConfirm()
  const chatModels = useChatModels()

  const panelVisible = fullPage || chatOpen
  const { chats: recentExternalChats, unavailable: externalUnavailable } = useLiveChats({
    enabled: panelVisible,
  })
  const { chats: allExternalChats, needDays, loadingOlder } = useOlderChats(recentExternalChats)
  const [selectedExternalChatKey, setSelectedExternalChatKey] = useState<string | null>(null)
  const [resolvedApprovalIds, setResolvedApprovalIds] = useState<Set<string>>(() => new Set())
  const [externalMessages, setExternalMessages] = useState<LiveChatMessage[] | null>(null) // null until the chat has loaded
  const [modelLimits, setModelLimits] = useState<ModelLimitsResponse | null>(null)
  const modelLimitsFetchedAtRef = useRef<number>(0)
  const [continueConfirmEvict, setContinueConfirmEvict] = useState<{ provider: Provider } | null>(null)
  const chatWorkInnerRef = useRef<HTMLDivElement | null>(null)

  const selectedExternalChat = useMemo<LiveChat | null>(() => {
    if (!selectedExternalChatKey) return null
    return allExternalChats.find((c) => c.key === selectedExternalChatKey) ?? null
  }, [allExternalChats, selectedExternalChatKey])

  const [nativePage, setNativePage] = useState<LiveChatPage>()
  const workspaceScopeKey = selectedExternalChat
    ? `ext:${selectedExternalChat.key}`
    : `tab:${activeTabId}`
  workspaceScopeRef.current = workspaceScopeKey
  const workspaceTabs = workspaceTabsByChat[workspaceScopeKey] ?? []
  const workspaceActiveTabId = workspaceActiveTabByChat[workspaceScopeKey] ?? 'steps'

  useEffect(() => {
    setNativePage(undefined)
    setExternalMessages(null)
    setContinueConfirmEvict(null)
  }, [selectedExternalChatKey])

  useEffect(() => {
    if (!panelVisible) return
    const now = Date.now()
    if (modelLimits && now - modelLimitsFetchedAtRef.current < MODEL_LIMITS_CACHE_TTL_MS) return
    let cancelled = false
    Promise.resolve(api.get<ModelLimitsResponse>('/usage/model-limits'))
      .then((data) => {
        if (cancelled || !data || typeof data !== 'object') return
        modelLimitsFetchedAtRef.current = Date.now()
        setModelLimits(data)
      })
      .catch(() => {
        // Gracefully ignore missing/404 limits; chat and Continue here still work without them.
      })
    return () => {
      cancelled = true
    }
  }, [panelVisible, selectedExternalChat, modelLimits])

  const availableProviders = useMemo<Provider[] | null>(() => {
    if (chatModels === DEFAULT_CHAT_MODELS) return null
    return chatModels
      .filter(
        (m): m is ChatModel & { key: Provider } =>
          m.state === 'ready' && (m.key === 'claude' || m.key === 'codex' || m.key === 'gemini'),
      )
      .map((m) => m.key)
  }, [chatModels])

  const continueDraft = useMemo(() => {
    if (!selectedExternalChat) return null
    const context = [
      nativePage?.cwd && 'Project folder: ' + nativePage.cwd,
      ...(nativePage?.task_plan?.todos.map(todo => '[' + todo.status + '] ' + todo.subject) ?? []),
      ...(nativePage?.changed_files?.files.map(file => 'Changed: ' + file.path) ?? []),
    ].filter(Boolean).join('\n').slice(0, 6000)
    const draft = buildContinuedChatDraft({
      chat: selectedExternalChat,
      messages: externalMessages ?? [],
      existingTabs: tabs,
      modelLimits,
      availableProviders,
      artifacts: externalAntigravityArtifacts,
    })
    if (context && draft.kind === 'create') {
      draft.messages.push({ id: genId(), role: 'assistant', content: context, model: selectedExternalChat.provider })
    } else if (context && draft.kind === 'prefill_draft') {
      draft.draftText = [draft.draftText, context].filter(Boolean).join('\n\n')
    }
    return draft
  }, [selectedExternalChat, nativePage, externalMessages, tabs, modelLimits, availableProviders, externalAntigravityArtifacts])

  /** Why Continue has to wait, or null when there is something to carry over. */
  const continueWait = !continueDraft || continueDraft.kind === 'reopen' ? null
    : externalMessages === null ? 'You can continue this chat once it has opened.'
    : continueDraft.kind === 'prefill_draft' && !continueDraft.draftText && externalAntigravityArtifacts.length === 0
      ? 'There is nothing in this chat to continue yet.'
      : null

  const continueMenuProviders = useMemo<Provider[]>(() => {
    const base: Provider[] =
      availableProviders && availableProviders.length > 0
        ? [...availableProviders]
        : ['claude', 'codex', 'gemini']
    if (continueDraft && continueDraft.kind !== 'reopen' && !base.includes(continueDraft.provider)) {
      base.unshift(continueDraft.provider)
    }
    return base
  }, [availableProviders, continueDraft])

  useEffect(() => {
    setContinueMenuOpen(false)
  }, [selectedExternalChatKey])

  const activeTabPlan = plans[activeTabId]
  const recomputeStepsWidthOverride = useCallback(() => {
    // Never auto-widen the side-panel chat drawer for Steps: when room is tight,
    // Steps stay stacked/collapsed instead of crushing the page or chat.
    setChatStepsWideOverride?.(null)
  }, [setChatStepsWideOverride])

  useEffect(() => {
    recomputeStepsWidthOverride()
    const container = chatWorkInnerRef.current
    let observer: MutationObserver | null = null
    if (container && typeof MutationObserver !== 'undefined') {
      observer = new MutationObserver(() => {
        recomputeStepsWidthOverride()
      })
      observer.observe(container, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['aria-expanded'],
      })
    }
    const handleResize = () => recomputeStepsWidthOverride()
    window.addEventListener('resize', handleResize)
    return () => {
      observer?.disconnect()
      window.removeEventListener('resize', handleResize)
    }
  }, [recomputeStepsWidthOverride, activeTabId, activeTabPlan])

  useEffect(() => {
    return () => {
      setChatStepsWideOverride?.(null)
    }
  }, [setChatStepsWideOverride])

  // Clear all pending Done. grace timers and reset confirmed state.
  // Called when switching tabs, clearing history, or closing a tab so
  // timers from a previous conversation do not fire in the new context.
  const clearAllDoneGraceTimers = useCallback(() => {
    doneGraceTimersRef.current.forEach(timer => clearTimeout(timer))
    doneGraceTimersRef.current.clear()
    setConfirmedDoneIds(new Set())
    bubbleGotTokensRef.current.clear()
  }, [])

  const findMessage = useCallback((id: string) => messages.find(m => m.id === id), [messages])

  // Cancel any active Demo Mode turn timer on unmount.
  useEffect(() => {
    return () => {
      demoTurnCancelRef.current?.()
      demoTurnCancelRef.current = null
    }
  }, [])

  const tabsRef = useRef(tabs)
  tabsRef.current = tabs
  useEffect(() => () => Object.values(rejoinTimersRef.current).forEach(clearTimeout), [])

  const showPlan = (tabId: string, plan: { id: string; plan: string }) => {
    setPlanToAnswer(prev => ({ ...prev, [tabId]: plan }))
    // The plan is the reply, so an empty bubble would only wait for nothing.
    setMessagesForTab(tabId, prev => {
      const last = prev.at(-1)
      return last?.role === 'assistant' && !last.content?.trim() && !last.toolCalls?.length ? prev.slice(0, -1) : prev
    })
  }

  /** Answers the plan in the chat that asked for it. The answer is a reply of its own, with its own bubble and name. */
  const answerPlan = (tabId: string, type: 'plan_confirm' | 'plan_cancel' | 'plan_revise', comment?: string) => {
    const plan = planToAnswer[tabId]
    if (!plan) return
    setPlanToAnswer(prev => Object.fromEntries(Object.entries(prev).filter(([id]) => id !== tabId)))
    const id = genId()
    setMessagesForTab(tabId, prev => [...prev, { id, role: 'assistant', content: '', model: '', timestamp: new Date().toISOString() }])
    setTabStreaming(tabId, true)
    replyIdByTabRef.current[tabId] = id
    send({ type, id: plan.id, tab_id: tabId, ...(comment === undefined ? {} : { comment }), assistant_message_id: id })
  }

  const rejoinReply = (tabId: string) => {
    const last = tabsRef.current.find(t => t.id === tabId)?.messages.at(-1)
    const name = replyIdByTabRef.current[tabId] ?? (last?.role === 'assistant' ? last.id : undefined)
    if (!name) return
    receivedAnyServerEventByTabRef.current[tabId] = true
    replyIdByTabRef.current[tabId] = name
    send({ type: 'rejoin', tab_id: tabId, assistant_message_id: name })
  }
  rejoinReplyRef.current = rejoinReply

  const clearRejoinTimer = (tabId: string) => {
    const existing = rejoinTimersRef.current[tabId]
    if (existing !== undefined) {
      clearTimeout(existing)
      delete rejoinTimersRef.current[tabId]
    }
  }

  const endTurn = (tabId: string) => {
    clearRejoinTimer(tabId)
    clearBubbleTrackingForTab(tabId)
    delete pendingOutgoingPayloadRef.current[tabId]
    delete awaitingStopForSendNowRef.current[tabId]
    setTabStreaming(tabId, false)
    setTabQueued(tabId, false)
    setTabAwaitingServer(tabId, false)
    setTabProgress(tabId, null)
    setTabModel(tabId, null)
    if (tabId === activeTabIdRef.current) {
      setEtaMs(null)
      setLiveElapsedSec(null)
      setMultiAiStatus(null)
      setActiveStreamingBubbleIds(new Set())
    }
  }

  const handleRejoin = (
    tabId: string,
    reply: {
      running: boolean
      live?: boolean
      message_id?: string
      text?: string
      bubbles?: Array<{ id?: string; model?: string; content?: string }>
      plan?: { id: string; plan: string }
    },
    topLevelReplyId?: string,
  ) => {
    if (!reply) return
    if (!streamingByTabRef.current[tabId] && !queuedByTabRef.current[tabId]) return
    const rejoinReplyId = topLevelReplyId || reply.message_id
    if (rejoinReplyId && stoppedRepliesRef.current.has(rejoinReplyId)) return
    if (reply.message_id && stoppedRepliesRef.current.has(reply.message_id)) return
    const waitingFor = replyIdByTabRef.current[tabId]
    if (waitingFor) {
      if (topLevelReplyId) {
        if (
          topLevelReplyId !== waitingFor &&
          !topLevelReplyId.startsWith(`${waitingFor}-`) &&
          reply.message_id !== waitingFor
        ) {
          return
        }
      } else if (reply.message_id) {
        // Without a top-level reply_id (older servers), allow group-reply name
        // discovery (running && !live) when the reply wasn't stopped; otherwise
        // require a match with the reply we are waiting for.
        if (
          !(reply.running && !reply.live) &&
          reply.message_id !== waitingFor &&
          !reply.message_id.startsWith(`${waitingFor}-`)
        ) {
          return
        }
      }
    }
    // The computer knows the reply's name. A group reply shows it as several bubbles.
    if (reply.message_id && !stoppedRepliesRef.current.has(reply.message_id)) {
      replyIdByTabRef.current[tabId] = reply.message_id
    }
    if (reply.running && reply.live) {
      delete pendingOutgoingPayloadRef.current[tabId]
      clearRejoinTimer(tabId)
      if (Array.isArray(reply.bubbles) && reply.bubbles.length > 0) {
        const tabBubbleMap = getBubbleMapForTab(tabId)
        const liveIds = new Set<string>()
        const normalizedBubbles = reply.bubbles.map((b, idx) => {
          const fallbackId = reply.message_id
            ? (idx === 0 ? reply.message_id : `${reply.message_id}-${idx + 1}`)
            : genId()
          const id = b.id || fallbackId
          const model = (b.model || '').trim().toLowerCase()
          const content = b.content ?? ''
          if (model) {
            tabBubbleMap.set(model, id)
          }
          liveIds.add(id)
          unopenedPlaceholderIdsByTabRef.current[tabId]?.unopened.delete(id)
          return { id, model, content }
        })
        setMessagesForTab(tabId, prev => {
          const next = [...prev]
          for (const b of normalizedBubbles) {
            const existingIdx = next.findIndex(m => m.id === b.id)
            if (existingIdx !== -1) {
              next[existingIdx] = {
                ...next[existingIdx],
                content: b.content || next[existingIdx].content,
                model: b.model || next[existingIdx].model,
                isError: undefined,
              }
            } else {
              next.push({
                id: b.id,
                role: 'assistant',
                content: b.content,
                model: b.model,
              })
            }
          }
          return next
        })
        if (tabId === activeTabIdRef.current) {
          setActiveStreamingBubbleIds(prev => {
            const next = new Set(prev)
            for (const id of liveIds) next.add(id)
            return next
          })
        }
        return
      }
      // Everything written so far. New words follow as usual.
      setMessagesForTab(tabId, prev => prev.some(m => m.id === reply.message_id)
        ? prev.map(m => m.id === reply.message_id ? { ...m, content: reply.text ?? m.content, isError: undefined } : m)
        : [...prev, { id: reply.message_id ?? genId(), role: 'assistant', content: reply.text ?? '', model: '' }])
      return
    }
    if (reply.running) {
      delete pendingOutgoingPayloadRef.current[tabId]
      // Several assistants are answering at once. Wait for all of them.
      clearRejoinTimer(tabId)
      rejoinTimersRef.current[tabId] = setTimeout(() => rejoinReply(tabId), 3000)
      return
    }
    if (reply.plan) {
      delete pendingOutgoingPayloadRef.current[tabId]
      // It ended with a plan while this device was away.
      endTurn(tabId)
      showPlan(tabId, reply.plan)
      return
    }
    // It finished while this device was away. Show the saved reply.
    const waitingId = tabsRef.current.find(t => t.id === tabId)?.messages.at(-1)?.id
    const fromEpoch = privacyEpoch()
    const expectedReply = replyIdByTabRef.current[tabId]
    const isStaleRejoinFetch = () =>
      privacyEpoch() !== fromEpoch ||
      (!streamingByTabRef.current[tabId] && !queuedByTabRef.current[tabId]) ||
      Boolean(
        expectedReply &&
          (stoppedRepliesRef.current.has(expectedReply) || replyIdByTabRef.current[tabId] !== expectedReply),
      )
    api
      .get<ChatHistoryPayload>('/chat/history')
      .then((data) => {
        if (isStaleRejoinFetch()) return
        const saved = (Array.isArray(data?.tabs) ? data.tabs : []).filter(t => t.id === tabId)
        const savedTab = saved[0]
        const savedWaitingMsg = waitingId
          ? savedTab?.messages?.find(m => m.id === waitingId)
          : undefined
        const serverHasReplyForWaiting = Boolean(
          (savedWaitingMsg && (savedWaitingMsg.content?.trim() || savedWaitingMsg.toolCalls?.length)) ||
            (waitingId &&
              savedTab?.messages?.some(
                m =>
                  m.role === 'assistant' &&
                  m.id.startsWith(`${waitingId}-`) &&
                  (m.content?.trim() || m.toolCalls?.length),
              )),
        )
        const localWaitingMsg = waitingId
          ? tabsRef.current.find(t => t.id === tabId)?.messages.find(m => m.id === waitingId)
          : undefined
        const localHasReplyForWaiting = Boolean(
          localWaitingMsg && (localWaitingMsg.content?.trim() || localWaitingMsg.toolCalls?.length),
        )
        const placeholderStillEmpty =
          Boolean(waitingId) && !serverHasReplyForWaiting && !localHasReplyForWaiting
        const pending = pendingOutgoingPayloadRef.current[tabId]
        if (
          placeholderStillEmpty &&
          waitingId &&
          pending &&
          pending.assistantMessageId === waitingId &&
          !autoRetriedReplyIdsRef.current.has(waitingId) &&
          !stoppedRepliesRef.current.has(waitingId)
        ) {
          // The original send never reached the server. Seamlessly resend it
          // once while keeping the spinner alive, with zero error flash.
          autoRetriedReplyIdsRef.current.add(waitingId)
          receivedAnyServerEventByTabRef.current[tabId] = false
          send(pending.payload)
          return
        }
        endTurn(tabId)
        setTabs(prev => mergeServerHistoryTabs(
          prev,
          [...prev.filter(t => t.id !== tabId), ...saved],
          closedTabIdsRef.current,
          {},
          renamedHereRef.current,
          archivedHereRef.current,
        )
          .sort((a, b) => prev.findIndex(t => t.id === a.id) - prev.findIndex(t => t.id === b.id))
          .map(t => t.id !== tabId ? t : {
            ...t,
            messages: t.messages.map(m => m.id === waitingId && !m.content?.trim() && !m.toolCalls?.length
              ? { ...m, content: "This message didn't reach your computer. Tap Retry to send it again.", isError: true }
              : m),
          }))
      })
      .catch(() => {
        if (isStaleRejoinFetch()) return
        clearRejoinTimer(tabId)
        rejoinTimersRef.current[tabId] = setTimeout(() => rejoinReply(tabId), 3000)
      })
  }

  // Connect when the chat panel opens and keep the live WebSocket connected
  // when chatOpen becomes false so switching to Agents, Tasks, or Home never
  // drops an in-flight AI reply.
  // Do NOT depend on isConnected here: that would re-trigger connect()
  // on every failed attempt and create an immediate-retry storm.
  // The hook's own exponential backoff handles reconnects after errors.
  useEffect(() => {
    if (demoMode) {
      disconnect()
      return
    }
    if (chatOpen || fullPage) {
      connect()
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatOpen, fullPage, demoMode])

  useEffect(() => {
    if (!lastMessage) return

    // Losing the connection does not stop a reply: the computer keeps writing
    // and saves it. Say so, then pick it up again on the way back.
    if (lastMessage.type === 'connection_lost') {
      processedMessageRef.current = lastMessage
      setReconnecting(true)
      return
    }
    if (lastMessage.type === 'connection_restored') {
      processedMessageRef.current = lastMessage
      setReconnecting(false)
      // A question that was still waiting is kept too, so ask about it as well.
      const waiting = new Set([...Object.keys(streamingByTabRef.current), ...Object.keys(queuedByTabRef.current)])
      for (const tabId of waiting) {
        if (streamingByTabRef.current[tabId] || queuedByTabRef.current[tabId]) rejoinReply(tabId)
      }
      return
    }
    if (lastMessage.type === 'rejoin') {
      processedMessageRef.current = lastMessage
      const rawRejoinTabId = lastMessage.tab_id ?? ''
      const rejoinTabId = rawRejoinTabId ? (rekeyedTabIdRef.current[rawRejoinTabId] ?? rawRejoinTabId) : ''
      handleRejoin(
        rejoinTabId,
        lastMessage.data as unknown as Parameters<typeof handleRejoin>[1],
        (lastMessage as unknown as { reply_id?: string }).reply_id,
      )
      return
    }

    // Route streaming frames to their owning tab. Frames tagged with a tab_id
    // go to that tab's messages and per-tab state regardless of which tab is visible.
    const rawMessageTabId = (lastMessage as unknown as { tab_id?: string }).tab_id
    const messageTabId = rawMessageTabId ? (rekeyedTabIdRef.current[rawMessageTabId] ?? rawMessageTabId) : undefined
    const currentActiveTabId = activeTabIdRef.current
    const targetTabId = messageTabId || currentActiveTabId
    const isForActiveTab = !messageTabId || messageTabId === currentActiveTabId

    // Deduplicate: processing the same event twice causes a stale `done` from
    // the previous turn to start a grace timer against the new turn's assistant
    // bubble, producing a premature "No response received" error.
    if (lastMessage === processedMessageRef.current) return
    processedMessageRef.current = lastMessage

    // The computer says which reply each frame belongs to. One that was
    // stopped, or that is not the one this chat waits for, may still finish
    // its own bubble. It never starts, ends or renames the current reply.
    const { reply_id: replyId, still_running: stillRunning } = lastMessage as unknown as { reply_id?: string; still_running?: string }
    const waitingFor = replyIdByTabRef.current[targetTabId]
    if (replyId && (stoppedRepliesRef.current.has(replyId) || (waitingFor && waitingFor !== replyId))) {
      const cancelled = (lastMessage as unknown as { cancelled?: boolean }).cancelled === true
      if (lastMessage.type === 'token') {
        const tokenModel = (lastMessage as unknown as { model?: string }).model?.trim().toLowerCase()
        const msgBubbleId = (lastMessage as unknown as { message_id?: string }).message_id
        setMessagesForTab(targetTabId, prev => {
          let targetIdx = -1
          if (msgBubbleId) {
            targetIdx = prev.findIndex(m => m.id === msgBubbleId)
          }
          if (targetIdx === -1 && tokenModel) {
            for (let i = prev.length - 1; i >= 0; i--) {
              const m = prev[i]
              if (
                m.role === 'assistant' &&
                (m.id === replyId || m.id.startsWith(`${replyId}-`)) &&
                m.model?.trim().toLowerCase() === tokenModel
              ) {
                targetIdx = i
                break
              }
            }
          }
          if (targetIdx === -1) {
            for (let i = prev.length - 1; i >= 0; i--) {
              const m = prev[i]
              if (
                m.role === 'assistant' &&
                (m.id === replyId || m.id.startsWith(`${replyId}-`))
              ) {
                targetIdx = i
                break
              }
            }
          }
          if (targetIdx === -1) return prev
          return prev.map((m, idx) =>
            idx === targetIdx
              ? { ...m, content: (m.isError ? '' : m.content) + (lastMessage.data as string), isError: undefined }
              : m,
          )
        })
      } else if (lastMessage.type === 'tool_result') {
        const data = lastMessage.data as unknown as {
          id: string
          result: string
          actor?: string
          delegated_by?: string
        }
        const actor =
          typeof data?.actor === 'string' && data.actor.trim()
            ? data.actor.trim().toLowerCase()
            : undefined
        const delegatedBy =
          typeof data?.delegated_by === 'string' && data.delegated_by.trim()
            ? data.delegated_by.trim().toLowerCase()
            : undefined
        let matchedToolName: string | undefined
        setMessagesForTab(targetTabId, prev => {
          const ownerIdx = prev.findIndex(
            m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
          )
          if (ownerIdx === -1) return prev
          const updated = [...prev]
          const target = updated[ownerIdx]
          const calls = target.toolCalls!.map(tc => {
            if (tc.id === data.id) {
              matchedToolName = tc.tool
              return {
                ...tc,
                result: data.result,
                ...(actor && !tc.actor ? { actor } : {}),
                ...(delegatedBy && !tc.delegatedBy ? { delegatedBy } : {}),
              }
            }
            return tc
          })
          updated[ownerIdx] = {
            ...target,
            toolCalls: calls,
            execution_providers: appendExecutionProvider(target.execution_providers, actor),
          }
          return updated
        })
        if (
          matchedToolName === 'create_calendar_event' &&
          typeof data.result === 'string' &&
          data.result.startsWith('Created calendar event')
        ) {
          bumpCalendar()
        }
      } else if (
        lastMessage.type === 'memory_added' ||
        lastMessage.type === 'memory_saved' ||
        lastMessage.type === 'memory_updated'
      ) {
        const savedText = extractMemoryEventText(lastMessage.data)
        if (savedText) {
          useMemoryToastStore.getState().trigger(savedText)
        }
        const noteTabId = targetTabId || activeTabIdRef.current
        if (noteTabId) {
          setMemoryNoteByTab((prev) => ({ ...prev, [noteTabId]: savedText }))
        }
      } else if (lastMessage.type === 'memory_removed') {
        useMemoryToastStore.getState().triggerForgot(lastMessage.data as string)
      } else if (lastMessage.type === 'memory_remove_ambiguous') {
        useMemoryToastStore.getState().triggerForgotAmbiguous(lastMessage.data as unknown as string[])
      } else if (lastMessage.type === 'memory_remove_failed') {
        useMemoryToastStore.getState().triggerForgot(lastMessage.data as string)
      } else if (
        lastMessage.type === 'decision_saved' ||
        lastMessage.type === 'decision_retired' ||
        lastMessage.type === 'decision_ambiguous'
      ) {
        // Ignore stale or stopped reply decision frames so they never resurrect a dismissed bar.
        return
      } else if (lastMessage.type === 'done' && cancelled && stillRunning && !waitingFor && !stoppedRepliesRef.current.has(stillRunning)) {
        // What was stopped had already ended, and another reply is running
        // here. Show that one, so it can be stopped too.
        setTabStreaming(targetTabId, true)
        replyIdByTabRef.current[targetTabId] = stillRunning
        streamingByTabRef.current = { ...streamingByTabRef.current, [targetTabId]: true }
        rejoinReply(targetTabId)
      }
      if (lastMessage.type === 'done' && cancelled) heardAboutStop(targetTabId)
      return
    }

    if (lastMessage.type === 'plan_banner') {
      if (targetTabId) delete pendingOutgoingPayloadRef.current[targetTabId]
      const data = lastMessage.data as unknown as { id: string; plan: string }
      if (data?.id && data?.plan) {
        endTurn(targetTabId)
        showPlan(targetTabId, data)
      }
      return
    }

    // A done frame with cancelled:true is the server's ack of a Stop the
    // user already pressed. handleStopStreaming reset the UI at click
    // time, so the ack must never touch state: if a newer turn has started
    // on this tab in the meantime, honoring it would end that turn early.
    if (
      lastMessage.type === 'done' &&
      (lastMessage as unknown as { cancelled?: boolean }).cancelled === true
    ) {
      // An older computer does not say which reply it means, so count.
      if (heardAboutStop(targetTabId)) {
        if (stillRunning && !waitingFor && !stoppedRepliesRef.current.has(stillRunning)) {
          setTabStreaming(targetTabId, true)
          replyIdByTabRef.current[targetTabId] = stillRunning
          streamingByTabRef.current = { ...streamingByTabRef.current, [targetTabId]: true }
          rejoinReply(targetTabId)
        }
        return
      }
    }

    // The server has spoken for this turn. Drop the instant-dots gate and
    // queued flag for the owning tab.
    if (targetTabId) {
      setTabAwaitingServer(targetTabId, false)
      if (lastMessage.type !== 'history_trimmed') {
        setTabQueued(targetTabId, false)
      }
    }

    // Track per-tab that the backend is alive. Any event except bare `done`
    // proves the server is processing this turn and prevents the dead-backend timer.
    if (targetTabId && lastMessage.type !== 'done') {
      receivedAnyServerEventByTabRef.current[targetTabId] = true
    }

    // As soon as any real server output arrives for this reply, clear the
    // stored outgoing payload so it can never be auto-resent on a later drop.
    if (
      targetTabId &&
      (lastMessage.type === 'done' ||
        lastMessage.type === 'error' ||
        lastMessage.type === 'stopped' ||
        lastMessage.type === 'cancelled' ||
        (lastMessage as unknown as { cancelled?: boolean }).cancelled === true)
    ) {
      delete awaitingStopForSendNowRef.current[targetTabId]
    }
    if (
      targetTabId &&
      (lastMessage.type === 'token' ||
        lastMessage.type === 'thinking' ||
        lastMessage.type === 'tool_use' ||
        lastMessage.type === 'mcp_tool_use' ||
        lastMessage.type === 'tool_use_delta' ||
        lastMessage.type === 'tool_result' ||
        lastMessage.type === 'mcp_tool_result' ||
        lastMessage.type === 'multi_ai_turn_start' ||
        lastMessage.type === 'multi_ai_status' ||
        lastMessage.type === 'done' ||
        lastMessage.type === 'error')
    ) {
      delete pendingOutgoingPayloadRef.current[targetTabId]
    }

    if (lastMessage.type === 'history_trimmed') {
      const trimFrame = lastMessage as unknown as {
        message?: string
        omitted_count?: number
      }
      const omitted = typeof trimFrame.omitted_count === 'number' ? trimFrame.omitted_count : 0
      const fallbackText =
        omitted > 0
          ? `Left out ${omitted} older message${omitted === 1 ? '' : 's'} to keep this chat within size limits.`
          : ''
      const noticeText =
        (typeof trimFrame.message === 'string' && trimFrame.message.trim()) || fallbackText
      if (noticeText && targetTabId) {
        setHistoryTrimNoticeByTab(prev => ({ ...prev, [targetTabId]: noticeText }))
      }
      return
    }

    if (
      lastMessage.type === 'memory_added' ||
      lastMessage.type === 'memory_saved' ||
      lastMessage.type === 'memory_updated'
    ) {
      const savedText = extractMemoryEventText(lastMessage.data)
      if (savedText) {
        useMemoryToastStore.getState().trigger(savedText)
      }
      const noteTabId = targetTabId || activeTabIdRef.current
      if (noteTabId) {
        setMemoryNoteByTab((prev) => ({ ...prev, [noteTabId]: savedText }))
      }
      return
    }
    if (lastMessage.type === 'memory_removed') {
      useMemoryToastStore.getState().triggerForgot(lastMessage.data as string)
      return
    }
    if (lastMessage.type === 'memory_remove_ambiguous') {
      useMemoryToastStore.getState().triggerForgotAmbiguous(lastMessage.data as unknown as string[])
      return
    }
    if (lastMessage.type === 'memory_remove_failed') {
      useMemoryToastStore.getState().triggerForgot(lastMessage.data as string)
      return
    }
    if (lastMessage.type === 'decision_saved') {
      const payload = (
        lastMessage.data && typeof lastMessage.data === 'object' ? lastMessage.data : lastMessage
      ) as {
        decision?: { id?: string; key?: string; value?: string }
        superseded_previous?: boolean
        previous_entry?: Record<string, unknown> | null
        repo_root?: string
      }
      const key = payload.decision?.key?.trim() || ''
      const noteTabId = targetTabId || activeTabIdRef.current
      if (noteTabId && key) {
        const label = payload.superseded_previous
          ? `Updated decision: ${key}`
          : `Saved decision: ${key}`
        setDecisionNoteByTab((prev) => ({
          ...prev,
          [noteTabId]: {
            kind: 'saved',
            label,
            key,
            currentId: payload.decision?.id,
            previousEntry: payload.previous_entry ?? null,
            repoRoot: payload.repo_root,
            error: null,
            busy: false,
          },
        }))
      }
      return
    }
    if (lastMessage.type === 'decision_retired') {
      const payload = (
        lastMessage.data && typeof lastMessage.data === 'object' ? lastMessage.data : lastMessage
      ) as {
        key?: string
        retired_id?: string
        previous_entry?: Record<string, unknown> | null
        repo_root?: string
      }
      const key = payload.key?.trim() || ''
      const noteTabId = targetTabId || activeTabIdRef.current
      if (noteTabId && key) {
        setDecisionNoteByTab((prev) => ({
          ...prev,
          [noteTabId]: {
            kind: 'retired',
            label: `Retired decision: ${key}`,
            key,
            currentId: payload.retired_id,
            previousEntry: payload.previous_entry ?? null,
            repoRoot: payload.repo_root,
            error: null,
            busy: false,
          },
        }))
      }
      return
    }
    if (lastMessage.type === 'decision_ambiguous') {
      const payload = (
        lastMessage.data && typeof lastMessage.data === 'object' ? lastMessage.data : lastMessage
      ) as {
        action?: 'save' | 'retire'
        candidate?: { key: string; value: string; reason?: string }
        matches?: Array<{ id: string; key: string; normalized_key: string; value: string }>
        match_count?: number
        exact_key_match?: boolean
        repo_root?: string
      }
      const action = payload.action === 'retire' ? 'retire' : 'save'
      const matches = Array.isArray(payload.matches) ? payload.matches : []
      const matchCount = typeof payload.match_count === 'number' ? payload.match_count : matches.length
      const exactKeyMatch = payload.exact_key_match === true
      const noteTabId = targetTabId || activeTabIdRef.current
      if (noteTabId && matchCount > 0) {
        const candidateValue = payload.candidate?.value?.trim()
        const label =
          matchCount === 1 && matches[0]
            ? action === 'retire'
              ? `Retire "${matches[0].key}"?`
              : candidateValue
                ? `Replace "${matches[0].key}" with "${candidateValue}"?`
                : `Replace "${matches[0].key}"?`
            : `Matches ${matchCount} decisions`
        setDecisionNoteByTab((prev) => ({
          ...prev,
          [noteTabId]: {
            kind: 'ambiguous',
            action,
            label,
            candidate: payload.candidate,
            matches,
            matchCount,
            exactKeyMatch,
            repoRoot: payload.repo_root,
            error: null,
            busy: false,
          },
        }))
      }
      return
    }

    const applyReplyErrorToBubble = (target: Message, tabId: string): Message => {
      const errorCategory = (lastMessage as unknown as { category?: string }).category
      const hasCategory = Boolean(errorCategory)
      const isUsageLimit =
        errorCategory === 'usage_limit' ||
        errorCategory === 'quota_exceeded' ||
        errorCategory === 'rate_limit'
      const errorContent = hasCategory
        ? String(lastMessage.data)
        : `Connection error${lastMessage.data ? `: ${lastMessage.data}` : ''}`
      if (isUsageLimit) {
        queuePausedByTabRef.current[tabId] = true
        setQueuePausedByTab((prev) => ({ ...prev, [tabId]: true }))
        return {
          ...target,
          usageLimitNotice: errorContent,
          isError: true,
        }
      }
      return {
        ...target,
        content: !hasCategory && target.content?.trim() ? `${target.content}\n\n${errorContent}` : errorContent,
        isError: true,
      }
    }

    const applyModelLabelUpdate = (prev: Message[], routedBubbleId?: string): Message[] => {
      const rawProvider =
        lastMessage.provider ||
        (typeof lastMessage.data === 'string' ? lastMessage.data : '')
      const normalizedProvider = rawProvider.trim().toLowerCase()
      const incomingModelId =
        typeof lastMessage.model_id === 'string' && lastMessage.model_id.trim()
          ? lastMessage.model_id.trim()
          : undefined
      const explicitLabel =
        typeof lastMessage.model_label === 'string' && lastMessage.model_label.trim()
          ? lastMessage.model_label.trim()
          : undefined
      const updated = [...prev]
      let idx = updated.length - 1
      if (routedBubbleId) {
        const found = updated.findIndex(m => m.id === routedBubbleId)
        if (found !== -1) idx = found
      }
      const target = updated[idx]
      if (!target || target.role !== 'assistant') return prev
      const sameProvider = !normalizedProvider || target.model === normalizedProvider
      const nextProvider = normalizedProvider || target.model
      const nextModelId = incomingModelId ?? (sameProvider ? target.model_id : undefined)
      const nextModelLabel =
        explicitLabel ??
        (incomingModelId && nextProvider
          ? (resolveModelDisplayLabel(nextProvider, incomingModelId) ?? undefined)
          : sameProvider
            ? (target.model_label ??
              (nextProvider ? (resolveModelDisplayLabel(nextProvider, nextModelId) ?? undefined) : undefined))
            : (nextProvider ? (resolveModelDisplayLabel(nextProvider, undefined) ?? undefined) : undefined))
      updated[idx] = {
        ...target,
        ...(nextProvider ? { model: nextProvider } : {}),
        model_id: nextModelId,
        model_label: nextModelLabel,
      }
      return updated
    }

    if (isForActiveTab) {
    if (lastMessage.type === 'model_label') {
      const normalizedProvider = (
        lastMessage.provider ||
        (typeof lastMessage.data === 'string' ? lastMessage.data : '')
      )
        .trim()
        .toLowerCase()
      setTabModel(targetTabId, normalizedProvider || null)
      const frameModel = (lastMessage as unknown as { model?: string }).model?.toLowerCase()
      const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
      const routedBubbleId =
        (frameModel && tabBubbleMap?.get(frameModel)) ||
        (normalizedProvider && tabBubbleMap?.get(normalizedProvider)) ||
        currentBubbleIdByTabRef.current[targetTabId] ||
        undefined
      setMessages(prev => applyModelLabelUpdate(prev, routedBubbleId))
    } else if (lastMessage.type === 'template_matched') {
      const data = lastMessage.data as unknown as { name: string; description?: string }
      if (data?.name) {
        setActiveTemplate({ name: data.name, description: data.description })
      }
    } else if (lastMessage.type === 'backend_active') {
      const data = lastMessage.data as unknown as { name: string; label: string }
      if (data?.name) {
        setTabBackend(targetTabId, { name: data.name, label: data.label })
      }
    } else if (lastMessage.type === 'thinking') {
      // Ensure streaming state is active so ThinkingDots shows
      setTabStreaming(targetTabId, true)
    } else if (lastMessage.type === 'step_progress') {
      const data = lastMessage.data as { step: number; max_steps: number }
      if (data?.step && data?.max_steps) {
        setTabProgress(targetTabId, { step: data.step, maxSteps: data.max_steps })
      }
    } else if (lastMessage.type === 'token') {
      setTabStreaming(targetTabId, true)
      // Accumulate streamed char count for →1733 live token estimate.
      setLiveStreamedChars(c => c + ((lastMessage.data as string)?.length ?? 0))
      // Model-tagged tokens (sent by parallel broadcast) must route to
      // the bubble for that specific model, not the most recently
      // opened bubble. Without this, two parallel streams collide
      // inside one bubble and the other bubble stays blank.
      const tokenModel = (lastMessage as unknown as { model?: string }).model
      const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
      const routedBubbleId =
        (tokenModel && (tabBubbleMap?.get(tokenModel) || tabBubbleMap?.get(tokenModel.trim().toLowerCase()))) ||
        currentBubbleIdByTabRef.current[targetTabId] ||
        null
      setMessages(prev => {
        // When a multi-AI turn is active, route the token into the
        // bubble for the speaker so the tokens never bleed into a
        // previous bubble. Otherwise fall back to the legacy
        // append-to-last-assistant path the single-model flow uses.
        const bubbleId = routedBubbleId
        if (bubbleId) {
          unopenedPlaceholderIdsByTabRef.current[targetTabId]?.unopened.delete(bubbleId)
          // Cancel any pending Done. grace timer for this bubble.
          const existing = doneGraceTimersRef.current.get(bubbleId)
          if (existing !== undefined) {
            clearTimeout(existing)
            doneGraceTimersRef.current.delete(bubbleId)
          }
          // Track that this bubble received at least one text token.
          bubbleGotTokensRef.current.add(bubbleId)
          return prev.map(m => {
            if (m.id === bubbleId && m.role === 'assistant') {
              const baseContent = m.isError ? '' : m.content
              return { ...m, content: baseContent + (lastMessage.data as string), isError: undefined }
            }
            return m
          })
        }
        const updated = [...prev]
        const targetIdx = findBubbleIndexForTab(updated, targetTabId, tokenModel)
        const last = updated[targetIdx]
        if (last && last.role === 'assistant') {
          // Cancel any pending Done. grace timer for the target bubble.
          const existingTimer = doneGraceTimersRef.current.get(last.id)
          if (existingTimer !== undefined) {
            clearTimeout(existingTimer)
            doneGraceTimersRef.current.delete(last.id)
          }
          // Track that this bubble received at least one text token.
          bubbleGotTokensRef.current.add(last.id)
          // If the bubble was converted to a zero-token error by the
          // grace timer (Bug A fix), a late arriving token means the
          // model DID produce content. Clear the error state and reset
          // content so the real text replaces the error message.
          const baseContent = last.isError ? '' : last.content
          updated[targetIdx] = {
            ...last,
            content: baseContent + lastMessage.data,
            isError: undefined,
          }
        }
        return updated
      })
      // If a token arrives for a message already in confirmedDoneIds (rare
      // race, e.g. Gemini sends done then flushes tokens >500ms later),
      // remove it so the "Done." label disappears and the text shows instead.
      setConfirmedDoneIds(prev => {
        if (prev.size === 0) return prev
        const bubbleId = routedBubbleId ?? currentBubbleIdByTabRef.current[targetTabId]
        if (bubbleId) {
          // Multi-AI path: remove the specific bubble.
          if (prev.has(bubbleId)) {
            const next = new Set(prev)
            next.delete(bubbleId)
            return next
          }
          return prev
        }
        // Non-multi-AI path: any token landing means the last assistant bubble
        // is still receiving content. Clear all confirmed-done ids so the
        // "Done." label disappears and the arriving text renders instead.
        return new Set<string>()
      })
    } else if (lastMessage.type === 'multi_ai_status') {
      // Drives the live thinking pill above the latest assistant row.
      // The phase field tells us which copy to render. We also clear
      // the pill on the complete phase so it never sticks after the
      // exchange wraps up.
      const data = lastMessage.data as unknown as {
        phase: 'starting' | 'thinking' | 'speaking' | 'complete'
        model?: string
        round?: number
        models?: string[]
        rounds?: number
      }
      if (!data) return
      if (data.phase === 'complete') {
        setMultiAiStatus(null)
      } else {
        // Preserve the models and rounds from the starting event so
        // later thinking phases can still render the total round count.
        setMultiAiStatus(prev => {
          const carriedModels = data.models ?? prev?.models
          const carriedRounds = data.rounds ?? prev?.rounds
          return { ...data, models: carriedModels, rounds: carriedRounds }
        })
      }
    } else if (lastMessage.type === 'multi_ai_turn_start') {
      // Open a brand new assistant bubble for this turn and switch the
      // current bubble pointer so subsequent tokens land in it. If the
      // last bubble is the empty placeholder pushed by sendMessage,
      // reuse it for the FIRST turn only so the panel does not show a
      // dangling empty bubble above the conversation.
      //
      // The backend fires a turn_start for every model UP FRONT in the
      // parallel broadcast (All pill) case, so we may get two of these
      // back to back before any tokens arrive. Each one gets its own
      // bubble, and the model-to-bubble map lets token/error frames tag
      // themselves with a `model` field to land in the right bubble
      // even while the sibling model is still streaming. The reuse is
      // gated on bubbleIdByModelRef being empty: once we have mapped
      // any model to a bubble in this burst, every subsequent turn_start
      // must push a NEW bubble. Without this gate the second turn_start
      // would reuse the first model's empty bubble (both model labels
      // get mapped to the same bubble id) and the parallel fan-out
      // collapses to a single bubble that both streams dump into.
      const data = lastMessage.data as unknown as { model: string; round: number; message_id?: string }
      if (!data?.model) return
      // Optimistic-placeholder reconciliation: in broadcast mode
      // sendMessage pre-creates one bubble per model so thinking dots
      // render side by side from the first commit. If that placeholder
      // already exists, reuse it instead of pushing a new bubble. This
      // keeps the optimistic bubbles stable while tokens arrive.
      const normalizedTurnModel = data.model.trim().toLowerCase()
      const tabBubbleMap = getBubbleMapForTab(targetTabId)
      const existingBubbleId =
        tabBubbleMap.get(data.model) || tabBubbleMap.get(normalizedTurnModel)
      if (existingBubbleId) {
        const resolvedId = data.message_id || existingBubbleId
        unopenedPlaceholderIdsByTabRef.current[targetTabId]?.unopened.delete(existingBubbleId)
        unopenedPlaceholderIdsByTabRef.current[targetTabId]?.unopened.delete(resolvedId)
        if (resolvedId !== existingBubbleId) {
          setMessages(prev =>
            prev.map(m => (m.id === existingBubbleId ? { ...m, id: resolvedId } : m)),
          )
          tabBubbleMap.set(data.model, resolvedId)
          tabBubbleMap.set(normalizedTurnModel, resolvedId)
        }
        currentBubbleIdByTabRef.current[targetTabId] = resolvedId
        setActiveStreamingBubbleIds(prev => {
          if (resolvedId === existingBubbleId && prev.has(resolvedId)) return prev
          const next = new Set(prev)
          if (resolvedId !== existingBubbleId) next.delete(existingBubbleId)
          next.add(resolvedId)
          return next
        })
        setIsStreaming(true)
        return
      }
      // The computer saves each part under this id, so both copies stay one.
      const newBubbleId = data.message_id || genId()
      const turnModelId = isPickerProvider(normalizedTurnModel)
        ? (selectedModels[normalizedTurnModel] || undefined)
        : undefined
      const turnModelLabel =
        resolveModelDisplayLabel(normalizedTurnModel, turnModelId) ?? undefined
      const canReusePlaceholder = tabBubbleMap.size === 0
      setMessages(prev => {
        const last = prev[prev.length - 1]
        if (
          canReusePlaceholder &&
          last &&
          last.role === 'assistant' &&
          !last.content &&
          !last.toolCalls?.length
        ) {
          const reused: Message = {
            ...last,
            id: newBubbleId,
            model: normalizedTurnModel,
            ...(turnModelId ? { model_id: turnModelId } : {}),
            ...(turnModelLabel ? { model_label: turnModelLabel } : {}),
          }
          return [...prev.slice(0, -1), reused]
        }
        // Inherit thread_id from the last assistant message so parallel
        // broadcast bubbles stay scoped to the correct thread (→1243).
        const inheritedThreadId = last?.role === 'assistant' ? last?.thread_id : undefined
        return [
          ...prev,
          {
            id: newBubbleId,
            role: 'assistant',
            content: '',
            model: normalizedTurnModel,
            ...(turnModelId ? { model_id: turnModelId } : {}),
            ...(turnModelLabel ? { model_label: turnModelLabel } : {}),
            thread_id: inheritedThreadId,
          },
        ]
      })
      currentBubbleIdByTabRef.current[targetTabId] = newBubbleId
      tabBubbleMap.set(data.model, newBubbleId)
      setActiveStreamingBubbleIds(prev => {
        const next = new Set(prev)
        next.add(newBubbleId)
        return next
      })
      setIsStreaming(true)
    } else if (lastMessage.type === 'multi_ai_turn_end') {
      // Close the current bubble. The bubble stays in the list, just
      // no longer accepts streaming tokens. A late stray token after
      // turn_end is dropped, which is the safe behavior.
      const endData = lastMessage.data as unknown as { model?: string }
      if (endData?.model) {
        const normalizedEndModel = endData.model.trim().toLowerCase()
        const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
        const endedBubbleId =
          tabBubbleMap?.get(endData.model) || tabBubbleMap?.get(normalizedEndModel)
        tabBubbleMap?.delete(endData.model)
        tabBubbleMap?.delete(normalizedEndModel)
        if (endedBubbleId) {
          setActiveStreamingBubbleIds(prev => {
            if (!prev.has(endedBubbleId)) return prev
            const next = new Set(prev)
            next.delete(endedBubbleId)
            return next
          })
        }
      }
      currentBubbleIdByTabRef.current[targetTabId] = null
    } else if (lastMessage.type === 'pr_review') {
      const reviewData = lastMessage.data as unknown as PRReviewData
      setIsStreaming(false)
      setPlaceholderAwaitingServer(false)
      setMessages(prev => {
        const last = prev[prev.length - 1]
        if (last && last.role === 'assistant') {
          return prev.map(m =>
            m.id === last.id
              ? { ...m, content: m.content.replace(/^Reviewing PR #\d+.*\n?/, ''), prReview: reviewData }
              : m,
          )
        }
        return [...prev, { id: genId(), role: 'assistant', content: '', prReview: reviewData }]
      })
    } else if (lastMessage.type === 'structured_picker') {
      const data = lastMessage as unknown as {
        question: string
        options: Array<{ label: string; description?: string }>
        multiSelect?: boolean
      }
      setMessages(prev => {
        const last = prev[prev.length - 1]
        if (last && last.role === 'assistant' && !last.content && !last.toolCalls?.length) {
          return prev.slice(0, -1)
        }
        return prev
      })
      setIsStreaming(false)
      setPlaceholderAwaitingServer(false)
      setPendingStructuredPicker({ question: data.question, options: data.options, multiSelect: data.multiSelect })
    } else if (lastMessage.type === 'peer_chat_turns_required') {
      // Backend is waiting for the user to pick a turn count before starting
      // the AI-to-AI conversation. Remove the empty assistant placeholder so
      // the picker renders instead, and clear streaming state.
      const data = lastMessage as unknown as {
        pending_id: string
        participants: string[]
        prompt: string
      }
      setMessages(prev => {
        const last = prev[prev.length - 1]
        if (last && last.role === 'assistant' && !last.content && !last.toolCalls?.length) {
          return prev.slice(0, -1)
        }
        return prev
      })
      setIsStreaming(false)
      setPlaceholderAwaitingServer(false)
      const storedTurns = safeChatLsGet('peer_chat_last_turns')
      const preSelected = preSelectedTurnsRef.current ?? (storedTurns ? parseInt(storedTurns, 10) : null)
      if (preSelected !== null) {
        preSelectedTurnsRef.current = null
        api.post('/chat/peer/start', { pending_id: data.pending_id, turns: preSelected }).catch(() => {
          setMessages(prev => [
            ...prev,
            { id: genId(), role: 'assistant', content: 'The chat session expired. Please try again.' },
          ])
        })
      } else {
        setPeerChatPending({
          pendingId: data.pending_id,
          participants: data.participants ?? [],
          prompt: data.prompt ?? '',
        })
      }
    } else if (lastMessage.type === 'tool_use') {
      const data = lastMessage.data as unknown as {
        tool: string
        input: Record<string, unknown>
        id: string
        actor?: string
        delegated_by?: string
      }
      const actor =
        typeof data?.actor === 'string' && data.actor.trim()
          ? data.actor.trim().toLowerCase()
          : undefined
      const delegatedBy =
        typeof data?.delegated_by === 'string' && data.delegated_by.trim()
          ? data.delegated_by.trim().toLowerCase()
          : undefined
      // Route tool_use frames by the top-level model field when the
      // backend stamps one (broadcast path). Without this the Claude
      // tool call lands in whichever bubble happens to be last in the
      // message list, which is Gemini's bubble whenever Gemini's
      // turn_start fired second. Falls back to the last assistant
      // bubble for the single-model path where no model tag is sent.
      const toolModel = (lastMessage as unknown as { model?: string }).model
      const routedBubbleId = toolModel ? bubbleIdByModelByTabRef.current[targetTabId]?.get(toolModel) : undefined
      setMessages(prev => {
        const updated = [...prev]
        let idx = updated.length - 1
        if (routedBubbleId) {
          const found = updated.findIndex(m => m.id === routedBubbleId)
          if (found !== -1) idx = found
        }
        const target = updated[idx]
        if (target && target.role === 'assistant') {
          const calls = [...(target.toolCalls ?? [])]
          calls.push({
            id: data.id,
            tool: data.tool,
            input: data.input,
            ...(actor ? { actor } : {}),
            ...(delegatedBy ? { delegatedBy } : {}),
          })
          updated[idx] = {
            ...target,
            toolCalls: calls,
            execution_providers: appendExecutionProvider(target.execution_providers, actor),
          }
        }
        return updated
      })
      // When the chat assistant spawns a background agent (e.g. "spawn
      // roadmap"), bump the agents bus so the Agents page, sidebar
      // badge, and any other listening surface refetch right away. The
      // chat WebSocket does not go through the api wrapper so the
      // automatic bump in api.ts never fires for chat-driven spawns.
      if (data.tool === 'spawn_agent') {
        bumpAgents()
        // Track this agent so the panel polls /status-feedback and
        // drops a plain-language follow-up bubble when the agent
        // transitions to a terminal state (completed, failed,
        // cancelled, stale). Without this the chat goes silent after
        // the Spawn agent card and the user has to ask manually.
        const spawnInput = data.input as { name?: unknown } | undefined
        const agentName =
          typeof spawnInput?.name === 'string' ? spawnInput.name.trim() : ''
        if (agentName) {
          setTrackedAgents(prev => {
            if (prev.some(a => a.name === agentName)) return prev
            return [...prev, { name: agentName }]
          })
        }
      }
    } else if (lastMessage.type === 'mcp_tool_use') {
      const data = lastMessage.data as unknown as { tool: string; server: string; input: Record<string, unknown>; id: string }
      const toolModel = (lastMessage as unknown as { model?: string }).model
      const routedBubbleId = toolModel ? bubbleIdByModelByTabRef.current[targetTabId]?.get(toolModel) : undefined
      setMessages(prev => {
        const updated = [...prev]
        let idx = updated.length - 1
        if (routedBubbleId) {
          const found = updated.findIndex(m => m.id === routedBubbleId)
          if (found !== -1) idx = found
        }
        const target = updated[idx]
        if (target && target.role === 'assistant') {
          const calls = [...(target.toolCalls ?? [])]
          calls.push({ id: data.id, tool: data.tool, input: data.input, isMcp: true, mcpServer: data.server })
          updated[idx] = { ...target, toolCalls: calls }
        }
        return updated
      })
    } else if (lastMessage.type === 'tool_use_delta') {
      // Streaming fragment of a tool_use block's input JSON. Anthropic
      // sends these as `input_json_delta` events; the backend forwards
      // each fragment keyed by the owning tool_use id. We append the
      // partial JSON to the matching tool call's inputJsonRaw buffer
      // and, when the buffer becomes well-formed JSON, promote it to
      // the structured `input` object so the pill's one-line summary
      // (path / command / pattern / title / task_id) populates while
      // streaming. CRITICAL: this branch never touches the bubble's
      // `content` field. Raw JSON fragments must never leak into the
      // visible assistant text body.
      const data = lastMessage.data as unknown as {
        id: string
        partial_json?: string
      }
      const fragment = typeof data?.partial_json === 'string' ? data.partial_json : ''
      if (!data?.id || !fragment) return
      setMessages(prev => {
        const ownerIdx = prev.findIndex(
          m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
        )
        if (ownerIdx === -1) return prev
        const target = prev[ownerIdx]
        if (!target.toolCalls) return prev
        const calls = target.toolCalls.map(tc => {
          if (tc.id !== data.id) return tc
          const nextRaw = (tc.inputJsonRaw ?? '') + fragment
          let nextInput = tc.input
          try {
            const parsed = JSON.parse(nextRaw)
            if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
              nextInput = parsed as Record<string, unknown>
            }
          } catch {
            // Still mid-stream; keep the prior structured input.
          }
          return { ...tc, inputJsonRaw: nextRaw, input: nextInput }
        })
        const updated = [...prev]
        updated[ownerIdx] = { ...target, toolCalls: calls }
        return updated
      })
    } else if (lastMessage.type === 'tool_result') {
      const data = lastMessage.data as unknown as {
        id: string
        result: string
        actor?: string
        delegated_by?: string
      }
      const actor =
        typeof data?.actor === 'string' && data.actor.trim()
          ? data.actor.trim().toLowerCase()
          : undefined
      const delegatedBy =
        typeof data?.delegated_by === 'string' && data.delegated_by.trim()
          ? data.delegated_by.trim().toLowerCase()
          : undefined
      // Find the bubble that owns this tool call by id, regardless of
      // which bubble happens to be last. In broadcast mode the Claude
      // tool result could arrive while Gemini's bubble is still
      // streaming tokens.
      let matchedToolName: string | undefined
      setMessages(prev => {
        const updated = [...prev]
        const ownerIdx = updated.findIndex(
          m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
        )
        const idx = ownerIdx !== -1 ? ownerIdx : updated.length - 1
        const target = updated[idx]
        if (target && target.role === 'assistant' && target.toolCalls) {
          const calls = target.toolCalls.map(tc => {
            if (tc.id === data.id) {
              matchedToolName = tc.tool
              return {
                ...tc,
                result: data.result,
                ...(actor && !tc.actor ? { actor } : {}),
                ...(delegatedBy && !tc.delegatedBy ? { delegatedBy } : {}),
              }
            }
            return tc
          })
          updated[idx] = {
            ...target,
            toolCalls: calls,
            execution_providers: appendExecutionProvider(target.execution_providers, actor),
          }
        }
        return updated
      })
      // When the chat assistant creates a calendar event, tell the
      // Calendar page to refetch immediately. The backend tool handler
      // writes directly through services.calendar.create_event so the
      // normal "bump on POST /calendar" path in api.ts never fires for
      // chat-driven creates. Without this the Calendar tab stays stale
      // until the user reloads. Only bump on apparent success. The tool
      // returns a string starting with "Created calendar event" on
      // success and "Could not..." or "Google Calendar is not connected"
      // on failure, which we skip.
      if (
        matchedToolName === 'create_calendar_event' &&
        typeof data.result === 'string' &&
        data.result.startsWith('Created calendar event')
      ) {
        bumpCalendar()
      }
    } else if (lastMessage.type === 'execution_provider') {
      const data = lastMessage.data as unknown as {
        actor?: string
        delegated_by?: string
        label?: string
      }
      const actor =
        typeof data?.actor === 'string' && data.actor.trim()
          ? data.actor.trim().toLowerCase()
          : undefined
      const frameModel = (lastMessage as unknown as { model?: string }).model
      const routedBubbleId = frameModel ? bubbleIdByModelByTabRef.current[targetTabId]?.get(frameModel) : undefined
      if (actor) {
        setMessages(prev => {
          const updated = [...prev]
          let idx = updated.length - 1
          if (routedBubbleId) {
            const found = updated.findIndex(m => m.id === routedBubbleId)
            if (found !== -1) idx = found
          }
          const target = updated[idx]
          if (target && target.role === 'assistant') {
            updated[idx] = {
              ...target,
              execution_providers: appendExecutionProvider(target.execution_providers, actor),
            }
          }
          return updated
        })
      }
    } else if (lastMessage.type === 'mcp_tool_result') {
      const data = lastMessage.data as unknown as { id: string; result: string; is_error: boolean }
      setMessages(prev => {
        const updated = [...prev]
        const ownerIdx = updated.findIndex(
          m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
        )
        const idx = ownerIdx !== -1 ? ownerIdx : updated.length - 1
        const target = updated[idx]
        if (target && target.role === 'assistant' && target.toolCalls) {
          const calls = target.toolCalls.map(tc =>
            tc.id === data.id ? { ...tc, result: data.is_error ? `Error: ${data.result}` : data.result } : tc,
          )
          updated[idx] = { ...target, toolCalls: calls }
        }
        return updated
      })
    } else if (lastMessage.type === 'provider_fallback') {
      // Anthropic returned 429 (rate-limited) and we switched to Gemini.
      // Show a small inline notice above the incoming response.
      setMessages(prev => [
        ...prev,
        {
          id: genId(),
          role: 'system' as const,
          content: `Switched to Claude Haiku (Claude Sonnet is busy)`,
          model: '',
        },
      ])
    } else if (lastMessage.type === 'model_boundary') {
      setMessages(prev => {
        const last = prev[prev.length - 1]
        // If the last message is already an empty assistant placeholder (created by sendMessage),
        // don't push a duplicate. Just keep the existing one.
        if (last && last.role === 'assistant' && !last.content && !last.toolCalls?.length) {
          return prev
        }
        return [...prev, { id: genId(), role: 'assistant', content: '', model: '' }]
      })
    } else if (lastMessage.type === 'todo-list') {
      const data = lastMessage as unknown as TaskPlan
      if (Array.isArray(data.todos)) {
        setPlans(prev => ({ ...prev, [targetTabId]: data }))
      }
    } else if (lastMessage.type === 'receipts-warning') {
      const warningMsg = (lastMessage as unknown as { message: string }).message
      setMessages(prev => {
        const updated = [...prev]
        const last = updated[updated.length - 1]
        if (last && last.role === 'assistant') {
          updated[updated.length - 1] = { ...last, receiptsWarning: warningMsg }
        }
        return updated
      })
    } else if (lastMessage.type === 'receipts_check') {
      const payload = (lastMessage as unknown as { data: { status: ReceiptsStatus } }).data
      if (payload?.status && payload.status !== 'no_trigger' as string) {
        setMessages(prev => {
          const updated = [...prev]
          const last = updated[updated.length - 1]
          if (last && last.role === 'assistant') {
            updated[updated.length - 1] = { ...last, receiptsStatus: payload.status }
          }
          return updated
        })
      }
    } else if (lastMessage.type === 'file_changes') {
      const fc = lastMessage as unknown as { turn_id: string; files: FileChange[] }
      if (fc.turn_id && Array.isArray(fc.files) && fc.files.length > 0) {
        setMessages(prev => {
          const updated = [...prev]
          const last = updated[updated.length - 1]
          if (last && last.role === 'assistant') {
            updated[updated.length - 1] = { ...last, turn_id: fc.turn_id, fileChanges: fc.files }
          }
          return updated
        })
      }
    } else if (lastMessage.type === 'done') {
      // Extract cache stats from the usage payload so the indicator can show
      // the cache hit ratio for this turn. Only update when cache data exists
      // (first turns or the claude_code path before fix will have zeros).
      const doneUsage = lastMessage.usage
      if (doneUsage) {
        const cr = doneUsage.cache_read_input_tokens ?? 0
        const cc = doneUsage.cache_creation_input_tokens ?? 0
        if (cr + cc > 0) {
          setLastCacheRatio(Math.round((cr / (cr + cc)) * 100))
        }
      }
      // Snapshot any untouched optimistic broadcast placeholders so we can
      // drop columns the server never opened (e.g. an unconfigured provider).
      // If EVERY placeholder from this turn was untouched (the server sent
      // done with zero turn_starts and zero content), keep the first bubble
      // so the grace timer can surface the retryable "No response received"
      // error instead of silently vanishing the reply.
      const broadcastTracker = unopenedPlaceholderIdsByTabRef.current[targetTabId]
        ? {
            all: new Set(unopenedPlaceholderIdsByTabRef.current[targetTabId].all),
            unopened: new Set(unopenedPlaceholderIdsByTabRef.current[targetTabId].unopened),
          }
        : null
      const pruneUntouchedPlaceholders = (list: Message[]): Message[] => {
        if (!broadcastTracker || broadcastTracker.unopened.size === 0) return [...list]
        const untouchedIds = new Set(
          list
            .filter(
              m =>
                broadcastTracker.unopened.has(m.id) &&
                m.role === 'assistant' &&
                !m.content?.trim() &&
                !m.toolCalls?.length &&
                !m.isError,
            )
            .map(m => m.id),
        )
        if (untouchedIds.size === 0) return [...list]
        const anySiblingOpened =
          broadcastTracker.unopened.size < broadcastTracker.all.size ||
          untouchedIds.size < broadcastTracker.all.size
        const idToKeep = anySiblingOpened
          ? null
          : (list.find(m => untouchedIds.has(m.id))?.id ?? null)
        return list.filter(m => !untouchedIds.has(m.id) || m.id === idToKeep)
      }
      // Resolve lastMsgId from the closure messages snapshot BEFORE
      // calling setMessages. Relying on the setMessages reducer to set
      // lastMsgId is a bug: React 18 defers the reducer so the
      // enclosing code runs with lastMsgId still null, and the
      // grace-window timer below never gets registered.
      const remainingMessages = pruneUntouchedPlaceholders(messages)
      const lastExisting = remainingMessages[remainingMessages.length - 1]
      const lastMsgId: string | null =
        lastExisting && lastExisting.role === 'assistant' ? lastExisting.id : null
      setMessages(prev => {
        const updated = pruneUntouchedPlaceholders(prev)
        const last = updated[updated.length - 1]
        if (last && last.role === 'assistant') {
          // Stamp the model name only when the bubble does not already
          // carry one. In parallel broadcast the Claude turn_start and
          // Gemini turn_start already stamp each bubble with its own
          // model via bubbleIdByModelRef, so overwriting here would
          // flip the last bubble's label to currentModel (the dropdown
          // default) and cause the visible relabel bug where Gemini's
          // bubble suddenly renders with a Claude header.
          const normalizedCurrentModel = currentModel ? currentModel.trim().toLowerCase() : null
          const withModel = normalizedCurrentModel && !last.model
            ? { ...last, model: normalizedCurrentModel }
            : last
          // Close any tool calls that never received a result event.
          // The claude-code provider handles tools internally and never
          // sends tool_result messages, so result stays undefined
          // forever. Marking them '' on done stops the spinner and lets
          // the check-circle render without waiting for a result that
          // will never arrive.
          const resolvedCalls = withModel.toolCalls?.map(tc =>
            tc.result === undefined ? { ...tc, result: '' } : tc,
          )
          const mergedExec = mergeExecutionProviders(
            withModel.execution_providers,
            Array.isArray(lastMessage.execution_providers) ? lastMessage.execution_providers : undefined,
          )
          updated[updated.length - 1] = {
            ...withModel,
            toolCalls: resolvedCalls,
            ...(mergedExec ? { execution_providers: mergedExec } : {}),
          }
        }
        return updated
      })
      setTabStreaming(targetTabId, false)
      setTabQueued(targetTabId, false)
      setTabAwaitingServer(targetTabId, false)
      // Record turn duration for the ETA rolling average; clear countdown.
      if (turnStartRef.current !== null) {
        const elapsed = Date.now() - turnStartRef.current
        const hist = turnDurationHistoryRef.current
        turnDurationHistoryRef.current = [...hist, elapsed].slice(-5)
        turnStartRef.current = null
      }
      setEtaMs(null)
      setTabModel(targetTabId, null)
      setTabProgress(targetTabId, null)
      // →1733: clear live status
      setLiveElapsedSec(null)
      setLiveStreamedChars(0)
      // Defensive cleanup. The complete phase usually arrives just
      // before done, but if the backend ever drops it the pill must
      // still go away when the stream ends.
      setMultiAiStatus(null)
      clearBubbleTrackingForTab(targetTabId)
      setActiveStreamingBubbleIds(new Set())
      // Mark the turn as finished. The drain useEffect below picks up
      // any queued messages when both isStreaming and placeholderAwaitingServer
      // settle to false; this covers done AND all other terminal paths
      // (error, plan_banner, timeout) without needing per-handler cleanup.
      turnInFlightRef.current = false
      // Start the 500ms grace window before showing "Done." in the bubble.
      // Some providers (Gemini) can flush a `done` event slightly before
      // their last text tokens reach the client, so we delay the fallback
      // label to avoid a visible flash. If a token arrives inside the
      // window, the token handler cancels the timer (see below).
      if (lastMsgId) {
        const msgId = lastMsgId
        const hasToolCalls = !!(lastExisting && lastExisting.toolCalls?.length)
        const timer = setTimeout(() => {
          doneGraceTimersRef.current.delete(msgId)
          const gotTokens = bubbleGotTokensRef.current.has(msgId)
          if (!gotTokens && !hasToolCalls) {
            // The model produced no text and no tool calls. This is a
            // genuine empty response (the dedup guard already filtered
            // stale `done` events from a previous turn). Show a
            // user-friendly error with a retry button instead of the
            // misleading "Done." label.
            setMessages(prev => {
              const updated = [...prev]
              const target = updated.find(m => m.id === msgId)
              if (target && target.role === 'assistant' && !target.content?.trim()) {
                const idx = updated.indexOf(target)
                updated[idx] = {
                  ...target,
                  content: 'No response received. Please try again.',
                  isError: true,
                }
              }
              return updated
            })
          } else {
            // Normal turn end: either tokens arrived or tool calls happened.
            // Add to confirmedDoneIds so tool-only turns show "Done.".
            setConfirmedDoneIds(prev => {
              const next = new Set(prev)
              next.add(msgId)
              return next
            })
          }
        }, 500)
        doneGraceTimersRef.current.set(msgId, timer)
      }
    } else if (lastMessage.type === 'task_parked') {
      const task = lastMessage.data as unknown as ParkedTask
      if (task?.id) {
        setParkedTasks(prev => [...prev.filter(t => t.id !== task.id), task])
      }
    } else if (lastMessage.type === 'task_resumed') {
      const data = lastMessage.data as unknown as { id: string }
      if (data?.id) {
        setParkedTasks(prev => prev.filter(t => t.id !== data.id))
      }
    } else if (lastMessage.type === 'task_cancelled') {
      const data = lastMessage.data as unknown as { id: string }
      if (data?.id) {
        setParkedTasks(prev => prev.filter(t => t.id !== data.id))
      }
    } else if (lastMessage.type === 'error') {
      // If the error is tagged with a model, it belongs to just that
      // model's bubble in a parallel broadcast. Don't tear down the
      // whole streaming state, because the sibling model is still
      // running. Only globally reset when the error is ungrouped
      // (single-model flow) or when it's the last outstanding model.
      const errorModel = (lastMessage as unknown as { model?: string }).model
      const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
      const targetBubbleId = errorModel
        ? tabBubbleMap?.get(errorModel)
        : undefined
      const hasOtherModelStreaming =
        errorModel &&
        tabBubbleMap &&
        Array.from(tabBubbleMap.keys()).some(m => m !== errorModel)

      if (!hasOtherModelStreaming) {
        delete awaitingStopForSendNowRef.current[targetTabId]
        setTabStreaming(targetTabId, false)
        setTabQueued(targetTabId, false)
        setTabAwaitingServer(targetTabId, false)
        setEtaMs(null)
        setTabModel(targetTabId, null)
        setTabProgress(targetTabId, null)
        setMultiAiStatus(null)
        clearBubbleTrackingForTab(targetTabId)
      }
      setMessages(prev => {
        const updated = [...prev]
        let idx = updated.length - 1
        if (targetBubbleId) {
          const found = updated.findIndex(m => m.id === targetBubbleId)
          if (found !== -1) idx = found
        }
        const target = updated[idx]
        if (target && target.role === 'assistant') {
          // Guard: only mark error on an active streaming or queued bubble.
          // If we are not currently streaming (idle between turns), a background
          // WS reconnect failure must not overwrite a completed response.
          if (!isStreaming && !placeholderAwaitingServer && !isQueued) return prev
          // Flag the bubble so the UI renders an inline Retry button.
          // Re-send logic: the Retry button finds the last user message
          // in this tab and replays its content through sendMessage, so
          // the user never has to re-type after a mid-turn socket drop.
          updated[idx] = applyReplyErrorToBubble(target, targetTabId)
        }
        return updated
      })
    }
    } else {
      // Non-active tab: update that tab's messages and per-tab state maps
      // without disturbing the active tab's UI overlays.
      if (lastMessage.type === 'model_label') {
        const normalizedProvider = (
          lastMessage.provider ||
          (typeof lastMessage.data === 'string' ? lastMessage.data : '')
        )
          .trim()
          .toLowerCase()
        setTabModel(targetTabId, normalizedProvider || null)
        const frameModel = (lastMessage as unknown as { model?: string }).model?.toLowerCase()
        const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
        const routedBubbleId =
          (frameModel && tabBubbleMap?.get(frameModel)) ||
          (normalizedProvider && tabBubbleMap?.get(normalizedProvider)) ||
          currentBubbleIdByTabRef.current[targetTabId] ||
          undefined
        setMessagesForTab(targetTabId, prev => applyModelLabelUpdate(prev, routedBubbleId))
      } else if (lastMessage.type === 'backend_active') {
        const data = lastMessage.data as unknown as { name: string; label: string }
        if (data?.name) {
          setTabBackend(targetTabId, { name: data.name, label: data.label })
        }
      } else if (lastMessage.type === 'thinking') {
        setTabStreaming(targetTabId, true)
      } else if (lastMessage.type === 'step_progress') {
        const data = lastMessage.data as { step: number; max_steps: number }
        if (data?.step && data?.max_steps) {
          setTabProgress(targetTabId, { step: data.step, maxSteps: data.max_steps })
        }
      } else if (lastMessage.type === 'multi_ai_turn_start') {
        const data = lastMessage.data as unknown as { model: string; round: number; message_id?: string }
        if (!data?.model) return
        const normalizedTurnModel = data.model.trim().toLowerCase()
        const tabBubbleMap = getBubbleMapForTab(targetTabId)
        const existingBubbleId =
          tabBubbleMap.get(data.model) || tabBubbleMap.get(normalizedTurnModel)
        if (existingBubbleId) {
          const resolvedId = data.message_id || existingBubbleId
          unopenedPlaceholderIdsByTabRef.current[targetTabId]?.unopened.delete(existingBubbleId)
          unopenedPlaceholderIdsByTabRef.current[targetTabId]?.unopened.delete(resolvedId)
          if (resolvedId !== existingBubbleId) {
            setMessagesForTab(targetTabId, prev =>
              prev.map(m => (m.id === existingBubbleId ? { ...m, id: resolvedId } : m)),
            )
            tabBubbleMap.set(data.model, resolvedId)
            tabBubbleMap.set(normalizedTurnModel, resolvedId)
          }
          currentBubbleIdByTabRef.current[targetTabId] = resolvedId
          setTabStreaming(targetTabId, true)
          return
        }
        const newBubbleId = data.message_id || genId()
        const turnModelId = isPickerProvider(normalizedTurnModel)
          ? (selectedModels[normalizedTurnModel] || undefined)
          : undefined
        const turnModelLabel =
          resolveModelDisplayLabel(normalizedTurnModel, turnModelId) ?? undefined
        const canReusePlaceholder = tabBubbleMap.size === 0
        setMessagesForTab(targetTabId, prev => {
          const last = prev[prev.length - 1]
          if (
            canReusePlaceholder &&
            last &&
            last.role === 'assistant' &&
            !last.content &&
            !last.toolCalls?.length
          ) {
            const reused: Message = {
              ...last,
              id: newBubbleId,
              model: normalizedTurnModel,
              ...(turnModelId ? { model_id: turnModelId } : {}),
              ...(turnModelLabel ? { model_label: turnModelLabel } : {}),
            }
            return [...prev.slice(0, -1), reused]
          }
          const inheritedThreadId = last?.role === 'assistant' ? last?.thread_id : undefined
          return [
            ...prev,
            {
              id: newBubbleId,
              role: 'assistant',
              content: '',
              model: normalizedTurnModel,
              ...(turnModelId ? { model_id: turnModelId } : {}),
              ...(turnModelLabel ? { model_label: turnModelLabel } : {}),
              thread_id: inheritedThreadId,
            },
          ]
        })
        currentBubbleIdByTabRef.current[targetTabId] = newBubbleId
        tabBubbleMap.set(data.model, newBubbleId)
        setTabStreaming(targetTabId, true)
      } else if (lastMessage.type === 'multi_ai_turn_end') {
        const endData = lastMessage.data as unknown as { model?: string }
        if (endData?.model) {
          const normalizedEndModel = endData.model.trim().toLowerCase()
          bubbleIdByModelByTabRef.current[targetTabId]?.delete(endData.model)
          bubbleIdByModelByTabRef.current[targetTabId]?.delete(normalizedEndModel)
        }
        currentBubbleIdByTabRef.current[targetTabId] = null
      } else if (lastMessage.type === 'token') {
        setTabStreaming(targetTabId, true)
        const tokenModel = (lastMessage as unknown as { model?: string }).model
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const targetIdx = findBubbleIndexForTab(updated, targetTabId, tokenModel)
          const target = updated[targetIdx]
          if (target && target.role === 'assistant') {
            bubbleGotTokensRef.current.add(target.id)
            const baseContent = target.isError ? '' : target.content
            updated[targetIdx] = {
              ...target,
              content: baseContent + (lastMessage.data as string),
              isError: undefined,
            }
          }
          return updated
        })
      } else if (lastMessage.type === 'tool_use') {
        const data = lastMessage.data as unknown as {
          tool: string
          input: Record<string, unknown>
          id: string
          actor?: string
          delegated_by?: string
        }
        const actor =
          typeof data?.actor === 'string' && data.actor.trim()
            ? data.actor.trim().toLowerCase()
            : undefined
        const delegatedBy =
          typeof data?.delegated_by === 'string' && data.delegated_by.trim()
            ? data.delegated_by.trim().toLowerCase()
            : undefined
        const toolModel = (lastMessage as unknown as { model?: string }).model
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const targetIdx = findBubbleIndexForTab(updated, targetTabId, toolModel)
          const target = updated[targetIdx]
          if (target && target.role === 'assistant') {
            const calls = [...(target.toolCalls ?? [])]
            calls.push({
              id: data.id,
              tool: data.tool,
              input: data.input,
              ...(actor ? { actor } : {}),
              ...(delegatedBy ? { delegatedBy } : {}),
            })
            updated[targetIdx] = {
              ...target,
              toolCalls: calls,
              execution_providers: appendExecutionProvider(target.execution_providers, actor),
            }
          }
          return updated
        })
        if (data?.tool === 'spawn_agent') {
          bumpAgents()
          const spawnInput = data.input as { name?: unknown } | undefined
          const agentName =
            typeof spawnInput?.name === 'string' ? spawnInput.name.trim() : ''
          if (agentName) {
            setTrackedAgents(prev => {
              if (prev.some(a => a.name === agentName)) return prev
              return [...prev, { name: agentName }]
            })
          }
        }
      } else if (lastMessage.type === 'mcp_tool_use') {
        const data = lastMessage.data as unknown as {
          tool: string
          server: string
          input: Record<string, unknown>
          id: string
        }
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const target = updated[updated.length - 1]
          if (target && target.role === 'assistant') {
            const calls = [...(target.toolCalls ?? [])]
            calls.push({
              id: data.id,
              tool: data.tool,
              input: data.input,
              isMcp: true,
              mcpServer: data.server,
            })
            updated[updated.length - 1] = { ...target, toolCalls: calls }
          }
          return updated
        })
      } else if (lastMessage.type === 'tool_use_delta') {
        const data = lastMessage.data as unknown as {
          id: string
          partial_json?: string
        }
        const fragment = typeof data?.partial_json === 'string' ? data.partial_json : ''
        if (data?.id && fragment) {
          setMessagesForTab(targetTabId, prev => {
            const ownerIdx = prev.findIndex(
              m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
            )
            if (ownerIdx === -1) return prev
            const target = prev[ownerIdx]
            if (!target.toolCalls) return prev
            const calls = target.toolCalls.map(tc => {
              if (tc.id !== data.id) return tc
              const nextRaw = (tc.inputJsonRaw ?? '') + fragment
              let nextInput = tc.input
              try {
                const parsed = JSON.parse(nextRaw)
                if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                  nextInput = parsed as Record<string, unknown>
                }
              } catch {
                // Still mid-stream; keep the prior structured input.
              }
              return { ...tc, inputJsonRaw: nextRaw, input: nextInput }
            })
            const updated = [...prev]
            updated[ownerIdx] = { ...target, toolCalls: calls }
            return updated
          })
        }
      } else if (lastMessage.type === 'tool_result') {
        const data = lastMessage.data as unknown as {
          id: string
          result: string
          actor?: string
          delegated_by?: string
        }
        const actor =
          typeof data?.actor === 'string' && data.actor.trim()
            ? data.actor.trim().toLowerCase()
            : undefined
        const delegatedBy =
          typeof data?.delegated_by === 'string' && data.delegated_by.trim()
            ? data.delegated_by.trim().toLowerCase()
            : undefined
        let matchedToolName: string | undefined
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const ownerIdx = updated.findIndex(
            m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
          )
          const idx = ownerIdx !== -1 ? ownerIdx : updated.length - 1
          const target = updated[idx]
          if (target && target.role === 'assistant' && target.toolCalls) {
            const calls = target.toolCalls.map(tc => {
              if (tc.id === data.id) {
                matchedToolName = tc.tool
                return {
                  ...tc,
                  result: data.result,
                  ...(actor && !tc.actor ? { actor } : {}),
                  ...(delegatedBy && !tc.delegatedBy ? { delegatedBy } : {}),
                }
              }
              return tc
            })
            updated[idx] = {
              ...target,
              toolCalls: calls,
              execution_providers: appendExecutionProvider(target.execution_providers, actor),
            }
          }
          return updated
        })
        if (
          matchedToolName === 'create_calendar_event' &&
          typeof data.result === 'string' &&
          data.result.startsWith('Created calendar event')
        ) {
          bumpCalendar()
        }
      } else if (lastMessage.type === 'mcp_tool_result') {
        const data = lastMessage.data as unknown as {
          id: string
          result: string
          is_error: boolean
        }
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const ownerIdx = updated.findIndex(
            m => m.role === 'assistant' && m.toolCalls?.some(tc => tc.id === data.id),
          )
          const idx = ownerIdx !== -1 ? ownerIdx : updated.length - 1
          const target = updated[idx]
          if (target && target.role === 'assistant' && target.toolCalls) {
            const calls = target.toolCalls.map(tc =>
              tc.id === data.id ? { ...tc, result: data.is_error ? `Error: ${data.result}` : data.result } : tc,
            )
            updated[idx] = { ...target, toolCalls: calls }
          }
          return updated
        })
      } else if (lastMessage.type === 'execution_provider') {
        const data = lastMessage.data as unknown as {
          actor?: string
          delegated_by?: string
          label?: string
        }
        const actor =
          typeof data?.actor === 'string' && data.actor.trim()
            ? data.actor.trim().toLowerCase()
            : undefined
        if (actor) {
          setMessagesForTab(targetTabId, prev => {
            const updated = [...prev]
            const target = updated[updated.length - 1]
            if (target && target.role === 'assistant') {
              updated[updated.length - 1] = {
                ...target,
                execution_providers: appendExecutionProvider(target.execution_providers, actor),
              }
            }
            return updated
          })
        }
      } else if (lastMessage.type === 'todo-list') {
        const data = lastMessage as unknown as TaskPlan
        if (Array.isArray(data.todos)) {
          setPlans(prev => ({ ...prev, [targetTabId]: data }))
        }
      } else if (lastMessage.type === 'file_changes') {
        const fc = lastMessage as unknown as { turn_id: string; files: FileChange[] }
        if (fc.turn_id && Array.isArray(fc.files) && fc.files.length > 0) {
          setMessagesForTab(targetTabId, prev => {
            const updated = [...prev]
            const last = updated[updated.length - 1]
            if (last && last.role === 'assistant') {
              updated[updated.length - 1] = { ...last, turn_id: fc.turn_id, fileChanges: fc.files }
            }
            return updated
          })
        }
      } else if (lastMessage.type === 'done') {
        const tabModel = modelByTabRef.current[targetTabId] ?? null
        const broadcastTracker = unopenedPlaceholderIdsByTabRef.current[targetTabId]
          ? {
              all: new Set(unopenedPlaceholderIdsByTabRef.current[targetTabId].all),
              unopened: new Set(unopenedPlaceholderIdsByTabRef.current[targetTabId].unopened),
            }
          : null
        setMessagesForTab(targetTabId, prev => {
          const untouchedIds =
            broadcastTracker && broadcastTracker.unopened.size > 0
              ? new Set(
                  prev
                    .filter(
                      m =>
                        broadcastTracker.unopened.has(m.id) &&
                        m.role === 'assistant' &&
                        !m.content?.trim() &&
                        !m.toolCalls?.length &&
                        !m.isError,
                    )
                    .map(m => m.id),
                )
              : null
          const anySiblingOpened = Boolean(
            broadcastTracker &&
              untouchedIds &&
              (broadcastTracker.unopened.size < broadcastTracker.all.size ||
                untouchedIds.size < broadcastTracker.all.size),
          )
          const idToKeep =
            untouchedIds && untouchedIds.size > 0 && !anySiblingOpened
              ? (prev.find(m => untouchedIds.has(m.id))?.id ?? null)
              : null
          const updated =
            untouchedIds && untouchedIds.size > 0
              ? prev.filter(m => !untouchedIds.has(m.id) || m.id === idToKeep)
              : [...prev]
          const last = updated[updated.length - 1]
          if (last && last.role === 'assistant') {
            const withModel = tabModel && !last.model
              ? { ...last, model: tabModel }
              : last
            const resolvedCalls = withModel.toolCalls?.map(tc =>
              tc.result === undefined ? { ...tc, result: '' } : tc,
            )
            const mergedExec = mergeExecutionProviders(
              withModel.execution_providers,
              Array.isArray(lastMessage.execution_providers) ? lastMessage.execution_providers : undefined,
            )
            updated[updated.length - 1] = {
              ...withModel,
              toolCalls: resolvedCalls,
              ...(mergedExec ? { execution_providers: mergedExec } : {}),
            }
          }
          return updated
        })
        setTabStreaming(targetTabId, false)
        setTabQueued(targetTabId, false)
        setTabAwaitingServer(targetTabId, false)
        setTabProgress(targetTabId, null)
        setTabModel(targetTabId, null)
        clearBubbleTrackingForTab(targetTabId)
      } else if (lastMessage.type === 'error') {
        const errorModel = (lastMessage as unknown as { model?: string }).model
        const tabBubbleMap = bubbleIdByModelByTabRef.current[targetTabId]
        const hasOtherModelStreaming =
          errorModel &&
          tabBubbleMap &&
          Array.from(tabBubbleMap.keys()).some(m => m !== errorModel)
        setMessagesForTab(targetTabId, prev => {
          const updated = [...prev]
          const targetIdx = findBubbleIndexForTab(updated, targetTabId, errorModel)
          const target = updated[targetIdx]
          if (target && target.role === 'assistant') {
            updated[targetIdx] = applyReplyErrorToBubble(target, targetTabId)
          }
          return updated
        })
        if (!hasOtherModelStreaming) {
          setTabStreaming(targetTabId, false)
          setTabQueued(targetTabId, false)
          setTabAwaitingServer(targetTabId, false)
          setTabProgress(targetTabId, null)
          setTabModel(targetTabId, null)
          clearBubbleTrackingForTab(targetTabId)
        }
      }
    }
  }, [lastMessage, currentModel])

  // Dead-backend safety net: if the UI has been waiting 10 seconds with
  // no server event, the WebSocket is almost certainly a zombie (appears
  // OPEN but the backend restarted and dropped the TCP connection without
  // a close frame). Disconnect to kill the stale socket so the next send
  // reconnects cleanly, then surface the error.
  // Skip this watchdog when the active session is queued waiting on another
  // streaming session on the shared socket.
  useEffect(() => {
    const targetTabId = activeTabId
    if (!placeholderAwaitingServer && !isStreaming) return
    const anotherTabStreaming = Object.entries(streamingByTab).some(
      ([id, s]) => id !== targetTabId && s,
    )
    if (isQueued || anotherTabStreaming) return
    // Only start the dead-backend timer when we are waiting and have
    // NOT yet received any real server event for this turn.
    if (receivedAnyServerEventByTabRef.current[targetTabId]) return
    const deadTimer = setTimeout(() => {
      // Re-check: if a real event arrived or another tab is streaming, abort.
      if (receivedAnyServerEventByTabRef.current[targetTabId]) return
      const otherStreamingNow = Object.entries(streamingByTabRef.current).some(
        ([id, s]) => id !== targetTabId && s,
      )
      if (queuedByTabRef.current[targetTabId] || otherStreamingNow) return
      // Kill any zombie WebSocket so the next send reconnects fresh.
      disconnect()
      setTabStreaming(targetTabId, false)
      setTabQueued(targetTabId, false)
      setTabAwaitingServer(targetTabId, false)
      setMessagesForTab(targetTabId, prev => {
        const updated = [...prev]
        const last = updated[updated.length - 1]
        if (last && last.role === 'assistant' && !last.content?.trim()) {
          const idx = updated.indexOf(last)
          updated[idx] = {
            ...last,
            content:
              'No response after 10 seconds: the server may have restarted. ' +
              'Please try again.',
            isError: true,
          }
        }
        return updated
      })
    }, 10_000)
    return () => clearTimeout(deadTimer)
  }, [activeTabId, placeholderAwaitingServer, isStreaming, isQueued, streamingByTab, disconnect, setTabStreaming, setTabQueued, setTabAwaitingServer, setMessagesForTab])

  // Countdown ticker: ticks every 250ms while a turn is in flight,
  // computing remaining seconds from the send timestamp and etaMs.
  // Holds at 1 rather than going to 0 or negative.
  useEffect(() => {
    if (etaMs === null || (!isStreaming && !placeholderAwaitingServer)) {
      setEtaSeconds(null)
      return
    }
    setEtaSeconds(Math.max(1, Math.ceil(etaMs / 1000)))
    const id = setInterval(() => {
      const start = turnStartRef.current
      if (start === null) return
      const elapsed = Date.now() - start
      setEtaSeconds(Math.max(1, Math.ceil((etaMs - elapsed) / 1000)))
    }, 250)
    return () => clearInterval(id)
  }, [etaMs, isStreaming, placeholderAwaitingServer])

  // →1733: elapsed time ticker. Counts up every second while a turn is in flight.
  useEffect(() => {
    if (!isStreaming && !placeholderAwaitingServer) return
    const id = setInterval(() => {
      const start = turnStartRef.current
      if (start !== null) {
        setLiveElapsedSec(Math.floor((Date.now() - start) / 1000))
      }
    }, 1000)
    return () => clearInterval(id)
  }, [isStreaming, placeholderAwaitingServer])

  // Reset panel-local overlays when the active tab changes while preserving
  // per-tab streaming, queued, progress, model, backend, and draft state maps.
  useEffect(() => {
    setActiveTemplate(null)
    setMultiAiStatus(null)
    setPeerChatPending(null)
    setInlinePrompt(null)
    const activeMap = bubbleIdByModelByTabRef.current[activeTabId]
    setActiveStreamingBubbleIds(activeMap ? new Set(activeMap.values()) : new Set())
    setQueuedMessages([...(turnQueuesRef.current[activeTabId] ?? [])])
    turnInFlightRef.current = Boolean(
      streamingByTabRef.current[activeTabId] ||
      awaitingServerByTabRef.current[activeTabId] ||
      queuedByTabRef.current[activeTabId],
    )
    setEtaMs(null)
    turnStartRef.current = null
    turnDurationHistoryRef.current = []
  }, [activeTabId])

  // Drain the turn queue: when a turn finishes for any reason (done,
  // error, timeout, plan_banner, etc.), isStreaming and
  // placeholderAwaitingServer both settle to false. This effect fires at
  // that point and sends the next queued message so callers never need to
  // think about the queue; they just call sendMessage and it happens.
  // Must stay below the reset above: switching to a chat with a waiting message
  // runs both, and the reset would forget the turn this one just started.
  useEffect(() => {
    if (isStreaming || placeholderAwaitingServer) return
    if (queuePausedByTabRef.current[activeTabId] || queuePausedByTab[activeTabId]) return
    if (awaitingStopForSendNowRef.current[activeTabId]) return
    turnInFlightRef.current = false
    const queue = turnQueuesRef.current[activeTabId] ?? []
    const next = queue[0]
    if (next === undefined) return
    let accepted = false
    try {
      accepted = sendMessageRef.current(next.text, {
        queued: next,
        fromQueue: true,
        targetProvider: next.targetProvider,
        targetModel: next.targetModel,
        effectiveSideBySide: next.effectiveSideBySide,
      })
    } catch {
      accepted = false
    }
    if (accepted) {
      const idx = queue.indexOf(next)
      if (idx !== -1) queue.splice(idx, 1)
      setQueuedMessages([...queue])  // UAT item 11: reflect drain
    } else {
      turnInFlightRef.current = false
    }
  }, [isStreaming, placeholderAwaitingServer, activeTabId, queuePausedByTab])

  // Hydrate chat history from the server on first mount. The server is
  // the source of truth, so anything it returns replaces what was in the
  // localStorage cache. Only mark historyHydrated=true when the server
  // fetch actually succeeds so a failed initial fetch NEVER auto-uploads
  // stale cached local messages to a newly connected Mac.
  useEffect(() => {
    let cancelled = false
    const fromEpoch = privacyEpoch()
    const picksBefore = picksRef.current
    api
      .get<ChatHistoryPayload>('/chat/history')
      .then((data) => {
        if (cancelled || privacyEpoch() !== fromEpoch) return
        takeSavedChats(data, picksBefore)
        setHistoryHydrated(true)
      })
      .catch(() => {
        // Server unreachable. Keep whatever the origin-scoped localStorage cache gave us,
        // and leave historyHydrated=false so we never PUT cached local messages back to the Mac.
      })
    return () => {
      cancelled = true
    }
  }, [])

  // Re-fetch and revision-safely merge /api/chat/history when the WebSocket
  // reconnects (false -> true after mount) or when chatOpen returns (false -> true)
  // so any server-saved replies while disconnected appear immediately.
  const prevConnectedRef = useRef(isConnected)
  const prevChatOpenRef = useRef(panelVisible)
  const syncHistoryFromServer = useCallback(() => {
    const fromEpoch = privacyEpoch()
    api
      .get<ChatHistoryPayload>('/chat/history')
      .then((data) => {
        if (privacyEpoch() !== fromEpoch) return
        applyServerHistory(data, { initial: false })
        setHistoryHydrated(true)
      })
      .catch(() => {
        // Server unreachable; keep current local tabs.
      })
  }, [applyServerHistory])

  useEffect(() => {
    const wasConnected = prevConnectedRef.current
    prevConnectedRef.current = isConnected
    if (wasConnected && !isConnected) {
      awaitingStopForSendNowRef.current = {}
    }
    if (!wasConnected && isConnected) {
      syncHistoryFromServer()
    }
  }, [isConnected, syncHistoryFromServer])

  useEffect(() => {
    const wasOpen = prevChatOpenRef.current
    prevChatOpenRef.current = panelVisible
    if (!wasOpen && panelVisible) {
      syncHistoryFromServer()
    }
  }, [panelVisible, syncHistoryFromServer])

  // Sync chat model and pathway settings from backend on mount if not already changed locally.
  useEffect(() => {
    let cancelled = false
    Promise.resolve(
      api.get<{
        gemini_pathway?: unknown
        claude_pathway?: unknown
        claude_model?: unknown
        gemini_model?: unknown
        codex_model?: unknown
      }>('/settings'),
    )
      .then((data) => {
        if (cancelled || !data) return
        if (!geminiPathwayUserEditedRef.current && isGeminiPathway(data.gemini_pathway)) {
          setGeminiPathway(data.gemini_pathway)
          safeChatLsSet(GEMINI_PATHWAY_STORAGE_KEY, data.gemini_pathway)
        }
        if (!claudePathwayUserEditedRef.current && isClaudePathway(data.claude_pathway)) {
          setClaudePathway(data.claude_pathway)
          safeChatLsSet(CLAUDE_PATHWAY_STORAGE_KEY, data.claude_pathway)
        }
        const modelUpdates: Record<string, string> = {}
        const entries: Array<['claude' | 'gemini' | 'codex', unknown]> = [
          ['claude', data.claude_model],
          ['gemini', data.gemini_model],
          ['codex', data.codex_model],
        ]
        for (const [provider, rawVal] of entries) {
          if (
            !selectedModelsUserEditedRef.current.has(provider) &&
            typeof rawVal === 'string' &&
            rawVal.trim().length > 0
          ) {
            const val = rawVal.trim()
            modelUpdates[provider] = val
            safeChatLsSet(getModelStorageKey(provider), val)
          }
        }
        if (Object.keys(modelUpdates).length > 0) {
          setSelectedModels((prev) => ({ ...prev, ...modelUpdates }))
          if (modelUpdates.claude) {
            setClaudeTier(claudeTierFromModelId(modelUpdates.claude))
          }
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  // Reset in-memory chat state when toggling Demo Mode or switching paired Macs
  // so no messages, drafts, or consent decisions cross session boundaries.
  const prevDemoModeRef = useRef(demoMode)
  useEffect(() => {
    if (prevDemoModeRef.current === demoMode) return
    prevDemoModeRef.current = demoMode
    demoTurnCancelRef.current?.()
    demoTurnCancelRef.current = null
    demoConsentedProvidersRef.current.clear()
    setPendingAiConsent(null)
    setDemoLastMessage(null)
    turnInFlightRef.current = false
    turnQueuesRef.current = {}
    forgetReplies()
    closedTabIdsRef.current = {}
    setQueuedMessages([])
    setStreamingByTab({})
    setQueuedByTab({})
    setAwaitingServerByTab({})
    setDraftByTab({})
    tabClaudePathwayOverrideRef.current = {}
    setTabClaudePathwayOverride({})
    setTabClaudeModelOverride({})
    setMemoryNoteByTab({})
    setDecisionNoteByTab({})
    attachmentDraftByTabRef.current = {}
    clearAllComposerDrafts()
    inputValueRef.current = ''
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput('')
    setPendingImages([])
    setPendingAttachment(null)
    clearAllDoneGraceTimers()

    const freshTab: ChatTab = { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
    setTabs([freshTab])
    setActiveTabId(freshTab.id)
    setHistoryHydrated(false)

    let cancelled = false
    const fromEpoch = privacyEpoch()
    const picksBefore = picksRef.current
    api
      .get<ChatHistoryPayload>('/chat/history')
      .then((data) => {
        if (cancelled || privacyEpoch() !== fromEpoch) return
        takeSavedChats(data, picksBefore)
        setHistoryHydrated(true)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [demoMode, clearAllDoneGraceTimers])

  useEffect(() => {
    const handleSessionSwitch = () => {
      demoTurnCancelRef.current?.()
      demoTurnCancelRef.current = null
      demoConsentedProvidersRef.current.clear()
      setPendingAiConsent(null)
      setDemoLastMessage(null)
      turnInFlightRef.current = false
      turnQueuesRef.current = {}
      forgetReplies()
      closedTabIdsRef.current = {}
      setQueuedMessages([])
      setStreamingByTab({})
      setQueuedByTab({})
      setAwaitingServerByTab({})
      setDraftByTab({})
      setTabClaudePathwayOverride({})
      setTabClaudeModelOverride({})
      setMemoryNoteByTab({})
      attachmentDraftByTabRef.current = {}
      clearAllComposerDrafts()
      inputValueRef.current = ''
      pendingImagesRef.current = []
      pendingAttachmentRef.current = null
      setInput('')
      setPendingImages([])
      setPendingAttachment(null)
      clearAllDoneGraceTimers()
      clearAllChatCacheKeys()
      const freshTab: ChatTab = { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
      setTabs([freshTab])
      setActiveTabId(freshTab.id)
      setHistoryHydrated(false)
    }
    window.addEventListener('youros-session-switch', handleSessionSwitch)
    return () => window.removeEventListener('youros-session-switch', handleSessionSwitch)
  }, [clearAllDoneGraceTimers])

  // Persist tabs. Cache the active tab in localStorage (scoped by Mac origin)
  // for fast first paint, and write the full set of tabs to the server (debounced)
  // so it survives cache clears and device switches. We only start writing to
  // the server after the initial hydrate succeeds so we never overwrite
  // server state with stale local state.
  const lastCachedShapeRef = useRef<{ tabId: string; count: number }>({ tabId: '', count: 0 })
  useEffect(() => {
    if (isDemoMode()) return
    const origin = getActiveChatCacheOrigin()
    if (!origin) return
    const writeCache = () => {
      try {
        const toSave = messages.map(stripMessageImages)
        const cacheKey = getChatCacheKeyForOrigin(origin)
        safeChatLsSet(cacheKey, JSON.stringify({ origin, tabId: activeTabId, messages: toSave }))
        lastCachedShapeRef.current = { tabId: activeTabId, count: messages.length }
      } catch {
        /* quota exceeded, skip */
      }
    }
    const shapeChanged =
      lastCachedShapeRef.current.tabId !== activeTabId ||
      lastCachedShapeRef.current.count !== messages.length
    if (!isStreaming || shapeChanged) {
      writeCache()
      return
    }
    const timer = setTimeout(writeCache, 400)
    return () => clearTimeout(timer)
  }, [messages, activeTabId, isStreaming])

  useEffect(() => {
    if (!historyHydrated || isDemoMode()) return
    if (
      revOnlyTabsRef.current &&
      revOnlyTabsRef.current.tabs === tabs &&
      revOnlyTabsRef.current.activeTabId === activeTabId
    ) {
      revOnlyTabsRef.current = null
      return
    }
    let cancelled = false
    const handle = setTimeout(() => {
      // Strip base64 images before sending so we never blow past the
      // server payload limit.
      let tabsToSave = tabs.map((tab) => ({
        ...tab,
        messages: tab.messages.map(stripMessageImages),
      }))
      // Prune tabs older than 30 days.
      const cutoff = new Date()
      cutoff.setDate(cutoff.getDate() - 30)
      tabsToSave = tabsToSave.filter((tab) => {
        if (!tab.updatedAt) return true
        return new Date(tab.updatedAt) >= cutoff
      })
      // Keep at most 25 tabs. If the active tab would be cut, preserve it.
      if (tabsToSave.length > 25) {
        const sorted = [...tabsToSave].sort((a, b) => {
          const ta = a.updatedAt ? new Date(a.updatedAt).getTime() : 0
          const tb = b.updatedAt ? new Date(b.updatedAt).getTime() : 0
          return tb - ta
        })
        const kept = sorted.slice(0, 25)
        if (!kept.find((t) => t.id === activeTabId)) {
          const active = tabsToSave.find((t) => t.id === activeTabId)
          if (active) kept[kept.length - 1] = active
        }
        tabsToSave = kept
      }
      const savedTabIds = tabsToSave.map((t) => t.id)
      const submittedMeta = new Map(
        tabsToSave.map((t) => [t.id, { name: t.name, archived: Boolean(t.archived) }]),
      )
      const saveEpoch = privacyEpoch()
      api
        .put<ChatHistoryPayload | { ok?: boolean; result?: string; data?: ChatHistoryPayload }>('/chat/history', {
          tabs: tabsToSave,
          active_tab_id: activeTabId,
          deleted_tab_ids: closedTabIdsRef.current,
        })
        .then((rawSaved) => {
          if (cancelled || privacyEpoch() !== saveEpoch) return
          setHistorySaveError(false)
          const saved: ChatHistoryPayload | undefined =
            rawSaved &&
            typeof rawSaved === 'object' &&
            'data' in rawSaved &&
            rawSaved.data &&
            typeof rawSaved.data === 'object'
              ? (rawSaved.data as ChatHistoryPayload)
              : (rawSaved as ChatHistoryPayload | undefined)
          if (saved && Array.isArray(saved.tabs)) {
            const srvById = new Map(saved.tabs.map((t) => [t.id, t]))
            for (const id of savedTabIds) {
              if (!srvById.has(id)) continue
              const srv = srvById.get(id)!
              const sub = submittedMeta.get(id)
              if (renamedHereRef.current.has(id)) {
                const baseline = renamedHereRef.current.get(id)
                if (srv.name === sub?.name || srv.name !== baseline) {
                  renamedHereRef.current.delete(id)
                }
              }
              if (archivedHereRef.current.has(id)) {
                const baseline = archivedHereRef.current.get(id)
                if (Boolean(srv.archived) === Boolean(sub?.archived) || Boolean(srv.archived) !== baseline) {
                  archivedHereRef.current.delete(id)
                }
              }
              if (!renamedHereRef.current.has(id) && !archivedHereRef.current.has(id)) {
                usedHereRef.current.delete(id)
              }
            }
            if (srvById.size > 0) {
              setTabs((prev) => {
                let changed = false
                let needsRetry = false
                const next = prev.map((tab) => {
                  const srv = srvById.get(tab.id)
                  if (!srv) return tab
                  const prevRev = tab.revision ?? 0
                  const srvRev = typeof srv.revision === 'number' ? srv.revision : 0
                  const nextRev = Math.max(prevRev, srvRev)
                  const revBumped = nextRev > prevRev
                  const pendingRename = renamedHereRef.current.has(tab.id)
                  const pendingArchive = archivedHereRef.current.has(tab.id)

                  let nextTab = tab
                  const remoteDeletes = srv.deleted_message_ids ?? {}
                  if (Object.keys(remoteDeletes).some(id => !Object.hasOwn(tab.deleted_message_ids ?? {}, id))) {
                    nextTab = { ...tab, deleted_message_ids: { ...tab.deleted_message_ids, ...remoteDeletes },
                      messages: tab.messages.filter(m => !Object.hasOwn(remoteDeletes, m.id)) }
                    changed = true
                  }
                  if (revBumped) {
                    nextTab = { ...nextTab, revision: nextRev }
                    changed = true
                    if (pendingRename || pendingArchive) {
                      needsRetry = true
                    }
                  }
                  if (!pendingRename && srv.name && srv.name !== nextTab.name) {
                    nextTab = { ...nextTab, name: srv.name }
                    changed = true
                  }
                  if (!pendingArchive && Boolean(srv.archived) !== Boolean(nextTab.archived)) {
                    nextTab = { ...nextTab, archived: srv.archived }
                    changed = true
                  }
                  if (!pendingRename && !pendingArchive && srv.updatedAt) {
                    const srvTime = Date.parse(srv.updatedAt)
                    const localTime = nextTab.updatedAt ? Date.parse(nextTab.updatedAt) : NaN
                    if (
                      !Number.isNaN(srvTime) &&
                      (Number.isNaN(localTime) || srvTime > localTime) &&
                      srv.updatedAt !== nextTab.updatedAt
                    ) {
                      nextTab = { ...nextTab, updatedAt: srv.updatedAt }
                      changed = true
                    }
                  }
                  return nextTab
                })
                if (!changed) return prev
                if (!needsRetry) {
                  revOnlyTabsRef.current = { tabs: next, activeTabId: activeTabIdRef.current }
                }
                return next
              })
            }
            const serverDeleted =
              saved.deleted_tab_ids && typeof saved.deleted_tab_ids === 'object'
                ? saved.deleted_tab_ids
                : null
            if (serverDeleted && savedTabIds.some((id) => id in serverDeleted && !(id in closedTabIdsRef.current))) {
              applyServerHistory(saved, { initial: false })
            }
          } else {
            for (const id of savedTabIds) {
              renamedHereRef.current.delete(id)
              archivedHereRef.current.delete(id)
              usedHereRef.current.delete(id)
            }
          }
        })
        .catch(() => {
          if (!cancelled) setHistorySaveError(true)
        })
    }, 500)
    return () => {
      cancelled = true
      clearTimeout(handle)
    }
  }, [tabs, activeTabId, historyHydrated, applyServerHistory])

  const stickToBottomRef = useRef(true)

  useEffect(() => {
    if (!stickToBottomRef.current) return
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  // Focus input when starting a reply
  useEffect(() => {
    if (replyingTo) inputRef.current?.focus()
  }, [replyingTo])

  // Auto-resize the chat composer textarea up to 160px max height
  useEffect(() => {
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    if (el.scrollHeight > 0) {
      el.style.height = `${Math.min(el.scrollHeight, 160)}px`
    }
  }, [input])

  // Close the SpecWizard dialog on Escape
  useEffect(() => {
    if (!showSpecWizard) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setShowSpecWizard(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [showSpecWizard])

  // Toggle Steps & Files pane on Cmd+\ (Mac) or Ctrl+\ (Windows/Linux) in full-page mode
  useEffect(() => {
    if (!fullPage) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '\\' || e.altKey) return
      const isMod = (e.metaKey && !e.ctrlKey) || (e.ctrlKey && !e.metaKey)
      if (!isMod) return
      if (showSpecWizard || showNeedleModal || memoryDrawerOpen || confirmProps.open) return
      e.preventDefault()
      toggleWorkspacePane()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [fullPage, showSpecWizard, showNeedleModal, memoryDrawerOpen, confirmProps.open, toggleWorkspacePane])

  // Push-driven banner cleanup: when a tracked agent disappears from the
  // global running set (delivered by the WebSocket feed via
  // useRunningAgentsStore), drop it from trackedAgents so the
  // "agents running" banner hides instantly.
  //
  // The seenRunningRef gate prevents a freshly spawned agent from being
  // dropped before it has appeared in any snapshot. We only drop names
  // we have observed running at least once.
  useEffect(() => {
    if (!runningAgentsConnected) return
    if (trackedAgents.length === 0) return
    const runningNames = new Set(runningAgentsList.map(a => a.name))
    trackedAgents.forEach(a => {
      if (runningNames.has(a.name)) seenRunningRef.current.add(a.name)
    })
    const next = trackedAgents.filter(
      a => !seenRunningRef.current.has(a.name) || runningNames.has(a.name)
    )
    if (next.length !== trackedAgents.length) {
      setTrackedAgents(next)
    }
  }, [runningAgentsList, runningAgentsConnected, trackedAgents])

  // Spawn-agent follow-up feedback: WS-driven (replaces 30s HTTP poll).
  // When the backend transitions a tracked agent to a terminal state it
  // fires a delta on /api/ws/agents/state that includes `feedback` and
  // `terminal=true`. useRunningAgentsFeed writes this to lastTerminatedAgent
  // in the store. We react here: append the plain-language bubble and drop
  // the entry from trackedAgents. The bubble text comes directly from the
  // backend (same shape as the old status-feedback endpoint).
  useEffect(() => {
    if (!lastTerminatedAgent) return
    const agent = trackedAgents.find(a => a.name === lastTerminatedAgent.name)
    if (!agent) return
    setMessages(prev => [
      ...prev,
      {
        id: genId(),
        role: 'assistant',
        content: lastTerminatedAgent.feedback || `Agent ${lastTerminatedAgent.name} finished.`,
        model: 'myos',
      },
    ])
    setTrackedAgents(prev => prev.filter(a => a.name !== lastTerminatedAgent.name))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastTerminatedAgent])

  // Resize handling. We throttle mouse move writes to the store with
  // requestAnimationFrame so a fast drag does not flood Zustand with
  // dozens of updates per frame. The store still clamps to the current
  // [min, viewport - reserved] range so the chat never crosses over the
  // sidebar or shrinks below a usable width.
  const handleMouseDown = useCallback(() => {
    setIsResizing(true)
  }, [setIsResizing])

  useEffect(() => {
    if (!isResizing) return

    let pendingWidth: number | null = null
    let rafId: number | null = null

    const flush = () => {
      rafId = null
      if (pendingWidth !== null) {
        setChatWidth(pendingWidth)
        pendingWidth = null
      }
    }

    const handleMouseMove = (e: MouseEvent) => {
      pendingWidth = sidebarPosition === 'right' ? e.clientX : window.innerWidth - e.clientX
      if (rafId === null) {
        rafId = typeof requestAnimationFrame !== 'undefined'
          ? requestAnimationFrame(flush)
          : (setTimeout(flush, 16) as unknown as number)
      }
    }

    const handleMouseUp = () => {
      if (pendingWidth !== null) {
        setChatWidth(pendingWidth)
        pendingWidth = null
      }
      setIsResizing(false)
    }

    document.addEventListener('mousemove', handleMouseMove)
    document.addEventListener('mouseup', handleMouseUp)
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'

    return () => {
      document.removeEventListener('mousemove', handleMouseMove)
      document.removeEventListener('mouseup', handleMouseUp)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      if (rafId !== null) {
        if (typeof cancelAnimationFrame !== 'undefined') {
          cancelAnimationFrame(rafId)
        } else {
          clearTimeout(rafId)
        }
      }
    }
  }, [isResizing, setChatWidth, setIsResizing, sidebarPosition])

  // Re-clamp the chat width when the viewport shrinks. Without this a
  // user could resize the chat to 1200px on a wide monitor, unplug the
  // monitor, and end up on a 1024px laptop where the chat now hides the
  // whole main content area.
  useEffect(() => {
    const handleWindowResize = () => {
      setChatWidth(chatWidth)
    }
    window.addEventListener('resize', handleWindowResize)
    return () => window.removeEventListener('resize', handleWindowResize)
  }, [chatWidth, setChatWidth])

  const toggleSpeech = useCallback(() => {
    if (isListening && speechRecRef.current) {
      speechRecRef.current.stop()
      setIsListening(false)
      return
    }
    if (!isVoiceCaptureSupported()) return
    const SpeechRec = (window as unknown as Record<string, unknown>).SpeechRecognition || (window as unknown as Record<string, unknown>).webkitSpeechRecognition
    if (!SpeechRec) return
    const recognition = new (SpeechRec as new () => SpeechRecognition)()
    recognition.lang = 'en-US'
    recognition.interimResults = false
    recognition.maxAlternatives = 1
    recognition.onresult = (event: SpeechRecognitionEvent) => {
      const transcript = event.results[0]?.[0]?.transcript ?? ''
      if (transcript) {
        setInput((prev) => (prev ? prev + ' ' + transcript : transcript))
      }
    }
    recognition.onend = () => {
      setIsListening(false)
      speechRecRef.current = null
    }
    recognition.onerror = () => {
      setIsListening(false)
      speechRecRef.current = null
    }
    speechRecRef.current = recognition
    recognition.start()
    setIsListening(true)
  }, [isListening])

  // Build the command context once per render cycle. The callbacks close over
  // current state so we can mutate chat without prop-drilling into slashCommands.ts.
  // IMPORTANT: must live before the `if (!chatOpen) return null` guard so these
  // hooks are always called unconditionally (Rules of Hooks).
  const commandCtx = useMemo(() => ({
    addSystemMessage: (text: string) => {
      const sysMsg = { id: genId(), role: 'assistant' as const, content: text, model: 'myos' }
      setMessages(prev => [...prev, sysMsg])
    },
    clearChat: () => {
      const currentTab = activeTabId
      usedHereRef.current.add(currentTab)
      if (turnInFlightRef.current || streamingByTabRef.current[currentTab]) handleStopTab(currentTab)
      setTabs(prev => prev.map(tab => tab.id === currentTab ? removeMessages(tab, tab.messages) : tab))
      setHistoryTrimNoticeByTab(prev => {
        if (!(currentTab in prev)) return prev
        const next = { ...prev }
        delete next[currentTab]
        return next
      })
    },
    openNeedleModal: () => setShowNeedleModal(true),
    openSpecModal: () => setShowSpecWizard(true),
    openGiphy: () => { setShowGiphy(true); setGiphyInitialSearch('') },
    togglePlanMode: () => {
      const current = safeChatLsGet('plan_mode') === '1'
      safeChatLsSet('plan_mode', current ? '0' : '1')
      const sysMsg = { id: genId(), role: 'assistant' as const, content: current ? 'Plan mode off.' : 'Plan mode on. Describe what you want to build.', model: 'myos' }
      setMessages(prev => [...prev, sysMsg])
    },
    runSkill: async (skillId: string) => {
      const pendingMsg = { id: genId(), role: 'assistant' as const, content: '', model: 'myos' }
      setMessages(prev => [...prev, pendingMsg])
      try {
        const result = await api.post<{ output?: string; status?: string }>('/skills/run', { skill_id: skillId, args: {} })
        setMessages(prev => prev.map(m =>
          m.id === pendingMsg.id
            ? { ...m, content: result?.output ?? `/${skillId} finished.` }
            : m
        ))
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'unknown error'
        setMessages(prev => prev.map(m =>
          m.id === pendingMsg.id
            ? { ...m, content: `/${skillId} failed: ${msg}`, isError: true }
            : m
        ))
      }
    },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [activeTabId, setMessages])
  const allSlashCommands = useMemo(() => {
    const commands = createSlashCommands(commandCtx)
    return isNativeIos() || demoMode
      ? commands.filter((cmd) => cmd.id !== '/giphy')
      : commands
  }, [commandCtx, demoMode])
  const visibleSlashCommands = useMemo(
    () => (slashQuery === null ? [] : filterCommands(allSlashCommands, slashQuery)),
    [allSlashCommands, slashQuery],
  )

  const handleSwitchTabRef = useRef<(tabId: string) => void>(() => {})
  const selectTabFromQuery = useCallback((tabId: string) => {
    const before = picksRef.current
    handleSwitchTabRef.current(tabId)
    picksRef.current = before // opened by the link, not by the person
  }, [])
  const selectExternalChatFromQuery = useCallback((key: string) => {
    setSelectedExternalChatKey(key)
  }, [])

  // Approved actions that finished while this screen was watching.
  const finishedHereRef = useRef<string[]>([])
  const carryingOnRef = useRef(false)
  const carryOnRef = useRef<() => Promise<void>>(async () => {})
  useEffect(() => onApprovalFinished((id) => {
    finishedHereRef.current.push(id)
    void carryOnRef.current()
  }), [])
  // Also look when a chat opens, a reply ends or the phone comes back, so a
  // result that finished meanwhile is never forgotten.
  useEffect(() => {
    if (isConnected && !isStreaming && !placeholderAwaitingServer) void carryOnRef.current()
  }, [activeTabId, chatOpen, isConnected, isStreaming, placeholderAwaitingServer])

  if (!fullPage && !chatOpen) return null

  const appendImageFiles = (files: File[]) => {
    const imageFiles = files.filter((file) => !file.type || file.type.startsWith('image/'))
    if (imageFiles.length === 0) return
    const targetTab = activeTabIdRef.current
    const fromEpoch = privacyEpoch()
    void Promise.all(
      imageFiles.map(
        (file) =>
          new Promise<string | null>((resolve) => {
            const reader = new FileReader()
            reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : null)
            reader.onerror = () => resolve(null)
            reader.readAsDataURL(file)
          }),
      ),
    ).then((loaded) => {
      if (privacyEpoch() !== fromEpoch) return
      const valid = loaded.filter((url): url is string => Boolean(url))
      if (valid.length === 0) return
      if (activeTabIdRef.current === targetTab) {
        setPendingImagesForActiveTab((prev) => [...prev, ...valid].slice(0, MAX_PENDING_IMAGES))
        return
      }
      const existing = readComposerDraft(targetTab)
      const existingImages = existing?.images ?? attachmentDraftByTabRef.current?.[targetTab]?.images ?? []
      const existingAttachment = existing?.attachment ?? attachmentDraftByTabRef.current?.[targetTab]?.attachment ?? null
      const existingText = existing?.text ?? draftByTabRef.current[targetTab] ?? ''
      syncTabDraft(
        targetTab,
        existingText,
        [...existingImages, ...valid].slice(0, MAX_PENDING_IMAGES),
        existingAttachment,
      )
    })
  }

  const handlePaste = (e: React.ClipboardEvent) => {
    const items = e.clipboardData.items
    const files: File[] = []
    for (let i = 0; i < items.length; i++) {
      if (items[i].type.startsWith('image/')) {
        const file = items[i].getAsFile()
        if (file) files.push(file)
      }
    }
    if (files.length === 0) return
    e.preventDefault()
    appendImageFiles(files)
  }

  const handleImageFileSelected = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? [])
    e.target.value = ''
    appendImageFiles(files)
  }

  const handleComposerDragOver = (e: React.DragEvent) => {
    if (Array.from(e.dataTransfer.types).includes('Files')) {
      e.preventDefault()
    }
  }

  const handleComposerDrop = (e: React.DragEvent) => {
    const files = Array.from(e.dataTransfer.files ?? []).filter((f) => f.type.startsWith('image/'))
    if (files.length === 0) return
    e.preventDefault()
    appendImageFiles(files)
  }

  const computeEta = () => {
    const hist = turnDurationHistoryRef.current
    if (hist.length === 0) return 15000
    return hist.reduce((a, b) => a + b, 0) / hist.length
  }

  const sendMessage = (
    text: string,
    options?: {
      modelOverride?: string
      forceSingleModel?: boolean
      skipConsentCheck?: boolean
      fromComposer?: boolean
      fromQueue?: boolean
      targetProvider?: string
      targetModel?: string | null
      effectiveSideBySide?: boolean
      queued?: QueuedMessage
      note?: string
      followUpOf?: string
      claudePathwayOverride?: ClaudePathway
      claudeTierOverride?: ClaudeTier
    },
  ): boolean => {
    // Only the composer, or a message that waited, carries a picture or file.
    const queued = options?.queued
    const retry = queued?.retry
    const images = queued ? queued.images : options?.note ? [] : pendingImages
    const attachment = queued ? queued.attachment : options?.note ? null : pendingAttachment
    const note = queued?.note ?? options?.note
    const followUpOf = queued?.followUpOf ?? options?.followUpOf
    if (!queued && !note) picksRef.current += 1 // the person chose this chat
    usedHereRef.current.add(activeTabId)
    // Handle /giphy command
    if (!isNativeIos() && !demoMode && text.trim().toLowerCase().startsWith('/giphy')) {
      const searchTerm = text.trim().slice(6).trim()
      setGiphyInitialSearch(searchTerm)
      setShowGiphy(true)
      return true
    }

    // Handle "create tasks from this roadmap" and its variants. The
    // backend reads the latest roadmap.md, parses items, and creates
    // tasks. We show the user's message and a reply bubble inline
    // without the WebSocket round-trip so the model cost is zero.
    if (isRoadmapToTasksRequest(text)) {
      handleRoadmapToTasks(text.trim())
      return true
    }

    if (!text.trim() && images.length === 0 && !attachment && !retry?.user.gifUrl) return false

    const resolvedDefaultModel = options?.targetProvider ?? defaultChatModel
    const effectiveReplyingToPreview = options?.modelOverride ? null : queued ? queued.replyTo : replyingTo
    const repliedToPreview = effectiveReplyingToPreview
      ? messages.find(m => m.id === effectiveReplyingToPreview)
      : undefined
    const replyTargetPreview = repliedToPreview && isChatModel(repliedToPreview.model)
      ? repliedToPreview.model
      : null
    const effectiveSideBySidePreview =
      options?.effectiveSideBySide !== undefined
        ? options.effectiveSideBySide
        : options?.forceSingleModel
          ? false
          : (sideBySideEnabled && !replyTargetPreview)
    const previewTargetProvider = (
      options?.modelOverride
        ? options.modelOverride
        : (replyTargetPreview ?? resolvedDefaultModel)
    ).toLowerCase()
    const previewTargetModel =
      !effectiveSideBySidePreview && isPickerProvider(previewTargetProvider)
        ? (options?.targetModel !== undefined
            ? (options.targetModel || undefined)
            : (getSelectedModelForProvider(previewTargetProvider) || undefined))
        : undefined

    // Apple Guideline 5.1.2: before sending the first chat message to a given
    // third-party AI provider on native iOS, require explicit per-provider
    // consent naming the exact company receiving the message.
    if (isNativeIos() && !options?.skipConsentCheck) {
      const targetProviders = resolveAiConsentProviders({
        text,
        modelOverride: options?.modelOverride,
        replyTargetModel: replyTargetPreview,
        defaultModel: resolvedDefaultModel,
        effectiveSideBySide: effectiveSideBySidePreview,
        allModelKeys: modelsForAll(chatModels),
      })
      const unconsented = targetProviders.filter((p) => {
        if (isDemoMode()) {
          return !demoConsentedProvidersRef.current.has(p.companyKey)
        }
        return safeChatLsGet(`${AI_CONSENT_LS_PREFIX}${p.companyKey}`) !== '1'
      })
      if (unconsented.length > 0) {
        const isFromQueue = Boolean(
          options?.fromQueue ||
          (queued?.id && (turnQueuesRef.current[activeTabId] ?? []).some((item) => item.id === queued.id)),
        )
        setPendingAiConsent({
          kind: 'message',
          text,
          options: {
            modelOverride: options?.modelOverride,
            forceSingleModel: options?.forceSingleModel,
            queued,
            note: options?.note,
            followUpOf: options?.followUpOf,
            claudePathwayOverride: options?.claudePathwayOverride,
            claudeTierOverride: options?.claudeTierOverride,
          },
          providers: unconsented,
          targetProvider: resolvedDefaultModel,
          targetModel: previewTargetModel ?? null,
          effectiveSideBySide: effectiveSideBySidePreview,
          fromComposer: options?.fromComposer,
          fromQueue: isFromQueue,
        })
        return false
      }
    }

    // If a turn is already in flight, hold this message until done fires.
    if (turnInFlightRef.current) {
      const queue = (turnQueuesRef.current[activeTabId] ??= [])
      const snapshotFields = {
        targetProvider: resolvedDefaultModel,
        targetModel: previewTargetModel ?? null,
        effectiveSideBySide: effectiveSideBySidePreview,
        ...(options?.claudePathwayOverride ? { claudePathwayOverride: options.claudePathwayOverride } : {}),
        ...(options?.claudeTierOverride ? { claudeTierOverride: options.claudeTierOverride } : {}),
      }
      const entry = queued
        ? { ...queued, ...snapshotFields, id: queued.id ?? genId() }
        : { id: genId(), text, images, attachment, note, followUpOf, replyTo: replyingTo, ...snapshotFields }
      queue.push(entry)
      setQueuedMessages([...queue])  // UAT item 11: reflect enqueue
      if (!queued && !note) {
        pendingImagesRef.current = []
        pendingAttachmentRef.current = null
        setPendingImages([])
        setPendingAttachment(null)
        clearTabDraft(activeTabId)
      }
      return true
    }
    turnInFlightRef.current = true
    // Clear any prior template badge so the next response shows its own.
    setActiveTemplate(null)
    // Clear the previous-turn cache ratio so a new turn starts fresh.
    setLastCacheRatio(null)
    // Clear any previous turn's inline memory and decision notes so normal turns stay quiet.
    setMemoryNoteByTab((prev) => {
      if (!(activeTabId in prev)) return prev
      const next = { ...prev }
      delete next[activeTabId]
      return next
    })
    setDecisionNoteByTab((prev) => {
      if (!(activeTabId in prev)) return prev
      const next = { ...prev }
      delete next[activeTabId]
      return next
    })

    const effectiveReplyingTo = options?.modelOverride ? null : queued ? queued.replyTo : replyingTo

    // Determine thread_id for this message. If replying to something that
    // already belongs to a thread, inherit that thread_id. If replying to a
    // root message (no thread_id), start a new thread rooted at that message.
    let replyThreadId: string | null = null
    if (effectiveReplyingTo) {
      const parentMsg = messages.find(m => m.id === effectiveReplyingTo)
      if (parentMsg) {
        replyThreadId = parentMsg.thread_id ?? parentMsg.id
      }
    }

    let msgContent = text.trim()
    if (attachment) {
      const ref = attachment.path
        ? `[Attached: ${attachment.name} - ${attachment.path}]`
        : `[Attached: ${attachment.name}]`
      msgContent = msgContent ? `${msgContent}\n${ref}` : ref
    }

    const userMsgId = genId()
    const nowIso = new Date().toISOString()
    const userMessage: Message = {
      id: userMsgId,
      role: 'user',
      content: msgContent,
      ...(retry?.user.gifUrl ? { gifUrl: retry.user.gifUrl } : {}),
      replyTo: effectiveReplyingTo || undefined,
      thread_id: replyThreadId,
      imageUrl: images.length === 1 ? images[0] : undefined,
      imageUrls: images.length > 0 ? images : undefined,
      ...(note ? { note } : {}),
      timestamp: nowIso,
    }

    const targetModel = options?.modelOverride ?? resolvedDefaultModel
    const mentionMatch = options?.modelOverride ? null : text.match(AI_SINGLE_MODEL_MENTION_RE)
    const detectedModel = (mentionMatch ? mentionMatch[1] : targetModel).toLowerCase()

    // When replying to a specific model's message, route to that provider
    // only instead of broadcasting to every model (→1579).
    const repliedToMsg = effectiveReplyingTo ? messages.find(m => m.id === effectiveReplyingTo) : undefined
    const replyTargetModel = repliedToMsg && isChatModel(repliedToMsg.model)
      ? repliedToMsg.model
      : null
    const effectiveSideBySide =
      options?.effectiveSideBySide !== undefined
        ? options.effectiveSideBySide
        : options?.forceSingleModel
          ? false
          : (sideBySideEnabled && !replyTargetModel)
    const targetProviderKey = (
      options?.modelOverride
        ? options.modelOverride
        : (replyTargetModel ?? resolvedDefaultModel)
    ).toLowerCase()
    const wsModel = `@${targetProviderKey}`
    const activeModelId = !effectiveSideBySide && isPickerProvider(targetProviderKey)
      ? (options?.targetModel !== undefined
          ? (options.targetModel || undefined)
          : (getSelectedModelForProvider(targetProviderKey) || undefined))
      : undefined
    const optimisticProvider = mentionMatch ? detectedModel : targetProviderKey
    const optimisticModelId = !effectiveSideBySide && isPickerProvider(optimisticProvider)
      ? (optimisticProvider === targetProviderKey && options?.targetModel !== undefined
          ? (options.targetModel || undefined)
          : (getSelectedModelForProvider(optimisticProvider) || undefined))
      : undefined
    const optimisticModelLabel =
      resolveModelDisplayLabel(optimisticProvider, optimisticModelId) ?? undefined

    const previousMessagesSnapshot = messages
    const baseMessages = retry
      ? messages.filter(m => m.id !== retry.user.id && m.id !== retry.failed.id)
      : messages
    if (retry) setTabs(prev => prev.map(tab => tab.id === activeTabId
      ? removeMessages(tab, [retry.user, retry.failed]) : tab))
    const updatedMessages = [...baseMessages, userMessage]
    const assistantMessageId = genId()
    const readyAllModels = effectiveSideBySide && !isDemoMode() ? modelsForAll(chatModels) : []
    const broadcastModels =
      effectiveSideBySide && !isDemoMode()
        ? (readyAllModels.length > 0 ? readyAllModels : ['claude', 'gemini'])
        : []
    const placeholderMessages: Message[] =
      broadcastModels.length > 0
        ? broadcastModels.map((modelKey, idx) => {
            const normalizedKey = modelKey.trim().toLowerCase()
            const mId = isPickerProvider(normalizedKey)
              ? (getSelectedModelForProvider(normalizedKey) || undefined)
              : undefined
            const mLabel = resolveModelDisplayLabel(normalizedKey, mId) ?? undefined
            return {
              id: idx === 0 ? assistantMessageId : `${assistantMessageId}-${idx + 1}`,
              role: 'assistant',
              content: '',
              model: normalizedKey,
              ...(mId ? { model_id: mId } : {}),
              ...(mLabel ? { model_label: mLabel } : {}),
              thread_id: replyThreadId,
              timestamp: nowIso,
            }
          })
        : [
            {
              id: assistantMessageId,
              role: 'assistant',
              content: '',
              model: optimisticProvider,
              ...(optimisticModelId ? { model_id: optimisticModelId } : {}),
              ...(optimisticModelLabel ? { model_label: optimisticModelLabel } : {}),
              thread_id: replyThreadId,
              timestamp: nowIso,
            },
          ]
    const assistantMessage = placeholderMessages[0]
    const targetTabId = activeTabId
    const anotherTabStreaming = Object.entries(streamingByTabRef.current).some(
      ([id, s]) => id !== targetTabId && s,
    )
    setMessages([...updatedMessages, ...placeholderMessages])
    if (anotherTabStreaming) {
      setTabQueued(targetTabId, true)
      setTabStreaming(targetTabId, false)
    } else {
      setTabQueued(targetTabId, false)
      setTabStreaming(targetTabId, true)
    }
    setTabAwaitingServer(targetTabId, true)
    // →1733: reset live status for new turn
    setLiveElapsedSec(0)
    setLiveStreamedChars(0)
    setTabModel(targetTabId, optimisticProvider)
    setReplyingTo(null)
    if (!queued && !note) {
      pendingImagesRef.current = []
      pendingAttachmentRef.current = null
      setPendingImages([])
      setPendingAttachment(null)
      clearTabDraft(targetTabId)
    }
    // Reset turn-level tracking for the new message so stale state
    // from the previous turn does not leak into the new one.
    // Note: processedMessageRef is intentionally NOT reset here. The
    // stale lastMessage object from the previous turn will be the same
    // reference, so the dedup guard in the useEffect skips it. The new
    // turn's first real WebSocket event will be a different object.
    receivedAnyServerEventByTabRef.current[targetTabId] = false
    turnStartRef.current = Date.now()
    setEtaMs(computeEta())

    // Build the messages payload. Include the model field on assistant
    // messages so the backend can detect multi-model conversations and
    // include the full history for models that need cross-model context.
    // Never include unverified cached messages before /chat/history confirms
    // whether history was cleared on another device.
    const omitUnverifiedCache = !historyHydrated
    const apiSourceMessages = omitUnverifiedCache
      ? updatedMessages.filter(m => Boolean(m.id) && !cacheHydratedMessageIdsRef.current.has(m.id))
      : updatedMessages
    const apiMessages = apiSourceMessages.map(m => {
      const base: Record<string, string> = { role: m.role, content: m.content || '' }
      if (m.model) base.model = m.model
      const msgImages = getMessageImages(m)
      if (msgImages.length > 0) {
        base.content = m.content || (msgImages.length === 1 ? '[image]' : '[images]')
        ;(base as any).images = msgImages
        if (msgImages.length === 1) (base as any).image = msgImages[0]
      }
      if (m.gifUrl) base.content = `[gif:${m.gifUrl}]`
      // Include id and thread_id so the backend's build_thread_context can
      // isolate the AI's context to the correct thread (→1243).
      if (m.id) base.id = m.id
      if (m.thread_id) base.thread_id = m.thread_id
      return base
    })
    if (userMessage.replyTo) {
      const repliedMsg = messages.find(m => m.id === userMessage.replyTo)
      if (repliedMsg) {
        const replyContent = repliedMsg.gifUrl ? '[GIF]' : repliedMsg.content
        const sender = repliedMsg.role === 'user' ? 'the user' : (repliedMsg.model || 'the assistant')
        const lastIdx = apiMessages.length - 1
        apiMessages[lastIdx] = {
          ...apiMessages[lastIdx],
          content: `[Replying to ${sender}: "${replyContent.slice(0, 100)}"]\n\n${apiMessages[lastIdx].content}`,
        }
      }
    }

    if (isDemoMode()) {
      demoTurnCancelRef.current?.()
      const demoTabId = activeTabId
      demoTurnCancelRef.current = createDemoChatTurn(msgContent, optimisticProvider, (ev) => {
        flushSync(() => {
          setDemoLastMessage({
            ...(ev as unknown as WSMessage),
            tab_id: demoTabId,
          })
        })
      })
      return true
    }

    sentInSessionTabIdsRef.current.add(activeTabId)
    clearBubbleTrackingForTab(activeTabId)
    if (broadcastModels.length > 0) {
      const tabBubbleMap = getBubbleMapForTab(targetTabId)
      const placeholderIds = new Set<string>()
      for (const pm of placeholderMessages) {
        if (pm.model) {
          tabBubbleMap.set(pm.model, pm.id)
        }
        placeholderIds.add(pm.id)
      }
      unopenedPlaceholderIdsByTabRef.current[targetTabId] = {
        all: new Set(placeholderIds),
        unopened: new Set(placeholderIds),
      }
      setActiveStreamingBubbleIds(placeholderIds)
    }
    replyIdByTabRef.current[activeTabId] = assistantMessage.id
    const resolvedClaudePathway =
      options?.claudePathwayOverride ?? queued?.claudePathwayOverride ?? effectiveClaudePathway
    const resolvedClaudeTier =
      options?.claudeTierOverride ?? queued?.claudeTierOverride ?? effectiveClaudeTier
    const outgoingPayload: Record<string, unknown> = {
      model: wsModel,
      messages: apiMessages,
      assistant_message_id: assistantMessage.id,
      tools: true,
      tab_id: activeTabId,
      replyToId: effectiveReplyingTo || undefined,
      thread_id: replyThreadId || undefined,
      // All pill: when sideBySideEnabled is on, fan out to Claude
      // AND Gemini in parallel on the backend. Disabled when replying
      // to a specific provider's message (→1579).
      side_by_side: effectiveSideBySide,
      // Active provider explicit model selection (if chosen)
      ...(activeModelId ? { model_id: activeModelId } : {}),
      // Claude tier selection (→1065): haiku / sonnet / opus (derived from selected Claude model)
      claude_tier: resolvedClaudeTier,
      // Claude pathway selection: auto / claude_plan / google_plan / api_key
      claude_pathway: resolvedClaudePathway,
      // Gemini pathway selection: auto / antigravity / gemini_cli / api_key
      gemini_pathway: geminiPathway,
      // Plan mode: when on, backend asks model to write a plan first.
      plan_mode: safeChatLsGet('plan_mode') === '1',
      ...(followUpOf ? { follow_up_of: followUpOf } : {}),
    }
    pendingOutgoingPayloadRef.current[activeTabId] = {
      assistantMessageId: assistantMessage.id,
      payload: outgoingPayload,
    }
    try {
      send(outgoingPayload)
    } catch {
      const failedMessageIds = new Set([userMessage.id, ...placeholderMessages.map((m) => m.id)])
      setMessagesForTab(targetTabId, (prev) =>
        retry ? previousMessagesSnapshot : prev.filter((m) => !failedMessageIds.has(m.id)),
      )
      clearBubbleTrackingForTab(targetTabId)
      delete pendingOutgoingPayloadRef.current[targetTabId]
      delete replyIdByTabRef.current[targetTabId]
      turnInFlightRef.current = false
      setTabStreaming(targetTabId, false)
      setTabQueued(targetTabId, false)
      setTabAwaitingServer(targetTabId, false)
      setActiveStreamingBubbleIds(new Set())
      setEtaMs(null)
      turnStartRef.current = null
      return false
    }
    return true
  }

  const allModeLabels = modelsForAll(chatModels).map((k) => describeModel(k)?.label ?? k)

  // Switch only this chat tab to the user's Google plan (Antigravity) and resend
  // the user message that hit the Claude limit, without changing global settings.
  const handleSwitchChatToGooglePlan = (
    failedMsg: Message,
    modelId: string,
    tier?: string,
  ) => {
    const currentTabId = activeTabId
    const resolvedTier = claudeTierFromModelId(modelId, tier)
    tabClaudePathwayOverrideRef.current = {
      ...tabClaudePathwayOverrideRef.current,
      [currentTabId]: 'google_plan',
    }
    setTabClaudePathwayOverride((prev) => ({ ...prev, [currentTabId]: 'google_plan' }))
    setTabClaudeModelOverride((prev) => ({ ...prev, [currentTabId]: modelId }))
    delete queuePausedByTabRef.current[currentTabId]
    setQueuePausedByTab((prev) => ({ ...prev, [currentTabId]: false }))

    const failedIdx = messages.findIndex((m) => m.id === failedMsg.id)
    let precedingUser: Message | undefined
    if (failedIdx > 0) {
      for (let i = failedIdx - 1; i >= 0; i -= 1) {
        if (messages[i].role === 'user') {
          precedingUser = messages[i]
          break
        }
      }
    }
    if (!precedingUser) return

    const text = precedingUser.content || ''
    sendMessage(text, {
      targetProvider: 'claude',
      targetModel: modelId,
      forceSingleModel: true,
      claudePathwayOverride: 'google_plan',
      claudeTierOverride: resolvedTier,
      queued: {
        text,
        images: getMessageImages(precedingUser),
        attachment: null,
        replyTo: precedingUser.replyTo,
        retry: { user: precedingUser, failed: failedMsg },
        claudePathwayOverride: 'google_plan',
        claudeTierOverride: resolvedTier,
      },
    })
  }

  const handleUndoMemoryNote = async () => {
    const savedText = activeMemoryNote
    const currentTabId = activeTabId
    setMemoryNoteByTab((prev) => {
      if (!(currentTabId in prev)) return prev
      const next = { ...prev }
      delete next[currentTabId]
      return next
    })
    if (!savedText) return
    try {
      await api.post('/memory/user/remove-bullet', { bullet_text: savedText })
    } catch {
      // Ignore undo network errors so dismissing stays responsive.
    }
  }

  const clearDecisionNoteForTab = (tabId: string) => {
    setDecisionNoteByTab((prev) => {
      if (!(tabId in prev)) return prev
      const next = { ...prev }
      delete next[tabId]
      return next
    })
  }

  const isDecisionConflictError = (err: unknown): boolean => {
    if (!err) return false
    const rec = err as { status?: number; message?: string }
    if (rec.status === 409) return true
    const msg = typeof rec.message === 'string' ? rec.message : String(err)
    return /409|conflict|changed|already exists/i.test(msg)
  }

  const handleUndoDecisionNote = async () => {
    const note = activeDecisionNote
    const currentTabId = activeTabId
    if (!note || note.busy || !note.key) return
    setDecisionNoteByTab((prev) =>
      prev[currentTabId] ? { ...prev, [currentTabId]: { ...prev[currentTabId], busy: true, error: null } } : prev,
    )
    try {
      await api.post('/decisions/undo', {
        key: note.key,
        expected_current_id: note.currentId,
        previous_entry: note.previousEntry ?? null,
        expected_repo_root: note.repoRoot,
      })
      clearDecisionNoteForTab(currentTabId)
    } catch (err) {
      const errorMsg = isDecisionConflictError(err)
        ? 'Could not undo: decision changed'
        : 'Could not undo decision'
      setDecisionNoteByTab((prev) =>
        prev[currentTabId]
          ? {
              ...prev,
              [currentTabId]: {
                ...prev[currentTabId],
                busy: false,
                error: errorMsg,
              },
            }
          : prev,
      )
    }
  }

  const handleReplaceDecisionNote = async () => {
    const note = activeDecisionNote
    const currentTabId = activeTabId
    const match = note?.matches?.[0]
    const candidate = note?.candidate
    if (!note || note.busy || !match || !candidate) return
    setDecisionNoteByTab((prev) =>
      prev[currentTabId] ? { ...prev, [currentTabId]: { ...prev[currentTabId], busy: true, error: null } } : prev,
    )
    try {
      const payload: Record<string, unknown> = {
        key: match.key,
        value: candidate.value,
        expected_current_id: match.id,
        expected_repo_root: note.repoRoot,
      }
      if (candidate.reason) {
        payload.reason = candidate.reason
      }
      const res = await api.post<{
        decision?: { id?: string; key?: string }
        previous_entry?: Record<string, unknown> | null
      }>('/decisions', payload)
      setDecisionNoteByTab((prev) => ({
        ...prev,
        [currentTabId]: {
          kind: 'saved',
          label: `Updated decision: ${match.key}`,
          key: match.key,
          currentId: res?.decision?.id,
          previousEntry: res?.previous_entry ?? null,
          repoRoot: note.repoRoot,
          error: null,
          busy: false,
        },
      }))
    } catch (err) {
      const errorMsg = isDecisionConflictError(err)
        ? 'Could not update: decision changed'
        : 'Could not update decision'
      setDecisionNoteByTab((prev) =>
        prev[currentTabId]
          ? {
              ...prev,
              [currentTabId]: {
                ...prev[currentTabId],
                busy: false,
                error: errorMsg,
              },
            }
          : prev,
      )
    }
  }

  const handleKeepBothDecisionNote = async () => {
    const note = activeDecisionNote
    const currentTabId = activeTabId
    const candidate = note?.candidate
    const trimmedKey = candidate?.key?.trim() || ''
    if (!note || note.busy || !candidate || !trimmedKey) return
    setDecisionNoteByTab((prev) =>
      prev[currentTabId] ? { ...prev, [currentTabId]: { ...prev[currentTabId], busy: true, error: null } } : prev,
    )
    try {
      const payload: Record<string, unknown> = {
        key: trimmedKey,
        value: candidate.value,
        visibility: 'private',
        expect_absent: true,
        expected_repo_root: note.repoRoot,
      }
      if (candidate.reason) {
        payload.reason = candidate.reason
      }
      const res = await api.post<{
        decision?: { id?: string; key?: string }
        previous_entry?: Record<string, unknown> | null
      }>('/decisions', payload)
      setDecisionNoteByTab((prev) => ({
        ...prev,
        [currentTabId]: {
          kind: 'saved',
          label: `Saved decision: ${trimmedKey}`,
          key: trimmedKey,
          currentId: res?.decision?.id,
          previousEntry: res?.previous_entry ?? null,
          repoRoot: note.repoRoot,
          error: null,
          busy: false,
        },
      }))
    } catch (err) {
      const errorMsg = isDecisionConflictError(err)
        ? 'Could not save: decision changed'
        : 'Could not save decision'
      setDecisionNoteByTab((prev) =>
        prev[currentTabId]
          ? {
              ...prev,
              [currentTabId]: {
                ...prev[currentTabId],
                busy: false,
                error: errorMsg,
              },
            }
          : prev,
      )
    }
  }

  const handleRetireAmbiguousDecisionNote = async () => {
    const note = activeDecisionNote
    const currentTabId = activeTabId
    const match = note?.matches?.[0]
    if (!note || note.busy || !match) return
    setDecisionNoteByTab((prev) =>
      prev[currentTabId] ? { ...prev, [currentTabId]: { ...prev[currentTabId], busy: true, error: null } } : prev,
    )
    try {
      const res = await api.post<{
        retired_id?: string
        previous_entry?: Record<string, unknown> | null
      }>('/decisions/retire', {
        key: match.key,
        expected_current_id: match.id,
        expected_repo_root: note.repoRoot,
      })
      setDecisionNoteByTab((prev) => ({
        ...prev,
        [currentTabId]: {
          kind: 'retired',
          label: `Retired decision: ${match.key}`,
          key: match.key,
          currentId: res?.retired_id,
          previousEntry: res?.previous_entry ?? null,
          repoRoot: note.repoRoot,
          error: null,
          busy: false,
        },
      }))
    } catch (err) {
      const errorMsg = isDecisionConflictError(err)
        ? 'Could not retire: decision changed'
        : 'Could not retire decision'
      setDecisionNoteByTab((prev) =>
        prev[currentTabId]
          ? {
              ...prev,
              [currentTabId]: {
                ...prev[currentTabId],
                busy: false,
                error: errorMsg,
              },
            }
          : prev,
      )
    }
  }

  // After the user decides on a risky tool call, tell the model in a normal
  // chat message so it retries the tool with the approval id (or stops). If a
  // turn is still running, sendMessage queues this until it finishes.
  const handleApprovalDecided = (decision: 'approve' | 'deny', request: ApprovalRequest) => {
    setResolvedApprovalIds((prev) => {
      if (prev.has(request.approvalId)) return prev
      const next = new Set(prev)
      next.add(request.approvalId)
      return next
    })
    // An approved action runs on the computer. Its result comes back through
    // onApprovalFinished, wherever Approve was tapped.
    if (decision === 'deny') {
      const { text, note } = deniedMessage(request.tool, TOOL_LABELS[request.tool] ?? request.tool)
      sendMessage(text, { note })
    }
  }

  // Carry on after an approved action finishes. The server hands each result
  // to one device only, so two open screens never both reply. Nothing is taken
  // until this chat is free to send it, so a dropped phone or a reload never
  // loses one.
  carryOnRef.current = async () => {
    const chatId = activeTabIdRef.current
    const busy = () =>
      turnInFlightRef.current || streamingByTabRef.current[chatId] || Boolean(turnQueuesRef.current[chatId]?.length)
    if (demoMode || carryingOnRef.current || busy()) return
    carryingOnRef.current = true
    try {
      const here = finishedHereRef.current
      finishedHereRef.current = []
      const ids = [...new Set([...here, ...(await listFollowUps(chatId))])]
      while (ids.length > 0) {
        if (busy() || activeTabIdRef.current !== chatId) {
          finishedHereRef.current.push(...ids.filter((id) => here.includes(id)))
          return
        }
        const id = ids.shift()!
        const done = await claimFollowUp(id, chatId)
        if (!done) continue
        setResolvedApprovalIds((prev) => new Set(prev).add(id))
        const { text, note } = followUpMessage(done)
        if (activeTabIdRef.current === chatId) {
          sendMessageRef.current(text, { note, followUpOf: id })
        } else {
          ;(turnQueuesRef.current[chatId] ??= []).push({ id: genId(), text, images: [], attachment: null, note, followUpOf: id })
        }
        return
      }
    } finally {
      carryingOnRef.current = false
      if (finishedHereRef.current.length > 0) void carryOnRef.current()
    }
  }

  // Keep ref pointing at the latest closure so the done-handler drain
  // can call sendMessage after state has settled from the done event.
  sendMessageRef.current = sendMessage

  // Intercept the "create tasks from this roadmap" chat command. The
  // user's message is appended as a normal user bubble, the backend
  // parses the latest roadmap and creates tasks, and the reply lands
  // as an assistant bubble with a link to the Tasks page.
  const handleRoadmapToTasks = (text: string) => {
    const userMessage: Message = {
      id: genId(),
      role: 'user',
      content: text,
    }
    const placeholder: Message = {
      id: genId(),
      role: 'assistant',
      content: '',
      model: 'myos',
    }
    setMessages((prev) => [...prev, userMessage, placeholder])
    setReplyingTo(null)

    api
      .post<RoadmapToTasksResponse>('/chat/roadmap/create-tasks', {})
      .then((resp) => {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === placeholder.id
              ? { ...m, content: resp?.reply || 'Done.' }
              : m,
          ),
        )
      })
      .catch((err) => {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === placeholder.id
              ? {
                  ...m,
                  content:
                    'I could not create tasks from the roadmap: ' +
                    (err?.message || 'unknown error'),
                  isError: true,
                }
              : m,
          ),
        )
      })
  }

  const handlePeerChatTurnsPick = (turns: number) => {
    if (!peerChatPending) return
    const { pendingId } = peerChatPending
    setPeerChatPending(null)
    safeChatLsSet('peer_chat_last_turns', String(turns))
    api.post('/chat/peer/start', { pending_id: pendingId, turns }).catch(() => {
      // If the session expired, surface a short error bubble.
      setMessages(prev => [
        ...prev,
        { id: genId(), role: 'assistant', content: 'The chat session expired. Please try again.' },
      ])
    })
  }

  const handlePreSelectTurns = (turns: number) => {
    preSelectedTurnsRef.current = turns
    safeChatLsSet('peer_chat_last_turns', String(turns))
    if (pendingPeerChatText) {
      sendMessage(pendingPeerChatText)
      setPendingPeerChatText(null)
    }
  }

  // Re-send the last user turn after a WebSocket-level error.
  //
  // After a mid-turn socket drop the last bubble carries isError=true
  // and shows a "Retry" button. The retry flow drops the failed
  // assistant bubble and the user bubble that preceded it, then calls
  // sendMessage with that user text. sendMessage creates a fresh
  // assistant placeholder and opens a new stream, so the user never has
  // to re-type their question.
  const retryLastTurn = () => {
    const lastMsg = messages[messages.length - 1]
    if (!lastMsg || lastMsg.role !== 'assistant' || !lastMsg.isError) return
    const userMsg = messages[messages.length - 2]
    if (!userMsg || userMsg.role !== 'user') return
    const text = userMsg.content || ''
    sendMessage(text, { queued: {
      text, images: getMessageImages(userMsg), attachment: null,
      replyTo: userMsg.replyTo, retry: { user: userMsg, failed: lastMsg },
    } })
  }

  const sendGif = (
    gifUrl: string,
    options?: {
      skipConsentCheck?: boolean
      targetProvider?: string
      targetModel?: string | null
      effectiveSideBySide?: boolean
    },
  ) => {
    picksRef.current += 1
    usedHereRef.current.add(activeTabId)
    const resolvedGifProvider = options?.targetProvider ?? defaultChatModel
    const resolvedGifSideBySide =
      options?.effectiveSideBySide !== undefined ? options.effectiveSideBySide : sideBySideEnabled
    const gifProvider = resolvedGifProvider.toLowerCase()
    const gifModelId = !resolvedGifSideBySide && isPickerProvider(gifProvider)
      ? (options?.targetModel !== undefined
          ? (options.targetModel || undefined)
          : (getSelectedModelForProvider(gifProvider) || undefined))
      : undefined
    if (isNativeIos() && !options?.skipConsentCheck) {
      const targetProviders = resolveAiConsentProviders({
        text: '',
        replyTargetModel: null,
        defaultModel: resolvedGifProvider,
        effectiveSideBySide: resolvedGifSideBySide,
        allModelKeys: modelsForAll(chatModels),
      })
      const unconsented = targetProviders.filter((p) => {
        if (isDemoMode()) {
          return !demoConsentedProvidersRef.current.has(p.companyKey)
        }
        return safeChatLsGet(`${AI_CONSENT_LS_PREFIX}${p.companyKey}`) !== '1'
      })
      if (unconsented.length > 0) {
        setShowGiphy(false)
        setPendingAiConsent({
          kind: 'gif',
          gifUrl,
          providers: unconsented,
          targetProvider: resolvedGifProvider,
          targetModel: gifModelId ?? null,
          effectiveSideBySide: resolvedGifSideBySide,
        })
        return
      }
    }

    const gifNowIso = new Date().toISOString()
    const userMessage: Message = {
      id: genId(),
      role: 'user',
      content: '',
      gifUrl,
      replyTo: replyingTo || undefined,
      timestamp: gifNowIso,
    }
    const gifModelLabel = resolveModelDisplayLabel(gifProvider, gifModelId) ?? undefined
    const assistantMessage: Message = {
      id: genId(),
      role: 'assistant',
      content: '',
      model: gifProvider,
      ...(gifModelId ? { model_id: gifModelId } : {}),
      ...(gifModelLabel ? { model_label: gifModelLabel } : {}),
      timestamp: gifNowIso,
    }
    const updatedMessages = [...messages, userMessage]
    const targetTabId = activeTabId
    const anotherTabStreaming = Object.entries(streamingByTabRef.current).some(
      ([id, s]) => id !== targetTabId && s,
    )
    setMessages([...updatedMessages, assistantMessage])
    if (anotherTabStreaming) {
      setTabQueued(targetTabId, true)
      setTabStreaming(targetTabId, false)
    } else {
      setTabQueued(targetTabId, false)
      setTabStreaming(targetTabId, true)
    }
    setTabAwaitingServer(targetTabId, true)
    setTabModel(targetTabId, gifProvider)
    setShowGiphy(false)
    setReplyingTo(null)
    receivedAnyServerEventByTabRef.current[targetTabId] = false
    turnStartRef.current = Date.now()
    setEtaMs(computeEta())
    // →1733: reset live status for new turn
    setLiveElapsedSec(0)
    setLiveStreamedChars(0)

    const omitUnverifiedCache = !historyHydrated
    const apiSourceMessages = omitUnverifiedCache
      ? updatedMessages.filter(m => Boolean(m.id) && !cacheHydratedMessageIdsRef.current.has(m.id))
      : updatedMessages
    // Send messages with GIF URLs so the AI can see them
    const apiMessages = apiSourceMessages.map(m => ({
      id: m.id,
      role: m.role,
      content: m.gifUrl ? `[gif:${m.gifUrl}]` : (m.content || ''),
    }))

    sentInSessionTabIdsRef.current.add(activeTabId)
    clearBubbleTrackingForTab(activeTabId)
    replyIdByTabRef.current[activeTabId] = assistantMessage.id
    const outgoingGifPayload: Record<string, unknown> = {
      model: `@${gifProvider}`,
      messages: apiMessages,
      assistant_message_id: assistantMessage.id,
      tools: true,
      tab_id: activeTabId,
      // All pill: when sideBySideEnabled is on, fan out to Claude
      // AND Gemini in parallel on the backend.
      side_by_side: resolvedGifSideBySide,
      ...(gifModelId ? { model_id: gifModelId } : {}),
      claude_tier: effectiveClaudeTier,
      claude_pathway: effectiveClaudePathway,
      gemini_pathway: geminiPathway,
    }
    pendingOutgoingPayloadRef.current[activeTabId] = {
      assistantMessageId: assistantMessage.id,
      payload: outgoingGifPayload,
    }
    send(outgoingGifPayload)
  }

  // --------------- Slash command surface (→1394) ---------------

  /**
   * Detect a slash trigger in the input and update slashQuery.
   * Fires on every onChange. Slash opens the popover when it is:
   * - the first character, or
   * - immediately after whitespace (Slack-style)
   * Mid-word slashes (e.g. "foo/bar") do NOT open it.
   */
  const setInputForActiveTab = (value: string) => {
    inputValueRef.current = value
    setInput(value)
    syncTabDraft(activeTabIdRef.current, value, pendingImagesRef.current, pendingAttachmentRef.current)
  }

  const handleInputChange = (value: string) => {
    setInputForActiveTab(value)
    const m = value.match(/(^|\s)(\/(\w*))$/)
    if (m) {
      // m[3] is the query after the slash (may be empty string)
      setSlashQuery(m[3] ?? '')
      setSlashActiveIndex(0)
    } else {
      setSlashQuery(null)
    }
  }

  /** Close the popover and run the selected command. */
  const handleSlashSelect = (idx: number) => {
    const cmd = visibleSlashCommands[idx]
    if (!cmd) return
    // Strip the slash+query from the input before running.
    setInputForActiveTab(input.replace(/(^|\s)\/\w*$/, ''))
    setSlashQuery(null)
    cmd.trigger()
  }

  // --------------- end slash command surface ---------------

  const handleAiConsentContinue = () => {
    if (!pendingAiConsent) return
    const pending = pendingAiConsent
    for (const provider of pending.providers) {
      if (isDemoMode()) {
        demoConsentedProvidersRef.current.add(provider.companyKey)
      } else {
        safeChatLsSet(`${AI_CONSENT_LS_PREFIX}${provider.companyKey}`, '1')
      }
    }
    const consentGranted = pending.providers.every((provider) =>
      isDemoMode()
        ? demoConsentedProvidersRef.current.has(provider.companyKey)
        : safeChatLsGet(`${AI_CONSENT_LS_PREFIX}${provider.companyKey}`) === '1',
    )
    if (!consentGranted) return
    setPendingAiConsent(null)
    if (pending.kind === 'gif') {
      sendGif(pending.gifUrl, {
        targetProvider: pending.targetProvider,
        targetModel: pending.targetModel,
        effectiveSideBySide: pending.effectiveSideBySide,
      })
      return
    }
    const sent = sendMessage(pending.text, {
      ...pending.options,
      fromQueue: pending.fromQueue,
      targetProvider: pending.targetProvider,
      targetModel: pending.targetModel,
      effectiveSideBySide: pending.effectiveSideBySide,
    })
    if (sent && pending.options?.queued?.id) {
      const queue = turnQueuesRef.current[activeTabId] ?? []
      const idx = queue.findIndex((item) => item.id === pending.options?.queued?.id)
      if (idx !== -1) {
        queue.splice(idx, 1)
        setQueuedMessages([...queue])
      }
    }
    if (sent && pending.fromComposer) {
      setInputForActiveTab('')
    }
  }

  const handleAiConsentCancel = () => {
    // Only restore to the composer when the message was not already retained in the queue.
    const pending = pendingAiConsent?.kind === 'message' ? pendingAiConsent : undefined
    const waiting = pending?.options?.queued
    const stillInQueue = Boolean(
      pending?.fromQueue ||
      (waiting?.id && (turnQueuesRef.current[activeTabId] ?? []).some((item) => item.id === waiting.id)),
    )
    if (waiting && !stillInQueue && !waiting.note && !input.trim()) {
      inputValueRef.current = waiting.text
      pendingImagesRef.current = waiting.images
      pendingAttachmentRef.current = waiting.attachment
      setInput(waiting.text)
      setPendingImages(waiting.images)
      setPendingAttachment(waiting.attachment)
      syncTabDraft(activeTabIdRef.current, waiting.text, waiting.images, waiting.attachment)
    }
    setPendingAiConsent(null)
  }

  const handleSend = () => {
    if (!input.trim() && pendingImages.length === 0 && !pendingAttachment) return
    if (input.trim()) {
      setCommandHistory(prev => [...prev, input.trim()])
      setHistoryIndex(-1)
    }
    if (isPeerChatIntent(input)) {
      const savedTurns = safeChatLsGet('peer_chat_last_turns')
      if (savedTurns) {
        preSelectedTurnsRef.current = parseInt(savedTurns, 10)
        const sent = sendMessage(input.trim(), { fromComposer: true })
        if (sent) setInputForActiveTab('')
        return
      }
      setPendingPeerChatText(input.trim())
      setInputForActiveTab('')
      return
    }
    const sent = sendMessage(input, { fromComposer: true })
    if (sent) {
      setInputForActiveTab('')
    }
  }

  const handleStopTab = (tabId: string) => {
    clearRejoinTimer(tabId)
    clearBubbleTrackingForTab(tabId)
    delete pendingOutgoingPayloadRef.current[tabId]
    delete awaitingStopForSendNowRef.current[tabId]
    if (isDemoMode()) {
      demoTurnCancelRef.current?.()
      demoTurnCancelRef.current = null
    } else {
      // Scope the stop to this tab so the server only cancels this tab's turn,
      // and remember that one cancelled-done ack is still on its way.
      const replyId = replyIdByTabRef.current[tabId]
      if (replyId) stoppedRepliesRef.current.add(replyId)
      delete replyIdByTabRef.current[tabId]
      send({ type: 'cancel', tab_id: tabId, ...(replyId ? { assistant_message_id: replyId } : {}) })
      pendingCancelAcksRef.current.set(
        tabId,
        (pendingCancelAcksRef.current.get(tabId) ?? 0) + 1,
      )
    }
    setTabStreaming(tabId, false)
    setTabQueued(tabId, false)
    setTabAwaitingServer(tabId, false)
    setTabProgress(tabId, null)
    setTabModel(tabId, null)
    setTabBackend(tabId, null)
    if (tabId === activeTabIdRef.current) {
      setMultiAiStatus(null)
      setEtaMs(null)
      setActiveStreamingBubbleIds(new Set())
      turnInFlightRef.current = false
      clearAllDoneGraceTimers()
    }
  }

  const handleStopStreaming = () => {
    handleStopTab(activeTabId)
  }

  /** Edit pulls the waiting message out of the queue and back into the main box,
   * merged with anything already typed there, so it can be changed and sent again. */
  const handleStartEditQueued = (entryId: string) => {
    const tabId = activeTabIdRef.current
    const queue = turnQueuesRef.current[tabId] ?? []
    const entryIdx = queue.findIndex((item, idx) => (item.id ?? `queued-${idx}`) === entryId)
    if (entryIdx === -1) return
    const entry = queue[entryIdx]
    const next = queue.filter((_, idx) => idx !== entryIdx)
    turnQueuesRef.current[tabId] = next
    setQueuedMessages([...next])
    if (next.length === 0) {
      delete awaitingStopForSendNowRef.current[tabId]
      if (queuePausedByTabRef.current[tabId]) {
        delete queuePausedByTabRef.current[tabId]
        setQueuePausedByTab((prev) => (prev[tabId] ? { ...prev, [tabId]: false } : prev))
      }
    }
    if (pendingAiConsent?.kind === 'message' && pendingAiConsent.options?.queued?.id === entry.id) {
      setPendingAiConsent(null)
    }
    const currentText = inputValueRef.current
    const mergedText = entry.text.trim()
      ? (currentText.trim() ? `${entry.text}\n\n${currentText}` : entry.text)
      : currentText
    const mergedImages =
      entry.images.length > 0
        ? [...entry.images, ...pendingImagesRef.current].slice(0, MAX_PENDING_IMAGES)
        : pendingImagesRef.current
    const mergedAttachment = pendingAttachmentRef.current ?? entry.attachment ?? null
    inputValueRef.current = mergedText
    pendingImagesRef.current = mergedImages
    pendingAttachmentRef.current = mergedAttachment
    setInput(mergedText)
    setPendingImages(mergedImages)
    setPendingAttachment(mergedAttachment)
    syncTabDraft(tabId, mergedText, mergedImages, mergedAttachment)
    if (entry.replyTo) setReplyingTo((prev) => prev ?? entry.replyTo ?? null)
    requestAnimationFrame(() => inputRef.current?.focus())
  }

  const handleMoveQueued = (entryId: string, delta: -1 | 1) => {
    const queue = turnQueuesRef.current[activeTabId] ?? []
    const idx = queue.findIndex((item, i) => (item.id ?? `queued-${i}`) === entryId)
    const targetIdx = idx + delta
    if (idx === -1 || targetIdx < 0 || targetIdx >= queue.length) return
    const [moved] = queue.splice(idx, 1)
    queue.splice(targetIdx, 0, moved)
    setQueuedMessages([...queue])
  }

  const handleRemoveQueued = (entryId: string) => {
    const tabId = activeTabIdRef.current
    const queue = turnQueuesRef.current[tabId] ?? []
    const next = queue.filter((item, i) => (item.id ?? `queued-${i}`) !== entryId)
    turnQueuesRef.current[tabId] = next
    setQueuedMessages([...next])
    if (next.length === 0) {
      delete awaitingStopForSendNowRef.current[tabId]
    }
  }

  const handleSendQueuedNow = (entryId: string) => {
    if (queuePausedByTabRef.current[activeTabId] || queuePausedByTab[activeTabId]) return
    const queue = turnQueuesRef.current[activeTabId] ?? []
    const idx = queue.findIndex((item, i) => (item.id ?? `queued-${i}`) === entryId)
    if (idx === -1) return
    if (idx > 0) {
      const [promoted] = queue.splice(idx, 1)
      queue.unshift(promoted)
      setQueuedMessages([...queue])
    }
    if (!isStreaming && !placeholderAwaitingServer) {
      const next = queue[0]
      if (next !== undefined) {
        let accepted = false
        try {
          accepted = sendMessageRef.current(next.text, {
            queued: next,
            fromQueue: true,
            targetProvider: next.targetProvider,
            targetModel: next.targetModel,
            effectiveSideBySide: next.effectiveSideBySide,
          })
        } catch {
          accepted = false
        }
        if (accepted) {
          const currentIdx = queue.indexOf(next)
          if (currentIdx !== -1) queue.splice(currentIdx, 1)
          setQueuedMessages([...queue])
        } else {
          turnInFlightRef.current = false
        }
      }
      return
    }
    if (awaitingStopForSendNowRef.current[activeTabId]) return
    if (!isConnected) return
    awaitingStopForSendNowRef.current[activeTabId] = true
    const replyId = replyIdByTabRef.current[activeTabId]
    try {
      send({ type: 'cancel', tab_id: activeTabId, ...(replyId ? { assistant_message_id: replyId } : {}) })
    } catch {
      delete awaitingStopForSendNowRef.current[activeTabId]
    }
  }

  // →1593: Ask the active running agent what it's currently doing.
  // Fetches the last ~20 lines of the agent's transcript and surfaces
  // them as a system bubble in the chat so you never have to leave the conversation.
  const handleStatusCheck = async () => {
    const activeAgent = runningAgentsList[0]
    if (!activeAgent) return
    const agentName = activeAgent.name
    const pendingId = genId()
    const pendingBubble = { id: pendingId, role: 'assistant' as const, content: `Checking in with ${agentName}...`, model: 'myos' }
    setMessages(prev => [...prev, pendingBubble])
    try {
      const data = await api.get<{ lines: string[]; name: string; transcript_path: string; lines_returned: number }>(`/agents/${agentName}/transcript-tail`)
      if (data.lines.length === 0) {
        setMessages(prev => prev.map(m =>
          m.id === pendingId
            ? { ...m, content: `No activity found for ${agentName} yet.` }
            : m
        ))
      } else {
        const tail = data.lines.join('\n')
        setMessages(prev => prev.map(m =>
          m.id === pendingId
            ? { ...m, content: `Status from agent ${agentName}:\n\`\`\`\n${tail}\n\`\`\`` }
            : m
        ))
      }
    } catch (err: unknown) {
      const status = (err as { status?: number })?.status
      setMessages(prev => prev.map(m =>
        m.id === pendingId
          ? status === 404
            ? { ...m, content: `No activity found for ${agentName} yet.` }
            : { ...m, content: `Could not reach ${agentName} right now.`, isError: true }
          : m
      ))
    }
  }

  const handleInputKeyDown = (e: React.KeyboardEvent) => {
    if (tackKeyHandlerRef.current?.(e)) return

    // Slash popover key handling: intercept before tack and send.
    if (slashQuery !== null && visibleSlashCommands.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setSlashActiveIndex(i => (i + 1) % visibleSlashCommands.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setSlashActiveIndex(i => (i - 1 + visibleSlashCommands.length) % visibleSlashCommands.length)
        return
      }
      if (e.key === 'Enter') {
        e.preventDefault()
        handleSlashSelect(slashActiveIndex)
        return
      }
      if (e.key === 'Escape') {
        setSlashQuery(null)
        return
      }
    } else if (slashQuery !== null && e.key === 'Escape') {
      setSlashQuery(null)
      return
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
      return
    }

    if (e.key === 'Escape') {
      const now = Date.now()
      if (now - lastEscRef.current < 500) {
        inputValueRef.current = ''
        pendingImagesRef.current = []
        setInput('')
        setPendingImages([])
        syncTabDraft(activeTabIdRef.current, '', [], pendingAttachmentRef.current)
        setReplyingTo(null)
        lastEscRef.current = 0
      } else {
        lastEscRef.current = now
      }
      return
    }

    if (e.key === 'ArrowUp' && !input) {
      const now = Date.now()
      if (now - lastUpRef.current < 500) {
        if (commandHistory.length > 0) {
          const idx = historyIndex === -1 ? commandHistory.length - 1 : Math.max(0, historyIndex - 1)
          setHistoryIndex(idx)
          setInput(commandHistory[idx])
        }
        lastUpRef.current = 0
      } else {
        lastUpRef.current = now
      }
      return
    }

    if (e.key === 'ArrowDown' && historyIndex >= 0) {
      if (historyIndex < commandHistory.length - 1) {
        const idx = historyIndex + 1
        setHistoryIndex(idx)
        setInput(commandHistory[idx])
      } else {
        setHistoryIndex(-1)
        setInput('')
      }
      return
    }
  }

  const handleNewConversation = () => {
    picksRef.current += 1
    setSelectedExternalChatKey(null)
    setContinueConfirmEvict(null)
    setContinueMenuOpen(false)
    const prevTabId = activeTabId
    syncTabDraft(prevTabId, inputValueRef.current, pendingImagesRef.current, pendingAttachmentRef.current)
    const newTab: ChatTab = { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
    usedHereRef.current.add(newTab.id)
    setTabs(prev => [...prev, newTab])
    activeTabIdRef.current = newTab.id
    setActiveTabId(newTab.id)
    inputValueRef.current = ''
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput('')
    setMultiAiStatus(null)
    setActiveTemplate(null)
    setPeerChatPending(null)
    setActiveStreamingBubbleIds(new Set())
    setReplyingTo(null)
    setShowGiphy(false)
    clearAllDoneGraceTimers()
    setPendingImages([])
    setPendingAttachment(null)
  }

  const handleClearHistory = async () => {
    const ok = await confirm({
      title: 'Clear all chat history?',
      message: 'This cannot be undone.',
      confirmLabel: 'Clear history',
      danger: true,
    })
    if (!ok) return
    setClearHistoryError(null)
    if (isDemoMode()) {
      demoTurnCancelRef.current?.()
      demoTurnCancelRef.current = null
    } else {
      try {
        await api.delete('/chat/history')
      } catch {
        setClearHistoryError('Could not clear chat history. Check your connection and try again.')
        return
      }
      for (const tabId of Object.keys(streamingByTabRef.current)) {
        if (!streamingByTabRef.current[tabId]) continue
        const replyId = replyIdByTabRef.current[tabId]
        send({ type: 'cancel', tab_id: tabId, ...(replyId ? { assistant_message_id: replyId } : {}) })
      }
    }
    const freshTab: ChatTab = { id: genId(), name: 'New Chat', messages: [], updatedAt: new Date().toISOString() }
    setPlans({})
    setTabs([freshTab])
    setActiveTabId(freshTab.id)
    forgetReplies()
    setHistoryTrimNoticeByTab({})
    setStreamingByTab({})
    setQueuedByTab({})
    setAwaitingServerByTab({})
    setProgressByTab({})
    setModelByTab({})
    setBackendByTab({})
    setDraftByTab({})
    attachmentDraftByTabRef.current = {}
    clearAllComposerDrafts()
    receivedAnyServerEventByTabRef.current = {}
    inputValueRef.current = ''
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput('')
    setPendingImages([])
    setPendingAttachment(null)
    setReplyingTo(null)
    setShowGiphy(false)
    clearAllDoneGraceTimers()
    clearAllChatCacheKeys()
  }

  const handleCloseTab = (tabId: string) => {
    const currentTabs = tabsRef.current
    if (currentTabs.length <= 1) return
    closedTabIdsRef.current[tabId] = new Date().toISOString()
    api.delete(`/chat/history/tabs/${encodeURIComponent(tabId)}`).catch(() => {
      /* the next save repeats it */
    })
    const closedIndex = currentTabs.findIndex(t => t.id === tabId)
    const remaining = currentTabs.filter(t => t.id !== tabId)
    const nextActiveId =
      activeTabId === tabId && remaining.length > 0
        ? remaining[Math.min(Math.max(closedIndex, 0), remaining.length - 1)].id
        : activeTabId
    setTabs(prev => prev.filter(t => t.id !== tabId))
    setHistoryTrimNoticeByTab(prev => {
      if (!(tabId in prev)) return prev
      const next = { ...prev }
      delete next[tabId]
      return next
    })
    clearRejoinTimer(tabId)
    clearBubbleTrackingForTab(tabId)
    setPlanToAnswer(prev => {
      if (!(tabId in prev)) return prev
      const next = { ...prev }
      delete next[tabId]
      return next
    })
    setTabStreaming(tabId, false)
    setTabQueued(tabId, false)
    setTabAwaitingServer(tabId, false)
    setTabProgress(tabId, null)
    setTabModel(tabId, null)
    setTabBackend(tabId, null)
    clearTabDraft(tabId)
    delete receivedAnyServerEventByTabRef.current[tabId]
    if (tabId === activeTabId || nextActiveId !== activeTabId) {
      activeTabIdRef.current = nextActiveId
      setActiveTabId(nextActiveId)
      loadTabDraftIntoComposer(nextActiveId)
      setReplyingTo(null)
      setShowGiphy(false)
      clearAllDoneGraceTimers()
    }
  }

  const handleDeleteActiveChat = async () => {
    if (selectedExternalChat) return
    const currentTab = tabs.find(t => t.id === activeTabId) ?? tabs[0]
    if (!currentTab) return
    const hasContent = currentTab.messages.length > 0 || input.trim().length > 0
    if (tabs.length <= 1 && !hasContent) return
    if (hasContent) {
      const ok = await confirm({
        title: 'Delete this chat?',
        message: 'This removes this conversation from yourOS.',
        confirmLabel: 'Delete chat',
        danger: true,
      })
      if (!ok) return
    }
    const targetId = currentTab.id
    if (!isDemoMode() && streamingByTabRef.current[targetId]) {
      const replyId = replyIdByTabRef.current[targetId]
      send({
        type: 'cancel',
        tab_id: targetId,
        ...(replyId ? { assistant_message_id: replyId } : {}),
      })
    }
    if (tabs.length > 1) {
      handleCloseTab(targetId)
      return
    }
    closedTabIdsRef.current[targetId] = new Date().toISOString()
    if (!isDemoMode()) {
      api.delete(`/chat/history/tabs/${encodeURIComponent(targetId)}`).catch(() => {
        /* the next save repeats it */
      })
    }
    clearRejoinTimer(targetId)
    clearBubbleTrackingForTab(targetId)
    setPlans(prev => {
      if (!(targetId in prev)) return prev
      const next = { ...prev }
      delete next[targetId]
      return next
    })
    setHistoryTrimNoticeByTab(prev => {
      if (!(targetId in prev)) return prev
      const next = { ...prev }
      delete next[targetId]
      return next
    })
    setPlanToAnswer(prev => {
      if (!(targetId in prev)) return prev
      const next = { ...prev }
      delete next[targetId]
      return next
    })
    setTabStreaming(targetId, false)
    setTabQueued(targetId, false)
    setTabAwaitingServer(targetId, false)
    setTabProgress(targetId, null)
    setTabModel(targetId, null)
    setTabBackend(targetId, null)
    setDraftByTab({})
    attachmentDraftByTabRef.current = {}
    clearAllComposerDrafts()
    delete receivedAnyServerEventByTabRef.current[targetId]
    const freshTab: ChatTab = {
      id: genId(),
      name: 'New Chat',
      messages: [],
      updatedAt: new Date().toISOString(),
    }
    setTabs([freshTab])
    activeTabIdRef.current = freshTab.id
    setActiveTabId(freshTab.id)
    inputValueRef.current = ''
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput('')
    setPendingImages([])
    setPendingAttachment(null)
    setReplyingTo(null)
    setShowGiphy(false)
    clearAllDoneGraceTimers()
  }

  const handleSwitchTab = (tabId: string) => {
    picksRef.current += 1
    setSelectedExternalChatKey(null)
    setContinueConfirmEvict(null)
    setContinueMenuOpen(false)
    if (tabId === activeTabId) return
    const prevTabId = activeTabId
    syncTabDraft(prevTabId, inputValueRef.current, pendingImagesRef.current, pendingAttachmentRef.current)
    activeTabIdRef.current = tabId
    setActiveTabId(tabId)
    setMultiAiStatus(null)
    setActiveTemplate(null)
    setPeerChatPending(null)
    const nextMap = bubbleIdByModelByTabRef.current[tabId]
    setActiveStreamingBubbleIds(nextMap ? new Set(nextMap.values()) : new Set())
    setReplyingTo(null)
    setShowGiphy(false)
    clearAllDoneGraceTimers()
    loadTabDraftIntoComposer(tabId)
  }

  const handleRenameTab = (tabId: string, newName: string) => {
    const trimmed = newName.trim()
    if (!trimmed) return
    usedHereRef.current.add(tabId)
    if (!renamedHereRef.current.has(tabId)) {
      const currentName = tabsRef.current.find(t => t.id === tabId)?.name ?? ''
      renamedHereRef.current.set(tabId, currentName)
    }
    setTabs(prev =>
      prev.map(tab =>
        tab.id === tabId
          ? { ...tab, name: trimmed, updatedAt: new Date().toISOString() }
          : tab,
      ),
    )
  }

  /** Copy the current yourOS chat into a new chat so you can try a different direction. */
  const handleBranchTab = (tabId: string) => {
    const source = tabsRef.current.find(t => t.id === tabId)
    if (!source) return
    syncTabDraft(activeTabId, inputValueRef.current, pendingImagesRef.current, pendingAttachmentRef.current)
    const nowIso = new Date().toISOString()
    const sourceName = formatDisplayTitle(source.name)
    const branch: ChatTab = {
      id: genId(),
      name: `${sourceName} (branch)`,
      messages: source.messages.map(msg => ({ ...msg, id: genId() })),
      updatedAt: nowIso,
      continued_from: { app: displayOsName, id: source.id, title: sourceName },
    }
    usedHereRef.current.add(branch.id)
    picksRef.current += 1
    setTabs(prev => [...prev, branch])
    activeTabIdRef.current = branch.id
    setActiveTabId(branch.id)
    inputValueRef.current = ''
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput('')
    setPendingImages([])
    setPendingAttachment(null)
    const branchModel = modelByTab[source.id]
    if (branchModel) setTabModel(branch.id, branchModel)
  }

  const handleArchiveTab = (tabId: string, archived: boolean) => {
    usedHereRef.current.add(tabId)
    if (!archivedHereRef.current.has(tabId)) {
      const currentArchived = Boolean(tabsRef.current.find(t => t.id === tabId)?.archived)
      archivedHereRef.current.set(tabId, currentArchived)
    }
    if (archived && activeTabId === tabId) {
      const remainingUnarchived = tabs.filter(t => t.id !== tabId && !t.archived)
      if (remainingUnarchived.length > 0) {
        handleSwitchTab(remainingUnarchived[0].id)
      } else {
        const prevTabId = activeTabId
        syncTabDraft(prevTabId, inputValueRef.current, pendingImagesRef.current, pendingAttachmentRef.current)
        const newTab: ChatTab = {
          id: genId(),
          name: 'New Chat',
          messages: [],
          updatedAt: new Date().toISOString(),
        }
        usedHereRef.current.add(newTab.id)
        picksRef.current += 1
        setTabs(prev => [
          ...prev.map(t =>
            t.id === tabId ? { ...t, archived: true, updatedAt: new Date().toISOString() } : t,
          ),
          newTab,
        ])
        activeTabIdRef.current = newTab.id
        inputValueRef.current = ''
        pendingImagesRef.current = []
        pendingAttachmentRef.current = null
        setInput('')
        setActiveTabId(newTab.id)
        setReplyingTo(null)
        setShowGiphy(false)
        setPendingImages([])
        setPendingAttachment(null)
        return
      }
    }
    setTabs(prev =>
      prev.map(t =>
        t.id === tabId ? { ...t, archived, updatedAt: new Date().toISOString() } : t,
      ),
    )
  }

  const handleReply = (messageId: string) => {
    setReplyingTo(messageId)
    setShowGiphy(false)
  }

  const toggleReaction = (messageId: string, emoji: string) => {
    setMessages(prev => prev.map(m => {
      if (m.id !== messageId) return m
      const reactions = { ...(m.reactions ?? {}) }
      if (reactions[emoji]) {
        reactions[emoji] -= 1
        if (reactions[emoji] <= 0) delete reactions[emoji]
      } else {
        reactions[emoji] = 1
      }
      return { ...m, reactions: Object.keys(reactions).length > 0 ? reactions : undefined }
    }))
  }

  const scrollToMessage = (messageId: string) => {
    const el = document.getElementById(`msg-${messageId}`)
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' })
      el.classList.add('ring-2', 'ring-blue-500/50')
      setTimeout(() => el.classList.remove('ring-2', 'ring-blue-500/50'), 1500)
    }
  }

  const renderText = (text: string) => renderTextWithMarkdown(text, MODEL_COLORS)

  // Build the live multi-AI status pill copy. Capitalizes the model
  // name and reads round counts from the latest status payload (with
  // the round and total carried forward from the starting event so
  // every thinking pill can show "round X of Y"). Returns null when
  // there is nothing to show, which hides the pill entirely.
  const formatMultiAiPill = (): string | null => {
    if (!multiAiStatus) return null
    const cap = (s?: string) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '')
    if (multiAiStatus.phase === 'starting') {
      const names = (multiAiStatus.models ?? []).map(cap)
      const joined = names.length === 2
        ? `${names[0]} and ${names[1]}`
        : names.join(', ')
      const rounds = multiAiStatus.rounds ?? 0
      const roundWord = rounds === 1 ? 'round' : 'rounds'
      return `Starting conversation between ${joined} (${rounds} ${roundWord})`
    }
    if (multiAiStatus.phase === 'thinking') {
      const name = cap(multiAiStatus.model)
      const round = multiAiStatus.round ?? 1
      const total = multiAiStatus.rounds ?? round
      return `${name} is thinking (round ${round} of ${total})`
    }
    if (multiAiStatus.phase === 'speaking') {
      const name = cap(multiAiStatus.model)
      const round = multiAiStatus.round ?? 1
      const total = multiAiStatus.rounds ?? round
      return `${name} is speaking (round ${round} of ${total})`
    }
    return null
  }
  const multiAiPillText = formatMultiAiPill()

  const workingTab = tabs.find(t => Boolean(streamingByTab[t.id]) && !queuedByTab[t.id]) ?? null
  const workingSessionDisplayName = workingTab
    ? formatDisplayTitle(workingTab.name)
    : null

  handleSwitchTabRef.current = handleSwitchTab

  const sessionItems: ChatSessionItem[] = tabs.map(tab => {
    const tabQueued = Boolean(queuedByTab[tab.id])
    const tabWorking = Boolean(streamingByTab[tab.id]) && !tabQueued
    const tabNeedsApproval = !tabQueued && tabHasUnresolvedApproval(tab, resolvedApprovalIds)
    const lastModelMsg = [...tab.messages]
      .reverse()
      .find(m => m.role === 'assistant' && isChatModel(m.model))
    const provider = modelByTab[tab.id] ?? lastModelMsg?.model ?? null
    return {
      id: tab.id,
      name: formatDisplayTitle(tab.name),
      archived: Boolean(tab.archived),
      messageCount: tab.messages.length,
      lastUpdatedAt: tab.updatedAt,
      provider,
      status: tabQueued
        ? 'waiting'
        : tabNeedsApproval
          ? 'needs_approval'
          : tabWorking
            ? 'working'
            : 'idle',
      waitingForName: tabQueued ? (workingTab ? formatDisplayTitle(workingTab.name) : null) : null,
    }
  })

  const handleContinueExternalChat = (chosenProvider?: Provider, confirmedEvict = false) => {
    if (!selectedExternalChat || !continueDraft || continueWait) return
    const artifactsToPreserve = externalAntigravityArtifacts
    if (continueDraft.kind === 'reopen') {
      handleSwitchTab(continueDraft.tabId)
      if (artifactsToPreserve.length > 0) {
        openAntigravityArtifactsInWorkspace(artifactsToPreserve, {
          autoOpenDesktop: true,
          scopeKey: `tab:${continueDraft.tabId}`,
        })
      }
      return
    }
    const targetProvider = chosenProvider ?? continueDraft.provider
    if (continueDraft.willEvictOldest && !confirmedEvict) {
      setContinueConfirmEvict({ provider: targetProvider })
      return
    }
    const nowIso = new Date().toISOString()
    const newTabId = genId()
    const prevTabId = activeTabId
    syncTabDraft(prevTabId, inputValueRef.current, pendingImagesRef.current, pendingAttachmentRef.current)

    const newTab: ChatTab =
      continueDraft.kind === 'prefill_draft'
        ? {
            id: newTabId,
            name: (() => {
              const cleaned = formatDisplayTitle(selectedExternalChat.title)
              return cleaned !== 'New chat' ? cleaned : `${selectedExternalChat.app} chat`
            })(),
            messages: [],
            updatedAt: nowIso,
            continued_from: continueDraft.continued_from,
          }
        : {
            id: newTabId,
            name: continueDraft.title,
            messages: continueDraft.messages,
            updatedAt: nowIso,
            continued_from: continueDraft.continued_from,
          }

    usedHereRef.current.add(newTabId)
    picksRef.current += 1
    setTabs((prev) => [...prev, newTab])
    activeTabIdRef.current = newTabId
    setActiveTabId(newTabId)
    setDefaultChatModel(targetProvider)
    setTabModel(newTabId, targetProvider)
    const nextInput = continueDraft.kind === 'prefill_draft' ? continueDraft.draftText : ''
    inputValueRef.current = nextInput
    pendingImagesRef.current = []
    pendingAttachmentRef.current = null
    setInput(nextInput)
    if (nextInput) syncTabDraft(newTabId, nextInput, [], null)
    setSelectedExternalChatKey(null)
    setContinueConfirmEvict(null)
    setContinueMenuOpen(false)
    setMultiAiStatus(null)
    setActiveTemplate(null)
    setPeerChatPending(null)
    setActiveStreamingBubbleIds(new Set())
    setReplyingTo(null)
    setShowGiphy(false)
    clearAllDoneGraceTimers()
    setPendingImages([])
    setPendingAttachment(null)
    if (artifactsToPreserve.length > 0) {
      openAntigravityArtifactsInWorkspace(artifactsToPreserve, {
        autoOpenDesktop: true,
        scopeKey: `tab:${newTabId}`,
      })
    }
  }

  const currentPlan = selectedExternalChat ? nativePage?.task_plan : plans[activeTabId]
  const openReader = (id: string) => {
    setWorkspaceActiveTabId(id)
    setWorkspaceOpen(true)
  }
  const origin = activeTab?.continued_from
  const sourceChat = origin && allExternalChats.find(chat => chat.id === origin.id)
  const useMobileSheetFromHeader =
    !fullPage || (typeof window !== 'undefined' && window.innerWidth < 768 && !chatListOpen)
  const headerChatsOpen = useMobileSheetFromHeader ? sessionsSheetOpen : chatListOpen
  const handleToggleHeaderChats = () => {
    if (useMobileSheetFromHeader) {
      setSessionsSheetOpen(prev => !prev)
      return
    }
    setSessionsSheetOpen(false)
    setChatListOpen(prev => !prev)
  }
  const canDeleteActiveSession =
    !selectedExternalChat && (tabs.length > 1 || messages.length > 0 || input.trim().length > 0)
  const clearHistoryAction = (
    <button
      type="button"
      onClick={handleClearHistory}
      className="inline-flex h-8 w-8 pointer-coarse:h-11 pointer-coarse:w-11 items-center justify-center rounded-lg text-slate-500 dark:text-slate-300 hover:bg-red-50 dark:hover:bg-red-950/40 hover:text-red-600 dark:hover:text-red-400 transition-colors cursor-pointer"
      aria-label="Clear chat history"
      title="Clear all chat history"
      data-testid="clear-history-button"
    >
      <Icon name="delete_sweep" className="text-base" />
    </button>
  )

  return (
    <div
      {...chatSwipe}
      data-tour="chat"
      data-chat-mode={fullPage ? 'full-page' : 'panel'}
      className={
        fullPage
          ? `fixed ${
              demoMode ? 'top-[calc(2rem+env(safe-area-inset-top,0px))]' : 'top-0'
            } left-0 right-0 pl-[env(safe-area-inset-left,0px)] pr-[env(safe-area-inset-right,0px)] lg:pl-0 lg:pr-0 ${
              mobileKeyboardOpen
                ? 'bottom-[var(--keyboard-height,0px)] lg:bottom-[var(--keyboard-height,0px)]'
                : demoMode
                  ? 'bottom-[calc(3.5rem+env(safe-area-inset-bottom,0px))] lg:bottom-0'
                  : 'bottom-[calc(3.5rem+env(safe-area-inset-bottom,0px))] lg:bottom-0 lg:h-dvh'
            } bg-white dark:bg-slate-950 z-30 flex flex-col`
          : `fixed ${
              demoMode ? 'top-[calc(2rem+env(safe-area-inset-top,0px))]' : 'top-0'
            } left-0 right-0 pl-[env(safe-area-inset-left,0px)] pr-[env(safe-area-inset-right,0px)] lg:pl-0 lg:pr-0 ${
              mobileKeyboardOpen
                ? 'bottom-[var(--keyboard-height,0px)] lg:bottom-[var(--keyboard-height,0px)]'
                : demoMode
                  ? 'bottom-[calc(3.5rem+env(safe-area-inset-bottom,0px))] lg:bottom-0'
                  : 'bottom-[calc(3.5rem+env(safe-area-inset-bottom,0px))] lg:bottom-0 lg:h-dvh'
            } lg:inset-auto ${
              demoMode ? 'lg:top-[calc(2rem+env(safe-area-inset-top,0px))]' : 'lg:top-0'
            } bg-white dark:bg-slate-950 border-slate-200 dark:border-slate-800 z-50 flex flex-col ${
              sidebarPosition === 'right'
                ? 'lg:left-0 lg:right-auto lg:border-r lg:border-l-0'
                : 'lg:right-0 lg:border-l'
            }`
      }
      style={
        fullPage
          ? {
              ['--sidebar-w' as string]: `${sidebarWidth}px`,
              ...(mobileKeyboardOpen ? { bottom: 'var(--keyboard-height, 0px)' } : {}),
            }
          : {
              ['--chat-w' as string]: `${effectiveChatWidth}px`,
              ...(mobileKeyboardOpen ? { bottom: 'var(--keyboard-height, 0px)' } : {}),
            }
      }
    >
      {fullPage && inRouter && <ChatFileQueryBridge onOpenFile={openFileInWorkspace} />}
      {fullPage && inRouter && (
        <ChatSelectionQueryBridge
          tabs={tabs}
          activeTabId={activeTabId}
          historyHydrated={historyHydrated}
          externalChats={allExternalChats}
          loadingOlder={loadingOlder}
          picks={picksRef}
          openExternalKey={selectedExternalChatKey}
          onNeedDays={needDays}
          onSelectTab={selectTabFromQuery}
          onSelectExternalChat={selectExternalChatFromQuery}
        />
      )}
      {fullPage ? (
        <style>{`@media (min-width: 1024px) { [data-tour="chat"][data-chat-mode="full-page"] { ${
          sidebarPosition === 'right'
            ? 'left: 0; right: var(--sidebar-w);'
            : 'left: var(--sidebar-w); right: 0;'
        } } }`}</style>
      ) : (
        <style>{`@media (min-width: 1024px) { [data-tour="chat"][data-chat-mode="panel"] { width: var(--chat-w) !important; } }`}</style>
      )}
      {/* Resize handle (hidden on mobile and in full-page /chat mode) */}
      {!fullPage && (
        <div
          onMouseDown={handleMouseDown}
          className={`hidden lg:block absolute ${sidebarPosition === 'right' ? 'right-0' : 'left-0'} top-0 bottom-0 w-1.5 cursor-col-resize hover:bg-blue-500/30 transition-colors z-10`}
        />
      )}

      <div
        data-testid="chat-header-bar"
        className={`${
          demoMode
            ? 'pt-0'
            : isNativeIos()
              ? 'pt-[env(safe-area-inset-top,0px)]'
              : 'pt-[env(safe-area-inset-top,0px)] lg:pt-0'
        } border-b border-slate-200 dark:border-slate-800`}
      >
        {mobileChatLayout ? (
          <MobileChatTopBar key={workspaceScopeKey}
            title={selectedExternalChat?.title || formatDisplayTitle(activeTab.name)}
            subtitle={selectedExternalChat?.project || activeProjectName}
            filesCount={workspaceTabs.length} drawerOpen={mobileDrawerOpen}
            onOpenChats={() => setMobileDrawerOpen(true)}
            onOpenFiles={() => setMobileFilesOpen(true)}
            actions={selectedExternalChat ? {
              onBranch: () => handleContinueExternalChat(), branchLabel: 'Continue in yourOS',
            } : {
              onRename: name => handleRenameTab(activeTabId, name),
              onBranch: () => handleBranchTab(activeTabId),
              onArchive: () => handleArchiveTab(activeTabId, true),
              onDelete: canDeleteActiveSession ? handleDeleteActiveChat : undefined,
              onClearHistory: handleClearHistory,
            }} />
        ) : (
        <div className={`flex items-center justify-between ${fullPage ? 'pl-14 pr-4 lg:px-4' : 'px-4'} py-2 sm:py-3 [@media(max-height:500px)]:py-1.5`}>
          <div className="flex items-center gap-2 min-w-0">
            {fullPage && !chatListOpen && (
              <button
                type="button"
                onClick={() => setChatListOpen(true)}
                aria-label="Show chats"
                title="Show chats"
                data-testid="chat-list-open"
                className="-ml-2 inline-flex h-8 w-8 pointer-coarse:h-11 pointer-coarse:w-11 items-center justify-center rounded-lg text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white transition-colors cursor-pointer"
              >
                <Icon name="chevron_right" className="text-xl" />
              </button>
            )}
            <button
              type="button"
              onClick={handleToggleHeaderChats}
              aria-expanded={headerChatsOpen}
              aria-label="Open chats"
              title="Show or hide chats"
              data-testid="chat-header-switcher"
              className="-ml-1.5 inline-flex min-h-[44px] lg:min-h-[32px] min-w-0 items-center gap-1.5 rounded-lg px-1.5 py-1 text-left hover:bg-slate-100 dark:hover:bg-slate-800/80 transition-colors cursor-pointer"
            >
              <Icon name="chat" className="text-blue-600 dark:text-blue-400 shrink-0" />
              <span className="truncate font-bold text-slate-900 dark:text-white">{displayOsName} Chat</span>
              <Icon
                name="expand_more"
                className={`${fullPage ? 'lg:hidden ' : ''}shrink-0 text-base text-slate-500 dark:text-slate-400 transition-transform ${
                  headerChatsOpen ? 'rotate-180' : ''
                }`}
              />
            </button>
            {isConnected && !reconnecting && (
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 shrink-0" />
            )}
            {reconnecting && (
              <span
                role="status"
                data-testid="chat-header-reconnecting"
                className="inline-flex items-center gap-1.5 text-xs font-medium text-amber-600 dark:text-amber-400 shrink-0"
              >
                <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse shrink-0" />
                <span>Reconnecting...</span>
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {!selectedExternalChat &&
              (defaultChatModel === 'claude' || defaultChatModel === 'gemini' || defaultChatModel === 'codex') && (
                <ChatUsagePill
                  provider={defaultChatModel}
                  limits={modelLimits?.[defaultChatModel]}
                  className="hidden sm:inline-flex"
                />
              )}
            {selectedExternalChat && (!fullPage || !chatListOpen) && (
              <button
                type="button"
                onClick={handleNewConversation}
                aria-label="New chat"
                title="New chat"
                data-testid="header-new-chat-button"
                className={`${fullPage ? 'lg:hidden ' : ''}inline-flex h-8 w-8 pointer-coarse:h-11 pointer-coarse:w-11 items-center justify-center rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer`}
              >
                <Icon name="add" className="text-base" />
              </button>
            )}
            {fullPage && (
              <button
                type="button"
                onClick={toggleWorkspacePane}
                aria-pressed={workspaceOpen}
                aria-label="Toggle Steps & Files"
                title="Toggle Steps & Files (⌘\)"
                data-testid="chat-workspace-toggle"
                className={`hidden lg:inline-flex h-8 w-8 items-center justify-center rounded-lg transition-colors cursor-pointer ${
                  workspaceOpen
                    ? 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300'
                    : 'text-slate-600 dark:text-slate-300 hover:bg-slate-100 hover:text-slate-900 dark:hover:bg-slate-800 dark:hover:text-white'
                }`}
              >
                <Icon name={workspaceOpen ? 'chevron_right' : 'chevron_left'} className="text-xl" />
              </button>
            )}
            {!fullPage && inRouter && (
              <ChatExpandButton
                activeExternalChat={selectedExternalChat}
                activeTabId={activeTabId}
              />
            )}
            {!fullPage && (
              <button
                type="button"
                onClick={toggleChat}
                aria-label="Close chat"
                className="hidden lg:inline-flex p-1 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
              >
                <Icon name="close" />
              </button>
            )}
          </div>
        </div>
        )}
      </div>

      <div className="relative flex min-h-0 flex-1">
        {mobileChatLayout && (
          <MobileChatsDrawer open={mobileDrawerOpen} onClose={() => setMobileDrawerOpen(false)} onNewChat={handleNewConversation}>
              <ChatList
                tabs={sessionItems}
                activeTabId={activeTabId}
                externalChats={allExternalChats}
                onNeedDays={needDays}
                loadingOlder={loadingOlder}
                activeExternalChatKey={selectedExternalChat?.key ?? null}
                externalUnavailable={externalUnavailable}
                showHeader={false}
                onSelectTab={id => { handleSwitchTab(id); setMobileDrawerOpen(false) }}
                onSelectExternalChat={(chat) => { picksRef.current += 1; setSelectedExternalChatKey(chat.key); setMobileDrawerOpen(false) }}
                onNewChat={handleNewConversation}
                onRenameTab={handleRenameTab}
                onStopTab={handleStopTab}
                onArchiveTab={handleArchiveTab}
                onDeleteTab={handleCloseTab}
              />
          </MobileChatsDrawer>
        )}
        {mobileChatLayout && mobileFilesOpen && !workspaceOpen && (
          <MobileChatFiles files={workspaceTabs} onBack={() => setMobileFilesOpen(false)} onOpenFile={openReader}
            taskCard={currentPlan?.todos.length ? <PlanCard plan={currentPlan} testId="mobile-files-task" onOpen={() => openReader('steps')} /> : undefined} />
        )}
        {!mobileChatLayout && fullPage && chatListOpen && (
          <>
            <aside
              data-testid="chat-page-sidebar"
              style={{ width: chatListWidth }}
              className="flex shrink-0 flex-col border-r border-slate-200 dark:border-slate-800 bg-slate-50/95 dark:bg-[#101522] min-h-0 max-md:absolute max-md:inset-y-0 max-md:left-0 max-md:z-30 max-md:w-[min(88vw,340px)]! max-md:shadow-2xl"
            >
              <ChatList
                tabs={sessionItems}
                activeTabId={activeTabId}
                externalChats={allExternalChats}
                onNeedDays={needDays}
                loadingOlder={loadingOlder}
                activeExternalChatKey={selectedExternalChat?.key ?? null}
                externalUnavailable={externalUnavailable}
                headerExtra={!sessionsSheetOpen ? clearHistoryAction : undefined}
                onCollapse={() => setChatListOpen(false)}
                onSelectTab={handleSwitchTab}
                onSelectExternalChat={(chat) => { picksRef.current += 1; setSelectedExternalChatKey(chat.key) }}
                onNewChat={handleNewConversation}
                onRenameTab={handleRenameTab}
                onStopTab={handleStopTab}
                onArchiveTab={handleArchiveTab}
                onDeleteTab={handleCloseTab}
              />
            </aside>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Resize chat list"
              aria-valuemin={CHAT_LIST_MIN_WIDTH}
              aria-valuemax={CHAT_LIST_MAX_WIDTH}
              aria-valuenow={chatListWidth}
              tabIndex={0}
              data-testid="chat-list-resize-handle"
              onMouseDown={handleChatListResizeMouseDown}
              onDoubleClick={() => {
                setChatListWidth(CHAT_LIST_DEFAULT_WIDTH)
                safeChatLsSet('myos-chat-list-width', String(CHAT_LIST_DEFAULT_WIDTH))
              }}
              onKeyDown={(e) => {
                if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                  e.preventDefault()
                  const delta = e.key === 'ArrowRight' ? 16 : -16
                  const next = Math.min(
                    CHAT_LIST_MAX_WIDTH,
                    Math.max(CHAT_LIST_MIN_WIDTH, chatListWidth + delta)
                  )
                  setChatListWidth(next)
                  safeChatLsSet('myos-chat-list-width', String(next))
                }
              }}
              title="Drag to resize chat list (double-click to reset)"
              className="hidden md:block w-1.5 shrink-0 cursor-col-resize hover:bg-blue-500/30 focus-visible:bg-blue-500/40 focus-visible:outline-none transition-colors"
            />
          </>
        )}

        <div
          data-testid="chat-conversation-column"
          className={`flex min-h-0 min-w-0 flex-1 flex-col ${fullPage ? 'bg-white dark:bg-[#0B0F18]' : ''}`}
          onClick={handleWorkspaceLinkClick}
        >
          <ParkedTaskPill
            tasks={parkedTasks.filter(t => t.tab_id === activeTabId)}
            onCancelled={id => setParkedTasks(prev => prev.filter(t => t.id !== id))}
          />

          {!mobileChatLayout && <ChatSessionsBar
            sessions={sessionItems}
            activeSessionId={activeTabId}
            externalChats={recentExternalChats}
            selectedExternalChatId={selectedExternalChat?.key ?? null}
            externalUnavailable={externalUnavailable}
            open={sessionsSheetOpen}
            onOpenChange={setSessionsSheetOpen}
            hideBar={Boolean(selectedExternalChat)}
            canDeleteActiveSession={canDeleteActiveSession}
            onDeleteActiveSession={handleDeleteActiveChat}
            headerExtra={clearHistoryAction}
            onSelectSession={handleSwitchTab}
            onSelectExternalChat={(chat) => { picksRef.current += 1; setSelectedExternalChatKey(chat.key) }}
            onNewSession={handleNewConversation}
            onRenameSession={handleRenameTab}
            onStopSession={handleStopTab}
            onArchiveSession={handleArchiveTab}
            onDeleteSession={handleCloseTab}
            className={fullPage ? 'lg:hidden' : ''}
          />}
          {!selectedExternalChat && origin && (
            <button data-testid="continued-from-breadcrumb" type="button"
              className="min-h-11 truncate px-4 text-left text-sm text-blue-700 dark:text-blue-400"
              disabled={!sourceChat && !tabs.some(tab => tab.id === origin.id)}
              onClick={() => {
                if (sourceChat) { picksRef.current++; setSelectedExternalChatKey(sourceChat.key) }
                else handleSwitchTab(origin.id)
              }}>
              Continued from {origin.app}: {origin.title}
            </button>
          )}
          {selectedExternalChat && continueDraft ? (
            <LiveChatView
              key={selectedExternalChat.key}
              chat={selectedExternalChat}
              showHeader={!mobileChatLayout}
              onPage={setNativePage}
              onTask={mobileChatLayout || fullPage ? () => openReader('steps') : undefined}
              onFiles={mobileChatLayout ? () => setMobileFilesOpen(true) : undefined}
              headerRight={
                <ChatUsagePill
                  provider={selectedExternalChat.provider}
                  limits={modelLimits?.[selectedExternalChat.provider]}
                  className="hidden sm:inline-flex"
                />
              }
              onMessagesChange={setExternalMessages}
              onOpenFileInWorkspace={fullPage || mobileChatLayout ? openFileInWorkspace : undefined}
              onArtifactsChange={handleExternalArtifactsChange}
              footer={
                <footer
                  data-testid="continue-here-footer"
                  className={`shrink-0 border-t border-slate-200 dark:border-slate-800 ${fullPage ? 'bg-white dark:bg-[#0B0F18]' : 'bg-white dark:bg-slate-950'} px-4 py-3 space-y-2`}
                >
                  {continueDraft.kind !== 'reopen' && continueDraft.limitWarning && (
                    <div
                      role="status"
                      data-testid="continue-limit-warning"
                      className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200 space-y-2"
                    >
                      <p>{continueDraft.limitWarning}</p>
                      {continueDraft.alternativeProviders.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {continueDraft.alternativeProviders.map((alt) => (
                            <button
                              key={alt}
                              type="button"
                              data-testid={`continue-alt-${alt}`}
                              disabled={continueWait !== null}
                              onClick={() => handleContinueExternalChat(alt)}
                              className="rounded-lg border border-amber-600/30 bg-white dark:bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-900 dark:text-slate-100 hover:bg-amber-50 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                            >
                              Continue with {PROVIDER_COMPANY_LABEL[alt]}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {continueConfirmEvict && (
                    <div
                      role="alert"
                      data-testid="continue-evict-confirm"
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200"
                    >
                      <span>
                        You already have 25 chats. Continuing will push out your oldest chat.
                      </span>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          data-testid="continue-evict-confirm-btn"
                          onClick={() => handleContinueExternalChat(continueConfirmEvict.provider, true)}
                          className="rounded-lg bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-500 transition-colors cursor-pointer"
                        >
                          Continue anyway
                        </button>
                        <button
                          type="button"
                          onClick={() => setContinueConfirmEvict(null)}
                          className="rounded-lg px-2 py-1 text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}

                  {continueDraft.kind === 'reopen' ? (
                    <div className="flex flex-col items-start gap-1.5">
                      <button
                        type="button"
                        data-testid="continue-here-button"
                        onClick={() => handleContinueExternalChat()}
                        className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-blue-500 transition-colors cursor-pointer"
                      >
                        Open continued chat in yourOS
                      </button>
                      <p
                        data-testid="continue-here-helper"
                        className="text-xs text-slate-600 dark:text-slate-400"
                      >
                        You already continued this chat in yourOS.
                      </p>
                    </div>
                  ) : (
                    <div className="flex flex-col items-start gap-1.5">
                      <div className="relative inline-flex items-stretch" ref={continueMenuRef}>
                        <button
                          type="button"
                          data-testid="continue-here-button"
                          disabled={continueWait !== null}
                          onClick={() => handleContinueExternalChat()}
                          className="inline-flex min-h-[38px] items-center gap-1.5 rounded-l-lg bg-blue-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-blue-500 transition-colors cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <span>Continue in yourOS with {PROVIDER_SHORT_LABEL[continueDraft.provider]}</span>
                        </button>
                        <button
                          type="button"
                          data-testid="continue-provider-menu-toggle"
                          aria-label="Choose AI to continue with"
                          aria-haspopup="menu"
                          aria-expanded={continueMenuOpen}
                          disabled={continueWait !== null}
                          onClick={() => setContinueMenuOpen((open) => !open)}
                          className="inline-flex min-h-[38px] items-center justify-center rounded-r-lg border-l border-blue-500/60 bg-blue-600 px-2 text-white hover:bg-blue-500 transition-colors cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <Icon name="expand_more" size={16} />
                        </button>
                        {continueMenuOpen && (
                          <div
                            role="menu"
                            data-testid="continue-provider-menu"
                            aria-label="Choose AI to continue with"
                            className="absolute bottom-full left-0 mb-1.5 min-w-[176px] rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 py-1 shadow-lg z-30"
                          >
                            {continueMenuProviders.map((provider) => {
                              const isDefault = provider === continueDraft.provider
                              return (
                                <button
                                  key={provider}
                                  type="button"
                                  role="menuitem"
                                  data-testid={`continue-menu-option-${provider}`}
                                  onClick={() => {
                                    setContinueMenuOpen(false)
                                    handleContinueExternalChat(provider)
                                  }}
                                  className="flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs text-slate-800 dark:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                                >
                                  <span className="font-medium">Continue with {PROVIDER_SHORT_LABEL[provider]}</span>
                                  {isDefault && (
                                    <span className="text-[10px] text-slate-500 dark:text-slate-400">Default</span>
                                  )}
                                </button>
                              )
                            })}
                          </div>
                        )}
                      </div>
                      <p
                        data-testid="continue-here-helper"
                        className="text-xs text-slate-600 dark:text-slate-400"
                      >
                        {continueWait ?? 'Starts a new yourOS chat with recent messages. Files, images, and command output stay in the original chat.'}
                      </p>
                    </div>
                  )}
                </footer>
              }
            />
          ) : (
            <>
      {clearHistoryError && (
        <div
          role="alert"
          data-testid="clear-history-error"
          className="mx-3 mt-2 flex items-center justify-between gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs text-red-900 dark:text-red-200"
        >
          <span className="flex items-center gap-1.5 min-w-0">
            <Icon name="error" className="text-sm shrink-0 text-red-600 dark:text-red-400" />
            <span>{clearHistoryError}</span>
          </span>
          <button
            type="button"
            onClick={() => setClearHistoryError(null)}
            aria-label="Dismiss error"
            title="Dismiss error"
            className="shrink-0 p-0.5 rounded text-red-700 dark:text-red-300 hover:bg-red-500/20 transition-colors"
          >
            <Icon name="close" className="text-sm" />
          </button>
        </div>
      )}
      {activeHistoryTrimNotice && (
        <div
          role="status"
          data-testid="history-trimmed-notice"
          className="mx-3 mt-2 flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-900 dark:text-amber-200"
        >
          <span className="flex items-center gap-1.5 min-w-0">
            <Icon name="info" className="text-sm shrink-0 text-amber-600 dark:text-amber-400" />
            <span>{activeHistoryTrimNotice}</span>
          </span>
          <button
            type="button"
            onClick={() =>
              setHistoryTrimNoticeByTab(prev => {
                if (!(activeTabId in prev)) return prev
                const next = { ...prev }
                delete next[activeTabId]
                return next
              })
            }
            aria-label="Dismiss notice"
            title="Dismiss notice"
            className="shrink-0 p-0.5 rounded text-amber-700 dark:text-amber-300 hover:bg-amber-500/20 transition-colors"
          >
            <Icon name="close" className="text-sm" />
          </button>
        </div>
      )}

      <div className="chat-work flex flex-1 min-h-0 flex-col">
      <div ref={chatWorkInnerRef} className="chat-work-inner flex flex-1 min-h-0 flex-col">
      <div
        className="chat-transcript min-h-0 min-w-0 flex-1 overflow-y-auto px-4 lg:px-10 py-3 space-y-3"
        onScroll={(e) => {
          const el = e.currentTarget
          const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
          stickToBottomRef.current = distanceFromBottom < 80
        }}
      >
        {messages.length === 0 && (
          <div className="flex flex-col items-center justify-center py-12 px-6">
            <Icon name="chat" className="text-5xl text-slate-700 dark:text-slate-400 mb-3" />
            <p className="text-slate-600 dark:text-slate-300 text-sm mb-1">
              Talking to{' '}
              {sideBySideEnabled ? (
                <span className="text-purple-600 dark:text-purple-400">
                  {allModeLabels.length > 0 ? allModeLabels.join(', ') : 'all models'}
                </span>
              ) : (
                <span className={MODEL_COLORS[defaultChatModel] ?? 'text-blue-600 dark:text-blue-400'}>
                  {defaultChatModel}
                </span>
              )}
              .
            </p>
            <p className="text-slate-600 dark:text-slate-400 text-xs mb-6">Type / for commands, or just start chatting.</p>
            <div className={`flex flex-wrap justify-center gap-2 ${fullPage ? 'max-w-5xl' : 'max-w-md'}`}>
              {[
                {
                  icon: 'description',
                  text: 'Plan a new feature',
                  send: false,
                  label: 'What do you want to build?',
                  placeholder: 'e.g. A quick weekly summary email',
                  prefix: 'Help me plan a new feature: ',
                },
                {
                  icon: 'bolt',
                  text: 'Break this into tasks',
                  send: false,
                  label: 'What project or goal?',
                  placeholder: 'e.g. Launch the new onboarding flow',
                  prefix: 'Break this into tasks: ',
                },
                { icon: 'checklist', text: 'What should I work on next?', send: true },
                { icon: 'summarize', text: 'Catch me up', send: true },
              ].map((s) => (
                <button
                  key={s.text}
                  onClick={() => {
                    if (s.send) {
                      sendMessage(s.text)
                    } else {
                      setInlinePrompt({ label: s.label!, placeholder: s.placeholder!, prefix: s.prefix! })
                    }
                  }}
                  className="flex items-center gap-2 px-3 py-2 bg-white dark:bg-slate-800/90 hover:bg-slate-100 dark:hover:bg-slate-700 border border-slate-200 dark:border-slate-700 rounded-lg text-xs font-medium text-slate-700 dark:text-slate-200 hover:text-slate-900 dark:hover:text-white shadow-xs transition-colors whitespace-nowrap"
                >
                  <Icon name={s.icon} className="text-sm text-blue-600 dark:text-blue-400" />
                  {s.text}
                </button>
              ))}
            </div>
          </div>
        )}
        {(() => {
          // Build a flat render list. Thread replies are injected inline
          // under their root bubble, grouped and collapsible.
          // Root messages: thread_id == null/undefined.
          // Thread messages: thread_id == some root message id.

          // Index thread children by their thread root id.
          const threadMap = new Map<string, Message[]>()
          for (const m of messages) {
            if (m.thread_id) {
              const arr = threadMap.get(m.thread_id) ?? []
              arr.push(m)
              threadMap.set(m.thread_id, arr)
            }
          }

          // Helper: render a single bubble. isThread=true means it is
          // inside a thread block (indented, left-border style).
          // inBroadcastColumn=true means this bubble is one of the two
          // cells inside a "grid grid-cols-2" broadcast wrapper, so it
          // must stretch to fill its column instead of sizing to its
          // content.
          const renderBubble = (
            msg: Message,
            globalIdx: number,
            isThread: boolean,
            inBroadcastColumn: boolean = false,
          ) => {
            const msgImages = getMessageImages(msg)
            const isEmpty = !msg.content?.trim() && !msg.toolCalls?.length && !msg.gifUrl && msgImages.length === 0 && !msg.prReview && !msg.usageLimitNotice
            if (isEmpty && msg.role === 'assistant' && multiAiStatus && globalIdx === messages.length - 1) return null
            // Suppress empty assistant bubbles once both streaming flags are clear.
            // isStreaming=false means the stream ended; placeholderAwaitingServer=false
            // means the first server event arrived. Once both are false, an empty
            // bubble has nothing to show (no dots, no content). Hide it rather than
            // rendering a blank rounded shape. Covers the 500ms grace-window flash
            // where done fires before the timer sets "No response received." content.
            if (isEmpty && msg.role === 'assistant' && !isStreaming && !placeholderAwaitingServer && !confirmedDoneIds.has(msg.id)) return null
            if (isEmpty && msg.role === 'user') return null
            const note = noteFor(msg)
            if (note) {
              return (
                <div
                  key={msg.id}
                  id={`msg-${msg.id}`}
                  data-testid="chat-note"
                  className="flex items-center justify-end gap-1.5 text-xs text-slate-500 dark:text-slate-400"
                >
                  <Icon name={note.startsWith('Approved:') ? 'check_circle' : 'info'} size={14} />
                  <span className="min-w-0 break-words">{note}</span>
                </div>
              )
            }
            // The app's own "Done" line, once the chat has carried on from it.
            if (msg.id.startsWith('approval-') && messages[globalIdx + 1]?.note) return null
            const isLast = globalIdx === messages.length - 1
            const isBubbleActivelyStreaming =
              activeStreamingBubbleIds.has(msg.id) || (isStreaming && isLast)
            const bubbleModelLabel = msg.model
              ? (msg.model_label || resolveModelDisplayLabel(msg.model, msg.model_id))
              : null
            const showCopyButton =
              msg.role === 'assistant' &&
              Boolean(msg.content?.trim()) &&
              !isBubbleActivelyStreaming
            const hasAssistantBubbleContent =
              msg.role === 'assistant' && (
                Boolean(msg.gifUrl) ||
                msgImages.length > 0 ||
                Boolean(msg.toolCalls && msg.toolCalls.length > 0) ||
                Boolean(msg.prReview) ||
                Boolean(msg.content?.trim()) ||
                Boolean(msg.usageLimitNotice) ||
                Boolean(msg.isError && !msg.usageLimitNotice && isLast) ||
                Boolean(isLast && reconnecting && isStreaming) ||
                Boolean(isLast && !multiAiStatus && (isStreaming || placeholderAwaitingServer) && !msg.toolCalls?.length && !activeStreamingBubbleIds.has(msg.id)) ||
                Boolean(activeStreamingBubbleIds.has(msg.id) && !msg.content?.trim() && !msg.toolCalls?.some(tc => tc.result === undefined)) ||
                Boolean(isStreaming && isLast && msg.toolCalls?.some(tc => tc.result === undefined)) ||
                Boolean(isStreaming && isLast && stepProgress) ||
                Boolean(confirmedDoneIds.has(msg.id) && !msg.content?.trim())
              )
            return (
              <div
                key={msg.id}
                id={`msg-${msg.id}`}
                data-testid={`bubble-${msg.id}`}
                className={`group transition-all rounded-xl ${inBroadcastColumn ? 'min-w-0 w-full' : ''} ${msg.role === 'user' ? 'w-full flex flex-col items-end' : ''} ${isThread ? 'ml-2' : ''}`}
              >
                {/* Reply context within a thread */}
                {msg.replyTo && isThread && (
                  <ReplyPreview
                    message={findMessage(msg.replyTo)}
                    onClick={() => scrollToMessage(msg.replyTo!)}
                  />
                )}
                {/* Reply context on root messages (non-threaded) */}
                {msg.replyTo && !isThread && (
                  <ReplyPreview
                    message={findMessage(msg.replyTo)}
                    onClick={() => scrollToMessage(msg.replyTo!)}
                  />
                )}

                {msg.role === 'assistant' && (
                  <div className="flex flex-wrap items-center gap-1.5 mb-1">
                    {msg.model && (
                      <>
                        <span
                          data-testid={`msg-provider-icon-${msg.id}`}
                          aria-hidden="true"
                          className="inline-flex items-center justify-center text-slate-400 dark:text-slate-500"
                        >
                          <Icon name={PROVIDER_ICON[msg.model] ?? 'smart_toy'} size={14} />
                        </span>
                        <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-700 dark:text-slate-300">
                          {msg.model}
                        </span>
                        {bubbleModelLabel && (
                          <span
                            data-testid={`msg-model-label-${msg.id}`}
                            className="text-[10px] text-slate-600 dark:text-slate-300"
                          >
                            {bubbleModelLabel}
                          </span>
                        )}
                      </>
                    )}
                    {!msg.model && (
                      <>
                        <span
                          data-testid={`msg-provider-icon-${msg.id}`}
                          aria-hidden="true"
                          className="inline-flex items-center justify-center text-slate-400 dark:text-slate-500"
                        >
                          <Icon name="smart_toy" size={14} />
                        </span>
                        <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-600 dark:text-slate-400">
                          Assistant
                        </span>
                      </>
                    )}
                    {msg.execution_providers && msg.execution_providers.length > 0 && (
                      <span
                        data-testid="execution-provider-badge"
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-[10px] font-medium text-slate-600 dark:text-slate-300"
                      >
                        Actions: {msg.execution_providers.map(formatProviderName).join(', ')}
                      </span>
                    )}
                    {/* Auto-matched template badge. Hidden while the assistant bubble
                        is still in the pure thinking state (streaming with no visible
                        content yet) so nothing renders beside the thinking indicator. */}
                    {globalIdx === messages.length - 1 && activeTemplate && msg.content?.trim() && (
                      <span
                        data-testid="template-badge"
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-blue-500/10 border border-blue-500/30 text-[10px] text-blue-700 dark:text-blue-300"
                        title={activeTemplate.description || `Using helper: ${activeTemplate.name}`}
                      >
                        Using: {activeTemplate.name}
                        <button
                          onClick={() => setActiveTemplate(null)}
                          className="ml-0.5 text-blue-600 dark:text-blue-400 hover:text-blue-200"
                          aria-label="Dismiss helper badge"
                        >
                          <Icon name="close" className="text-[10px]" />
                        </button>
                      </span>
                    )}
                  </div>
                )}

                <div className={msg.role === 'user' ? 'relative flex w-full min-w-0 flex-col items-end' : `relative ${inBroadcastColumn ? 'w-full min-w-0' : 'max-w-[92%] sm:max-w-[85%]'}`}>
                  <div
                    data-testid={`bubble-body-${msg.id}`}
                    className={
                      msg.role === 'user'
                        ? 'max-w-[75%] bg-blue-500/10 dark:bg-blue-500/15 border border-blue-500/20 text-slate-900 dark:text-slate-100 px-4 py-2.5 rounded-2xl rounded-br-sm text-sm break-words overflow-hidden'
                        : hasAssistantBubbleContent
                          ? `${inBroadcastColumn ? 'block w-full' : 'block w-full max-w-full'} ${getAssistantBubbleStyle(msg.model)} px-3.5 py-2.5 rounded-2xl rounded-bl-sm text-sm text-slate-800 dark:text-slate-200 overflow-hidden break-words`
                          : `${inBroadcastColumn ? 'block w-full' : 'block w-full max-w-full'} py-0.5 text-sm text-slate-800 dark:text-slate-200 overflow-hidden break-words`
                    }
                  >
                    {/* GIF display */}
                    {msg.gifUrl && (
                      <img
                        src={msg.gifUrl}
                        alt="GIF"
                        className="rounded-lg max-w-full max-h-[300px] object-contain"
                        loading="lazy"
                      />
                    )}

                    {/* Pasted or selected image display */}
                    {msgImages.length === 1 && (
                      <img
                        src={msgImages[0]}
                        alt="Image"
                        className="rounded-lg max-w-full max-h-[400px] object-contain mb-1"
                        loading="lazy"
                      />
                    )}
                    {msgImages.length > 1 && (
                      <div
                        data-testid="message-image-grid"
                        className="grid grid-cols-2 gap-1.5 mb-1.5"
                      >
                        {msgImages.map((src, idx) => (
                          <img
                            key={idx}
                            src={src}
                            alt={`Image ${idx + 1}`}
                            className="rounded-lg max-w-full max-h-[240px] object-contain bg-black/5 dark:bg-white/5"
                            loading="lazy"
                          />
                        ))}
                      </div>
                    )}

                    {msg.role === 'user' ? (
                      msg.content ? renderText(msg.content) : null
                    ) : (
                      <>
                        {msg.toolCalls && msg.toolCalls.length > 0 && (
                          <ToolCallGroup calls={msg.toolCalls} msgId={msg.id} onApprovalDecided={handleApprovalDecided} />
                        )}
                        {msg.prReview && <PRReviewCard data={msg.prReview} />}
                        {msg.content?.trim() && !msg.prReview && (
                          <CollapsibleText
                            text={msg.content}
                            isLast={globalIdx === messages.length - 1}
                            // Per-bubble streaming. The global isStreaming flag
                            // stays true while any bubble in a parallel fan-out
                            // is still producing tokens. Using the global flag
                            // here made bubbles that already finished keep
                            // showing raw markdown (**bold** visible) until
                            // every sibling finished. activeStreamingBubbleIds
                            // tracks which specific bubbles are live. Falls
                            // back to (isStreaming && isLast) in the single-AI
                            // path where the set is not populated.
                            streaming={
                              // When any tool call is pending (result === undefined),
                              // the pre-tool text is already finalized, since Anthropic's
                              // protocol sends all text tokens before the first tool_use.
                              // It's safe (and correct) to render markdown immediately
                              // rather than waiting for `done` which may never arrive
                              // while the tool is executing.
                              !msg.toolCalls?.some(tc => tc.result === undefined) && (
                                activeStreamingBubbleIds.has(msg.id) ||
                                (isStreaming &&
                                  globalIdx === messages.length - 1 &&
                                  activeStreamingBubbleIds.size === 0)
                              )
                            }
                          />
                        )}
                        {msg.usageLimitNotice && (
                          <div
                            role="status"
                            aria-live="polite"
                            data-testid="usage-limit-notice"
                            className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200 space-y-1.5"
                          >
                            <p className="font-medium">{msg.usageLimitNotice}</p>
                            <p className="text-[11px] opacity-90">
                              {queuedMessages.length > 0
                                ? 'Your queued messages are saved in this chat.'
                                : 'Reset time unavailable.'}
                            </p>
                            <div className="flex flex-wrap items-center gap-2 pt-0.5">
                              <button
                                type="button"
                                onClick={() => {
                                  const trigger = modelPickerContainerRef.current?.querySelector<HTMLButtonElement>(
                                    '[data-testid="chat-model-picker-trigger"]',
                                  )
                                  if (trigger) {
                                    trigger.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
                                    trigger.focus()
                                    if (trigger.getAttribute('aria-expanded') !== 'true') {
                                      trigger.click()
                                    }
                                    return
                                  }
                                  const altPill = providerPillsRef.current?.querySelector<HTMLButtonElement>(
                                    `button[data-testid^="chat-pill-"]:not([data-testid="chat-pill-${defaultChatModel}"])`,
                                  )
                                  altPill?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
                                  altPill?.focus()
                                }}
                                className="inline-flex items-center gap-1 rounded-md border border-amber-600/40 bg-white dark:bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-900 dark:text-slate-100 hover:bg-amber-50 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                              >
                                Choose another model
                              </button>
                              <a
                                href="/costs?tab=plans"
                                className="inline-flex items-center gap-1 text-xs font-medium text-amber-900 dark:text-amber-200 underline hover:opacity-80"
                              >
                                View usage
                              </a>
                            </div>
                            {(msg.model || defaultChatModel).toLowerCase() === 'claude' && (
                              <ClaudeLimitSwitchPrompt
                                notice={msg.usageLimitNotice}
                                claudePathway={effectiveClaudePathway}
                                currentModelId={msg.model_id || effectiveClaudeModelId}
                                onSwitchToGooglePlan={(modelId, tier) =>
                                  handleSwitchChatToGooglePlan(msg, modelId, tier)
                                }
                              />
                            )}
                          </div>
                        )}
                        {msg.isError && !msg.usageLimitNotice && globalIdx === messages.length - 1 && (
                          <div className="mt-2 flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              data-testid="retry-last-turn"
                              onClick={retryLastTurn}
                              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-blue-500/20 hover:bg-blue-500/30 border border-blue-500/40 text-blue-700 dark:text-blue-200 text-xs font-medium transition-colors"
                            >
                              <Icon name="refresh" className="text-sm" />
                              Retry
                            </button>
                            {!isConnected && (
                              <button
                                type="button"
                                data-testid="reconnect-chat-btn"
                                onClick={() => (reconnect ?? connect)()}
                                className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-slate-200/80 hover:bg-slate-300/80 dark:bg-slate-800 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-600 text-slate-800 dark:text-slate-100 text-xs font-medium transition-colors"
                              >
                                Reconnect
                              </button>
                            )}
                          </div>
                        )}
                        {isLast && reconnecting && isStreaming && (
                          <p role="status" data-testid="chat-reconnecting" className="mt-1 text-xs text-slate-600 dark:text-slate-300">
                            Reconnecting. Your computer is still working on this.
                          </p>
                        )}
                        {globalIdx === messages.length - 1 && !multiAiStatus && (isStreaming || placeholderAwaitingServer) && !msg.toolCalls?.length && !activeStreamingBubbleIds.has(msg.id) && (
                          <ThinkingDots etaSeconds={etaSeconds} />
                        )}
                        {/* Parallel broadcast case: every bubble with an
                            active turn_start but no tokens yet gets its
                            own thinking indicator, not just the last
                            one. Without this the second model in the
                            fan-out appears as a blank bubble while only
                            the first shows activity. */}
                        {activeStreamingBubbleIds.has(msg.id) && !msg.content?.trim() && !msg.toolCalls?.some(tc => tc.result === undefined) && (
                          <ThinkingDots etaSeconds={etaSeconds} />
                        )}
                        {isStreaming && globalIdx === messages.length - 1 && (msg.toolCalls?.some(tc => tc.result === undefined)) && (
                          <ThinkingDots />
                        )}
                        {isStreaming && globalIdx === messages.length - 1 && stepProgress && (
                          <div className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                            Step {stepProgress.step} of {stepProgress.maxSteps}...
                          </div>
                        )}
                        {/* Fallback: stream is confirmed done and the bubble has no visible text.
                            Three sub-cases:
                            1. Tool-only turn: tools ran but Claude sent no follow-up text.
                               Show "Done." below the tool blocks so the label is never empty.
                            2. Completely empty last bubble: can briefly flash while waiting
                               for the first token. Show "Done." so nothing is ever blank.
                            3. Whitespace-only content: a '\n' token makes msg.content truthy
                               but renderMarkdown returns nothing visible. Treat the same as
                               empty so the bubble never shows just a label with no text.
                            Uses confirmedDoneIds (500ms grace window) instead of !isStreaming
                            so providers like Gemini that flush `done` before the last text
                            tokens never cause a visible "Done." flash. The label only renders
                            after the grace window expires with no new tokens.
                            All cases use data-testid="tool-only-done" for tests. */}
                        {confirmedDoneIds.has(msg.id) && !msg.content?.trim() && (
                          <span
                            className="text-slate-500 text-xs italic"
                            data-testid="tool-only-done"
                          >
                            Done.
                          </span>
                        )}
                      </>
                    )}
                  </div>

                  {msg.detail && (
                    <p data-testid="action-error-detail" className="mt-1.5 text-xs text-red-700 dark:text-red-300 break-words">{msg.detail}</p>
                  )}

                  {/* Receipts gate: amber/green pill when the model claims done (->1534). */}
                  {msg.receiptsStatus
                    ? <ReceiptsPill status={msg.receiptsStatus} />
                    : msg.receiptsWarning && (
                      <div
                        data-testid="receipts-warning-bubble"
                        className="mt-1.5 flex items-start gap-2 px-3 py-2 rounded-lg bg-yellow-500/10 border border-yellow-500/30 text-yellow-800 dark:text-yellow-200 text-xs"
                      >
                        <span className="shrink-0 mt-0.5">⚠</span>
                        <span>{msg.receiptsWarning}</span>
                      </div>
                    )
                  }

                  {/* File changes audit trail: inline collapsed diff + undo per file */}
                  {msg.role === 'assistant' && msg.turn_id && msg.fileChanges && msg.fileChanges.length > 0 && (
                    <FileChangesPanel turnId={msg.turn_id} files={msg.fileChanges} />
                  )}

                  {/* Reaction pills */}
                  {msg.reactions && Object.keys(msg.reactions).length > 0 && (
                    <div className={`flex flex-wrap gap-1 mt-0.5 ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                      {Object.entries(msg.reactions).map(([emoji, count]) => (
                        <button
                          key={emoji}
                          onClick={() => toggleReaction(msg.id, emoji)}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 hover:border-blue-500/50 text-xs transition-colors"
                          title={`${emoji} ${count}`}
                        >
                          <span>{emoji}</span>
                          <span className="text-slate-600 dark:text-slate-400">{count}</span>
                        </button>
                      ))}
                    </div>
                  )}

                  {/* →1734 per-message timestamp + assistant Copy and Decide actions */}
                  {(msg.timestamp || showCopyButton) && (
                    <div
                      className={`flex flex-wrap items-center gap-2 mt-1 ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
                    >
                      {msg.timestamp && (
                        <div
                          data-testid={`msg-timestamp-${msg.id}`}
                          className={`text-[10px] text-slate-500 dark:text-slate-400 ${msg.role === 'user' ? 'text-right' : 'text-left'}`}
                        >
                          {formatTime(msg.timestamp)}
                        </div>
                      )}
                      {showCopyButton && (
                        <>
                          <button
                            type="button"
                            data-testid={`copy-message-${msg.id}`}
                            onClick={() => {
                              void handleCopyMessage(msg.id, msg.content)
                            }}
                            aria-label="Copy full response"
                            title="Copy full response"
                            className="inline-flex items-center justify-center gap-1 min-h-[44px] min-w-[44px] lg:min-h-7 lg:min-w-0 pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px] px-2 rounded-lg text-[11px] font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
                          >
                            <Icon
                              name={copiedMsgId === msg.id ? 'check' : 'content_copy'}
                              className="text-sm"
                            />
                            <span>{copiedMsgId === msg.id ? 'Copied' : 'Copy'}</span>
                          </button>
                          <button
                            type="button"
                            data-testid={`save-decision-${msg.id}`}
                            onClick={() => handleSaveDecisionFromMessage(msg.content, msg.model)}
                            aria-label="Save as project decision"
                            title="Save as project decision"
                            className="inline-flex items-center justify-center gap-1 min-h-[44px] min-w-[44px] lg:min-h-7 lg:min-w-0 pointer-coarse:min-h-[44px] pointer-coarse:min-w-[44px] px-2 rounded-lg text-[11px] font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
                          >
                            <Icon name="bookmark_add" className="text-sm" />
                            <span>Decide</span>
                          </button>
                          <span className="sr-only" aria-live="polite" role="status">
                            {copiedMsgId === msg.id ? 'Copied full response' : ''}
                          </span>
                        </>
                      )}
                    </div>
                  )}

                  {/* Reply and reaction buttons on hover */}
                  <div className={`${msg.role === 'user' ? 'flex justify-end' : 'flex justify-start'} h-0 overflow-hidden opacity-0 group-hover:h-7 group-hover:mt-1 group-hover:overflow-visible group-hover:opacity-100 group-focus-within:h-7 group-focus-within:mt-1 group-focus-within:overflow-visible group-focus-within:opacity-100 transition-all`}>
                    <div className="flex items-center gap-0.5 z-10">
                      <button
                        onClick={() => handleReply(msg.id)}
                        className="p-1 text-slate-600 hover:text-blue-600 dark:hover:text-blue-400 transition-colors"
                        title="Reply"
                        data-testid={`reply-btn-${msg.id}`}
                      >
                        <Icon name="reply" className="text-sm" />
                      </button>
                      {/* Reaction picker */}
                      <div className="flex items-center gap-0.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg p-0.5" data-testid={`reaction-bar-${msg.id}`}>
                        {REACTION_EMOJIS.map(emoji => (
                          <button
                            key={emoji}
                            onClick={() => toggleReaction(msg.id, emoji)}
                            className="w-6 h-6 flex items-center justify-center rounded hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-sm"
                            title={`React with ${emoji}`}
                          >
                            {emoji}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            )
          }

          // Render root messages. For each root message that has thread
          // children, render them in a collapsible block directly below.
          // Broadcast pairs: when two adjacent assistant root messages
          // are tagged with different models (claude + gemini) they form
          // one broadcast turn. Wrap them in a 2-column grid so both
          // bubbles sit at the same top and stream independently down
          // each column, instead of stacking vertically.
          const rootMessages = messages.filter(m => !m.thread_id)
          const rendered: React.ReactNode[] = []
          let i = 0
          while (i < rootMessages.length) {
            const msg = rootMessages[i]
            // Neighboring replies from different models answer the same
            // question, so they form one group of any size.
            const group: Message[] = []
            for (const m of rootMessages.slice(i)) {
              if (m.role !== 'assistant' || !isChatModel(m.model) || group.some((g) => g.model === m.model)) break
              group.push(m)
            }

            if (group.length > 1) {
              // Keep the button order, whichever model started first.
              const order = (m: Message) => Object.keys(MODEL_ORDER).indexOf(m.model as string)
              const inOrder = [...group].sort((x, y) => order(x) - order(y))
              const renderThreadBlock = (bubbleMsg: Message, children: Message[], isCollapsed: boolean) => (
                children.length > 0 && (
                  <div className="mt-1 ml-3 border-l-2 border-slate-200 dark:border-slate-700 pl-3" data-testid={`thread-block-${bubbleMsg.id}`}>
                    <button
                      onClick={() => toggleThread(bubbleMsg.id)}
                      className="flex items-center gap-1 text-[10px] text-slate-500 hover:text-blue-600 dark:hover:text-blue-400 transition-colors mb-1"
                      data-testid={`thread-toggle-${bubbleMsg.id}`}
                      aria-expanded={!isCollapsed}
                    >
                      <Icon name={isCollapsed ? 'chevron_right' : 'expand_more'} className="text-xs" />
                      {isCollapsed
                        ? `${children.length} ${children.length === 1 ? 'reply' : 'replies'}`
                        : 'Hide replies'}
                    </button>
                    {!isCollapsed && (
                      <div className="space-y-2">
                        {children.map((child) => {
                          const childIdx = messages.indexOf(child)
                          return renderBubble(child, childIdx, true)
                        })}
                      </div>
                    )}
                  </div>
                )
              )
              rendered.push(
                <div
                  key={`broadcast-${inOrder.map((m) => m.id).join('-')}`}
                  data-testid="broadcast-pair"
                  // Side by side only when each reply gets a readable width.
                  className="grid gap-3 items-start w-full"
                  style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))' }}
                >
                  {inOrder.map((m) => (
                    <div key={m.id}>
                      {renderBubble(m, messages.indexOf(m), false, true)}
                      {renderThreadBlock(m, threadMap.get(m.id) ?? [], collapsedThreads.has(m.id))}
                    </div>
                  ))}
                </div>,
              )
              i += group.length
              continue
            }

            const globalIdx = messages.indexOf(msg)
            const threadChildren = threadMap.get(msg.id) ?? []
            const isCollapsed = collapsedThreads.has(msg.id)
            rendered.push(
              <div key={msg.id}>
                {renderBubble(msg, globalIdx, false)}

                {/* Thread block */}
                {threadChildren.length > 0 && (
                  <div className="mt-1 ml-3 border-l-2 border-slate-200 dark:border-slate-700 pl-3" data-testid={`thread-block-${msg.id}`}>
                    <button
                      onClick={() => toggleThread(msg.id)}
                      className="flex items-center gap-1 text-[10px] text-slate-500 hover:text-blue-600 dark:hover:text-blue-400 transition-colors mb-1"
                      data-testid={`thread-toggle-${msg.id}`}
                      aria-expanded={!isCollapsed}
                    >
                      <Icon name={isCollapsed ? 'chevron_right' : 'expand_more'} className="text-xs" />
                      {isCollapsed
                        ? `${threadChildren.length} ${threadChildren.length === 1 ? 'reply' : 'replies'}`
                        : 'Hide replies'}
                    </button>
                    {!isCollapsed && (
                      <div className="space-y-2">
                        {threadChildren.map((child) => {
                          const childIdx = messages.indexOf(child)
                          return renderBubble(child, childIdx, true)
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>,
            )
            i += 1
          }
          return rendered
        })()}
        {/* Multi-AI live status pill. Renders just below the latest
            assistant bubble so the user can watch the conversation
            move from one model to the other. Hidden whenever no
            multi-AI exchange is in flight. */}
        {multiAiPillText && (
          <div
            data-testid="multi-ai-status-pill"
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full bg-blue-500/10 border border-blue-500/30 text-xs text-blue-700 dark:text-blue-300"
          >
            <span className="inline-flex items-center gap-1">
              <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '0ms' }} />
              <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
              <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
            </span>
            <span>{multiAiPillText}</span>
          </div>
        )}
        {pendingStructuredPicker && (
          <StructuredPicker
            question={pendingStructuredPicker.question}
            options={pendingStructuredPicker.options}
            multiSelect={pendingStructuredPicker.multiSelect}
            onSelect={(label) => {
              setPendingStructuredPicker(null)
              sendMessage(label)
            }}
          />
        )}
        {(peerChatPending || pendingPeerChatText !== null) && (
          <PeerChatTurnsPicker
            pendingId={peerChatPending?.pendingId ?? ''}
            participants={peerChatPending?.participants ?? ['claude', 'gemini']}
            onPick={peerChatPending ? handlePeerChatTurnsPick : handlePreSelectTurns}
          />
        )}
        {inlinePrompt && (
          <InlineTextPrompt
            label={inlinePrompt.label}
            placeholder={inlinePrompt.placeholder}
            prefix={inlinePrompt.prefix}
            onSubmit={(full) => { setInlinePrompt(null); sendMessage(full) }}
            onCancel={() => setInlinePrompt(null)}
          />
        )}
        {planToAnswer[activeTabId] && (
          <PlanBanner
            key={planToAnswer[activeTabId].id}
            plan={planToAnswer[activeTabId].plan}
            onConfirm={() => answerPlan(activeTabId, 'plan_confirm')}
            onCancel={() => answerPlan(activeTabId, 'plan_cancel')}
            onRevise={(comment: string) => answerPlan(activeTabId, 'plan_revise', comment)}
          />
        )}
        <div ref={messagesEndRef} />
      </div>

      {mobileChatLayout && currentPlan?.todos.length ? (
        <PlanCard plan={currentPlan} onOpen={() => openReader('steps')} />
      ) : (historyHydrated || plans[activeTabId]) && !(fullPage && !isCompactViewport) && (
        <LiveTaskPlan key={activeTabId} kind="chat" owner={activeTabId} live={isStreaming} frame={plans[activeTabId]} />
      )}
      </div>
      </div>

      {/* Giphy picker */}
      {showGiphy && !isNativeIos() && !demoMode && (
        <GiphyPicker
          initialSearch={giphyInitialSearch}
          onSelect={(gifUrl) => sendGif(gifUrl)}
          onClose={() => setShowGiphy(false)}
        />
      )}

      {/* Attachment picker */}
      <AttachmentPicker
        open={showAttachmentPicker}
        onSelect={(file) => { setPendingAttachmentForActiveTab(file); setShowAttachmentPicker(false) }}
        onClose={() => setShowAttachmentPicker(false)}
      />
      <input
        ref={imageFileInputRef}
        type="file"
        accept="image/*"
        multiple
        className="hidden"
        aria-hidden="true"
        tabIndex={-1}
        onChange={handleImageFileSelected}
      />

      {/* In-progress banner: shown while one or more agents spawned from
          chat are still running. Disappears automatically when the agent
          finishes and the polling effect appends the completion bubble. */}
      {trackedAgents.length > 0 && (
        <div
          data-testid="agent-running-banner"
          className="mx-3 mt-2 mb-1 flex items-center gap-2 px-3 py-2 rounded-lg bg-blue-500/10 border border-blue-500/25 text-xs text-blue-700 dark:text-blue-300"
        >
          <span className="inline-flex items-center gap-1 shrink-0">
            <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '0ms' }} />
            <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
            <span className="w-1.5 h-1.5 bg-blue-400 rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
          </span>
          <span className="truncate">
            {trackedAgents.length === 1
              ? `${trackedAgents[0].name} is running`
              : `${trackedAgents.length} agents running`}
          </span>
        </div>
      )}

      {historySaveError && (
        <div
          role="status"
          data-testid="chat-history-save-error"
          className="mx-3 mt-2 mb-1 flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-900 dark:text-amber-200"
        >
          <span>Could not save chat history right now. Your messages are still here.</span>
          <button
            type="button"
            onClick={() => setHistorySaveError(false)}
            aria-label="Dismiss save warning"
            className="text-amber-700 dark:text-amber-300 hover:opacity-80 cursor-pointer"
          >
            <Icon name="close" className="text-xs" />
          </button>
        </div>
      )}

      {/* Queued session indicator: shown when this session is waiting for
          another streaming session on the shared socket. */}
      {isQueued && (
        <div
          data-testid="queued-session-indicator"
          className="mx-3 mt-2 mb-1 inline-flex items-center gap-2 rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-800 dark:text-amber-200 self-start"
        >
          <span className="h-2 w-2 rounded-full bg-amber-500 animate-pulse" aria-hidden="true" />
          <span>
            {workingSessionDisplayName
              ? `Waiting for ${workingSessionDisplayName}`
              : 'Waiting for another chat to finish'}
          </span>
        </div>
      )}

      <div className="p-3">
        {/* Reply preview bar */}
        {replyingTo && (
          <div className="flex items-center gap-2 mb-2 px-2">
            <Icon name="reply" className="text-blue-600 dark:text-blue-400 text-sm" />
            <div className="flex-1 min-w-0">
              <ReplyPreview message={findMessage(replyingTo)} />
            </div>
            <button
              onClick={() => setReplyingTo(null)}
              className="p-0.5 text-slate-500 hover:text-white transition-colors"
            >
              <Icon name="close" className="text-sm" />
            </button>
          </div>
        )}

        {/* Pasted or selected image previews */}
        {pendingImages.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2" data-testid="pending-images-preview">
            {pendingImages.map((imgSrc, idx) => (
              <div key={idx} className="relative inline-block">
                <img
                  src={imgSrc}
                  alt={pendingImages.length === 1 ? 'Pasted' : `Pasted ${idx + 1}`}
                  className={`${pendingImages.length === 1 ? 'max-h-32' : 'max-h-24'} rounded-lg border border-slate-200 dark:border-slate-700`}
                />
                <button
                  type="button"
                  onClick={() => setPendingImagesForActiveTab((prev) => prev.filter((_, i) => i !== idx))}
                  aria-label={pendingImages.length === 1 ? 'Remove image' : `Remove image ${idx + 1}`}
                  className="absolute -top-1.5 -right-1.5 w-5 h-5 bg-slate-200 dark:bg-slate-700 hover:bg-red-500 rounded-full flex items-center justify-center transition-colors"
                >
                  <Icon name="close" className="text-xs text-white" />
                </button>
              </div>
            ))}
          </div>
        )}

        {/* Pending attachment chip */}
        {pendingAttachment && (
          <div className="mb-2 inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700" data-testid="pending-attachment-chip">
            <Icon name="attach_file" className="text-slate-600 dark:text-slate-400 text-sm" />
            <span className="text-xs text-slate-700 dark:text-slate-300 truncate max-w-[200px]">{pendingAttachment.name}</span>
            <button
              type="button"
              onClick={() => setPendingAttachmentForActiveTab(null)}
              className="p-0.5 text-slate-500 hover:text-white transition-colors"
              aria-label="Remove attachment"
            >
              <Icon name="close" className="text-xs" />
            </button>
          </div>
        )}

        <SwitchNotice
          key={activeTabId}
          going={sideBySideEnabled ? modelsForAll(chatModels) : [defaultChatModel]}
          answered={[...new Set(messages.filter((m) => m.role === 'assistant' && !m.isError && m.model).map((m) => m.model as string))]}
          onStartFresh={handleNewConversation}
        />

        {/* NEEDLE: removed gray box container around input */}
        <div className="flex flex-col gap-1.5">
          {/* Row 1: provider selector pills + memory pill */}
          <div ref={providerPillsRef} className="flex flex-wrap items-center gap-1.5">
            {chatModels.filter((m) => m.key !== 'codex' || m.state !== 'not_installed').map((m) => {
              const pill = 'shrink-0 px-3 py-1.5 rounded-full border text-xs font-medium transition-all cursor-pointer hover:scale-105'
              const idle = 'bg-slate-100 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:text-slate-800 dark:hover:text-white'
              if (m.key === 'codex' && m.state !== 'ready') {
                return (
                  <a key={m.key} href="/settings" className={`${pill} ${idle}`} data-testid={`chat-pill-${m.key}`} title={`Connect ${m.label} in Settings`}>
                    Connect {m.label}
                  </a>
                )
              }
              const active = !sideBySideEnabled && defaultChatModel === m.key
              return (
                <button
                  key={m.key}
                  type="button"
                  disabled={Boolean(pendingAiConsent)}
                  onClick={() => {
                    if (pendingAiConsent) return
                    setSideBySideEnabled(false)
                    setDefaultChatModel(m.key)
                  }}
                  className={`${pill} ${active ? PILL_COLORS[m.key] ?? PILL_COLORS.claude : idle} disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:scale-100`}
                  title={`Chat with ${m.label} only`}
                  data-testid={`chat-pill-${m.key}`}
                >
                  {m.label}
                </button>
              )
            })}
            <button
              type="button"
              disabled={Boolean(pendingAiConsent)}
              onClick={() => {
                if (pendingAiConsent) return
                setSideBySideEnabled(true)
              }}
              className={`shrink-0 relative px-3 py-1.5 rounded-full border text-xs font-medium transition-all cursor-pointer hover:scale-105 disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:scale-100 ${
                sideBySideEnabled
                  ? 'bg-purple-500/15 border-purple-500/40 text-purple-700 dark:text-purple-300'
                  : 'bg-slate-100 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:text-slate-800 dark:hover:text-white'
              } ${allPillPulse ? 'ring-2 ring-purple-400/70 animate-pulse' : ''}`}
              title={`Send to ${modelsForAll(chatModels).map((k) => describeModel(k)?.label ?? k).join(' and ')} side by side`}
              data-testid="chat-pill-all"
              data-pulse={allPillPulse ? 'true' : undefined}
            >
              All
              {allPillPulse && (
                <span
                  data-testid="chat-pill-all-new-badge"
                  className="absolute -top-1.5 -right-1.5 px-1.5 py-0.5 text-[9px] font-semibold rounded-full bg-purple-500 text-white shadow-md"
                >
                  New
                </span>
              )}
            </button>
            {sideBySideEnabled && (
              <span
                data-testid="chat-all-mode-hint"
                className="text-xs text-purple-700 dark:text-purple-300"
              >
                Asking {allModeLabels.join(', ')} side by side
              </span>
            )}
          </div>
          {activeMemoryNote !== null && (
            <div
              role="status"
              aria-live="polite"
              data-testid="chat-memory-updated-note"
              className="flex items-center gap-2 mb-1.5 px-2.5 py-1 rounded-lg bg-slate-100/80 dark:bg-slate-800/70 border border-slate-200/80 dark:border-slate-700/70 text-[11px] text-slate-600 dark:text-slate-300"
            >
              <span className="truncate min-w-0 flex-1" title={activeMemoryNote || 'Memory updated'}>
                {activeMemoryNote ? `Memory updated: ${activeMemoryNote}` : 'Memory updated'}
              </span>
              {activeMemoryNote && (
                <button
                  type="button"
                  data-testid="chat-memory-undo-btn"
                  onClick={handleUndoMemoryNote}
                  className="shrink-0 font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:underline cursor-pointer"
                >
                  Undo
                </button>
              )}
              <button
                type="button"
                data-testid="chat-memory-manage-btn"
                onClick={() => {
                  setMemoryDrawerInitialTab('memory')
                  setMemoryDrawerPrefill(null)
                  setMemoryDrawerOpen(true)
                }}
                className="shrink-0 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
              >
                Manage
              </button>
              <button
                type="button"
                data-testid="chat-memory-dismiss-btn"
                aria-label="Dismiss memory note"
                onClick={() =>
                  setMemoryNoteByTab((prev) => {
                    if (!(activeTabId in prev)) return prev
                    const next = { ...prev }
                    delete next[activeTabId]
                    return next
                  })
                }
                className="shrink-0 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 cursor-pointer"
              >
                <Icon name="close" className="text-xs" />
              </button>
            </div>
          )}
          {activeDecisionNote !== null && (
            <div
              role="status"
              aria-live="polite"
              data-testid="chat-decision-updated-note"
              className="mb-1.5 px-2.5 py-1 rounded-lg bg-slate-100/80 dark:bg-slate-800/70 border border-slate-200/80 dark:border-slate-700/70 text-[11px] text-slate-600 dark:text-slate-300"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span className="truncate min-w-0 flex-1" title={activeDecisionNote.label}>
                  {activeDecisionNote.label}
                </span>
                {(activeDecisionNote.kind === 'saved' || activeDecisionNote.kind === 'retired') && (
                  <>
                    <button
                      type="button"
                      disabled={activeDecisionNote.busy}
                      data-testid="chat-decision-undo-btn"
                      onClick={() => void handleUndoDecisionNote()}
                      className="shrink-0 font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:underline cursor-pointer disabled:opacity-50"
                    >
                      Undo
                    </button>
                    <button
                      type="button"
                      data-testid="chat-decision-manage-btn"
                      onClick={() => {
                        setMemoryDrawerInitialTab('decisions')
                        setMemoryDrawerPrefill(null)
                        setMemoryDrawerOpen(true)
                      }}
                      className="shrink-0 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
                    >
                      Manage
                    </button>
                  </>
                )}
                {activeDecisionNote.kind === 'ambiguous' && activeDecisionNote.action === 'save' && (
                  <>
                    {activeDecisionNote.matchCount === 1 ? (
                      <button
                        type="button"
                        disabled={activeDecisionNote.busy}
                        data-testid="chat-decision-replace-btn"
                        onClick={() => void handleReplaceDecisionNote()}
                        className="shrink-0 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer disabled:opacity-50"
                      >
                        Replace
                      </button>
                    ) : (
                      <button
                        type="button"
                        data-testid="chat-decision-manage-btn"
                        onClick={() => {
                          setMemoryDrawerInitialTab('decisions')
                          setMemoryDrawerPrefill(null)
                          setMemoryDrawerOpen(true)
                        }}
                        className="shrink-0 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
                      >
                        Manage
                      </button>
                    )}
                    {!activeDecisionNote.exactKeyMatch && Boolean(activeDecisionNote.candidate?.key?.trim()) && (
                      <button
                        type="button"
                        disabled={activeDecisionNote.busy}
                        data-testid="chat-decision-keep-both-btn"
                        onClick={() => void handleKeepBothDecisionNote()}
                        className="shrink-0 font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:underline cursor-pointer disabled:opacity-50"
                      >
                        Keep both
                      </button>
                    )}
                  </>
                )}
                {activeDecisionNote.kind === 'ambiguous' && activeDecisionNote.action === 'retire' && (
                  <>
                    {activeDecisionNote.matchCount === 1 ? (
                      <button
                        type="button"
                        disabled={activeDecisionNote.busy}
                        data-testid="chat-decision-retire-btn"
                        onClick={() => void handleRetireAmbiguousDecisionNote()}
                        className="shrink-0 font-medium text-amber-700 dark:text-amber-300 hover:underline cursor-pointer disabled:opacity-50"
                      >
                        Retire
                      </button>
                    ) : (
                      <button
                        type="button"
                        data-testid="chat-decision-manage-btn"
                        onClick={() => {
                          setMemoryDrawerInitialTab('decisions')
                          setMemoryDrawerPrefill(null)
                          setMemoryDrawerOpen(true)
                        }}
                        className="shrink-0 font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
                      >
                        Manage
                      </button>
                    )}
                  </>
                )}
                <button
                  type="button"
                  data-testid="chat-decision-dismiss-btn"
                  aria-label="Dismiss decision note"
                  onClick={() => clearDecisionNoteForTab(activeTabId)}
                  className="shrink-0 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 cursor-pointer"
                >
                  <Icon name="close" className="text-xs" />
                </button>
              </div>
              {activeDecisionNote.error && (
                <p
                  data-testid="chat-decision-error"
                  className="mt-0.5 text-[10px] text-red-600 dark:text-red-400 truncate"
                >
                  {activeDecisionNote.error}
                </p>
              )}
            </div>
          )}
          {/* UAT item 11: messages typed while a turn is streaming queue up and
              send in order when it finishes. Show them so it feels like Claude
              Code / Gemini CLI rather than silently swallowing the input. */}
          {queuedMessages.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 mb-2" data-testid="chat-queued-messages">
              <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">
                Queued ({queuedMessages.length}){queuePausedByTab[activeTabId] ? ' (paused)' : ''}:
              </span>
              {queuePausedByTab[activeTabId] && (
                <button
                  type="button"
                  data-testid="resume-queued-messages"
                  onClick={() => {
                    delete queuePausedByTabRef.current[activeTabId]
                    setQueuePausedByTab((prev) => ({ ...prev, [activeTabId]: false }))
                  }}
                  className="px-2 py-0.5 rounded-md bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-900 dark:text-amber-200 text-[11px] font-medium cursor-pointer"
                >
                  Resume queue
                </button>
              )}
              {queuedMessages.map((m, i) => {
                const entryId = m.id ?? `queued-${i}`
                return (
                  <div
                    key={entryId}
                    title={m.note ?? m.text}
                    className="inline-flex flex-wrap items-center gap-1 px-2 py-1 rounded-lg bg-blue-500/10 text-blue-700 dark:text-blue-300 text-[11px]"
                  >
                    <Icon name="schedule" className="text-[13px]" />
                    {m.images.length > 0 && <Icon name="image" className="text-[13px]" />}
                    {(
                      <>
                        <span className="truncate max-w-[180px]">
                          {m.note ??
                            (m.text.trim() ||
                              (m.images.length > 1
                                ? `${m.images.length} pictures`
                                : m.images.length === 1
                                  ? 'Picture'
                                  : 'Attachment'))}
                        </span>
                        {!m.note && (
                          <span className="inline-flex items-center gap-0.5 ml-1">
                            <button
                              type="button"
                              aria-label="Edit queued message"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleStartEditQueued(entryId)
                              }}
                              className="p-0.5 rounded hover:bg-blue-500/20 cursor-pointer"
                            >
                              <Icon name="edit" className="text-[12px]" />
                            </button>
                            {i > 0 && (
                              <button
                                type="button"
                                aria-label="Move up"
                                onClick={() => handleMoveQueued(entryId, -1)}
                                className="p-0.5 rounded hover:bg-blue-500/20 cursor-pointer"
                              >
                                <Icon name="arrow_upward" className="text-[12px]" />
                              </button>
                            )}
                            {i < queuedMessages.length - 1 && (
                              <button
                                type="button"
                                aria-label="Move down"
                                onClick={() => handleMoveQueued(entryId, 1)}
                                className="p-0.5 rounded hover:bg-blue-500/20 cursor-pointer"
                              >
                                <Icon name="arrow_downward" className="text-[12px]" />
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleSendQueuedNow(entryId)}
                              className="px-1.5 py-0.5 rounded bg-blue-600/15 hover:bg-blue-600/25 font-medium cursor-pointer"
                            >
                              Send now
                            </button>
                            <button
                              type="button"
                              aria-label="Remove queued message"
                              onClick={() => handleRemoveQueued(entryId)}
                              className="p-0.5 rounded hover:bg-red-500/20 hover:text-red-600 cursor-pointer"
                            >
                              <Icon name="close" className="text-[12px]" />
                            </button>
                          </span>
                        )}
                      </>
                    )}
                  </div>
                )
              })}
            </div>
          )}
          {pendingAiConsent && (
            <div
              role="dialog"
              aria-label="Third-party AI data sharing consent"
              data-testid="ai-provider-consent-prompt"
              className="mb-2 rounded-xl border border-amber-300 dark:border-amber-700/80 bg-amber-50/95 dark:bg-amber-950/60 p-3 text-xs text-slate-800 dark:text-slate-100 shadow-sm"
            >
              <div className="font-semibold text-slate-900 dark:text-white mb-1">
                Send chats to {formatConsentCompanyList(pendingAiConsent.providers)}?
              </div>
              <p className="text-slate-700 dark:text-slate-300 leading-relaxed">
                {pendingAiConsent.providers.length === 1
                  ? `Sending messages with ${pendingAiConsent.providers[0].assistantLabel} sends your chat text and any attached context to ${pendingAiConsent.providers[0].companyName} so they can generate a reply.`
                  : `Sending messages in this mode sends your chat text and any attached context to ${formatConsentCompanyList(pendingAiConsent.providers)} so they can generate replies.`}
              </p>
              <div className="mt-2.5 flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={handleAiConsentCancel}
                  data-testid="ai-consent-cancel"
                  className="px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 font-medium transition-colors cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleAiConsentContinue}
                  data-testid="ai-consent-continue"
                  className="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold transition-colors cursor-pointer"
                >
                  Continue
                </button>
              </div>
            </div>
          )}
          {/* Row 2: stacked composer card (full-width input above action toolbar) */}
          <div
            data-testid="chat-composer"
            onDragOver={handleComposerDragOver}
            onDrop={handleComposerDrop}
            className="relative rounded-3xl lg:rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 focus-within:ring-2 focus-within:ring-blue-500/50 transition-shadow"
          >
            {mobileChatLayout && <button type="button" aria-label="Chat tools" aria-expanded={mobileTools}
              className="absolute left-1.5 top-1.5 z-10 inline-flex h-11 w-11 items-center justify-center rounded-full text-slate-700 dark:text-white"
              onClick={() => setMobileTools(!mobileTools)}><Icon name={mobileTools ? 'close' : 'add'} /></button>}
            <div className="relative w-full">
              <TackAutocomplete inputValue={input} onSelect={(s) => setInput(s)} keyHandlerRef={tackKeyHandlerRef} />
              {slashQuery !== null && visibleSlashCommands.length > 0 && (
                <SlashCommandPopover
                  commands={visibleSlashCommands}
                  onSelect={(cmd) => {
                    setInput(prev => prev.replace(/(^|\s)\/\w*$/, ''))
                    setSlashQuery(null)
                    cmd.trigger()
                  }}
                />
              )}
              <textarea
                ref={inputRef}
                rows={1}
                data-testid="chat-input"
                value={input}
                onChange={(e) => handleInputChange(e.target.value)}
                onKeyDown={handleInputKeyDown}
                onPaste={handlePaste}
                className="w-full block bg-transparent max-lg:px-14 max-lg:pt-4 px-3.5 pt-3 pb-1.5 min-h-[56px] max-h-[160px] overflow-y-auto resize-none leading-5 text-[16px] lg:text-sm text-slate-700 dark:text-slate-100 placeholder:text-slate-400 outline-none"
                placeholder={
                  replyingTo
                    ? 'Type your reply...'
                    : sideBySideEnabled
                      ? `Ask ${allModeLabels.join(', ')} side by side...`
                      : mobileChatLayout ? 'Ask or steer...' : 'Type / for commands, or just start chatting.'
                }
              />
            </div>
            <div
              data-testid="chat-composer-toolbar"
              className={mobileChatLayout && !mobileTools ? "" : "flex flex-wrap items-center justify-between gap-x-1.5 gap-y-1.5 px-2 pb-2 pt-1"}
            >
              {(!mobileChatLayout || mobileTools) && <>
              <div className="flex items-center gap-0.5 shrink-0">
                {!isNativeIos() && !demoMode && (
                  <button
                    type="button"
                    onClick={() => { setShowGiphy(!showGiphy); setGiphyInitialSearch('') }}
                    className={`p-1.5 transition-colors rounded-lg ${showGiphy ? 'text-blue-600 dark:text-blue-400 bg-blue-500/10' : 'text-slate-500 dark:text-slate-300 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800'}`}
                    aria-label="Search GIFs"
                    title="Search GIFs"
                  >
                    <Icon name="gif_box" className="text-lg" />
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setShowAttachmentPicker(true)}
                  className={`p-1.5 transition-colors rounded-lg ${pendingAttachment ? 'text-pink-600 dark:text-pink-400 bg-pink-500/10' : 'text-slate-500 dark:text-slate-300 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800'}`}
                  aria-label="Attach a file"
                  title="Attach a file"
                  data-testid="attach-btn"
                >
                  <Icon name="attach_file" className="text-lg" />
                </button>
                <button
                  type="button"
                  onClick={() => imageFileInputRef.current?.click()}
                  className={`p-1.5 transition-colors rounded-lg ${pendingImages.length > 0 ? 'text-blue-600 dark:text-blue-400 bg-blue-500/10' : 'text-slate-500 dark:text-slate-300 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800'}`}
                  aria-label="Add images"
                  title="Add images"
                  data-testid="image-upload-btn"
                >
                  <Icon name="add_photo_alternate" className="text-lg" />
                </button>
                {speechSupported && !isNativeIos() && (
                  <button
                    type="button"
                    onClick={toggleSpeech}
                    className={`p-1.5 transition-colors rounded-lg ${isListening ? 'text-red-600 dark:text-red-400 bg-red-500/10 animate-pulse' : 'text-slate-500 dark:text-slate-300 hover:text-slate-700 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800'}`}
                    aria-label={isListening ? 'Stop voice input' : 'Voice input'}
                    title={isListening ? 'Stop listening' : 'Voice input'}
                  >
                    <Icon name="mic" className="text-lg" />
                  </button>
                )}
                {/* →1454: Ask running agent for status update */}
                {runningAgentsList.length > 0 && (
                  <button
                    type="button"
                    data-testid="status-check-btn"
                    onClick={handleStatusCheck}
                    className="p-1.5 transition-colors rounded-lg text-slate-500 dark:text-slate-300 hover:text-emerald-700 dark:hover:text-emerald-400 hover:bg-emerald-500/10"
                    aria-label="Ask running agent for status update"
                    title="Ask running agent for status update"
                  >
                    <Icon name="forum" className="text-lg" />
                  </button>
                )}
              </div>
              <div ref={modelPickerContainerRef} className="ml-auto flex items-center gap-1.5 min-w-0 max-w-full">
                <ChatModelPicker
                  provider={defaultChatModel}
                  hidden={sideBySideEnabled}
                  selectedModelId={
                    defaultChatModel === 'claude'
                      ? effectiveClaudeModelId
                      : (selectedModels[defaultChatModel] ?? '')
                  }
                  onSelectModel={handleSelectModel}
                  claudePathway={effectiveClaudePathway}
                  onSelectClaudePathway={handleSetClaudePathway}
                  geminiPathway={geminiPathway}
                  onSelectGeminiPathway={handleSetGeminiPathway}
                  align="right"
                  persistChoice={!(defaultChatModel === 'claude' && activeTabId in tabClaudePathwayOverride)}
                />
              </div>
              </>}
              <div className="flex items-center gap-1 max-lg:absolute max-lg:right-1 max-lg:top-1 max-lg:[&_button]:h-11 max-lg:[&_button]:w-11 max-lg:[&_button]:rounded-full">
                {isStreaming && (!mobileChatLayout || !(input.trim() || pendingImages.length || pendingAttachment)) && (
                  <button
                    type="button"
                    onClick={handleStopStreaming}
                    aria-label="Stop response"
                    title="Stop response"
                    data-testid="chat-stop-btn"
                    className="h-8 min-w-9 px-2 sm:px-3 pointer-coarse:h-11 pointer-coarse:min-w-11 flex items-center justify-center gap-1 bg-red-600 hover:bg-red-700 text-white text-xs font-semibold rounded-lg transition-colors cursor-pointer shrink-0"
                  >
                    <Icon name="stop_circle" className="text-base" />
                    <span className="hidden sm:inline">Stop</span>
                  </button>
                )}
                {(!isStreaming || input.trim() || pendingImages.length > 0 || pendingAttachment) && (
                  <button
                    type="button"
                    onClick={handleSend}
                    disabled={!input.trim() && pendingImages.length === 0 && !pendingAttachment}
                    aria-label={isStreaming ? 'Send next' : 'Send message'}
                    title={isStreaming ? 'Send when this reply finishes' : 'Send message'}
                    data-testid="chat-send-btn"
                    className="w-9 h-8 pointer-coarse:w-11 pointer-coarse:h-11 flex items-center justify-center bg-blue-500 hover:bg-blue-600 text-white rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
                  >
                    <Icon name="send" className="text-base" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
        {/* →1733 Live status: elapsed time + running token count while streaming */}
        {(isStreaming || placeholderAwaitingServer) && liveElapsedSec !== null && (
          <div
            data-testid="chat-live-status"
            className="mt-1 text-[11px] text-slate-500 dark:text-slate-400 tabular-nums"
          >
            {formatElapsed(liveElapsedSec)}{liveStreamedChars > 0 ? ` · ${formatTokenCount(Math.ceil(liveStreamedChars / 4))}` : ''}
          </div>
        )}

        {/* Tiny indicator showing which pathway is powering the response.
            Uses plain language so a non-engineer sees at a glance whether
            the chat is using the Claude subscription or the Anthropic key. */}
        {activeBackend && (
          <div
            data-testid="chat-backend-indicator"
            className="mt-1.5 text-[11px] text-slate-500 dark:text-slate-400"
          >
            {activeBackend.label}
          </div>
        )}
        {/* Cache hit ratio for the last completed turn.
            "Reused X% from memory" tells a non-engineer what prompt caching is doing.
            Hidden on the first turn and on non-caching backends. */}
        {lastCacheRatio !== null && (
          <div
            data-testid="chat-cache-ratio"
            className="mt-0.5 text-[11px] text-slate-600 dark:text-slate-400"
          >
            Reused {lastCacheRatio}% from memory
          </div>
        )}
      </div>
            </>
          )}
        </div>
        {(fullPage || mobileChatLayout) && workspaceOpen && (
          isCompactViewport ? (
            <div
              data-testid="chat-workspace-mobile-overlay"
              role="dialog"
              aria-modal="true"
              aria-label="Steps & Files"
              onKeyDown={e => { if (e.key === 'Escape') closeReader() }}
              className="lg:hidden fixed inset-0 z-50 flex min-h-0 bg-slate-50 dark:bg-slate-900"
            >
              <ChatWorkspacePane
                mobileReader={{ backLabel: 'Back to files' }}
                open={workspaceOpen}
                onClose={closeReader}
                width={Math.max(280, viewportWidth - 6)}
                minWidth={WORKSPACE_MIN_WIDTH}
                maxWidth={WORKSPACE_MAX_WIDTH}
                onResizeWidth={handleWorkspaceWidthChange}
                onResetWidth={() => handleWorkspaceWidthChange(WORKSPACE_DEFAULT_WIDTH)}
                hasSteps={Boolean(currentPlan?.todos.length)}
                stepsNode={
                  currentPlan ? <TodoListPanel {...currentPlan} initiallyOpen /> :
                  !selectedExternalChat && historyHydrated ? (
                    <LiveTaskPlan
                      key={activeTabId}
                      kind="chat"
                      owner={activeTabId}
                      live={isStreaming}
                      frame={plans[activeTabId]}
                    />
                  ) : null
                }
                tabs={workspaceTabs}
                activeTabId={workspaceActiveTabId}
                onSelectTab={setWorkspaceActiveTabId}
                onCloseTab={handleCloseWorkspaceTab}
              />
            </div>
          ) : (
            <div className="hidden lg:flex min-h-0 shrink-0">
              <ChatWorkspacePane
                open={workspaceOpen}
                onClose={() => {
                  setWorkspaceOpen(false)
                  safeChatLsSet('myos-chat-workspace-open', 'false')
                }}
                width={workspaceWidth}
                minWidth={WORKSPACE_MIN_WIDTH}
                maxWidth={WORKSPACE_MAX_WIDTH}
                onResizeWidth={handleWorkspaceWidthChange}
                onResetWidth={() => handleWorkspaceWidthChange(WORKSPACE_DEFAULT_WIDTH)}
                hasSteps={Boolean(currentPlan?.todos.length)}
                stepsNode={
                  currentPlan ? <TodoListPanel {...currentPlan} initiallyOpen /> :
                  !selectedExternalChat && historyHydrated ? (
                    <LiveTaskPlan
                      key={activeTabId}
                      kind="chat"
                      owner={activeTabId}
                      live={isStreaming}
                      frame={plans[activeTabId]}
                    />
                  ) : null
                }
                tabs={workspaceTabs}
                activeTabId={workspaceActiveTabId}
                onSelectTab={setWorkspaceActiveTabId}
                onCloseTab={handleCloseWorkspaceTab}
              />
            </div>
          )
        )}
      </div>
      <ConfirmModal {...confirmProps} />
      {memoryDrawerOpen && (
        <MemoryDrawer
          open={memoryDrawerOpen}
          initialTab={memoryDrawerInitialTab}
          prefillDecision={memoryDrawerPrefill}
          onClose={() => {
            setMemoryDrawerOpen(false)
            setMemoryDrawerPrefill(null)
          }}
        />
      )}
      {/* Needle (task) quick-add modal triggered by /needle slash command */}
      <QuickAddTaskModal open={showNeedleModal} onClose={() => setShowNeedleModal(false)} />
      {/* Spec wizard modal triggered by /spec slash command */}
      {showSpecWizard && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Create spec wizard"
          data-testid="spec-wizard-dialog"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowSpecWizard(false)
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
        >
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl w-full max-w-2xl shadow-2xl overflow-y-auto max-h-[90vh]">
            <SpecWizard
              onComplete={(path) => {
                setShowSpecWizard(false)
                commandCtx.addSystemMessage(`Spec created at ${path}`)
              }}
              onCancel={() => setShowSpecWizard(false)}
            />
          </div>
        </div>
      )}
    </div>
  )
}

export default ChatPanel
