import { useState, useEffect, useCallback, useRef, type MouseEvent, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import Icon from '../components/Icon';
import PageShell from '../components/PageShell';
import QuickAddTaskModal from '../components/QuickAddTaskModal';
import QuickSpawnAgentModal from '../components/QuickSpawnAgentModal';
import DashboardCustomizeModal from '../components/DashboardCustomizeModal';
import RecentSpecsWidget from '../components/RecentSpecsWidget';
import JiraWidget from '../components/JiraWidget';
import ConfluenceWidget from '../components/ConfluenceWidget';
import CompetitiveIntelWidget from '../components/CompetitiveIntelWidget';
import DependencyMapWidget from '../components/DependencyMapWidget';
import QueryWidget from '../components/QueryWidget';
import { QUERY_PRESETS } from '../components/queryPresets';
import { Card, SkeletonLine } from '../components/ui';
import { api } from '../lib/api';
import { isDemoMode } from '../lib/demoMode';
import { PROVIDER_NAMES, quietLabel, type LiveChat } from '../lib/liveChats';
import { formatDisplayTitle } from '../components/ChatList';
import { reportError } from '../lib/reportError';
import { renderMarkdown } from '../lib/markdown';
import {
  useAppStore,
  DASHBOARD_WIDGET_LABELS,
  ENTERPRISE_DASHBOARD_WIDGETS,
  widgetDefaultSize,
  type DashboardWidgetSize,
} from '../stores/app';
import { useDashboardStore } from '../stores/dashboardStore';
import { ClampedDescription } from '../components/ClampedDescription';
import CalendarGridWidget from '../components/CalendarGridWidget';
import MissionControlFleetStrip from '../components/MissionControlFleetStrip';
import SmartNudgesCard from '../components/SmartNudgesCard';

interface ActionItem {
  type: 'reply_email' | 'close_task' | 'prep_meeting' | 'review_agent';
  label: string;
  action_url: string;
  context: string;
}

interface BriefingReminder {
  id?: string;
  text: string;
  fire_at_local?: string;
  time?: string;
  fire_at_utc?: string;
}

interface BriefingData {
  show: boolean;
  briefing: string | null;
  action_items?: ActionItem[];
  reminders_today?: BriefingReminder[];
  // Frontend-only marker. Set to true by the fetch catch block so the
  // empty-state UI knows the API call failed and should NOT lie that
  // the user "dismissed" the briefing. Before this field, a network
  // blip or zombie proxy hanging for 5s would fall through to the
  // "dismissed" copy even though the user never touched Dismiss.
  // See needle 281.
  unavailable?: boolean;
}

interface WrapupTaskItem {
  id?: string;
  title?: string;
  text?: string;
  priority?: string;
}

interface WrapupAgentItem {
  id?: string;
  name?: string;
  title?: string;
  task?: string;
  status?: string;
}

interface WrapupTomorrowEvent {
  title?: string;
  summary?: string;
  time?: string;
  start_local?: string;
  start?: string;
}

interface WrapupCommitItem {
  sha: string;
  message: string;
}

interface DailyWrapupData {
  show?: boolean;
  dismissed?: boolean;
  summary?: string | null;
  briefing?: string | null;
  closed_today?: Array<string | WrapupTaskItem>;
  closed_today_count?: number;
  carry_over_tasks?: Array<string | WrapupTaskItem>;
  agent_runs_today?: Array<string | WrapupAgentItem> | number;
  commits_today?: WrapupCommitItem[];
  tomorrow_first_event?: string | WrapupTomorrowEvent | null;
  unavailable?: boolean;
}

const WRAPUP_LIST_CAP = 5;

function parseTimeToMinutes(hhmm: string | undefined, fallbackMinutes: number): number {
  if (!hhmm || typeof hhmm !== 'string') return fallbackMinutes;
  const match = /^(\d{1,2}):(\d{2})$/.exec(hhmm.trim());
  if (!match) return fallbackMinutes;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (Number.isNaN(hours) || Number.isNaN(minutes) || hours < 0 || hours > 23 || minutes < 0 || minutes > 59) {
    return fallbackMinutes;
  }
  return hours * 60 + minutes;
}

function isAtOrAfterLocalTime(hhmm: string | undefined, fallbackMinutes: number): boolean {
  const now = new Date();
  const currentMinutes = now.getHours() * 60 + now.getMinutes();
  return currentMinutes >= parseTimeToMinutes(hhmm, fallbackMinutes);
}

function formatReminderTime(rem: BriefingReminder): string {
  if (rem.fire_at_local) return rem.fire_at_local;
  if (rem.time) return rem.time;
  if (rem.fire_at_utc) {
    try {
      const dt = new Date(rem.fire_at_utc);
      if (!Number.isNaN(dt.getTime())) {
        return dt.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
      }
    } catch {
      return '';
    }
  }
  return '';
}

function hasWrapupPayload(data: DailyWrapupData | null | undefined): boolean {
  if (!data || typeof data !== 'object') return false;
  return (
    typeof data.summary === 'string' ||
    typeof data.briefing === 'string' ||
    Array.isArray(data.closed_today) ||
    Array.isArray(data.carry_over_tasks) ||
    Array.isArray(data.agent_runs_today) ||
    typeof data.agent_runs_today === 'number' ||
    Array.isArray(data.commits_today) ||
    Boolean(data.tomorrow_first_event)
  );
}

function getWrapupItemLabel(item: string | WrapupTaskItem | WrapupAgentItem): string {
  if (typeof item === 'string') return item;
  if ('title' in item && item.title) return item.title;
  if ('name' in item && item.name) return item.name;
  if ('text' in item && item.text) return item.text;
  if ('task' in item && item.task) return item.task;
  return item.id || 'Item';
}

// localStorage key used to paint the last-known briefing within the
// 300ms primary-rows budget. Value shape: { ts, data: BriefingData }.
// Expires after 24 hours so a stale briefing from yesterday is never
// reused. See CLAUDE.md "300ms primary rows from localStorage" rule.
const BRIEFING_SEED_KEY = 'myos.briefing.last';
const BRIEFING_SEED_MAX_AGE_MS = 24 * 60 * 60 * 1000;

function readBriefingSeed(): BriefingData | null {
  if (isDemoMode()) return null;
  try {
    if (typeof window === 'undefined') return null;
    const raw = localStorage.getItem(BRIEFING_SEED_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { ts?: number; data?: BriefingData };
    if (!parsed || typeof parsed.ts !== 'number' || !parsed.data) return null;
    if (Date.now() - parsed.ts > BRIEFING_SEED_MAX_AGE_MS) return null;
    return parsed.data;
  } catch {
    return null;
  }
}

function writeBriefingSeed(data: BriefingData): void {
  if (isDemoMode()) return;
  try {
    if (typeof window === 'undefined') return;
    // Only cache briefings with actual content. A null briefing
    // (generating) or a dismissed/unavailable state is not worth
    // painting on the next mount.
    if (!data.show || !data.briefing) return;
    const payload = JSON.stringify({ ts: Date.now(), data });
    localStorage.setItem(BRIEFING_SEED_KEY, payload);
  } catch {
    // ignore quota errors
  }
}

interface FocusTask {
  title: string;
  id: string;
  priority: string;
}

interface RecentTask {
  id: string;
  title: string;
  priority: string;
}

interface CompoundTask {
  id: string;
  title: string;
  blocks_count: number;
}

interface CompoundsData {
  top: CompoundTask | null;
  all: CompoundTask[];
}

interface DashboardData {
  counts: { open: number; closed: number; p0: number; p1: number; p2: number };
  focus: FocusTask[];
  recent_tasks: RecentTask[];
  hay_count: number;
  ostk_status: string;
}


interface CalendarEvent {
  id: string
  summary?: string
  start: { dateTime?: string; date?: string }
  end: { dateTime?: string; date?: string }
  location?: string
  hangoutLink?: string
  colorId?: string
}




const focusIcons = ['code', 'mail', 'smart_toy', 'target', 'bolt'];
const focusIconBadgeClass = 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300';

interface NativeChatTabSummary {
  id: string;
  name?: string;
  messages?: unknown[];
  updatedAt?: string;
  updated_at?: string;
  archived?: boolean;
}

interface RecentPickupChat {
  kind: 'live' | 'tab';
  id: string;
  source?: string;
  title: string;
  providerLabel: string;
  state?: LiveChat['state'];
  ageSeconds?: number;
  sortMs: number;
}

function pickMostRecentConversation(
  chats: unknown,
  tabs: unknown,
): RecentPickupChat | null {
  const candidates: RecentPickupChat[] = [];

  if (Array.isArray(chats)) {
    for (const raw of chats) {
      if (!raw || typeof raw !== 'object') continue;
      const c = raw as LiveChat;
      if (typeof c.id !== 'string' && typeof c.title !== 'string') continue;
      const parsedMs = c.last_active_at ? Date.parse(c.last_active_at) : Number.NaN;
      const ageSeconds =
        typeof c.age_seconds === 'number' && Number.isFinite(c.age_seconds)
          ? c.age_seconds
          : undefined;
      const sortMs = Number.isFinite(parsedMs)
        ? parsedMs
        : ageSeconds !== undefined
          ? Date.now() - ageSeconds * 1000
          : 0;
      candidates.push({
        kind: 'live',
        id: c.id,
        source: c.source,
        title: c.title || '',
        providerLabel: PROVIDER_NAMES[c.provider] || c.provider || 'Chat',
        state: c.state,
        ageSeconds,
        sortMs,
      });
    }
  }

  if (Array.isArray(tabs)) {
    for (const raw of tabs) {
      if (!raw || typeof raw !== 'object') continue;
      const tab = raw as NativeChatTabSummary;
      if (typeof tab.id !== 'string' || !tab.id.trim() || tab.archived) continue;
      const cleanedTitle = formatDisplayTitle(tab.name);
      if (Array.isArray(tab.messages) && tab.messages.length === 0 && cleanedTitle === 'New chat') {
        continue;
      }
      const rawTs = tab.updatedAt || tab.updated_at;
      const parsedMs = rawTs ? Date.parse(rawTs) : Number.NaN;
      const sortMs = Number.isFinite(parsedMs) ? parsedMs : 0;
      const ageSeconds = Number.isFinite(parsedMs)
        ? Math.max(0, Math.floor((Date.now() - parsedMs) / 1000))
        : undefined;
      candidates.push({
        kind: 'tab',
        id: tab.id,
        title: tab.name || '',
        providerLabel: 'yourOS',
        ageSeconds,
        sortMs,
      });
    }
  }

  if (candidates.length === 0) return null;
  candidates.sort((a, b) => {
    if (b.sortMs !== a.sortMs) return b.sortMs - a.sortMs;
    const aAge = a.ageSeconds ?? Number.POSITIVE_INFINITY;
    const bAge = b.ageSeconds ?? Number.POSITIVE_INFINITY;
    return aAge - bAge;
  });
  return candidates[0] ?? null;
}

// Calendar widget range. Drives the agenda/day/week selector on the
// dashboard's calendar card. Stored as a string in localStorage so
// the user's choice survives a reload.
type CalendarRange = 'agenda' | 'day' | 'week' | 'month';

const CALENDAR_RANGE_KEY = 'myos.calendar_widget_range';

// How many days each range covers. Matches the values the backend
// /calendar/events route accepts on the ?days= query param.
const CALENDAR_RANGE_DAYS: Record<CalendarRange, number> = {
  agenda: 14,
  day: 1,
  week: 7,
  month: 31,
};

// Plain-language label shown in the widget's selector. No jargon, no
// abbreviations, so the meaning is obvious at a glance.
const CALENDAR_RANGE_LABEL: Record<CalendarRange, string> = {
  agenda: 'Agenda',
  day: 'Day',
  week: 'Week',
  month: 'Month',
};

function readCalendarRange(): CalendarRange {
  if (isDemoMode() || typeof window === 'undefined') return 'agenda';
  try {
    const raw = localStorage.getItem(CALENDAR_RANGE_KEY);
    if (raw === 'agenda' || raw === 'day' || raw === 'week') return raw;
    if (raw === 'month') return 'agenda';
  } catch {
    // localStorage may throw in private windows. Fall back to default.
  }
  return 'agenda';
}

export default function Dashboard() {
  const navigate = useNavigate();
  const chatOpen = useAppStore((s) => s.chatOpen);
  const toggleChat = useAppStore((s) => s.toggleChat);
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled);
  const liveAgentsCount = useDashboardStore((s) => s.agentsCount);
  const liveTasksCount = useDashboardStore((s) => s.tasksCount);
  const displayOsName = useAppStore((s) => s.displayOsName());
  const dashboardWidgets = useAppStore((s) => s.dashboardWidgets);
  const setDashboardWidgets = useAppStore((s) => s.setDashboardWidgets);
  const dashboardWidgetSizes = useAppStore((s) => s.dashboardWidgetSizes);
  const setDashboardWidgetSizes = useAppStore((s) => s.setDashboardWidgetSizes);
  const dashboardLayout = useAppStore((s) => s.dashboardLayout);
  const greetingStyle = useAppStore((s) => s.greetingStyle);
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [compounds, setCompounds] = useState<CompoundsData | null>(null);
  const showBriefingTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  // Seed from localStorage so the Briefing card paints within the 300ms
  // primary-rows budget, before any network fetch completes. The fresh
  // fetch runs in the effect below and replaces this seed once it lands.
  const initialBriefingSeed = readBriefingSeed();
  const [briefing, setBriefing] = useState<BriefingData | null>(initialBriefingSeed);
  const [briefingLoading, setBriefingLoading] = useState(initialBriefingSeed === null);
  // True while a fresh briefing fetch is in flight on top of a seeded
  // briefing. Drives the small "Refreshing..." hint so the user knows
  // the card on screen is last-known and a newer one is on the way.
  const [briefingRefreshing, setBriefingRefreshing] = useState(initialBriefingSeed !== null);
  // UAT item 1: collapse a long calendar list in the briefing to the first 5,
  // with a "View all" toggle, so a busy day does not run off the banner.
  const [briefingEventsExpanded, setBriefingEventsExpanded] = useState(false);
  const [briefingMode, setBriefingMode] = useState<'morning' | 'wrapup'>('morning');
  const userSelectedBriefingModeRef = useRef(false);
  const [wrapup, setWrapup] = useState<DailyWrapupData | null>(null);
  const [wrapupLoading, setWrapupLoading] = useState(false);
  const [wrapupDismissed, setWrapupDismissed] = useState(false);
  const [wrapupExpanded, setWrapupExpanded] = useState<Record<string, boolean>>({});
  // Calendar widget range selector. Persisted to localStorage so a
  // reload restores the user's choice. Defaults to Agenda for a clean
  // readable list of upcoming events.
  const [calendarRange, setCalendarRange] = useState<CalendarRange>(() => readCalendarRange());
  // Events filtered to the chosen range, capped so the widget stays
  // compact. Undefined while the first fetch is in flight, [] when
  // the fetch returns nothing in the window.
  const [calendarEvents, setCalendarEvents] = useState<CalendarEvent[] | undefined>(undefined);
  const calendarReqSeqRef = useRef(0);
  const [quickAddTaskOpen, setQuickAddTaskOpen] = useState(false);
  const [quickSpawnOpen, setQuickSpawnOpen] = useState(false);
  const [customizeOpen, setCustomizeOpen] = useState(false);
  const [expandedWrapupSection, setExpandedWrapupSection] = useState<
    'closed' | 'carry_over' | 'agents' | 'commits' | null
  >(null);
  const [recentChat, setRecentChat] = useState<RecentPickupChat | null>(null);

  const toggleWrapupSection = (key: string) => {
    setWrapupExpanded((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const toggleExpandedWrapupSection = (
    section: 'closed' | 'carry_over' | 'agents' | 'commits',
  ) => {
    setExpandedWrapupSection((prev) => (prev === section ? null : section));
  };

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const [dashRes, compoundsRes] = await Promise.all([
        api.get<DashboardData>('/dashboard'),
        api.get<CompoundsData>('/dashboard/compounds').catch(() => null),
      ]);
      setData(dashRes);
      if (compoundsRes) setCompounds(compoundsRes);
    } catch (e) {
      reportError('Failed to fetch dashboard', e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchData();
    // Auto-refresh every 15s while the tab is visible so 'Today's Focus' stays current.
    const interval = setInterval(() => {
      if (!document.hidden) fetchData();
    }, 15000);
    return () => clearInterval(interval);
  }, [fetchData]);

  // Calendar widget fetch. Re-runs whenever the user changes the range
  // selector. Also re-runs every 60s to stay fresh.
  // We pass ?days= only when the range is not the default Week, so the
  // existing 7-day cache hit path stays warm.
  // Events are filtered to the current period window (start of
  // day/week/month through end of the window). No hard cap, the
  // grid views manage their own display limits.
  const fetchCalendarEvents = useCallback(async (range: CalendarRange) => {
    const seq = ++calendarReqSeqRef.current;
    const authStatus = await api
      .get<{ authenticated?: boolean }>('/calendar/auth/status')
      .catch(() => ({ authenticated: true }));
    if (seq !== calendarReqSeqRef.current) return;
    if (authStatus && authStatus.authenticated === false) {
      setCalendarEvents([]);
      return;
    }
    const days = CALENDAR_RANGE_DAYS[range];
    const path = days === 7 ? '/calendar/events' : `/calendar/events?days=${days}`;
    let res: { events: CalendarEvent[] } | null = null;
    try {
      res = await api.get<{ events: CalendarEvent[] }>(path);
    } catch {
      res = null;
    }
    if (seq !== calendarReqSeqRef.current) return;
    if (!res) {
      // UAT item 3: a transient fetch error must NOT blank a calendar that was
      // already populated. The 60s refetch hitting one network blip used to
      // clear everything. Keep the last good events; only fall back to empty on
      // the very first load (when there is nothing to preserve yet).
      setCalendarEvents((prev) => (prev && prev.length > 0 ? prev : []));
      return;
    }
    const now = new Date();
    let periodStart: Date;
    if (range === 'agenda' || range === 'day') {
      periodStart = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0, 0);
    } else if (range === 'week') {
      const d = new Date(now);
      d.setDate(d.getDate() - d.getDay());
      d.setHours(0, 0, 0, 0);
      periodStart = d;
    } else {
      periodStart = new Date(now.getFullYear(), now.getMonth(), 1, 0, 0, 0, 0);
    }
    const cutoff = periodStart.getTime() + days * 24 * 60 * 60 * 1000;
    const filtered = (res.events || []).filter((ev) => {
      const dateTime = ev.start?.dateTime;
      const dateOnly = ev.start?.date;
      let t: number;
      if (dateTime) {
        t = new Date(dateTime).getTime();
      } else if (dateOnly) {
        // UAT item 3: all-day events carry a date string with no time. Parsing
        // "2026-06-04" with new Date() treats it as UTC midnight, which in a
        // western timezone lands on the previous local day and drops today's
        // all-day events. Parse as LOCAL midnight so they stay visible.
        const [y, m, d] = dateOnly.split('-').map(Number);
        t = new Date(y, (m || 1) - 1, d || 1).getTime();
      } else {
        return false;
      }
      return t >= periodStart.getTime() && t <= cutoff;
    });
    setCalendarEvents(filtered);
  }, []);

  const hasNextMeetingWidget = dashboardWidgets.includes('next_meeting');
  useEffect(() => {
    if (!hasNextMeetingWidget) return;
    fetchCalendarEvents(calendarRange);
    const interval = setInterval(() => {
      if (!document.hidden) fetchCalendarEvents(calendarRange);
    }, 60000);
    return () => clearInterval(interval);
  }, [fetchCalendarEvents, calendarRange, hasNextMeetingWidget]);


  useEffect(() => {
    // If we have a seeded briefing on screen from localStorage, keep
    // showing it and flip the refreshing hint instead of blowing back
    // to the loading skeleton. The fetch below will replace the seed
    // once the fresh data lands.
    const hasSeed = readBriefingSeed() !== null;
    if (hasSeed) {
      setBriefingRefreshing(true);
    } else {
      setBriefingLoading(true);
    }
    let pollTimer: ReturnType<typeof setTimeout> | null = null;
    let retryCount = 0;
    // The backend may still be starting when the page first loads
    // (needle 315). Retry up to 3 times before giving up so a
    // short startup race does not permanently show "unavailable".
    const MAX_RETRIES = 3;

    const fetchBriefing = () => {
      api.get<BriefingData>('/briefing')
        .then((res) => {
          if (res.show && !res.briefing) {
            // Generating in background, poll again in 2s
            pollTimer = setTimeout(fetchBriefing, 2000);
          } else {
            setBriefing(res);
            setBriefingLoading(false);
            setBriefingRefreshing(false);
            writeBriefingSeed(res);
          }
        })
        .catch(() => {
          retryCount += 1;
          if (retryCount <= MAX_RETRIES) {
            // Backend may still be starting. Retry before giving up.
            pollTimer = setTimeout(fetchBriefing, 2000);
            return;
          }
          // The fetch failed after retries (network issue, backend
          // hang, vite proxy zombie, etc). If we have a seeded briefing
          // on screen already, keep it and just stop the refresh hint.
          // If we had nothing, fall through to the unavailable state.
          setBriefingRefreshing(false);
          setBriefing((current) => {
            if (current && current.show && current.briefing) {
              return current;
            }
            return { show: false, briefing: null, unavailable: true };
          });
          setBriefingLoading(false);
        });
    };

    // If this load is a browser reload (Cmd+R or Cmd+Shift+R), clear
    // any previous dismissal so the briefing shows fresh: a refresh means
    // "start over with today's state".
    // See needle: briefing-hard-refresh-reload.
    let isReload = false;
    try {
      const navEntries = performance.getEntriesByType('navigation') as PerformanceNavigationTiming[];
      if (navEntries.length > 0 && navEntries[0].type === 'reload') {
        isReload = true;
      }
    } catch {
      // Performance API unavailable (older browser, jsdom without stub).
      // Default to not-reload so we do not repeatedly un-dismiss.
    }

    if (isReload) {
      api.post('/briefing/undismiss', {})
        .catch(() => {})
        .finally(() => { fetchBriefing(); });
    } else {
      fetchBriefing();
    }
    return () => { if (pollTimer) clearTimeout(pollTimer); };
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (showBriefingTimerRef.current) {
        clearTimeout(showBriefingTimerRef.current);
        showBriefingTimerRef.current = null;
      }
    };
  }, []);

  const handleDismissBriefing = () => {
    if (showBriefingTimerRef.current) {
      clearTimeout(showBriefingTimerRef.current);
      showBriefingTimerRef.current = null;
    }
    api.post('/briefing/dismiss', {}).catch(() => {});
    setBriefing({ show: false, briefing: null });
  };

  const handleShowBriefing = () => {
    if (showBriefingTimerRef.current) {
      clearTimeout(showBriefingTimerRef.current);
      showBriefingTimerRef.current = null;
    }
    api.post('/briefing/undismiss', {}).catch(() => {});
    setBriefingLoading(true);
    let attempts = 0;
    const MAX_POLL_ATTEMPTS = 30;
    const poll = () => {
      if (!mountedRef.current) return;
      attempts += 1;
      api.get<BriefingData>('/briefing')
        .then((res) => {
          if (!mountedRef.current) return;
          if (res.show && !res.briefing) {
            if (attempts < MAX_POLL_ATTEMPTS) {
              showBriefingTimerRef.current = setTimeout(poll, 2000);
            } else {
              setBriefingLoading(false);
            }
          } else {
            setBriefing(res);
            setBriefingLoading(false);
            writeBriefingSeed(res);
          }
        })
        .catch(() => {
          if (mountedRef.current) setBriefingLoading(false);
        });
    };
    poll();
  };

  const fetchWrapup = useCallback(async () => {
    setWrapupLoading(true);
    try {
      const res = await api.get<DailyWrapupData>('/briefing/wrapup');
      if (!mountedRef.current) return null;
      if (!hasWrapupPayload(res) && res?.show !== false && res?.dismissed !== true) {
        setWrapup({ unavailable: true });
        return null;
      }
      setWrapup(res);
      if (res?.dismissed === true || res?.show === false) {
        setWrapupDismissed(true);
      } else {
        setWrapupDismissed(false);
      }
      return res;
    } catch {
      if (mountedRef.current) {
        setWrapup({ unavailable: true });
      }
      return null;
    } finally {
      if (mountedRef.current) {
        setWrapupLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    api.get<{ briefing_evening_time?: string; briefing_wrapup_enabled?: boolean }>('/settings')
      .then((settings) => {
        if (cancelled || !mountedRef.current || !settings) return;
        const enabled = settings.briefing_wrapup_enabled !== false;
        if (!enabled || userSelectedBriefingModeRef.current) return;
        const eveningTime = typeof settings.briefing_evening_time === 'string'
          ? settings.briefing_evening_time
          : '17:30';
        if (isAtOrAfterLocalTime(eveningTime, 17 * 60 + 30)) {
          api.get<DailyWrapupData>('/briefing/wrapup')
            .then((res) => {
              if (cancelled || !mountedRef.current || userSelectedBriefingModeRef.current) return;
              if (res && res.show !== false && res.dismissed !== true && hasWrapupPayload(res)) {
                setWrapup(res);
                setWrapupDismissed(false);
                setBriefingMode('wrapup');
              } else if (res && (res.dismissed === true || res.show === false)) {
                setWrapup(res);
                setWrapupDismissed(true);
              }
            })
            .catch(() => {
              // Fail silently when wrap-up endpoint is unavailable or unmocked.
            });
        }
      })
      .catch(() => {
        // Ignore settings failures so legacy mocks without /settings stay clean.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.get<{ chats?: LiveChat[] }>('/sessions/chats').catch(() => null),
      api.get<{ tabs?: NativeChatTabSummary[] }>('/chat/history').catch(() => null),
    ]).then(([sessionsRes, historyRes]) => {
      if (cancelled || !mountedRef.current) return;
      setRecentChat(pickMostRecentConversation(sessionsRes?.chats, historyRes?.tabs));
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleBriefingModeChange = (mode: 'morning' | 'wrapup') => {
    userSelectedBriefingModeRef.current = true;
    setBriefingMode(mode);
    if (mode === 'wrapup' && !wrapupLoading && (!wrapup || wrapup.unavailable)) {
      void fetchWrapup();
    }
  };

  const handleDismissWrapup = () => {
    api.post('/briefing/wrapup/dismiss', {}).catch(() => {});
    setWrapupDismissed(true);
    setWrapup((prev) => (prev ? { ...prev, show: false, dismissed: true } : { show: false, dismissed: true }));
  };

  const focusTasks = (data?.focus ?? []).map((t, i) => ({
    id: t.id,
    icon: focusIcons[i % focusIcons.length],
    title: t.title,
    subtitle: `Priority: ${t.priority}`,
    color: focusIconBadgeClass,
  }));

  const openFocusTask = (taskId: string) => {
    if (taskId) {
      navigate(`/tasks?focus=${encodeURIComponent(taskId)}`);
    } else {
      navigate('/tasks');
    }
  };

  const openCount = data?.counts?.open ?? 0;
  const closedCount = data?.counts?.closed ?? 0;

  const quickLaunchActions: Record<string, () => void> = {
    'New Task': () => setQuickAddTaskOpen(true),
    'Spawn Agent': () => setQuickSpawnOpen(true),
    'Open Chat': () => toggleChat(),
  };

  const quickLaunch = [
    { icon: 'add_task', label: 'New Task', color: 'text-slate-700 dark:text-slate-300', hoverBorder: 'hover:border-slate-300 dark:hover:border-slate-600' },
    { icon: 'bolt', label: 'Spawn Agent', color: 'text-cyan-600 dark:text-cyan-400', hoverBorder: 'hover:border-slate-300 dark:hover:border-slate-600' },
    { icon: 'chat', label: 'Open Chat', color: 'text-slate-700 dark:text-slate-300', hoverBorder: 'hover:border-slate-300 dark:hover:border-slate-600' },
  ];



  // cardClass replaced by Card component. Use: <Card hover padding="sm" className="sm:p-6">

  const now = new Date();
  const hour = now.getHours();
  const todayDateLabel = now.toLocaleDateString('en-US', {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
  });

  // Motivational quotes for the "quote" greeting style
  const motivationalQuotes = [
    'Small steps every day lead to big results.',
    'Focus on progress, not perfection.',
    'You are closer than you think.',
    'One thing at a time.',
    'Make today count.',
    'Trust the process.',
    'Keep building.',
  ];
  const quoteOfDay = motivationalQuotes[now.getDay()];
  const timeOfDayGreeting =
    hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';

  let greetingHeading: string;
  let greetingSubtitle: string;
  if (greetingStyle === 'none') {
    greetingHeading = displayOsName;
    greetingSubtitle = todayDateLabel;
  } else if (greetingStyle === 'quote') {
    greetingHeading = timeOfDayGreeting;
    greetingSubtitle = quoteOfDay;
  } else {
    greetingHeading = timeOfDayGreeting;
    greetingSubtitle = todayDateLabel;
  }

  // Render the Briefing banner (Morning Briefing or Daily Wrap-Up).
  const renderBriefing = () => {
    const briefingModeTabs = (
      <div
        role="group"
        aria-label="Briefing mode"
        data-testid="briefing-mode-tabs"
        className="inline-flex rounded-lg bg-slate-100/80 dark:bg-slate-800/70 p-0.5 text-xs border border-slate-200/80 dark:border-slate-700/80 shrink-0"
      >
        <button
          type="button"
          data-testid="briefing-tab-morning"
          aria-pressed={briefingMode === 'morning'}
          onClick={() => handleBriefingModeChange('morning')}
          className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
            briefingMode === 'morning'
              ? 'bg-white dark:bg-slate-700 text-blue-600 dark:text-blue-300 shadow-sm'
              : 'text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
          }`}
        >
          Morning
        </button>
        <button
          type="button"
          data-testid="briefing-tab-wrapup"
          aria-pressed={briefingMode === 'wrapup'}
          onClick={() => handleBriefingModeChange('wrapup')}
          className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
            briefingMode === 'wrapup'
              ? 'bg-white dark:bg-slate-700 text-indigo-600 dark:text-indigo-300 shadow-sm'
              : 'text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
          }`}
        >
          Daily Wrap-Up
        </button>
      </div>
    );

    if (briefingMode === 'wrapup') {
      if (wrapupLoading) {
        return (
          <div key="briefing" data-testid="widget-briefing" className="mb-6">
            <Card padding="sm" className="p-5">
              <div className="flex items-center justify-between gap-3 mb-3">
                <span className="text-xs font-medium text-indigo-600 dark:text-indigo-400 uppercase tracking-wide">
                  Daily Wrap-Up
                </span>
                {briefingModeTabs}
              </div>
              <div className="flex flex-col gap-2">
                <SkeletonLine width="w-1/3" />
                <SkeletonLine width="w-3/4" />
                <SkeletonLine width="w-2/3" />
              </div>
            </Card>
          </div>
        );
      }

      if (wrapupDismissed || wrapup?.dismissed === true || wrapup?.show === false) {
        return (
          <div
            key="briefing"
            data-testid="widget-briefing"
            className="mb-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-5"
          >
            <div className="flex items-start gap-3">
              <div className="w-8 h-8 rounded-full bg-indigo-500/15 flex items-center justify-center shrink-0 mt-0.5">
                <Icon name="bedtime" className="text-indigo-600 dark:text-indigo-400" size={18} />
              </div>
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                  <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">Daily Wrap-Up</p>
                  {briefingModeTabs}
                </div>
                <p data-testid="daily-wrapup-dismissed" className="text-sm text-slate-600 dark:text-slate-400 leading-relaxed mb-2">
                  Your daily wrap-up was dismissed for today.
                </p>
                <button
                  type="button"
                  onClick={() => handleBriefingModeChange('morning')}
                  className="text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors"
                >
                  View morning briefing
                </button>
              </div>
            </div>
          </div>
        );
      }

      if (!wrapup || wrapup.unavailable || !hasWrapupPayload(wrapup)) {
        return (
          <div
            key="briefing"
            data-testid="widget-briefing"
            className="mb-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-5"
          >
            <div className="flex items-start gap-3">
              <div className="w-8 h-8 rounded-full bg-indigo-500/15 flex items-center justify-center shrink-0 mt-0.5">
                <Icon name="bedtime" className="text-indigo-600 dark:text-indigo-400" size={18} />
              </div>
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                  <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">Daily Wrap-Up</p>
                  {briefingModeTabs}
                </div>
                <p data-testid="daily-wrapup-empty" className="text-sm text-slate-600 dark:text-slate-400 leading-relaxed">
                  Your daily wrap-up is not ready yet. Check back later in the day.
                </p>
              </div>
            </div>
          </div>
        );
      }

      const closedList = Array.isArray(wrapup.closed_today) ? wrapup.closed_today : [];
      const closedTotal = typeof wrapup.closed_today_count === 'number' ? wrapup.closed_today_count : closedList.length;
      const carryOverList = Array.isArray(wrapup.carry_over_tasks) ? wrapup.carry_over_tasks : [];
      const agentRunsList = Array.isArray(wrapup.agent_runs_today) ? wrapup.agent_runs_today : [];
      const agentRunsCount = typeof wrapup.agent_runs_today === 'number'
        ? wrapup.agent_runs_today
        : agentRunsList.length;
      const commitsList = Array.isArray(wrapup.commits_today) ? wrapup.commits_today : [];
      const summaryLine =
        wrapup.summary ||
        wrapup.briefing ||
        `Closed ${closedTotal} ${closedTotal === 1 ? 'task' : 'tasks'} today, with ${carryOverList.length} carrying over.`;

      const tomorrowEvent = wrapup.tomorrow_first_event;
      let tomorrowEventTitle = '';
      let tomorrowEventTime = '';
      if (typeof tomorrowEvent === 'string') {
        tomorrowEventTitle = tomorrowEvent;
      } else if (tomorrowEvent && typeof tomorrowEvent === 'object') {
        tomorrowEventTitle = tomorrowEvent.title || tomorrowEvent.summary || '';
        tomorrowEventTime = tomorrowEvent.time || tomorrowEvent.start_local || tomorrowEvent.start || '';
      }

      const closedExpanded = Boolean(wrapupExpanded.closed);
      const carryOverExpanded = Boolean(wrapupExpanded.carryover);
      const agentsExpanded = Boolean(wrapupExpanded.agents);
      const commitsExpanded = Boolean(wrapupExpanded.commits);

      const visibleClosed = closedExpanded ? closedList : closedList.slice(0, WRAPUP_LIST_CAP);
      const visibleCarryOver = carryOverExpanded ? carryOverList : carryOverList.slice(0, WRAPUP_LIST_CAP);
      const visibleAgents = agentsExpanded ? agentRunsList : agentRunsList.slice(0, WRAPUP_LIST_CAP);
      const visibleCommits = commitsExpanded ? commitsList : commitsList.slice(0, WRAPUP_LIST_CAP);

      const wrapupStatTiles: Array<{
        key: 'closed' | 'carry_over' | 'agents' | 'commits';
        testId: string;
        label: string;
        count: number;
        labelColorClass: string;
      }> = [
        {
          key: 'closed',
          testId: 'wrapup-stat-closed',
          label: 'Closed',
          count: closedTotal,
          labelColorClass: 'text-emerald-700 dark:text-emerald-300',
        },
        {
          key: 'carry_over',
          testId: 'wrapup-stat-carryover',
          label: 'Carry over',
          count: carryOverList.length,
          labelColorClass: 'text-amber-700 dark:text-amber-300',
        },
        {
          key: 'agents',
          testId: 'wrapup-stat-agents',
          label: 'Agents',
          count: agentRunsCount,
          labelColorClass: 'text-indigo-700 dark:text-indigo-300',
        },
        {
          key: 'commits',
          testId: 'wrapup-stat-commits',
          label: 'Commits',
          count: commitsList.length,
          labelColorClass: 'text-cyan-700 dark:text-cyan-300',
        },
      ];

      return (
        <div
          key="briefing"
          data-testid="widget-briefing"
          className="mb-4 sm:mb-6 bg-gradient-to-r from-indigo-500/10 to-purple-500/10 border border-indigo-500/30 rounded-xl p-3.5 sm:p-5"
        >
          <div data-testid="daily-wrapup-panel" className="flex items-start justify-between gap-2 sm:gap-4">
            <div className="flex items-start gap-3 flex-1 min-w-0">
              <div className="hidden sm:flex w-8 h-8 rounded-full bg-indigo-500/20 items-center justify-center shrink-0 mt-0.5">
                <Icon name="bedtime" className="text-indigo-600 dark:text-indigo-400" size={18} />
              </div>
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5 sm:mb-2">
                  <p className="text-xs font-medium text-indigo-600 dark:text-indigo-400 uppercase tracking-wide">
                    Daily Wrap-Up
                  </p>
                  {briefingModeTabs}
                </div>
                <p className="text-xs sm:text-sm text-slate-800 dark:text-slate-200 leading-relaxed mb-2.5 sm:mb-3">
                  {summaryLine}
                </p>

                <div data-testid="wrapup-stats-bar" className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 sm:gap-2">
                  {wrapupStatTiles.map((tile) => {
                    const isExpanded = expandedWrapupSection === tile.key;
                    return (
                      <button
                        key={tile.key}
                        type="button"
                        data-testid={tile.testId}
                        aria-expanded={isExpanded}
                        onClick={() => toggleExpandedWrapupSection(tile.key)}
                        className={`w-full text-left rounded-lg border px-2.5 py-1.5 sm:px-3 sm:py-2 transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/60 ${
                          isExpanded
                            ? 'ring-1 ring-blue-500/40 bg-blue-500/10 dark:bg-blue-500/15 border-blue-500/40'
                            : 'bg-white/60 dark:bg-slate-900/40 border-indigo-500/20 hover:bg-white/90 dark:hover:bg-slate-900/70 hover:border-indigo-500/40'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1">
                          <span
                            className={`text-[10px] sm:text-[11px] font-medium uppercase tracking-wide whitespace-nowrap ${tile.labelColorClass}`}
                          >
                            {tile.label}
                          </span>
                          <Icon
                            name={isExpanded ? 'expand_less' : 'expand_more'}
                            size={14}
                            className={`shrink-0 transition-colors ${
                              isExpanded
                                ? 'text-blue-600 dark:text-blue-400'
                                : 'text-slate-400 dark:text-slate-500'
                            }`}
                          />
                        </div>
                        <p className="text-base sm:text-lg font-semibold text-slate-900 dark:text-white leading-tight mt-0.5">
                          {tile.count}
                        </p>
                      </button>
                    );
                  })}
                </div>

                {expandedWrapupSection === 'closed' && (
                  <div
                    data-testid="wrapup-section-closed"
                    className="mt-3 rounded-lg bg-white/70 dark:bg-slate-900/50 border border-indigo-500/20 p-3"
                  >
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="text-xs font-medium text-emerald-700 dark:text-emerald-300 uppercase tracking-wide">
                        Closed today
                      </span>
                      <span className="text-xs font-semibold text-emerald-700 dark:text-emerald-300 bg-emerald-500/15 px-2 py-0.5 rounded-full">
                        {closedTotal}
                      </span>
                    </div>
                    {closedList.length > 0 ? (
                      <>
                        <ul className="space-y-1.5">
                          {visibleClosed.map((item, idx) => (
                            <li key={typeof item === 'string' ? `${item}-${idx}` : (item.id || idx)} className="flex items-start gap-2 text-xs text-slate-700 dark:text-slate-300">
                              <span className="mt-1.5 w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
                              <span className="min-w-0">{getWrapupItemLabel(item)}</span>
                            </li>
                          ))}
                        </ul>
                        {closedList.length > WRAPUP_LIST_CAP && (
                          <button
                            type="button"
                            onClick={() => toggleWrapupSection('closed')}
                            data-testid="wrapup-expand-closed"
                            className="mt-2 text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
                          >
                            {closedExpanded ? 'Show fewer' : `View all (${closedList.length})`}
                          </button>
                        )}
                      </>
                    ) : (
                      <p className="text-xs text-slate-600 dark:text-slate-400">
                        {closedTotal > 0
                          ? `${closedTotal} ${closedTotal === 1 ? 'task' : 'tasks'} closed today.`
                          : 'No tasks closed today.'}
                      </p>
                    )}
                  </div>
                )}

                {expandedWrapupSection === 'carry_over' && (
                  <div
                    data-testid="wrapup-section-carryover"
                    className="mt-3 rounded-lg bg-white/70 dark:bg-slate-900/50 border border-indigo-500/20 p-3"
                  >
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="text-xs font-medium text-amber-700 dark:text-amber-300 uppercase tracking-wide">
                        Carrying over
                      </span>
                      <span className="text-xs font-semibold text-amber-700 dark:text-amber-300 bg-amber-500/15 px-2 py-0.5 rounded-full">
                        {carryOverList.length}
                      </span>
                    </div>
                    {carryOverList.length > 0 ? (
                      <>
                        <ul className="space-y-1.5">
                          {visibleCarryOver.map((item, idx) => {
                            const priority = typeof item === 'object' ? item.priority : undefined;
                            return (
                              <li key={typeof item === 'string' ? `${item}-${idx}` : (item.id || idx)} className="flex items-start justify-between gap-2 text-xs text-slate-700 dark:text-slate-300">
                                <span className="min-w-0">{getWrapupItemLabel(item)}</span>
                                {priority && (
                                  <span className="shrink-0 text-[10px] font-medium px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300">
                                    {priority}
                                  </span>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                        {carryOverList.length > WRAPUP_LIST_CAP && (
                          <button
                            type="button"
                            onClick={() => toggleWrapupSection('carryover')}
                            data-testid="wrapup-expand-carryover"
                            className="mt-2 text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
                          >
                            {carryOverExpanded ? 'Show fewer' : `View all (${carryOverList.length})`}
                          </button>
                        )}
                      </>
                    ) : (
                      <p className="text-xs text-slate-600 dark:text-slate-400">
                        No tasks carrying over.
                      </p>
                    )}
                  </div>
                )}

                {expandedWrapupSection === 'agents' && (
                  <div
                    data-testid="wrapup-section-agents"
                    className="mt-3 rounded-lg bg-white/70 dark:bg-slate-900/50 border border-indigo-500/20 p-3"
                  >
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="text-xs font-medium text-indigo-700 dark:text-indigo-300 uppercase tracking-wide">
                        Agents completed today
                      </span>
                      <span className="text-xs font-semibold text-indigo-700 dark:text-indigo-300 bg-indigo-500/15 px-2 py-0.5 rounded-full">
                        {agentRunsCount}
                      </span>
                    </div>
                    {agentRunsList.length > 0 ? (
                      <>
                        <ul className="space-y-1.5">
                          {visibleAgents.map((item, idx) => (
                            <li key={typeof item === 'string' ? `${item}-${idx}` : (item.id || idx)} className="flex items-start gap-2 text-xs text-slate-700 dark:text-slate-300">
                              <span className="mt-1.5 w-1.5 h-1.5 rounded-full bg-indigo-500 shrink-0" />
                              <span className="min-w-0">{getWrapupItemLabel(item)}</span>
                            </li>
                          ))}
                        </ul>
                        {agentRunsList.length > WRAPUP_LIST_CAP && (
                          <button
                            type="button"
                            onClick={() => toggleWrapupSection('agents')}
                            data-testid="wrapup-expand-agents"
                            className="mt-2 text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
                          >
                            {agentsExpanded ? 'Show fewer' : `View all (${agentRunsList.length})`}
                          </button>
                        )}
                      </>
                    ) : (
                      <p className="text-xs text-slate-600 dark:text-slate-400">
                        {agentRunsCount > 0
                          ? `${agentRunsCount} agent ${agentRunsCount === 1 ? 'run' : 'runs'} completed today.`
                          : 'No agent runs today.'}
                      </p>
                    )}
                  </div>
                )}

                {expandedWrapupSection === 'commits' && (
                  <div
                    data-testid="wrapup-section-commits"
                    className="mt-3 rounded-lg bg-white/70 dark:bg-slate-900/50 border border-indigo-500/20 p-3"
                  >
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <span className="text-xs font-medium text-cyan-700 dark:text-cyan-300 uppercase tracking-wide">
                        Commits today
                      </span>
                      <span className="text-xs font-semibold text-cyan-700 dark:text-cyan-300 bg-cyan-500/15 px-2 py-0.5 rounded-full">
                        {commitsList.length}
                      </span>
                    </div>
                    {commitsList.length > 0 ? (
                      <>
                        <ul className="space-y-1.5">
                          {visibleCommits.map((commit, idx) => (
                            <li key={`${commit.sha}-${idx}`} className="flex items-start gap-2 text-xs text-slate-700 dark:text-slate-300">
                              <span className="shrink-0 font-mono text-[10px] px-1.5 py-0.5 rounded bg-cyan-500/15 text-cyan-700 dark:text-cyan-300">
                                {commit.sha.slice(0, 7)}
                              </span>
                              <span className="min-w-0 line-clamp-1 sm:line-clamp-none">{commit.message}</span>
                            </li>
                          ))}
                        </ul>
                        {commitsList.length > WRAPUP_LIST_CAP && (
                          <button
                            type="button"
                            onClick={() => toggleWrapupSection('commits')}
                            data-testid="wrapup-expand-commits"
                            className="mt-2 text-xs font-medium text-indigo-600 dark:text-indigo-400 hover:underline"
                          >
                            {commitsExpanded ? 'Show fewer' : `View all (${commitsList.length})`}
                          </button>
                        )}
                      </>
                    ) : (
                      <p className="text-xs text-slate-600 dark:text-slate-400">
                        No commits today.
                      </p>
                    )}
                  </div>
                )}

                {tomorrowEventTitle && (
                  <div className="mt-3 flex items-center gap-2 rounded-lg bg-white/60 dark:bg-slate-900/40 border border-indigo-500/20 px-3 py-2 text-xs text-slate-700 dark:text-slate-300">
                    <Icon name="event" size={15} className="text-indigo-600 dark:text-indigo-400 shrink-0" />
                    <span className="font-medium text-slate-800 dark:text-slate-200">Tomorrow's first event:</span>
                    <span className="truncate">{tomorrowEventTitle}</span>
                    {tomorrowEventTime && (
                      <span className="ml-auto shrink-0 font-medium text-indigo-700 dark:text-indigo-300">
                        {tomorrowEventTime}
                      </span>
                    )}
                  </div>
                )}
              </div>
            </div>
            <button
              type="button"
              onClick={handleDismissWrapup}
              data-testid="wrapup-dismiss-button"
              className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors shrink-0 mt-0.5"
              aria-label="Dismiss daily wrap-up"
            >
              <span>Dismiss</span>
              <Icon name="close" size={16} />
            </button>
          </div>
        </div>
      );
    }

    if (briefingLoading) {
      return (
        <div key="briefing" data-testid="widget-briefing" className="mb-6">
          <Card padding="sm" className="p-5">
            <div className="flex flex-col gap-2">
              <SkeletonLine width="w-1/4" />
              <SkeletonLine width="w-3/4" />
              <SkeletonLine width="w-2/3" />
            </div>
          </Card>
        </div>
      );
    }
    if (briefing?.show && briefing.briefing) {
      return (
        <div
          key="briefing"
          data-testid="widget-briefing"
          className="mb-6 bg-white/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-xl p-5"
        >
          <div className="flex items-start justify-between gap-4">
            <div className="flex items-start gap-3 flex-1 min-w-0">
              <div className="w-8 h-8 rounded-full bg-slate-100 dark:bg-slate-800 flex items-center justify-center shrink-0 mt-0.5">
                <Icon name="wb_sunny" className="text-slate-600 dark:text-slate-300" size={18} />
              </div>
              <div className="flex-1 min-w-0">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                  <div className="flex items-center gap-2">
                    <p className="text-xs font-medium text-slate-500 dark:text-slate-400 uppercase tracking-wide">Briefing</p>
                    {briefingRefreshing && (
                      <span
                        data-testid="briefing-refreshing"
                        className="text-[10px] font-medium text-slate-500 dark:text-slate-400 uppercase tracking-wide"
                      >
                        Refreshing...
                      </span>
                    )}
                  </div>
                  {briefingModeTabs}
                </div>
                <div className="text-sm text-slate-800 dark:text-slate-200 leading-relaxed space-y-3">
                  {briefing.briefing.split(/\n\n+/).map((para, i) => {
                    // UAT item 1: the calendar block lists one bullet per event
                    // and can run off the card on a busy day. Show the first 5
                    // and a "View all N events" toggle for the rest.
                    if (para.includes('on the calendar today:')) {
                      const lines = para.split('\n');
                      const introLine = lines[0];
                      const bullets = lines.slice(1).filter((l) => l.trim().startsWith('-'));
                      const CAP = 5;
                      const shown = briefingEventsExpanded ? bullets : bullets.slice(0, CAP);
                      return (
                        <div key={i}>
                          {renderMarkdown(introLine)}
                          <div className="mt-1 space-y-1" data-testid="briefing-events-list">
                            {shown.map((b, bi) => (
                              <div key={bi} className="flex items-start gap-2">
                                <span className="mt-1.5 w-1 h-1 rounded-full bg-blue-400 shrink-0" />
                                <span className="min-w-0">{b.replace(/^[-\s]+/, '')}</span>
                              </div>
                            ))}
                          </div>
                          {bullets.length > CAP && (
                            <button
                              type="button"
                              onClick={() => setBriefingEventsExpanded((v) => !v)}
                              data-testid="briefing-events-toggle"
                              className="mt-1.5 text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline"
                            >
                              {briefingEventsExpanded ? 'Show fewer' : `View all ${bullets.length} events`}
                            </button>
                          )}
                        </div>
                      );
                    }
                    return <div key={i}>{renderMarkdown(para)}</div>;
                  })}
                </div>
                {briefing.reminders_today && briefing.reminders_today.length > 0 && (
                  <div
                    data-testid="briefing-reminders-today"
                    className="mt-4 rounded-lg bg-white/60 dark:bg-slate-900/40 border border-blue-500/20 p-3"
                  >
                    <div className="flex items-center gap-1.5 text-xs font-medium text-blue-700 dark:text-blue-300 uppercase tracking-wide mb-2">
                      <Icon name="alarm" size={14} />
                      <span>Today's reminders</span>
                    </div>
                    <ul className="space-y-1.5">
                      {briefing.reminders_today.map((rem, ri) => {
                        const timeLabel = formatReminderTime(rem);
                        return (
                          <li
                            key={rem.id || `${rem.text}-${ri}`}
                            className="flex items-center justify-between gap-3 text-sm text-slate-800 dark:text-slate-200"
                          >
                            <span className="min-w-0">{rem.text}</span>
                            {timeLabel && (
                              <span className="shrink-0 text-xs font-medium text-blue-700 dark:text-blue-300 bg-blue-500/15 px-2 py-0.5 rounded-full">
                                {timeLabel}
                              </span>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}
                {briefing.action_items && briefing.action_items.length > 0 && (
                  <div className="mt-4 flex flex-wrap gap-2" data-testid="briefing-action-items">
                    {briefing.action_items.map((item, i) => {
                      const iconMap: Record<string, string> = {
                        reply_email: 'reply',
                        close_task: 'task_alt',
                        prep_meeting: 'event_note',
                        review_agent: 'smart_toy',
                      };
                      const colorMap: Record<string, string> = {
                        reply_email: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700',
                        close_task: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/25',
                        prep_meeting: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700',
                        review_agent: 'bg-cyan-500/15 text-cyan-700 dark:text-cyan-300 hover:bg-cyan-500/25',
                      };
                      return (
                        <button
                          key={i}
                          onClick={() => {
                            const url = item.action_url;
                            if (url.startsWith('http://') || url.startsWith('https://')) {
                              window.open(url, '_blank', 'noopener,noreferrer');
                            } else if (url.startsWith('/api/')) {
                              // API action: navigate to the task/resource view
                              navigate(url.replace('/api/tasks/', '/tasks?focus='));
                            } else {
                              navigate(url);
                            }
                          }}
                          title={item.context}
                          className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${colorMap[item.type] || 'bg-slate-500/20 text-slate-700 dark:text-slate-300 hover:bg-slate-500/30'}`}
                        >
                          <Icon name={iconMap[item.type] || 'bolt'} size={14} />
                          {item.label}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
            <button
              onClick={handleDismissBriefing}
              className="text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 transition-colors shrink-0 mt-0.5"
              aria-label="Dismiss briefing"
            >
              <Icon name="close" size={18} />
            </button>
          </div>
        </div>
      );
    }
    // Empty state. Without this branch, toggling the Briefing card on
    // in the customize modal does nothing visible whenever there is no
    // briefing yet.
    // The card must always render when its toggle is on, even if there
    // is nothing to put in it. Same pattern as renderFocusFirst,
    // renderNextMeeting, renderDaySummary.
    //
    // Copy rule: only say "dismissed" when the user actually dismissed
    // it today. If the fetch failed (network, backend down, stuck
    // proxy) we mark it unavailable instead. Saying "dismissed" after
    // a failed fetch looks like the user clicked X when they had not.
    // See needle 281.
    const briefingUnavailable = briefing?.unavailable === true;
    const emptyCopy = briefingUnavailable
      ? "Briefing is temporarily unavailable. Check your connection and try again."
      : "Your briefing was dismissed for today.";
    const emptyAction = briefingUnavailable ? "Retry" : "Show briefing";
    return (
      <div
        key="briefing"
        data-testid="widget-briefing"
        className="mb-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-5"
      >
        <div className="flex items-start gap-3">
          <div className="w-8 h-8 rounded-full bg-slate-100 dark:bg-slate-800 flex items-center justify-center shrink-0 mt-0.5">
            <Icon name="wb_sunny" className="text-slate-600 dark:text-slate-300" size={18} />
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
              <p className="text-xs font-medium text-slate-500 dark:text-slate-400 uppercase tracking-wide">Briefing</p>
              {briefingModeTabs}
            </div>
            <p className="text-sm text-slate-600 dark:text-slate-400 leading-relaxed mb-2">
              {emptyCopy}
            </p>
            <button
              onClick={handleShowBriefing}
              className="text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors"
            >
              {emptyAction}
            </button>
          </div>
        </div>
      </div>
    );
  };

  const renderFocusFirst = () => {
    if (!compounds?.top) {
      return null;
    }
    return (
      <div
        key="focus_first"
        data-testid="widget-focus-first"
        onClick={() => navigate(`/tasks?focus=${encodeURIComponent(compounds.top!.id)}`)}
        className="mb-6 bg-white/80 dark:bg-slate-900/60 border border-amber-500/30 p-4 sm:p-6 rounded-xl hover:border-amber-500/50 transition-colors cursor-pointer"
      >
        <div className="flex items-center gap-3 mb-2">
          <div className="w-10 h-10 rounded-full bg-amber-500/15 flex items-center justify-center">
            <Icon name="priority_high" className="text-amber-600 dark:text-amber-400" size={22} />
          </div>
          <div className="flex items-center gap-3">
            <div>
              <p className="text-xs font-medium text-amber-700 dark:text-amber-400 uppercase tracking-wide">Focus on this first</p>
              <h3 className="text-lg font-semibold text-slate-900 dark:text-white">{compounds.top.title}</h3>
            </div>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 bg-amber-500/15 text-amber-700 dark:text-amber-300 text-xs font-medium rounded-full whitespace-nowrap">
              <Icon name="lock_open" size={12} />
              Unblocks {compounds.top.blocks_count}
            </span>
          </div>
        </div>
        <p className="text-sm text-slate-600 dark:text-slate-400 ml-[52px]">
          Finishing this unblocks {compounds.top.blocks_count} other{' '}
          {compounds.top.blocks_count === 1 ? 'task' : 'tasks'}.
          Getting it done first lets everything else move forward.
        </p>
        {compounds.all.length > 1 && (
          <div className="mt-3 ml-[52px] space-y-1.5">
            {compounds.all.slice(1, 4).map((task) => (
              <div
                key={task.id}
                onClick={(e) => {
                  e.stopPropagation();
                  navigate(`/tasks?focus=${encodeURIComponent(task.id)}`);
                }}
                className="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 cursor-pointer transition-colors"
              >
                <span className="truncate">{task.title}</span>
                <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 text-[10px] font-medium rounded-full whitespace-nowrap shrink-0">
                  <Icon name="lock_open" size={10} />
                  {task.blocks_count}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  };

  const renderTodaysFocus = () => (
    <div key="todays_focus" data-testid="widget-todays-focus">
    <Card hover padding="sm" className="sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4 pr-24">
        <div className="flex items-center gap-2">
          <Icon name="target" className="text-slate-600 dark:text-slate-300" size={20} />
          <h2 className="text-lg font-semibold">Today's Focus</h2>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <span className="text-amber-600 dark:text-amber-400">{openCount} open</span>
          <span className="text-emerald-600 dark:text-emerald-400">{closedCount} done</span>
        </div>
      </div>
      <div className="space-y-3">
        {loading && focusTasks.length === 0 ? (
          <p className="text-sm text-slate-500">Loading...</p>
        ) : focusTasks.length === 0 ? (
          <p className="text-sm text-slate-500">No focus tasks right now.</p>
        ) : (
          focusTasks.map((task) => (
            <div
              key={task.id || task.title}
              role="button"
              tabIndex={0}
              onClick={() => openFocusTask(task.id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  openFocusTask(task.id);
                }
              }}
              aria-label={`Open task ${task.title}`}
              className="flex items-center gap-4 p-3 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800/50 transition-colors cursor-pointer focus:outline-none focus:ring-2 focus:ring-blue-500/50"
            >
              <div className={`w-10 h-10 rounded-full flex items-center justify-center ${task.color}`}>
                <Icon name={task.icon} size={20} />
              </div>
              <div className="flex-1 min-w-0">
                <ClampedDescription
                  text={task.title}
                  lines={2}
                  textClassName="font-medium"
                  testId="focus-task-expand"
                />
                <p className="text-sm text-slate-600 dark:text-slate-400">{task.subtitle}</p>
              </div>
              <Icon name="open_in_new" className="text-slate-500" size={18} />
            </div>
          ))
        )}
      </div>
    </Card>
    </div>
  );

  const renderQuickLaunch = () => (
    <div key="quick_launch" data-testid="widget-quick-launch">
    <Card hover padding="sm" className="sm:p-6">
      <h2 className="text-lg font-semibold mb-4 pr-8">Quick Launch</h2>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 sm:gap-3">
        {quickLaunch.map((item) => (
          <button
            key={item.label}
            onClick={quickLaunchActions[item.label]}
            className={`flex flex-col items-center p-3 sm:p-4 min-h-[44px] bg-white dark:bg-slate-900 rounded-lg border border-slate-200 dark:border-slate-800 ${item.hoverBorder} transition-colors`}
          >
            <Icon name={item.icon} className={item.color} size={24} />
            <span className="text-sm text-slate-700 dark:text-slate-300 mt-2">{item.label}</span>
          </button>
        ))}
      </div>
    </Card>
    </div>
  );

  const renderNextMeeting = () => {
    const events = calendarEvents ?? [];
    const handleRangeClick = (range: CalendarRange) => (e: MouseEvent) => {
      // Stop propagation so clicking the selector does not also
      // navigate the user to the Calendar page (the wrapping Card
      // has an onClick that routes there).
      e.stopPropagation();
      if (range === calendarRange) return;
      setCalendarRange(range);
      if (!isDemoMode()) {
        try {
          localStorage.setItem(CALENDAR_RANGE_KEY, range);
        } catch {
          // localStorage write failures are non-fatal. The selection
          // will still apply for this session.
        }
      }
    };
    const rangeSelector = (
      <div
        role="group"
        aria-label="Calendar range"
        className="inline-flex rounded-lg bg-slate-50/60 dark:bg-slate-800/60 p-0.5 text-xs"
        data-testid="calendar-range-selector"
        onClick={(e) => e.stopPropagation()}
      >
        {(['agenda', 'day', 'week'] as CalendarRange[]).map((range) => {
          const active = range === calendarRange;
          return (
            <button
              key={range}
              type="button"
              onClick={handleRangeClick(range)}
              aria-pressed={active}
              data-testid={`calendar-range-${range}`}
              className={`px-2.5 py-1 rounded-md transition-colors ${active ? 'bg-blue-100 text-blue-700 dark:bg-blue-500/30 dark:text-blue-200 font-medium' : 'text-slate-600 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'}`}
            >
              {CALENDAR_RANGE_LABEL[range]}
            </button>
          );
        })}
      </div>
    );

    const header = (
      <div className="flex flex-wrap items-center justify-between gap-2 mb-3 pr-24">
        <div className="flex items-center gap-2">
          <Icon name="calendar_month" className="text-blue-600 dark:text-blue-400" size={20} />
          <h2 className="text-lg font-semibold">Upcoming events</h2>
        </div>
        {rangeSelector}
      </div>
    );

    return (
      <div key="next_meeting" data-testid="widget-next-meeting">
        <Card
          hover
          padding="sm"
          className="sm:p-6"
          onClick={() => window.open('https://calendar.google.com', '_blank', 'noopener,noreferrer')}
        >
          {header}
          <CalendarGridWidget
            events={events}
            range={calendarRange}
            loading={calendarEvents === undefined}
          />
        </Card>
      </div>
    );
  };

  const renderRecentSpecs = () => (
    <div key="recent_specs" data-testid="widget-recent-specs">
      <RecentSpecsWidget />
    </div>
  );

  const renderJira = () => (
    <div key="jira" data-testid="widget-jira">
      <JiraWidget />
    </div>
  );

  const renderConfluence = () => (
    <div key="confluence" data-testid="widget-confluence">
      <ConfluenceWidget />
    </div>
  );

  const renderCompetitiveIntel = () => (
    <div key="competitive_intel" data-testid="widget-competitive-intel-wrapper">
      <CompetitiveIntelWidget />
    </div>
  );

  const renderDependencyMapWidget = () => (
    <div key="dependency_map_widget" data-testid="widget-dependency-map-widget">
      <DependencyMapWidget />
    </div>
  );


  // Map of widget id to render function. Only widgets present in
  // dashboardWidgets render, and they render in that order. Widgets above
  // the grid (briefing and focus first) are full width banners,
  // the rest go inside the two column grid.
  const widgetRenderers: Record<string, () => ReactNode> = {
    briefing: renderBriefing,
    focus_first: renderFocusFirst,
    todays_focus: renderTodaysFocus,
    quick_launch: renderQuickLaunch,
    next_meeting: renderNextMeeting,
    recent_specs: renderRecentSpecs,
    jira: renderJira,
    confluence: renderConfluence,
    competitive_intel: renderCompetitiveIntel,
    dependency_map_widget: renderDependencyMapWidget,
    // Saved-view preset cards all render through the one QueryWidget.
    ...Object.fromEntries(
      QUERY_PRESETS.map((p) => [p.id, () => <QueryWidget key={p.id} preset={p} />]),
    ),
  };

  const [widgetMenuOpen, setWidgetMenuOpen] = useState<string | null>(null);

  const removeWidget = (id: string) => {
    const next = dashboardWidgets.filter((w) => w !== id);
    setDashboardWidgets(next);
    setWidgetMenuOpen(null);
  };

  const bannerIds = new Set(['briefing', 'focus_first']);
  // In focus mode, only show the first 3 widgets total (banners + grid cards)
  const focusLimit = dashboardLayout === 'focus' ? 3 : Infinity;
  let focusCount = 0;
  const visibleBanners = dashboardWidgets.filter((id) => {
    if (!bannerIds.has(id)) return false;
    if (focusCount >= focusLimit) return false;
    focusCount++;
    return true;
  });
  const visibleGridCards = dashboardWidgets.filter((id) => {
    if (bannerIds.has(id) || !widgetRenderers[id]) return false;
    if (!enterpriseEnabled && ENTERPRISE_DASHBOARD_WIDGETS.has(id)) return false;
    if (focusCount >= focusLimit) return false;
    focusCount++;
    return true;
  });

  // →2921: effective width for a grid widget. The user's saved choice
  // wins; otherwise the default matches the pre-existing layout (calendar
  // and adventure span both columns, everything else takes one).
  const widgetSize = (id: string): DashboardWidgetSize =>
    dashboardWidgetSizes[id] ?? widgetDefaultSize(id);

  const toggleWidgetSize = (id: string) => {
    const next: Record<string, DashboardWidgetSize> = {
      ...dashboardWidgetSizes,
      [id]: widgetSize(id) === 'full' ? 'half' : 'full',
    };
    setDashboardWidgetSizes(next);
  };

  // →2921: move a visible grid widget one slot earlier (-1) or later (+1)
  // by swapping it with its visible neighbor inside the SAME saved list
  // the customize modal edits, so the modal order and the dashboard order
  // stay one list. Banners and hidden ids keep their positions.
  const moveWidget = (id: string, direction: -1 | 1) => {
    const gridIdx = visibleGridCards.indexOf(id);
    const targetIdx = gridIdx + direction;
    if (gridIdx === -1 || targetIdx < 0 || targetIdx >= visibleGridCards.length) return;
    const neighborId = visibleGridCards[targetIdx];
    const next = [...dashboardWidgets];
    const a = next.indexOf(id);
    const b = next.indexOf(neighborId);
    next[a] = neighborId;
    next[b] = id;
    setDashboardWidgets(next);
  };

  return (
    <PageShell title="Dashboard"
      data-live-agents={String(liveAgentsCount)}
      data-live-tasks={String(liveTasksCount)}
    >
        {/* Greeting + Customize button */}
        <div className="mb-6 sm:mb-8 flex items-start justify-between gap-4">
          <div data-tour="dashboard">
            <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900 dark:text-slate-100 mb-1">
              {greetingHeading}
            </h1>
            {greetingSubtitle && (
              <p data-testid="dashboard-greeting-subtitle" className="text-sm text-slate-600 dark:text-slate-400">
                {greetingSubtitle}
              </p>
            )}
          </div>
          <button
            onClick={() => setCustomizeOpen(true)}
            aria-label="Customize dashboard"
            className="flex items-center gap-1.5 px-3 py-1.5 bg-white/60 dark:bg-slate-900/60 hover:bg-slate-100 dark:hover:bg-slate-800 border border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 rounded-lg text-sm text-slate-700 dark:text-slate-300 transition-colors shrink-0"
          >
            <Icon name="dashboard_customize" size={16} />
            Customize
          </button>
        </div>

        {/* Mobile-first live agents banner right at the top whenever agents are active */}
        {liveAgentsCount > 0 && (
          <button
            type="button"
            onClick={() => navigate('/agents')}
            data-testid="mobile-active-agents-banner"
            className="sm:hidden w-full mb-4 flex items-center justify-between gap-3 rounded-xl border border-cyan-500/30 bg-cyan-500/10 px-3.5 py-2.5 text-left transition-colors hover:bg-cyan-500/15"
          >
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="h-2.5 w-2.5 rounded-full bg-cyan-500 animate-pulse shrink-0" />
              <div className="min-w-0">
                <p className="text-xs font-semibold text-cyan-800 dark:text-cyan-300">
                  {liveAgentsCount} {liveAgentsCount === 1 ? 'agent running' : 'agents running'}
                </p>
                <p className="text-[11px] text-slate-600 dark:text-slate-400 truncate">
                  Tap to watch progress or respond
                </p>
              </div>
            </div>
            <Icon name="chevron_right" size={18} className="text-cyan-600 dark:text-cyan-400 shrink-0" />
          </button>
        )}

        {visibleBanners.map((id) => widgetRenderers[id]?.())}

        {/* Compact "Pick up where you left off" card for the most recent conversation */}
        {recentChat && (
          <div
            data-testid="pickup-last-chat-card"
            className="mb-6 flex items-center justify-between gap-3 rounded-xl bg-white/80 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 px-4 py-3 transition-colors"
          >
            <div className="flex items-center gap-3 min-w-0 flex-1">
              <div className="w-8 h-8 rounded-lg bg-slate-100 dark:bg-slate-800 flex items-center justify-center shrink-0">
                <Icon
                  name="chat"
                  size={16}
                  className={
                    recentChat.state === 'working'
                      ? 'text-cyan-600 dark:text-cyan-400'
                      : 'text-slate-600 dark:text-slate-300'
                  }
                />
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
                  Pick up where you left off
                </p>
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 min-w-0">
                  <p className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                    {recentChat.title?.trim() ? formatDisplayTitle(recentChat.title) : 'Recent conversation'}
                  </p>
                  <p
                    data-testid="pickup-last-chat-meta"
                    className="text-xs text-slate-500 dark:text-slate-400 truncate inline-flex items-center gap-1.5"
                  >
                    {recentChat.state === 'working' && (
                      <span className="inline-block w-1.5 h-1.5 rounded-full bg-cyan-500 shrink-0" />
                    )}
                    <span>
                      {[
                        recentChat.providerLabel,
                        recentChat.state === 'working'
                          ? 'Working now'
                          : typeof recentChat.ageSeconds === 'number'
                            ? quietLabel(recentChat.ageSeconds)
                            : '',
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </span>
                  </p>
                </div>
              </div>
            </div>
            <button
              type="button"
              data-testid="pickup-last-chat-btn"
              onClick={() => {
                if (recentChat.kind === 'tab') {
                  navigate('/chat?tab=' + encodeURIComponent(recentChat.id));
                } else {
                  const liveKey = recentChat.source
                    ? `${recentChat.source}:${recentChat.id}`
                    : recentChat.id;
                  navigate('/chat?live=' + encodeURIComponent(liveKey));
                }
              }}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 text-white hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white transition-colors shrink-0"
            >
              Continue →
            </button>
          </div>
        )}

        {dashboardWidgets.includes('mission_control') && <MissionControlFleetStrip />}

        {/* Widget Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-6">
          {visibleGridCards.map((id) => (
            // UAT item 2: the column span must live on the grid's direct
            // child (THIS wrapper). A span on the widget's inner div never
            // applies and the card renders at half width. →2921: the span now
            // follows the per-widget width saved in the store; the defaults
            // reproduce the old hardcoded next_meeting/adventure rule exactly.
            <div
              key={`wrap-${id}`}
              data-testid={`widget-grid-item-${id}`}
              className={`relative group/widget [&>*:first-child]:h-full [&>*:first-child>*:first-child]:h-full ${widgetSize(id) === 'full' ? 'lg:col-span-2' : ''} ${id === 'quick_launch' ? 'hidden lg:block' : ''}`}
            >
              {widgetRenderers[id]?.()}
              <div className="absolute top-3 right-3 flex items-center gap-0.5 rounded-lg bg-white/80 dark:bg-slate-900/80 opacity-0 group-hover/widget:opacity-100 focus-within:opacity-100 transition-opacity">
                <button
                  onKeyDown={(e) => {
                    if (e.key === 'ArrowUp') {
                      e.preventDefault();
                      moveWidget(id, -1);
                    } else if (e.key === 'ArrowDown') {
                      e.preventDefault();
                      moveWidget(id, 1);
                    }
                  }}
                  className="p-1 rounded-md text-slate-600 dark:text-slate-400 hover:text-slate-600 dark:hover:text-white transition-colors cursor-grab"
                  aria-label={`Move ${DASHBOARD_WIDGET_LABELS[id] ?? id}. Press the up or down arrow keys to move this widget one slot.`}
                  title="Press the up or down arrow keys to move this widget"
                  data-testid={`widget-move-handle-${id}`}
                >
                  <Icon name="drag_indicator" size={16} />
                </button>
                <button
                  onClick={() => toggleWidgetSize(id)}
                  className="p-1 rounded-md text-slate-600 dark:text-slate-400 hover:text-slate-600 dark:hover:text-white transition-colors"
                  aria-label={
                    widgetSize(id) === 'half'
                      ? 'make this widget full width'
                      : 'make this widget half width'
                  }
                  title={widgetSize(id) === 'half' ? 'Make full width' : 'Make half width'}
                  data-testid={`widget-size-toggle-${id}`}
                >
                  <Icon name={widgetSize(id) === 'half' ? 'expand_content' : 'collapse_content'} size={16} />
                </button>
                <div className="relative">
                <button
                  onClick={() => setWidgetMenuOpen(widgetMenuOpen === id ? null : id)}
                  className="p-1 rounded-md text-slate-600 dark:text-slate-400 hover:text-slate-600 dark:hover:text-white transition-colors"
                  aria-label={`Widget options for ${id}`}
                  data-testid={`widget-menu-trigger-${id}`}
                >
                  <Icon name="more_vert" size={16} />
                </button>
                {widgetMenuOpen === id && (
                  <div className="absolute right-0 mt-1 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-lg py-1 z-10 min-w-[140px]">
                    <button
                      onClick={() => removeWidget(id)}
                      className="w-full text-left px-3 py-1.5 text-sm text-red-500 dark:text-red-400 hover:bg-slate-100 dark:hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors flex items-center gap-2"
                    >
                      <Icon name="visibility_off" size={14} />
                      Hide widget
                    </button>
                  </div>
                )}
                </div>
              </div>
            </div>
          ))}
        </div>

        {/* Smart suggestions render below Today's Focus so actionable tasks come first */}
        <SmartNudgesCard />

      {/* Floating Action Button: Open Chat (hidden while chat drawer is already open) */}
      {!chatOpen && (
        <button
          type="button"
          aria-label="Open chat"
          onClick={() => useAppStore.getState().toggleChat()}
          className="hidden lg:flex fixed bottom-4 right-4 sm:bottom-8 sm:right-8 w-14 h-14 bg-blue-500 hover:bg-blue-600 rounded-2xl items-center justify-center shadow-lg shadow-blue-500/25 transition-colors"
        >
          <Icon name="chat" className="text-white" size={28} />
        </button>
      )}

      <QuickAddTaskModal
        open={quickAddTaskOpen}
        onClose={() => setQuickAddTaskOpen(false)}
        onSuccess={fetchData}
      />
      <QuickSpawnAgentModal
        open={quickSpawnOpen}
        onClose={() => setQuickSpawnOpen(false)}
      />
      <DashboardCustomizeModal
        open={customizeOpen}
        onClose={() => setCustomizeOpen(false)}
        widgets={dashboardWidgets}
        sizes={dashboardWidgetSizes}
        onSave={(next, nextSizes) => {
          setDashboardWidgets(next);
          setDashboardWidgetSizes(nextSizes);
        }}
      />
    </PageShell>
  );
}
