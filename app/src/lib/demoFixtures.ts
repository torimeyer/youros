import { AGENT_LINEUP } from '../data/agentLineup'
import type { AgentInfo } from './agentUtils'
import type { ChatModel } from './chatModels'
import type { Task } from './tasks'
import type { Notification } from '../stores/notificationsStore'
import type { ReviewDiffResponse, ReviewRecord } from '../components/ReviewGate'
import type { WebhookRule } from '../components/WebhookTriggersPanel'
import type { SecretProxyRule } from '../components/SecretProxyPanel'
import type {
  ModelLimitSnapshot,
  ModelLimitWindow,
  ModelLimitsResponse,
  QuotaWindowSnapshot,
} from '../pages/usage/types'
import { demoLiveChatPage, demoLiveChats } from './demoLiveChats'

// Tiny valid 1x1 PNG data URLs embedded directly so Demo Mode never makes network image requests.
const DEMO_PREVIEW_DESKTOP_PNG =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
const DEMO_PREVIEW_MOBILE_PNG =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='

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

export interface DemoPlan {
  filename: string
  path: string
  title: string
  modified_at: string
  plan_type: 'repo_plan' | 'task_plan'
  repo_name: string | null
  already_tracked_spec_id: string | null
  task_id?: string | null
  body: string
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

interface DemoLockItem {
  name: string
  holder: string
  created_at: string
  lock_name: string
  held_by_session: string
  started_at: string | null
  paths: string[]
  resource: string
  path: string
  label: string
}

interface DemoTranscriptMessage {
  role: 'user' | 'assistant'
  text: string
  tool_uses?: string[]
  timestamp: string
}

interface DemoTranscript {
  session_id: string
  name: string
  friendly_title: string
  friendly_preview: string
  repo: string
  project: string
  cwd: string
  started_at: string
  started_at_iso: string
  kind: string
  entrypoint: string
  first_message: string
  message_counts: { user: number; assistant: number; tool_calls: number }
  file_size_bytes: number
  messages: DemoTranscriptMessage[]
}

type DemoTask = Task & {
  blocks?: string[]
  depends_on?: string[]
  unblocks?: number
}

interface DemoDecisionRecord {
  id: string
  key: string
  normalized_key: string
  value: string
  reason?: string
  status: 'active' | 'superseded' | 'retired'
  pinned?: boolean
  revision?: number
  source_provider?: string
  timestamp: string
  superseded_at?: string
  superseded_by?: string
}

interface DemoWorkspaceState {
  nextTaskSeq: number
  nextMemorySeq: number
  nextDecisionSeq: number
  nextApprovalSeq: number
  nextWebhookSeq: number
  nextSecretRuleSeq: number
  nextSpecSeq: number
  briefingDismissed: boolean
  wrapupDismissed: boolean
  localSources: {
    claude_history: boolean
    codex_history: boolean
    gemini_history: boolean
  }
  locks: DemoLockItem[]
  transcripts: DemoTranscript[]
  settings: Record<string, unknown>
  tasks: DemoTask[]
  agents: AgentInfo[]
  reviews: Record<string, ReviewRecord>
  reviewDiffs: Record<string, ReviewDiffResponse>
  webhooks: WebhookRule[]
  secretProxyRules: SecretProxyRule[]
  specs: DemoSpec[]
  localPlans: DemoPlan[]
  taskPlans: DemoPlan[]
  memories: DemoMemoryItem[]
  removedMemories: DemoMemoryItem[]
  decisions: {
    active: DemoDecisionRecord[]
    superseded: DemoDecisionRecord[]
    retired: DemoDecisionRecord[]
  }
  cliLinks: Record<
    'CLAUDE.md' | 'AGENTS.md' | 'GEMINI.md',
    { exists: boolean; linked: boolean; managed_linked: boolean }
  >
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

function formatDemoUtcTimestamp(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`
}

function isoAgo(minutesAgo: number, nowMs = Date.now()): string {
  return new Date(nowMs - minutesAgo * 60_000).toISOString()
}

function todayDateKey(nowMs = Date.now()): string {
  return new Date(nowMs).toISOString().slice(0, 10)
}

function createInitialState(): DemoWorkspaceState {
  const nowMs = Date.now()
  const nowIso = new Date(nowMs).toISOString()
  const twoHoursAgo = new Date(nowMs - 2 * 60 * 60 * 1000)
  const oneDayAgo = new Date(nowMs - 26 * 60 * 60 * 1000)
  const threeDaysAgo = new Date(nowMs - 72 * 60 * 60 * 1000)
  return {
    nextTaskSeq: 5,
    nextMemorySeq: 4,
    nextDecisionSeq: 4,
    nextApprovalSeq: 2,
    nextWebhookSeq: 3,
    nextSecretRuleSeq: 2,
    nextSpecSeq: 3,
    briefingDismissed: false,
    wrapupDismissed: false,
    localSources: {
      claude_history: true,
      codex_history: true,
      gemini_history: true,
    },
    locks: [
      {
        name: 'KeyboardPreview.tsx (keyboard-preview)',
        holder: 'keyboard-preview-ui',
        created_at: isoAgo(12, nowMs),
        lock_name: 'KeyboardPreview.tsx (keyboard-preview)',
        held_by_session: 'keyboard-preview-ui',
        started_at: isoAgo(12, nowMs),
        paths: ['src/keyboard/KeyboardPreview.tsx'],
        resource: 'src/keyboard/KeyboardPreview.tsx',
        path: 'src/keyboard/KeyboardPreview.tsx',
        label: 'KeyboardPreview.tsx (keyboard-preview)',
      },
    ],
    transcripts: [
      {
        session_id: 'demo-transcript-1',
        name: 'KeyCraft 65 keyboard studio',
        friendly_title: 'KeyCraft 65 keyboard studio',
        friendly_preview:
          'Built the staggered 68-key 65% keyboard preview, plate engraving input, and handed off to Codex without repeating project context.',
        repo: 'keycraft-65',
        project: 'keycraft-65',
        cwd: '/demo/keycraft-65',
        started_at: formatDemoUtcTimestamp(twoHoursAgo),
        started_at_iso: twoHoursAgo.toISOString(),
        kind: 'chat',
        entrypoint: 'yourOS Chat',
        first_message:
          'Build the KeyCraft 65 custom mechanical keyboard studio with 4 anodized cases, 4 PBT colorways, 3 switch options, and live brass plate engraving.',
        message_counts: { user: 2, assistant: 2, tool_calls: 3 },
        file_size_bytes: 18420,
        messages: [
          {
            role: 'user',
            text: 'Build the KeyCraft 65 custom mechanical keyboard studio with 4 anodized cases, 4 PBT colorways, 3 switch options, and live brass plate engraving.',
            timestamp: formatDemoUtcTimestamp(twoHoursAgo),
          },
          {
            role: 'assistant',
            text: 'I built the staggered 68-key 65% keyboard preview, case/colorway/switch pickers, and custom brass plate engraving for KeyCraft 65. The full checklist is saved in plans/keycraft-65-studio-plan.md.',
            tool_uses: ['list_tasks', 'read_file(plans/keycraft-65-studio-plan.md)'],
            timestamp: formatDemoUtcTimestamp(twoHoursAgo),
          },
          {
            role: 'user',
            text: 'Lock the keyboard preview component while we finish the centralized 48-combination pricing check and tests.',
            timestamp: formatDemoUtcTimestamp(twoHoursAgo),
          },
          {
            role: 'assistant',
            text: 'Done. `src/keyboard/KeyboardPreview.tsx` is locked under `keyboard-preview-ui` until the final approval is complete.',
            tool_uses: ['acquire_lock(src/keyboard/KeyboardPreview.tsx)'],
            timestamp: formatDemoUtcTimestamp(twoHoursAgo),
          },
        ],
      },
      {
        session_id: 'demo-transcript-2',
        name: 'Colorway surcharge & plate reset fix',
        friendly_title: 'Colorway surcharge & plate reset fix',
        friendly_preview:
          'Codex caught applyColorway() wiping plateLabel and bypassing calculateTotal() across 48 build combinations.',
        repo: 'keycraft-65',
        project: 'keycraft-65',
        cwd: '/demo/keycraft-65',
        started_at: formatDemoUtcTimestamp(oneDayAgo),
        started_at_iso: oneDayAgo.toISOString(),
        kind: 'agent',
        entrypoint: 'Background agent',
        first_message:
          'Review the KeyCraft 65 configurator pricing logic across all 48 case, colorway, and switch combinations and confirm unit tests pass.',
        message_counts: { user: 2, assistant: 2, tool_calls: 2 },
        file_size_bytes: 14110,
        messages: [
          {
            role: 'user',
            text: 'Review the KeyCraft 65 configurator pricing logic across all 48 case, colorway, and switch combinations and confirm unit tests pass.',
            timestamp: formatDemoUtcTimestamp(oneDayAgo),
          },
          {
            role: 'assistant',
            text: 'Caught a state-reset bug in `src/keyboard/configurator.ts`: `applyColorway()` returned `{ ...preset, total: BASE_PRICE + preset.price }`, wiping `plateLabel` and bypassing `calculateTotal()`, which dropped Anodized Silver (+$20) and Silent Tactile (+$10) surcharges. Updated it to preserve `state` and call `calculateTotal(next)` with all 48 combination tests passing.',
            tool_uses: ['search_code(applyColorway)', 'run_tests(configurator)'],
            timestamp: formatDemoUtcTimestamp(oneDayAgo),
          },
          {
            role: 'user',
            text: 'Great, update the configurator task so we know all 48 build combinations are verified.',
            timestamp: formatDemoUtcTimestamp(oneDayAgo),
          },
          {
            role: 'assistant',
            text: 'Updated task `T-2` with the centralized `calculateTotal()` fix and 48/48 passing combination test results.',
            timestamp: formatDemoUtcTimestamp(oneDayAgo),
          },
        ],
      },
      {
        session_id: 'demo-transcript-3',
        name: 'Keycap legend WCAG contrast audit',
        friendly_title: 'Keycap legend WCAG contrast audit',
        friendly_preview:
          'Verified >= 10.9:1 key-legend contrast and 44px swatch tap targets across all four PBT colorways.',
        repo: 'keycraft-65',
        project: 'keycraft-65',
        cwd: '/demo/keycraft-65',
        started_at: formatDemoUtcTimestamp(threeDaysAgo),
        started_at_iso: threeDaysAgo.toISOString(),
        kind: 'chat',
        entrypoint: 'yourOS Chat',
        first_message:
          'Audit KeyCraft 65 keycap legend contrast across Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige, and confirm 390px phone swatch tap targets.',
        message_counts: { user: 2, assistant: 2, tool_calls: 1 },
        file_size_bytes: 11280,
        messages: [
          {
            role: 'user',
            text: 'Audit KeyCraft 65 keycap legend contrast across Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige, and confirm 390px phone swatch tap targets.',
            timestamp: formatDemoUtcTimestamp(threeDaysAgo),
          },
          {
            role: 'assistant',
            text: 'Checked Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige. All four colorways maintain >= 10.9:1 WCAG key-legend contrast, and swatch controls hit 44px height on 390px phone screens.',
            tool_uses: ['read_file(docs/spec/keycraft-65-keyboard-studio.md)'],
            timestamp: formatDemoUtcTimestamp(threeDaysAgo),
          },
          {
            role: 'user',
            text: 'Keep muted-by-default switch sound previews saved in our build guidelines.',
            timestamp: formatDemoUtcTimestamp(threeDaysAgo),
          },
          {
            role: 'assistant',
            text: 'Saved that preference in workspace memory and updated the switch sound preview guide.',
            timestamp: formatDemoUtcTimestamp(threeDaysAgo),
          },
        ],
      },
    ],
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
      review_gate_enabled: true,
      review_gate_reviewer: 'codex',
      review_gate_max_revisions: 2,
      review_gate_visual_preview_enabled: true,
      review_gate_preview_url: 'http://127.0.0.1:5173',
      demo_mode: true,
    },
    tasks: [
      {
        id: 'T-1',
        title: 'Build KeyCraft 65 staggered 68-key keyboard preview UI',
        status: 'open',
        priority: 'P0',
        created_at: isoAgo(48 * 60, nowMs),
        description: 'Render 65% staggered layout (1u to 6.25u keys, arrow cluster, nav column), case/colorway/switch swatches, and live brass plate engraving.',
        tags: ['keyboard', 'ui'],
        label_ids: [],
        blocks: ['T-3'],
        unblocks: 1,
        clear_to_build: true,
      },
      {
        id: 'T-2',
        title: 'Preserve plateLabel and surcharges in applyColorway()',
        status: 'open',
        priority: 'P0',
        created_at: isoAgo(26 * 60, nowMs),
        description: 'Route colorway changes through centralized calculateTotal(next) in src/keyboard/configurator.ts so Anodized Silver (+$20) and Silent Tactile (+$10) surcharges never drop.',
        tags: ['pricing', 'configurator'],
        label_ids: [],
        blocks: ['T-3'],
        unblocks: 1,
        clear_to_build: true,
      },
      {
        id: 'T-3',
        title: 'Verify all 48 keyboard combinations and >= 10.9:1 legend contrast',
        status: 'open',
        priority: 'P1',
        created_at: isoAgo(5 * 60, nowMs),
        description: 'Run 4 x 4 x 3 case/colorway/switch mutation-order pricing tests and verify 44px swatch tap targets at 390px.',
        tags: ['tests'],
        label_ids: [],
        depends_on: ['T-1', 'T-2'],
        clear_to_build: true,
      },
      {
        id: 'T-4',
        title: 'Publish Switch Sound & Plate Engraving Guide',
        status: 'closed',
        priority: 'P2',
        created_at: isoAgo(72 * 60, nowMs),
        closed_at: isoAgo(120, nowMs),
        closed_reason: 'Completed',
        description: 'Verified Tactile, Linear, and Silent Tactile acoustic specs plus brass plate engraving character limits.',
        tags: ['hardware'],
        label_ids: [],
        clear_to_build: true,
      },
    ],
    agents: [
      {
        name: 'keyboard-preview-ui',
        status: 'running',
        source: 'user',
        model: 'claude-sonnet',
        pid: 41204,
        spawned_at: isoAgo(12, nowMs),
        last_heartbeat_at: nowIso,
        tokens_used: 14200,
        token_limit: 100000,
        token_usage_pct: 14,
        task: 'Build KeyCraft 65 68-key preview and plate engraving',
        description: 'Build KeyCraft 65 68-key preview and plate engraving',
        current_step: 'Waiting for approval to commit the keyboard studio preview and calculateTotal() fix',
      },
      {
        name: 'pricing-contrast-guard',
        status: 'running',
        source: 'user',
        model: 'claude-sonnet',
        pid: 41219,
        spawned_at: isoAgo(9, nowMs),
        last_heartbeat_at: nowIso,
        tokens_used: 9600,
        token_limit: 100000,
        token_usage_pct: 10,
        task: 'Verify 48-combination pricing and legend contrast',
        description: 'Verify 48-combination pricing and legend contrast',
        current_step: 'Running 48/48 case, colorway, and switch mutation-order tests on src/keyboard/configurator.ts',
      },
      {
        name: 'codex-pricing-review',
        status: 'completed',
        source: 'user',
        model: 'codex',
        spawned_at: isoAgo(32, nowMs),
        last_heartbeat_at: isoAgo(24, nowMs),
        tokens_used: 8900,
        token_limit: 100000,
        token_usage_pct: 9,
        badge: 'clean',
        task: 'Independent Codex review of KeyCraft 65 configurator',
        description: 'Independent Codex review of KeyCraft 65 configurator',
        actionable_doc:
          'Caught applyColorway() replacing build state with { ...preset, total: BASE_PRICE + preset.price }, wiping plateLabel and dropping case (+$20) and switch (+$10) surcharges. Verified centralized calculateTotal(next) fix and all 48 combination tests pass.',
      },
      {
        name: 'legend-contrast-audit',
        status: 'completed',
        source: 'user',
        model: 'gemini-2.5-pro',
        spawned_at: isoAgo(80, nowMs),
        last_heartbeat_at: isoAgo(74, nowMs),
        tokens_used: 6400,
        token_limit: 100000,
        token_usage_pct: 6,
        badge: 'clean',
        task: 'Review 390px mobile swatches and key-legend contrast',
        description: 'Review 390px mobile swatches and key-legend contrast',
        actionable_doc:
          'Flagged colorway and switch swatch tap targets (36px -> 44px) on 390px phones, then confirmed >= 10.9:1 key-legend contrast across Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige with zero layout issues.',
      },
    ],
    reviews: {
      'keyboard-preview-ui': {
        id: 'demo-review-1',
        repo_path: '/demo/keycraft-65',
        branch_name: 'feat/keycraft-65-keyboard-studio',
        task_id: 'T-2',
        spec_path: 'docs/spec/keycraft-65-keyboard-studio.md',
        state: 'needs_you',
        reason: 'Approve committing KeyCraft 65 keyboard studio with Codex and Gemini review fixes?',
        revisions_used: 1,
        max_revisions: 2,
        reviewer_runtime: 'codex',
        builder_runtime: 'claude',
        same_provider: false,
        rounds: [
          {
            head_sha: '9988776655443322',
            merge_base_sha: '8877665544332211',
            builder_agent: 'keyboard-preview-ui',
            reviewer_runtime: 'codex',
            requirements_hash: 'demo-req-hash-1',
            requirements: [
              {
                id: 'req-1',
                text: 'Render 68-key staggered 65% keyboard preview with live brass plate engraving',
                result: 'met',
                evidence: 'src/keyboard/KeyboardPreview.tsx:24',
              },
              {
                id: 'req-2',
                text: 'Preserve plateLabel and case/switch surcharges across all 48 (4 x 4 x 3) combinations',
                result: 'not_met',
                evidence: 'src/keyboard/configurator.ts:38',
              },
              {
                id: 'req-3',
                text: 'Mobile swatch tap targets (44px) and >= 10.9:1 legend contrast pass 390px phone checks',
                result: 'not_met',
                evidence: 'src/keyboard/KeyboardPreview.tsx:58',
              },
            ],
            findings: [
              {
                blocking: true,
                file: 'src/keyboard/configurator.ts',
                line: 38,
                message:
                  'Codex: applyColorway() returned { ...preset, total: BASE_PRICE + preset.price }, wiping plateLabel and bypassing calculateTotal() so Anodized Silver (+$20) and Silent Tactile (+$10) surcharges dropped.',
              },
              {
                blocking: true,
                file: 'src/keyboard/KeyboardPreview.tsx',
                line: 58,
                message:
                  'Gemini: Colorway and switch swatch tap targets are 36px (< 44px) on 390px phones; raise to 44px while preserving >= 10.9:1 key-legend contrast.',
              },
            ],
            outcome: 'changes_needed',
            reason:
              'Codex caught applyColorway() wiping plateLabel and bypassing calculateTotal(), and Gemini flagged 36px mobile swatch tap targets.',
            created_at: isoAgo(18, nowMs),
            previews: [],
            preview_status: 'captured',
          },
          {
            head_sha: 'a1b2c3d4e5f67890',
            merge_base_sha: '8877665544332211',
            builder_agent: 'keyboard-preview-ui',
            reviewer_runtime: 'codex',
            requirements_hash: 'demo-req-hash-2',
            requirements: [
              {
                id: 'req-1',
                text: 'Render 68-key staggered 65% keyboard preview with live brass plate engraving',
                result: 'met',
                evidence: 'src/keyboard/KeyboardPreview.tsx:24',
              },
              {
                id: 'req-2',
                text: 'Centralized calculateTotal(next) fix incorporated and covered by 48/48 passing combination tests',
                result: 'met',
                evidence: 'src/keyboard/configurator.ts:40',
              },
              {
                id: 'req-3',
                text: 'Gemini 44px swatch tap targets and >= 10.9:1 legend contrast verified at 390px',
                result: 'met',
                evidence: 'src/keyboard/KeyboardPreview.tsx:58',
              },
              {
                id: 'req-4',
                text: 'Approve committing KeyCraft 65 keyboard studio with Codex and Gemini review fixes?',
                result: 'cannot_tell',
                evidence: 'src/keyboard/KeyboardPreview.tsx:58',
                human_confirmation: null,
              },
            ],
            findings: [
              {
                blocking: false,
                file: 'src/keyboard/configurator.ts',
                line: 40,
                message:
                  'Both Codex (centralized calculateTotal(next) preserving plateLabel and surcharges) and Gemini (44px mobile swatches and >= 10.9:1 legend contrast) fixes are incorporated and all 48 combination tests pass. Waiting for your final approval.',
              },
            ],
            outcome: 'needs_you',
            reason: 'Approve committing KeyCraft 65 keyboard studio with Codex and Gemini review fixes?',
            created_at: isoAgo(8, nowMs),
            previews: [
              {
                filename: 'desktop-keycraft-65.png',
                viewport: 'Desktop 1280x800',
                url: 'http://127.0.0.1:5173/keycraft',
                commit_sha: 'a1b2c3d4e5f67890',
                captured_at: isoAgo(9, nowMs),
                verified_commit: true,
                data_url: DEMO_PREVIEW_DESKTOP_PNG,
              },
              {
                filename: 'mobile-keycraft-65.png',
                viewport: 'Mobile 390x844',
                url: 'http://127.0.0.1:5173/keycraft',
                commit_sha: 'a1b2c3d4e5f67890',
                captured_at: isoAgo(9, nowMs),
                verified_commit: true,
                data_url: DEMO_PREVIEW_MOBILE_PNG,
              },
            ],
            preview_status: 'captured',
          },
        ],
        override: null,
        updated_at: isoAgo(8, nowMs),
      },
    },
    reviewDiffs: {
      'keyboard-preview-ui': {
        head_sha: 'a1b2c3d4e5f67890',
        merge_base_sha: '8877665544332211',
        blocked_secret_files: [],
        truncated: false,
        files: [
          {
            path: 'src/keyboard/configurator.ts',
            truncated: false,
            hunks: [
              {
                header: '@@ -35,5 +35,6 @@ export function applyColorway(state: BuildState, preset: ColorwayPreset): BuildState',
                old_start: 35,
                new_start: 35,
                diff: [
                  '@@ -35,5 +35,6 @@ export function applyColorway(state: BuildState, preset: ColorwayPreset): BuildState',
                  ' export function applyColorway(state: BuildState, preset: ColorwayPreset): BuildState {',
                  '-  return { ...preset, total: BASE_PRICE + preset.price };',
                  '+  const next = { ...state, colorwayId: preset.id, colorwayPrice: preset.price };',
                  '+  return { ...next, total: calculateTotal(next) };',
                  ' }',
                ].join('\n'),
              },
            ],
          },
          {
            path: 'src/keyboard/KeyboardPreview.tsx',
            truncated: false,
            hunks: [
              {
                header: '@@ -54,6 +54,10 @@ export function KeyboardPreview({ build }: KeyboardPreviewProps)',
                old_start: 54,
                new_start: 54,
                diff: [
                  '@@ -54,6 +54,10 @@ export function KeyboardPreview({ build }: KeyboardPreviewProps)',
                  '   return (',
                  '     <section className="rounded-2xl border bg-slate-900 p-6 shadow-sm">',
                  '       <span className="font-mono text-xs tracking-wider">{build.plateLabel}</span>',
                  '+      <div className="mt-3 flex flex-wrap gap-2 [&>button]:min-h-11">44px mobile swatches</div>',
                  '     </section>',
                  '   )',
                ].join('\n'),
              },
            ],
          },
        ],
      },
    },
    webhooks: [
      {
        id: 'demo-wh-1',
        name: 'GitHub CI failures',
        source: 'github',
        enabled: true,
        event_filter: 'workflow_run',
        conclusion_filter: 'failure',
        action: 'create_task',
        secret_preview: 'demo***a1b2',
        delivery_count: 3,
        created_at: isoAgo(24 * 60, nowMs),
      },
      {
        id: 'demo-wh-2',
        name: 'PR review follow-ups',
        source: 'github',
        enabled: true,
        event_filter: 'pull_request_review_comment',
        conclusion_filter: null,
        action: 'create_task',
        secret_preview: 'demo***c3d4',
        delivery_count: 1,
        created_at: isoAgo(180, nowMs),
      },
    ],
    secretProxyRules: [
      {
        id: 'demo-sp-1',
        name: 'github-read',
        secret_name: 'GITHUB_TOKEN',
        allowed_hosts: ['api.github.com'],
        allowed_methods: ['GET'],
        inject_header: 'Authorization',
        inject_prefix: 'Bearer ',
        enabled: true,
        created_at: isoAgo(48 * 60, nowMs),
      },
    ],
    specs: [
      {
        path: 'docs/spec/keycraft-65-keyboard-studio.md',
        filename: 'keycraft-65-keyboard-studio.md',
        title: 'KeyCraft 65 Custom Keyboard Studio',
        spec_id: 'demo-spec-1',
        status: 'ready',
        created_at: isoAgo(180, nowMs),
        promoted_at: isoAgo(150, nowMs),
        body: '# KeyCraft 65 Custom Keyboard Studio\n\nBuild an interactive 65% custom mechanical keyboard studio ($189 base) with 4 anodized cases, 4 PBT keycap colorways, 3 hot-swap switches, live brass plate engraving, and centralized pricing across all 48 combinations.',
        task_summary: { total: 3, open: 3, closed: 0 },
        acceptance_criteria: [
          { text: 'Render staggered 68-key 65% layout with 4 cases, 4 colorways, 3 switches, and plate engraving', checked: true },
          { text: 'Preserve plateLabel and case/switch surcharges via calculateTotal() across all 48 combinations', checked: true },
          { text: 'Final commit approved after 48/48 combination tests and 390px mobile contrast checks pass', checked: false },
        ],
        task_ids: ['T-1', 'T-2', 'T-3'],
        clear_to_build: true,
        is_promoted: true,
      },
      {
        path: 'docs/spec/switch-sound-plate-guide.md',
        filename: 'switch-sound-plate-guide.md',
        title: 'Switch Sound & Plate Engraving Guide',
        spec_id: 'demo-spec-2',
        status: 'complete',
        created_at: isoAgo(28 * 60, nowMs),
        promoted_at: isoAgo(26 * 60, nowMs),
        body: '# Switch Sound & Plate Engraving Guide\n\nDocument muted-by-default Web Audio switch acoustic previews and custom brass plate engraving character limits across desktop and mobile.',
        task_summary: { total: 1, open: 0, closed: 1 },
        acceptance_criteria: [
          { text: 'All three switch types include muted-by-default Web Audio acoustic profiles', checked: true },
          { text: 'Plate engraving badge and contrast readout render cleanly on 390px phones', checked: true },
        ],
        task_ids: ['T-4'],
        clear_to_build: true,
        is_promoted: true,
      },
    ],
    localPlans: [
      {
        filename: 'keycraft-65-studio-plan.md',
        path: 'plans/keycraft-65-studio-plan.md',
        title: 'KeyCraft 65 Custom Keyboard Studio',
        modified_at: isoAgo(35, nowMs),
        plan_type: 'repo_plan',
        repo_name: 'keycraft-65',
        already_tracked_spec_id: 'demo-spec-1',
        body: [
          '# KeyCraft 65 Custom Keyboard Studio',
          '',
          'Build an interactive 65% custom mechanical keyboard configurator ($189 base) with 4 anodized aluminum cases, 4 PBT keycap colorways, 3 hot-swap switch options, live brass plate engraving, and >= 10.9:1 WCAG key-legend contrast.',
          '',
          '## Checklist',
          '- [x] Build staggered 68-key 65% preview, swatches, and live plate engraving in KeyboardPreview.tsx (Claude)',
          '- [x] Catch applyColorway() state reset wiping plateLabel and bypassing calculateTotal() (Codex)',
          '- [x] Audit 390px mobile swatch tap targets (36px -> 44px) and >= 10.9:1 legend contrast (Gemini)',
          '- [x] Incorporate centralized calculateTotal(next) fix with all 48 (4 x 4 x 3) combination tests passing (Codex)',
          '- [x] Confirm updated studio passes desktop and 390px phone checks with zero layout issues (Gemini)',
          '',
          '## Verification',
          '- Select Anodized Silver (+$20), Silent Tactile (+$10), and custom plate text, then swap to Matcha Cream (+$10) and verify plateLabel stays intact and total updates to $229.',
          '- Verify >= 10.9:1 key-legend contrast across Tokyo Night, Matcha Cream, Deep Forest, and 90s Beige.',
        ].join('\n'),
      },
      {
        filename: 'switch-sound-plate-guide-plan.md',
        path: 'plans/switch-sound-plate-guide-plan.md',
        title: 'Switch Sound & Plate Engraving Guide Plan',
        modified_at: isoAgo(95, nowMs),
        plan_type: 'repo_plan',
        repo_name: 'keycraft-65',
        already_tracked_spec_id: null,
        body: [
          '# Switch Sound & Plate Engraving Guide Plan',
          '',
          'Give keyboard builders a muted-by-default Web Audio switch sound preview and clear brass plate engraving guidelines.',
          '',
          '## Checklist',
          '- [x] Draft Web Audio frequency profiles for Tactile, Linear, and Silent Tactile switches',
          '- [ ] Add brass plate engraving character counter and contrast badge',
          '- [ ] Verify 16px input font-size and 44px controls at 390px and 1280px',
        ].join('\n'),
      },
    ],
    taskPlans: [
      {
        filename: 'plan-101.md',
        path: 'transcripts/plan-101.md',
        title: 'Centralized 48-combination calculateTotal() fix',
        modified_at: isoAgo(50, nowMs),
        plan_type: 'task_plan',
        repo_name: 'keycraft-65',
        already_tracked_spec_id: null,
        task_id: 'T-2',
        body: [
          '# Centralized 48-Combination calculateTotal() Fix',
          '',
          'Task plan linked to T-2 for preserving plateLabel and case/switch surcharges in src/keyboard/configurator.ts.',
          '',
          '## Steps',
          '- [x] Update applyColorway() to spread existing BuildState instead of returning preset object',
          '- [x] Compute total exclusively through calculateTotal(next) across case, colorway, and switch prices',
          '- [x] Verify all 48 (4 x 4 x 3) combinations pass across every mutation order',
        ].join('\n'),
      },
    ],
    memories: [
      {
        id: 'demo-mem-1',
        section: 'Facts',
        text: 'Prefer concise status updates with bullet points',
        added_at: isoAgo(72 * 60, nowMs),
      },
      {
        id: 'demo-mem-2',
        section: 'Facts',
        text: 'Run an independent Codex review before merging KeyCraft 65 configurator changes',
        added_at: isoAgo(48 * 60, nowMs),
      },
      {
        id: 'demo-mem-3',
        section: 'Facts',
        text: 'Summarize pull requests in plain language before merging',
        added_at: isoAgo(24 * 60, nowMs),
      },
    ],
    removedMemories: [],
    notifications: [
      {
        id: 'demo-notif-1',
        type: 'agent',
        title: 'Waiting for your approval',
        body: 'Codex verified the KeyCraft 65 calculateTotal() fix and all 48 combination tests pass. Approve committing the keyboard studio?',
        action_label: 'Review & approve',
        action_url: '/agents',
        read: false,
        created_at: isoAgo(8, nowMs),
      },
      {
        id: 'demo-notif-2',
        type: 'spec_complete',
        title: 'Switch Sound & Plate Engraving Guide ready',
        body: 'Review the completed checklist and KeyCraft 65 studio plan in Plans.',
        action_label: 'Open plans',
        action_url: '/specs',
        read: true,
        created_at: isoAgo(24 * 60, nowMs),
      },
    ],
    approvals: [
      {
        id: 'demo-approval-1',
        tool: 'run_command',
        input: { command: 'npm test -- --run' },
        status: 'pending',
        created_at: isoAgo(5, nowMs),
      },
    ],
    chatTabs: [
      {
        id: 'demo-tab-1',
        name: 'KeyCraft 65 keyboard studio',
        updatedAt: isoAgo(5, nowMs),
        messages: [
          {
            id: 'demo-msg-1',
            role: 'user',
            content:
              'Build the KeyCraft 65 custom 65% mechanical keyboard studio, and have Codex and Gemini review it.',
            timestamp: isoAgo(6, nowMs),
          },
          {
            id: 'demo-msg-2',
            role: 'assistant',
            model: 'claude',
            model_id: 'claude-sonnet',
            model_label: 'Claude Sonnet',
            execution_providers: ['claude'],
            content:
              'Here is your KeyCraft 65 demo workspace snapshot: 3 open tasks and 2 active Claude agents building the 68-key preview and 48-combination pricing, with Codex reviewing `configurator.ts` and Gemini checking 390px swatches and legend contrast. Open [keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md) for the live checklist. I prepared the test run and paused for your approval.',
            toolCalls: [
              {
                id: 'demo-tc-1',
                tool: 'list_tasks',
                input: { status: 'open' },
                result: '3 open tasks (2 P0, 1 P1)',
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
            timestamp: isoAgo(5, nowMs),
          },
        ],
      },
      {
        id: 'demo-tab-2',
        name: 'Codex review handoff',
        updatedAt: isoAgo(18, nowMs),
        messages: [
          {
            id: 'demo-msg-3',
            role: 'user',
            content:
              'Pick up the KeyCraft 65 configurator branch in Codex and review all 48 case, colorway, and switch combinations.',
            timestamp: isoAgo(19, nowMs),
          },
          {
            id: 'demo-msg-4',
            role: 'assistant',
            model: 'codex',
            model_id: 'codex',
            model_label: 'Codex',
            execution_providers: ['codex'],
            content:
              'Picked up full context from your Claude Code session and caught a state-reset bug in `src/keyboard/configurator.ts`: `applyColorway()` returned `{ ...preset, total: BASE_PRICE + preset.price }`, wiping `plateLabel` and bypassing `calculateTotal()`, which dropped Anodized Silver (+$20) and Silent Tactile (+$10) surcharges. The 3-line fix and 48/48 combination checklist are in [keycraft-65-studio-plan.md](plans/keycraft-65-studio-plan.md).',
            timestamp: isoAgo(18, nowMs),
          },
        ],
      },
    ],
    activeTabId: 'demo-tab-1',
    decisions: {
      active: [
        {
          id: 'demo-dec-2',
          key: 'Centralized 48-combination build pricing',
          normalized_key: 'centralized-48-combination-build-pricing',
          value: 'Compute every build total through calculateTotal(state) across case, colorway, and switch surcharges',
          reason: 'Prevents colorway swaps from dropping Anodized Silver (+$20) or Silent Tactile (+$10) surcharges and wiping plateLabel',
          status: 'active',
          pinned: true,
          revision: 2,
          source_provider: 'codex',
          timestamp: '2026-12-28T16:30:00.000Z',
        },
        {
          id: 'demo-dec-3',
          key: 'Switch sound preview default',
          normalized_key: 'switch-sound-preview-default',
          value: 'Synthesize switch acoustics via Web Audio API muted by default (Sound: Off)',
          reason: 'Zero external audio downloads and never plays unexpected sound on page load',
          status: 'active',
          pinned: false,
          revision: 1,
          source_provider: 'claude',
          timestamp: '2026-12-22T14:00:00.000Z',
        },
      ],
      superseded: [
        {
          id: 'demo-dec-1',
          key: 'Centralized 48-combination build pricing',
          normalized_key: 'centralized-48-combination-build-pricing',
          value: 'Recompute BASE_PRICE + preset.price inside individual swatch handlers',
          reason: 'Initial prototype',
          status: 'superseded',
          pinned: false,
          revision: 1,
          source_provider: 'claude',
          timestamp: '2026-12-18T11:15:00.000Z',
          superseded_at: '2026-12-28T16:30:00.000Z',
          superseded_by: 'demo-dec-2',
        },
      ],
      retired: [],
    },
    cliLinks: {
      'CLAUDE.md': { exists: true, linked: true, managed_linked: true },
      'AGENTS.md': { exists: true, linked: false, managed_linked: false },
      'GEMINI.md': { exists: false, linked: false, managed_linked: false },
    },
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

  // Connected provider status endpoints (must match BEFORE /settings/* catch-all)
  if (pathname === '/settings/chat-backend-status' || pathname === '/chat/backend-status') {
    return jsonResponse({
      claude_code_available: true,
      claude_cli_available: true,
      claude_logged_in: true,
      gemini_cli_available: false,
      antigravity: 'ready',
      antigravity_available: true,
      codex_installed: true,
      codex_signed_in: true,
      chatgpt_signed_in: true,
    })
  }
  if (pathname === '/settings/mcp-servers') {
    return jsonResponse({ ostk_servers: [] })
  }
  if (pathname === '/chatgpt/status') {
    return jsonResponse({
      state: 'ready',
      email: 'demo@example.com',
      waiting: false,
    })
  }
  if (pathname === '/chatgpt/sign-in' && method === 'POST') {
    return jsonResponse({ url: 'https://chatgpt.com' })
  }
  if (pathname === '/chatgpt/sign-out' && method === 'POST') {
    return jsonResponse({ confirmed: true })
  }
  if (pathname === '/gemini/status') {
    return jsonResponse({
      available: true,
      email: 'demo@example.com',
      api_error: null,
    })
  }
  if (pathname === '/models/anthropic') {
    return jsonResponse({
      default: 'claude-sonnet',
      models: [
        { id: 'claude-sonnet', label: 'Claude Sonnet', tier: 'sonnet' },
        { id: 'claude-opus', label: 'Claude Opus', tier: 'opus' },
      ],
    })
  }
  if (pathname === '/models/gemini') {
    return jsonResponse({
      default: 'gemini-2.5-pro',
      models: [
        { id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', tier: 'pro' },
        { id: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash', tier: 'flash' },
      ],
    })
  }

  // AI tool importer (/api/import/*)
  if (pathname === '/import/sources') {
    return jsonResponse({
      sources: [
        {
          id: 'claude',
          name: 'Claude',
          available: true,
          path_hint: '~/.claude',
          item_count: 3,
          summary: '3 workspace items ready to import',
        },
        {
          id: 'antigravity',
          name: 'Antigravity',
          available: true,
          path_hint: '~/.gemini',
          item_count: 2,
          summary: '2 workspace items ready to import',
        },
        {
          id: 'codex',
          name: 'Codex',
          available: true,
          path_hint: '~/.codex',
          item_count: 2,
          summary: '2 workspace items ready to import',
        },
      ],
    })
  }
  const importPreviewMatch = /^\/import\/preview\/([^/]+)$/.exec(pathname)
  if (importPreviewMatch) {
    const sourceId = decodeURIComponent(importPreviewMatch[1])
    return jsonResponse({
      source: sourceId,
      available: true,
      skipped_secret_files: 0,
      items: [
        {
          id: `demo-import-${sourceId}-1`,
          kind: 'instructions',
          title: `${sourceId.charAt(0).toUpperCase() + sourceId.slice(1)} workspace guidelines`,
          subtitle: 'Plain-language status updates and release checklist',
          destination: 'rules',
          size_bytes: 1240,
          updated_at: isoAgo(120),
        },
        {
          id: `demo-import-${sourceId}-2`,
          kind: 'plan',
          title: 'KeyCraft 65 Custom Keyboard Studio plan',
          subtitle: '68-key staggered layout milestones and 48-combination pricing checklist',
          destination: 'specs',
          size_bytes: 2180,
          updated_at: isoAgo(60),
        },
      ],
    })
  }
  if (pathname === '/import/apply' && method === 'POST') {
    const selected = Array.isArray(body.item_ids) ? body.item_ids : []
    return jsonResponse({
      ok: true,
      imported_count: Math.max(1, selected.length),
      redacted_secrets_count: 0,
      imported: selected.map((id) => ({ id: String(id), destination: 'specs' })),
      message: 'Imported demo items.',
    })
  }

  // Settings (/api/settings and /api/settings/*)
  if (pathname === '/settings' || pathname.startsWith('/settings/')) {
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
  if (pathname === '/tasks/counts' && method === 'GET') {
    const open = state.tasks.filter((t) => t.status !== 'closed' && t.status !== 'shelved').length
    const closed = state.tasks.filter((t) => t.status === 'closed').length
    return jsonResponse({ open, closed, total: state.tasks.length })
  }
  if (pathname === '/tasks' && method === 'GET') {
    const statusFilter = searchParams.get('status')
    const includeClosed = searchParams.get('include_closed') === 'true'
    const closedCount = state.tasks.filter((t) => t.status === 'closed').length
    const filtered = statusFilter
      ? state.tasks.filter((t) => t.status === statusFilter)
      : includeClosed
        ? state.tasks
        : state.tasks.filter((t) => t.status !== 'closed')
    return jsonResponse({ tasks: filtered, total: filtered.length, closed_count: closedCount })
  }
  if (pathname === '/tasks' && method === 'POST') {
    const title = typeof body.title === 'string' && body.title.trim() ? body.title.trim() : 'Untitled task'
    const priority = typeof body.priority === 'string' && body.priority ? body.priority : 'P1'
    const created: Task = {
      id: `T-${state.nextTaskSeq++}`,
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
  if (pathname === '/agents/persona-templates') {
    return jsonResponse({
      persona: 'pm',
      templates: AGENT_LINEUP.map((agent) => ({
        ...agent, prompt_template: agent.description, model: 'sonnet', budget: 2, builtin: true, source: 'builtin', listed: true,
      })),
    })
  }
  if (pathname === '/agents/user-templates' && method === 'GET') {
    return jsonResponse({ templates: [] })
  }
  if (pathname === '/agents/templates') {
    return jsonResponse({ templates: [] })
  }
  if (pathname === '/agents/grants') {
    return jsonResponse({ grants: [] })
  }
  if (pathname === '/agents/locks' || pathname === '/locks') {
    if (method === 'POST') {
      const rawName =
        typeof body.name === 'string' && body.name.trim()
          ? body.name.trim()
          : typeof body.lock_name === 'string' && body.lock_name.trim()
            ? body.lock_name.trim()
            : 'demo-lock'
      const rawHolder =
        typeof body.holder === 'string' && body.holder.trim()
          ? body.holder.trim()
          : typeof body.held_by_session === 'string' && body.held_by_session.trim()
            ? body.held_by_session.trim()
            : 'companion-workspace'
      const paths = Array.isArray(body.paths) ? body.paths.map(String) : [rawName]
      const nowIso = new Date().toISOString()
      const createdLock: DemoLockItem = {
        name: rawName,
        holder: rawHolder,
        created_at: nowIso,
        lock_name: rawName,
        held_by_session: rawHolder,
        started_at: nowIso,
        paths,
        resource: paths[0] ?? rawName,
        path: paths[0] ?? rawName,
        label: rawName,
      }
      state.locks = [
        ...state.locks.filter((l) => l.name !== rawName && l.lock_name !== rawName),
        createdLock,
      ]
      return jsonResponse({ ok: true, lock: createdLock })
    }
    return jsonResponse({ locks: state.locks })
  }
  const lockDeleteMatch = /^\/(?:agents\/)?locks\/([^/]+)$/.exec(pathname)
  if (lockDeleteMatch && method === 'DELETE') {
    const lockName = decodeURIComponent(lockDeleteMatch[1])
    state.locks = state.locks.filter((l) => l.lock_name !== lockName && l.name !== lockName)
    return jsonResponse({ ok: true, released: true, lock_name: lockName, name: lockName })
  }
  const agentCancelMatch = /^\/agents\/([^/]+)\/(cancel|kill)$/.exec(pathname)
  if (agentCancelMatch && method === 'POST') {
    const name = decodeURIComponent(agentCancelMatch[1])
    const agent = state.agents.find((a) => a.name === name)
    if (!agent) return jsonResponse({ detail: 'Agent not found' }, 404)
    agent.status = 'cancelled'
    return jsonResponse(agent)
  }

  // Review Gate (/api/review-gate/status and /api/agents/:name/review*)
  if (pathname === '/review-gate/status') {
    return jsonResponse({
      enabled: Boolean(state.settings.review_gate_enabled ?? true),
      reviewer: state.settings.review_gate_reviewer ?? 'codex',
      max_revisions: Number(state.settings.review_gate_max_revisions ?? 2),
      visual_preview_enabled: Boolean(state.settings.review_gate_visual_preview_enabled ?? true),
      preview_url: String(state.settings.review_gate_preview_url ?? 'http://127.0.0.1:5173'),
      playwright_available: true,
    })
  }
  const agentReviewDiffMatch = /^\/agents\/([^/]+)\/review\/diff$/.exec(pathname)
  if (agentReviewDiffMatch && method === 'GET') {
    const name = decodeURIComponent(agentReviewDiffMatch[1])
    const baseDiff = state.reviewDiffs[name]
    if (!baseDiff) {
      return jsonResponse({
        head_sha: '',
        merge_base_sha: '',
        blocked_secret_files: [],
        files: [],
        truncated: false,
      })
    }
    const requestedFile = searchParams.get('file')
    if (requestedFile) {
      return jsonResponse({
        ...baseDiff,
        files: baseDiff.files.filter((f) => f.path === requestedFile),
      })
    }
    return jsonResponse(baseDiff)
  }
  const agentReviewConfirmMatch = /^\/agents\/([^/]+)\/review\/confirm-requirement$/.exec(pathname)
  if (agentReviewConfirmMatch && method === 'POST') {
    const name = decodeURIComponent(agentReviewConfirmMatch[1])
    const rec = state.reviews[name]
    if (!rec || rec.rounds.length === 0) {
      return jsonResponse({ detail: 'Review record not found' }, 404)
    }
    const reqId = typeof body.requirement_id === 'string' ? body.requirement_id : ''
    const note = typeof body.note === 'string' ? body.note.trim() : ''
    if (!reqId || !note) {
      return jsonResponse({ detail: 'Requirement ID and note are required' }, 400)
    }
    const latestIdx = rec.rounds.length - 1
    const latest = rec.rounds[latestIdx]
    const updatedReqs = latest.requirements.map((req) =>
      req.id === reqId && req.result === 'cannot_tell'
        ? {
            ...req,
            human_confirmation: {
              confirmed_by: 'Demo user',
              confirmed_at: new Date().toISOString(),
              note,
              head_sha: latest.head_sha,
            },
          }
        : req,
    )
    const allClear =
      updatedReqs.every(
        (r) =>
          r.result === 'met' ||
          (r.result === 'cannot_tell' && r.human_confirmation?.head_sha === latest.head_sha),
      ) && !latest.findings.some((f) => f.blocking)
    const nextRound = {
      ...latest,
      requirements: updatedReqs,
      outcome: allClear ? ('approved' as const) : latest.outcome,
      reason: allClear ? null : latest.reason,
    }
    const nextRec: ReviewRecord = {
      ...rec,
      state: allClear ? 'approved' : rec.state,
      reason: allClear ? null : rec.reason,
      rounds: [...rec.rounds.slice(0, latestIdx), nextRound],
      updated_at: new Date().toISOString(),
    }
    state.reviews[name] = nextRec
    return jsonResponse(nextRec)
  }
  const agentReviewOverrideMatch = /^\/agents\/([^/]+)\/review\/override$/.exec(pathname)
  if (agentReviewOverrideMatch && method === 'POST') {
    const name = decodeURIComponent(agentReviewOverrideMatch[1])
    const rec = state.reviews[name]
    if (!rec) return jsonResponse({ detail: 'Review record not found' }, 404)
    const reason = typeof body.reason === 'string' ? body.reason.trim() : ''
    if (!reason) return jsonResponse({ detail: 'Override reason is required' }, 400)
    const headSha = rec.rounds.length > 0 ? rec.rounds[rec.rounds.length - 1].head_sha : ''
    const nextRec: ReviewRecord = {
      ...rec,
      override: {
        head_sha: headSha,
        reason,
        actor: 'Demo user',
        created_at: new Date().toISOString(),
      },
      updated_at: new Date().toISOString(),
    }
    state.reviews[name] = nextRec
    return jsonResponse(nextRec)
  }
  const agentReviewMatch = /^\/agents\/([^/]+)\/review$/.exec(pathname)
  if (agentReviewMatch) {
    const name = decodeURIComponent(agentReviewMatch[1])
    const rec = state.reviews[name] ?? null
    if (method === 'POST') {
      if (!rec) return jsonResponse({ detail: 'Review record not found' }, 404)
      const nextRec: ReviewRecord = {
        ...rec,
        updated_at: new Date().toISOString(),
      }
      state.reviews[name] = nextRec
      return jsonResponse(nextRec)
    }
    return jsonResponse(rec)
  }

  // Webhooks (/api/webhooks*)
  if (pathname === '/webhooks' && method === 'GET') {
    return jsonResponse({ webhooks: state.webhooks })
  }
  if (pathname === '/webhooks' && method === 'POST') {
    const id = `demo-wh-${state.nextWebhookSeq++}`
    const created: WebhookRule = {
      id,
      name: typeof body.name === 'string' && body.name.trim() ? body.name.trim() : 'Demo trigger',
      source: body.source === 'generic' ? 'generic' : 'github',
      enabled: body.enabled !== false,
      event_filter:
        typeof body.event_filter === 'string' && body.event_filter.trim()
          ? body.event_filter.trim()
          : '*',
      conclusion_filter:
        typeof body.conclusion_filter === 'string' && body.conclusion_filter.trim()
          ? body.conclusion_filter.trim()
          : null,
      action: body.action === 'create_task_and_spawn' ? 'create_task_and_spawn' : 'create_task',
      allowed_authors: Array.isArray(body.allowed_authors) ? body.allowed_authors.map(String) : [],
      secret_preview: 'demo***9999',
      delivery_count: 0,
      created_at: new Date().toISOString(),
    }
    state.webhooks = [created, ...state.webhooks]
    return jsonResponse({
      webhook: created,
      secret: `demo-signing-secret-${id}`,
    })
  }
  const webhookTestMatch = /^\/webhooks\/([^/]+)\/test$/.exec(pathname)
  if (webhookTestMatch && method === 'POST') {
    const id = decodeURIComponent(webhookTestMatch[1])
    const rule = state.webhooks.find((w) => w.id === id)
    if (!rule) return jsonResponse({ detail: 'Webhook trigger not found' }, 404)
    return jsonResponse({
      ok: true,
      dry_run: true,
      matched: true,
      action: rule.action,
      preview_title: `[Dry run] ${rule.name}: sample ${rule.event_filter} event`,
      message: 'Dry-run matched cleanly. No task or agent was started.',
    })
  }
  const webhookItemMatch = /^\/webhooks\/([^/]+)$/.exec(pathname)
  if (webhookItemMatch) {
    const id = decodeURIComponent(webhookItemMatch[1])
    const idx = state.webhooks.findIndex((w) => w.id === id)
    if (idx === -1) return jsonResponse({ detail: 'Webhook trigger not found' }, 404)
    if (method === 'PATCH') {
      const target = state.webhooks[idx]
      state.webhooks[idx] = {
        ...target,
        ...(typeof body.enabled === 'boolean' ? { enabled: body.enabled } : {}),
        ...(typeof body.name === 'string' ? { name: body.name } : {}),
        ...(typeof body.event_filter === 'string' ? { event_filter: body.event_filter } : {}),
      }
      return jsonResponse(state.webhooks[idx])
    }
    if (method === 'DELETE') {
      state.webhooks.splice(idx, 1)
      return jsonResponse({ deleted: true, id })
    }
    return jsonResponse(state.webhooks[idx])
  }

  // Scoped secret proxy rules (/api/secret-proxy/rules*)
  if (pathname === '/secret-proxy/rules' && method === 'GET') {
    return jsonResponse({ rules: state.secretProxyRules })
  }
  if (pathname === '/secret-proxy/rules' && method === 'POST') {
    const id = `demo-sp-${state.nextSecretRuleSeq++}`
    const created: SecretProxyRule = {
      id,
      name: typeof body.name === 'string' && body.name.trim() ? body.name.trim() : `rule-${id}`,
      secret_name:
        typeof body.secret_name === 'string' && body.secret_name.trim()
          ? body.secret_name.trim()
          : 'GITHUB_TOKEN',
      allowed_hosts: Array.isArray(body.allowed_hosts)
        ? body.allowed_hosts.map(String)
        : ['api.github.com'],
      allowed_methods: Array.isArray(body.allowed_methods)
        ? body.allowed_methods.map(String)
        : ['GET'],
      inject_header:
        typeof body.inject_header === 'string' && body.inject_header.trim()
          ? body.inject_header.trim()
          : 'Authorization',
      inject_prefix: typeof body.inject_prefix === 'string' ? body.inject_prefix : 'Bearer ',
      enabled: body.enabled !== false,
      created_at: new Date().toISOString(),
    }
    state.secretProxyRules = [created, ...state.secretProxyRules]
    return jsonResponse({ rule: created })
  }
  const secretProxyItemMatch = /^\/secret-proxy\/rules\/([^/]+)$/.exec(pathname)
  if (secretProxyItemMatch) {
    const id = decodeURIComponent(secretProxyItemMatch[1])
    const idx = state.secretProxyRules.findIndex((r) => r.id === id)
    if (idx === -1) return jsonResponse({ detail: 'Secret proxy rule not found' }, 404)
    if (method === 'PATCH') {
      const target = state.secretProxyRules[idx]
      state.secretProxyRules[idx] = {
        ...target,
        ...(typeof body.enabled === 'boolean' ? { enabled: body.enabled } : {}),
        ...(typeof body.name === 'string' ? { name: body.name } : {}),
      }
      return jsonResponse(state.secretProxyRules[idx])
    }
    if (method === 'DELETE') {
      state.secretProxyRules.splice(idx, 1)
      return jsonResponse({ deleted: true, id })
    }
    return jsonResponse(state.secretProxyRules[idx])
  }
  const agentDeleteMatch = /^\/agents\/([^/]+)$/.exec(pathname)
  if (agentDeleteMatch && method === 'DELETE') {
    const name = decodeURIComponent(agentDeleteMatch[1])
    state.agents = state.agents.filter((a) => a.name !== name)
    return jsonResponse({ deleted: true, name })
  }

  // Specs & unified plans
  if ((pathname === '/specs' || pathname === '/specs/recent') && method === 'GET') {
    return jsonResponse({ docs: state.specs })
  }
  if (pathname === '/specs/plans' && method === 'GET') {
    const includeAll = searchParams.get('include_all') === 'true'
    return jsonResponse({
      plans: state.localPlans.map((p) => ({ ...p })),
      task_plans: includeAll ? state.taskPlans.map((p) => ({ ...p })) : [],
    })
  }
  if (pathname === '/specs/from-plan' && method === 'POST') {
    const rawPlanPath = typeof body.plan_path === 'string' ? body.plan_path.trim() : ''
    const rawMarkdown = typeof body.markdown_content === 'string' ? body.markdown_content.trim() : ''
    const normalizedPlanPath = rawPlanPath.replace(/\\/g, '/').replace(/^\.\//, '')
    const matchedPlan =
      state.localPlans.find(
        (p) =>
          p.path === normalizedPlanPath ||
          p.filename === normalizedPlanPath ||
          normalizedPlanPath.endsWith(`/${p.path}`) ||
          normalizedPlanPath.endsWith(`/${p.filename}`),
      ) ??
      state.taskPlans.find(
        (p) =>
          p.path === normalizedPlanPath ||
          p.filename === normalizedPlanPath ||
          normalizedPlanPath.endsWith(`/${p.path}`) ||
          normalizedPlanPath.endsWith(`/${p.filename}`),
      )

    if (matchedPlan?.already_tracked_spec_id) {
      const existing = state.specs.find((s) => s.spec_id === matchedPlan.already_tracked_spec_id)
      if (existing) {
        return jsonResponse({
          spec_id: existing.spec_id,
          path: existing.path,
          title: existing.title,
          status: existing.status,
        })
      }
    }

    const specId = `demo-spec-${state.nextSpecSeq++}`
    const title =
      (typeof body.title === 'string' && body.title.trim()) ||
      matchedPlan?.title ||
      'Imported Plan'
    const slug =
      title
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-|-$/g, '') || specId
    const filename = `${slug}.md`
    const specPath = `docs/spec/${filename}`
    const nowIso = new Date().toISOString()
    const specBody = rawMarkdown || matchedPlan?.body || `# ${title}\n\nTracked from a demo plan.`

    if (matchedPlan) {
      matchedPlan.already_tracked_spec_id = specId
    }

    state.specs.unshift({
      path: specPath,
      filename,
      title,
      spec_id: specId,
      status: 'draft',
      created_at: nowIso,
      promoted_at: nowIso,
      body: specBody,
      task_summary: { total: 0, open: 0, closed: 0 },
      acceptance_criteria: [],
      task_ids: [],
      clear_to_build: true,
      is_promoted: true,
    })

    return jsonResponse({
      spec_id: specId,
      path: specPath,
      title,
      status: 'draft',
    })
  }
  if (pathname === '/specs/counts' && method === 'GET') {
    const unfinished = state.specs.filter((s) => s.status !== 'complete').length
    return jsonResponse({
      total: state.specs.length,
      unfinished,
      complete: state.specs.length - unfinished,
    })
  }
  if (pathname.startsWith('/specs/') && method === 'PATCH') {
    return jsonResponse({ ok: true })
  }
  if (pathname.startsWith('/specs/') && method === 'DELETE') {
    const targetPath = decodeURIComponent(pathname.slice('/specs/'.length))
    state.specs = state.specs.filter((s) => s.path !== targetPath)
    return jsonResponse({ deleted: true })
  }

  // Chat workspace file preview
  if (pathname === '/chat/preview' && method === 'GET') {
    const rawPath = (searchParams.get('path') || '').trim()
    const normalized = rawPath.replace(/\\/g, '/').replace(/^\.\//, '')
    const candidates: Array<{ path: string; filename: string; body: string }> = [
      ...state.localPlans,
      ...state.taskPlans,
      ...state.specs,
    ]
    const matched = normalized
      ? candidates.find(
          (item) =>
            item.path === normalized ||
            item.filename === normalized ||
            normalized.endsWith(`/${item.path}`) ||
            normalized.endsWith(`/${item.filename}`),
        )
      : undefined
    if (matched) {
      return jsonResponse({
        path: matched.path,
        name: matched.filename,
        kind: 'markdown',
        content: matched.body,
        size: matched.body.length,
        truncated: false,
      })
    }
    return jsonResponse({ detail: 'File not found in demo workspace.' }, 404)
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

  // Project Decisions (/api/decisions*)
  const normalizeDemoDecisionKey = (raw: string): string =>
    raw
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')

  const sortActiveDecisions = (list: DemoDecisionRecord[]): DemoDecisionRecord[] =>
    [...list].sort((a, b) => {
      const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0)
      if (pinDiff !== 0) return pinDiff
      return b.timestamp.localeCompare(a.timestamp)
    })

  if (pathname === '/decisions/ledger' && method === 'GET') {
    const active = sortActiveDecisions(state.decisions.active)
    const superseded = [...state.decisions.superseded]
    const retired = [...state.decisions.retired]
    return jsonResponse({
      active,
      superseded,
      retired,
      active_count: active.length,
      superseded_count: superseded.length,
      retired_count: retired.length,
      history_count: superseded.length + retired.length,
      mirror_path: '.ostk/DECISIONS.md',
    })
  }
  if (pathname === '/decisions' && method === 'GET') {
    const active = sortActiveDecisions(state.decisions.active)
    return jsonResponse({
      decisions: active,
      count: active.length,
    })
  }
  if (pathname === '/decisions' && method === 'POST') {
    const key = typeof body.key === 'string' ? body.key.replace(/\s+/g, ' ').trim() : ''
    const value = typeof body.value === 'string' ? body.value.trim() : ''
    const normalizedKey = normalizeDemoDecisionKey(key)
    if (!normalizedKey || !value) {
      return jsonResponse({ detail: 'Decision key and value are required' }, 422)
    }
    const reason = typeof body.reason === 'string' && body.reason.trim() ? body.reason.trim() : undefined
    const sourceProvider =
      typeof body.source_provider === 'string' && body.source_provider.trim()
        ? body.source_provider.trim()
        : 'manual'
    const existingIdx = state.decisions.active.findIndex((d) => d.normalized_key === normalizedKey)
    const existing = existingIdx >= 0 ? state.decisions.active[existingIdx] : null
    const nowIso = new Date().toISOString()
    const newId = `demo-dec-${state.nextDecisionSeq++}`
    const pinned = typeof body.pinned === 'boolean' ? body.pinned : Boolean(existing?.pinned)
    const newRecord: DemoDecisionRecord = {
      id: newId,
      key,
      normalized_key: normalizedKey,
      value,
      reason,
      status: 'active',
      pinned,
      revision: (existing?.revision ?? 0) + 1,
      source_provider: sourceProvider,
      timestamp: nowIso,
    }
    if (existing) {
      state.decisions.active.splice(existingIdx, 1)
      state.decisions.superseded.unshift({
        ...existing,
        status: 'superseded',
        pinned: false,
        superseded_at: nowIso,
        superseded_by: newId,
      })
    }
    state.decisions.active = sortActiveDecisions([newRecord, ...state.decisions.active])
    return jsonResponse({
      ok: true,
      result: `${key}: ${value}`,
      decision: newRecord,
      superseded_previous: Boolean(existing),
      previous_value: existing ? existing.value : null,
    })
  }
  if (pathname === '/decisions/retire' && method === 'POST') {
    const key = typeof body.key === 'string' ? body.key.trim() : ''
    const normalizedKey = normalizeDemoDecisionKey(key)
    if (!normalizedKey) return jsonResponse({ detail: 'Decision key is required' }, 422)
    const idx = state.decisions.active.findIndex((d) => d.normalized_key === normalizedKey)
    if (idx === -1) return jsonResponse({ detail: 'Active decision not found' }, 404)
    const [existing] = state.decisions.active.splice(idx, 1)
    const retiredId = `demo-dec-${state.nextDecisionSeq++}`
    state.decisions.retired.unshift({
      ...existing,
      id: retiredId,
      status: 'retired',
      pinned: false,
      revision: (existing.revision ?? 1) + 1,
      timestamp: new Date().toISOString(),
    })
    return jsonResponse({
      ok: true,
      retired_key: normalizedKey,
      retired_id: retiredId,
      previous_entry: existing,
      active_count: state.decisions.active.length,
      history_count: state.decisions.superseded.length + state.decisions.retired.length,
    })
  }
  if (pathname === '/decisions/undo' && method === 'POST') {
    const key = typeof body.key === 'string' ? body.key.trim() : ''
    const normalizedKey = normalizeDemoDecisionKey(key)
    if (!normalizedKey) return jsonResponse({ detail: 'Decision key is required' }, 422)
    const expectedCurrentId =
      typeof body.expected_current_id === 'string' ? body.expected_current_id.trim() : ''
    const activeIdx = state.decisions.active.findIndex((d) => d.normalized_key === normalizedKey)
    const retiredIdx = state.decisions.retired.findIndex((d) => d.normalized_key === normalizedKey)
    const currentHead =
      activeIdx >= 0
        ? state.decisions.active[activeIdx]
        : retiredIdx >= 0
          ? state.decisions.retired[retiredIdx]
          : null
    if (expectedCurrentId && currentHead && currentHead.id !== expectedCurrentId) {
      return jsonResponse({ detail: 'Decision changed since this turn' }, 409)
    }
    const prev =
      body.previous_entry && typeof body.previous_entry === 'object'
        ? (body.previous_entry as Record<string, unknown>)
        : null
    if (activeIdx >= 0) {
      state.decisions.active.splice(activeIdx, 1)
    }
    if (retiredIdx >= 0) {
      state.decisions.retired.splice(retiredIdx, 1)
    }
    if (prev && prev.status !== 'retired' && typeof prev.value === 'string' && prev.value.trim()) {
      const restored: DemoDecisionRecord = {
        id: `demo-dec-${state.nextDecisionSeq++}`,
        key: typeof prev.key === 'string' && prev.key.trim() ? prev.key.trim() : key,
        normalized_key: normalizedKey,
        value: prev.value.trim(),
        reason: typeof prev.reason === 'string' && prev.reason.trim() ? prev.reason.trim() : undefined,
        status: 'active',
        pinned: Boolean(prev.pinned),
        revision: (currentHead?.revision ?? 1) + 1,
        source_provider: typeof prev.source_provider === 'string' ? prev.source_provider : 'manual',
        timestamp: new Date().toISOString(),
      }
      state.decisions.active = sortActiveDecisions([restored, ...state.decisions.active])
    } else if (currentHead) {
      state.decisions.retired.unshift({
        ...currentHead,
        id: `demo-dec-${state.nextDecisionSeq++}`,
        status: 'retired',
        pinned: false,
        revision: (currentHead.revision ?? 1) + 1,
        timestamp: new Date().toISOString(),
      })
    }
    return jsonResponse({
      ok: true,
      active_count: state.decisions.active.length,
      history_count: state.decisions.superseded.length + state.decisions.retired.length,
    })
  }
  if (pathname === '/decisions/pin' && method === 'POST') {
    const key = typeof body.key === 'string' ? body.key.trim() : ''
    const normalizedKey = normalizeDemoDecisionKey(key)
    if (!normalizedKey) return jsonResponse({ detail: 'Decision key is required' }, 422)
    const pinned = Boolean(body.pinned)
    state.decisions.active = sortActiveDecisions(
      state.decisions.active.map((d) =>
        d.normalized_key === normalizedKey ? { ...d, pinned } : d,
      ),
    )
    return jsonResponse({
      ok: true,
      active: state.decisions.active,
    })
  }

  const buildDemoCliLinkProviders = () => [
    { id: 'claude', label: 'Claude Code', filename: 'CLAUDE.md' as const, ...state.cliLinks['CLAUDE.md'] },
    { id: 'codex', label: 'Codex', filename: 'AGENTS.md' as const, ...state.cliLinks['AGENTS.md'] },
    { id: 'gemini', label: 'Gemini CLI', filename: 'GEMINI.md' as const, ...state.cliLinks['GEMINI.md'] },
  ]

  if (pathname === '/decisions/cli-links' && method === 'GET') {
    return jsonResponse({
      repo_root: '/demo/keycraft-65',
      mirror_path: '.ostk/DECISIONS.md',
      display_mirror_path: '.ostk/DECISIONS.md',
      is_portable: true,
      portability_warning: null,
      providers: buildDemoCliLinkProviders(),
    })
  }
  if (pathname === '/decisions/cli-links' && method === 'POST') {
    const target = typeof body.target === 'string' ? body.target : ''
    const action = typeof body.action === 'string' ? body.action : ''
    if (target !== 'CLAUDE.md' && target !== 'AGENTS.md' && target !== 'GEMINI.md') {
      return jsonResponse({ detail: 'Unsupported target file' }, 400)
    }
    if (action !== 'link' && action !== 'unlink') {
      return jsonResponse({ detail: 'Action must be link or unlink' }, 400)
    }
    let alreadyLinked = false
    let removed = false
    if (action === 'link') {
      alreadyLinked = state.cliLinks[target].linked
      state.cliLinks[target] = {
        exists: true,
        linked: true,
        managed_linked: true,
      }
    } else {
      removed = state.cliLinks[target].managed_linked
      state.cliLinks[target] = {
        exists: state.cliLinks[target].exists,
        linked: false,
        managed_linked: false,
      }
    }
    return jsonResponse({
      ok: true,
      target,
      action,
      already_linked: alreadyLinked,
      removed,
      repo_root: '/demo/keycraft-65',
      mirror_path: '.ostk/DECISIONS.md',
      display_mirror_path: '.ostk/DECISIONS.md',
      is_portable: true,
      portability_warning: null,
      providers: buildDemoCliLinkProviders(),
    })
  }
  if (pathname === '/upgrade/status' && method === 'GET') {
    return jsonResponse({
      youros: {
        current: '5.20.2',
        latest: '5.20.2',
        behind: false,
        commits_behind: 0,
        mode: 'desktop',
        release_url: 'https://github.com/torimeyer/youros/releases',
        download_url: null,
        checked_at: new Date().toISOString(),
        check_status: 'success',
        error: null,
      },
      ostk: {
        current: '7.7.7',
        latest: '7.7.7',
        behind: false,
      },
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

  // Sessions (/api/sessions*)
  if (pathname === '/sessions/digest') {
    const nowIso = new Date().toISOString()
    return jsonResponse({
      sessions: [
        {
          session_id: 'demo-session-1',
          label: 'KeyCraft 65 Studio',
          activity_count: 6,
          files_touched: [
            'src/keyboard/KeyboardPreview.tsx',
            'plans/keycraft-65-studio-plan.md',
          ],
          recent_activity: 'Built staggered 68-key 65% preview and handed off pricing review to Codex',
        },
        {
          session_id: 'demo-session-2',
          label: 'Keyboard preview UI',
          activity_count: 3,
          files_touched: ['src/keyboard/configurator.ts'],
          recent_activity: 'Applied centralized calculateTotal(next) fix and paused for final approval',
        },
      ],
      closed_tasks_today: state.tasks
        .filter((t) => t.status === 'closed')
        .map((t) => ({
          id: t.id,
          title: t.title,
          closed_at: t.closed_at ?? nowIso,
        })),
      generated_at: nowIso,
    })
  }
  if (pathname === '/sessions/coordination' || pathname === '/sessions' || pathname.startsWith('/sessions/')) {
    const nowMs = Date.now()
    const nowIso = new Date(nowMs).toISOString()
    return jsonResponse({
      sessions: [
        {
          id: 'demo-session-1',
          name: 'keycraft-65-workspace',
          label: 'KeyCraft 65 Studio',
          type: 'claude-code',
          started_at: isoAgo(42, nowMs),
          last_active_at: nowIso,
          status: 'active',
          activity: 'Building the 68-key 65% configurator and verifying 390px swatch controls',
          recent_files: [
            'src/keyboard/KeyboardPreview.tsx',
            'plans/keycraft-65-studio-plan.md',
          ],
          stuck: false,
        },
        {
          id: 'demo-session-2',
          name: 'keyboard-preview-ui',
          label: 'Keyboard preview UI',
          type: 'agent',
          started_at: isoAgo(12, nowMs),
          last_active_at: nowIso,
          status: 'active',
          activity: 'Updating src/keyboard/configurator.ts with centralized calculateTotal(next) pricing',
          recent_files: ['src/keyboard/configurator.ts'],
          stuck: false,
        },
      ],
      locks: state.locks,
      events: [
        {
          from_session: 'keycraft-65-workspace',
          to_session: 'keyboard-preview-ui',
          message: 'Codex flagged applyColorway() resetting plateLabel and surcharges; route through calculateTotal(next) and re-run 48 tests.',
          timestamp: isoAgo(11, nowMs),
          kind: 'note',
        },
      ],
      conflicts: [],
    })
  }

  // My Setup (/api/my-setup*) & Setup (/api/setup*)
  if (pathname === '/my-setup/export') {
    const format = (searchParams.get('format') ?? 'json').toLowerCase()
    const summaryPayload = {
      provider: 'Claude',
      model: 'Claude Sonnet',
      connected_tools: ['Calendar', 'GitHub', 'Tasks'],
      connected_tools_count: 3,
      top_skills: ['release-notes', 'code-review', 'daily-briefing'],
      agents_created: 12,
      agentfiles_count: 5,
    }
    if (format === 'markdown') {
      const md = [
        '# My AI Setup',
        '',
        `**Your AI assistant:** ${summaryPayload.provider} (${summaryPayload.model})`,
        `**Connected tools:** ${summaryPayload.connected_tools_count} (${summaryPayload.connected_tools.join(', ')})`,
        `**Top skills this week:** ${summaryPayload.top_skills.join(', ')}`,
        `**Agents created:** ${summaryPayload.agents_created}`,
        `**Skills installed:** ${summaryPayload.agentfiles_count}`,
      ].join('\n')
      return new Response(md, {
        status: 200,
        headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
      })
    }
    return jsonResponse(summaryPayload)
  }
  if (pathname === '/my-setup/summary' || pathname === '/my-setup' || pathname.startsWith('/my-setup/')) {
    return jsonResponse({
      provider: 'Claude',
      model: 'Claude Sonnet',
      connected_tools: ['Calendar', 'GitHub', 'Tasks'],
      connected_tools_count: 3,
      top_skills: ['release-notes', 'code-review', 'daily-briefing'],
      agents_created: 12,
      agentfiles_count: 5,
    })
  }
  if (pathname === '/setup' || pathname.startsWith('/setup/')) {
    return jsonResponse({
      ok: true,
      onboarded: true,
      steps: [],
      demo: true,
    })
  }

  // Secrets (/api/secrets*)
  if (pathname === '/secrets/key-status') {
    return jsonResponse({
      google_oauth_available: false,
      google_connected: true,
      anthropic: true,
      gemini: true,
      openai: true,
      anthropic_source: 'keychain',
      gemini_source: 'keychain',
    })
  }
  if (pathname === '/secrets' || pathname.startsWith('/secrets/')) {
    if (method === 'GET') {
      return jsonResponse({
        keys: ['GITHUB_TOKEN', 'SENTRY_AUTH_TOKEN'],
        secrets: [
          { name: 'GITHUB_TOKEN', available: true },
          { name: 'SENTRY_AUTH_TOKEN', available: true },
        ],
      })
    }
    return jsonResponse({ ok: true, demo: true })
  }

  // Briefing (/api/briefing*)
  if (pathname === '/briefing/dismiss' && method === 'POST') {
    state.briefingDismissed = true
    return jsonResponse({ ok: true })
  }
  if (pathname === '/briefing/undismiss' && method === 'POST') {
    state.briefingDismissed = false
    return jsonResponse({ ok: true })
  }
  if (pathname === '/briefing/wrapup/dismiss' && method === 'POST') {
    state.wrapupDismissed = true
    return jsonResponse({ ok: true })
  }
  if (pathname === '/briefing/wrapup') {
    const closedTasks = state.tasks.filter((t) => t.status === 'closed')
    const openTasks = state.tasks.filter((t) => t.status !== 'closed')
    const completedAgents = state.agents.filter((a) => a.status === 'completed')
    return jsonResponse({
      show: !state.wrapupDismissed,
      dismissed: state.wrapupDismissed,
      summary: `Demo wrap-up: ${closedTasks.length} ${closedTasks.length === 1 ? 'task' : 'tasks'} closed, ${completedAgents.length} ${completedAgents.length === 1 ? 'agent' : 'agents'} finished, and ${openTasks.length} ${openTasks.length === 1 ? 'task' : 'tasks'} ready for tomorrow.`,
      closed_today: closedTasks.map((t) => ({ id: t.id, title: t.title, priority: t.priority })),
      closed_today_count: closedTasks.length,
      carry_over_tasks: openTasks.slice(0, 3).map((t) => ({ id: t.id, title: t.title, priority: t.priority })),
      agent_runs_today: completedAgents.map((a) => ({
        name: a.name,
        task: a.task ?? a.description ?? '',
        status: a.status,
      })),
      commits_today: [],
      tomorrow_first_event: null,
    })
  }
  if (pathname === '/briefing' || pathname.startsWith('/briefing/')) {
    const openTasks = state.tasks.filter((t) => t.status !== 'closed')
    const runningAgents = state.agents.filter((a) => a.status === 'running').length
    return jsonResponse({
      show: !state.briefingDismissed,
      briefing: `Good morning! You have ${openTasks.length} open tasks for KeyCraft 65, ${runningAgents} active Claude agents working in parallel, and 1 review waiting for your approval.`,
      action_items: openTasks.slice(0, 2).map((t) => ({
        type: 'close_task',
        label: t.title,
        action_url: '/tasks',
        context: `${t.priority} demo task`,
      })),
      reminders_today: [],
    })
  }

  // Usage (/api/usage*)
  if (pathname === '/usage' || pathname.startsWith('/usage/')) {
    const nowMs = Date.now()
    const nowSec = Math.floor(nowMs / 1000)
    const nowIso = new Date(nowMs).toISOString()
    const todayKey = todayDateKey(nowMs)
    const observedSec = nowSec - 180
    const observedIso = new Date(observedSec * 1000).toISOString()

    const claudeFiveReset = nowSec + 2 * 3600 + 15 * 60
    const claudeSevenReset = nowSec + 3 * 86400
    const claudeQuotaWindows: QuotaWindowSnapshot[] = [
      {
        window_key: 'five_hour',
        label: '5-hour window',
        status: 'ok',
        used_percent: 34,
        resets_at_epoch: claudeFiveReset,
        resets_at_iso: new Date(claudeFiveReset * 1000).toISOString(),
        observed_at_epoch: observedSec,
        observed_at_iso: observedIso,
        is_expired: false,
      },
      {
        window_key: 'seven_day',
        label: '7-day window',
        status: 'ok',
        used_percent: 58,
        resets_at_epoch: claudeSevenReset,
        resets_at_iso: new Date(claudeSevenReset * 1000).toISOString(),
        observed_at_epoch: observedSec,
        observed_at_iso: observedIso,
        is_expired: false,
      },
    ]

    const codexFiveReset = nowSec + 3 * 3600
    const codexSevenReset = nowSec + 4 * 86400
    const codexQuotaWindows: QuotaWindowSnapshot[] = [
      {
        window_key: 'five_hour',
        label: '5-hour window',
        status: 'ok',
        used_percent: 26,
        resets_at_epoch: codexFiveReset,
        resets_at_iso: new Date(codexFiveReset * 1000).toISOString(),
        observed_at_epoch: observedSec,
        observed_at_iso: observedIso,
        is_expired: false,
      },
      {
        window_key: 'seven_day',
        label: '7-day window',
        status: 'ok',
        used_percent: 48,
        resets_at_epoch: codexSevenReset,
        resets_at_iso: new Date(codexSevenReset * 1000).toISOString(),
        observed_at_epoch: observedSec,
        observed_at_iso: observedIso,
        is_expired: false,
      },
    ]

    const makeSharedWindow = (
      base: QuotaWindowSnapshot,
      requests: number,
      tokens: number,
    ): ModelLimitWindow => ({
      requests,
      tokens,
      status: base.status,
      used_percent: base.used_percent,
      resets_at_epoch: base.resets_at_epoch,
      resets_at_iso: base.resets_at_iso,
      observed_at_epoch: base.observed_at_epoch,
      observed_at_iso: base.observed_at_iso,
      is_expired: base.is_expired,
      scope: 'provider_shared',
    })

    const makeActivityWindow = (requests: number, tokens: number): ModelLimitWindow => ({
      requests,
      tokens,
      status: 'unavailable',
      used_percent: null,
      resets_at_epoch: null,
      resets_at_iso: null,
      observed_at_epoch: null,
      observed_at_iso: null,
      is_expired: false,
      scope: 'activity_only',
    })

    const claudeModelLimits: ModelLimitSnapshot[] = [
      { id: 'claude-opus-5-6', name: 'Opus 5.6', r5: 2, t5: 4200, r7: 9, t7: 28400, used: nowSec - 900 },
      { id: 'claude-sonnet-5-6', name: 'Sonnet 5.6', r5: 6, t5: 10000, r7: 28, t7: 64200, used: observedSec },
      { id: 'claude-opus-5-5', name: 'Opus 5.5', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-fable-5-2', name: 'Fable 5.2', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-sonnet-5-5', name: 'Sonnet 5.5', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-haiku-5-5', name: 'Haiku 5.5', r5: 0, t5: 0, r7: 5, t7: 9100, used: nowSec - 86400 },
      { id: 'claude-opus-4-7', name: 'Opus 4.7', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-opus-4-6', name: 'Opus 4.6', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-sonnet-4-6', name: 'Sonnet 4.6', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'claude-haiku-4-5-20251001', name: 'Haiku 4.5', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
    ].map((m) => ({
      model_id: m.id,
      display_name: m.name,
      provider: 'claude' as const,
      last_used_epoch: m.used,
      five_hour: makeSharedWindow(claudeQuotaWindows[0], m.r5, m.t5),
      seven_day: makeSharedWindow(claudeQuotaWindows[1], m.r7, m.t7),
    }))

    const geminiModelLimits: ModelLimitSnapshot[] = [
      { id: 'gemini-3.1-pro', name: 'Gemini 3.1 Pro', r5: 2, t5: 3100, r7: 7, t7: 14800, used: nowSec - 1200 },
      { id: 'gemini-3.5-flash', name: 'Gemini 3.5 Flash', r5: 0, t5: 0, r7: 3, t7: 4200, used: nowSec - 43200 },
      { id: 'gemini-3.1-flash-lite', name: 'Gemini 3.1 Flash Lite', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'gemini-2.5-pro', name: 'Gemini 2.5 Pro', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
    ].map((m) => ({
      model_id: m.id,
      display_name: m.name,
      provider: 'gemini' as const,
      last_used_epoch: m.used,
      five_hour: makeActivityWindow(m.r5, m.t5),
      seven_day: makeActivityWindow(m.r7, m.t7),
    }))

    const codexModelLimits: ModelLimitSnapshot[] = [
      { id: 'gpt-6.3-astra', name: 'GPT-6.3-Astra', r5: 4, t5: 8900, r7: 14, t7: 34200, used: nowSec - 600 },
      { id: 'gpt-6.2-astra', name: 'GPT-6.2-Astra', r5: 0, t5: 0, r7: 4, t7: 8400, used: nowSec - 86400 },
      { id: 'gpt-6.2-sol', name: 'GPT-6.2-Sol', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'gpt-6.1-terra', name: 'GPT-6.1 Terra', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
      { id: 'gpt-6.1-sol', name: 'GPT-6.1-Sol', r5: 0, t5: 0, r7: 0, t7: 0, used: null },
    ].map((m) => ({
      model_id: m.id,
      display_name: m.name,
      provider: 'codex' as const,
      last_used_epoch: m.used,
      five_hour: makeSharedWindow(codexQuotaWindows[0], m.r5, m.t5),
      seven_day: makeSharedWindow(codexQuotaWindows[1], m.r7, m.t7),
    }))

    if (pathname === '/usage/model-limits') {
      const payload: ModelLimitsResponse = {
        ledger_revision: 1,
        claude: {
          quota_windows: claudeQuotaWindows,
          model_limits: claudeModelLimits,
        },
        gemini: {
          quota_windows: [],
          model_limits: geminiModelLimits,
        },
        codex: {
          quota_windows: codexQuotaWindows,
          model_limits: codexModelLimits,
        },
      }
      return jsonResponse(payload)
    }

    return jsonResponse({
      ledger_revision: 1,
      indexed_at: nowIso,
      allow_paid_fallback: false,
      codex_enabled: true,
      claude: {
        auth_source: 'claude_plan',
        connection_state: 'ready',
        plan_tier: 'Pro',
        account_label: 'Demo Claude plan',
        billing_kind: 'plan',
        billing_method: 'subscription',
        messages_today: 8,
        requests_today: 8,
        tokens_today: 14200,
        total_messages: 42,
        total_requests: 42,
        recent_daily: [
          { date: todayKey, messages: 8, requests: 8, input_tokens: 11200, output_tokens: 3000, total_tokens: 14200 },
        ],
        quota_available: true,
        quota_note: 'Demo workspace usage sample.',
        quota_windows: claudeQuotaWindows,
        model_limits: claudeModelLimits,
        manage_url: null,
      },
      gemini: {
        auth_source: 'antigravity',
        connection_state: 'ready',
        plan_tier: 'Standard',
        account_label: 'Demo Google plan',
        billing_kind: 'plan',
        billing_method: 'subscription',
        messages_today: 2,
        requests_today: 2,
        tokens_today: 3100,
        total_messages: 10,
        total_requests: 10,
        recent_daily: [
          { date: todayKey, messages: 2, requests: 2, input_tokens: 2400, output_tokens: 700, total_tokens: 3100 },
        ],
        quota_available: true,
        quota_note: 'Demo workspace usage sample.',
        quota_windows: [],
        model_limits: geminiModelLimits,
        manage_url: null,
      },
      codex: {
        auth_source: 'chatgpt_plan',
        connection_state: 'ready',
        plan_tier: 'Plus',
        account_label: 'Demo ChatGPT plan',
        billing_kind: 'plan',
        billing_method: 'subscription',
        messages_today: 4,
        requests_today: 4,
        tokens_today: 8900,
        total_messages: 18,
        total_requests: 18,
        recent_daily: [
          { date: todayKey, messages: 4, requests: 4, input_tokens: 7100, output_tokens: 1800, total_tokens: 8900 },
        ],
        quota_available: true,
        quota_note: 'Demo workspace usage sample.',
        quota_windows: codexQuotaWindows,
        model_limits: codexModelLimits,
        manage_url: null,
      },
    })
  }

  // Costs (/api/costs*)
  if (pathname === '/costs/savings') {
    return jsonResponse({
      available: true,
      savings_usd: 4.82,
      cache_efficiency_pct: 78,
      compression_pct: 42,
      cost_without_ostk_usd: 8.4,
      cost_with_ostk_usd: 3.58,
      conversation_cache_pct: 72,
      conversation_cache_tokens: 18400,
      conversation_cache_read_tokens: 14200,
      conversation_cache_creation_tokens: 4200,
      subscription_savings_usd: 4.82,
      subscription_input_tokens: 18500,
      subscription_output_tokens: 4600,
      squash_tokens_saved: 6200,
      period: searchParams.get('period') ?? 'week',
    })
  }
  if (pathname === '/costs/kernel-cache') {
    return jsonResponse({
      api_calls: 24,
      cache_read_tokens: 18400,
      cache_create_tokens: 4600,
      cache_create_5m_tokens: 3200,
      cache_create_1h_tokens: 1400,
      hit_rate_pct: 80,
      invalidation_events: 1,
    })
  }
  if (pathname === '/costs/local-sources') {
    if (method === 'POST') {
      state.localSources = {
        ...state.localSources,
        ...(typeof body.claude_history === 'boolean' ? { claude_history: body.claude_history } : {}),
        ...(typeof body.codex_history === 'boolean' ? { codex_history: body.codex_history } : {}),
        ...(typeof body.gemini_history === 'boolean' ? { gemini_history: body.gemini_history } : {}),
      }
    }
    return jsonResponse(state.localSources)
  }
  if (pathname === '/costs/clear-ledger' && method === 'POST') {
    return jsonResponse({ ok: true })
  }
  if (pathname === '/costs' || pathname.startsWith('/costs/')) {
    const period = searchParams.get('period') ?? 'week'
    const scope = searchParams.get('scope') === 'youros' ? 'youros' : 'all'
    const nowMs = Date.now()
    const nowIso = new Date(nowMs).toISOString()
    const todayKey = todayDateKey(nowMs)
    return jsonResponse({
      ledger_revision: 1,
      indexed_at: nowIso,
      pricing_version: 'demo-1',
      scope,
      period,
      total_budget: 0,
      total_cost_usd: 0,
      total_input_tokens: 18500,
      total_input_tokens_with_cache: 23100,
      total_output_tokens: 4600,
      total_reasoning_tokens: 0,
      total_cache_read_tokens: 14200,
      total_cache_creation_tokens: 4600,
      total_tokens: 23100,
      context_reuse_pct: 78,
      event_count: 14,
      model_request_count: 14,
      agent_count: state.agents.length,
      by_provider: [
        {
          provider: 'claude',
          label: 'Claude',
          requests: 8,
          new_input_tokens: 5200,
          cache_read_tokens: 6000,
          cache_write_tokens: 1200,
          total_input_tokens: 11200,
          output_tokens: 3000,
          reasoning_tokens: 0,
          total_tokens: 14200,
          billing_method: 'subscription',
          estimated_api_charges_usd: 0,
          subscription_api_equivalent_usd: 2.95,
        },
        {
          provider: 'codex',
          label: 'Codex',
          requests: 4,
          new_input_tokens: 4100,
          cache_read_tokens: 3000,
          cache_write_tokens: 0,
          total_input_tokens: 7100,
          output_tokens: 1800,
          reasoning_tokens: 0,
          total_tokens: 8900,
          billing_method: 'subscription',
          estimated_api_charges_usd: 0,
          subscription_api_equivalent_usd: 1.87,
        },
      ],
      by_model: [
        {
          model: 'claude-sonnet',
          provider: 'claude',
          count: 8,
          requests: 8,
          total_budget: 0,
          input_tokens: 11200,
          output_tokens: 3000,
          total_tokens: 14200,
          billing_kind: 'plan',
          billing_method: 'subscription',
          pricing_status: 'priced',
        },
        {
          model: 'codex',
          provider: 'codex',
          count: 4,
          requests: 4,
          total_budget: 0,
          input_tokens: 7100,
          output_tokens: 1800,
          total_tokens: 8900,
          billing_kind: 'plan',
          billing_method: 'subscription',
          pricing_status: 'priced',
        },
      ],
      by_date: [
        {
          date: todayKey,
          count: 12,
          requests: 12,
          total_budget: 0,
          input_tokens: 18300,
          output_tokens: 4800,
          total_tokens: 23100,
        },
      ],
      by_type: [
        { event: 'chat', count: 10, total_budget: 0, input_tokens: 12000, output_tokens: 3200 },
        { event: 'agent', count: 2, total_budget: 0, input_tokens: 6300, output_tokens: 1600 },
      ],
      by_project: [],
      by_journey: [],
      agents: [
        {
          id: 'demo-cost-1',
          name: 'keyboard-preview-ui',
          event: 'agent',
          provider: 'claude',
          origin: 'youros',
          model: 'claude-sonnet',
          budget: 0,
          input_tokens: 11200,
          output_tokens: 3000,
          total_tokens: 14200,
          timestamp: isoAgo(12, nowMs),
          billing_kind: 'plan',
          billing_method: 'subscription',
          pricing_status: 'priced',
        },
      ],
      billing_buckets: {
        plan_tokens: 23100,
        plan_runs: 12,
        api_spend_usd: 0,
        api_runs: 0,
        estimated_api_equivalent_usd: 4.82,
        estimated_runs: 0,
        unavailable_runs: 0,
      },
      billing_breakdown: {
        subscription_tokens: 23100,
        subscription_requests: 12,
        subscription_pct: 100,
        metered_api_tokens: 0,
        metered_api_requests: 0,
        metered_api_pct: 0,
        unknown_tokens: 0,
        unknown_requests: 0,
        unknown_pct: 0,
      },
      cost_estimates: {
        estimated_api_charges_usd: 0,
        priced_metered_requests: 0,
        unpriced_metered_requests: 0,
        subscription_api_equivalent_usd: 4.82,
        priced_subscription_requests: 12,
        unpriced_subscription_requests: 0,
        pricing_version: 'demo-1',
        pricing_verified_date: todayKey,
      },
      local_sources: state.localSources,
    })
  }

  // Recall / Transcripts (/api/transcripts and /api/transcripts/:id)
  if (pathname === '/transcripts' && method === 'GET') {
    const search = (searchParams.get('search') ?? '').trim().toLowerCase()
    const kind = (searchParams.get('kind') ?? '').trim().toLowerCase()
    const dateRange = (searchParams.get('date_range') ?? 'all').trim().toLowerCase()
    const nowMs = Date.now()
    const maxAgeMs =
      dateRange === 'today'
        ? 24 * 60 * 60 * 1000
        : dateRange === 'week'
          ? 7 * 24 * 60 * 60 * 1000
          : dateRange === 'month'
            ? 30 * 24 * 60 * 60 * 1000
            : null

    const filtered = state.transcripts.filter((t) => {
      if (kind && kind !== 'all' && t.kind.toLowerCase() !== kind) {
        return false
      }
      if (maxAgeMs !== null) {
        const ts = Date.parse(t.started_at_iso)
        if (Number.isFinite(ts) && nowMs - ts > maxAgeMs) {
          return false
        }
      }
      if (search) {
        const haystack = [
          t.name,
          t.friendly_title,
          t.friendly_preview,
          t.first_message,
          t.repo,
          ...t.messages.map((m) => m.text),
        ]
          .join(' ')
          .toLowerCase()
        if (!haystack.includes(search)) {
          return false
        }
      }
      return true
    })

    const summaries = filtered.map((t) => ({
      session_id: t.session_id,
      name: t.name,
      friendly_title: t.friendly_title,
      friendly_preview: t.friendly_preview,
      repo: t.repo,
      project: t.project,
      cwd: t.cwd,
      started_at: t.started_at,
      started_at_iso: t.started_at_iso,
      kind: t.kind,
      entrypoint: t.entrypoint,
      first_message: t.first_message,
      message_counts: t.message_counts,
      file_size_bytes: t.file_size_bytes,
    }))
    return jsonResponse({ transcripts: summaries, total: summaries.length })
  }
  const transcriptDetailMatch = /^\/transcripts\/([^/]+)$/.exec(pathname)
  if (transcriptDetailMatch && method === 'GET') {
    const sessionId = decodeURIComponent(transcriptDetailMatch[1])
    const found = state.transcripts.find((t) => t.session_id === sessionId)
    if (!found) {
      return jsonResponse({ detail: 'Transcript not found' }, 404)
    }
    return jsonResponse({
      session_id: found.session_id,
      name: found.name,
      cwd: found.cwd,
      started_at: found.started_at,
      kind: found.kind,
      total_messages: found.messages.length,
      messages: found.messages,
    })
  }

  // Universal Search & Recall Search (/api/search, /api/search/recall, /api/docs/recent)
  if (pathname === '/search' && method === 'GET') {
    const q = (searchParams.get('q') ?? '').trim().toLowerCase()
    const matchingTasks = q
      ? state.tasks.filter((t) =>
          `${t.title} ${t.description ?? ''} ${(t.tags ?? []).join(' ')} ${t.priority}`
            .toLowerCase()
            .includes(q),
        )
      : state.tasks
    return jsonResponse({
      query: q,
      tasks: matchingTasks.map((t) => ({
        id: t.id,
        priority: t.priority,
        title: t.title,
        status: t.status,
      })),
    })
  }
  if (pathname === '/search/recall' && method === 'GET') {
    const q = (searchParams.get('q') ?? '').trim().toLowerCase()
    const hits = state.transcripts
      .filter((t) => {
        if (!q) return true
        const haystack = [
          t.friendly_title,
          t.friendly_preview,
          t.first_message,
          ...t.messages.map((m) => m.text),
        ]
          .join(' ')
          .toLowerCase()
        return haystack.includes(q)
      })
      .map((t) => ({
        session_id: t.session_id,
        title: t.friendly_title,
        snippet: t.friendly_preview,
        date: t.started_at_iso,
        app: 'claude',
      }))
      .filter((hit) => {
        const [app, since, until] = ['app', 'since', 'until'].map((key) => searchParams.get(key))
        const when = Date.parse(hit.date)
        return (!app || hit.app === app) && (!since || when >= Date.parse(since)) && (!until || when < Date.parse(until))
      })
    return jsonResponse({ hits })
  }
  if (pathname === '/docs/recent' && method === 'GET') {
    return jsonResponse({
      files: state.specs.map((s) => ({
        name: s.filename,
        path: s.path,
        title: s.title,
        snippet: s.body.slice(0, 140),
      })),
    })
  }

  // Backlog (/api/backlog*)
  if (pathname === '/backlog' || pathname.startsWith('/backlog/')) {
    return jsonResponse({
      docs: state.specs,
      specs: state.specs,
      tasks: state.tasks,
    })
  }

  // Calendar (/api/calendar*)
  if (pathname === '/calendar/auth/status') {
    return jsonResponse({ authenticated: false, email: null })
  }
  if (pathname === '/calendar/events' || pathname.startsWith('/calendar/')) {
    return jsonResponse({ events: [] })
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
      `your sample workspace currently has ${openCount} open ${openCount === 1 ? 'task' : 'tasks'} `,
      `and ${runningCount} ${runningCount === 1 ? 'agent' : 'agents'} running. `,
      'Pair your computer anytime to chat with your real projects and files.',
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
