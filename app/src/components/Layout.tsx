import { Fragment, useState, useEffect, useLayoutEffect, useCallback, useRef, lazy, Suspense } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { UniversalSearch } from './UniversalSearch'
import GuidedTour from './GuidedTour'
import NotificationToasts from './NotificationToast'
import MemoryToast from './MemoryToast'
import ReleaseNotesWatcher from './ReleaseNotesWatcher'
import { useUserActivity } from '../hooks/useUserActivity'
import { useAdhdMode } from '../hooks/useAdhdMode'
import { useAppStore } from '../stores/app'
import AdhdCheckin from './AdhdCheckin'
import { Footer } from './Footer'
import { MobileBottomNav } from './MobileBottomNav'
import { PendingApprovalsBanner } from './PendingApprovalsBanner'
import { MacAvailabilityBanner, type MacAvailabilityStatus } from './MacAvailabilityBanner'
import {
  apiFetch,
  clearRemoteCsrfToken,
  isRemoteSessionActive,
  REMOTE_REVOKED_EVENT,
  type RemoteSessionState,
} from '../lib/remoteCsrf'
import { clearRemoteSessionData } from '../lib/remoteSessionCleanup'
import { useDemoMode } from '../lib/demoMode'
import { usePrivacyEpoch } from '../hooks/usePrivacyEpoch'
import { useMobileKeyboardOpen } from '../hooks/useMobileKeyboardOpen'

const ChatPanel = lazy(() =>
  import('./ChatPanel').then((m) => ({ default: m.ChatPanel }))
)

// Sidebar page order for Cmd+1 through Cmd+8
const NAV_ROUTES = [
  '/',         // Cmd+1: Home
  '/chat',     // Cmd+2: Chat
  '/specs',    // Cmd+3: Specs
  '/tasks',    // Cmd+4: Tasks
  '/agents',   // Cmd+5: Agents
  '/activity', // Cmd+6: Activity
  '/costs',    // Cmd+7: Usage
  '/settings', // Cmd+8: Settings
]

const ACCENT_CSS_MAP: Record<string, string> = {
  blue: '#3b82f6',
  pink: '#ec4899',
  purple: '#8b5cf6',
  cyan: '#06b6d4',
  orange: '#f97316',
}

// lg breakpoint in Tailwind is 1024px
const LG_BREAKPOINT = 1024

export function Layout() {
  const chatOpen = useAppStore((s) => s.chatOpen)
  const chatWidth = useAppStore((s) => s.chatWidth)
  const chatStepsWideOverride = useAppStore((s) => s.chatStepsWideOverride)
  const isResizing = useAppStore((s) => s.isResizing)
  const sidebarWidth = useAppStore((s) => s.sidebarWidth)
  const isSidebarResizing = useAppStore((s) => s.isSidebarResizing)
  const darkMode = useAppStore((s) => s.darkMode)
  const accentColor = useAppStore((s) => s.accentColor)
  const teamAccentColor = useAppStore((s) => s.teamAccentColor)
  const instanceMode = useAppStore((s) => s.instanceMode)
  const compactMode = useAppStore((s) => s.compactMode)
  const fontSize = useAppStore((s) => s.fontSize)
  const sidebarPosition = useAppStore((s) => s.sidebarPosition)
  const cardStyle = useAppStore((s) => s.cardStyle)
  const commandPaletteOpen = useAppStore((s) => s.commandPaletteOpen)
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen)
  const toggleCommandPalette = useAppStore((s) => s.toggleCommandPalette)
  const toggleChat = useAppStore((s) => s.toggleChat)
  const setChatOpen = useAppStore((s) => s.setChatOpen)
  const showTour = useAppStore((s) => s.showTour)
  const setShowTour = useAppStore((s) => s.setShowTour)
  const demoMode = useDemoMode()
  const epoch = usePrivacyEpoch()
  const navigate = useNavigate()
  const location = useLocation()
  const isChatRoute = location.pathname === '/chat'
  const effectiveChatWidth = chatStepsWideOverride ?? chatWidth

  useUserActivity()
  const { config: adhdConfig, checkIn } = useAdhdMode()

  // Lazy-mount ChatPanel on first open (or when visiting /chat) so initial
  // closed/mobile boot stays lightweight while preserving tabs and the
  // WebSocket across subsequent close/open and route toggles.
  const [chatEverOpened, setChatEverOpened] = useState(() => chatOpen || isChatRoute)
  useEffect(() => {
    if (chatOpen || isChatRoute) setChatEverOpened(true)
  }, [chatOpen, isChatRoute])

  // Track whether the viewport is at desktop width so we can decide
  // whether the chat panel should push main content or overlay it.
  const [isDesktop, setIsDesktop] = useState(() =>
    typeof window !== 'undefined' ? window.innerWidth >= LG_BREAKPOINT : true
  )
  useEffect(() => {
    const mql = window.matchMedia(`(min-width: ${LG_BREAKPOINT}px)`)
    const handler = (e: MediaQueryListEvent) => setIsDesktop(e.matches)
    mql.addEventListener('change', handler)
    return () => mql.removeEventListener('change', handler)
  }, [])

  // On a phone the chat covers the whole screen. The page behind it used to
  // stay scrollable, and iOS could slide everything up and show that page
  // under the bottom nav. While covered it takes no room and cannot scroll.
  const chatCoversPage = !isDesktop && (chatOpen || isChatRoute)
  const keyboardOpen = useMobileKeyboardOpen()
  const pathRef = useRef(location.pathname)
  pathRef.current = location.pathname
  useLayoutEffect(() => {
    if (!chatCoversPage) return
    const page = pathRef.current
    const top = window.scrollY
    window.scrollTo(0, 0)
    // Back to the same page: back to the same spot. A different page starts at its top.
    return () => window.scrollTo(0, pathRef.current === page ? top : 0)
  }, [chatCoversPage])
  useEffect(() => {
    // iOS pans the page to show the keyboard and does not always pan it back.
    if (chatCoversPage && !keyboardOpen) window.scrollTo(0, 0)
  }, [chatCoversPage, keyboardOpen])

  const [macStatus, setMacStatus] = useState<MacAvailabilityStatus>(() =>
    typeof navigator !== 'undefined' && navigator.onLine === false
      ? 'tailscale_disconnected'
      : 'online',
  )
  const [lastSeenAt, setLastSeenAt] = useState<string | null>(null)

  const checkMacAvailability = useCallback(async () => {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      setMacStatus('tailscale_disconnected')
      return
    }
    setMacStatus('reconnecting')
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
    const timer = controller ? setTimeout(() => controller.abort(), 5000) : null
    try {
      const res = await apiFetch('/api/remote-access/session', {
        method: 'GET',
        credentials: 'include',
        signal: controller?.signal,
      })
      if (res.status === 401) {
        setMacStatus('revoked')
        if (isRemoteSessionActive()) {
          void clearRemoteSessionData()
          clearRemoteCsrfToken()
          if (typeof window !== 'undefined') {
            window.dispatchEvent(
              new CustomEvent(REMOTE_REVOKED_EVENT, {
                detail: {
                  message:
                    'This device was disconnected. Enter a new 6-digit pairing code from yourOS Settings on your computer.',
                },
              }),
            )
          }
        }
        return
      }
      if (res.status === 502 || res.status === 503 || res.status === 504) {
        setMacStatus('backend_stopped')
        return
      }
      if (!res.ok) {
        setMacStatus('mac_asleep')
        return
      }
      const data = (await res.json().catch(() => null)) as RemoteSessionState | null
      if (data?.is_remote && (!data.authenticated || data.enabled === false)) {
        setMacStatus('revoked')
        if (isRemoteSessionActive()) {
          void clearRemoteSessionData()
          clearRemoteCsrfToken()
          if (typeof window !== 'undefined') {
            window.dispatchEvent(
              new CustomEvent(REMOTE_REVOKED_EVENT, {
                detail: {
                  message:
                    data.enabled === false
                      ? 'Phone access was turned off on your computer.'
                      : 'This device was disconnected. Enter a new 6-digit pairing code from yourOS Settings on your computer.',
                },
              }),
            )
          }
        }
        return
      }
      setMacStatus('online')
      setLastSeenAt(new Date().toISOString())
    } catch {
      setMacStatus(
        typeof navigator !== 'undefined' && navigator.onLine === false
          ? 'tailscale_disconnected'
          : 'mac_asleep',
      )
    } finally {
      if (timer !== null) {
        clearTimeout(timer)
      }
    }
  }, [])

  const handleReturnToPairing = useCallback(() => {
    clearRemoteCsrfToken()
    void clearRemoteSessionData()
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(REMOTE_REVOKED_EVENT))
    }
    navigate('/pair')
  }, [navigate])

  useEffect(() => {
    const handleOffline = () => {
      setMacStatus('tailscale_disconnected')
    }
    const handleOnline = () => {
      void checkMacAvailability()
    }
    const handleRevoked = () => {
      setMacStatus('revoked')
    }
    window.addEventListener('offline', handleOffline)
    window.addEventListener('online', handleOnline)
    window.addEventListener(REMOTE_REVOKED_EVENT, handleRevoked)
    return () => {
      window.removeEventListener('offline', handleOffline)
      window.removeEventListener('online', handleOnline)
      window.removeEventListener(REMOTE_REVOKED_EVENT, handleRevoked)
    }
  }, [checkMacAvailability])

  // Periodic health check while a remote companion session is active so
  // sleep/disconnect/revoke states surface promptly on phones.
  useEffect(() => {
    if (!isRemoteSessionActive()) return
    const interval = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      void checkMacAvailability()
    }, 5000)
    return () => clearInterval(interval)
  }, [checkMacAvailability])

  const closeCommandPalette = useCallback(() => setCommandPaletteOpen(false), [setCommandPaletteOpen])

  // Global keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Skip when user is typing in an input, textarea, or contenteditable
      const tag = (e.target as HTMLElement)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || (e.target as HTMLElement)?.isContentEditable) {
        return
      }

      if (!(e.metaKey || e.ctrlKey)) return

      switch (e.key) {
        case 'k':
          e.preventDefault()
          toggleCommandPalette()
          break
        case 'l':
          e.preventDefault()
          toggleChat()
          break
        case 'n':
          e.preventDefault()
          navigate('/tasks?new=1')
          break
        case 'm':
        case 'M':
          if (e.shiftKey) {
            e.preventDefault()
            setChatOpen(true)
          }
          break
        case '1':
        case '2':
        case '3':
        case '4':
        case '5':
        case '6':
        case '7':
        case '8': {
          const index = parseInt(e.key) - 1
          if (index < NAV_ROUTES.length) {
            e.preventDefault()
            navigate(NAV_ROUTES[index])
          }
          break
        }
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [toggleCommandPalette, toggleChat, setChatOpen, navigate])

  // Apply dark/light mode to the document element
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', darkMode ? 'dark' : 'light')
  }, [darkMode])

  // Apply accent color as a CSS variable
  useEffect(() => {
    const hex = ACCENT_CSS_MAP[accentColor] || ACCENT_CSS_MAP.blue
    document.documentElement.style.setProperty('--color-accent', hex)
  }, [accentColor])

  // Apply team accent color when in team mode
  useEffect(() => {
    document.documentElement.style.setProperty('--color-team', teamAccentColor)
    document.documentElement.setAttribute('data-instance-mode', instanceMode)
  }, [teamAccentColor, instanceMode])

  // Apply font size as a CSS variable on :root
  useEffect(() => {
    const sizeMap: Record<string, string> = { small: '14px', medium: '16px', large: '18px' }
    document.documentElement.style.setProperty('--app-font-size', sizeMap[fontSize] || '16px')
    document.documentElement.setAttribute('data-font-size', fontSize)
  }, [fontSize])

  // Apply compact mode as a data attribute on :root
  useEffect(() => {
    document.documentElement.setAttribute('data-compact', compactMode ? 'true' : 'false')
  }, [compactMode])

  // Apply sidebar position as a data attribute
  useEffect(() => {
    document.documentElement.setAttribute('data-sidebar', sidebarPosition)
  }, [sidebarPosition])

  // Apply card style as a data attribute
  useEffect(() => {
    document.documentElement.setAttribute('data-card-style', cardStyle)
  }, [cardStyle])

  return (
    <div data-theme={darkMode ? 'dark' : 'light'}>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[100] focus:px-3 focus:py-2 focus:rounded-lg focus:bg-blue-600 focus:text-white focus:font-semibold"
      >
        Skip to main content
      </a>
      <Sidebar />
      {(chatEverOpened || isChatRoute) && (
        <Suspense fallback={null}>
          <ChatPanel key={epoch} fullPage={isChatRoute} />
        </Suspense>
      )}
      <UniversalSearch key={epoch} open={commandPaletteOpen} onClose={closeCommandPalette} />
      {showTour && <GuidedTour onComplete={() => setShowTour(false)} />}
      <NotificationToasts />
      <MemoryToast />
      <ReleaseNotesWatcher />
      {adhdConfig.enabled && checkIn && (
        <AdhdCheckin
          running_count={checkIn.running_count}
          agents={checkIn.agents}
          intervalSeconds={adhdConfig.check_in_seconds}
        />
      )}
      <main
        id="main-content"
        data-testid="main-content"
        data-behind-chat={chatCoversPage ? 'true' : undefined}
        className={`${chatCoversPage ? 'h-dvh overflow-hidden' : 'min-h-dvh overflow-x-hidden'} min-w-0 flex flex-col ${
          demoMode ? 'pt-[calc(2rem+env(safe-area-inset-top,0px))] ' : ''
        }pb-[calc(4rem+env(safe-area-inset-bottom,0px))] lg:pb-0 pl-[env(safe-area-inset-left,0px)] pr-[env(safe-area-inset-right,0px)] lg:pl-0 lg:pr-0 ${isResizing || isSidebarResizing ? '' : 'transition-[margin] duration-200'}`}
        style={{
          ...(isDesktop ? (sidebarPosition === 'right' ? { marginRight: sidebarWidth } : { marginLeft: sidebarWidth }) : {}),
          ...(!isChatRoute && chatOpen && isDesktop
            ? sidebarPosition === 'right'
              ? { marginLeft: effectiveChatWidth }
              : { marginRight: effectiveChatWidth }
            : {}),
        }}
      >
        <div className="flex-1">
          <div
            data-testid="layout-banners"
            className={
              chatCoversPage
                ? `fixed ${
                    demoMode
                      ? 'top-[calc(2rem+env(safe-area-inset-top,0px)+3.25rem)]'
                      : 'top-[calc(env(safe-area-inset-top,0px)+3.25rem)]'
                  } left-0 right-0 z-[55] px-3 space-y-2 empty:hidden pointer-events-auto`
                : 'px-4 pt-3 space-y-2 empty:hidden'
            }
          >
            <MacAvailabilityBanner
              status={macStatus}
              lastSeenAt={lastSeenAt}
              onRetry={() => void checkMacAvailability()}
              onReturnToPairing={handleReturnToPairing}
            />
            <PendingApprovalsBanner />
          </div>
          <div className={chatCoversPage ? 'hidden' : 'contents'}>
            {/* A switch starts the open page again, so nothing it had loaded stays on screen. */}
            <Fragment key={epoch}><Outlet /></Fragment>
          </div>
        </div>
        <div className={chatCoversPage ? 'hidden' : 'sticky bottom-0 bg-white/95 dark:bg-slate-950/95 backdrop-blur'}>
          <Footer />
        </div>
      </main>
      <MobileBottomNav />
    </div>
  )
}
