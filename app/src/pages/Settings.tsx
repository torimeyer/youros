import { ChatGptPlanCard } from "../components/ChatGptPlanCard";
import { useChatModels } from "../lib/chatModels";
import { GeminiPlanStatus, type AntigravityStatus } from "../components/GeminiPlanStatus";
import { useState, useEffect, useRef } from 'react';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import GuardrailsPanel from '../components/GuardrailsPanel';
import SpecSyncSettingsCard from '../components/SpecSyncSettingsCard';
import WebhookTriggersPanel from '../components/WebhookTriggersPanel';
import SecretProxyPanel from '../components/SecretProxyPanel';
import { useAppStore, PROVIDER_TO_MODEL, DEFAULT_MOBILE_NAV_PINS, type AccentColor } from '../stores/app';
import { ALL_MOBILE_NAV_ITEMS } from '../components/MobileBottomNav';
import Icon from '../components/Icon';
import PageShell from '../components/PageShell';
import SettingsMenu, { SettingsGroup, type SettingsMenuSection } from '../components/SettingsMenu';
import { PageHeader } from '../components/ui';
import ConfirmModal from '../components/ConfirmModal';
import { useConfirm } from '../hooks/useConfirm';
import { api } from '../lib/api';
import { announceClaudeChoice, choiceFromPicker, choiceFromSettings, onClaudeChoice } from '../lib/claudeChoice';
import { fetchedSettingsValueIsStale } from '../lib/settingsWriteBarrier';
import { reportError } from '../lib/reportError';
import { useNotificationStore } from '../stores/notifications';

// →2777 CHANGE 3: tracks the os_name value most recently queued for saving
// via onChange so handleOsNameBlur can skip a duplicate PATCH on blur/navigate.
let lastQueuedOsName: string | undefined = undefined

function notifySettingsSaveError(): void {
  useNotificationStore.getState().addPersistentToast({
    id: `settings-save-error-${Date.now()}`,
    type: 'error',
    title: "Couldn't save",
    body: "Couldn't save your settings change. Check that the app is running and try again.",
  })
}
import { isPushSupported, isSubscribed, subscribe as pushSubscribe, unsubscribe as pushUnsubscribe } from '../lib/pushNotifications';
import SlackConnect from '../components/SlackConnect';
import { GithubSetupCard } from '../components/OnboardingWizard';
import AtlassianConnect from '../components/AtlassianConnect';
import CustomVerbs from '../components/CustomVerbs';
import McpInstaller from '../components/McpInstaller';
import AiToolImporter from '../components/AiToolImporter';
import { parseMemoryProvenance } from '../lib/parseMemoryProvenance';
import { isMacOs } from '../lib/platform';
import { PhoneAccessSettings } from '../components/PhoneAccessSettings';
import { apiFetch, isLikelyRemoteOrigin, isRemoteSessionActive } from '../lib/remoteCsrf';
import { clearAllRemoteClientState } from '../lib/remoteSessionCleanup';
import { isNativeIos } from '../lib/serverOrigin';
import * as nativeBridge from '../lib/nativeBridge';
import {
  APNS_TOKEN_KEYCHAIN_KEY,
  keychainGet,
  openExternalUrl,
  registerNativeApnsPush,
  unregisterNativeApnsPush,
} from '../lib/nativeBridge';
import { isDemoMode, useDemoMode } from '../lib/demoMode';
import { savedSwitch } from '../lib/notificationSwitches';
import { ResizableTextarea } from '../components/ui/ResizableTextarea';
import MemoryDrawer, { type DecisionsLedgerResponse } from '../components/MemoryDrawer';
import { copyTextToClipboard } from '../lib/clipboard';
import { ACTIVE_REPO_CHANGED_EVENT } from '../components/RepoSwitcher';
import { useUpgradeStatus } from '../hooks/useUpgradeStatus';

type CliLinkTarget = 'CLAUDE.md' | 'AGENTS.md' | 'GEMINI.md';

interface CliLinkEntry {
  exists: boolean;
  linked: boolean;
  managed_linked: boolean;
}

interface DecisionsCliLinksResponse {
  mirror_path?: string;
  display_mirror_path?: string;
  is_portable?: boolean;
  portability_warning?: string | null;
  repo_root?: string | null;
  links?: Partial<Record<CliLinkTarget, CliLinkEntry>>;
  providers?: Array<
    CliLinkEntry & {
      id?: string;
      label?: string;
      filename?: CliLinkTarget;
      target?: CliLinkTarget;
    }
  >;
}

type SettingsDecisionsLedgerResponse = DecisionsLedgerResponse & {
  display_mirror_path?: string;
};

const CLI_LINK_PROVIDERS: Array<{ target: CliLinkTarget; label: string }> = [
  { target: 'CLAUDE.md', label: 'Claude Code' },
  { target: 'AGENTS.md', label: 'Codex' },
  { target: 'GEMINI.md', label: 'Gemini CLI' },
];

const DEFAULT_RELEASES_URL = 'https://github.com/torimeyer/youros/releases';

const EMPTY_CLI_LINKS: Record<CliLinkTarget, CliLinkEntry> = {
  'CLAUDE.md': { exists: false, linked: false, managed_linked: false },
  'AGENTS.md': { exists: false, linked: false, managed_linked: false },
  'GEMINI.md': { exists: false, linked: false, managed_linked: false },
};

function formatVersionTag(raw?: string): string | null {
  if (!raw || raw === 'unknown') return null;
  const clean = raw.trim().replace(/^v/, '');
  return clean ? `v${clean}` : null;
}

function formatCheckedAt(raw?: string): string | null {
  if (!raw) return null;
  const parsed = Date.parse(raw);
  if (Number.isNaN(parsed)) return null;
  return new Date(parsed).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

function normalizeCliLinksResponse(
  res?: DecisionsCliLinksResponse | null,
): Record<CliLinkTarget, CliLinkEntry> {
  const next: Record<CliLinkTarget, CliLinkEntry> = {
    'CLAUDE.md': { ...EMPTY_CLI_LINKS['CLAUDE.md'] },
    'AGENTS.md': { ...EMPTY_CLI_LINKS['AGENTS.md'] },
    'GEMINI.md': { ...EMPTY_CLI_LINKS['GEMINI.md'] },
  };
  if (Array.isArray(res?.providers)) {
    for (const entry of res.providers) {
      const target = entry?.filename || entry?.target;
      if (target && target in next) {
        next[target] = {
          exists: Boolean(entry.exists),
          linked: Boolean(entry.linked),
          managed_linked: Boolean(entry.managed_linked),
        };
      }
    }
  } else if (res?.links && typeof res.links === 'object') {
    for (const { target } of CLI_LINK_PROVIDERS) {
      const entry = res.links[target];
      if (entry) {
        next[target] = {
          exists: Boolean(entry.exists),
          linked: Boolean(entry.linked),
          managed_linked: Boolean(entry.managed_linked),
        };
      }
    }
  }
  return next;
}

const PUSH_OPT_OUT_FALLBACK_KEY = 'youros_native_push_opted_out';
const DISCONNECT_OFFLINE_WARNING =
  'Disconnected on this device. Your Mac could not be reached, so revoke this device in yourOS Settings on your Mac when it wakes up.';
const DISCONNECT_LOGOUT_TIMEOUT_MS = 3000;

async function isNativePushOptedOutSafe(): Promise<boolean> {
  const bridge = nativeBridge as unknown as {
    isNativePushOptedOut?: () => Promise<boolean> | boolean;
  };
  if (typeof bridge.isNativePushOptedOut === 'function') {
    try {
      return Boolean(await bridge.isNativePushOptedOut());
    } catch {
      return false;
    }
  }
  try {
    if (!isDemoMode() && typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage.getItem(PUSH_OPT_OUT_FALLBACK_KEY) === '1';
    }
  } catch {
    // Ignore storage errors.
  }
  return false;
}

async function setNativePushOptedOutSafe(optedOut: boolean): Promise<void> {
  const bridge = nativeBridge as unknown as {
    setNativePushOptedOut?: (optedOut: boolean) => Promise<void> | void;
  };
  if (typeof bridge.setNativePushOptedOut === 'function') {
    await bridge.setNativePushOptedOut(optedOut);
    return;
  }
  try {
    if (!isDemoMode() && typeof window !== 'undefined' && window.localStorage) {
      if (optedOut) {
        window.localStorage.setItem(PUSH_OPT_OUT_FALLBACK_KEY, '1');
      } else {
        window.localStorage.removeItem(PUSH_OPT_OUT_FALLBACK_KEY);
      }
    }
  } catch {
    // Ignore storage errors.
  }
}


type AgentPermissionMode = 'autonomous' | 'ask_before_edits';
type ReviewGateReviewer = 'codex' | 'claude' | 'gemini';

const REVIEW_GATE_OPTIONS: {
  value: ReviewGateReviewer;
  label: string;
  providerName: string;
}[] = [
  {
    value: 'codex',
    label: 'Codex',
    providerName: 'OpenAI',
  },
  {
    value: 'claude',
    label: 'Claude',
    providerName: 'Anthropic',
  },
  {
    value: 'gemini',
    label: 'Gemini (requires paid API key or eligible Workspace account)',
    providerName: 'Google',
  },
];

const AGENT_PERMISSION_OPTIONS: {
  value: AgentPermissionMode;
  label: string;
  description: string;
}[] = [
  {
    value: 'autonomous',
    label: 'Autonomous (default)',
    description:
      'Agents and Claude chat run commands and edit files automatically without pausing on every step. Best for parallel background work.',
  },
  {
    value: 'ask_before_edits',
    label: 'Ask before running commands or editing files',
    description:
      'Switches Claude sessions out of auto-approve mode so commands and file edits ask for confirmation first. Applies to new sessions and turns.',
  },
];

interface SettingsData {
  dark_mode?: boolean;
  files_dir?: string | null;
  accent_color?: string;
  os_name?: string;
  features?: Record<string, boolean>;
  provider?: string;
  model?: string;
  notifications?: Record<string, boolean>;
  quiet_hours_enabled?: boolean;
  quiet_hours?: boolean;
  briefing_enabled?: boolean;
  briefing_morning_time?: string;
  briefing_wrapup_enabled?: boolean;
  briefing_evening_time?: string;
  agent_permission_mode?: AgentPermissionMode;
  review_gate_enabled?: boolean;
  review_gate_reviewer?: ReviewGateReviewer | null;
  review_gate_max_revisions?: number;
  review_gate_visual_preview_enabled?: boolean;
  review_gate_preview_url?: string;
  keep_awake_on_ac?: boolean;
  [key: string]: unknown;
}

function Toggle({ checked, onChange, testId, disabled, label }: { checked: boolean; onChange: () => void; testId?: string; disabled?: boolean; label?: string; }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-pressed={checked}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onChange}
      className={`relative w-11 h-6 rounded-full transition-colors flex-shrink-0 ${checked ? 'bg-blue-500' : 'bg-slate-200 dark:bg-slate-700'} ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`}
    >
      <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform ${checked ? 'translate-x-5' : ''}`} />
    </button>
  );
}

// --- Enterprise Setup Wizard ---
const SETTINGS_SECTION_IDS = new Set([
  'ai-accounts', 'apps', 'team',
  'instructions', 'safety', 'appearance', 'phone', 'general',
]);

export default function Settings() {
  const osName = useAppStore((s) => s.osName);
  const setOsName = useAppStore((s) => s.setOsName);
  const darkMode = useAppStore((s) => s.darkMode);
  const accentColor = useAppStore((s) => s.accentColor);
  const setAccentColor = useAppStore((s) => s.setAccentColor);
  const features = useAppStore((s) => s.features);
  const setFeatures = useAppStore((s) => s.setFeatures);
  const hideFeature = useAppStore((s) => s.hideFeature);
  const showFeature = useAppStore((s) => s.showFeature);
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled);
  const enterpriseSaving = useAppStore((s) => s.enterpriseSaving);
  const enterpriseRuntimeReady = useAppStore((s) => s.enterpriseRuntimeReady);
  const setEnterpriseEnabled = useAppStore((s) => s.setEnterpriseEnabled);
  const instanceMode = useAppStore((s) => s.instanceMode);
  const greetingStyle = useAppStore((s) => s.greetingStyle);
  const mobileNavPins = useAppStore((s) => s.mobileNavPins);
  const setMobileNavPins = useAppStore((s) => s.setMobileNavPins);
  const setGreetingStyle = useAppStore((s) => s.setGreetingStyle);
  const osLabel = useAppStore((s) => s.displayOsName()) || 'yourOS';

  const { confirm, confirmProps } = useConfirm();
  const location = useLocation();
  const navigate = useNavigate();

  const [selectedProvider, setSelectedProvider] = useState<'Anthropic' | 'Google Gemini' | 'Codex'>('Anthropic');
  // Chat backend preference: "auto" picks the subscription when ready,
  // otherwise falls back to the Anthropic key. Users can force either
  // pathway from the Settings page.
  // Off unless the person turns it on: a plan that cannot answer never moves
  // to an API key, which can cost money.
  const [allowPaidFallback, setAllowPaidFallback] = useState(false);
  const [chatBackendPreference, setChatBackendPreference] = useState<'auto' | 'claude_code' | 'anthropic_api'>('auto');
  const [claudeCodeReady, setClaudeCodeReady] = useState<boolean | null>(null);
  const chatModels = useChatModels();
  const codexReady = chatModels.some((m) => m.key === 'codex' && m.state === 'ready');
  const [antigravity, setAntigravity] = useState<AntigravityStatus | null>(null);
  const [geminiCliReady, setGeminiCliReady] = useState<boolean | null>(null);
  const [recheckingClaude, setRecheckingClaude] = useState(false);
  const [recheckingGemini, setRecheckingGemini] = useState(false);
  const [apiKeys, setApiKeys] = useState<Record<string, string>>({ Anthropic: '', 'Google Gemini': '' });
  const [apiKeyVisible, setApiKeyVisible] = useState(false);
  const [selectedModel, setSelectedModel] = useState('claude-sonnet-5-6');
  const [selectedGeminiModel, setSelectedGeminiModel] = useState('gemini-3.1-pro');
  // Model list and default come from the backend so there's a single source
  // of truth. When Anthropic ships a new model we edit one file on the
  // server and the dropdown updates everywhere.
  const [anthropicModels, setAnthropicModels] = useState<{ id: string; label: string; tier: string }[]>([
    { id: 'claude-opus-5-6', label: 'Opus 5.6', tier: 'opus' },
    { id: 'claude-sonnet-5-6', label: 'Sonnet 5.6', tier: 'sonnet' },
    { id: 'claude-opus-5-5', label: 'Opus 5.5', tier: 'opus' },
    { id: 'claude-fable-5-2', label: 'Fable 5.2', tier: 'opus' },
    { id: 'claude-sonnet-5-5', label: 'Sonnet 5.5', tier: 'sonnet' },
    { id: 'claude-haiku-5-5', label: 'Haiku 5.5', tier: 'haiku' },
    { id: 'claude-opus-4-7', label: 'Opus 4.7', tier: 'opus' },
    { id: 'claude-opus-4-6', label: 'Opus 4.6', tier: 'opus' },
    { id: 'claude-sonnet-4-6', label: 'Sonnet 4.6', tier: 'sonnet' },
    { id: 'claude-haiku-4-5-20251001', label: 'Haiku 4.5', tier: 'haiku' },
  ]);
  const [geminiModels, setGeminiModels] = useState<{ id: string; label: string; tier: string }[]>([
    { id: 'gemini-3.1-pro', label: 'Gemini 3.1 Pro', tier: 'pro' },
    { id: 'gemini-3.5-flash', label: 'Gemini 3.5 Flash', tier: 'flash' },
    { id: 'gemini-3.1-flash-lite', label: 'Gemini 3.1 Flash Lite', tier: 'flash-lite' },
    { id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', tier: 'pro' },
    { id: 'gemini-2.5-flash', label: 'Gemini 2.5 Flash', tier: 'flash' },
  ]);
  const [notifications, setNotifications] = useState([
    { label: 'Agent Complete', enabled: true },
    { label: 'Agent Needs Input', enabled: true },
    { label: 'Agent Failed', enabled: true },
    { label: 'Approval Needed', enabled: true },
  ]);
  const [quietHours, setQuietHours] = useState(true);
  const [keepAwakeOnAc, setKeepAwakeOnAc] = useState(false);
  const [autoTemplateMatching, setAutoTemplateMatching] = useState(true);
  const [briefingEnabled, setBriefingEnabled] = useState(true);
  const [briefingMorningTime, setBriefingMorningTime] = useState('08:30');
  const [briefingWrapupEnabled, setBriefingWrapupEnabled] = useState(true);
  const [briefingEveningTime, setBriefingEveningTime] = useState('17:30');
  const [chatMemoryEnabled, setChatMemoryEnabled] = useState(true);
  const [chatReceiptsGateEnabled, setChatReceiptsGateEnabled] = useState(true);
  const [allowAutoCrossModelDelegation, setAllowAutoCrossModelDelegation] = useState(false);
  const [reviewGateEnabled, setReviewGateEnabled] = useState(false);
  const [reviewGateReviewer, setReviewGateReviewer] = useState<ReviewGateReviewer | null>(null);
  const [reviewGateMaxRevisions, setReviewGateMaxRevisions] = useState(2);
  const [reviewGateVisualPreviewEnabled, setReviewGateVisualPreviewEnabled] = useState(false);
  const [reviewGatePreviewUrl, setReviewGatePreviewUrl] = useState('');
  const [reviewGatePreviewUrlError, setReviewGatePreviewUrlError] = useState<string | null>(null);
  const [reviewGatePlaywrightAvailable, setReviewGatePlaywrightAvailable] = useState<boolean | null>(null);
  const [memoryContent, setMemoryContent] = useState('');
  const [decisionsDrawerOpen, setDecisionsDrawerOpen] = useState(false);
  const [decisionsActiveCount, setDecisionsActiveCount] = useState(0);
  const [decisionsMirrorPath, setDecisionsMirrorPath] = useState('.ostk/DECISIONS.md');
  const [decisionsDisplayMirrorPath, setDecisionsDisplayMirrorPath] = useState<string | null>(null);
  const [decisionsIsPortable, setDecisionsIsPortable] = useState(true);
  const [decisionsPortabilityWarning, setDecisionsPortabilityWarning] = useState<string | null>(null);
  const [decisionsRepoRoot, setDecisionsRepoRoot] = useState<string | null>(null);
  const [cliLinks, setCliLinks] = useState<Record<CliLinkTarget, CliLinkEntry>>(EMPTY_CLI_LINKS);
  const [cliLinkBusyTarget, setCliLinkBusyTarget] = useState<CliLinkTarget | null>(null);
  const [cliLinkError, setCliLinkError] = useState<string | null>(null);
  const [decisionsMirrorCopied, setDecisionsMirrorCopied] = useState(false);

  const {
    status: upgradeStatus,
    yourosBehind,
    ostkBehind,
    isDesktopMode: isDesktopUpgradeMode,
    hasUpdate,
    checking: checkingUpdates,
    updating: runningUpgrade,
    updateResult: upgradeResult,
    updateError: upgradeError,
    checkNow: checkForUpdatesNow,
    runUpdate: runUpgradeNow,
    refresh: refreshUpgradeStatus,
  } = useUpgradeStatus();

  const applyCliLinksResponse = (res?: DecisionsCliLinksResponse | null) => {
    if (!res || typeof res !== 'object') return;
    if (typeof res.display_mirror_path === 'string' && res.display_mirror_path.trim()) {
      setDecisionsDisplayMirrorPath(res.display_mirror_path.trim());
    } else if (typeof res.mirror_path === 'string' && res.mirror_path.trim()) {
      setDecisionsDisplayMirrorPath(res.mirror_path.trim());
    }
    if (typeof res.is_portable === 'boolean') {
      setDecisionsIsPortable(res.is_portable);
    }
    if ('portability_warning' in res) {
      setDecisionsPortabilityWarning(res.portability_warning ?? null);
    }
    if (typeof res.repo_root === 'string' && res.repo_root.trim()) {
      setDecisionsRepoRoot(res.repo_root.trim());
    }
    if (res.links || res.providers) {
      setCliLinks(normalizeCliLinksResponse(res));
    }
  };

  const loadDecisionsSummary = () => {
    api.get<SettingsDecisionsLedgerResponse>('/decisions/ledger')
      .then((d) => {
        if (typeof d?.active_count === 'number') {
          setDecisionsActiveCount(d.active_count);
        } else if (Array.isArray(d?.active)) {
          setDecisionsActiveCount(d.active.length);
        }
        const preferredMirrorPath =
          (typeof d?.display_mirror_path === 'string' && d.display_mirror_path.trim()) ||
          (typeof d?.mirror_path === 'string' && d.mirror_path.trim()) ||
          '';
        if (preferredMirrorPath) {
          setDecisionsMirrorPath(preferredMirrorPath);
        }
      })
      .catch(() => {});
    api.get<DecisionsCliLinksResponse>('/decisions/cli-links')
      .then((res) => {
        applyCliLinksResponse(res);
      })
      .catch(() => {});
  };

  const handleCliLinkAction = async (target: CliLinkTarget, action: 'link' | 'unlink') => {
    setCliLinkBusyTarget(target);
    setCliLinkError(null);
    try {
      const payload: { target: CliLinkTarget; action: 'link' | 'unlink'; expected_repo_root?: string } = {
        target,
        action,
      };
      if (decisionsRepoRoot) {
        payload.expected_repo_root = decisionsRepoRoot;
      }
      const res = await api.post<DecisionsCliLinksResponse & { ok?: boolean }>(
        '/decisions/cli-links',
        payload,
      );
      if (res && (res.links || res.providers)) {
        applyCliLinksResponse(res);
      } else {
        loadDecisionsSummary();
      }
    } catch (err) {
      const message =
        err instanceof Error && err.message
          ? err.message
          : `Could not ${action} ${target}.`;
      setCliLinkError(message);
    } finally {
      setCliLinkBusyTarget(null);
    }
  };
  const [savedMemoryContent, setSavedMemoryContent] = useState('');
  const [memorySaveStatus, setMemorySaveStatus] = useState<string | null>(null);
  const [memoryOverflow, setMemoryOverflow] = useState<{ overflowed: boolean; reason: string; kb: number; lines: number; total_kb: number; hard_cap: boolean } | null>(null);
  const [suggestTopicsLoading, setSuggestTopicsLoading] = useState(false);
  const [suggestedTopics, setSuggestedTopics] = useState<{ topic: string; bullets: string[] }[] | null>(null);
  const [selectedSplitBullets, setSelectedSplitBullets] = useState<Record<string, string[]>>({});
  const [standingInstructions, setStandingInstructions] = useState('');
  const [savedStandingInstructions, setSavedStandingInstructions] = useState('');
  const [standingSaveStatus, setStandingSaveStatus] = useState<string | null>(null);
  const [standingSaveIsError, setStandingSaveIsError] = useState(false);
  const [agentPermissionMode, setAgentPermissionMode] = useState<AgentPermissionMode>('autonomous');
  const [agentPermissionSaveStatus, setAgentPermissionSaveStatus] = useState<string | null>(null);
  const [agentPermissionSaveIsError, setAgentPermissionSaveIsError] = useState(false);
  const agentPermissionDirtyRef = useRef(false);
  const agentPermissionStatusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const standingSectionRef = useRef<HTMLDivElement>(null);
  // Auto-draft suggestions: the "Suggest for me" button calls the backend
  // generator, which returns 5-10 candidate instructions based on the
  // user's real patterns. Each row has a checkbox (default checked) and
  // an inline editable text. The Save all checked button joins the
  // checked rows with newlines and PATCHes the settings store.
  const [suggestions, setSuggestions] = useState<{ text: string; checked: boolean }[]>([]);
  const [suggestLoading, setSuggestLoading] = useState(false);
  const [suggestError, setSuggestError] = useState<string | null>(null);
  const [keySaveStatus, setKeySaveStatus] = useState<string | null>(null);
  const [googleOAuthAvailable, setGoogleOAuthAvailable] = useState(false);
  const [googleConnected, setGoogleConnected] = useState(false);
  const [keyAvailable, setKeyAvailable] = useState<Record<string, boolean>>({ Anthropic: false, 'Google Gemini': false });
  const [keySource, setKeySource] = useState<Record<string, string>>({});
  const [geminiAdvancedOpen, setGeminiAdvancedOpen] = useState(false);
  const [showOtherGeminiOptions, setShowOtherGeminiOptions] = useState(false);
  const [keyStatusLoading, setKeyStatusLoading] = useState(true);
  // Gemini provider state
  interface GeminiStatus {
    loading: boolean;
    available: boolean;
    email: string | null;
    api_error: string | null;
  }
  const [geminiStatus, setGeminiStatus] = useState<GeminiStatus>({ loading: true, available: false, email: null, api_error: null });

  // Connection-status state for Gmail, Calendar, Drive, and Slack.
  // All four are fetched in parallel on mount so every dot appears in
  // the same render tick rather than 1-2 seconds apart.
  interface ConnectionDot {
    loading: boolean;
    connected: boolean;
    label: string;
  }
  const [connectionStatus, setConnectionStatus] = useState<Record<string, ConnectionDot>>({
    Gmail: { loading: true, connected: false, label: '' },
    Calendar: { loading: true, connected: false, label: '' },
    Drive: { loading: true, connected: false, label: '' },
    Slack: { loading: true, connected: false, label: '' },
    GitHub: { loading: true, connected: false, label: '' },
    Atlassian: { loading: true, connected: false, label: '' },
  });

  // Push notification state
  const [settingsPushEnabled, setSettingsPushEnabled] = useState(false);
  const [pushToggling, setPushToggling] = useState(false);
  // Plain-language explanation shown when the toggle cannot turn on.
  const [pushMessage, setPushMessage] = useState<string | null>(null);
  const nativeIos = isNativeIos();
  const isRemotePhone = isRemoteSessionActive() || isLikelyRemoteOrigin() || nativeIos;
  const demoModeActive = useDemoMode();
  const pushSupported = !nativeIos && isPushSupported();
  const [iosPushEnabled, setIosPushEnabled] = useState(false);
  const [iosPushToggling, setIosPushToggling] = useState(false);
  const [iosPushMessage, setIosPushMessage] = useState<string | null>(null);
  const [remotePermission, setRemotePermission] = useState<string | null>(null);
  const [disconnectingDevice, setDisconnectingDevice] = useState(false);
  const [disconnectWarning, setDisconnectWarning] = useState<string | null>(null);
  const showIosPushToggle = nativeIos && !demoModeActive && remotePermission !== 'view';

  // Sync state
  const [syncConfigured, setSyncConfigured] = useState(false);
  const [syncRepoUrl, setSyncRepoUrl] = useState<string | null>(null);
  const [syncLastSynced, setSyncLastSynced] = useState<string | null>(null);
  const [syncRepoInput, setSyncRepoInput] = useState('');
  const [syncStatus, setSyncStatus] = useState<string | null>(null);
  const [syncLoading, setSyncLoading] = useState(false);
  const [syncHelpOpen, setSyncHelpOpen] = useState(false);
  const syncHelpRef = useRef<HTMLDivElement | null>(null);

  // ADHD mode
  const [adhdEnabled, setAdhdEnabled] = useState(false);
  const [adhdCheckInSeconds, setAdhdCheckInSeconds] = useState(30);
  const [adhdFocusMode, setAdhdFocusMode] = useState(false);

  const [activeSection, setActiveSection] = useState('ai-accounts');
  const [expandedConnection, setExpandedConnection] = useState<string | null>(null);
  const [filesDir, setFilesDir] = useState<string>('');
  const [projectsDir, setProjectsDir] = useState<string>('');
  const [plansBecomesSpecs, setPlansBecomesSpecs] = useState<boolean>(true);
  const [defaultConfluenceSpace, setDefaultConfluenceSpace] = useState('');
  const [wipeDataError, setWipeDataError] = useState<string | null>(null);


  useEffect(() => {
    const fetchSettings = async () => {
      // Snapshot before the request so a reply that raced a user edit can
      // be detected below (→2777, →2778).
      const osNameBeforeFetch = useAppStore.getState().osName;
      // →2777: used below to drop replies that raced a save on the wire.
      const fetchStartedAt = Date.now();
      const accentColorBeforeFetch = useAppStore.getState().accentColor;
      const defaultChatModelBeforeFetch = useAppStore.getState().defaultChatModel;
      try {
        const data = await api.get<SettingsData>('/settings');
        if (data.accent_color && useAppStore.getState().accentColor === accentColorBeforeFetch && !fetchedSettingsValueIsStale('accent_color', fetchStartedAt)) {
          // Apply the fetched color directly to the store, never through
          // setAccentColor: that setter PATCHes its value straight back to
          // the server, and a reply resolving after the user picked a new
          // color overwrote the just-saved pick with the stale one (→2778,
          // same echo as os_name in →2777). The snapshot guard skips a
          // reply that raced a change made while the request was in flight.
          // The barrier guard (→2778) skips a reply whose fetch started after
          // a save had already landed.
          if (!isDemoMode()) {
            localStorage.setItem('myos-accent-color', data.accent_color);
          }
          useAppStore.setState({ accentColor: data.accent_color as AccentColor });
        }
        if (data.os_name && useAppStore.getState().osName === osNameBeforeFetch && !fetchedSettingsValueIsStale('os_name', fetchStartedAt)) {
          // Apply the fetched name directly to the store, never through
          // setOsName: that setter PATCHes its value straight back to the
          // server, and when this GET resolves after the user saved a new
          // name (slow backend), the echo overwrote the just-saved name on
          // disk with the stale one (→2777). The snapshot guard keeps a
          // reply that arrives mid-edit from clobbering what the user
          // typed while the request was in flight.
          if (!isDemoMode()) {
            localStorage.setItem('myos-os-name', data.os_name);
          }
          useAppStore.setState({ osName: data.os_name });
        }
        if (data.dark_mode !== undefined && data.dark_mode !== darkMode && !fetchedSettingsValueIsStale('dark_mode', fetchStartedAt)) {
          // Set directly via store to avoid a toggle flash
          if (!isDemoMode()) {
            localStorage.setItem('myos-dark-mode', String(data.dark_mode));
          }
          useAppStore.setState({ darkMode: data.dark_mode });
        }
        if (data.features) {
          // Build a case-insensitive lookup so both "tasks" and "Tasks" work.
          const featureLookup: Record<string, boolean> = {};
          for (const [key, val] of Object.entries(data.features)) {
            featureLookup[key.toLowerCase()] = val as boolean;
          }
          setFeatures(
            features.map((f) => ({
              ...f,
              enabled: featureLookup[f.label.toLowerCase()] ?? f.enabled,
            }))
          );
        }
        if (data.provider === 'Anthropic' || data.provider === 'Google Gemini' || data.provider === 'Codex') {
          setSelectedProvider(data.provider);
        }
        // Load the default chat model from the saved default_model field.
        // Applied directly to the store, never through setDefaultChatModel:
        // that setter PATCHes default_model back to the server, echoing the
        // fetched (or provider-derived) value on every page load (→2778).
        // The snapshot guard skips a reply that raced a model change made
        // while the request was in flight.
        if (useAppStore.getState().defaultChatModel === defaultChatModelBeforeFetch && !fetchedSettingsValueIsStale('default_model', fetchStartedAt)) {
          if ((data as any).default_model) {
            const raw = (data as any).default_model.replace(/^@/, '');
            if (!isDemoMode()) {
              localStorage.setItem('myos-default-chat-model', raw);
            }
            useAppStore.setState({ defaultChatModel: raw });
          } else if (data.provider) {
            // Fall back to provider if default_model is not set
            const chatModel = PROVIDER_TO_MODEL[data.provider] ?? 'claude';
            if (!isDemoMode()) {
              localStorage.setItem('myos-default-chat-model', chatModel);
            }
            useAppStore.setState({ defaultChatModel: chatModel });
          }
        }
        // API keys are now stored in the system keychain, not in settings.
        // The input fields start empty. Users type a new key to save it.
        if (data.model) setSelectedModel(data.model);
        if (typeof (data as any).gemini_model === 'string' && (data as any).gemini_model) {
          setSelectedGeminiModel((data as any).gemini_model);
        }
        {
          setNotifications((prev) =>
            prev.map((n) => ({
              ...n,
              enabled: savedSwitch(n.label, { ...data, ...data.notifications }) ?? n.enabled,
            }))
          );
        }
        const hydratedQuietHours = data.quiet_hours_enabled ?? data.quiet_hours;
        if (hydratedQuietHours !== undefined) setQuietHours(hydratedQuietHours);
        if (data.keep_awake_on_ac !== undefined) setKeepAwakeOnAc(Boolean(data.keep_awake_on_ac));
        if ((data as any).files_dir) setFilesDir((data as any).files_dir);
        if ((data as any).projects_dir) setProjectsDir((data as any).projects_dir);
        if ((data as any).plans_become_specs !== undefined) setPlansBecomesSpecs(!!(data as any).plans_become_specs);
        if ((data as any).auto_template_matching !== undefined) {
          setAutoTemplateMatching((data as any).auto_template_matching);
        }
        if ((data as any).briefing_enabled !== undefined) {
          setBriefingEnabled((data as any).briefing_enabled);
        }
        if (typeof data.briefing_morning_time === 'string' && data.briefing_morning_time) {
          setBriefingMorningTime(data.briefing_morning_time);
        }
        if (data.briefing_wrapup_enabled !== undefined) {
          setBriefingWrapupEnabled(Boolean(data.briefing_wrapup_enabled));
        }
        if (typeof data.briefing_evening_time === 'string' && data.briefing_evening_time) {
          setBriefingEveningTime(data.briefing_evening_time);
        }
        if ((data as any).chat_memory_enabled !== undefined) {
          setChatMemoryEnabled((data as any).chat_memory_enabled);
        }
        if ((data as any).chat_receipts_gate_enabled !== undefined) {
          setChatReceiptsGateEnabled((data as any).chat_receipts_gate_enabled);
        }
        setAllowAutoCrossModelDelegation((data as any).allow_auto_cross_model_delegation === true);
        if (data.review_gate_enabled !== undefined) {
          setReviewGateEnabled(Boolean(data.review_gate_enabled));
        }
        if (
          data.review_gate_reviewer === 'codex' ||
          data.review_gate_reviewer === 'claude' ||
          data.review_gate_reviewer === 'gemini'
        ) {
          setReviewGateReviewer(data.review_gate_reviewer);
        } else if (data.review_gate_reviewer === null) {
          setReviewGateReviewer(null);
        }
        if (
          typeof data.review_gate_max_revisions === 'number' &&
          Number.isInteger(data.review_gate_max_revisions) &&
          data.review_gate_max_revisions >= 0 &&
          data.review_gate_max_revisions <= 5
        ) {
          setReviewGateMaxRevisions(data.review_gate_max_revisions);
        }
        if (data.review_gate_visual_preview_enabled !== undefined) {
          setReviewGateVisualPreviewEnabled(Boolean(data.review_gate_visual_preview_enabled));
        }
        if (typeof data.review_gate_preview_url === 'string') {
          setReviewGatePreviewUrl(data.review_gate_preview_url);
        }
        if (typeof (data as any).standing_instructions === 'string') {
          setStandingInstructions((data as any).standing_instructions);
          setSavedStandingInstructions((data as any).standing_instructions);
        }
        const prefRaw = (data as any).chat_backend_preference;
        if (prefRaw === 'auto' || prefRaw === 'claude_code' || prefRaw === 'anthropic_api') {
          setChatBackendPreference(prefRaw);
        }
        const permRaw = data.agent_permission_mode;
        if (!agentPermissionDirtyRef.current && (permRaw === 'autonomous' || permRaw === 'ask_before_edits')) {
          setAgentPermissionMode(permRaw);
        }
        setAllowPaidFallback((data as any).allow_paid_fallback === true);
        // ADHD mode
        const adhd = (data as any).adhd_mode;
        if (adhd) {
          if (adhd.enabled !== undefined) setAdhdEnabled(adhd.enabled);
          if (adhd.check_in_seconds !== undefined) setAdhdCheckInSeconds(adhd.check_in_seconds);
          if (adhd.focus_mode !== undefined) setAdhdFocusMode(adhd.focus_mode);
        }
        if (typeof (data as any).default_confluence_space === 'string') {
          setDefaultConfluenceSpace((data as any).default_confluence_space);
        }
      } catch {
        // API not available, use defaults
      }
    };
    fetchSettings();
    // Load per-user memory file and overflow status for the Memory editor.
    api.get<{ content: string }>('/memory')
      .then((d) => {
        const next = d.content ?? '';
        setMemoryContent(next);
        setSavedMemoryContent(next);
      })
      .catch(() => {});
    api.get<{ overflowed: boolean; reason: string; kb: number; lines: number; total_kb: number; hard_cap: boolean }>('/memory/user/overflow-status')
      .then((d) => setMemoryOverflow(d))
      .catch(() => {});
    loadDecisionsSummary();
    // Check whether the local local subscription programs are ready.
    api.get<{ claude_code_available?: boolean; gemini_cli_available?: boolean; antigravity?: AntigravityStatus }>('/settings/chat-backend-status')
      .then((data) => {
        setClaudeCodeReady(!!data.claude_code_available);
        setGeminiCliReady(!!data.gemini_cli_available);
        setAntigravity(data.antigravity ?? 'unknown');
      })
      .catch(() => {
        setClaudeCodeReady(false);
        setGeminiCliReady(false);
        setAntigravity('unknown');
      });
    // Load the current Anthropic and Gemini model lists from the server. The server
    // is the single source of truth so one edit updates every client.
    api.get<{ models?: { id: string; label: string; tier: string }[]; default?: string }>(
      '/models/anthropic',
    )
      .then((data) => {
        if (data.models && data.models.length > 0) {
          setAnthropicModels(data.models);
        }
      })
      .catch(() => {
        // Server unreachable. Keep the built-in fallback list defined above.
      });
    api.get<{ models?: { id: string; label: string; tier: string }[]; default?: string }>(
      '/models/gemini',
    )
      .then((data) => {
        if (data.models && data.models.length > 0) {
          setGeminiModels(data.models);
        }
      })
      .catch(() => {
        // Server unreachable. Keep the built-in fallback list defined above.
      });
    api.get<{ google_oauth_available?: boolean; google_connected?: boolean; anthropic?: boolean; gemini?: boolean; anthropic_source?: string; gemini_source?: string }>('/secrets/key-status')
      .then((data) => {
        setGoogleOAuthAvailable(data.google_oauth_available ?? false);
        setGoogleConnected(data.google_connected ?? false);
        setKeyAvailable({ Anthropic: data.anthropic ?? false, 'Google Gemini': data.gemini ?? false });
        setKeySource({ Anthropic: data.anthropic_source ?? 'none', 'Google Gemini': data.gemini_source ?? 'none' });
        setKeyStatusLoading(false);
      })
      .catch(() => { setKeyStatusLoading(false); });
    // Fetch Gemini availability
    api.get<{ available: boolean; email: string | null; api_error?: string | null }>('/gemini/status')
      .then((data) => setGeminiStatus({ loading: false, available: !!data.available, email: data.email ?? null, api_error: data.api_error ?? null }))
      .catch(() => setGeminiStatus({ loading: false, available: false, email: null, api_error: null }));

    // Kick off all four connection status fetches in parallel so every
    // dot renders in the same tick. Each call is cached server-side with
    // a short TTL so repeat visits return in under one millisecond.
    void (async () => {
      type GmailStatus = { authenticated: boolean; email: string | null };
      type CalStatus = { authenticated: boolean; email: string | null };
      type DriveStatus = { authenticated: boolean; email: string | null };
      type SlackStat = { connected: boolean; team_name: string };
      type GitHubStat = { connected: boolean; username?: string; login?: string };
      type AtlassianStat = { connected: boolean; email?: string; site?: string };
      const storeState = useAppStore.getState();
      const isWorkReady = storeState.enterpriseEnabled && storeState.enterpriseRuntimeReady;
      const [gmail, cal, drive, slack, github, atlassian] = await Promise.all([
        api.get<GmailStatus>('/gmail/auth/status').catch(() => ({ authenticated: false, email: null })),
        api.get<CalStatus>('/calendar/auth/status').catch(() => ({ authenticated: false, email: null })),
        api.get<DriveStatus>('/drive/auth/status').catch(() => ({ authenticated: false, email: null })),
        isWorkReady
          ? api.get<SlackStat>('/slack/status').catch(() => ({ connected: false, team_name: '' }))
          : Promise.resolve({ connected: false, team_name: '' }),
        api.get<GitHubStat>('/github/status').catch((): GitHubStat => ({ connected: false })),
        isWorkReady
          ? api.get<AtlassianStat>('/atlassian/status').catch((): AtlassianStat => ({ connected: false }))
          : Promise.resolve<AtlassianStat>({ connected: false }),
      ]);
      setConnectionStatus({
        Gmail: { loading: false, connected: !!gmail.authenticated, label: gmail.email || '' },
        Calendar: { loading: false, connected: !!cal.authenticated, label: cal.email || '' },
        Drive: { loading: false, connected: !!drive.authenticated, label: drive.email || '' },
        Slack: { loading: false, connected: !!slack.connected, label: slack.team_name || '' },
        GitHub: { loading: false, connected: !!github.connected, label: github.username || github.login || '' },
        Atlassian: { loading: false, connected: !!atlassian.connected, label: atlassian.email || atlassian.site || '' },
      });
    })();
    api.get<{ configured?: boolean; remote_url?: string | null; last_synced?: string | null }>('/sync/status')
      .then((data) => {
        setSyncConfigured(data.configured ?? false);
        setSyncRepoUrl(data.remote_url ?? null);
        setSyncLastSynced(data.last_synced ?? null);
      })
      .catch(() => {});
    api.get<{ playwright_available?: boolean }>('/review-gate/status')
      .then((data) => {
        if (typeof data?.playwright_available === 'boolean') {
          setReviewGatePlaywrightAvailable(data.playwright_available);
        }
      })
      .catch(() => {});
    // Check push subscription state
    if (pushSupported) {
      isSubscribed().then(setSettingsPushEnabled).catch(() => {});
    }
    if (nativeIos && !demoModeActive) {
      Promise.all([
        keychainGet(APNS_TOKEN_KEYCHAIN_KEY).catch(() => null),
        isNativePushOptedOutSafe(),
      ])
        .then(([token, optedOut]) => setIosPushEnabled(!optedOut && Boolean(token)))
        .catch(() => {});
      apiFetch('/api/remote-access/session', { method: 'GET' })
        .then((res) => (res.ok ? res.json() : null))
        .then((sessionData: { permission?: unknown } | null) => {
          if (typeof sessionData?.permission === 'string') {
            setRemotePermission(sessionData.permission);
          }
        })
        .catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const workRuntimeActive = enterpriseEnabled && enterpriseRuntimeReady;
  const wasWorkRuntimeActiveRef = useRef(workRuntimeActive);

  useEffect(() => {
    const wasActive = wasWorkRuntimeActiveRef.current;
    wasWorkRuntimeActiveRef.current = workRuntimeActive;
    if (!workRuntimeActive || wasActive) return;

    let cancelled = false;
    setConnectionStatus((prev) => ({
      ...prev,
      Slack: { ...prev.Slack, loading: true },
      Atlassian: { ...prev.Atlassian, loading: true },
    }));
    void (async () => {
      type SlackStat = { connected: boolean; team_name: string };
      type AtlassianStat = { connected: boolean; email?: string; site?: string };
      const [slack, atlassian] = await Promise.all([
        api.get<SlackStat>('/slack/status').catch(() => ({ connected: false, team_name: '' })),
        api.get<AtlassianStat>('/atlassian/status').catch((): AtlassianStat => ({ connected: false })),
      ]);
      if (cancelled) return;
      setConnectionStatus((prev) => ({
        ...prev,
        Slack: { loading: false, connected: !!slack.connected, label: slack.team_name || '' },
        Atlassian: { loading: false, connected: !!atlassian.connected, label: atlassian.email || atlassian.site || '' },
      }));
    })();
    return () => {
      cancelled = true;
    };
  }, [workRuntimeActive]);

  useEffect(() => {
    if (!syncHelpOpen) return;
    const handleMouseDown = (e: MouseEvent) => {
      if (syncHelpRef.current && !syncHelpRef.current.contains(e.target as Node)) {
        setSyncHelpOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSyncHelpOpen(false);
      }
    };
    document.addEventListener('mousedown', handleMouseDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleMouseDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [syncHelpOpen]);

  const handlePushToggle = async () => {
    setPushToggling(true);
    setPushMessage(null);
    try {
      if (settingsPushEnabled) {
        await pushUnsubscribe();
        setSettingsPushEnabled(false);
      } else {
        const result = await pushSubscribe();
        if (result.ok) {
          setSettingsPushEnabled(true);
        } else {
          // Keep the toggle off and say why, instead of silently flipping back.
          setSettingsPushEnabled(false);
          if (result.reason === 'blocked') {
            setPushMessage("Notifications are turned off for this site in your browser. To get alerts, open your browser's site settings, allow notifications for this site, then try again.");
          } else if (result.reason === 'dismissed') {
            setPushMessage('The permission popup was closed without an answer. Click the toggle again and choose Allow.');
          } else if (result.reason === 'unsupported') {
            setPushMessage("This browser can't show desktop notifications.");
          } else {
            setPushMessage("Couldn't turn on notifications. Check that the app is running and try again.");
          }
        }
      }
    } catch {
      setPushMessage("Couldn't update notifications. Check that the app is running and try again.");
    } finally {
      setPushToggling(false);
    }
  };

  const handleIosPushToggle = async () => {
    if (iosPushToggling) return;
    setIosPushToggling(true);
    setIosPushMessage(null);
    try {
      if (iosPushEnabled) {
        await unregisterNativeApnsPush(async (apnsToken) => {
          const res = await apiFetch('/api/push/unregister-apns', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ apns_token: apnsToken }),
          });
          if (!res.ok) {
            throw new Error(`APNs unregistration failed (${res.status})`);
          }
        });
        await setNativePushOptedOutSafe(true);
        setIosPushEnabled(false);
      } else {
        const result = await registerNativeApnsPush({
          registerWithMac: async (payload) => {
            const res = await apiFetch('/api/push/register-apns', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(payload),
            });
            if (!res.ok) {
              throw new Error(`APNs registration failed (${res.status})`);
            }
          },
        });
        if (result.ok) {
          await setNativePushOptedOutSafe(false);
          setIosPushEnabled(true);
        } else {
          setIosPushEnabled(false);
          if (result.reason === 'permission_denied') {
            setIosPushMessage(
              'Notifications are turned off for yourOS in iOS Settings. Allow notifications there, then try again.',
            );
          } else {
            setIosPushMessage(
              'Could not turn on iOS notifications right now. Check your connection and try again.',
            );
          }
        }
      }
    } catch {
      setIosPushMessage(
        iosPushEnabled
          ? 'Could not turn off iOS notifications right now. Check your connection to your Mac and try again.'
          : 'Could not update iOS notifications. Check your connection and try again.',
      );
    } finally {
      setIosPushToggling(false);
    }
  };

  const handleDisconnectDevice = async () => {
    if (disconnectingDevice) return;
    setDisconnectingDevice(true);
    setDisconnectWarning(null);
    let logoutConfirmed = false;
    try {
      if (isNativeIos()) {
        await unregisterNativeApnsPush(async (apnsToken) => {
          const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
          const timer = controller ? setTimeout(() => controller.abort(), DISCONNECT_LOGOUT_TIMEOUT_MS) : null;
          try {
            await apiFetch('/api/push/unregister-apns', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ apns_token: apnsToken }),
              signal: controller?.signal,
            });
          } finally {
            if (timer !== null) clearTimeout(timer);
          }
        }).catch(() => {});
      }
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), DISCONNECT_LOGOUT_TIMEOUT_MS) : null;
      try {
        const res = await apiFetch('/api/remote-access/logout', {
          method: 'POST',
          signal: controller?.signal,
        });
        logoutConfirmed = Boolean(res?.ok);
      } catch {
        logoutConfirmed = false;
      } finally {
        if (timer !== null) clearTimeout(timer);
      }
      await clearAllRemoteClientState();
      const warning = logoutConfirmed ? undefined : DISCONNECT_OFFLINE_WARNING;
      if (warning) {
        setDisconnectWarning(warning);
      }
      window.dispatchEvent(
        new CustomEvent('youros-session-switch', {
          detail: warning ? { reason: 'disconnect', warning } : { reason: 'disconnect' },
        }),
      );
    } finally {
      setDisconnectingDevice(false);
    }
  };

  const accentColors = [
    { color: 'bg-blue-500', name: 'blue' },
    { color: 'bg-pink-500', name: 'pink' },
    { color: 'bg-purple-500', name: 'purple' },
    { color: 'bg-cyan-500', name: 'cyan' },
    { color: 'bg-orange-500', name: 'orange' },
  ];



  const handleAccentColor = (name: string) => {
    setAccentColor(name as AccentColor);
    api.patch('/settings', { accent_color: name }).catch(notifySettingsSaveError);
  };

  const handleOsNameBlur = () => {
    // →2777 CHANGE 3: skip if onChange already queued this value, because setOsName
    // fires patchServer on every keystroke, so blur is only a backstop for
    // values that slipped through without an onChange (e.g. navigate-away
    // while the input had focus but no new typing happened).
    const currentOsName = useAppStore.getState().osName
    if (currentOsName === lastQueuedOsName) return
    lastQueuedOsName = currentOsName
    api.patch('/settings', { os_name: currentOsName }).catch(notifySettingsSaveError);
  };

  const handleChatBackendPreferenceChange = (value: 'auto' | 'claude_code' | 'anthropic_api') => {
    setChatBackendPreference(value);
    announceClaudeChoice(choiceFromSettings(value));
    api.patch('/settings', { chat_backend_preference: value }).catch(notifySettingsSaveError);
  };

  // The chat's model picker changes this too.
  useEffect(() => onClaudeChoice(({ pathway, preference }) => {
    setChatBackendPreference((before) => preference ?? (pathway ? choiceFromPicker(pathway, before).preference : before));
  }), []);

  useEffect(() => {
    return () => {
      if (agentPermissionStatusTimerRef.current) {
        clearTimeout(agentPermissionStatusTimerRef.current);
      }
    };
  }, []);

  const handleAgentPermissionModeChange = (next: AgentPermissionMode) => {
    const previous = agentPermissionMode;
    agentPermissionDirtyRef.current = true;
    setAgentPermissionMode(next);
    setAgentPermissionSaveStatus(null);
    setAgentPermissionSaveIsError(false);
    if (agentPermissionStatusTimerRef.current) {
      clearTimeout(agentPermissionStatusTimerRef.current);
    }
    api.patch('/settings', { agent_permission_mode: next })
      .then(() => {
        setAgentPermissionSaveIsError(false);
        setAgentPermissionSaveStatus('Saved');
        agentPermissionStatusTimerRef.current = setTimeout(() => {
          setAgentPermissionSaveStatus(null);
        }, 3000);
      })
      .catch(() => {
        setAgentPermissionMode(previous);
        setAgentPermissionSaveIsError(true);
        setAgentPermissionSaveStatus('Could not save. Check that the app is running and try again.');
        notifySettingsSaveError();
        agentPermissionStatusTimerRef.current = setTimeout(() => {
          setAgentPermissionSaveStatus(null);
        }, 4000);
      });
  };

  const handlePaidFallbackToggle = (value: boolean) => {
    setAllowPaidFallback(value);
    api.patch('/settings', { allow_paid_fallback: value }).catch(notifySettingsSaveError);
  };

  const handleRecheckClaudeStatus = () => {
    setRecheckingClaude(true);
    api.get<{ claude_code_available?: boolean; gemini_cli_available?: boolean; antigravity?: AntigravityStatus }>('/settings/chat-backend-status')
      .then((data) => {
        setClaudeCodeReady(!!data.claude_code_available);
        if (data.gemini_cli_available !== undefined) setGeminiCliReady(!!data.gemini_cli_available);
      })
      .catch(() => setClaudeCodeReady(false))
      .finally(() => setRecheckingClaude(false));
  };

  const handleRecheckGeminiStatus = () => {
    setRecheckingGemini(true);
    api.get<{ claude_code_available?: boolean; gemini_cli_available?: boolean; antigravity?: AntigravityStatus }>('/settings/chat-backend-status')
      .then((data) => {
        if (data.claude_code_available !== undefined) setClaudeCodeReady(!!data.claude_code_available);
        setGeminiCliReady(!!data.gemini_cli_available);
        setAntigravity(data.antigravity ?? 'unknown');
      })
      .catch(() => { setGeminiCliReady(false); setAntigravity('unknown'); })
      .finally(() => setRecheckingGemini(false));
  };


  const PROVIDER_SECRET_NAME: Record<string, string> = {
    Anthropic: 'ANTHROPIC_API_KEY',
    'Google Gemini': 'GEMINI_API_KEY',
  };

  const handleApiKeySave = () => {
    const secretName = PROVIDER_SECRET_NAME[selectedProvider];
    const value = apiKeys[selectedProvider]?.trim();
    if (secretName && value) {
      api.post('/secrets', { key: secretName, value })
        .then(() => {
          setKeySaveStatus('Saved to keychain');
          setApiKeys(prev => ({ ...prev, [selectedProvider]: '' }));
          setKeyAvailable(prev => ({ ...prev, [selectedProvider]: true }));
          setKeySource(prev => ({ ...prev, [selectedProvider]: 'keychain' }));
          setTimeout(() => setKeySaveStatus(null), 4000);
        })
        .catch(() => {
          setKeySaveStatus('Error saving');
          setTimeout(() => setKeySaveStatus(null), 4000);
        });
    }
  };

  const handleModelChange = (model: string) => {
    setSelectedModel(model);
    api.patch('/settings', { model }).catch(notifySettingsSaveError);
  };

  const handleGeminiModelChange = (model: string) => {
    setSelectedGeminiModel(model);
    api.patch('/settings', { gemini_model: model }).catch(notifySettingsSaveError);
  };

  const handleNotificationToggle = (index: number) => {
    const updated = notifications.map((n, i) =>
      i === index ? { ...n, enabled: !n.enabled } : n
    );
    setNotifications(updated);
    const notifObj: Record<string, boolean> = {};
    updated.forEach((n) => {
      notifObj[n.label] = n.enabled;
    });
    useNotificationStore.getState().setNotificationPreferences?.(notifObj);
    api.patch('/settings', { notifications: notifObj }).catch(notifySettingsSaveError);
  };

  const handleQuietHoursToggle = () => {
    const next = !quietHours;
    setQuietHours(next);
    api.patch('/settings', { quiet_hours_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleKeepAwakeToggle = () => {
    const next = !keepAwakeOnAc;
    setKeepAwakeOnAc(next);
    api.patch('/settings', { keep_awake_on_ac: next }).catch(() => {
      setKeepAwakeOnAc(!next);
      notifySettingsSaveError();
    });
  };

  const handleAutoTemplateMatchingToggle = () => {
    const next = !autoTemplateMatching;
    setAutoTemplateMatching(next);
    api.patch('/settings', { auto_template_matching: next }).catch(notifySettingsSaveError);
  };

  const handleBriefingToggle = () => {
    const next = !briefingEnabled;
    setBriefingEnabled(next);
    api.patch('/settings', { briefing_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleBriefingMorningTimeChange = (value: string) => {
    setBriefingMorningTime(value);
    api.patch('/settings', { briefing_morning_time: value }).catch(notifySettingsSaveError);
  };

  const handleBriefingWrapupToggle = () => {
    const next = !briefingWrapupEnabled;
    setBriefingWrapupEnabled(next);
    api.patch('/settings', { briefing_wrapup_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleBriefingEveningTimeChange = (value: string) => {
    setBriefingEveningTime(value);
    api.patch('/settings', { briefing_evening_time: value }).catch(notifySettingsSaveError);
  };

  const handleChatMemoryToggle = () => {
    const next = !chatMemoryEnabled;
    setChatMemoryEnabled(next);
    api.patch('/settings', { chat_memory_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleReceiptsGateToggle = () => {
    const next = !chatReceiptsGateEnabled;
    setChatReceiptsGateEnabled(next);
    api.patch('/settings', { chat_receipts_gate_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleCrossModelDelegationToggle = () => {
    const next = !allowAutoCrossModelDelegation;
    setAllowAutoCrossModelDelegation(next);
    api.patch('/settings', { allow_auto_cross_model_delegation: next }).catch(notifySettingsSaveError);
  };

  const handleReviewGateToggle = () => {
    if (!reviewGateEnabled && !reviewGateReviewer) return;
    const next = !reviewGateEnabled;
    setReviewGateEnabled(next);
    api.patch('/settings', { review_gate_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleReviewGateReviewerChange = (next: ReviewGateReviewer) => {
    setReviewGateReviewer(next);
    api.patch('/settings', { review_gate_reviewer: next }).catch(notifySettingsSaveError);
  };

  const handleReviewGateMaxRevisionsChange = (value: number) => {
    const clamped = Math.max(0, Math.min(5, Math.round(value)));
    setReviewGateMaxRevisions(clamped);
    api.patch('/settings', { review_gate_max_revisions: clamped }).catch(notifySettingsSaveError);
  };

  const handleReviewGateVisualPreviewToggle = () => {
    const next = !reviewGateVisualPreviewEnabled;
    setReviewGateVisualPreviewEnabled(next);
    api.patch('/settings', { review_gate_visual_preview_enabled: next }).catch(notifySettingsSaveError);
  };

  const handleReviewGatePreviewUrlSave = () => {
    const trimmed = reviewGatePreviewUrl.trim();
    if (trimmed) {
      let valid = false;
      try {
        const parsed = new URL(trimmed);
        valid =
          (parsed.protocol === 'http:' || parsed.protocol === 'https:') &&
          (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost');
      } catch {
        valid = false;
      }
      if (!valid) {
        setReviewGatePreviewUrlError('Use a local address starting with http://127.0.0.1 or http://localhost.');
        return;
      }
    }
    setReviewGatePreviewUrlError(null);
    api.patch('/settings', { review_gate_preview_url: trimmed }).catch(notifySettingsSaveError);
  };

  const handleAdhdToggle = () => {
    const next = !adhdEnabled;
    setAdhdEnabled(next);
    api.patch('/adhd/config', { enabled: next }).catch(notifySettingsSaveError);
  };

  const handleAdhdIntervalChange = (seconds: number) => {
    const clamped = Math.max(10, Math.min(120, seconds));
    setAdhdCheckInSeconds(clamped);
    api.patch('/adhd/config', { check_in_seconds: clamped }).catch(notifySettingsSaveError);
  };

  const handleAdhdFocusModeToggle = () => {
    const next = !adhdFocusMode;
    setAdhdFocusMode(next);
    api.patch('/adhd/config', { focus_mode: next }).catch(notifySettingsSaveError);
  };

  const handleSaveStandingInstructions = async () => {
    try {
      await api.patch('/settings', { standing_instructions: standingInstructions });
      setSavedStandingInstructions(standingInstructions);
      setStandingSaveIsError(false);
      setStandingSaveStatus('Saved');
    } catch {
      setStandingSaveIsError(true);
      setStandingSaveStatus('Could not save. Check your connection and try again.');
    } finally {
      setTimeout(() => setStandingSaveStatus(null), 3000);
    }
  };

  const handleSaveMemory = async () => {
    try {
      await api.put('/memory', { content: memoryContent });
      setSavedMemoryContent(memoryContent);
      setMemorySaveStatus('Saved');
    } catch {
      setMemorySaveStatus('Could not save. Check your connection and try again.');
    } finally {
      setTimeout(() => setMemorySaveStatus(null), 3000);
    }
  };

  const handleSuggestTopics = async () => {
    setSuggestTopicsLoading(true);
    setSuggestedTopics(null);
    try {
      const res = await api.post<{ topics: { topic: string; bullets: string[] }[] }>(
        '/memory/user/suggest-topics',
        { content: memoryContent }
      );
      setSuggestedTopics(res.topics ?? []);
    } catch {
      setSuggestedTopics([]);
    } finally {
      setSuggestTopicsLoading(false);
    }
  };

  const handleApplySplits = async (bullets: string[], topic: string) => {
    if (bullets.length === 0) return;
    try {
      await api.post('/memory/user/split-topic', { bullet_texts: bullets, topic_name: topic });
      // Reload memory content and overflow status after split.
      const [mem, status] = await Promise.all([
        api.get<{ content: string }>('/memory'),
        api.get<{ overflowed: boolean; reason: string; kb: number; lines: number; total_kb: number; hard_cap: boolean }>('/memory/user/overflow-status'),
      ]);
      setMemoryContent(mem.content ?? '');
      setMemoryOverflow(status);
      // Remove the applied bullets from suggestions.
      setSuggestedTopics(prev =>
        prev?.map(t => t.topic === topic ? { ...t, bullets: t.bullets.filter(b => !bullets.includes(b)) } : t)
            .filter(t => t.bullets.length > 0) ?? null
      );
      // Clear selections for this topic
      setSelectedSplitBullets(prev => ({ ...prev, [topic]: [] }));
    } catch {
      // Silent, bullets may have already been moved.
    }
  };

  const toggleSplitBullet = (bullet: string, topic: string) => {
    setSelectedSplitBullets(prev => {
      const current = prev[topic] ?? [];
      const next = current.includes(bullet)
        ? current.filter(b => b !== bullet)
        : [...current, bullet];
      return { ...prev, [topic]: next };
    });
  };

  // Ask the backend to draft standing instructions from the user's own
  // patterns so she never has to stare at a blank textarea.
  const handleSuggestStandingInstructions = async () => {
    setSuggestLoading(true);
    setSuggestError(null);
    try {
      const resp = await api.post<{ suggestions: string[] }>('/settings/standing-instructions/suggest', {});
      const list = Array.isArray(resp?.suggestions) ? resp.suggestions : [];
      setSuggestions(list.map((text) => ({ text, checked: true })));
      if (list.length === 0) {
        setSuggestError('No suggestions yet. Try writing a few messages first, then try again.');
      }
    } catch {
      setSuggestError('Could not get suggestions. Check your connection and try again.');
    } finally {
      setSuggestLoading(false);
    }
  };

  // Join the checked suggestions with newlines, append to any existing
  // instructions the user already has, and PATCH the settings store.
  const handleSaveCheckedSuggestions = async () => {
    const joined = suggestions
      .filter((s) => s.checked && s.text.trim().length > 0)
      .map((s) => s.text.trim())
      .join('\n');
    if (!joined) {
      setSuggestError('Pick at least one suggestion to save.');
      return;
    }
    const merged = standingInstructions.trim()
      ? `${standingInstructions.trim()}\n${joined}`
      : joined;
    try {
      await api.patch('/settings', { standing_instructions: merged });
      setStandingInstructions(merged);
      setSavedStandingInstructions(merged);
      setSuggestions([]);
      setSuggestError(null);
      setStandingSaveIsError(false);
      setStandingSaveStatus('Saved');
      setTimeout(() => setStandingSaveStatus(null), 3000);
    } catch {
      setSuggestError('Could not save. Check your connection and try again.');
    }
  };

  useEffect(() => {
    const hash = location.hash || (typeof window !== 'undefined' ? window.location.hash : '');
    const search = location.search || (typeof window !== 'undefined' ? window.location.search : '');
    const querySection = search ? new URLSearchParams(search).get('section') : null;
    if (!hash && !querySection) return;

    let targetId: string | null = null;
    let suggestTimer: number | null = null;

    // Links from elsewhere point at one card; legacy section IDs forward to their merged section.
    const cardSections: Record<string, { section: string; scrollTo?: string }> = {
      'standing-instructions': { section: 'instructions', scrollTo: 'standing-instructions' },
      'standing-instructions-suggest': { section: 'instructions', scrollTo: 'standing-instructions' },
      memory: { section: 'instructions', scrollTo: 'memory' },
      decisions: { section: 'instructions', scrollTo: 'decisions' },
      'section-phone-access': { section: 'phone', scrollTo: 'section-phone-access' },
      import: { section: 'ai-accounts' },
      tools: { section: 'apps' },
      commands: { section: 'apps' },
      assistant: { section: 'instructions' },
      notifications: { section: 'appearance', scrollTo: 'section-notifications' },
      sync: { section: 'general' },
      advanced: { section: 'general' },
    };
    const name = hash ? hash.replace(/^#/, '') : (querySection ?? '');
    if (cardSections[name]) {
      setActiveSection(cardSections[name].section);
      targetId = cardSections[name].scrollTo ?? null;
      if (name === 'standing-instructions-suggest' && typeof window !== 'undefined') {
        suggestTimer = window.setTimeout(() => handleSuggestStandingInstructions(), 0);
      }
    } else if (SETTINGS_SECTION_IDS.has(name)) {
      setActiveSection(name);
    }

    let scrollTimer: number | null = null;
    if (targetId && typeof window !== 'undefined' && typeof document !== 'undefined') {
      const idToScroll = targetId;
      scrollTimer = window.setTimeout(() => {
        const el = document.getElementById(idToScroll);
        if (el && typeof el.scrollIntoView === 'function') {
          el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      }, 0);
    }

    return () => {
      if (suggestTimer !== null && typeof window !== 'undefined') {
        window.clearTimeout(suggestTimer);
      }
      if (scrollTimer !== null && typeof window !== 'undefined') {
        window.clearTimeout(scrollTimer);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.hash, location.search]);

  const handleSetupSync = async () => {
    const url = syncRepoInput.trim();
    if (!url) return;
    setSyncLoading(true);
    setSyncStatus(null);
    try {
      await api.post('/sync/configure', { repo_url: url });
      setSyncConfigured(true);
      setSyncRepoUrl(url);
      setSyncRepoInput('');
      setSyncStatus('Connected');
      setTimeout(() => setSyncStatus(null), 3000);
    } catch {
      setSyncStatus('Could not connect. Check the URL and try again.');
    } finally {
      setSyncLoading(false);
    }
  };

  const handleSyncNow = async () => {
    setSyncLoading(true);
    setSyncStatus(null);
    try {
      await api.post('/sync/push', {});
      await api.post('/sync/pull', {});
      const statusData = await api.get<{ last_synced?: string | null }>('/sync/status');
      setSyncLastSynced(statusData.last_synced ?? null);
      setSyncStatus('Synced');
      setTimeout(() => setSyncStatus(null), 3000);
    } catch {
      setSyncStatus('Sync failed. Check your network and repo access.');
    } finally {
      setSyncLoading(false);
    }
  };

  const handleDisconnectSync = async () => {
    setSyncLoading(true);
    try {
      await api.post('/sync/disconnect', {});
      setSyncConfigured(false);
      setSyncRepoUrl(null);
      setSyncLastSynced(null);
      setSyncStatus('Disconnected');
      setTimeout(() => setSyncStatus(null), 3000);
    } catch {
      setSyncStatus('Could not disconnect.');
    } finally {
      setSyncLoading(false);
    }
  };

  const handleDeleteAllData = async () => {
    const ok = await confirm({
      title: 'Delete all your data?',
      message: 'This permanently deletes all your tasks, chats, and agent history. Your settings are kept so the app still works after.',
      confirmLabel: 'Delete everything',
      danger: true,
    });
    if (!ok) return;
    setWipeDataError(null);
    try {
      await api.delete('/settings/data?confirm=true');
      window.location.reload();
    } catch {
      setWipeDataError('Something went wrong. Please try again.');
    }
  };

  const cardClass =
    'bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm p-4 sm:p-6 rounded-2xl transition-colors';



  const prefCardClass =
    'bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-xl hover:border-slate-200 dark:hover:border-slate-700 transition-colors';

  const menuSections: SettingsMenuSection[] = [
    {
      heading: 'Connections',
      items: [
        {
          id: 'ai-accounts',
          label: 'AI accounts',
          icon: 'smart_toy',
          keywords: [
            'AI Accounts', 'Claude', 'Anthropic', 'Gemini', 'Google', 'Codex', 'OpenAI', 'ChatGPT',
            'API key', 'api keys', 'subscription', 'plan', 'model', 'default model', 'paid fallback', 'backend',
            'Import', 'AI tools', 'migrate', 'Claude Code', 'Cursor', 'Windsurf',
          ],
        },
        {
          id: 'apps',
          label: 'Apps & Tools',
          icon: 'hub',
          keywords: [
            'Connected apps', 'Apps & Tools', 'Google', 'Gmail', 'Calendar', 'Drive', 'Slack', 'GitHub', 'Jira', 'Confluence', 'Atlassian', 'integrations',
            'Tools', 'MCP', 'Model Context Protocol', 'servers', 'plugins', 'extensions',
            'Commands', 'custom verbs', 'slash commands', 'shortcuts', 'macros',
          ],
        },
        ...(instanceMode === 'team'
          ? [{
              id: 'team',
              label: 'Team',
              icon: 'admin_panel_settings',
              keywords: ['Team', 'Team Admin', 'organization', 'members', 'enterprise', 'users', 'roles'],
            }]
          : []),
      ],
    },
    {
      heading: 'Preferences',
      items: [
        {
          id: 'instructions',
          label: 'AI behavior',
          icon: 'edit_note',
          keywords: [
            'AI Instructions', 'AI behavior', 'instructions', 'standing instructions', 'system prompt', 'memory', 'chat memory', 'remember', 'rules', 'context',
            'Assistant', 'Assistant features', 'briefing', 'morning briefing', 'evening wrap-up', 'ADHD mode', 'focus', 'templates', 'receipts', 'delegation',
          ],
        },
        {
          id: 'safety',
          label: 'Permissions & Safety',
          icon: 'shield',
          keywords: [
            'Permissions & Safety', 'permissions', 'safety', 'security', 'Agent & Chat Permissions',
            'autonomous', 'ask before edits', 'confirmation', 'guardrails', 'review gate',
            'independent review', 'merge', 'visual preview', 'Playwright', 'auto-approve',
          ],
        },
        {
          id: 'appearance',
          label: 'Appearance & Alerts',
          icon: 'palette',
          keywords: [
            'Appearance', 'Appearance & Alerts', 'theme', 'dark mode', 'light mode', 'color', 'accent color', 'font', 'typography', 'sidebar', 'sidebar features', 'greeting', 'display',
            'Notifications', 'alerts', 'push', 'quiet hours', 'do not disturb', 'mute', 'agent complete', 'approval needed',
          ],
        },
        {
          id: 'phone',
          label: 'Phone & iPad',
          icon: 'smartphone',
          keywords: ['Phone & iPad', 'Phone & iPad Access', 'phone', 'iPad', 'mobile', 'iOS', 'remote', 'Tailscale', 'QR code', 'pair', 'bottom navigation', 'nav pins'],
        },
        {
          id: 'general',
          label: 'Workspace & Sync',
          icon: 'folder',
          keywords: [
            'Workspace & Sync', 'Files & projects', 'files', 'projects', 'workspace', 'folder', 'directory', 'OS name', 'work mode', 'keep awake', 'sleep', 'AC power',
            'Sync', 'Git', 'repository', 'backup', 'cloud', 'spec sync', 'devices',
            'Advanced', 'webhooks', 'triggers', 'secret proxy', 'Danger zone', 'delete all data', 'wipe', 'reset', 'enterprise',
          ],
        },
      ],
    },
  ];

  // The address remembers the open section, so refresh and Back keep your place.
  const openSection = (id: string) => {
    setActiveSection(id);
    navigate(`#${id}`, { replace: true });
  };

  useEffect(() => {
    const handleActiveRepoChanged = () => {
      setCliLinkError(null);
      setDecisionsRepoRoot(null);
      setDecisionsDisplayMirrorPath(null);
      loadDecisionsSummary();
    };
    window.addEventListener(ACTIVE_REPO_CHANGED_EVENT, handleActiveRepoChanged);
    return () => {
      window.removeEventListener(ACTIVE_REPO_CHANGED_EVENT, handleActiveRepoChanged);
    };
  }, []);

  useEffect(() => {
    if (!demoModeActive && !upgradeStatus) {
      void refreshUpgradeStatus();
    }
  }, [demoModeActive, upgradeStatus, refreshUpgradeStatus]);

  const effectiveDecisionsMirrorPath = decisionsDisplayMirrorPath || decisionsMirrorPath;
  const isDemoUpToDateFallback = demoModeActive && !upgradeStatus;
  const currentAppVersion =
    formatVersionTag(upgradeStatus?.youros?.current) ||
    (isDemoUpToDateFallback ? 'v5.20.2' : null);
  const latestAppVersion = formatVersionTag(upgradeStatus?.youros?.latest);
  const latestOstkVersion = formatVersionTag(upgradeStatus?.ostk?.latest);
  const upgradeCheckStatus = isDemoUpToDateFallback
    ? 'success'
    : upgradeStatus?.youros?.check_status;
  const upgradeCheckedAt = formatCheckedAt(upgradeStatus?.youros?.checked_at);
  const upgradeDownloadUrl =
    upgradeStatus?.youros?.download_url ||
    upgradeStatus?.youros?.release_url ||
    DEFAULT_RELEASES_URL;

  const updateStatusHeading = checkingUpdates
    ? 'Checking for updates...'
    : hasUpdate
      ? 'Update available'
      : upgradeCheckStatus === 'error'
        ? "Couldn't check for updates"
        : upgradeCheckStatus === 'success' && currentAppVersion
          ? "You're up to date"
          : 'Update status unknown';

  const updateAvailableDetail = (() => {
    const parts: string[] = [];
    if (yourosBehind) {
      parts.push(latestAppVersion ? `yourOS ${latestAppVersion}` : 'yourOS');
    }
    if (ostkBehind) {
      parts.push(latestOstkVersion ? `ostk ${latestOstkVersion}` : 'ostk');
    }
    return parts.join(' and ');
  })();

  return (
    <PageShell title="Settings">
      <PageHeader title="Settings" />

      {/* Always-visible app version & update status bar */}
      <div
        data-testid="settings-update-bar"
        className="mb-4 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 px-4 py-3 flex flex-wrap items-center justify-between gap-3"
      >
        <div className="min-w-0 flex-1 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-semibold text-slate-900 dark:text-white">
              {currentAppVersion ? `yourOS ${currentAppVersion}` : 'yourOS'}
            </span>
            <span
              data-testid="settings-update-status"
              className={
                checkingUpdates
                  ? 'text-slate-600 dark:text-slate-300'
                  : hasUpdate
                    ? 'font-medium text-blue-700 dark:text-blue-300'
                    : upgradeCheckStatus === 'error'
                      ? 'font-medium text-red-700 dark:text-red-300'
                      : upgradeCheckStatus === 'success' && currentAppVersion
                        ? 'text-emerald-700 dark:text-emerald-300'
                        : 'text-slate-500 dark:text-slate-400'
              }
            >
              {updateStatusHeading}
              {!checkingUpdates && hasUpdate && updateAvailableDetail
                ? ` (${updateAvailableDetail})`
                : ''}
            </span>
            {!checkingUpdates && upgradeCheckedAt && (
              <span className="text-slate-500 dark:text-slate-400">
                Checked {upgradeCheckedAt}
              </span>
            )}
          </div>
          {!checkingUpdates && upgradeCheckStatus === 'error' && upgradeStatus?.youros?.error && (
            <p
              data-testid="settings-update-error-detail"
              className="text-xs text-red-700 dark:text-red-300"
            >
              {upgradeStatus.youros.error}
            </p>
          )}
          {upgradeResult && (
            <p
              data-testid="settings-update-result"
              className="text-xs text-emerald-700 dark:text-emerald-300"
            >
              {upgradeResult}
            </p>
          )}
          {upgradeError && (
            <p
              data-testid="settings-update-run-error"
              className="text-xs text-red-700 dark:text-red-300"
            >
              {upgradeError}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {!checkingUpdates && hasUpdate && isDesktopUpgradeMode && yourosBehind && (
            <button
              type="button"
              data-testid="settings-download-update-btn"
              onClick={() => void openExternalUrl(upgradeDownloadUrl)}
              className="min-h-[36px] pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold transition-colors cursor-pointer"
            >
              {ostkBehind ? 'Download yourOS update' : 'Download update'}
            </button>
          )}
          {!checkingUpdates && hasUpdate && (isDesktopUpgradeMode ? ostkBehind : true) && (
            <button
              type="button"
              data-testid="settings-run-update-btn"
              disabled={runningUpgrade}
              onClick={() => void runUpgradeNow()}
              className="min-h-[36px] pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-xs font-semibold transition-colors cursor-pointer"
            >
              {runningUpgrade
                ? 'Updating...'
                : isDesktopUpgradeMode || (!yourosBehind && ostkBehind)
                  ? 'Update ostk'
                  : 'Update now'}
            </button>
          )}
          <button
            type="button"
            data-testid="settings-check-updates-btn"
            disabled={checkingUpdates || demoModeActive}
            onClick={() => void checkForUpdatesNow()}
            className="min-h-[36px] pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
          >
            {checkingUpdates ? 'Checking...' : 'Check for updates'}
          </button>
        </div>
      </div>

      <SettingsMenu sections={menuSections} active={activeSection} onChange={openSection}>
        <SettingsGroup id="ai-accounts" active={activeSection}>
          {/* 1. AI Accounts */}
          <section data-testid="settings-section-ai-accounts">
            <div className={cardClass} data-testid="ai-accounts-card">
              <div className="mb-5">
                <h2 className="text-lg font-semibold text-slate-900 dark:text-white mb-1">AI Accounts</h2>
                <p className="text-sm text-slate-600 dark:text-slate-400">
                  Connect your AI subscriptions or API keys. Switch models anytime right from chat.
                </p>
              </div>

              {/* 3-tab segmented selector: Claude | Gemini | Codex */}
              <div
                role="group"
                aria-label="AI account provider"
                className="grid grid-cols-3 gap-1 bg-slate-100/90 dark:bg-slate-950/60 border border-slate-200 dark:border-slate-800 rounded-xl p-1 mb-6"
              >
                <button
                  type="button"
                  data-testid="provider-tab-anthropic"
                  aria-pressed={selectedProvider === 'Anthropic'}
                  onClick={() => setSelectedProvider('Anthropic')}
                  className={`inline-flex items-center justify-center gap-2 px-3 py-2 text-sm rounded-lg transition-colors whitespace-nowrap ${
                    selectedProvider === 'Anthropic'
                      ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
                      : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      claudeCodeReady || keyAvailable.Anthropic
                        ? 'bg-emerald-500 claude-provider-dot'
                        : 'bg-slate-400 dark:bg-slate-500'
                    }`}
                    aria-hidden="true"
                  />
                  <span>Claude</span>
                </button>

                <button
                  type="button"
                  data-testid="provider-tab-gemini"
                  aria-pressed={selectedProvider === 'Google Gemini'}
                  onClick={() => setSelectedProvider('Google Gemini')}
                  className={`inline-flex items-center justify-center gap-2 px-3 py-2 text-sm rounded-lg transition-colors whitespace-nowrap ${
                    selectedProvider === 'Google Gemini'
                      ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
                      : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  <span
                    data-testid="gemini-status-dot"
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      antigravity === 'ready' || geminiStatus.available || geminiCliReady || keyAvailable['Google Gemini']
                        ? 'bg-emerald-500'
                        : 'bg-slate-400 dark:bg-slate-500'
                    }`}
                    aria-hidden="true"
                  />
                  <span>Gemini</span>
                </button>

                <button
                  type="button"
                  data-testid="provider-tab-codex"
                  aria-pressed={selectedProvider === 'Codex'}
                  onClick={() => setSelectedProvider('Codex')}
                  className={`inline-flex items-center justify-center gap-2 px-3 py-2 text-sm rounded-lg transition-colors whitespace-nowrap ${
                    selectedProvider === 'Codex'
                      ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-white shadow-sm font-medium'
                      : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      codexReady
                        ? 'bg-emerald-500'
                        : 'bg-slate-400 dark:bg-slate-500'
                    }`}
                    aria-hidden="true"
                  />
                  <span>Codex</span>
                </button>
              </div>

              {/* Active provider tab body */}
              <div data-testid="api-key-setup-section">
                {(() => {
                  const googlePlanReady = antigravity === 'ready';
                  const showGeminiFallbackOptions = !googlePlanReady || showOtherGeminiOptions;

                  const keyStatusBanner = keyStatusLoading ? (
                    <div data-testid="key-status-skeleton" className="h-8 bg-slate-50/60 dark:bg-slate-800/60 rounded-lg animate-pulse mb-3" />
                  ) : keyAvailable[selectedProvider] ? (
                    <div className="flex items-center gap-2 mb-3 px-3 py-2 bg-white dark:bg-slate-800/80 border border-green-300 dark:border-green-700/60 rounded-lg">
                      <Icon name="check_circle" size={16} className="text-green-600 dark:text-green-400" />
                      <span className="text-sm text-green-700 dark:text-green-400">
                        Key available (stored in {keySource[selectedProvider] === 'keychain' ? 'system keychain' : keySource[selectedProvider] === 'env' ? 'environment' : 'settings'})
                      </span>
                    </div>
                  ) : (
                    <div className="flex items-center gap-2 mb-3 px-3 py-2 bg-amber-900/20 border border-amber-800/30 rounded-lg">
                      <Icon name="warning" size={16} className="text-amber-600 dark:text-amber-400" />
                      <span className="text-sm text-amber-600 dark:text-amber-400">No key found. Paste one below to save it securely.</span>
                    </div>
                  );

                  const apiKeyInputSection = (
                    <>
                      <div className="flex gap-2">
                        <div className="relative flex-1 min-w-0">
                          <input
                            type={apiKeyVisible ? 'text' : 'password'}
                            aria-label={`${selectedProvider} API key`}
                            value={apiKeys[selectedProvider] || ''}
                            onChange={(e) => setApiKeys(prev => ({ ...prev, [selectedProvider]: e.target.value }))}
                            onKeyDown={(e) => e.key === 'Enter' && handleApiKeySave()}
                            placeholder={keyAvailable[selectedProvider]
                              ? 'Paste a new key to replace the current one'
                              : (selectedProvider === 'Anthropic' ? 'Paste API key (sk-ant-xxxx...)' : 'Paste API key (AIzaSy...)')}
                            className="w-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg pl-3 pr-10 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
                          />
                          <button
                            type="button"
                            aria-label={apiKeyVisible ? 'Hide API key' : 'Show API key'}
                            onClick={() => setApiKeyVisible(!apiKeyVisible)}
                            className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
                          >
                            <Icon
                              name={apiKeyVisible ? 'visibility_off' : 'visibility'}
                              size={18}
                            />
                          </button>
                        </div>
                        <button
                          type="button"
                          onClick={handleApiKeySave}
                          disabled={!apiKeys[selectedProvider]?.trim() || keySaveStatus === 'Saved to keychain'}
                          className={`px-4 py-2 rounded-lg text-sm font-medium transition-colors whitespace-nowrap flex items-center gap-1.5 ${
                            keySaveStatus === 'Saved to keychain'
                              ? 'bg-emerald-600 text-white'
                              : keySaveStatus === 'Error saving'
                                ? 'bg-red-600 text-white'
                                : 'bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white'
                          }`}
                        >
                          {keySaveStatus === 'Saved to keychain' && <Icon name="check_circle" size={16} />}
                          {keySaveStatus === 'Error saving' && <Icon name="error" size={16} />}
                          {keySaveStatus || 'Save to Keychain'}
                        </button>
                      </div>
                      <p className="text-xs text-slate-500 mt-2">
                        {isMacOs()
                          ? 'Keys are stored securely in your system keychain, not in a file.'
                          : 'Keys are stored on this computer, in your system credential store when one is available.'}
                      </p>
                    </>
                  );

                  if (selectedProvider === 'Codex') {
                    return (
                      <div key="codex-tab" data-testid="codex-account-panel" className="space-y-3">
                        {isRemotePhone && !demoModeActive ? (
                          <div
                            data-testid="codex-remote-connect-note"
                            className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 p-4 space-y-1.5"
                          >
                            <h3 className="text-base font-semibold text-slate-900 dark:text-white">
                              Codex on your ChatGPT plan
                            </h3>
                            <p className="text-sm font-medium text-slate-800 dark:text-slate-200">
                              Connect on your Mac
                            </p>
                            <p className="text-xs text-slate-600 dark:text-slate-400">
                              Open yourOS Settings on your Mac to connect or manage your ChatGPT plan for Codex.
                            </p>
                          </div>
                        ) : (
                          <ChatGptPlanCard className="" />
                        )}
                      </div>
                    );
                  }

                  if (selectedProvider === 'Anthropic') {
                    return (
                      <div key="anthropic-tab" className="space-y-5">
                        {/* Claude subscription readiness + sign-in preference */}
                        <div data-testid="chat-backend-section" className="space-y-4">
                          <div
                            className={`px-4 py-3 rounded-xl border ${
                              claudeCodeReady
                                ? 'bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-800/60'
                                : 'bg-slate-50 dark:bg-slate-800/60 border-slate-200 dark:border-slate-700'
                            }`}
                          >
                            <div className="flex items-center justify-between gap-3 flex-wrap">
                              <div
                                data-testid="claude-code-ready-indicator"
                                className="flex items-center gap-2 text-sm font-medium"
                              >
                                {claudeCodeReady === null ? (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-slate-500" />
                                    <span className="text-slate-600 dark:text-slate-400">Checking your Claude sign-in...</span>
                                  </>
                                ) : claudeCodeReady ? (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-green-500" />
                                    <span className="text-green-700 dark:text-green-400" data-testid="claude-auth-status-signed-in">Claude subscription is ready</span>
                                  </>
                                ) : (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-amber-500" />
                                    <span className="text-amber-700 dark:text-amber-400" data-testid="claude-auth-status-not-signed-in">Claude subscription not signed in</span>
                                  </>
                                )}
                              </div>
                              <button
                                type="button"
                                data-testid="claude-recheck-button"
                                onClick={handleRecheckClaudeStatus}
                                disabled={recheckingClaude}
                                className="text-xs font-medium px-2.5 py-1 rounded-md bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:border-slate-400 dark:hover:border-slate-500 transition-colors disabled:opacity-50"
                              >
                                {recheckingClaude ? 'Checking...' : 'Re-check'}
                              </button>
                            </div>
                            {claudeCodeReady === false && (
                              <div className="mt-3 p-3 rounded-lg bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700 text-sm text-slate-700 dark:text-slate-300" data-testid="claude-login-instructions">
                                <p className="font-medium text-slate-900 dark:text-white mb-1.5">To sign in with Claude Pro or Max</p>
                                <ol className="list-decimal list-inside space-y-1 text-sm">
                                  <li>Open a terminal (Terminal or PowerShell) on your computer.</li>
                                  <li>Type <code className="px-1 py-0.5 bg-slate-100 dark:bg-slate-900 rounded text-green-600 dark:text-green-400 font-mono text-xs">claude</code> and press Enter.</li>
                                  <li>A browser window opens. Sign in with the same Claude account you use for your Pro or Max plan.</li>
                                  <li>Come back here and click Re-check.</li>
                                </ol>
                                <p className="mt-2 text-slate-600 dark:text-slate-400 text-xs">Already inside a Claude session? Type <code className="font-mono">/login</code> instead.</p>
                              </div>
                            )}
                          </div>

                          <div>
                            <p className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-1">Claude sign-in preference</p>
                            <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
                              Your Claude subscription costs nothing extra if you already pay for Pro or Max. Using your Anthropic API key charges per message.
                            </p>
                            <div className="space-y-2" data-testid="chat-backend-radios">
                              {[
                                { value: 'auto' as const, label: 'Auto pick the best one' },
                                { value: 'claude_code' as const, label: 'Always use my Claude subscription' },
                                { value: 'anthropic_api' as const, label: 'Always use my Anthropic API key' },
                              ].map((opt) => (
                                <label
                                  key={opt.value}
                                  className={`flex items-center gap-3 p-2.5 rounded-lg border cursor-pointer transition-colors ${
                                    chatBackendPreference === opt.value
                                      ? 'accent-border accent-highlight'
                                      : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 hover:border-slate-400 dark:hover:border-slate-600'
                                  }`}
                                >
                                  <input
                                    type="radio"
                                    name="chat-backend-preference"
                                    value={opt.value}
                                    checked={chatBackendPreference === opt.value}
                                    onChange={() => handleChatBackendPreferenceChange(opt.value)}
                                    className="accent-blue-500"
                                  />
                                  <span className="text-sm text-slate-800 dark:text-slate-200">{opt.label}</span>
                                </label>
                              ))}
                            </div>
                          </div>
                        </div>

                        {/* Default Claude model selector */}
                        <div data-testid="anthropic-model-dropdown" className="pt-4 border-t border-slate-200 dark:border-slate-800">
                          <label htmlFor="anthropic-model-select" className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-2 block">Default Claude model</label>
                          <select
                            id="anthropic-model-select"
                            value={selectedModel}
                            onChange={(e) => handleModelChange(e.target.value)}
                            className="w-full bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors appearance-none cursor-pointer"
                          >
                            {anthropicModels.map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        {/* Anthropic API key */}
                        <div className="pt-4 border-t border-slate-200 dark:border-slate-800">
                          <label className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-3 block">Anthropic API key</label>
                          {keyStatusBanner}
                          {!nativeIos && (
                            <button
                              type="button"
                              onClick={() => {
                                window.open('https://console.anthropic.com/settings/keys', '_blank');
                              }}
                              className="w-full mb-3 px-4 py-2.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-sm font-medium text-slate-900 dark:text-white hover:border-blue-500 transition-colors flex items-center gap-2"
                            >
                              <Icon name="open_in_new" size={18} />
                              Get a key from Anthropic
                            </button>
                          )}
                          {apiKeyInputSection}
                        </div>
                      </div>
                    );
                  }

                  return (
                    <div key="gemini-tab" className="space-y-5">
                      {/* Primary path: Google plan via Antigravity */}
                      <div
                        className={`px-4 py-3 rounded-xl border flex items-start justify-between gap-3 ${
                          googlePlanReady
                            ? 'bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-800/60'
                            : 'bg-slate-50 dark:bg-slate-800/60 border-slate-200 dark:border-slate-700'
                        }`}
                      >
                        <div className="min-w-0 [&>div]:mb-0">
                          <GeminiPlanStatus status={antigravity} />
                          {googlePlanReady ? (
                            <p className="text-xs text-emerald-700 dark:text-emerald-400 mt-1 break-words">Google plan ready</p>
                          ) : geminiStatus.available && geminiStatus.email ? (
                            <p className="text-xs text-slate-600 dark:text-slate-400 mt-1 break-words">{geminiStatus.email}</p>
                          ) : null}
                          {!geminiStatus.available && geminiStatus.api_error && (
                            <p
                              data-testid="gemini-api-error"
                              aria-label="Gemini API error"
                              className="text-xs text-red-600 dark:text-red-400 mt-1 break-words"
                            >
                              {geminiStatus.api_error}
                            </p>
                          )}
                        </div>
                        <button
                          type="button"
                          onClick={handleRecheckGeminiStatus}
                          disabled={recheckingGemini}
                          data-testid="gemini-plan-recheck"
                          className="shrink-0 text-xs font-medium px-2.5 py-1 rounded-md bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:border-slate-400 dark:hover:border-slate-500 transition-colors disabled:opacity-50"
                        >
                          {recheckingGemini ? 'Checking...' : 'Recheck'}
                        </button>
                      </div>

                      {/* Default Gemini model selector */}
                      <div data-testid="gemini-model-dropdown">
                        <label htmlFor="gemini-model-select" className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-2 block">Default Gemini model</label>
                        <select
                          id="gemini-model-select"
                          value={selectedGeminiModel}
                          onChange={(e) => handleGeminiModelChange(e.target.value)}
                          className="w-full bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors appearance-none cursor-pointer"
                        >
                          {geminiModels.map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.label}
                            </option>
                          ))}
                        </select>
                      </div>

                      {/* Collapse fallback options when Google plan is already ready */}
                      {googlePlanReady && (
                        <button
                          type="button"
                          data-testid="gemini-other-options-toggle"
                          aria-expanded={showOtherGeminiOptions}
                          onClick={() => setShowOtherGeminiOptions((v) => !v)}
                          className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 text-xs font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white hover:border-slate-300 dark:hover:border-slate-600 transition-colors"
                        >
                          <span>Use Gemini CLI or an API key instead</span>
                          <Icon
                            name={showOtherGeminiOptions ? 'expand_less' : 'expand_more'}
                            size={18}
                            className="shrink-0 text-slate-500 dark:text-slate-400"
                          />
                        </button>
                      )}

                      {/* Fallback methods: shown automatically when Google plan is not ready, or on toggle */}
                      {showGeminiFallbackOptions && (
                        <div
                          data-testid="gemini-other-options-panel"
                          className={googlePlanReady ? 'pt-4 border-t border-slate-200 dark:border-slate-800 space-y-4' : 'space-y-4'}
                        >
                          {/* Gemini CLI: for organizations with a Code Assist license */}
                          <div>
                            <p className="text-xs text-slate-500 dark:text-slate-400 mb-2">
                              Does your company have a Gemini Code Assist license? yourOS can use its Gemini CLI sign-in when Antigravity isn't set up.
                            </p>
                            <div className="flex items-center gap-3 flex-wrap">
                              <div
                                data-testid="gemini-cli-ready-indicator"
                                className="flex items-center gap-2 text-xs"
                              >
                                {geminiCliReady === null ? (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-slate-500" />
                                    <span className="text-slate-500">Checking Gemini CLI...</span>
                                  </>
                                ) : geminiCliReady ? (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-green-500" />
                                    <span className="text-green-600 dark:text-green-400">Gemini CLI is ready</span>
                                  </>
                                ) : (
                                  <>
                                    <span className="w-2 h-2 rounded-full bg-red-500" />
                                    <span className="text-red-600 dark:text-red-400">Gemini CLI not found or not signed in</span>
                                  </>
                                )}
                              </div>
                              <button
                                type="button"
                                data-testid="gemini-cli-recheck"
                                onClick={handleRecheckGeminiStatus}
                                disabled={recheckingGemini}
                                className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline transition-colors disabled:opacity-50"
                              >
                                {recheckingGemini ? 'Checking...' : 'Recheck'}
                              </button>
                            </div>
                          </div>

                          {/* API key and Google Cloud setup */}
                          <div className="pt-4 border-t border-slate-200 dark:border-slate-800">
                            {keyStatusBanner}

                            {googleConnected ? (
                              <div className="mb-3 px-4 py-3 bg-white dark:bg-slate-800/80 border border-green-300 dark:border-green-700/60 rounded-lg flex items-center gap-2">
                                <Icon name="check_circle" size={18} className="text-green-600 dark:text-green-400" />
                                <span className="text-sm text-green-700 dark:text-green-400 font-medium">Connected with Google</span>
                              </div>
                            ) : isRemotePhone && !demoModeActive ? (
                              <p
                                data-testid="gemini-google-remote-note"
                                className="text-sm text-slate-600 dark:text-slate-400 mb-3"
                              >
                                Connect on your Mac. Open yourOS Settings on your Mac to sign in with Google.
                              </p>
                            ) : googleOAuthAvailable ? (
                              <button
                                type="button"
                                onClick={() => window.open('/api/auth/google', '_self')}
                                className="w-full mb-3 px-4 py-2.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-sm font-medium text-slate-900 dark:text-white hover:border-blue-500 transition-colors flex items-center gap-2"
                              >
                                <Icon name="login" size={18} />
                                Sign in with Google
                              </button>
                            ) : (
                              <p className="text-sm text-slate-600 dark:text-slate-400 mb-3">
                                Google sign-in is not set up yet. Paste a Gemini API key below.
                              </p>
                            )}

                            <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
                              An API key is separate from your Google plan. You only need one if you don't use Antigravity.
                            </p>

                            {!nativeIos && (
                              <div className="mb-3">
                                <button
                                  type="button"
                                  data-testid="gemini-advanced-toggle"
                                  onClick={() => setGeminiAdvancedOpen((v) => !v)}
                                  className="text-xs text-slate-500 dark:text-slate-400 underline hover:opacity-80"
                                >
                                  {geminiAdvancedOpen ? 'Hide Google Cloud setup' : 'Advanced: set up through Google Cloud'}
                                </button>
                                {geminiAdvancedOpen && (
                                  <div
                                    className={`mt-2 p-3 rounded-lg text-xs space-y-2 border bg-gradient-to-r from-blue-500/10 to-cyan-500/10 border-blue-500/30 ${
                                      darkMode ? 'text-slate-800 dark:text-slate-200' : 'text-slate-700'
                                    }`}
                                    data-testid="gemini-key-help"
                                  >
                                    <p>
                                      Use the same{' '}
                                      <a
                                        href="https://console.cloud.google.com"
                                        target="_blank"
                                        rel="noreferrer"
                                        className={`underline ${darkMode ? 'text-blue-700 dark:text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                                      >
                                        Google Cloud project
                                      </a>{' '}
                                      you set up for Drive, Calendar, or Gmail. Three steps:
                                    </p>
                                    <ol className="list-decimal ml-5 space-y-1">
                                      <li>
                                        Enable{' '}
                                        <a
                                          href="https://console.cloud.google.com/apis/library/generativelanguage.googleapis.com"
                                          target="_blank"
                                          rel="noreferrer"
                                          className={`underline ${darkMode ? 'text-blue-700 dark:text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                                        >
                                          "Gemini API"
                                        </a>{' '}
                                        (formerly Generative Language API) in the API library. It takes about 30 seconds.
                                      </li>
                                      <li>Open Credentials and click Create credentials, API key.</li>
                                      <li>
                                        Edit the new key and restrict it to "Gemini API" under API restrictions. It only appears in the dropdown after step 1.
                                      </li>
                                    </ol>
                                    <div className={`text-[10px] mt-2 leading-normal ${darkMode ? 'text-slate-400' : 'text-slate-500'}`}>
                                      <strong>Privacy:</strong> Google uses data from the free Gemini API tier to improve its products. For strict privacy, use a paid tier or Vertex AI. See the{' '}
                                      <a
                                        href="https://ai.google.dev/gemini-api/terms#data-use-unpaid"
                                        target="_blank"
                                        rel="noreferrer"
                                        className="underline text-blue-600 dark:text-blue-400"
                                      >
                                        official privacy notice
                                      </a>{' '}
                                      for details.
                                    </div>
                                    <p>
                                      Only using Gemini for chat? Grab a free key at{' '}
                                      <a
                                        href="https://aistudio.google.com/apikey"
                                        target="_blank"
                                        rel="noreferrer"
                                        className={`underline ${darkMode ? 'text-blue-700 dark:text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                                      >
                                        Google AI Studio
                                      </a>{' '}
                                      instead. It's one click and ties to your personal Google account.
                                    </p>
                                  </div>
                                )}
                              </div>
                            )}

                            {apiKeyInputSection}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })()}
              </div>

              {/* Shared paid-fallback opt-in strip */}
              <div className="border-t border-slate-200 dark:border-slate-800 pt-4 mt-5">
                <div className="flex items-center justify-between gap-4">
                  <span className="text-sm font-medium text-slate-800 dark:text-slate-200">Use my API key if my plan can't answer</span>
                  <Toggle checked={allowPaidFallback} onChange={() => handlePaidFallbackToggle(!allowPaidFallback)} testId="paid-fallback-toggle" label="Use my API key if my plan can't answer" />
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
                  API keys can cost money for each message. When this is off, yourOS tells you what went wrong and waits.
                </p>
              </div>
            </div>
          </section>

          <section data-testid="settings-section-import-tools">
            {/* Import plans, project instructions, and memories from other AI tools */}
            <div className={cardClass} data-testid="ai-tool-importer-section">
              <AiToolImporter />
            </div>
          </section>
        </SettingsGroup>

        <SettingsGroup id="apps" active={activeSection}>
          <section data-testid="settings-section-connected-apps">
          <div className="space-y-3">
            {/* Google pill */}
            <button
              onClick={() => setExpandedConnection(expandedConnection === 'google' ? null : 'google')}
              className="w-full flex items-center gap-3 px-4 py-3.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm rounded-xl hover:border-slate-300 dark:hover:border-slate-700 transition-colors text-left"
              data-testid="pill-google"
            >
              <span className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${
                connectionStatus.Drive.loading
                  ? 'bg-slate-600 animate-pulse'
                  : connectionStatus.Drive.connected
                  ? 'bg-emerald-400'
                  : 'bg-slate-600'
              }`} />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Google</p>
                <p className="text-xs text-slate-600 dark:text-slate-400 truncate">{connectionStatus.Drive.connected ? connectionStatus.Drive.label || 'Connected' : 'Sign in to use Gmail, Calendar, and Drive'}</p>
              </div>
              <Icon name={expandedConnection === 'google' ? 'expand_less' : 'expand_more'} size={18} className="text-slate-600 dark:text-slate-400 flex-shrink-0" />
            </button>
            {expandedConnection === 'google' && (
              <div className={cardClass} data-testid="google-connect-section">
                <div className="flex items-center gap-2 mb-3">
                  <Icon name="travel_explore" size={18} className="text-blue-600 dark:text-blue-400" />
                  <h2 className="text-base font-semibold text-slate-900 dark:text-white">Google</h2>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 mb-3">Gmail, Calendar, and Drive</p>
                {connectionStatus.Drive.connected ? (
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <div className="w-2.5 h-2.5 rounded-full bg-emerald-400 flex-shrink-0" />
                      <p className="text-sm text-slate-800 dark:text-slate-200 font-medium">
                        {connectionStatus.Drive.label || 'Connected'}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={async () => {
                        try {
                          await api.post('/drive/auth/revoke', {});
                          setConnectionStatus(prev => ({
                            ...prev,
                            Drive: { loading: false, connected: false, label: '' }
                          }));
                        } catch (err) {
                          reportError('Failed to disconnect Google', err);
                        }
                      }}
                      className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded-lg text-sm text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors"
                    >
                      <Icon name="link_off" size={15} />
                      Disconnect
                    </button>
                  </div>
                ) : isRemotePhone ? (
                  <p
                    data-testid="google-remote-connect-note"
                    className="text-sm text-slate-600 dark:text-slate-400"
                  >
                    Connect on your Mac. Open yourOS Settings on your Mac to connect Gmail, Calendar, and Drive.
                  </p>
                ) : googleOAuthAvailable ? (
                  <button
                    onClick={async () => {
                      try {
                        const res = await api.get<{ url: string }>('/drive/auth/url');
                        window.location.href = res.url;
                      } catch (err) {
                        reportError('Google sign-in failed to start', err);
                      }
                    }}
                    className="flex items-center gap-2 px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors"
                    data-testid="google-connect-btn"
                  >
                    <Icon name="login" size={16} />
                    Connect Google
                  </button>
                ) : (
                  <p className="text-sm text-slate-600 dark:text-slate-400">
                    Google sign-in is not configured for this instance.
                  </p>
                )}
              </div>
            )}

            {/* Slack pill (Enterprise extension) */}
            {enterpriseEnabled && (
              <>
                <button
                  onClick={() => setExpandedConnection(expandedConnection === 'slack' ? null : 'slack')}
                  className="w-full flex items-center gap-3 px-4 py-3.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm rounded-xl hover:border-slate-300 dark:hover:border-slate-700 transition-colors text-left"
                  data-testid="pill-slack"
                >
                  <span className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${
                    connectionStatus.Slack.loading
                      ? 'bg-slate-600 animate-pulse'
                      : connectionStatus.Slack.connected
                      ? 'bg-emerald-400'
                      : 'bg-slate-600'
                  }`} />
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Slack</p>
                    <p className="text-xs text-slate-600 dark:text-slate-400 truncate">{connectionStatus.Slack.connected ? connectionStatus.Slack.label || 'Connected' : 'Sign in to use slash commands'}</p>
                  </div>
                  <Icon name={expandedConnection === 'slack' ? 'expand_less' : 'expand_more'} size={18} className="text-slate-600 dark:text-slate-400 flex-shrink-0" />
                </button>
                {expandedConnection === 'slack' && (
                  <div className={cardClass} data-testid="slack-connect-section">
                    <div className="flex items-center gap-2 mb-4">
                      <Icon name="forum" size={18} className="text-purple-600 dark:text-purple-400" />
                      <h2 className="text-base font-semibold text-slate-900 dark:text-white">Slack</h2>
                    </div>
                    <SlackConnect />
                  </div>
                )}
              </>
            )}

            {/* GitHub pill */}
            <button
              onClick={() => setExpandedConnection(expandedConnection === 'github' ? null : 'github')}
              className="w-full flex items-center gap-3 px-4 py-3.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm rounded-xl hover:border-slate-300 dark:hover:border-slate-700 transition-colors text-left"
              data-testid="pill-github"
            >
              <span
                data-testid="github-status-dot"
                className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${
                  connectionStatus.GitHub.loading
                    ? 'bg-slate-500 animate-pulse'
                    : connectionStatus.GitHub.connected
                    ? 'bg-emerald-500'
                    : 'bg-slate-500'
                }`}
              />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-slate-800 dark:text-slate-200">GitHub</p>
                <p className="text-xs text-slate-600 dark:text-slate-400 truncate">
                  {connectionStatus.GitHub.connected
                    ? connectionStatus.GitHub.label || 'Connected'
                    : 'Sign in to access your repos'}
                </p>
              </div>
              <Icon name={expandedConnection === 'github' ? 'expand_less' : 'expand_more'} size={18} className="text-slate-600 dark:text-slate-400 flex-shrink-0" />
            </button>
            {expandedConnection === 'github' && (
              <div className={cardClass} data-testid="github-connect-section">
                <div className="flex items-center gap-2 mb-4">
                  <Icon name="code" size={18} className="text-slate-700 dark:text-slate-300" />
                  <h2 className="text-base font-semibold text-slate-900 dark:text-white">GitHub</h2>
                </div>
                {connectionStatus.GitHub.connected ? (
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <div className="w-2.5 h-2.5 rounded-full bg-emerald-500 flex-shrink-0" />
                      <p className="text-sm text-slate-800 dark:text-slate-200 font-medium">Connected</p>
                    </div>
                    <button
                      type="button"
                      onClick={async () => {
                        try {
                          await api.delete('/github/disconnect');
                          setConnectionStatus(prev => ({
                            ...prev,
                            GitHub: { loading: false, connected: false, label: '' }
                          }));
                        } catch (err) {
                          reportError('Failed to disconnect GitHub', err);
                        }
                      }}
                      className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded-lg text-sm text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors"
                    >
                      <Icon name="link_off" size={15} />
                      Disconnect
                    </button>
                  </div>
                ) : (
                  <GithubSetupCard
                    darkMode={darkMode}
                    inputCls="bg-slate-100 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-900 dark:text-white"
                    subtextCls="text-slate-600 dark:text-slate-400"
                  />
                )}
              </div>
            )}

            {/* Atlassian pill (Enterprise extension) */}
            {enterpriseEnabled && (
              <>
                <button
                  onClick={() => setExpandedConnection(expandedConnection === 'atlassian' ? null : 'atlassian')}
                  className="w-full flex items-center gap-3 px-4 py-3.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-sm rounded-xl hover:border-slate-300 dark:hover:border-slate-700 transition-colors text-left"
                  data-testid="pill-atlassian"
                >
                  <span
                    data-testid="atlassian-status-dot"
                    className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${
                      connectionStatus.Atlassian.loading
                        ? 'bg-slate-500 animate-pulse'
                        : connectionStatus.Atlassian.connected
                        ? 'bg-emerald-500'
                        : 'bg-slate-500'
                    }`}
                  />
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Atlassian</p>
                    <p className="text-xs text-slate-600 dark:text-slate-400 truncate">
                      {connectionStatus.Atlassian.connected
                        ? connectionStatus.Atlassian.label || 'Connected'
                        : 'Connect Jira & Confluence'}
                    </p>
                  </div>
                  <Icon name={expandedConnection === 'atlassian' ? 'expand_less' : 'expand_more'} size={18} className="text-slate-600 dark:text-slate-400 flex-shrink-0" />
                </button>
                {expandedConnection === 'atlassian' && (
                  <>
                    <div className={cardClass} data-testid="atlassian-connect-section">
                      <div className="flex items-center gap-2 mb-4">
                        <Icon name="link" size={18} className="text-blue-600 dark:text-blue-400" />
                        <h2 className="text-base font-semibold text-slate-800 dark:text-slate-200">Jira & Confluence</h2>
                      </div>
                      <AtlassianConnect />
                    </div>
                    <div className={cardClass} data-testid="atlassian-preferences-section">
                      <h2 className="text-base font-semibold mb-3 text-slate-800 dark:text-slate-200">Confluence preferences</h2>
                      <div>
                        <label className="block text-sm text-slate-600 dark:text-slate-400 mb-1" htmlFor="default-confluence-space">
                          Default Confluence space
                        </label>
                        <div className="flex gap-2">
                          <input
                            id="default-confluence-space"
                            type="text"
                            value={defaultConfluenceSpace}
                            onChange={(e) => setDefaultConfluenceSpace(e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Enter') api.patch('/settings', { default_confluence_space: defaultConfluenceSpace.trim() }).catch(notifySettingsSaveError); }}
                            placeholder="e.g. IAM"
                            data-testid="default-confluence-space-input"
                            className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white placeholder:text-slate-500 outline-none focus:border-blue-500/50"
                          />
                          <button
                            onClick={() => api.patch('/settings', { default_confluence_space: defaultConfluenceSpace.trim() }).catch(notifySettingsSaveError)}
                            data-testid="confluence-space-save"
                            className="px-3 py-2 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors"
                          >
                            Save
                          </button>
                        </div>
                        <p className="text-xs text-slate-500 mt-1">
                          Paste a space shortcut (like IAM) or a full Confluence URL. The widget will show pages from this space only.
                        </p>
                      </div>
                    </div>
                  </>
                )}
              </>
            )}

          </div>
          </section>

          {/* Tool servers (S021, →2925): add MCP tools and choose which ones
              chat is allowed to use. The component brings its own "Add tools"
              heading, search box, and per-server Allow in chat checkbox, so
              the card adds no extra heading of its own. */}
          <div className={cardClass} data-testid="mcp-installer-section">
            <McpInstaller />
          </div>

          {/* Custom tack commands */}
          <div className={cardClass} data-testid="custom-verbs-section">
            <CustomVerbs />
          </div>
        </SettingsGroup>

        <SettingsGroup id="team" active={activeSection}>
          {/* ── Team Admin (gated) ──────────────────── */}
          {instanceMode === 'team' && (
          <div id="section-team-admin">
          <div className={cardClass}>
            <div className="flex items-center gap-2 mb-3">
              <Icon name="admin_panel_settings" size={22} className="text-indigo-600 dark:text-indigo-400" />
              <h2 className="text-lg font-semibold">Team Admin</h2>
            </div>
            <p className="text-sm text-slate-600 dark:text-slate-400 mb-4">
              Manage your team, policies, security, and audit trail.
            </p>
            <a
              href="/admin"
              className="inline-flex items-center gap-2 px-4 py-2 team-bg hover:opacity-90 text-white font-semibold text-sm rounded-lg transition-opacity"
            >
              <Icon name="open_in_new" size={16} />
              Open admin settings
            </a>
          </div>
          </div>
          )}
        </SettingsGroup>

        <SettingsGroup id="instructions" active={activeSection}>
          {/* 1. AI Instructions (unified Standing Instructions + Saved Memory) */}
          <div id="section-instructions">
          <div
            ref={standingSectionRef}
            id="standing-instructions"
            className={prefCardClass}
            data-testid="standing-instructions-section"
          >
            <h2 className="text-base font-semibold mb-2.5 text-slate-900 dark:text-white">AI Instructions</h2>

            {/* Standing instructions sub-block */}
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
              <div>
                <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Standing instructions</p>
                <p className="text-xs text-slate-500">
                  Instructions every chat, agent run, and task will follow.
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleSuggestStandingInstructions}
                  disabled={suggestLoading}
                  data-testid="standing-instructions-suggest"
                  className="px-2.5 py-1.5 bg-purple-600 hover:bg-purple-500 disabled:opacity-60 rounded-lg text-white text-xs font-medium transition-colors"
                >
                  {suggestLoading ? 'Thinking...' : 'Suggest for me'}
                </button>
                <NavLink
                  to="/settings/rules"
                  data-testid="settings-rules-link"
                  className="px-2.5 py-1.5 text-xs font-medium rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 hover:border-slate-400 dark:hover:border-slate-500 text-slate-700 dark:text-slate-200 transition-colors"
                >
                  Rules
                </NavLink>
              </div>
            </div>

            {suggestError && (
              <div
                data-testid="standing-instructions-suggest-error"
                role="alert"
                className="mb-2.5 text-sm text-red-600 dark:text-red-400"
              >
                {suggestError}
              </div>
            )}

            {suggestions.length > 0 && (
              <div
                data-testid="standing-instructions-suggestions"
                className="mb-3 p-3 bg-slate-50/60 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 rounded-lg space-y-2"
              >
                <p className="text-xs text-slate-700 dark:text-slate-300 mb-1">
                  Uncheck or edit any you do not want, then save.
                </p>
                {suggestions.map((s, i) => (
                  <div
                    key={i}
                    className="flex items-start gap-2"
                    data-testid={`standing-instructions-suggestion-row-${i}`}
                  >
                    <input
                      type="checkbox"
                      aria-label={`Include suggestion ${i + 1}`}
                      checked={s.checked}
                      onChange={(e) => {
                        const next = [...suggestions];
                        next[i] = { ...next[i], checked: e.target.checked };
                        setSuggestions(next);
                      }}
                      data-testid={`standing-instructions-suggestion-check-${i}`}
                      className="mt-1"
                    />
                    <input
                      type="text"
                      aria-label={`Edit suggestion ${i + 1}`}
                      value={s.text}
                      onChange={(e) => {
                        const next = [...suggestions];
                        next[i] = { ...next[i], text: e.target.value };
                        setSuggestions(next);
                      }}
                      data-testid={`standing-instructions-suggestion-text-${i}`}
                      className="flex-1 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded px-2 py-1 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500"
                    />
                  </div>
                ))}
                <div className="flex items-center gap-2.5 pt-1.5">
                  <button
                    type="button"
                    onClick={handleSaveCheckedSuggestions}
                    data-testid="standing-instructions-save-checked"
                    className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 rounded-lg text-white text-xs font-medium transition-colors"
                  >
                    Save all checked
                  </button>
                  <button
                    type="button"
                    onClick={() => { setSuggestions([]); setSuggestError(null); }}
                    data-testid="standing-instructions-dismiss-suggestions"
                    className="px-3 py-1.5 bg-slate-200 dark:bg-slate-700 hover:bg-slate-600 rounded-lg text-slate-900 dark:text-white text-xs font-medium transition-colors"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            )}

            <ResizableTextarea
              aria-label="Your standing instructions"
              value={standingInstructions}
              onChange={(e) => setStandingInstructions(e.target.value)}
              rows={4}
              data-testid="standing-instructions-textarea"
              placeholder="For example: always explain things in plain language, prefer Google Calendar over iCal, keep replies short unless I ask for detail."
              className="w-full bg-slate-50 dark:bg-slate-800/80 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:outline-none focus:border-blue-500 transition-colors"
            />
            <div className="flex items-center gap-3 mt-2.5">
              <button
                type="button"
                onClick={handleSaveStandingInstructions}
                disabled={standingInstructions === savedStandingInstructions}
                data-testid="standing-instructions-save"
                className="px-3.5 py-1.5 bg-blue-600 hover:bg-blue-500 disabled:bg-slate-200 dark:disabled:bg-slate-800 disabled:text-slate-400 dark:disabled:text-slate-500 disabled:cursor-not-allowed rounded-lg text-white text-sm font-medium transition-colors"
              >
                Save
              </button>
              {standingSaveStatus && (
                <span
                  data-testid="standing-instructions-status"
                  role={standingSaveIsError ? 'alert' : 'status'}
                  className={`text-sm ${standingSaveIsError ? 'text-red-600 dark:text-red-400' : 'text-green-600 dark:text-green-400'}`}
                >
                  {standingSaveStatus}
                </span>
              )}
            </div>

            {/* Saved memory sub-block */}
            <div id="memory" className="pt-3.5 mt-3.5 border-t border-slate-200 dark:border-slate-800">
              <div className="flex items-center justify-between gap-3 mb-2.5">
                <div>
                  <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Saved memory</p>
                  <p className="text-xs text-slate-500">
                    Facts you ask {osLabel} to remember across sessions.
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span className="text-xs text-slate-500 dark:text-slate-400">Chat memory</span>
                  <Toggle checked={chatMemoryEnabled} onChange={handleChatMemoryToggle} testId="chat-memory-toggle" label="Chat memory" />
                </div>
              </div>

              {memoryOverflow?.hard_cap && (
                <div data-testid="memory-hard-cap-banner" className="mb-3 rounded-lg bg-red-900/40 border border-red-700 px-3.5 py-2.5 text-xs text-red-200">
                  Your memory file is very large ({memoryOverflow.total_kb.toFixed(0)} KB). Go through it and remove anything outdated.
                </div>
              )}
              {!memoryOverflow?.hard_cap && memoryOverflow?.overflowed && (
                <div data-testid="memory-overflow-banner" className="mb-3 rounded-lg bg-amber-900/30 border border-amber-700 px-3.5 py-2.5">
                  <p className="text-xs text-amber-200 mb-2">
                    Your memory file is getting large ({memoryOverflow.reason === 'kb' ? `${memoryOverflow.kb.toFixed(0)} KB` : `${memoryOverflow.lines} lines`}). Want to organize it into topic files?
                  </p>
                  <button
                    data-testid="suggest-topics-button"
                    onClick={handleSuggestTopics}
                    disabled={suggestTopicsLoading}
                    className="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 disabled:opacity-50 text-white text-xs font-medium transition-colors"
                  >
                    {suggestTopicsLoading ? 'Thinking...' : 'Suggest topics'}
                  </button>
                  {suggestedTopics !== null && suggestedTopics.length === 0 && (
                    <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">No groupings suggested. Your memory looks well-organized already.</p>
                  )}
                  {suggestedTopics && suggestedTopics.length > 0 && (
                    <div data-testid="suggested-topics-list" className="mt-2.5 space-y-2.5">
                      {suggestedTopics.map(({ topic, bullets }) => {
                        const selected = selectedSplitBullets[topic] ?? [];
                        return (
                          <div key={topic} className="bg-amber-500/5 rounded-lg p-2.5 border border-amber-500/10">
                            <div className="flex items-center justify-between mb-1.5">
                              <p className="text-xs font-semibold text-amber-100 uppercase tracking-wider">{topic}</p>
                              <button
                                data-testid={`apply-split-${topic}`}
                                onClick={() => handleApplySplits(selected, topic)}
                                disabled={selected.length === 0}
                                className="shrink-0 px-2.5 py-1 rounded bg-amber-700 hover:bg-amber-600 disabled:opacity-50 text-white text-xs font-medium transition-colors"
                              >
                                Move {selected.length > 0 ? selected.length : ''} {selected.length === 1 ? 'bullet' : 'bullets'}
                              </button>
                            </div>
                            <ul className="space-y-1">
                              {bullets.map((bullet) => (
                                <li key={bullet} className="flex items-start gap-2 group">
                                  <input
                                    type="checkbox"
                                    aria-label={`Select memory bullet: ${bullet}`}
                                    checked={selected.includes(bullet)}
                                    onChange={() => toggleSplitBullet(bullet, topic)}
                                    className="mt-0.5 rounded border-amber-700 bg-transparent text-amber-600 focus:ring-amber-500"
                                  />
                                  <span className="text-[11px] text-slate-700 dark:text-slate-300 flex-1 leading-normal group-hover:text-slate-200 transition-colors cursor-pointer" onClick={() => toggleSplitBullet(bullet, topic)}>
                                    {bullet}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {(() => {
                const bullets = parseMemoryProvenance(memoryContent);
                if (bullets.length > 0) {
                  return (
                    <ul data-testid="memory-bullet-list" className="mb-2.5 space-y-1.5 max-h-36 overflow-y-auto pr-1">
                      {bullets.map((bullet, i) => {
                        const label = bullet.added
                          ? `added ${new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(bullet.added)}`
                          : 'edited manually';
                        return (
                          <li key={i} className="flex items-baseline gap-3">
                            <span className="text-sm text-slate-800 dark:text-slate-200 flex-1">{bullet.text}</span>
                            <span
                              data-testid={`memory-provenance-${i}`}
                              className="text-xs text-slate-500 shrink-0"
                            >
                              {label}
                            </span>
                          </li>
                        );
                      })}
                    </ul>
                  );
                }
                return null;
              })()}

              <ResizableTextarea
                aria-label="Saved memory"
                data-testid="memory-editor"
                value={memoryContent}
                onChange={(e) => setMemoryContent(e.target.value)}
                placeholder="Facts you ask me to remember will show up here."
                rows={5}
                className="w-full rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-sm text-slate-800 dark:text-slate-200 px-3 py-2 font-mono focus:outline-none focus:ring-1 focus:ring-blue-500"
              />
              <div className="mt-2.5 flex items-center gap-3">
                <button
                  type="button"
                  data-testid="memory-save-button"
                  onClick={handleSaveMemory}
                  disabled={memoryContent === savedMemoryContent}
                  className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:bg-slate-200 dark:disabled:bg-slate-800 disabled:text-slate-400 dark:disabled:text-slate-500 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                >
                  Save
                </button>
                {memorySaveStatus && (
                  <span className="text-xs text-slate-600 dark:text-slate-400">{memorySaveStatus}</span>
                )}
              </div>
            </div>

            {/* Project decisions summary card */}
            <div
              id="decisions"
              data-testid="settings-decisions-card"
              className="mt-5 pt-5 border-t border-slate-200 dark:border-slate-800"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                    Project decisions
                  </h3>
                  <span
                    data-testid="settings-decisions-count"
                    className="inline-flex items-center justify-center min-w-[22px] px-2 py-0.5 rounded-full text-xs font-semibold tabular-nums bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
                  >
                    {decisionsActiveCount}
                  </span>
                  <span
                    data-testid="settings-decisions-active-status"
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30"
                  >
                    Decision memory is active
                  </span>
                </div>
                <button
                  type="button"
                  data-testid="settings-decisions-manage-btn"
                  onClick={() => setDecisionsDrawerOpen(true)}
                  className="min-h-[36px] pointer-coarse:min-h-[44px] px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium transition-colors cursor-pointer"
                >
                  Manage decisions
                </button>
              </div>
              <p className="text-xs text-slate-500 mb-2">
                Newest decisions win across Claude, Codex, and Gemini. Active file:{' '}
                <code
                  data-testid="settings-decisions-display-path"
                  className="font-mono text-slate-700 dark:text-slate-300"
                >
                  {effectiveDecisionsMirrorPath}
                </code>
              </p>

              {!decisionsIsPortable && (
                <p
                  data-testid="settings-decisions-portability-warning"
                  className="text-xs text-amber-800 dark:text-amber-200 bg-amber-50 dark:bg-amber-500/15 border border-amber-200 dark:border-amber-500/30 rounded-lg px-3 py-2 mb-3"
                >
                  {decisionsPortabilityWarning ||
                    'This project is storing decisions in your home folder because it does not have a local .ostk folder yet. Initialize ostk for a portable repo path.'}
                </p>
              )}

              {/* External CLI links */}
              <div className="rounded-lg border border-slate-200 dark:border-slate-700/80 divide-y divide-slate-200 dark:divide-slate-800 mb-3">
                {CLI_LINK_PROVIDERS.map(({ target, label }) => {
                  const linkState = cliLinks[target];
                  const isBusy = cliLinkBusyTarget === target;
                  return (
                    <div
                      key={target}
                      data-testid={`cli-link-row-${target}`}
                      className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                    >
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        <span className="text-xs font-medium text-slate-800 dark:text-slate-200">
                          {label}
                        </span>
                        <code className="text-xs font-mono text-slate-500 dark:text-slate-400">
                          {target}
                        </code>
                        {linkState.linked && (
                          <span
                            data-testid={`cli-link-badge-${target}`}
                            className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30"
                          >
                            Linked
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        {linkState.linked ? (
                          linkState.managed_linked ? (
                            <button
                              type="button"
                              data-testid={`cli-unlink-btn-${target}`}
                              disabled={isBusy}
                              onClick={() => void handleCliLinkAction(target, 'unlink')}
                              className="min-h-[32px] pointer-coarse:min-h-[44px] px-2.5 py-1 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer"
                            >
                              {isBusy ? 'Unlinking...' : 'Unlink'}
                            </button>
                          ) : (
                            <span
                              data-testid={`cli-manual-note-${target}`}
                              className="text-xs text-slate-500 dark:text-slate-400"
                            >
                              Linked manually
                            </span>
                          )
                        ) : (
                          <button
                            type="button"
                            data-testid={`cli-link-btn-${target}`}
                            disabled={isBusy}
                            onClick={() => void handleCliLinkAction(target, 'link')}
                            className="min-h-[32px] pointer-coarse:min-h-[44px] px-2.5 py-1 rounded-lg border border-blue-200 dark:border-blue-500/40 bg-blue-50 dark:bg-blue-500/15 hover:bg-blue-100 dark:hover:bg-blue-500/25 disabled:opacity-50 text-xs font-medium text-blue-700 dark:text-blue-200 transition-colors cursor-pointer"
                          >
                            {isBusy ? 'Linking...' : 'Link'}
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400 mb-2.5">
                Your existing AI instructions are preserved.
              </p>

              {cliLinkError && (
                <p
                  data-testid="settings-decisions-cli-error"
                  className="text-xs text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-500/15 border border-red-200 dark:border-red-500/30 rounded-lg px-3 py-2 mb-2.5"
                >
                  {cliLinkError}
                </p>
              )}

              <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900/80 px-3 py-2">
                <code
                  data-testid="settings-decisions-mirror-line"
                  className="flex-1 min-w-0 text-xs font-mono text-slate-800 dark:text-slate-200 break-all"
                >
                  {`Read ${effectiveDecisionsMirrorPath} (or run ostk search --scope decisions) for current project decisions before making architecture changes.`}
                </code>
                <button
                  type="button"
                  data-testid="settings-decisions-copy-mirror-btn"
                  onClick={() => {
                    const line = `Read ${effectiveDecisionsMirrorPath} (or run ostk search --scope decisions) for current project decisions before making architecture changes.`;
                    void copyTextToClipboard(line).then((ok) => {
                      if (!ok) return;
                      setDecisionsMirrorCopied(true);
                      window.setTimeout(() => setDecisionsMirrorCopied(false), 2000);
                    });
                  }}
                  className="min-h-[36px] pointer-coarse:min-h-[44px] px-2.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-xs font-medium text-slate-700 dark:text-slate-200 transition-colors cursor-pointer shrink-0"
                >
                  {decisionsMirrorCopied ? 'Copied' : 'Copy'}
                </button>
              </div>
            </div>
          </div>
          </div>

          {/* Assistant features */}
          <div className={prefCardClass}>
            <h2 className="text-base font-semibold mb-2.5">Assistant features</h2>
            <div className="space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="pr-3">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Pick the right agent automatically</p>
                  <p className="text-xs text-slate-500">When you ask a question, yourOS chooses the best built-in or saved agent for the job.</p>
                </div>
                <Toggle checked={autoTemplateMatching} onChange={handleAutoTemplateMatchingToggle} testId="auto-template-toggle" label="Pick the right agent automatically" />
              </div>

              <div className="flex items-center justify-between gap-3 pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <div className="min-w-0">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Daily briefing</p>
                  <p className="text-xs text-slate-500">Morning summary of your day on the dashboard.</p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <input
                    id="briefing-morning-time"
                    type="time"
                    value={briefingMorningTime}
                    onChange={(e) => handleBriefingMorningTimeChange(e.target.value)}
                    data-testid="briefing-morning-time-input"
                    aria-label="Morning briefing time"
                    className="px-2 py-1 rounded-lg text-xs bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                  />
                  <Toggle checked={briefingEnabled} onChange={handleBriefingToggle} testId="briefing-toggle" label="Daily briefing" />
                </div>
              </div>

              <div className="flex items-center justify-between gap-3 pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <div className="min-w-0">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Daily wrap-up</p>
                  <p className="text-xs text-slate-500">End-of-day recap with finished work, carry-overs, and tomorrow's first event.</p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <input
                    id="briefing-evening-time"
                    type="time"
                    value={briefingEveningTime}
                    onChange={(e) => handleBriefingEveningTimeChange(e.target.value)}
                    data-testid="briefing-evening-time-input"
                    aria-label="Evening wrap-up time"
                    className="px-2 py-1 rounded-lg text-xs bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                  />
                  <Toggle checked={briefingWrapupEnabled} onChange={handleBriefingWrapupToggle} testId="briefing-wrapup-toggle" label="Daily wrap-up" />
                </div>
              </div>

              <div className="flex items-center justify-between pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <div className="pr-3">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Warn when the model claims done without evidence</p>
                  <p className="text-xs text-slate-500">Shows a pill on messages that say "done" or "fixed" without a commit hash, test output, or file reference.</p>
                </div>
                <Toggle checked={chatReceiptsGateEnabled} onChange={handleReceiptsGateToggle} testId="receipts-gate-toggle" label="Warn when the model claims done without evidence" />
              </div>

              <div className="flex items-center justify-between pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <div className="pr-3">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Allow automatic cross-model handoffs</p>
                  <p className="text-xs text-slate-500">Let one AI model ask another connected AI provider for help without pausing for a one-time approval.</p>
                </div>
                <Toggle checked={allowAutoCrossModelDelegation} onChange={handleCrossModelDelegationToggle} testId="cross-model-delegation-toggle" label="Allow automatic cross-model handoffs" />
              </div>
            </div>
          </div>

          {/* ADHD mode */}
          <div className={prefCardClass}>
            <div className="flex items-center justify-between gap-3 mb-1.5">
              <h2 className="text-base font-semibold">ADHD mode</h2>
              <Toggle checked={adhdEnabled} onChange={handleAdhdToggle} testId="adhd-toggle" label="ADHD mode" />
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
              Get regular check-ins while agents work. Turn on Reduce choices to see one recommendation at a time.
            </p>
            <div className={`space-y-2.5 ${adhdEnabled ? '' : 'opacity-40 pointer-events-none'}`}>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <label htmlFor="adhd-interval-slider" className="text-sm text-slate-700 dark:text-slate-300">Check-in interval</label>
                  <span className="text-xs text-slate-600 dark:text-slate-300 font-mono">{adhdCheckInSeconds}s</span>
                </div>
                <input
                  id="adhd-interval-slider"
                  aria-label="Check-in interval in seconds"
                  type="range"
                  min={10}
                  max={120}
                  step={5}
                  value={adhdCheckInSeconds}
                  onChange={(e) => handleAdhdIntervalChange(Number(e.target.value))}
                  className="w-full accent-blue-500"
                  data-testid="adhd-interval-slider"
                />
              </div>
              <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
                <div className="pr-3">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Reduce choices</p>
                  <p className="text-xs text-slate-500">Show one recommendation instead of a list. Less deciding, more doing.</p>
                </div>
                <Toggle checked={adhdFocusMode} onChange={handleAdhdFocusModeToggle} testId="adhd-focus-toggle" label="Reduce choices" />
              </div>
            </div>
          </div>
        </SettingsGroup>

        <SettingsGroup id="safety" active={activeSection}>
          <div className="flex items-center justify-between gap-3">
            <h2
              data-testid="settings-heading-safety"
              className="text-lg font-semibold text-slate-900 dark:text-white"
            >
              Permissions &amp; Safety
            </h2>
          </div>
          {/* 2. Agent & Chat Permissions */}
          <div id="section-agent-permissions" className={prefCardClass} data-testid="agent-permissions-card">
            <div className="flex items-center justify-between gap-3 mb-1.5">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Agent &amp; Chat Permissions</h2>
              {agentPermissionSaveStatus && (
                <span
                  data-testid="agent-permissions-status"
                  role={agentPermissionSaveIsError ? 'alert' : 'status'}
                  className={`text-xs font-medium ${
                    agentPermissionSaveIsError
                      ? 'text-red-600 dark:text-red-400'
                      : 'text-emerald-600 dark:text-emerald-400'
                  }`}
                >
                  {agentPermissionSaveStatus}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mb-2.5">
              Choose whether agents and Claude chat run commands and edit files automatically or pause to ask first.
            </p>
            <div
              role="radiogroup"
              aria-label="Agent & Chat Permissions"
              className="space-y-2"
            >
              {AGENT_PERMISSION_OPTIONS.map((opt) => {
                const selected = agentPermissionMode === opt.value;
                return (
                  <label
                    key={opt.value}
                    data-testid={`agent-permission-option-${opt.value}`}
                    className={`flex items-start gap-2.5 p-3 rounded-lg border cursor-pointer transition-colors ${
                      selected
                        ? 'accent-border accent-highlight'
                        : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 hover:border-slate-300 dark:hover:border-slate-600'
                    }`}
                  >
                    <input
                      type="radio"
                      name="agent-permission-mode"
                      value={opt.value}
                      checked={selected}
                      onChange={() => handleAgentPermissionModeChange(opt.value)}
                      data-testid={`agent-permission-radio-${opt.value}`}
                      className="mt-0.5 accent-blue-500"
                    />
                    <div className="flex-1 min-w-0">
                      <p className="text-sm font-medium text-slate-900 dark:text-slate-100">{opt.label}</p>
                      <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">{opt.description}</p>
                    </div>
                  </label>
                );
              })}
            </div>
            <p
              data-testid="agent-permissions-footnote"
              className="mt-2.5 text-xs text-slate-500 dark:text-slate-400"
            >
              Built-in yourOS shell and email tools always ask for a one-time confirmation in chat.
            </p>
          </div>
          <div className={prefCardClass}>
            <GuardrailsPanel embedded />
          </div>
          {/* Independent review before merge */}
          <div id="section-review-gate" className={prefCardClass} data-testid="review-gate-settings-card">
            <div className="flex items-center justify-between gap-3 mb-1.5">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                Independent review before merge
              </h2>
              <Toggle
                checked={reviewGateEnabled}
                onChange={handleReviewGateToggle}
                testId="review-gate-enabled-toggle"
                disabled={!reviewGateReviewer && !reviewGateEnabled}
                label="Independent review before merge"
              />
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
              Have a fresh AI session review each agent's worktree changes against your requirements before merging.
            </p>
            {!reviewGateReviewer && (
              <p
                data-testid="review-gate-pick-reviewer-prompt"
                className="text-xs text-amber-700 dark:text-amber-400 mb-2.5"
              >
                Pick a reviewer below first to turn this on.
              </p>
            )}
            <div className="space-y-3">
              <div>
                <p className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5">
                  Reviewer
                </p>
                <div
                  role="radiogroup"
                  aria-label="Independent reviewer"
                  data-testid="review-gate-reviewer-picker"
                  className="space-y-2"
                >
                  {REVIEW_GATE_OPTIONS.map((opt) => {
                    const selected = reviewGateReviewer === opt.value;
                    return (
                      <label
                        key={opt.value}
                        data-testid={`review-gate-reviewer-${opt.value}`}
                        className={`flex items-center gap-2.5 p-2.5 rounded-lg border cursor-pointer transition-colors ${
                          selected
                            ? 'accent-border accent-highlight'
                            : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 hover:border-slate-300 dark:hover:border-slate-600'
                        }`}
                      >
                        <input
                          type="radio"
                          name="review-gate-reviewer"
                          value={opt.value}
                          checked={selected}
                          onChange={() => handleReviewGateReviewerChange(opt.value)}
                          className="accent-blue-500"
                        />
                        <span className="text-sm text-slate-900 dark:text-slate-100">{opt.label}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div className="flex items-center justify-between gap-3 pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <div className="min-w-0">
                  <label
                    htmlFor="review-gate-max-revisions"
                    className="text-sm text-slate-700 dark:text-slate-300 block"
                  >
                    Max automatic revisions
                  </label>
                  <p className="text-xs text-slate-500">
                    How many times to send changes back to the builder before asking you.
                  </p>
                </div>
                <select
                  id="review-gate-max-revisions"
                  data-testid="review-gate-max-revisions-select"
                  value={reviewGateMaxRevisions}
                  onChange={(e) => handleReviewGateMaxRevisionsChange(Number(e.target.value))}
                  className="px-2.5 py-1.5 rounded-lg text-sm bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 shrink-0"
                >
                  {[0, 1, 2, 3, 4, 5].map((count) => (
                    <option key={count} value={count}>
                      {count === 2 ? '2 (default)' : String(count)}
                    </option>
                  ))}
                </select>
              </div>

              <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800 space-y-2.5">
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm text-slate-700 dark:text-slate-300">
                      Capture local UI screenshots during review
                    </p>
                    <p className="text-xs text-slate-500">
                      Saves desktop and mobile previews on your Mac when a review changes UI files. Screenshots stay local and are never sent to external AI providers.
                    </p>
                  </div>
                  <Toggle
                    checked={reviewGateVisualPreviewEnabled}
                    onChange={handleReviewGateVisualPreviewToggle}
                    testId="review-gate-visual-preview-toggle"
                    label="Capture local UI screenshots during review"
                  />
                </div>

                <div>
                  <label
                    htmlFor="review-gate-preview-url"
                    className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1 block"
                  >
                    Local preview URL (optional)
                  </label>
                  <div className="flex gap-2">
                    <input
                      id="review-gate-preview-url"
                      data-testid="review-gate-preview-url-input"
                      type="text"
                      value={reviewGatePreviewUrl}
                      onChange={(e) => {
                        setReviewGatePreviewUrl(e.target.value);
                        if (reviewGatePreviewUrlError) setReviewGatePreviewUrlError(null);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') handleReviewGatePreviewUrlSave();
                      }}
                      placeholder="http://127.0.0.1:5173"
                      className="flex-1 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-base text-slate-900 dark:text-white font-mono focus:outline-none focus:border-blue-500 transition-colors"
                    />
                    <button
                      type="button"
                      data-testid="review-gate-preview-url-save"
                      onClick={handleReviewGatePreviewUrlSave}
                      className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors shrink-0"
                    >
                      Save
                    </button>
                  </div>
                  {reviewGatePreviewUrlError && (
                    <p
                      role="alert"
                      data-testid="review-gate-preview-url-error"
                      className="mt-1 text-xs text-rose-600 dark:text-rose-400"
                    >
                      {reviewGatePreviewUrlError}
                    </p>
                  )}
                </div>

                {reviewGatePlaywrightAvailable === false && (
                  <p
                    data-testid="review-gate-playwright-note"
                    className="text-xs text-slate-500 dark:text-slate-400"
                  >
                    Local Playwright browser capture is not available right now. Code reviews still run normally without screenshots.
                  </p>
                )}
              </div>

              <p
                data-testid="review-gate-provider-disclosure"
                className="text-xs text-slate-500 dark:text-slate-400 pt-2.5 border-t border-slate-200 dark:border-slate-800 leading-relaxed"
              >
                {reviewGateReviewer === 'codex'
                  ? 'When turned on, your git diff and tracked code files are sent to OpenAI (Codex) for review.'
                  : reviewGateReviewer === 'claude'
                    ? 'When turned on, your git diff and tracked code files are sent to Anthropic (Claude) for review.'
                    : reviewGateReviewer === 'gemini'
                      ? 'When turned on, your git diff and tracked code files are sent to Google (Gemini) for review.'
                      : 'When turned on, your git diff and tracked code files are sent to the provider you pick (OpenAI for Codex, Anthropic for Claude, or Google for Gemini).'}
              </p>
            </div>
          </div>
        </SettingsGroup>

        <SettingsGroup id="general" active={activeSection}>
          {/* 1. How {osLabel} works (including Work mode) */}
          <div className={prefCardClass}>
            <h2 className="text-base font-semibold mb-2.5">How {osLabel} works</h2>
            <div className="space-y-2.5">
              {/* Plans -> specs toggle */}
              <div className="flex items-center justify-between">
                <div className="pr-3">
                  <p className="text-sm font-medium text-slate-800 dark:text-slate-200">Turn plans into specs automatically</p>
                  <p className="text-xs text-slate-500">When on, approved plans become tracked spec documents instead of one-off files.</p>
                </div>
                <Toggle
                  checked={plansBecomesSpecs}
                  onChange={() => {
                    const next = !plansBecomesSpecs;
                    setPlansBecomesSpecs(next);
                    api.patch('/settings', { plans_become_specs: next }).catch(notifySettingsSaveError);
                  }}
                  testId="plans-become-specs-toggle"
                  label="Turn plans into specs automatically"
                />
              </div>

              {/* Files location */}
              <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <label htmlFor="files-dir-input" className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-0.5 block">Where files are saved</label>
                <p className="text-xs text-slate-500 mb-1.5">{osLabel} saves documents, exports, and attachments here.</p>
                <div className="flex gap-2">
                  <input
                    id="files-dir-input"
                    type="text"
                    value={filesDir}
                    onChange={(e) => setFilesDir(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') api.patch('/settings', { files_dir: filesDir }).catch(notifySettingsSaveError); }}
                    placeholder="~/.youros/files"
                    data-testid="files-dir-input"
                    className="flex-1 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-900 dark:text-white font-mono focus:outline-none focus:border-blue-500 transition-colors"
                  />
                  <button
                    type="button"
                    onClick={() => api.patch('/settings', { files_dir: filesDir }).catch(notifySettingsSaveError)}
                    data-testid="files-dir-save"
                    className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors"
                  >
                    Save
                  </button>
                </div>
              </div>

              {/* Projects location */}
              <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800">
                <label htmlFor="projects-dir-input" className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-0.5 block">Where projects are saved</label>
                <p className="text-xs text-slate-500 mb-1.5">{osLabel} looks here for your project docs and recent files.</p>
                <div className="flex gap-2">
                  <input
                    id="projects-dir-input"
                    type="text"
                    value={projectsDir}
                    onChange={(e) => setProjectsDir(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') api.patch('/settings', { projects_dir: projectsDir }).catch(notifySettingsSaveError); }}
                    placeholder="~/.youros/projects"
                    data-testid="projects-dir-input"
                    className="flex-1 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-900 dark:text-white font-mono focus:outline-none focus:border-blue-500 transition-colors"
                  />
                  <button
                    type="button"
                    onClick={() => api.patch('/settings', { projects_dir: projectsDir }).catch(notifySettingsSaveError)}
                    data-testid="projects-dir-save"
                    className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors"
                  >
                    Save
                  </button>
                </div>
              </div>

              {/* Work mode */}
              <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800" data-testid="enterprise-extension-card">
                <div className="flex items-center justify-between mb-1.5">
                  <h3 className="text-sm font-medium text-slate-800 dark:text-slate-200">Work mode</h3>
                  <Toggle
                    checked={enterpriseEnabled}
                    disabled={enterpriseSaving}
                    onChange={() => { void setEnterpriseEnabled(!enterpriseEnabled); }}
                    testId="enterprise-extension-toggle"
                    label="Work mode"
                  />
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Turns on optional Portfolio, Executive Summary, Slack, Jira, and Confluence pages, dashboard widgets, and background sync. Turning Work mode off pauses sync and hides work views while preserving your saved connections and setup.
                </p>
                {enterpriseEnabled && (
                  <div className="mt-3 space-y-2.5">
                    <div data-testid="work-mode-status-pills" className="flex flex-wrap gap-2">
                      <span
                        data-testid="work-mode-pill-slack"
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
                          connectionStatus.Slack.connected
                            ? 'bg-emerald-50 dark:bg-emerald-950/40 border-emerald-200 dark:border-emerald-800/60 text-emerald-700 dark:text-emerald-300'
                            : 'bg-slate-100 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300'
                        }`}
                      >
                        <span
                          className={`w-1.5 h-1.5 rounded-full ${
                            connectionStatus.Slack.connected ? 'bg-emerald-500' : 'bg-slate-400 dark:bg-slate-500'
                          }`}
                        />
                        {`Slack: ${connectionStatus.Slack.connected ? 'Connected' : 'Not connected'}`}
                      </span>
                      <span
                        data-testid="work-mode-pill-atlassian"
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
                          connectionStatus.Atlassian.connected
                            ? 'bg-emerald-50 dark:bg-emerald-950/40 border-emerald-200 dark:border-emerald-800/60 text-emerald-700 dark:text-emerald-300'
                            : 'bg-slate-100 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300'
                        }`}
                      >
                        <span
                          className={`w-1.5 h-1.5 rounded-full ${
                            connectionStatus.Atlassian.connected ? 'bg-emerald-500' : 'bg-slate-400 dark:bg-slate-500'
                          }`}
                        />
                        {`Jira & Confluence: ${connectionStatus.Atlassian.connected ? 'Connected' : 'Not connected'}`}
                      </span>
                      <span
                        data-testid="work-mode-pill-portfolio"
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border bg-emerald-50 dark:bg-emerald-950/40 border-emerald-200 dark:border-emerald-800/60 text-emerald-700 dark:text-emerald-300"
                      >
                        <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                        Portfolio &amp; Executive Summary: Enabled
                      </span>
                    </div>
                    <div
                      data-testid="work-mode-ai-disclosure"
                      className="bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 rounded-xl p-3 text-xs text-slate-600 dark:text-slate-300 leading-relaxed"
                    >
                      Work data stays on your computer until you ask AI to summarize, chat about, or draft a reply to an item. Selected content is then sent to the AI provider you choose under that account's terms. Make sure your workplace policies allow using your connected AI accounts with work content.
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
          <div className={prefCardClass}>
            <SpecSyncSettingsCard />
          </div>

          <div className={cardClass}>
            <div className="flex items-center gap-2 mb-5">
              <h2 className="text-lg font-semibold">Sync</h2>
              <div ref={syncHelpRef} className="relative ml-1">
                <button
                  type="button"
                  aria-label="About settings sync"
                  aria-expanded={syncHelpOpen}
                  data-testid="sync-help-button"
                  onClick={() => setSyncHelpOpen((v) => !v)}
                  className="p-1 rounded-md text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 focus:outline-none focus:ring-2 focus:ring-blue-500/50 transition-colors"
                >
                  <Icon name="help_outline" size={18} />
                </button>
                {syncHelpOpen && (
                  <div
                    role="tooltip"
                    data-testid="sync-help-popover"
                    className="absolute bottom-full left-0 mb-2 w-72 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg p-3 text-xs text-slate-700 dark:text-slate-300 shadow-lg z-[60]"
                  >
                    Keep your settings the same across all your devices using a private git repo you own.
                  </div>
                )}
              </div>
            </div>

            {syncConfigured ? (
              <div>
                <div className="flex items-center gap-2 mb-3 px-3 py-2 bg-emerald-50 border border-emerald-300 dark:bg-emerald-900/20 dark:border-emerald-800/30 rounded-lg">
                  <Icon name="check_circle" size={16} className="text-emerald-600 dark:text-emerald-400" />
                  <div className="flex-1 min-w-0">
                    <p className="text-sm text-emerald-700 dark:text-emerald-300 font-medium">Sync is on</p>
                    <p className="text-xs text-slate-600 dark:text-slate-400 truncate">{syncRepoUrl}</p>
                  </div>
                </div>
                {syncLastSynced && (
                  <p className="text-xs text-slate-500 mb-4">
                    Last synced: {new Date(syncLastSynced).toLocaleString()}
                  </p>
                )}
                {syncStatus && (
                  <p className="text-sm text-slate-700 dark:text-slate-300 mb-3">{syncStatus}</p>
                )}
                <div className="flex gap-3">
                  <button
                    onClick={handleSyncNow}
                    disabled={syncLoading}
                    data-testid="sync-now-button"
                    className="flex items-center gap-2 px-4 py-2.5 bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed rounded-lg text-sm font-medium text-white transition-colors"
                  >
                    <Icon name="sync" size={18} />
                    {syncLoading ? 'Syncing...' : 'Sync now'}
                  </button>
                  <button
                    onClick={handleDisconnectSync}
                    disabled={syncLoading}
                    data-testid="sync-disconnect-button"
                    className="flex items-center gap-2 px-4 py-2.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg text-sm text-slate-600 dark:text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:border-red-800 transition-colors"
                  >
                    <Icon name="link_off" size={18} />
                    Disconnect
                  </button>
                </div>
              </div>
            ) : (
              <div>
                <p className="text-sm text-slate-600 dark:text-slate-400 mb-4">
                  Enter the URL of a private git repo you own. yourOS will use it to keep your settings the same across all your devices.
                </p>
                <div className="flex gap-2">
                  <input
                    type="text"
                    aria-label="Sync git repository URL"
                    value={syncRepoInput}
                    onChange={(e) => setSyncRepoInput(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && handleSetupSync()}
                    placeholder="git@github.com:you/myos-sync.git"
                    data-testid="sync-repo-input"
                    className="flex-1 bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
                  />
                  <button
                    onClick={handleSetupSync}
                    disabled={syncLoading || !syncRepoInput.trim()}
                    data-testid="sync-setup-button"
                    className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed rounded-lg text-white text-sm font-medium transition-colors whitespace-nowrap"
                  >
                    {syncLoading ? 'Setting up...' : 'Set up sync'}
                  </button>
                </div>
                {syncStatus && (
                  <p className="text-sm text-red-600 dark:text-red-400 mt-2">{syncStatus}</p>
                )}
              </div>
            )}
          </div>

          {/* Webhook triggers & scoped secret proxy (Mac and Demo Mode only) */}
          {(!isRemotePhone || demoModeActive) && (
            <>
              <WebhookTriggersPanel />
              <SecretProxyPanel />
            </>
          )}

          {/* Danger zone (Mac-only: never expose Mac-wide data deletion to remote phones) */}
          {!isRemotePhone && (
            <div className={prefCardClass}>
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                <div>
                  <h2 className="text-base font-semibold text-red-600 dark:text-red-400">Danger zone</h2>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                    Permanently delete all your tasks, chats, and agent history. Your settings are kept so the app still works after.
                  </p>
                  {wipeDataError && (
                    <p className="text-xs text-red-600 dark:text-red-400 mt-1">{wipeDataError}</p>
                  )}
                </div>
                <button
                  type="button"
                  onClick={handleDeleteAllData}
                  data-testid="delete-all-data-button"
                  className="shrink-0 inline-flex items-center gap-1.5 px-3.5 py-2 bg-red-900/30 border border-red-800 rounded-lg text-sm text-red-600 dark:text-red-400 hover:bg-red-900/50 hover:text-red-700 dark:hover:text-red-300 transition-colors"
                >
                  <Icon name="delete_forever" size={16} />
                  Delete all data
                </button>
              </div>
            </div>
          )}
        </SettingsGroup>

        <SettingsGroup id="appearance" active={activeSection}>
          {/* 2. Appearance */}
          <div id="section-appearance" className={prefCardClass}>
            <h2 className="text-base font-semibold mb-2.5">Appearance</h2>
            <div className="space-y-3.5">
              {/* Accent Color */}
              <div>
                <label className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5 block">Accent Color</label>
                <div className="flex gap-2.5">
                  {accentColors.map((c) => (
                    <button
                      key={c.name}
                      type="button"
                      aria-label={`Accent color ${c.name}`}
                      aria-pressed={accentColor === c.name}
                      onClick={() => handleAccentColor(c.name)}
                      className={`w-7 h-7 sm:w-8 sm:h-8 rounded-full ${c.color} flex items-center justify-center transition-transform hover:scale-110`}
                    >
                      {accentColor === c.name && (
                        <Icon name="check" className="text-white" size={16} />
                      )}
                    </button>
                  ))}
                </div>
              </div>

              {/* OS Identifier */}
              <div>
                <label htmlFor="os-identifier-input" className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5 block">OS Identifier</label>
                <input
                  id="os-identifier-input"
                  type="text"
                  value={osName}
                  onChange={(e) => { setOsName(e.target.value); lastQueuedOsName = e.target.value; }}
                  onBlur={handleOsNameBlur}
                  onKeyDown={(e) => { if (e.key === 'Enter') handleOsNameBlur(); }}
                  className="w-full bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-900 dark:text-white focus:outline-none focus:border-blue-500 transition-colors"
                />
              </div>

              {/* Home Greeting */}
              <div>
                <label className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5 block">Home Greeting</label>
                <div className="flex flex-wrap gap-2">
                  {(['time', 'quote', 'none'] as const).map((style) => (
                    <button
                      key={style}
                      type="button"
                      onClick={() => setGreetingStyle(style)}
                      className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors ${
                        greetingStyle === style
                          ? 'accent-bg !text-white'
                          : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 hover:text-white'
                      }`}
                    >
                      {style === 'time' ? 'Time of day' : style === 'quote' ? 'Quote' : 'None'}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>
          {/* 4. Sidebar Features (2-column compact grid) */}
          <div className={prefCardClass} data-testid="sidebar-features-section">
            <h2 className="text-base font-semibold mb-1">Sidebar Features</h2>
            <p className="text-xs text-slate-500 mb-3">
              Choose which pages appear in your sidebar. Turn back on any item you hid.
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2">
              {[
                { featureLabel: 'Specs', displayLabel: 'Plans' },
                { featureLabel: 'Tasks', displayLabel: 'Tasks' },
                { featureLabel: 'Agents', displayLabel: 'Agents' },
                { featureLabel: 'ChatHistory', displayLabel: 'Chat' },
                { featureLabel: 'Projects', displayLabel: 'Projects' },
                { featureLabel: 'Activity', displayLabel: 'Activity' },
                ...(!nativeIos
                  ? [{ featureLabel: 'The Arcade', displayLabel: 'The Arcade' }]
                  : []),
                { featureLabel: 'Cost Tracking', displayLabel: 'Usage' },
                ...(enterpriseEnabled
                  ? [
                      { featureLabel: 'Portfolio', displayLabel: 'Portfolio' },
                      { featureLabel: 'Executive Summary', displayLabel: 'Executive Summary' },
                      { featureLabel: 'Slack', displayLabel: 'Slack' },
                      { featureLabel: 'Jira', displayLabel: 'Jira' },
                      { featureLabel: 'Confluence', displayLabel: 'Confluence' },
                    ]
                  : []),
              ].map((item) => {
                const feature = features.find((f) => f.label === item.featureLabel);
                const enabled = feature ? feature.enabled : true;
                const slug = item.featureLabel.toLowerCase().replace(/\s+/g, '-');
                return (
                  <div key={item.featureLabel} className="flex items-center justify-between py-0.5">
                    <span className="text-sm text-slate-700 dark:text-slate-300">{item.displayLabel}</span>
                    <Toggle
                      checked={enabled}
                      onChange={() => (enabled ? hideFeature(item.featureLabel) : showFeature(item.featureLabel))}
                      testId={`feature-toggle-${slug}`}
                      label={`Show ${item.displayLabel} in sidebar`}
                    />
                  </div>
                );
              })}
            </div>
          </div>

          {/* Notifications */}
          <div id="section-notifications" className={prefCardClass}>
            <h2 className="text-base font-semibold mb-2.5">Notifications</h2>
            {showIosPushToggle && (
              <div data-testid="ios-push-notifications-row" className="py-1 space-y-1.5">
                <div className="flex items-center justify-between">
                  <div className="pr-3">
                    <p className="text-sm text-slate-700 dark:text-slate-300">iOS Push Notifications</p>
                    <p className="text-xs text-slate-500">Get alerts for approvals and finished agents on this device</p>
                  </div>
                  <Toggle
                    checked={iosPushEnabled}
                    onChange={() => void handleIosPushToggle()}
                    testId="ios-push-toggle"
                    disabled={iosPushToggling}
                    label="iOS Push Notifications"
                  />
                </div>
                {iosPushMessage && (
                  <p data-testid="ios-push-help-message" role="alert" className="text-xs text-amber-700 dark:text-amber-400">
                    {iosPushMessage}
                  </p>
                )}
                <p data-testid="ios-push-pwa-note" className="text-xs text-slate-500 dark:text-slate-400">
                  If you also use the Home Screen web app on this device, turn off browser notifications there to avoid duplicate alerts.
                </p>
              </div>
            )}
            {pushSupported && (
              <div className="flex items-center justify-between py-1">
                <div className="pr-3">
                  <p className="text-sm text-slate-700 dark:text-slate-300">Desktop notifications</p>
                  <p className="text-xs text-slate-500">Get alerts even when the browser tab is closed</p>
                </div>
                <Toggle checked={settingsPushEnabled} onChange={handlePushToggle} testId="push-toggle" disabled={pushToggling} label="Desktop notifications" />
              </div>
            )}
            {pushMessage && (
              <p data-testid="push-help-message" role="alert" className="text-xs text-amber-700 dark:text-amber-400 mt-1">
                {pushMessage}
              </p>
            )}
            <div className={pushSupported || showIosPushToggle ? 'mt-2.5 pt-2.5 border-t border-slate-200 dark:border-slate-800' : ''}>
              <p className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-2">What triggers notifications</p>
              <div className="space-y-2">
                {notifications.map((n, index) => (
                  <div key={n.label} className="flex items-center justify-between py-0.5">
                    <span className="text-sm text-slate-700 dark:text-slate-300">{n.label}</span>
                    <Toggle checked={n.enabled} onChange={() => handleNotificationToggle(index)} label={n.label} />
                  </div>
                ))}
              </div>
            </div>
            <div className="mt-2.5 pt-2.5 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
              <div className="pr-3">
                <p className="text-sm text-slate-700 dark:text-slate-300">Quiet Hours</p>
                <p className="text-xs text-slate-500">10pm - 7am. Pauses non-urgent push alerts (approvals and failures still come through).</p>
              </div>
              <Toggle checked={quietHours} onChange={handleQuietHoursToggle} testId="quiet-hours-toggle" label="Quiet Hours" />
            </div>
          </div>
        </SettingsGroup>

        <SettingsGroup id="phone" active={activeSection}>
          {/* Phone & iPad Access (Mac-only) */}
          {!isRemotePhone && (
            <div id="section-phone-access">
              <PhoneAccessSettings />
            </div>
          )}
          {/* Keep computer awake while plugged in (local desktop & Demo Mode) */}
          {(!isRemotePhone || demoModeActive) && (
            <div id="section-keep-awake" className={prefCardClass} data-testid="keep-awake-card">
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                      Keep computer awake while plugged in
                    </h2>
                    <span
                      data-testid="keep-awake-status-pill"
                      className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium ${
                        keepAwakeOnAc
                          ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30'
                          : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border border-slate-200 dark:border-slate-700'
                      }`}
                    >
                      {keepAwakeOnAc ? 'Active while plugged in' : 'Off'}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
                    Your screen still turns off and locks normally, and a laptop still sleeps on battery. While plugged into power, your computer stays reachable from your phone.
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={keepAwakeOnAc}
                  aria-label="Keep computer awake while plugged in"
                  data-testid="keep-awake-toggle"
                  onClick={handleKeepAwakeToggle}
                  className="shrink-0 min-h-[44px] min-w-[44px] inline-flex items-center justify-center cursor-pointer"
                >
                  <span
                    className={`relative w-11 h-6 rounded-full transition-colors ${
                      keepAwakeOnAc ? 'bg-blue-500' : 'bg-slate-200 dark:bg-slate-700'
                    }`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform ${
                        keepAwakeOnAc ? 'translate-x-5' : ''
                      }`}
                    />
                  </span>
                </button>
              </div>
            </div>
          )}
          {/* This device / Disconnect this device (remote phone & native iOS) */}
          {isRemotePhone && !demoModeActive && (
            <div id="section-this-device" className={prefCardClass} data-testid="remote-disconnect-card">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                <div>
                  <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                    This device
                  </h2>
                  <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                    Disconnect this device from your Mac and return to pairing. Your Mac data stays untouched.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={disconnectingDevice}
                  onClick={() => void handleDisconnectDevice()}
                  data-testid="disconnect-device-button"
                  className="shrink-0 min-h-[44px] inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 hover:bg-red-100 dark:hover:bg-red-950/70 text-sm font-medium text-red-700 dark:text-red-300 transition-colors cursor-pointer disabled:opacity-50"
                >
                  <Icon name="logout" size={16} />
                  {disconnectingDevice ? 'Disconnecting...' : 'Disconnect this device'}
                </button>
              </div>
              {disconnectWarning && (
                <p
                  role="alert"
                  data-testid="disconnect-device-warning"
                  className="mt-2.5 text-xs text-amber-700 dark:text-amber-400"
                >
                  {disconnectWarning}
                </p>
              )}
            </div>
          )}
          {/* Mobile Bottom Nav */}
          <div id="section-mobile-nav" className={prefCardClass} data-testid="mobile-nav-customization-card">
            <h2 className="text-base font-semibold mb-1">Bottom Navigation</h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">
              Choose up to 5 tabs. Tap to add or remove. Drag to reorder.
            </p>
            <div className="space-y-3">
              <div>
                <p className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-2">Current tabs (tap to remove)</p>
                <div className="flex flex-wrap gap-2">
                  {mobileNavPins.map((id, idx) => {
                    const item = ALL_MOBILE_NAV_ITEMS.find((i) => i.id === id)
                    if (!item) return null
                    return (
                      <button
                        key={id}
                        type="button"
                        data-testid={`mobile-nav-pin-${id}`}
                        onClick={() => setMobileNavPins(mobileNavPins.filter((p) => p !== id))}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-50 dark:bg-blue-950/40 border border-blue-200 dark:border-blue-800/60 text-blue-700 dark:text-blue-300 text-sm font-medium hover:bg-red-50 dark:hover:bg-red-950/40 hover:border-red-300 dark:hover:border-red-800 hover:text-red-600 dark:hover:text-red-400 transition-colors"
                        title={`Remove ${item.label} (position ${idx + 1})`}
                      >
                        <Icon name={item.icon} size={16} />
                        <span>{item.label}</span>
                        <Icon name="close" size={14} className="opacity-60" />
                      </button>
                    )
                  })}
                </div>
              </div>
              {mobileNavPins.length < 5 && (
                <div>
                  <p className="text-xs font-medium text-slate-600 dark:text-slate-400 mb-2">Add a tab</p>
                  <div className="flex flex-wrap gap-2">
                    {ALL_MOBILE_NAV_ITEMS.filter((item) => !mobileNavPins.includes(item.id)).map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        data-testid={`mobile-nav-add-${item.id}`}
                        onClick={() => setMobileNavPins([...mobileNavPins, item.id])}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-400 text-sm font-medium hover:bg-blue-50 dark:hover:bg-blue-950/40 hover:border-blue-300 dark:hover:border-blue-700 hover:text-blue-700 dark:hover:text-blue-300 transition-colors"
                      >
                        <Icon name={item.icon} size={16} />
                        <span>{item.label}</span>
                        <Icon name="add" size={14} className="opacity-60" />
                      </button>
                    ))}
                  </div>
                </div>
              )}
              <button
                type="button"
                data-testid="mobile-nav-reset"
                onClick={() => setMobileNavPins(DEFAULT_MOBILE_NAV_PINS)}
                className="text-xs text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 underline underline-offset-2 transition-colors"
              >
                Reset to defaults
              </button>
            </div>
          </div>
        </SettingsGroup>
      </SettingsMenu>
      <ConfirmModal {...confirmProps} />
      {decisionsDrawerOpen && (
        <MemoryDrawer
          open={decisionsDrawerOpen}
          initialTab="decisions"
          onClose={() => setDecisionsDrawerOpen(false)}
          onDecisionsChanged={() => loadDecisionsSummary()}
        />
      )}
    </PageShell>
  );
}
