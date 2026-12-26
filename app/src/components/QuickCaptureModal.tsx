import { useCallback, useEffect, useRef, useState } from 'react'
import Icon from './Icon'
import { api } from '../lib/api'

export type CaptureKind = 'task' | 'reminder' | 'memory'
export type TaskPriority = 'P0' | 'P1' | 'P2' | 'P3'
export type MemorySection = 'Preferences' | 'Facts'

export interface CaptureClassifyResponse {
  kind?: CaptureKind
  text?: string
  title?: string
  clean_text?: string
  priority?: TaskPriority | null
  section?: string | null
  fire_at_utc?: string | null
  fire_at_local?: string | null
  time_label?: string | null
  has_time?: boolean
  repo_path?: string | null
  repo_name?: string | null
  confidence?: number | 'high' | 'medium' | string
  redacted_secrets?: boolean
  reason?: string
}

export interface CaptureCommitResponse {
  ok?: boolean
  kind?: CaptureKind
  id?: string
  message?: string
}

export interface QuickCaptureInitialContext {
  url?: string
  appName?: string
  windowTitle?: string
  repoPath?: string
  repoName?: string
}

export interface QuickCaptureModalProps {
  open: boolean
  onClose: () => void
  initialText?: string
  initialUrl?: string
  initialAppName?: string
  initialRepo?: string
  initialContext?: QuickCaptureInitialContext
  onSaved?: (result: CaptureCommitResponse) => void
}

const KIND_OPTIONS: Array<{
  value: CaptureKind
  label: string
  icon: string
}> = [
  { value: 'task', label: 'Task', icon: 'task_alt' },
  { value: 'reminder', label: 'Reminder', icon: 'alarm' },
  { value: 'memory', label: 'Memory', icon: 'psychology' },
]

const PRIORITIES: TaskPriority[] = ['P0', 'P1', 'P2', 'P3']
const MEMORY_SECTIONS: MemorySection[] = ['Preferences', 'Facts']

const CONFIRMATION_COPY: Record<CaptureKind, string> = {
  task: 'Saved to Tasks',
  reminder: 'Reminder set',
  memory: 'Saved to Memory',
}

const CLASSIFY_DEBOUNCE_MS = 300
const HOLD_THRESHOLD_MS = 250

type SpeechRecognitionCtor = new () => SpeechRecognition

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as unknown as Record<string, unknown>
  const ctor = w.SpeechRecognition || w.webkitSpeechRecognition
  return typeof ctor === 'function' ? (ctor as SpeechRecognitionCtor) : null
}

function getBrowserTimeZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined
  } catch {
    return undefined
  }
}

const LOCAL_ISO_WALL_CLOCK_RE =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?(?:[+-]\d{2}:?\d{2})?$/

function formatReminderPreview(isoUtc?: string | null): string {
  if (!isoUtc) return ''
  const parsed = new Date(isoUtc)
  if (Number.isNaN(parsed.getTime())) return isoUtc
  try {
    return parsed.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    })
  } catch {
    return isoUtc
  }
}

function formatLocalReminderPreview(rawLocal?: string | null): string {
  const trimmed = (rawLocal ?? '').trim()
  if (!trimmed) return ''
  const wallMatch = LOCAL_ISO_WALL_CLOCK_RE.exec(trimmed)
  if (wallMatch) {
    const year = Number(wallMatch[1])
    const month = Number(wallMatch[2])
    const day = Number(wallMatch[3])
    const hour = Number(wallMatch[4])
    const minute = Number(wallMatch[5])
    const utcWall = new Date(Date.UTC(year, month - 1, day, hour, minute))
    if (!Number.isNaN(utcWall.getTime())) {
      try {
        return utcWall.toLocaleString(undefined, {
          month: 'short',
          day: 'numeric',
          hour: 'numeric',
          minute: '2-digit',
          timeZone: 'UTC',
        })
      } catch {
        return trimmed
      }
    }
  }
  return formatReminderPreview(trimmed)
}

function normalizeKind(raw: unknown): CaptureKind | null {
  if (raw === 'task' || raw === 'reminder' || raw === 'memory') {
    return raw
  }
  return null
}

function normalizePriority(raw: unknown): TaskPriority | null {
  if (raw === 'P0' || raw === 'P1' || raw === 'P2' || raw === 'P3') {
    return raw
  }
  return null
}

function normalizeSection(raw: unknown): MemorySection {
  if (typeof raw === 'string' && raw.trim().toLowerCase() === 'facts') {
    return 'Facts'
  }
  return 'Preferences'
}

export default function QuickCaptureModal({
  open,
  onClose,
  initialText = '',
  initialUrl = '',
  initialAppName = '',
  initialRepo = '',
  initialContext,
  onSaved,
}: QuickCaptureModalProps) {
  const contextUrl = (initialUrl || initialContext?.url || '').trim()
  const contextAppName = (initialAppName || initialContext?.appName || '').trim()
  const contextWindowTitle = (initialContext?.windowTitle || '').trim()
  const contextRepoPath = (initialContext?.repoPath || initialRepo || '').trim()
  const contextRepoName = (initialContext?.repoName || '').trim()

  const [text, setText] = useState(initialText)
  const [kind, setKind] = useState<CaptureKind>('task')
  const [suggestedKind, setSuggestedKind] = useState<CaptureKind | null>(null)
  const [priority, setPriority] = useState<TaskPriority>('P2')
  const [memorySection, setMemorySection] = useState<MemorySection>('Preferences')
  const [reminderTimeNote, setReminderTimeNote] = useState('')
  const [fireAtUtc, setFireAtUtc] = useState<string | null>(null)
  const [selectedRepoPath, setSelectedRepoPath] = useState(contextRepoPath)
  const [inferredRepoPath, setInferredRepoPath] = useState('')
  const [repoName, setRepoName] = useState(contextRepoName)
  const [isListening, setIsListening] = useState(false)
  const [interimPreview, setInterimPreview] = useState('')
  const [classifying, setClassifying] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [savedKind, setSavedKind] = useState<CaptureKind | null>(null)

  const inputRef = useRef<HTMLTextAreaElement>(null)
  const doneBtnRef = useRef<HTMLButtonElement>(null)
  const speechRecRef = useRef<SpeechRecognition | null>(null)
  const baseTextRef = useRef('')
  const latestTextRef = useRef(initialText)
  const selectedRepoPathRef = useRef(contextRepoPath)
  const userOverrodeKindRef = useRef(false)
  const userEditedPriorityRef = useRef(false)
  const userEditedSectionRef = useRef(false)
  const userEditedTimeRef = useRef(false)
  const classifySeqRef = useRef(0)
  const debounceTimerRef = useRef<number | null>(null)
  const pointerDownAtRef = useRef(0)
  const startedByPointerRef = useRef(false)
  const suppressClickRef = useRef(false)

  const speechCtor = open ? getSpeechRecognitionCtor() : null
  const speechSupported = speechCtor !== null

  const clearDebounce = useCallback(() => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current)
      debounceTimerRef.current = null
    }
  }, [])

  const stopSpeechEngine = useCallback((abort = false) => {
    const rec = speechRecRef.current
    if (!rec) return
    speechRecRef.current = null
    try {
      if (abort) {
        rec.abort()
      } else {
        rec.stop()
      }
    } catch {
      // Ignore already-stopped recognition errors
    }
    setIsListening(false)
    setInterimPreview('')
  }, [])

  const classifyText = useCallback(
    async (rawText: string) => {
      const trimmed = rawText.trim()
      if (!trimmed) {
        setSuggestedKind(null)
        setClassifying(false)
        return
      }
      const seq = ++classifySeqRef.current
      setClassifying(true)
      try {
        const payload: Record<string, string> = { text: trimmed }
        const tz = getBrowserTimeZone()
        if (tz) payload.time_zone = tz
        if (contextUrl) payload.url = contextUrl
        if (contextAppName) payload.app_name = contextAppName
        if (contextWindowTitle) payload.window_title = contextWindowTitle
        const activeRepo = (selectedRepoPathRef.current || contextRepoPath).trim()
        if (activeRepo) payload.repo_path = activeRepo

        const res = await api.post<CaptureClassifyResponse>(
          '/capture/classify',
          payload,
        )
        if (seq !== classifySeqRef.current) return
        if (!res || typeof res !== 'object') return

        const proposed = normalizeKind(res.kind)
        if (proposed) {
          setSuggestedKind(proposed)
          if (!userOverrodeKindRef.current) {
            setKind(proposed)
          }
        }
        const proposedPriority = normalizePriority(res.priority)
        if (proposedPriority && !userEditedPriorityRef.current) {
          setPriority(proposedPriority)
        }
        if (res.section && !userEditedSectionRef.current) {
          setMemorySection(normalizeSection(res.section))
        }
        const nextFireUtc =
          typeof res.fire_at_utc === 'string' && res.fire_at_utc.trim()
            ? res.fire_at_utc.trim()
            : null
        setFireAtUtc(nextFireUtc)
        if (!userEditedTimeRef.current) {
          if (typeof res.time_label === 'string' && res.time_label.trim()) {
            setReminderTimeNote(res.time_label.trim())
          } else if (
            typeof res.fire_at_local === 'string' &&
            res.fire_at_local.trim()
          ) {
            setReminderTimeNote(formatLocalReminderPreview(res.fire_at_local))
          } else if (nextFireUtc) {
            setReminderTimeNote(formatReminderPreview(nextFireUtc))
          } else {
            setReminderTimeNote('')
          }
        }
        setInferredRepoPath(
          typeof res.repo_path === 'string' ? res.repo_path.trim() : '',
        )
        setRepoName(
          typeof res.repo_name === 'string' && res.repo_name.trim()
            ? res.repo_name.trim()
            : contextRepoName,
        )
      } catch {
        // Keep manual selection usable if classifier endpoint is unavailable
      } finally {
        if (seq === classifySeqRef.current) {
          setClassifying(false)
        }
      }
    },
    [
      contextUrl,
      contextAppName,
      contextWindowTitle,
      contextRepoPath,
      contextRepoName,
    ],
  )

  // Reset modal state whenever opened
  useEffect(() => {
    if (!open) {
      clearDebounce()
      stopSpeechEngine(true)
      return
    }
    const seed = initialText ?? ''
    setText(seed)
    latestTextRef.current = seed
    setKind('task')
    setSuggestedKind(null)
    setPriority('P2')
    setMemorySection('Preferences')
    setReminderTimeNote('')
    setFireAtUtc(null)
    setSelectedRepoPath(contextRepoPath)
    selectedRepoPathRef.current = contextRepoPath
    setInferredRepoPath('')
    setRepoName(contextRepoName)
    setIsListening(false)
    setInterimPreview('')
    setError('')
    setSavedKind(null)
    userOverrodeKindRef.current = false
    userEditedPriorityRef.current = false
    userEditedSectionRef.current = false
    userEditedTimeRef.current = false
    startedByPointerRef.current = false
    suppressClickRef.current = false

    const focusTimer = window.setTimeout(() => {
      inputRef.current?.focus()
    }, 0)

    if (seed.trim()) {
      void classifyText(seed)
    }

    return () => {
      window.clearTimeout(focusTimer)
    }
  }, [
    open,
    initialText,
    contextRepoPath,
    contextRepoName,
    clearDebounce,
    stopSpeechEngine,
    classifyText,
  ])

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      clearDebounce()
      stopSpeechEngine(true)
    }
  }, [clearDebounce, stopSpeechEngine])

  // Escape closes the modal
  useEffect(() => {
    if (!open) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        stopSpeechEngine(true)
        onClose()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [open, onClose, stopSpeechEngine])

  // Move focus to Done button once saved confirmation is displayed
  useEffect(() => {
    if (!savedKind) return
    const timer = window.setTimeout(() => doneBtnRef.current?.focus(), 0)
    return () => window.clearTimeout(timer)
  }, [savedKind])

  const scheduleClassify = useCallback(
    (nextText: string) => {
      clearDebounce()
      if (!nextText.trim()) {
        setSuggestedKind(null)
        return
      }
      debounceTimerRef.current = window.setTimeout(() => {
        debounceTimerRef.current = null
        void classifyText(nextText)
      }, CLASSIFY_DEBOUNCE_MS)
    },
    [clearDebounce, classifyText],
  )

  const handleTextChange = (nextValue: string) => {
    setText(nextValue)
    latestTextRef.current = nextValue
    setError('')
    if (!nextValue.trim()) {
      userOverrodeKindRef.current = false
      setSuggestedKind(null)
      clearDebounce()
      return
    }
    if (!isListening) {
      scheduleClassify(nextValue)
    }
  }

  const startListening = useCallback(() => {
    const Ctor = getSpeechRecognitionCtor()
    if (!Ctor || speechRecRef.current) return
    clearDebounce()
    setError('')
    baseTextRef.current = latestTextRef.current.trim()

    const recognition = new Ctor()
    recognition.lang = 'en-US'
    recognition.interimResults = true
    recognition.continuous = true
    recognition.maxAlternatives = 1

    recognition.onresult = (event: SpeechRecognitionEvent) => {
      const finals: string[] = []
      const interims: string[] = []
      for (let i = 0; i < event.results.length; i += 1) {
        const result = event.results[i]
        const transcript = result?.[0]?.transcript?.trim() ?? ''
        if (!transcript) continue
        if (result.isFinal) {
          finals.push(transcript)
        } else {
          interims.push(transcript)
        }
      }
      const spoken = [...finals, ...interims].join(' ').trim()
      const combined = baseTextRef.current
        ? spoken
          ? `${baseTextRef.current} ${spoken}`
          : baseTextRef.current
        : spoken
      setInterimPreview(interims.join(' ').trim())
      setText(combined)
      latestTextRef.current = combined
    }

    recognition.onend = () => {
      speechRecRef.current = null
      setIsListening(false)
      setInterimPreview('')
      if (latestTextRef.current.trim()) {
        clearDebounce()
        void classifyText(latestTextRef.current)
      }
    }

    recognition.onerror = (event: Event) => {
      const errCode = (event as { error?: string })?.error
      speechRecRef.current = null
      setIsListening(false)
      setInterimPreview('')
      if (!errCode || errCode === 'aborted' || errCode === 'no-speech') {
        return
      }
      if (errCode === 'not-allowed' || errCode === 'service-not-allowed') {
        setError(
          'Microphone access is blocked. Allow microphone access or type your note below.',
        )
      } else if (errCode === 'audio-capture') {
        setError('No microphone was detected. Type your note below.')
      } else if (errCode === 'network') {
        setError(
          'Voice transcription could not reach speech service. Type your note below.',
        )
      } else {
        setError('Voice input is unavailable right now. Type your note below.')
      }
    }

    speechRecRef.current = recognition
    setIsListening(true)
    try {
      recognition.start()
    } catch {
      speechRecRef.current = null
      setIsListening(false)
    }
  }, [clearDebounce, classifyText])

  const stopListening = useCallback(() => {
    const rec = speechRecRef.current
    if (!rec) {
      setIsListening(false)
      return
    }
    try {
      rec.stop()
    } catch {
      speechRecRef.current = null
      setIsListening(false)
      if (latestTextRef.current.trim()) {
        clearDebounce()
        void classifyText(latestTextRef.current)
      }
    }
  }, [clearDebounce, classifyText])

  const handleMicPointerDown = () => {
    if (!isListening) {
      pointerDownAtRef.current = Date.now()
      startedByPointerRef.current = true
      startListening()
    } else {
      startedByPointerRef.current = false
    }
  }

  const handleMicPointerUp = () => {
    if (!startedByPointerRef.current) return
    const heldMs = Date.now() - pointerDownAtRef.current
    startedByPointerRef.current = false
    suppressClickRef.current = true
    if (heldMs >= HOLD_THRESHOLD_MS) {
      stopListening()
    }
  }

  const handleMicClick = () => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false
      return
    }
    if (isListening) {
      stopListening()
    } else {
      startListening()
    }
  }

  const handleSelectKind = (nextKind: CaptureKind) => {
    userOverrodeKindRef.current = true
    setKind(nextKind)
    setError('')
  }

  const handleSave = async () => {
    const trimmed = text.trim()
    if (!trimmed || saving) return
    if (isListening) {
      stopListening()
    }
    clearDebounce()
    setSaving(true)
    setError('')
    try {
      const payload: Record<string, unknown> = {
        kind,
        text: trimmed,
      }
      const tz = getBrowserTimeZone()
      if (tz) {
        payload.time_zone = tz
      }
      const commitRepo = (
        selectedRepoPath ||
        inferredRepoPath ||
        contextRepoPath
      ).trim()
      if (commitRepo) {
        payload.repo_path = commitRepo
      }
      if (kind === 'task') {
        payload.priority = priority
      } else if (kind === 'reminder') {
        if (fireAtUtc && !userEditedTimeRef.current) {
          payload.fire_at_utc = fireAtUtc
        } else if (
          userEditedTimeRef.current &&
          reminderTimeNote.trim() &&
          !trimmed.toLowerCase().includes(reminderTimeNote.trim().toLowerCase())
        ) {
          payload.text = `${trimmed} ${reminderTimeNote.trim()}`
        }
        if (reminderTimeNote.trim()) {
          payload.time_note = reminderTimeNote.trim()
        }
      } else if (kind === 'memory') {
        payload.section = memorySection
      }
      if (contextUrl) {
        payload.url = contextUrl
        payload.source_ref = contextUrl
      } else if (contextAppName) {
        payload.source_ref = contextAppName
      }
      if (contextAppName) payload.app_name = contextAppName
      if (contextWindowTitle) payload.window_title = contextWindowTitle

      const res = await api.post<CaptureCommitResponse>('/capture/commit', payload)
      setSavedKind(kind)
      onSaved?.(res ?? { ok: true, kind })
    } catch (err) {
      const msg =
        err instanceof Error && err.message && !/^HTTP \d+/.test(err.message)
          ? err.message
          : 'Could not save right now. Please try again.'
      setError(msg)
    } finally {
      setSaving(false)
    }
  }

  const handleCaptureAnother = () => {
    setText('')
    latestTextRef.current = ''
    setKind('task')
    setSuggestedKind(null)
    setPriority('P2')
    setMemorySection('Preferences')
    setReminderTimeNote('')
    setFireAtUtc(null)
    setSelectedRepoPath(contextRepoPath)
    selectedRepoPathRef.current = contextRepoPath
    setInferredRepoPath('')
    setRepoName(contextRepoName)
    setError('')
    setSavedKind(null)
    userOverrodeKindRef.current = false
    userEditedPriorityRef.current = false
    userEditedSectionRef.current = false
    userEditedTimeRef.current = false
    window.setTimeout(() => inputRef.current?.focus(), 0)
  }

  const handleTextareaKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault()
      void handleSave()
    }
  }

  const handleBackdropClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) {
      stopSpeechEngine(true)
      onClose()
    }
  }

  if (!open) return null

  const displayRepoLabel =
    repoName.trim() || selectedRepoPath.trim() || inferredRepoPath.trim()
  const hasContext = Boolean(
    contextAppName || contextUrl || displayRepoLabel,
  )

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="quick-capture-title"
      data-testid="quick-capture-modal"
      onClick={handleBackdropClick}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
    >
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-lg max-h-[90vh] flex flex-col shadow-2xl overflow-hidden">
        <div className="px-5 sm:px-6 pt-5 pb-4 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <span className="w-8 h-8 rounded-full bg-blue-50 dark:bg-blue-950/70 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0">
              <Icon name="bolt" size={18} />
            </span>
            <div>
              <h2
                id="quick-capture-title"
                className="text-slate-900 dark:text-white font-semibold text-base"
              >
                Quick capture
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Save a task, reminder, or memory note in one step.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              stopSpeechEngine(true)
              onClose()
            }}
            aria-label="Close quick capture"
            className="min-h-[44px] min-w-[44px] inline-flex items-center justify-center rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <Icon name="close" size={20} />
          </button>
        </div>

        {savedKind ? (
          <div
            data-testid="quick-capture-confirmation"
            className="px-6 py-8 flex flex-col items-center text-center space-y-4"
          >
            <span className="w-12 h-12 rounded-full bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 flex items-center justify-center">
              <Icon name="check_circle" size={28} />
            </span>
            <div className="space-y-1">
              <p className="text-base font-semibold text-slate-900 dark:text-white">
                {CONFIRMATION_COPY[savedKind]}
              </p>
              <p className="text-sm text-slate-600 dark:text-slate-400 max-w-sm break-words">
                {text.trim()}
              </p>
            </div>
            <div className="flex items-center gap-2 pt-2">
              <button
                type="button"
                onClick={handleCaptureAnother}
                className="min-h-[44px] px-4 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700 text-sm font-medium transition-colors cursor-pointer"
              >
                Capture another
              </button>
              <button
                ref={doneBtnRef}
                type="button"
                onClick={onClose}
                className="min-h-[44px] px-5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium transition-colors cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="px-5 sm:px-6 py-4 overflow-y-auto space-y-4">
              {speechSupported ? (
                <div className="flex items-center gap-3 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200/80 dark:border-slate-700/80 p-3">
                  <button
                    type="button"
                    data-testid="quick-capture-mic-btn"
                    onPointerDown={handleMicPointerDown}
                    onPointerUp={handleMicPointerUp}
                    onPointerCancel={handleMicPointerUp}
                    onClick={handleMicClick}
                    aria-pressed={isListening}
                    aria-label={isListening ? 'Stop voice capture' : 'Start voice capture'}
                    className={`min-h-[44px] min-w-[44px] px-4 rounded-full inline-flex items-center justify-center gap-2 text-sm font-medium transition-colors cursor-pointer shrink-0 ${
                      isListening
                        ? 'bg-rose-600 hover:bg-rose-700 text-white shadow-sm'
                        : 'bg-blue-600 hover:bg-blue-700 text-white'
                    }`}
                  >
                    <Icon name={isListening ? 'stop' : 'mic'} size={20} />
                    <span>{isListening ? 'Listening...' : 'Speak'}</span>
                  </button>
                  <div className="min-w-0 flex-1 text-xs text-slate-600 dark:text-slate-300">
                    {isListening ? (
                      <span className="text-rose-600 dark:text-rose-400 font-medium">
                        {interimPreview
                          ? `Hearing: "${interimPreview}"`
                          : 'Listening now. Tap again or release when done.'}
                      </span>
                    ) : (
                      <span>
                        Hold to talk or tap to toggle voice input.
                      </span>
                    )}
                  </div>
                </div>
              ) : (
                <p className="text-xs text-slate-600 dark:text-slate-400 rounded-lg bg-slate-50 dark:bg-slate-800/50 border border-slate-200/70 dark:border-slate-700/60 px-3.5 py-2.5">
                  Type your note below (voice input is supported in Chrome and Edge).
                </p>
              )}

              <div>
                <label
                  htmlFor="quick-capture-input"
                  className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5"
                >
                  What is on your mind?
                </label>
                <textarea
                  id="quick-capture-input"
                  ref={inputRef}
                  data-testid="quick-capture-input"
                  rows={3}
                  value={text}
                  onChange={(e) => handleTextChange(e.target.value)}
                  onKeyDown={handleTextareaKeyDown}
                  placeholder="For example: Remind me to call Alex at 3pm, or Fix the login spinner"
                  className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3.5 py-2.5 text-base text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-blue-500/40 focus:border-blue-500 resize-none"
                />
              </div>

              {hasContext && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300">
                  {contextAppName && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700">
                      <Icon name="apps" size={14} />
                      <span>{contextAppName}</span>
                    </span>
                  )}
                  {displayRepoLabel && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700">
                      <Icon name="folder" size={14} />
                      <span>{displayRepoLabel}</span>
                    </span>
                  )}
                  {contextUrl && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 max-w-full truncate">
                      <Icon name="link" size={14} />
                      <span className="truncate">{contextUrl}</span>
                    </span>
                  )}
                </div>
              )}

              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <span className="text-xs font-medium text-slate-600 dark:text-slate-400">
                    Save as
                  </span>
                  {classifying && (
                    <span className="text-xs text-slate-500 dark:text-slate-400">
                      Sorting...
                    </span>
                  )}
                </div>
                <div className="grid grid-cols-3 gap-2">
                  {KIND_OPTIONS.map((option) => {
                    const selected = kind === option.value
                    const isSuggested = suggestedKind === option.value
                    return (
                      <button
                        key={option.value}
                        type="button"
                        data-testid={`capture-kind-${option.value}`}
                        aria-pressed={selected}
                        onClick={() => handleSelectKind(option.value)}
                        className={`min-h-[44px] px-3 py-2 rounded-xl border text-sm font-medium flex flex-col items-center justify-center gap-0.5 transition-colors cursor-pointer ${
                          selected
                            ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-500 text-blue-700 dark:text-blue-300'
                            : 'bg-slate-50 dark:bg-slate-800/80 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-slate-300 dark:hover:border-slate-600'
                        }`}
                      >
                        <span className="inline-flex items-center gap-1.5">
                          <Icon name={option.icon} size={16} />
                          <span>{option.label}</span>
                        </span>
                        {isSuggested && (
                          <span className="text-[10px] font-normal text-blue-600 dark:text-blue-400">
                            Suggested
                          </span>
                        )}
                      </button>
                    )
                  })}
                </div>
              </div>

              {kind === 'task' && (
                <div className="space-y-1.5">
                  <span className="block text-xs font-medium text-slate-600 dark:text-slate-400">
                    Priority
                  </span>
                  <div className="grid grid-cols-4 gap-2">
                    {PRIORITIES.map((level) => {
                      const active = priority === level
                      return (
                        <button
                          key={level}
                          type="button"
                          aria-pressed={active}
                          onClick={() => {
                            userEditedPriorityRef.current = true
                            setPriority(level)
                          }}
                          className={`min-h-[44px] rounded-lg border text-xs font-semibold transition-colors cursor-pointer ${
                            active
                              ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-500 text-blue-700 dark:text-blue-300'
                              : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-slate-300 dark:hover:border-slate-600'
                          }`}
                        >
                          {level}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}

              {kind === 'reminder' && (
                <div>
                  <label
                    htmlFor="quick-capture-time-note"
                    className="block text-xs font-medium text-slate-600 dark:text-slate-400 mb-1.5"
                  >
                    When should this remind you?
                  </label>
                  <input
                    id="quick-capture-time-note"
                    type="text"
                    value={reminderTimeNote}
                    onChange={(e) => {
                      userEditedTimeRef.current = true
                      setReminderTimeNote(e.target.value)
                    }}
                    placeholder="For example: Today at 3:00 PM or Tomorrow morning"
                    className="w-full min-h-[44px] rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 px-3.5 py-2 text-base text-slate-900 dark:text-slate-100 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-blue-500/40 focus:border-blue-500"
                  />
                </div>
              )}

              {kind === 'memory' && (
                <div className="space-y-1.5">
                  <span className="block text-xs font-medium text-slate-600 dark:text-slate-400">
                    Memory section
                  </span>
                  <div className="grid grid-cols-2 gap-2">
                    {MEMORY_SECTIONS.map((sec) => {
                      const active = memorySection === sec
                      return (
                        <button
                          key={sec}
                          type="button"
                          aria-pressed={active}
                          onClick={() => {
                            userEditedSectionRef.current = true
                            setMemorySection(sec)
                          }}
                          className={`min-h-[44px] rounded-lg border text-sm font-medium transition-colors cursor-pointer ${
                            active
                              ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-500 text-blue-700 dark:text-blue-300'
                              : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:border-slate-300 dark:hover:border-slate-600'
                          }`}
                        >
                          {sec}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}

              {error && (
                <p
                  role="alert"
                  className="text-sm text-rose-600 dark:text-rose-400"
                >
                  {error}
                </p>
              )}
            </div>

            <div className="px-5 sm:px-6 py-4 border-t border-slate-100 dark:border-slate-800 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => {
                  stopSpeechEngine(true)
                  onClose()
                }}
                className="min-h-[44px] px-4 py-2 rounded-lg text-sm font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="quick-capture-save-btn"
                disabled={!text.trim() || saving}
                onClick={() => void handleSave()}
                className="min-h-[44px] px-5 py-2 rounded-lg bg-blue-600 hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors cursor-pointer"
              >
                {saving ? 'Saving...' : 'Save'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
