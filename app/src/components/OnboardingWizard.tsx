import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react'
import { useAppStore, TEAM_MODE_VISIBLE } from '../stores/app'
import Icon from './Icon'
import { api, ApiError } from '../lib/api'
import { reportError } from '../lib/reportError'
import { GoogleAccountSetupCard } from './GoogleWorkspaceSetupCard'
import TrustSignModal, { type TrustSignResult } from './TrustSignModal'
import {
  OrgNameStep,
  AdminEmailStep,
  InviteTeamStep,
  GuardrailsStep,
  TeamReadyStep,
  finishTeamOnboarding,
  type TeamOnboardingData,
} from './TeamOnboardingSteps'
import { exampleHomePath, exampleProjectsPlaceholder } from '../lib/platform'

const PERSONAL_STEPS = ['Fork', 'Connect', 'Tracking', 'Personalize'] as const
const PERSONAL_STEPS_NO_FORK = ['Connect', 'Tracking', 'Personalize'] as const

const TEAM_STEPS = ['Fork', 'OrgName', 'AdminEmail', 'InviteTeam', 'Guardrails', 'Theme', 'Connect', 'TeamReady'] as const
type OnboardingMode = 'undecided' | 'personal' | 'team'

const PROVIDER_SECRET_NAME: Record<string, string> = {
  'Anthropic': 'ANTHROPIC_API_KEY',
  'Google Gemini': 'GEMINI_API_KEY',
}

export default function OnboardingWizard() {
  const [stepIndex, setStepIndex] = useState(0)
  const [onboardingMode, setOnboardingMode] = useState<OnboardingMode>(TEAM_MODE_VISIBLE ? 'undecided' : 'personal')
  const STEPS = onboardingMode === 'team' ? TEAM_STEPS : (TEAM_MODE_VISIBLE ? PERSONAL_STEPS : PERSONAL_STEPS_NO_FORK)
  const step = STEPS[stepIndex]

  // Store bindings
  const osName = useAppStore((s) => s.osName)
  const setOsName = useAppStore((s) => s.setOsName)
  const instanceName = useAppStore((s) => s.instanceName)
  const darkMode = useAppStore((s) => s.darkMode)
  const toggleDarkMode = useAppStore((s) => s.toggleDarkMode)
  const setOnboarded = useAppStore((s) => s.setOnboarded)
  const setDefaultChatModel = useAppStore((s) => s.setDefaultChatModel)
  const setInstanceMode = useAppStore((s) => s.setInstanceMode)
  const setOrgName = useAppStore((s) => s.setOrgName)
  const setAgentsLastViewed = useAppStore((s) => s.setAgentsLastViewed)
  const enterpriseEnabled = useAppStore((s) => s.enterpriseEnabled)

  // Local state
  const [selectedProvider, setSelectedProvider] = useState('Anthropic')
  const [apiKey, setApiKey] = useState('')
  const [keySaved, setKeySaved] = useState(false)
  const [detectedAnthropic, setDetectedAnthropic] = useState<string | null>(null)
  const [detectedGemini, setDetectedGemini] = useState<string | null>(null)
  const [detectedBedrock, setDetectedBedrock] = useState(false)
  const userPickedProviderRef = useRef(false)
  const [finishing, setFinishing] = useState(false)
  const finishingRef = useRef(false)
  const [vertexAiSignedIn, setVertexAiSignedIn] = useState(false)
  const [humanfileValid, setHumanfileValid] = useState<boolean | null>(null)
  const [humanfileWarning, setHumanfileWarning] = useState<string | null>(null)
  const [detectLoading, setDetectLoading] = useState(true)
  const [detectError, setDetectError] = useState(false)
  const [oauthError, setOauthError] = useState<string | null>(null)
  const [trackingOption, setTrackingOption] = useState<'everywhere' | 'repo' | 'myos-only' | null>(null)
  const [trackingRepoPath, setTrackingRepoPath] = useState('')
  const [showExitConfirm, setShowExitConfirm] = useState(false)
  const [mounted, setMounted] = useState(false)

  // Reset osName to empty on wizard mount so a new user always starts with
  // an empty "Name your OS" field. This prevents stale values from
  // localStorage or prior test runs (e.g. e2e_browser.sh writes
  // "e2e-browser-os" via the Settings page and e2e_smoke.sh writes
  // "e2e-test-os" via PATCH) from pre-filling the field.
  //
  // →2777: blank the field LOCALLY only, never through setOsName. That
  // setter PATCHes its value to the server, and the wizard is not only
  // mounted for genuinely new users: while hydration is still deciding
  // onboarded (slow backend, failed first fetch), the wizard mounts
  // transiently on any page and the old code wiped the user's real
  // stored name with os_name:"" on every such mount. Reading the store
  // via getState() also keeps StrictMode's second effect run from
  // firing twice off a stale closure.
  useEffect(() => {
    if (useAppStore.getState().osName !== '') {
      useAppStore.setState({ osName: '' })
    }
  }, [])

  const runProviderDetect = useCallback(() => {
    setDetectLoading(true)
    setDetectError(false)
    api.get<{
      claude_code?: boolean
      anthropic_key?: boolean
      gemini_key?: boolean
      gemini_cli?: boolean
      antigravity?: string
      vertex_ai?: boolean
      bedrock?: boolean
      vertex_ai_signed_in?: boolean
      ostk_available?: boolean
      humanfile_valid?: boolean
      humanfile_warning?: string | null
    }>('/providers/detect')
      .then((data) => {
        const anthropicLabel = data.claude_code ? 'Claude Code' : data.anthropic_key ? 'Anthropic' : null
        const geminiLabel = data.antigravity === 'ready' ? 'Gemini' : data.gemini_key ? 'Gemini' : data.gemini_cli ? 'Gemini' : data.vertex_ai ? 'Vertex AI' : null
        const bedrockFlag = Boolean(data.bedrock)
        setDetectedAnthropic(anthropicLabel)
        setDetectedGemini(geminiLabel)
        setDetectedBedrock(bedrockFlag)
        if (!anthropicLabel && geminiLabel && !userPickedProviderRef.current) {
          setSelectedProvider('Google Gemini')
          setDefaultChatModel('gemini')
        }
        setVertexAiSignedIn(data.vertex_ai_signed_in ?? false)
        setHumanfileValid(typeof data.humanfile_valid === 'boolean' ? data.humanfile_valid : null)
        setHumanfileWarning(data.humanfile_warning ?? null)
      })
      .catch((e) => {
        reportError('provider detection failed', e)
        setDetectError(true)
      })
      .finally(() => setDetectLoading(false))
  }, [])

  useEffect(() => {
    runProviderDetect()
  }, [runProviderDetect])

  // Capture initial URL query params during parent render before any child
  // setup card (e.g. GoogleAccountSetupCard on Step 0) clears window.location.search
  // in its child mount effect.
  const initialSearchRef = useRef(window.location.search)

  // Restore step after any OAuth redirect
  useEffect(() => {
    const params = new URLSearchParams(initialSearchRef.current)

    const errorMsg = params.get('error') || params.get('auth_error')
    if (errorMsg) {
      setOauthError(`Connection failed: ${errorMsg}. Try again.`)
      api.patch('/settings', { onboarding_step: null }).catch(() => {})
      window.history.replaceState({}, '', '/')
      return
    }

    // setup_google=1 means credentials aren't configured yet; navigate to the
    // connect step so the user sees the upload area right away.
    if (params.get('setup_google') === '1') {
      window.history.replaceState({}, '', '/')
      const connectIdx = (STEPS as readonly string[]).indexOf('Connect')
      if (connectIdx >= 0) setStepIndex(connectIdx)
      return
    }

    const oauthReturnKeys = ['connected', 'auth_success', 'atlassian_connected', 'oauth_connected']
    const isOAuthReturn = oauthReturnKeys.some(k => params.has(k))
    if (isOAuthReturn) {
      api.get<{ onboarding_step?: number | null }>('/settings').then((data) => {
        const savedStep = data.onboarding_step
        if (savedStep != null) {
          const idx = typeof savedStep === 'number' ? savedStep : parseInt(String(savedStep), 10)
          if (!Number.isNaN(idx) && idx >= 0) {
            setStepIndex(idx)
          }
          api.patch('/settings', { onboarding_step: null }).catch(() => {})
        }
        window.history.replaceState({}, '', '/')
      }).catch(() => {
        window.history.replaceState({}, '', '/')
      })
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Restore step from localStorage on mount (→1518)
  useEffect(() => {
    try {
      const raw = localStorage.getItem('myos.onboarding.state')
      if (raw) {
        const saved = JSON.parse(raw) as { stepName?: string; mode?: string }
        if (saved.mode === 'team') {
          setOnboardingMode('team')
          setInstanceMode('team')
        } else if (saved.mode === 'personal') {
          setOnboardingMode('personal')
        }
        const steps = saved.mode === 'team' ? TEAM_STEPS : PERSONAL_STEPS_NO_FORK
        const idx = (steps as readonly string[]).indexOf(saved.stepName ?? '')
        if (idx > 0) setStepIndex(idx)
      }
    } catch { /* corrupted entry — ignore */ }
    setMounted(true)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Persist current step to localStorage on every transition (→1518)
  useEffect(() => {
    if (!mounted) return
    const state = JSON.stringify({ stepName: step, mode: onboardingMode === 'undecided' ? 'personal' : onboardingMode })
    localStorage.setItem('myos.onboarding.state', state)
  }, [stepIndex, step, onboardingMode, mounted])

  // Team onboarding state
  const [teamOrgName, setTeamOrgName] = useState('')
  const [teamAdminEmail, setTeamAdminEmail] = useState('')
  const [teamInviteEmails, setTeamInviteEmails] = useState<string[]>([])
  const [teamIsolationLevel, setTeamIsolationLevel] = useState<'open' | 'governed' | 'sealed'>('governed')

  const handleForkChoice = (mode: 'personal' | 'team') => {
    setOnboardingMode(mode)
    if (mode === 'team') {
      setInstanceMode('team')
    }
    // Move to next step (index stays at 0, but STEPS array changes for team)
    setStepIndex(1)
  }

  const next = () => setStepIndex((i) => Math.min(i + 1, STEPS.length - 1))
  const back = () => setStepIndex((i) => Math.max(i - 1, 0))

  const dismissWizard = () => {
    localStorage.setItem('myos.onboarding.dismissed', 'true')
    goHome()
    setOnboarded(true)
  }

  // Always land the user on the homepage ("/") after onboarding, regardless
  // of the URL they arrived at (deep-link, /settings, /onboarding, etc.).
  // The wizard renders outside of the main router (see App.tsx), so we cannot
  // use useNavigate here. Rewrite the URL via history API before flipping
  // onboarded=true so when App.tsx swaps the wizard out for the main router,
  // it reads "/" and mounts the Dashboard.
  const goHome = () => {
    try {
      window.history.replaceState({}, '', '/')
    } catch {
      // history API unavailable (non-browser test env). Tests assert
      // onboarded=true directly, so swallow and move on.
    }
  }

  const finish = async () => {
    if (finishingRef.current) return
    finishingRef.current = true
    setFinishing(true)
    try {
      if (onboardingMode === 'team') {
        // Team finish: create org, invite members, set policies
        const data: TeamOnboardingData = {
          orgName: teamOrgName,
          adminEmail: teamAdminEmail,
          inviteEmails: teamInviteEmails,
          isolationLevel: teamIsolationLevel,
        }
        await finishTeamOnboarding(data)
        setOrgName(teamOrgName)
        setInstanceMode('team')
        const settings: Record<string, unknown> = {
          dark_mode: pickedDarkRef.current,
          provider: selectedProvider,
          instance_mode: 'team',
        }
        // Sync the store with what the user picked in the wizard
        if (pickedDarkRef.current !== darkMode) toggleDarkMode()
        api.patch('/settings', settings).catch((e) => reportError('settings patch failed', e))
        // Reset the "Finished" baseline so agents from before onboarding
        // do not immediately show a stale count in the sidebar.
        setAgentsLastViewed(new Date().toISOString())
        localStorage.removeItem('myos.onboarding.state')
        // Navigate home BEFORE flipping onboarded. Once onboarded=true the
        // wizard unmounts and BrowserRouter mounts at whatever URL is current.
        goHome()
        setOnboarded(true)
        return
      }
      // Personal finish
      const settings: Record<string, unknown> = {
        os_name: osName,
        instance_name: instanceName || 'yourOS',
        dark_mode: pickedDarkRef.current,
        provider: selectedProvider,
        instance_mode: 'personal',
      }
      // Sync the store with what the user picked in the wizard
      if (pickedDarkRef.current !== darkMode) toggleDarkMode()
      api.patch('/settings', settings).catch((e) => reportError('settings patch failed', e))
      // Reset the "Finished" baseline so agents from before onboarding
      // do not immediately show a stale count in the sidebar.
      setAgentsLastViewed(new Date().toISOString())
      if (trackingOption) {
        const trackBody: Record<string, unknown> = { scope: trackingOption }
        if (trackingOption === 'repo' && trackingRepoPath) trackBody.path = trackingRepoPath
        await api.post('/onboarding/enable-myos-hooks', trackBody).catch((e) => reportError('tracking setup failed', e))
      }
      // Navigate home BEFORE flipping onboarded (see goHome comment above).
      localStorage.removeItem('myos.onboarding.state')
      goHome()
      setOnboarded(true)
    } catch (e) {
      reportError('onboarding finish failed', e)
      finishingRef.current = false
      setFinishing(false)
    }
  }

  const handleProviderSelect = (name: string) => {
    userPickedProviderRef.current = true
    setSelectedProvider(name)
    setApiKey('')
    setKeySaved(false)
    const chatModel = name === 'Google Gemini' ? 'gemini' : 'claude'
    setDefaultChatModel(chatModel)
  }

  const handleSaveKey = () => {
    const secretName = PROVIDER_SECRET_NAME[selectedProvider]
    if (secretName && apiKey) {
      api.post('/secrets', { key: secretName, value: apiKey })
        .then(() => setKeySaved(true))
        .catch((e) => reportError('save key failed', e))
    }
  }

  const skip = () => next()

  // Stable ref holds the latest advance logic. Registered on window once (empty-deps effect)
  // so Enter fires globally regardless of which element has focus.
  const advanceOnEnterRef = useRef<(e: KeyboardEvent) => void>(() => {})
  advanceOnEnterRef.current = (e: KeyboardEvent) => {
    if (e.key !== 'Enter' || e.isComposing) return
    const target = e.target as HTMLElement
    const tag = target.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'BUTTON' || target.contentEditable === 'true') return
    // Fork step: no action (user must click a card)
    if (step === 'Fork') return
    // TeamReady and Personalize both finish.
    if (step === 'TeamReady' || step === 'Personalize') {
      if (!finishingRef.current) finish()
      return
    }
    next()
  }
  useEffect(() => {
    const handler = (e: KeyboardEvent) => advanceOnEnterRef.current(e)
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  // Theme: purely local state. Zero store interaction during the wizard.
  // The store is synced ONLY when the user finishes onboarding.
  const themeIdx = (STEPS as readonly string[]).findIndex((s) => s === 'Theme' || s === 'Personalize')
  const [pickedDark, setPickedDark] = useState(darkMode)
  const effectiveDark = themeIdx >= 0 && stepIndex >= themeIdx ? pickedDark : false
  const pickedDarkRef = useRef(darkMode)

  const handleDarkModeChoice = (wantDark: boolean) => {
    setPickedDark(wantDark)
    pickedDarkRef.current = wantDark
  }

  // Keep DOM in sync with the wizard's theme choice
  useLayoutEffect(() => {
    document.documentElement.setAttribute('data-theme', effectiveDark ? 'dark' : 'light')
    document.body.style.backgroundColor = effectiveDark ? '#020617' : '#f8fafc'
    return () => { document.body.style.backgroundColor = '' }
  }, [effectiveDark])

  // Dark-mode-aware style helpers (use effectiveDark, not darkMode)
  const inputCls = effectiveDark
    ? 'bg-slate-800 border-slate-700 text-white'
    : 'bg-white border-gray-300 text-slate-900'
  const subtextCls = effectiveDark ? 'text-slate-400' : 'text-slate-500'
  const cardCls = effectiveDark
    ? 'bg-slate-900/60 border-slate-800'
    : 'bg-white border-gray-200 shadow-sm'
  const dotInactiveCls = effectiveDark ? 'bg-slate-700' : 'bg-gray-300'
  const navBtnCls = effectiveDark
    ? 'text-slate-400 hover:text-white'
    : 'text-slate-500 hover:text-slate-900'

  // Summary label for the top badge and Personalize summary card
  const detectedProvider =
    selectedProvider === 'Google Gemini'
      ? (detectedGemini ?? detectedAnthropic ?? (detectedBedrock ? 'AWS Bedrock' : null))
      : (detectedAnthropic ?? detectedGemini ?? (detectedBedrock ? 'AWS Bedrock' : null))

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col overflow-y-auto py-8 px-4 pb-14"
      style={{
        backgroundColor: effectiveDark ? '#020617' : '#f8fafc',
        backgroundImage: effectiveDark ? 'none' : 'linear-gradient(to bottom, #f8fafc 0%, #ffffff 100%)',
        color: effectiveDark ? '#ffffff' : '#0f172a',
        transition: 'background-color 0.3s, color 0.3s',
      }}
      data-testid="onboarding-wizard"
    >
      {/* Exit confirm dialog (→1519) */}
      {showExitConfirm && (
        <div className="fixed inset-0 z-60 flex items-center justify-center bg-black/50" data-testid="exit-confirm-dialog">
          <div className={`rounded-xl p-6 max-w-sm w-full mx-4 shadow-xl ${effectiveDark ? 'bg-slate-900 border border-slate-700' : 'bg-white border border-gray-200'}`}>
            <h3 className="text-base font-semibold mb-2">Exit setup?</h3>
            <p className={`text-sm mb-4 ${subtextCls}`}>You can resume from Settings anytime.</p>
            <div className="flex gap-3 justify-end">
              <button
                onClick={() => setShowExitConfirm(false)}
                className={`px-4 py-2 text-sm rounded-lg border transition-colors ${effectiveDark ? 'border-slate-600 hover:border-slate-400' : 'border-gray-300 hover:border-gray-500'}`}
                data-testid="exit-cancel-btn"
              >
                Keep going
              </button>
              <button
                onClick={dismissWizard}
                className="px-4 py-2 text-sm rounded-lg bg-red-600 hover:bg-red-500 text-white transition-colors"
                data-testid="exit-confirm-btn"
              >
                Exit setup
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Close button (→1519) */}
      <button
        onClick={() => setShowExitConfirm(true)}
        className={`fixed top-4 right-4 z-50 p-1.5 rounded-full transition-colors ${effectiveDark ? 'text-slate-500 hover:text-white hover:bg-slate-800' : 'text-gray-400 hover:text-gray-700 hover:bg-gray-100'}`}
        data-testid="onboarding-close-btn"
        aria-label="Exit setup"
      >
        <Icon name="close" size={20} />
      </button>

      <div className="w-full max-w-lg my-auto mx-auto px-4 sm:px-8">
        {/* Progress dots */}
        <div className="flex justify-center gap-2 mb-10" data-testid="progress-dots">
          {STEPS.map((s, i) => (
            <div
              key={s}
              className={`w-2.5 h-2.5 rounded-full transition-colors ${
                i === stepIndex ? 'bg-blue-500' : i < stepIndex ? 'bg-blue-400/50' : dotInactiveCls
              }`}
            />
          ))}
        </div>

        {/* OAuth error banner */}
        {oauthError && (
          <div
            className="mb-4 px-4 py-3 rounded-lg bg-red-500/10 border border-red-500/30 text-red-400 text-sm flex items-center justify-between"
            data-testid="oauth-error-banner"
          >
            <span>{oauthError}</span>
            <button onClick={() => setOauthError(null)} className="ml-3 text-red-400 hover:text-red-300 text-xs underline">Dismiss</button>
          </div>
        )}

        {/* Step content */}
        <div className="min-h-[320px]">
          {step === 'Fork' && <ForkStep onChoose={handleForkChoice} subtextCls={subtextCls} cardCls={cardCls} darkMode={effectiveDark} />}
          {step === 'Connect' && (
            <ConnectStep
              selectedProvider={selectedProvider}
              onSelectProvider={handleProviderSelect}
              apiKey={apiKey}
              onApiKeyChange={setApiKey}
              onSaveKey={handleSaveKey}
              onNext={next}
              keySaved={keySaved}
              darkMode={effectiveDark}
              inputCls={inputCls}
              subtextCls={subtextCls}
              stepIndex={stepIndex}
              detectedProvider={detectedProvider}
              detectedAnthropic={detectedAnthropic}
              detectedGemini={detectedGemini}
              enterpriseEnabled={enterpriseEnabled}
              detectLoading={detectLoading}
              detectError={detectError}
              vertexAiSignedIn={vertexAiSignedIn}
              humanfileValid={humanfileValid}
              humanfileWarning={humanfileWarning}
              onRecheck={runProviderDetect}
              onTrustSigned={() => {
                setHumanfileValid(true)
                setHumanfileWarning(null)
              }}
            />
          )}
          {step === 'Tracking' && (
            <TrackingStep
              selectedOption={trackingOption}
              onSelect={setTrackingOption}
              repoPath={trackingRepoPath}
              onRepoPath={setTrackingRepoPath}
              subtextCls={subtextCls}
              cardCls={cardCls}
            />
          )}
          {step === 'Personalize' && (
            <PersonalizeStep
              osName={osName}
              setOsName={setOsName}
              darkMode={pickedDark}
              onChooseDarkMode={handleDarkModeChoice}
              provider={selectedProvider}
              detectedProvider={detectedProvider}
              onFinish={finish}
              inputCls={inputCls}
              subtextCls={subtextCls}
              cardCls={cardCls}
            />
          )}
          {step === 'Theme' && (
            <ThemeStep darkMode={pickedDark} onChoose={handleDarkModeChoice} subtextCls={subtextCls} />
          )}
          {/* Team steps */}
          {step === 'OrgName' && (
            <OrgNameStep orgName={teamOrgName} setOrgName={setTeamOrgName} onNext={next} inputCls={inputCls} subtextCls={subtextCls} />
          )}
          {step === 'AdminEmail' && (
            <AdminEmailStep adminEmail={teamAdminEmail} setAdminEmail={setTeamAdminEmail} onNext={next} inputCls={inputCls} subtextCls={subtextCls} />
          )}
          {step === 'InviteTeam' && (
            <InviteTeamStep inviteEmails={teamInviteEmails} setInviteEmails={setTeamInviteEmails} inputCls={inputCls} subtextCls={subtextCls} darkMode={effectiveDark} />
          )}
          {step === 'Guardrails' && (
            <GuardrailsStep isolationLevel={teamIsolationLevel} setIsolationLevel={setTeamIsolationLevel} subtextCls={subtextCls} darkMode={effectiveDark} />
          )}
          {step === 'TeamReady' && (
            <TeamReadyStep
              orgName={teamOrgName}
              adminEmail={teamAdminEmail}
              inviteCount={teamInviteEmails.length}
              isolationLevel={teamIsolationLevel}
              subtextCls={subtextCls}
              cardCls={cardCls}
            />
          )}
        </div>

        {/* Navigation buttons */}
        <div className="flex items-center justify-between mt-8">
          <div>
            {stepIndex > 0 && step !== 'TeamReady' && step !== 'Fork' && (
              <button
                onClick={back}
                className={`px-4 py-2 text-sm transition-colors ${navBtnCls}`}
                data-testid="back-button"
              >
                Back
              </button>
            )}
          </div>

          <div className="flex items-center gap-3">
            {step !== 'Personalize' && step !== 'Fork' && step !== 'TeamReady' && (
              <button
                onClick={skip}
                className={`px-4 py-2 text-sm transition-colors ${navBtnCls}`}
                data-testid="skip-button"
              >
                Skip
              </button>
            )}

            {step === 'Fork' ? null : (step === 'TeamReady' || step === 'Personalize') ? (
              <button
                onClick={finish}
                disabled={finishing}
                className="px-6 py-2.5 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg text-sm font-medium text-white transition-colors"
                data-testid="finish-button"
              >
                {finishing ? 'Starting...' : 'Get started'}
              </button>
            ) : (
              <button
                onClick={next}
                className="px-6 py-2.5 bg-blue-600 hover:bg-blue-700 rounded-lg text-sm font-semibold text-white transition-colors"
                data-testid="next-button"
              >
                Next
              </button>
            )}
          </div>
        </div>
      </div>
      {/* Privacy footer: fixed to bottom of viewport, visible on every step */}
      <div className="fixed bottom-0 left-0 right-0 text-center text-xs text-slate-500 dark:text-slate-400 py-2 bg-slate-50/95 dark:bg-slate-950/95 backdrop-blur pointer-events-none">
        <span className="pointer-events-auto">
          Your data stays on your device. Read our{' '}
          <a
            href="/privacy"
            target="_blank"
            rel="noopener noreferrer"
            className="underline hover:opacity-80"
            data-testid="onboarding-privacy-link"
          >
            privacy policy
          </a>
          .
        </span>
      </div>
    </div>
  )
}

/* ---- Step Components ---- */

function ForkStep({
  onChoose,
  subtextCls,
  cardCls,
  darkMode,
}: {
  onChoose: (mode: 'personal' | 'team') => void
  subtextCls: string
  cardCls: string
  darkMode: boolean
}) {
  return (
    <div className="text-center" data-testid="step-fork">
      <div className="mb-6">
        <Icon name="rocket_launch" size={48} className="text-blue-400" />
      </div>
      <h1 className="text-3xl font-bold mb-2">Let's get started</h1>
      <p className={`${subtextCls} text-lg mb-8`}>Who is this for?</p>
      <div className="grid grid-cols-1 gap-4">
        <button
          onClick={() => onChoose('personal')}
          className={`flex items-center gap-4 p-5 rounded-xl border ${cardCls} hover:border-blue-500 hover:bg-blue-500/10 text-left transition-all`}
          data-testid="fork-personal"
        >
          <div className="w-12 h-12 rounded-xl bg-pink-500/20 text-pink-400 flex items-center justify-center shrink-0">
            <Icon name="person" size={28} />
          </div>
          <div>
            <p className={`font-bold text-lg ${darkMode ? 'text-white' : 'text-slate-900'}`}>Just me</p>
            <p className={`text-sm ${subtextCls}`}>A personal OS for managing your tasks, agents, and tools.</p>
          </div>
        </button>
        <button
          onClick={() => onChoose('team')}
          className={`flex items-center gap-4 p-5 rounded-xl border ${cardCls} hover:border-indigo-500 hover:bg-indigo-500/10 text-left transition-all`}
          data-testid="fork-team"
        >
          <div className="w-12 h-12 rounded-xl bg-indigo-500/20 text-indigo-400 flex items-center justify-center shrink-0">
            <Icon name="groups" size={28} />
          </div>
          <div>
            <p className={`font-bold text-lg ${darkMode ? 'text-white' : 'text-slate-900'}`}>My team</p>
            <p className={`text-sm ${subtextCls}`}>A shared workspace with governance, policies, and shared agents.</p>
          </div>
        </button>
      </div>
    </div>
  )
}

type StarterPackItem = {
  kind: 'skill' | 'agent'
  id: string
  name: string
  description: string
  default_selected: boolean
}

// Maps persona IDs (from agentMarketplace) to the intent key used by /onboarding/intent
const PERSONA_TO_INTENT: Record<string, string> = {
  everyone: 'general',
  pm: 'work_role',
  engineer: 'coding',
  sales: 'sales',
  writer: 'writing',
  home: 'personal',
  student: 'research',
  marketing: 'marketing',
  founder: 'founder',
  support: 'support',
  designer: 'designer',
}

export function CustomizeStep({
  selectedPersonaId,
  subtextCls,
  cardCls,
}: {
  selectedPersonaId: string | null
  subtextCls: string
  cardCls: string
}) {
  const [starterPack, setStarterPack] = useState<StarterPackItem[]>([])
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [retryCount, setRetryCount] = useState(0)

  useEffect(() => {
    const intentId = selectedPersonaId ? PERSONA_TO_INTENT[selectedPersonaId] : null
    if (!intentId) {
      setStarterPack([])
      setChecked(new Set())
      return
    }
    setLoading(true)
    setError(null)
    let cancelled = false
    let timeoutId: ReturnType<typeof setTimeout> | undefined
    const timeoutPromise = new Promise<never>((_, reject) => {
      // Safety net for a fully-wedged backend only. Must stay ABOVE api.ts
      // REQUEST_TIMEOUT_MS (30s) so the request's own ApiTimeoutError fires first
      // with a specific message; 30s here collided with it (simultaneous reject).
      timeoutId = setTimeout(() => reject(new Error('timeout')), 35_000)
    })
    Promise.race([
      api.post<{ starter_pack: StarterPackItem[] }>('/onboarding/intent', { intent: intentId }),
      timeoutPromise,
    ])
      .then((resp) => {
        if (cancelled) return
        setStarterPack(resp.starter_pack)
        setChecked(new Set(resp.starter_pack.filter((i) => i.default_selected).map((i) => i.id)))
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setStarterPack([])
        const detail = err instanceof ApiError
          ? (typeof err.response.data.detail === 'string' ? err.response.data.detail : '')
          : ''
        setError(detail || "Couldn't load your starter agents. Please try again.")
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
      clearTimeout(timeoutId)
    }
  }, [selectedPersonaId, retryCount])

  const toggleItem = (id: string) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  return (
    <div data-testid="step-customize">
      <h2 className="text-2xl font-bold mb-2">Your starter agents</h2>
      <p className={`mb-5 ${subtextCls}`}>
        These are suggested based on your profile. Uncheck anything you don't want.
      </p>
      {loading && (
        <p className={`text-sm ${subtextCls}`} data-testid="customize-loading">Loading...</p>
      )}
      {!loading && error && (
        <div data-testid="customize-load-error" className={`text-sm ${subtextCls}`}>
          <p className="mb-2">{error}</p>
          <button
            data-testid="customize-load-retry"
            onClick={() => setRetryCount((c) => c + 1)}
            className="px-3 py-1.5 text-xs rounded border border-current hover:opacity-80 transition-opacity"
          >
            Try again
          </button>
        </div>
      )}
      {!loading && !error && starterPack.length > 0 && (
        <div className="space-y-1.5">
          {starterPack.map((item) => (
            <label
              key={item.id}
              className={`flex items-start gap-3 px-3 py-2 rounded-lg border cursor-pointer transition-colors ${
                checked.has(item.id) ? 'bg-blue-500/10 border-blue-500/50' : cardCls
              }`}
              data-testid={`pack-item-${item.id}`}
            >
              <input
                type="checkbox"
                checked={checked.has(item.id)}
                onChange={() => toggleItem(item.id)}
                className="mt-0.5 shrink-0"
                data-testid={`pack-checkbox-${item.id}`}
              />
              <div className="min-w-0">
                <p className="text-sm font-medium">{item.name}</p>
                <p className={`text-xs ${subtextCls}`}>{item.description}</p>
              </div>
            </label>
          ))}
        </div>
      )}
      {starterPack.length === 0 && !selectedPersonaId && (
        <p className={`text-sm ${subtextCls}`} data-testid="customize-no-persona">
          Pick a profile on the previous step to see suggested agents here.
        </p>
      )}
    </div>
  )
}

function PersonalizeStep({
  osName,
  setOsName,
  darkMode,
  onChooseDarkMode,
  provider,
  detectedProvider,
  onFinish,
  inputCls,
  subtextCls,
  cardCls,
}: {
  osName: string
  setOsName: (name: string) => void
  darkMode: boolean
  onChooseDarkMode: (wantDark: boolean) => void
  provider: string
  detectedProvider?: string | null
  onFinish: () => void
  inputCls: string
  subtextCls: string
  cardCls: string
}) {
  return (
    <div data-testid="step-personalize" className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold mb-2">Name your OS</h2>
        <p className={`${subtextCls} mb-4`}>
          Give your personal OS a name. This shows up in the sidebar and title bar.
        </p>
        <input
          type="text"
          value={osName}
          onChange={(e) => setOsName(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') onFinish() }}
          placeholder="e.g. YourOS"
          className={`w-full border rounded-lg px-4 py-3 text-lg focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
          data-testid="os-name-input"
          autoFocus
        />
      </div>

      <div>
        <h3 className="text-lg font-semibold mb-1">Pick your theme</h3>
        <p className={`${subtextCls} text-sm mb-3`}>
          Choose how you want things to look. You can change this anytime.
        </p>
        <div className="grid grid-cols-2 gap-4">
          <button
            onClick={() => onChooseDarkMode(false)}
            className="p-4 rounded-xl border-2 transition-all"
            style={{
              borderColor: !darkMode ? '#3b82f6' : '#334155',
              backgroundColor: !darkMode ? 'rgba(59,130,246,0.1)' : 'rgba(30,41,59,0.3)',
            }}
            data-testid="theme-light"
          >
            <div className="w-full rounded-lg bg-gray-100 p-3 mb-3 overflow-hidden">
              <div className="flex gap-2">
                <div className="w-10 bg-white rounded p-1.5 flex flex-col gap-1">
                  <div className="w-full h-1 bg-gray-300 rounded" />
                  <div className="w-full h-1 bg-gray-300 rounded" />
                  <div className="w-full h-1 bg-gray-300 rounded" />
                  <div className="w-full h-1 bg-gray-300 rounded" />
                </div>
                <div className="flex-1 flex flex-col gap-1.5">
                  <div className="h-2 bg-gray-400 rounded w-3/4" />
                  <div className="flex gap-1.5">
                    <div className="flex-1 h-8 bg-white rounded border border-gray-200" />
                    <div className="flex-1 h-8 bg-white rounded border border-gray-200" />
                  </div>
                  <div className="flex gap-1.5">
                    <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                    <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                    <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                  </div>
                </div>
              </div>
            </div>
            <p className="text-sm font-medium">Light</p>
          </button>
          <button
            onClick={() => onChooseDarkMode(true)}
            className="p-4 rounded-xl border-2 transition-all"
            style={{
              borderColor: darkMode ? '#3b82f6' : '#334155',
              backgroundColor: darkMode ? 'rgba(59,130,246,0.1)' : 'rgba(30,41,59,0.3)',
            }}
            data-testid="theme-dark"
          >
            <div
              className="w-full rounded-lg p-3 mb-3 overflow-hidden"
              style={{ backgroundColor: '#020617' }}
              data-testid="theme-dark-preview"
            >
              <div className="flex gap-2">
                <div className="w-10 rounded p-1.5 flex flex-col gap-1" style={{ backgroundColor: '#0f172a' }}>
                  <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                  <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                  <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                  <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                </div>
                <div className="flex-1 flex flex-col gap-1.5">
                  <div className="h-2 rounded w-3/4" style={{ backgroundColor: '#64748b' }} />
                  <div className="flex gap-1.5">
                    <div className="flex-1 h-8 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                    <div className="flex-1 h-8 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                  </div>
                  <div className="flex gap-1.5">
                    <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                    <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                    <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                  </div>
                </div>
              </div>
            </div>
            <p className="text-sm font-medium">Dark</p>
          </button>
        </div>
      </div>

      <div className={`border rounded-xl p-4 text-left space-y-2 ${cardCls}`}>
        <div className="flex items-center justify-between">
          <span className={`text-xs ${subtextCls}`}>OS Name</span>
          <span className="text-xs font-medium" data-testid="summary-os-name">
            {osName || 'yourOS'}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className={`text-xs ${subtextCls}`}>Theme</span>
          <span className="text-xs font-medium" data-testid="summary-theme">
            {darkMode ? 'Dark' : 'Light'}
          </span>
        </div>
        <div className="flex items-center justify-between">
          <span className={`text-xs ${subtextCls}`}>AI Provider</span>
          <span className="text-xs font-medium" data-testid="summary-provider">
            {provider}
          </span>
        </div>
        {detectedProvider && (
          <div className="flex items-center justify-between">
            <span className={`text-xs ${subtextCls}`}>Connected via</span>
            <span className="text-xs font-medium" data-testid="summary-connected-via">{detectedProvider}</span>
          </div>
        )}
      </div>
    </div>
  )
}


function ThemeStep({
  darkMode,
  onChoose,
  subtextCls,
}: {
  darkMode: boolean
  onChoose: (wantDark: boolean) => void
  subtextCls: string
}) {
  return (
    <div data-testid="step-theme">
      <h2 className="text-2xl font-bold mb-2">Pick your theme</h2>
      <p className={`${subtextCls} mb-6`}>
        Choose how you want things to look. You can change this anytime.
      </p>
      <div className="grid grid-cols-2 gap-4">
        <button
          onClick={() => onChoose(false)}
          className="p-4 rounded-xl border-2 transition-all"
          style={{
            borderColor: !darkMode ? '#3b82f6' : '#334155',
            backgroundColor: !darkMode ? 'rgba(59,130,246,0.1)' : 'rgba(30,41,59,0.3)',
          }}
          data-testid="theme-light"
        >
          {/* Mini dashboard preview - light */}
          <div className="w-full rounded-lg bg-gray-100 p-3 mb-3 overflow-hidden">
            <div className="flex gap-2">
              <div className="w-10 bg-white rounded p-1.5 flex flex-col gap-1">
                <div className="w-full h-1 bg-gray-300 rounded" />
                <div className="w-full h-1 bg-gray-300 rounded" />
                <div className="w-full h-1 bg-gray-300 rounded" />
                <div className="w-full h-1 bg-gray-300 rounded" />
              </div>
              <div className="flex-1 flex flex-col gap-1.5">
                <div className="h-2 bg-gray-400 rounded w-3/4" />
                <div className="flex gap-1.5">
                  <div className="flex-1 h-8 bg-white rounded border border-gray-200" />
                  <div className="flex-1 h-8 bg-white rounded border border-gray-200" />
                </div>
                <div className="flex gap-1.5">
                  <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                  <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                  <div className="flex-1 h-6 bg-white rounded border border-gray-200" />
                </div>
              </div>
            </div>
          </div>
          <p className="text-sm font-medium">Light</p>
        </button>
        <button
          onClick={() => onChoose(true)}
          className="p-4 rounded-xl border-2 transition-all"
          style={{
            borderColor: darkMode ? '#3b82f6' : '#334155',
            backgroundColor: darkMode ? 'rgba(59,130,246,0.1)' : 'rgba(30,41,59,0.3)',
          }}
          data-testid="theme-dark"
        >
          {/* Mini dashboard preview - dark. Inline hex so the [data-theme="light"]
              overrides in index.css never force these swatches to light colors. */}
          <div
            className="w-full rounded-lg p-3 mb-3 overflow-hidden"
            style={{ backgroundColor: '#020617' }}
            data-testid="theme-dark-preview"
          >
            <div className="flex gap-2">
              <div className="w-10 rounded p-1.5 flex flex-col gap-1" style={{ backgroundColor: '#0f172a' }}>
                <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
                <div className="w-full h-1 rounded" style={{ backgroundColor: '#334155' }} />
              </div>
              <div className="flex-1 flex flex-col gap-1.5">
                <div className="h-2 rounded w-3/4" style={{ backgroundColor: '#64748b' }} />
                <div className="flex gap-1.5">
                  <div className="flex-1 h-8 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                  <div className="flex-1 h-8 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                </div>
                <div className="flex gap-1.5">
                  <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                  <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                  <div className="flex-1 h-6 rounded border" style={{ backgroundColor: '#1e293b', borderColor: '#334155' }} />
                </div>
              </div>
            </div>
          </div>
          <p className="text-sm font-medium">Dark</p>
        </button>
      </div>
    </div>
  )
}

function TrackingStep({
  selectedOption,
  onSelect,
  repoPath,
  onRepoPath,
  subtextCls,
  cardCls,
}: {
  selectedOption: 'everywhere' | 'repo' | 'myos-only' | null
  onSelect: (opt: 'everywhere' | 'repo' | 'myos-only') => void
  repoPath: string
  onRepoPath: (path: string) => void
  subtextCls: string
  cardCls: string
}) {
  const options = [
    {
      id: 'everywhere' as const,
      label: 'Track everything: yourOS is my main dashboard.',
      subtitle: "Every Claude Code conversation on this computer shows up in yourOS, no matter which folder you're in.",
    },
    {
      id: 'repo' as const,
      label: 'Track one specific project.',
      subtitle: 'Only conversations inside the project you choose show up in yourOS. Other projects stay untouched.',
    },
    {
      id: 'myos-only' as const,
      label: 'I just want to try yourOS without touching anything else.',
      subtitle: 'Only conversations inside the yourOS folder show up. Nothing else on your computer changes.',
    },
  ]

  return (
    <div data-testid="step-tracking">
      <h2 className="text-2xl font-bold mb-2">How should yourOS track your work?</h2>
      <p className={`mb-6 ${subtextCls}`}>
        Choose how yourOS connects to Claude Code on this computer.
      </p>
      <div className="space-y-3">
        {options.map((opt) => (
          <button
            key={opt.id}
            onClick={() => onSelect(opt.id)}
            data-testid={`tracking-option-${opt.id}`}
            className={`w-full text-left p-4 rounded-xl border transition-all ${
              selectedOption === opt.id
                ? 'border-blue-500 bg-blue-500/10'
                : `${cardCls} hover:border-blue-400`
            }`}
          >
            <p className="text-sm font-medium">{opt.label}</p>
            <p className={`text-xs mt-1 ${subtextCls}`}>{opt.subtitle}</p>
          </button>
        ))}
      </div>
      {selectedOption === 'repo' && (
        <div className="mt-4" data-testid="tracking-folder-picker">
          <p className={`text-xs mb-2 ${subtextCls}`}>Paste the full path to your project folder:</p>
          <input
            type="text"
            data-testid="tracking-folder-input"
            value={repoPath}
            onChange={(e) => onRepoPath(e.target.value)}
            placeholder={exampleHomePath(['work', 'myproject'])}
            className="text-sm w-full px-3 py-2 rounded-lg border border-slate-600 bg-transparent"
          />
        </div>
      )}
    </div>
  )
}

function ConnectStep({
  selectedProvider,
  onSelectProvider,
  apiKey,
  onApiKeyChange,
  onSaveKey,
  onNext,
  keySaved,
  darkMode,
  inputCls,
  subtextCls,
  stepIndex,
  detectedProvider,
  detectedAnthropic,
  detectedGemini,
  enterpriseEnabled,
  detectLoading,
  detectError,
  vertexAiSignedIn,
  humanfileValid,
  humanfileWarning,
  onRecheck,
  onTrustSigned,
}: {
  selectedProvider: string
  onSelectProvider: (name: string) => void
  apiKey: string
  onApiKeyChange: (key: string) => void
  onSaveKey: () => void
  onNext: () => void
  keySaved: boolean
  darkMode: boolean
  inputCls: string
  subtextCls: string
  stepIndex: number
  detectedProvider?: string | null
  detectedAnthropic?: string | null
  detectedGemini?: string | null
  enterpriseEnabled?: boolean
  detectLoading?: boolean
  detectError?: boolean
  vertexAiSignedIn?: boolean
  humanfileValid?: boolean | null
  humanfileWarning?: string | null
  onRecheck?: () => void
  onTrustSigned?: () => void
}) {
  const [googleOAuthAvailable, setGoogleOAuthAvailable] = useState(false)
  const [googleConnected, setGoogleConnected] = useState(false)
  const [trustModalOpen, setTrustModalOpen] = useState(false)
  const [humanfileSignedNotice, setHumanfileSignedNotice] = useState<string | null>(null)
  const [humanfileSignFallback, setHumanfileSignFallback] = useState<{
    message: string
    manualCommand: string
  } | null>(null)

  const handleTrustSigned = (resp: TrustSignResult) => {
    setHumanfileSignFallback(null)
    setHumanfileSignedNotice(resp.message || 'HUMANFILE signed and verified.')
    onTrustSigned?.()
    onRecheck?.()
    api
      .get<{ google_oauth_available?: boolean; google_connected?: boolean }>('/secrets/key-status')
      .then((data) => {
        setGoogleOAuthAvailable(data.google_oauth_available ?? false)
        setGoogleConnected(data.google_connected ?? false)
      })
      .catch(() => {})
  }
  type AtlassianProductInfo = { connected?: boolean; site?: string; method?: string | null; authenticated_today?: boolean }
  type AtlassianProducts = { jira?: AtlassianProductInfo; confluence?: AtlassianProductInfo }
  const [atlassianConnected, setAtlassianConnected] = useState<boolean | null>(null)
  const [atlassianProducts, setAtlassianProducts] = useState<AtlassianProducts | null>(null)

  type WorkspaceStatus = {
    configured?: boolean
    needs_folder_choice?: boolean
    workspace_root?: string | null
    suggested_default?: string
  }
  type OnboardingProviderSummary = {
    id: string
    name: string
    status: 'ready' | 'needs_sign_in' | 'install_required'
    detected_path?: string | null
    plain_status: string
    action_label: string
  }
  const [workspaceNeedsChoice, setWorkspaceNeedsChoice] = useState(false)
  const [workspacePath, setWorkspacePath] = useState('')
  const [workspaceCreateMissing, setWorkspaceCreateMissing] = useState(true)
  const [workspaceSaving, setWorkspaceSaving] = useState(false)
  const [workspaceError, setWorkspaceError] = useState<string | null>(null)
  const [workspaceSavedPath, setWorkspaceSavedPath] = useState<string | null>(null)
  const [threeProviders, setThreeProviders] = useState<OnboardingProviderSummary[]>([])

  const loadOnboardingProviders = useCallback(() => {
    api.get<{ providers?: OnboardingProviderSummary[] }>('/onboarding/providers')
      .then((data) => {
        if (Array.isArray(data?.providers) && data.providers.length > 0) {
          setThreeProviders(data.providers)
        }
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    api.get<WorkspaceStatus>('/onboarding/workspace')
      .then((data) => {
        if (data?.needs_folder_choice === true) {
          setWorkspaceNeedsChoice(true)
          setWorkspacePath(data.suggested_default || '')
        } else {
          setWorkspaceNeedsChoice(false)
        }
      })
      .catch(() => {})
    loadOnboardingProviders()
  }, [loadOnboardingProviders])

  const handleSaveWorkspace = async () => {
    setWorkspaceSaving(true)
    setWorkspaceError(null)
    try {
      const resp = await api.post<{ workspace_root?: string }>('/onboarding/workspace', {
        path: workspacePath.trim(),
        create_if_missing: workspaceCreateMissing,
      })
      setWorkspaceSavedPath(resp?.workspace_root || workspacePath.trim())
      setWorkspaceNeedsChoice(false)
    } catch (err: unknown) {
      const detail = err instanceof ApiError
        ? (typeof err.response.data.detail === 'string' ? err.response.data.detail : '')
        : err instanceof Error
          ? err.message
          : ''
      setWorkspaceError(detail || 'Could not save that folder. Please check the path and try again.')
    } finally {
      setWorkspaceSaving(false)
    }
  }

  const handleProviderSummaryAction = (providerId: string) => {
    if (providerId === 'claude') {
      onSelectProvider('Anthropic')
    } else if (providerId === 'gemini') {
      onSelectProvider('Google Gemini')
    } else if (providerId === 'codex') {
      window.open('https://developers.openai.com/codex/cli', '_blank')
    }
  }

  useEffect(() => {
    api.get<{ google_oauth_available?: boolean; google_connected?: boolean }>('/secrets/key-status')
      .then((data) => {
        setGoogleOAuthAvailable(data.google_oauth_available ?? false)
        setGoogleConnected(data.google_connected ?? false)
      })
      .catch((e) => reportError('key status check failed', e))
  }, [])

  useEffect(() => {
    if (!enterpriseEnabled) return
    api.get<{ connected?: boolean; products?: AtlassianProducts }>('/atlassian/status')
      .then((data) => {
        setAtlassianConnected(data.connected ?? false)
        setAtlassianProducts(data.products ?? null)
      })
      .catch(() => setAtlassianConnected(false))
  }, [enterpriseEnabled])

  const providers = [
    { name: 'Anthropic', label: 'Anthropic (Claude)' },
    { name: 'Google Gemini', label: 'Google (Gemini)' },
  ]

  const sectionDivider = `text-xs font-semibold uppercase tracking-wider mb-3 pb-1 border-b ${darkMode ? 'text-slate-500 border-slate-800' : 'text-slate-400 border-gray-200'}`

  // →2611: show one line per product when Jira and Confluence live on different
  // sites or only one of them is set up. When both share one site (or the
  // backend sends no per-product detail), keep the single combined badge.
  const atlassianJira = atlassianProducts?.jira
  const atlassianConfluence = atlassianProducts?.confluence
  const atlassianOneSite = Boolean(
    atlassianJira?.connected && atlassianConfluence?.connected && atlassianJira.site === atlassianConfluence.site,
  )
  const atlassianShowPerProduct =
    Boolean(atlassianJira?.connected || atlassianConfluence?.connected) && !atlassianOneSite

  return (
    <div data-testid="step-connect">
      <h2 className="text-2xl font-bold mb-2">Connect your providers</h2>
      {detectedProvider && (
        <div
          className="inline-flex items-center gap-1.5 mb-4 px-3 py-1.5 rounded-full text-sm font-medium bg-green-500/15 text-green-400 border border-green-500/30"
          data-testid="already-connected-badge"
        >
          <span>Already connected: {detectedProvider}</span>
        </div>
      )}
      {humanfileSignedNotice && humanfileValid !== false && (
        <div
          className="mb-4 p-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-left"
          data-testid="humanfile-trust-verified"
        >
          <div className="flex items-center gap-2 text-xs font-medium text-emerald-600 dark:text-emerald-400">
            <Icon name="verified_user" size={16} />
            <span>{humanfileSignedNotice}</span>
          </div>
        </div>
      )}
      {humanfileValid === false && (
        <div
          className="mb-4 p-3 rounded-lg border border-amber-500/40 bg-amber-500/10 text-left"
          data-testid="humanfile-trust-warning"
        >
          <div className="flex items-start gap-2">
            <Icon name="warning" size={18} className="text-amber-500 shrink-0 mt-0.5" />
            <div className="min-w-0 flex-1">
              <p className="text-xs font-semibold text-amber-600 dark:text-amber-400 mb-1">
                Security file needs your approval again
              </p>
              <p className={`text-xs mb-2 ${subtextCls}`}>
                {humanfileWarning || 'Your permissions file changed since you last approved it, so saved keys are paused until you approve it again.'}
              </p>
              <p className={`text-xs font-mono mb-2 ${subtextCls}`}>
                Or run in your terminal: ostk trust sign --humanfile
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setTrustModalOpen(true)}
                  style={{ backgroundColor: 'var(--color-accent)' }}
                  className="px-3 py-1 rounded-md text-xs font-medium text-white hover:opacity-90 transition-opacity"
                  data-testid="resign-humanfile-trust"
                >
                  Re-sign HUMANFILE
                </button>
                <button
                  type="button"
                  onClick={() => onRecheck?.()}
                  className="px-3 py-1 rounded-md text-xs font-medium bg-amber-600 hover:bg-amber-500 text-white transition-colors"
                  data-testid="recheck-humanfile-trust"
                >
                  Re-check signature
                </button>
              </div>
              {humanfileSignFallback && (
                <div
                  data-testid="humanfile-sign-fallback"
                  style={{
                    backgroundColor: 'var(--color-surface, var(--theme-surface))',
                    borderColor: 'var(--color-border, var(--theme-border))',
                  }}
                  className="mt-2.5 rounded-md border p-2.5 text-xs"
                >
                  <p className="mb-1 text-amber-700 dark:text-amber-300">
                    {humanfileSignFallback.message}
                  </p>
                  <code className="block font-mono text-[11px] opacity-90">
                    {humanfileSignFallback.manualCommand}
                  </code>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
      <TrustSignModal
        open={trustModalOpen}
        onClose={() => setTrustModalOpen(false)}
        warning={humanfileWarning}
        onSigned={handleTrustSigned}
        onFailed={(failure) => setHumanfileSignFallback(failure)}
      />
      <p className={`${subtextCls} mb-3`}>
        Pick how you want to talk to your AI. You can change this anytime in Settings.
      </p>
      <p
        className={`text-xs mb-6 px-3 py-2 rounded-lg ${darkMode ? 'bg-slate-800/60 text-slate-300' : 'bg-blue-50 text-slate-600'}`}
        data-testid="connect-reassurance"
      >
        yourOS runs on your computer and uses your existing AI logins. It does not
        change, replace, or sign into anything you already use.{' '}
        <a
          href="/privacy"
          className="underline opacity-70 hover:opacity-100"
          data-testid="connect-privacy-link"
        >
          Privacy details
        </a>
      </p>

      {/* First-run workspace folder selector (shown only when no project folder is configured) */}
      {workspaceSavedPath && (
        <div
          className="mb-5 flex items-center gap-2 px-3 py-2 rounded-lg bg-green-500/10 border border-green-500/30 text-green-400 text-sm"
          data-testid="workspace-saved-banner"
        >
          <Icon name="check_circle" size={16} />
          <span>Project folder saved: {workspaceSavedPath}</span>
        </div>
      )}
      {workspaceNeedsChoice && (
        <div
          className={`mb-5 p-4 rounded-xl border ${darkMode ? 'border-slate-700 bg-slate-800/50' : 'border-gray-200 bg-gray-50'}`}
          data-testid="workspace-folder-card"
        >
          <p className={sectionDivider}>Choose your project folder</p>
          <p className={`text-xs mb-3 ${subtextCls}`}>
            Pick a folder on your computer where yourOS should keep project files. You can change this later in Settings.
          </p>
          <div className="flex gap-2 mb-2">
            <input
              type="text"
              value={workspacePath}
              onChange={(e) => {
                setWorkspacePath(e.target.value)
                if (workspaceError) setWorkspaceError(null)
              }}
              placeholder={exampleProjectsPlaceholder()}
              className={`flex-1 border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
              data-testid="workspace-folder-input"
            />
            <button
              type="button"
              onClick={handleSaveWorkspace}
              disabled={workspaceSaving}
              className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded-lg text-sm font-medium text-white transition-colors whitespace-nowrap"
              data-testid="workspace-save-button"
            >
              {workspaceSaving ? 'Saving...' : 'Save folder'}
            </button>
          </div>
          <label className={`flex items-center gap-2 text-xs cursor-pointer select-none ${subtextCls}`}>
            <input
              type="checkbox"
              checked={workspaceCreateMissing}
              onChange={(e) => setWorkspaceCreateMissing(e.target.checked)}
              data-testid="workspace-create-if-missing"
            />
            <span>Create this folder if it does not exist yet</span>
          </label>
          {workspaceError && (
            <p className="text-xs text-red-400 mt-2" data-testid="workspace-folder-error">
              {workspaceError}
            </p>
          )}
        </div>
      )}

      {/* Guided 3-provider readiness summary (Claude, Gemini, Codex) */}
      {threeProviders.length > 0 && (
        <div
          className={`mb-5 p-4 rounded-xl border ${darkMode ? 'border-slate-700 bg-slate-800/40' : 'border-gray-200 bg-white'}`}
          data-testid="onboarding-providers-summary"
        >
          <p className={sectionDivider}>Connect your AI tools</p>
          <p className={`text-xs mb-3 ${subtextCls}`} data-testid="providers-minimum-note">
            You only need one connected AI tool to get started.
          </p>
          <div className="space-y-2">
            {threeProviders.map((prov) => {
              const badgeCls = prov.status === 'ready'
                ? 'bg-green-500/15 text-green-400 border-green-500/30'
                : prov.status === 'needs_sign_in'
                  ? 'bg-amber-500/15 text-amber-500 border-amber-500/30'
                  : darkMode
                    ? 'bg-slate-800 text-slate-300 border-slate-700'
                    : 'bg-gray-100 text-slate-600 border-gray-200'
              return (
                <div
                  key={prov.id}
                  data-testid={`provider-summary-${prov.id}`}
                  className={`flex items-center justify-between gap-3 px-3 py-2 rounded-lg border ${darkMode ? 'border-slate-700/70 bg-slate-900/40' : 'border-gray-200 bg-gray-50/70'}`}
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{prov.name}</p>
                    <span className={`inline-block mt-0.5 px-2 py-0.5 text-[11px] font-medium rounded-full border ${badgeCls}`}>
                      {prov.plain_status}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleProviderSummaryAction(prov.id)}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors whitespace-nowrap ${
                      darkMode
                        ? 'border-slate-600 text-slate-200 hover:border-blue-500'
                        : 'border-gray-300 text-slate-700 hover:border-blue-500'
                    }`}
                    data-testid={`provider-summary-action-${prov.id}`}
                  >
                    {prov.action_label}
                  </button>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* Which AI runs your chat */}
      <div className="mb-5">
        <p className={sectionDivider}>Which AI runs your chat</p>

        {/* Provider selector — keep both tabs for switching */}
        <div className="grid grid-cols-2 gap-3 mb-3">
          {providers.map((p) => {
            const isSelected = selectedProvider === p.name
            return (
              <button
                key={p.name}
                onClick={() => onSelectProvider(p.name)}
                className={`p-3 rounded-lg border-2 text-center transition-colors ${
                  isSelected
                    ? 'border-blue-500 bg-blue-500/10'
                    : darkMode
                      ? 'border-slate-700 bg-slate-800/50 hover:border-slate-600'
                      : 'border-gray-200 bg-white hover:border-gray-300'
                }`}
                data-testid={`provider-${p.name}`}
              >
                <p className="text-sm font-medium">{p.label}</p>
                {isSelected && (
                  <span className="text-xs text-blue-400 font-medium">Selected</span>
                )}
              </button>
            )
          })}
        </div>

        {selectedProvider === 'Anthropic' && detectedAnthropic && (
          <div
            data-testid="anthropic-connected-status"
            className="flex items-center gap-2 px-3 py-2 rounded-lg bg-green-500/10 border border-green-500/30 text-green-400 text-sm"
          >
            <Icon name="check_circle" size={16} />
            <span>Connected via {detectedAnthropic}. No key needed.</span>
          </div>
        )}
        {selectedProvider === 'Anthropic' && detectLoading && !detectedAnthropic && (
          <p
            data-testid="anthropic-detect-loading"
            className={`text-xs ${subtextCls}`}
          >
            Checking for a detected provider...
          </p>
        )}
        {selectedProvider === 'Anthropic' && detectError && !detectedAnthropic && !detectLoading && (
          <p
            data-testid="anthropic-detect-error"
            className="text-xs text-red-400"
          >
            Could not check for a connected provider. You can paste a key below or skip and connect later.
          </p>
        )}
        {selectedProvider === 'Anthropic' && !detectLoading && !detectedAnthropic && (
          <>
            {/* Primary: the Claude plan they already pay for, no key */}
            <div
              className={`p-3 mb-3 rounded-lg border ${darkMode ? 'border-slate-700 bg-slate-800/40' : 'border-gray-200 bg-gray-50'}`}
              data-testid="use-claude-subscription"
            >
              <p className="text-sm font-semibold mb-1">Use your Claude subscription</p>
              <p className={`text-xs mb-3 ${subtextCls}`}>
                This is the same Claude plan you already pay for. yourOS uses it through
                Claude Code, the official Claude app you sign in to yourself. It's free on
                your plan, with no key to paste.
              </p>
              <button
                onClick={() => window.open('https://www.anthropic.com/claude-code', '_blank')}
                className={`w-full mb-2 px-4 py-2.5 border rounded-lg text-sm font-medium transition-colors flex items-center gap-2 ${
                  darkMode
                    ? 'bg-slate-800 border-slate-700 text-white hover:border-blue-500'
                    : 'bg-white border-gray-300 text-slate-900 hover:border-blue-500'
                }`}
                data-testid="install-claude-code"
              >
                <Icon name="open_in_new" size={18} />
                Don't have Claude Code yet? Install it and sign in
              </button>
              <button
                onClick={() => onRecheck?.()}
                className="w-full px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors"
                data-testid="recheck-subscription"
              >
                I've signed in, check again
              </button>
            </div>

            {/* Secondary, advanced: pay-as-you-go API key */}
            <div data-testid="pay-as-you-go-key">
              <p className={`text-xs font-semibold uppercase tracking-wider mb-2 ${subtextCls}`}>
                Or pay as you go with an API key (advanced)
              </p>
              <button
                onClick={() => window.open('https://console.anthropic.com/settings/keys', '_blank')}
                className={`w-full mb-3 px-4 py-2.5 border rounded-lg text-sm font-medium transition-colors flex items-center gap-2 ${
                  darkMode
                    ? 'bg-slate-800 border-slate-700 text-white hover:border-blue-500'
                    : 'bg-white border-gray-300 text-slate-900 hover:border-blue-500'
                }`}
                data-testid="connect-anthropic"
              >
                <Icon name="open_in_new" size={18} />
                Get a pay-as-you-go API key
              </button>
              <div className="flex gap-2">
                <input
                  type="password"
                  value={apiKey}
                  onChange={(e) => onApiKeyChange(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') { onSaveKey(); onNext(); } }}
                  placeholder="Paste API key (sk-ant-xxxx...)"
                  className={`flex-1 border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
                  data-testid="api-key-input"
                />
                <button
                  onClick={onSaveKey}
                  className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors whitespace-nowrap"
                  data-testid="save-key-button"
                >
                  {keySaved ? 'Saved!' : 'Save'}
                </button>
              </div>
              <p className={`text-xs mt-2 ${subtextCls}`}>
                You can skip this step and connect later in Settings.
              </p>
            </div>
          </>
        )}

        {/* Gemini: two paths, visually separated */}
        {selectedProvider === 'Google Gemini' && (
          <div className="mt-3 space-y-3">

            {/* Card A: AI Studio key (personal, chat only) */}
            <div
              className={`p-3 rounded-lg border ${darkMode ? 'border-slate-700 bg-slate-800/40' : 'border-gray-200 bg-gray-50'}`}
              data-testid="gemini-aistudio-card"
            >
              <p className={`text-xs font-semibold mb-2 ${subtextCls}`} data-testid="gemini-aistudio-heading">
                AI Studio key <span className="font-normal opacity-70">(personal, chat only)</span>
              </p>
              {detectedGemini === 'Gemini' ? (
                <div className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-sm font-medium bg-green-500/15 text-green-400 border border-green-500/30" data-testid="aistudio-key-saved">
                  <span>Key already saved</span>
                </div>
              ) : (
              <div className="flex gap-2">
                <input
                  type="password"
                  value={apiKey}
                  onChange={(e) => onApiKeyChange(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') { onSaveKey(); onNext(); } }}
                  placeholder="Paste API key (AIzaSy...)"
                  className={`flex-1 border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
                  data-testid="api-key-input"
                />
                <button
                  onClick={onSaveKey}
                  className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors whitespace-nowrap"
                  data-testid="save-key-button"
                >
                  {keySaved ? 'Saved!' : 'Save'}
                </button>
              </div>
              )}
              <p className={`text-xs mt-2 ${subtextCls}`}>
                Get a free key at{' '}
                <a
                  href="https://aistudio.google.com/apikey"
                  target="_blank"
                  rel="noreferrer"
                  className={`underline ${darkMode ? 'text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                >
                  Google AI Studio
                </a>
                . Works with your personal Google account. Skip this and connect later in Settings if you prefer.
              </p>
            </div>

            {/* Card B: Google Cloud (Vertex AI) */}
            {googleOAuthAvailable ? (
              <div
                className={`p-3 rounded-lg border ${darkMode ? 'border-slate-700 bg-slate-800/40' : 'border-gray-200 bg-gray-50'}`}
                data-testid="gemini-vertex-card"
              >
                <p className={`text-xs font-semibold mb-2 ${subtextCls}`} data-testid="gemini-vertex-heading">
                  Google Cloud (Vertex AI)
                </p>
                {vertexAiSignedIn && detectedGemini !== 'Vertex AI' && (
                  <div data-testid="vertex-signed-in-no-project" className={`mb-2 text-xs p-2 rounded ${darkMode ? 'bg-slate-700' : 'bg-amber-50 border border-amber-100'}`}>
                    <p className="font-medium mb-1">Signed in to Google Cloud. Pick a project to finish.</p>
                    <p className="mb-1">In your terminal, run:</p>
                    <code className={`block px-2 py-1 rounded font-mono ${darkMode ? 'bg-slate-600' : 'bg-gray-100'}`}>gcloud config set project YOUR_PROJECT_ID</code>
                    <p className="mt-1 opacity-75">Then refresh to continue.</p>
                  </div>
                )}
                <button
                  onClick={async () => {
                    await api.patch('/settings', { onboarding_step: stepIndex }).catch(() => {})
                    window.open('/api/auth/google', '_self')
                  }}
                  className={`w-full mb-2 px-4 py-2.5 border rounded-lg text-sm font-medium transition-colors flex items-center gap-2 ${
                    darkMode
                      ? 'bg-slate-800 border-slate-700 text-white hover:border-blue-500'
                      : 'bg-white border-gray-300 text-slate-900 hover:border-blue-500'
                  }`}
                  data-testid="vertex-oauth-connect"
                >
                  <Icon name="login" size={18} />
                  Connect via Google Cloud (Vertex AI)
                </button>
                <div className={`text-xs space-y-1 ${subtextCls}`}>
                  <p>
                    Uses your{' '}
                    <a
                      href="https://console.cloud.google.com/"
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`underline ${darkMode ? 'text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                    >
                      Google Cloud project
                    </a>
                    . One-time setup:
                  </p>
                  <ol className="list-decimal ml-4 space-y-0.5">
                    <li>
                      Enable{' '}
                      <a
                        href="https://console.cloud.google.com/apis/library/generativelanguage.googleapis.com"
                        target="_blank"
                        rel="noopener noreferrer"
                        className={`underline ${darkMode ? 'text-blue-300 hover:text-blue-200' : 'text-blue-600 hover:text-blue-700'}`}
                      >
                        "Gemini API"
                      </a>{' '}
                      (formerly Generative Language API) in the API library.
                    </li>
                    <li>Open Credentials, click Create credentials, then API key.</li>
                    <li>Open the key, set API restrictions to "Gemini API".</li>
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
                </div>
              </div>
            ) : (
              <p className={`text-xs ${subtextCls}`}>
                Google sign-in is not configured. To use Vertex AI, set it up in Settings.
              </p>
            )}

          </div>
        )}
      </div>

      {/* ── Connect your Google apps (optional) ─────────────── */}
      <div className="mb-5">
        <p className={sectionDivider}>Connect your Google apps (optional)</p>
        {googleConnected ? (
          <div
            data-testid="google-already-connected"
            className="flex items-center gap-2 px-3 py-2 rounded-lg bg-green-500/10 border border-green-500/30 text-green-400 text-sm"
          >
            <Icon name="check_circle" size={16} />
            <span>Already connected</span>
          </div>
        ) : (
          <>
            <p className={`text-xs mt-1 mb-3 ${subtextCls}`}>
              This connects Drive, Calendar, and Gmail. It does not change which AI runs your chat.
            </p>
            <GoogleAccountSetupCard darkMode={darkMode} subtextCls={subtextCls} stepIndex={stepIndex} />
          </>
        )}
      </div>

      {/* Enterprise only: Atlassian (Jira and Confluence) */}
      {enterpriseEnabled && (
        <div className="mb-2">
          <p className={sectionDivider}>Atlassian</p>
          {atlassianConnected === null ? (
            <p className={`text-xs ${subtextCls} mt-2`}>Checking connection…</p>
          ) : atlassianShowPerProduct ? (
            <div data-testid="atlassian-product-status" className="mt-2 space-y-1.5">
              {([['jira', 'Jira'], ['confluence', 'Confluence']] as const).map(([key, label]) => {
                const product = key === 'jira' ? atlassianJira : atlassianConfluence
                return product?.connected ? (
                  <div
                    key={key}
                    data-testid={`atlassian-product-${key}`}
                    className="flex items-center gap-1.5 w-fit px-3 py-1.5 rounded-full text-sm font-medium bg-green-500/15 text-green-400 border border-green-500/30"
                  >
                    <span>Connected: {label}{product.site ? ` (${product.site})` : ''}</span>
                  </div>
                ) : (
                  <div
                    key={key}
                    data-testid={`atlassian-product-${key}`}
                    className={`flex items-center gap-1.5 w-fit px-3 py-1.5 rounded-full text-sm font-medium border ${darkMode ? 'border-slate-700 text-slate-400' : 'border-gray-300 text-slate-500'}`}
                  >
                    <span>{label}: not connected yet{product?.site ? ` (${product.site})` : ''}</span>
                  </div>
                )
              })}
            </div>
          ) : atlassianConnected ? (
            <div
              data-testid="atlassian-already-connected"
              className="inline-flex items-center gap-1.5 mt-2 px-3 py-1.5 rounded-full text-sm font-medium bg-green-500/15 text-green-400 border border-green-500/30"
            >
              <span>Already connected: Atlassian</span>
            </div>
          ) : (
            <AtlassianSetupCard darkMode={darkMode} inputCls={inputCls} subtextCls={subtextCls} stepIndex={stepIndex} />
          )}
        </div>
      )}

      {/* ── GitHub ────────────────────────────────────────── */}
      <GithubSetupCard darkMode={darkMode} inputCls={inputCls} subtextCls={subtextCls} stepIndex={stepIndex} sectionDivider={sectionDivider} />
    </div>
  )
}

export function AtlassianSetupCard({
  darkMode,
  inputCls,
  subtextCls,
  stepIndex,
}: {
  darkMode: boolean
  inputCls: string
  subtextCls: string
  stepIndex?: number
}) {
  const [connected, setConnected] = useState<boolean | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [site, setSite] = useState('')
  const [email, setEmail] = useState('')
  const [token, setToken] = useState('')
  const [separateConfluence, setSeparateConfluence] = useState(false)
  const [confluenceSite, setConfluenceSite] = useState('')
  const [status, setStatus] = useState<'idle' | 'connecting' | 'done' | 'error'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [oauthAvailable, setOauthAvailable] = useState(false)
  const [forceTokenForm, setForceTokenForm] = useState(false)

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    if (params.get('atlassian_connected') === 'true') {
      window.history.replaceState({}, '', '/')
    }
    api.get<{ connected: boolean }>('/atlassian/status')
      .then((data) => setConnected(data.connected))
      .catch(() => setConnected(false))
  }, [])

  const handleExpand = () => {
    setExpanded(true)
    api.get<{ site?: string; email?: string; oauth_available?: boolean }>('/atlassian/defaults')
      .then((data) => {
        if (data.site) setSite(data.site)
        if (data.oauth_available) setOauthAvailable(true)
      })
      .catch((e) => reportError('load atlassian defaults failed', e))
  }

  const handleConnect = () => {
    setStatus('connecting')
    setError(null)
    const payload = separateConfluence
      ? { jira_site: site, confluence_site: confluenceSite, email, api_token: token }
      : { site, email, api_token: token }
    api.post('/atlassian/connect', payload)
      .then(() => setStatus('done'))
      .catch((e: Error) => {
        setStatus('error')
        setError(e?.message ?? 'Connection failed')
      })
  }

  if (connected === null || connected === true) return null

  const cardBase = `mt-4 p-3 rounded-lg border ${darkMode ? 'border-slate-700' : 'border-gray-200'}`

  if (!expanded) {
    return (
      <div data-testid="onboarding-atlassian-card" className={cardBase}>
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium">Connect Jira & Confluence (optional)</p>
          <button
            onClick={handleExpand}
            className="text-xs text-blue-500 hover:text-blue-400"
            data-testid="onboarding-atlassian-setup"
          >
            Set up
          </button>
        </div>
      </div>
    )
  }

  if (oauthAvailable && !forceTokenForm) {
    return (
      <div data-testid="onboarding-atlassian-card" className={cardBase}>
        <p className="text-sm font-semibold mb-3">Connect Jira & Confluence (optional)</p>
        <div className="space-y-2 mb-3">
          <input
            type="text"
            value={site}
            onChange={(e) => setSite(e.target.value)}
            placeholder={separateConfluence ? "Jira site, e.g. https://company.atlassian.net" : "https://company.atlassian.net"}
            className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
            data-testid="onboarding-atlassian-site"
          />
          <p className={`text-xs ${subtextCls}`}>
            One connection usually covers both Jira and Confluence.
          </p>
          <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
            <input
              type="checkbox"
              checked={separateConfluence}
              onChange={(e) => setSeparateConfluence(e.target.checked)}
              data-testid="onboarding-atlassian-separate-confluence"
            />
            <span>Confluence is on a different site</span>
          </label>
          {separateConfluence && (
            <input
              type="text"
              value={confluenceSite}
              onChange={(e) => setConfluenceSite(e.target.value)}
              placeholder="Confluence site, e.g. https://wiki.company.com"
              className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
              data-testid="onboarding-atlassian-confluence-site"
            />
          )}
        </div>
        <p className={`text-xs mb-3 ${subtextCls}`}>
          Atlassian will ask for your permission, then bring you back here.
        </p>
        <div className="flex items-center gap-3">
          <button
            onClick={async () => {
              if (stepIndex !== undefined) {
                await api.patch('/settings', { onboarding_step: stepIndex }).catch(() => {})
              }
              const params = new URLSearchParams()
              if (site) params.set('jira_site', site)
              if (separateConfluence && confluenceSite) params.set('confluence_site', confluenceSite)
              const qs = params.toString()
              window.location.href = `/api/atlassian/auth${qs ? `?${qs}` : ''}`
            }}
            className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors"
            data-testid="onboarding-atlassian-oauth"
          >
            Connect Atlassian
          </button>
          <button
            onClick={() => setForceTokenForm(true)}
            className={`text-xs underline ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-atlassian-use-token"
          >
            Use a token instead
          </button>
          <button
            onClick={() => setExpanded(false)}
            className={`text-sm ml-auto ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-atlassian-skip"
          >
            Skip for now
          </button>
        </div>
      </div>
    )
  }

  return (
    <div data-testid="onboarding-atlassian-card" className={cardBase}>
      <p className="text-sm font-semibold mb-3">Connect Jira & Confluence (optional)</p>
      <div className="space-y-2">
        <input
          type="text"
          value={site}
          onChange={(e) => setSite(e.target.value)}
          placeholder={separateConfluence ? "Jira site, e.g. https://company.atlassian.net" : "https://company.atlassian.net"}
          className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
          data-testid="onboarding-atlassian-site"
        />
        <p className={`text-xs ${subtextCls}`}>
          One connection usually covers both Jira and Confluence.
        </p>
        <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
          <input
            type="checkbox"
            checked={separateConfluence}
            onChange={(e) => setSeparateConfluence(e.target.checked)}
            data-testid="onboarding-atlassian-separate-confluence"
          />
          <span>Confluence is on a different site</span>
        </label>
        {separateConfluence && (
          <input
            type="text"
            value={confluenceSite}
            onChange={(e) => setConfluenceSite(e.target.value)}
            placeholder="Confluence site, e.g. https://wiki.company.com"
            className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
            data-testid="onboarding-atlassian-confluence-site"
          />
        )}
        <input
          type="text"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="Email"
          className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
          data-testid="onboarding-atlassian-email"
        />
        <div>
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="API token"
            className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
            data-testid="onboarding-atlassian-token"
          />
          <p className={`text-xs mt-1 ${subtextCls}`}>
            <a
              href="https://id.atlassian.com/manage-profile/security/api-tokens"
              target="_blank"
              rel="noreferrer"
              className="underline"
            >
              Get a token at id.atlassian.com
            </a>
          </p>
        </div>
        {error && <p className="text-xs text-red-500">{error}</p>}
        <div className="flex items-center gap-3 pt-1">
          <button
            onClick={handleConnect}
            disabled={status === 'connecting' || status === 'done'}
            className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded-lg text-sm font-medium text-white transition-colors"
            data-testid="onboarding-atlassian-connect"
          >
            {status === 'done' ? 'Connected!' : status === 'connecting' ? 'Connecting...' : 'Connect Jira & Confluence'}
          </button>
          <button
            onClick={() => setExpanded(false)}
            className={`text-sm ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-atlassian-skip"
          >
            Skip for now
          </button>
          {oauthAvailable && (
            <button
              onClick={() => setForceTokenForm(false)}
              className={`text-xs underline ${subtextCls} hover:opacity-80 ml-auto`}
              data-testid="onboarding-atlassian-use-oauth"
            >
              Use OAuth instead
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export function GithubSetupCard({
  darkMode,
  inputCls,
  subtextCls,
  stepIndex,
  sectionDivider,
}: {
  darkMode: boolean
  inputCls: string
  subtextCls: string
  stepIndex?: number
  sectionDivider?: string
}) {
  const [connected, setConnected] = useState<boolean | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [ownerRepo, setOwnerRepo] = useState('')
  const [token, setToken] = useState('')
  const [status, setStatus] = useState<'idle' | 'connecting' | 'done' | 'error'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [oauthAvailable, setOauthAvailable] = useState(false)
  const [forceTokenForm, setForceTokenForm] = useState(false)

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    if (params.get('oauth_connected') === 'true') {
      window.history.replaceState({}, '', '/')
    }
    api.get<{ connected: boolean }>('/github/status')
      .then((data) => setConnected(data.connected))
      .catch(() => setConnected(false))
    api.get<{ oauth_available?: boolean }>('/github/defaults')
      .then((data) => setOauthAvailable(Boolean(data.oauth_available)))
      .catch(() => setOauthAvailable(false))
  }, [])

  const handleConnect = () => {
    setStatus('connecting')
    setError(null)
    api.post('/github/connect', { repo: ownerRepo, token })
      .then(() => { setStatus('done'); setConnected(true) })
      .catch((e: Error) => {
        setStatus('error')
        setError(e?.message ?? 'Connection failed')
      })
  }

  if (connected === null || connected === true) return null

  const cardBase = `mt-4 p-3 rounded-lg border ${darkMode ? 'border-slate-700' : 'border-gray-200'}`
  const header = sectionDivider ? <p className={sectionDivider}>GitHub</p> : null

  if (!expanded) {
    return (
      <>
        {header}
      <div data-testid="onboarding-github-card" className={cardBase}>
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium">Connect GitHub (optional)</p>
          <button
            onClick={() => setExpanded(true)}
            className="text-xs text-blue-500 hover:text-blue-400"
            data-testid="onboarding-github-setup"
          >
            Set up
          </button>
        </div>
      </div>
      </>
    )
  }

  if (oauthAvailable && !forceTokenForm) {
    return (
      <>
        {header}
      <div data-testid="onboarding-github-card" className={cardBase}>
        <p className="text-sm font-semibold mb-3">Connect GitHub (optional)</p>
        <p className={`text-xs mb-3 ${subtextCls}`}>
          One click. GitHub will ask for your permission, then you'll pick which repo to track.
        </p>
        <div className="flex items-center gap-3">
          <button
            onClick={async () => {
              if (stepIndex !== undefined) {
                await api.patch('/settings', { onboarding_step: stepIndex }).catch(() => {})
              }
              window.location.href = '/api/github/auth'
            }}
            className="px-4 py-2 bg-blue-600 hover:bg-blue-500 rounded-lg text-sm font-medium text-white transition-colors"
            data-testid="onboarding-github-oauth"
          >
            Connect GitHub
          </button>
          <button
            onClick={() => setForceTokenForm(true)}
            className={`text-xs underline ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-github-use-token"
          >
            Use a token instead
          </button>
          <button
            onClick={() => setExpanded(false)}
            className={`text-sm ml-auto ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-github-skip"
          >
            Skip for now
          </button>
        </div>
      </div>
      </>
    )
  }

  return (
    <>
      {header}
    <div data-testid="onboarding-github-card" className={cardBase}>
      <p className="text-sm font-semibold mb-3">Connect GitHub (optional)</p>
      <div className="space-y-2">
        <p className={`text-xs ${subtextCls}`}>
          <a
            href="https://github.com/settings/tokens/new?scopes=repo,read:user&description=yourOS"
            target="_blank"
            rel="noreferrer"
            className="underline"
          >
            Create a GitHub token
          </a>
        </p>
        <input
          type="text"
          value={ownerRepo}
          onChange={(e) => setOwnerRepo(e.target.value)}
          placeholder="owner/repo (e.g. acme/website)"
          className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
          data-testid="onboarding-github-repo"
        />
        <input
          type="password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder="Personal access token"
          className={`w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500 transition-colors ${inputCls}`}
          data-testid="onboarding-github-token"
        />
        {error && <p className="text-xs text-red-500">{error}</p>}
        <div className="flex items-center gap-3 pt-1">
          <button
            onClick={handleConnect}
            disabled={status === 'connecting' || status === 'done'}
            className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded-lg text-sm font-medium text-white transition-colors"
            data-testid="onboarding-github-connect"
          >
            {status === 'done' ? 'Connected!' : status === 'connecting' ? 'Connecting...' : 'Connect GitHub'}
          </button>
          <button
            onClick={() => setExpanded(false)}
            className={`text-sm ${subtextCls} hover:opacity-80`}
            data-testid="onboarding-github-skip"
          >
            Skip for now
          </button>
        </div>
      </div>
    </div>
    </>
  )
}



