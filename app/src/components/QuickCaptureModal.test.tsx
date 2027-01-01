import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { BrowserRouter } from 'react-router-dom'
import QuickCaptureModal from './QuickCaptureModal'
import TopBar from './TopBar'
import { useNotificationStore } from '../stores/notifications'
import { useNotificationsStore } from '../stores/notificationsStore'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../hooks/useNotificationsFeed', () => ({
  useNotificationsFeed: vi.fn(),
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue(false),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

import { api } from '../lib/api'

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

const mockedApiPost = vi.mocked(api.post)

interface MockSpeechInstance {
  lang: string
  interimResults: boolean
  maxAlternatives: number
  continuous: boolean
  onresult: ((event: SpeechRecognitionEvent) => void) | null
  onend: (() => void) | null
  onerror: ((event: Event) => void) | null
  start: ReturnType<typeof vi.fn>
  stop: ReturnType<typeof vi.fn>
  abort: ReturnType<typeof vi.fn>
}

function makeSpeechResultEvent(
  items: Array<{ transcript: string; isFinal: boolean }>,
): SpeechRecognitionEvent {
  const results = items.map((item) => {
    const alt = { transcript: item.transcript, confidence: 0.95 }
    return {
      length: 1,
      isFinal: item.isFinal,
      item: () => alt,
      0: alt,
    }
  })
  const resultList = Object.assign(results, {
    item: (idx: number) => results[idx],
  })
  return {
    results: resultList,
    resultIndex: 0,
  } as unknown as SpeechRecognitionEvent
}

function clearSpeechGlobals() {
  delete (window as unknown as Record<string, unknown>).SpeechRecognition
  delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition
}

describe('QuickCaptureModal', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useRealTimers()
    clearSpeechGlobals()
    mockedApiPost.mockResolvedValue({})
  })

  afterEach(() => {
    clearSpeechGlobals()
    vi.useRealTimers()
  })

  it('classifies typed text, selects proposed reminder, allows 1-tap override to task, and saves cleanly', async () => {
    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'reminder',
          text: 'Call the dentist at 3pm',
          fire_at_utc: '2026-12-26T21:00:00Z',
          has_time: true,
        }
      }
      if (path === '/capture/commit') {
        return {
          ok: true,
          kind: 'task',
          id: 'task-42',
        }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    const modal = screen.getByTestId('quick-capture-modal')
    expect(modal).toHaveAttribute('role', 'dialog')
    expect(modal).toHaveAttribute('aria-modal', 'true')

    const input = screen.getByTestId('quick-capture-input')
    expect(input.className).toContain('text-base')

    fireEvent.change(input, {
      target: { value: 'Remind me to call the dentist at 3pm' },
    })

    const expectedTz = Intl.DateTimeFormat().resolvedOptions().timeZone

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/capture/classify', {
        text: 'Remind me to call the dentist at 3pm',
        ...(expectedTz ? { time_zone: expectedTz } : {}),
      })
    })

    const reminderChip = screen.getByTestId('capture-kind-reminder')
    await waitFor(() => {
      expect(reminderChip).toHaveAttribute('aria-pressed', 'true')
    })

    // User overrides destination to Task in 1 tap
    const taskChip = screen.getByTestId('capture-kind-task')
    fireEvent.click(taskChip)
    expect(taskChip).toHaveAttribute('aria-pressed', 'true')
    expect(reminderChip).toHaveAttribute('aria-pressed', 'false')

    // Click Save and verify commit payload and calm confirmation
    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'task',
          text: 'Remind me to call the dentist at 3pm',
        }),
      )
    })

    expect(await screen.findByText('Saved to Tasks')).toBeInTheDocument()
  })

  it('starts webkitSpeechRecognition on mic click, displays interim and final transcripts, and classifies on stop', async () => {
    const instances: MockSpeechInstance[] = []

    class FakeWebkitSpeechRecognition {
      lang = ''
      interimResults = false
      maxAlternatives = 1
      continuous = false
      onresult: ((event: SpeechRecognitionEvent) => void) | null = null
      onend: (() => void) | null = null
      onerror: ((event: Event) => void) | null = null
      start = vi.fn()
      stop = vi.fn(() => {
        this.onend?.()
      })
      abort = vi.fn()

      constructor() {
        instances.push(this)
      }
    }

    Object.defineProperty(window, 'webkitSpeechRecognition', {
      configurable: true,
      writable: true,
      value: FakeWebkitSpeechRecognition,
    })

    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'memory',
          text: 'I prefer short bullet summaries',
          section: 'Preferences',
        }
      }
      return { ok: true, kind: 'memory' }
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    const micBtn = screen.getByTestId('quick-capture-mic-btn')
    expect(micBtn.className).toContain('min-h-[44px]')
    expect(micBtn.className).toContain('min-w-[44px]')

    // Click mic button to start listening
    fireEvent.click(micBtn)
    expect(instances).toHaveLength(1)
    const rec = instances[0]
    expect(rec.interimResults).toBe(true)
    expect(rec.start).toHaveBeenCalledTimes(1)

    // Emit interim transcript
    act(() => {
      rec.onresult?.(
        makeSpeechResultEvent([
          { transcript: 'Remember I prefer', isFinal: false },
        ]),
      )
    })

    const input = screen.getByTestId('quick-capture-input') as HTMLTextAreaElement
    expect(input.value).toContain('Remember I prefer')

    // Emit final transcript
    act(() => {
      rec.onresult?.(
        makeSpeechResultEvent([
          { transcript: 'Remember I prefer short bullet summaries', isFinal: true },
        ]),
      )
    })
    expect(input.value).toBe('Remember I prefer short bullet summaries')

    // Click mic button again to stop listening and trigger classify
    fireEvent.click(micBtn)
    expect(rec.stop).toHaveBeenCalledTimes(1)

    const expectedTz = Intl.DateTimeFormat().resolvedOptions().timeZone

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/capture/classify', {
        text: 'Remember I prefer short bullet summaries',
        ...(expectedTz ? { time_zone: expectedTz } : {}),
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('capture-kind-memory')).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })
  })

  it('hides mic button when speech recognition is unavailable and lets the user type and save cleanly', async () => {
    clearSpeechGlobals()

    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'memory',
          text: 'Always use plain language',
          section: 'Preferences',
        }
      }
      if (path === '/capture/commit') {
        return { ok: true, kind: 'memory' }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    expect(screen.queryByTestId('quick-capture-mic-btn')).not.toBeInTheDocument()
    expect(
      screen.getByText(
        'Type your note below (voice input is supported in Chrome and Edge).',
      ),
    ).toBeInTheDocument()

    const input = screen.getByTestId('quick-capture-input')
    fireEvent.change(input, {
      target: { value: 'Always use plain language' },
    })

    await waitFor(() => {
      expect(screen.getByTestId('capture-kind-memory')).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })

    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'memory',
          text: 'Always use plain language',
          section: 'Preferences',
        }),
      )
    })

    expect(await screen.findByText('Saved to Memory')).toBeInTheDocument()
  })

  it('pre-populates deep-link context props and sends url and app_name to classify', async () => {
    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'task',
          text: 'Fix login spinner',
          priority: 'P1',
          repo_path: '/repos/demo',
        }
      }
      return { ok: true, kind: 'task' }
    })

    render(
      <QuickCaptureModal
        open={true}
        onClose={vi.fn()}
        initialText="Fix login spinner"
        initialUrl="https://example.com/issue/7"
        initialAppName="Safari"
        initialRepo="/repos/demo"
      />,
    )

    const input = screen.getByTestId('quick-capture-input') as HTMLTextAreaElement
    expect(input.value).toBe('Fix login spinner')

    const expectedTz = Intl.DateTimeFormat().resolvedOptions().timeZone

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/capture/classify', {
        text: 'Fix login spinner',
        url: 'https://example.com/issue/7',
        app_name: 'Safari',
        repo_path: '/repos/demo',
        ...(expectedTz ? { time_zone: expectedTz } : {}),
      })
    })
  })

  it('shows Reminder set confirmation when committing a reminder', async () => {
    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'reminder',
          text: 'Check the oven at 6pm',
          fire_at_utc: '2026-12-26T00:00:00Z',
          time_label: 'Today at 6:00 PM',
        }
      }
      if (path === '/capture/commit') {
        return { ok: true, kind: 'reminder', id: 'rem-9' }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    fireEvent.change(screen.getByTestId('quick-capture-input'), {
      target: { value: 'Remind me to check the oven at 6pm' },
    })

    await waitFor(() => {
      expect(screen.getByTestId('capture-kind-reminder')).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })

    expect(
      (screen.getByLabelText('When should this remind you?') as HTMLInputElement)
        .value,
    ).toBe('Today at 6:00 PM')

    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'reminder',
          text: 'Remind me to check the oven at 6pm',
          fire_at_utc: '2026-12-26T00:00:00Z',
        }),
      )
    })

    expect(await screen.findByText('Reminder set')).toBeInTheDocument()
  })

  it('passes browser IANA time_zone and initialContext.repoPath in both classify and commit payloads', async () => {
    const resolvedTz = Intl.DateTimeFormat().resolvedOptions().timeZone
    expect(Boolean(resolvedTz)).toBe(true)

    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'task',
          title: 'Polish outfit selector spacing',
          priority: 'P1',
          repo_path: '/repos/pepper-runway',
          repo_name: 'pepper-runway',
          confidence: 'medium',
        }
      }
      if (path === '/capture/commit') {
        return { ok: true, kind: 'task', id: 'task-99' }
      }
      return {}
    })

    render(
      <QuickCaptureModal
        open={true}
        onClose={vi.fn()}
        initialContext={{ repoPath: '/repos/pepper-runway' }}
      />,
    )

    fireEvent.change(screen.getByTestId('quick-capture-input'), {
      target: { value: 'Urgent: polish outfit selector spacing' },
    })

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/capture/classify', {
        text: 'Urgent: polish outfit selector spacing',
        time_zone: resolvedTz,
        repo_path: '/repos/pepper-runway',
      })
    })

    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'task',
          text: 'Urgent: polish outfit selector spacing',
          priority: 'P1',
          time_zone: resolvedTz,
          repo_path: '/repos/pepper-runway',
        }),
      )
    })
  })

  it('formats a human-readable local time preview from fire_at_local with string confidence when time_label is absent', async () => {
    let callCount = 0
    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        callCount += 1
        if (callCount === 1) {
          return {
            kind: 'reminder',
            title: 'Call the Tokyo office',
            fire_at_utc: '2026-06-01T06:00:00+00:00',
            fire_at_local: '2026-06-01T15:00:00+09:00',
            confidence: 'high',
          }
        }
        return {
          kind: 'reminder',
          title: 'Send status note',
          fire_at_utc: null,
          fire_at_local: 'Tomorrow at 9:00 AM',
          confidence: 'medium',
        }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    fireEvent.change(screen.getByTestId('quick-capture-input'), {
      target: { value: 'Remind me to call the Tokyo office at 3pm' },
    })

    await waitFor(() => {
      expect(screen.getByTestId('capture-kind-reminder')).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })

    const timeInput = screen.getByLabelText(
      'When should this remind you?',
    ) as HTMLInputElement
    expect(timeInput.value).toContain('Jun 1')
    expect(timeInput.value).toMatch(/3:00\s*PM/i)

    fireEvent.change(screen.getByTestId('quick-capture-input'), {
      target: { value: 'Send status note tomorrow morning' },
    })

    await waitFor(() => {
      expect(timeInput.value).toBe('Tomorrow at 9:00 AM')
    })
  })

  it('surfaces plain-English speech recognition error messages and ignores benign aborted or no-speech stops', async () => {
    const instances: MockSpeechInstance[] = []

    class FakeWebkitSpeechRecognition {
      lang = ''
      interimResults = false
      maxAlternatives = 1
      continuous = false
      onresult: ((event: SpeechRecognitionEvent) => void) | null = null
      onend: (() => void) | null = null
      onerror: ((event: Event) => void) | null = null
      start = vi.fn()
      stop = vi.fn()
      abort = vi.fn()

      constructor() {
        instances.push(this)
      }
    }

    Object.defineProperty(window, 'webkitSpeechRecognition', {
      configurable: true,
      writable: true,
      value: FakeWebkitSpeechRecognition,
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    const micBtn = screen.getByTestId('quick-capture-mic-btn')

    // 1. Benign no-speech and aborted stops do not surface error alerts
    fireEvent.click(micBtn)
    act(() => {
      instances[0].onerror?.({ error: 'no-speech' } as unknown as Event)
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    fireEvent.click(micBtn)
    act(() => {
      instances[1].onerror?.({ error: 'aborted' } as unknown as Event)
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    // 2. Blocked microphone (not-allowed and service-not-allowed)
    fireEvent.click(micBtn)
    act(() => {
      instances[2].onerror?.({ error: 'not-allowed' } as unknown as Event)
    })
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Microphone access is blocked. Allow microphone access or type your note below.',
    )

    fireEvent.click(micBtn)
    act(() => {
      instances[3].onerror?.({ error: 'service-not-allowed' } as unknown as Event)
    })
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Microphone access is blocked. Allow microphone access or type your note below.',
    )

    // 3. Missing microphone (audio-capture)
    fireEvent.click(micBtn)
    act(() => {
      instances[4].onerror?.({ error: 'audio-capture' } as unknown as Event)
    })
    expect(screen.getByRole('alert')).toHaveTextContent(
      'No microphone was detected. Type your note below.',
    )

    // 4. Offline speech service (network)
    fireEvent.click(micBtn)
    act(() => {
      instances[5].onerror?.({ error: 'network' } as unknown as Event)
    })
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Voice transcription could not reach speech service. Type your note below.',
    )
  })

  it('displays editable date and time chips when a time is detected or Reminder is selected and commits edited date/time', async () => {
    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        return {
          kind: 'reminder',
          text: 'Call Alex',
          fire_at_utc: '2026-06-01T15:00:00.000Z',
          fire_at_local: '2026-06-01T10:00:00-05:00',
          has_time: true,
        }
      }
      if (path === '/capture/commit') {
        return { ok: true, kind: 'reminder', id: 'rem-44' }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    // Before typing or choosing Reminder, date/time chips stay hidden
    expect(screen.queryByTestId('quick-capture-datetime-chips')).not.toBeInTheDocument()

    // Selecting Reminder immediately reveals the editable date/time chips
    fireEvent.click(screen.getByTestId('capture-kind-reminder'))
    expect(screen.getByTestId('quick-capture-datetime-chips')).toBeInTheDocument()

    // Reset by clicking Task, then type a reminder with a detected time
    fireEvent.click(screen.getByTestId('capture-kind-task'))
    fireEvent.change(screen.getByTestId('quick-capture-input'), {
      target: { value: 'Call Alex on June 1 at 10am' },
    })

    // Classifier detects a time, so date/time chips appear right below the input
    await waitFor(() => {
      expect(screen.getByTestId('quick-capture-datetime-chips')).toBeInTheDocument()
    })
    expect(screen.getByTestId('quick-capture-detected-badge')).toHaveTextContent(
      'Suggested: Reminder',
    )
    const dateInput = screen.getByTestId('quick-capture-date-input') as HTMLInputElement
    const timePicker = screen.getByTestId('quick-capture-time-picker') as HTMLInputElement
    expect(dateInput.value).toBe('2026-06-01')
    expect(timePicker.value).toBe('10:00')

    // Switch to Reminder and edit the date and time chips before saving
    fireEvent.click(screen.getByTestId('capture-kind-reminder'))
    fireEvent.change(dateInput, { target: { value: '2026-06-02' } })
    fireEvent.change(timePicker, { target: { value: '14:30' } })
    expect(dateInput.value).toBe('2026-06-02')
    expect(timePicker.value).toBe('14:30')

    // Never commits while typing or editing chips
    expect(
      mockedApiPost.mock.calls.filter(([path]) => path === '/capture/commit'),
    ).toHaveLength(0)

    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    const expectedIso = new Date(2026, 5, 2, 14, 30, 0, 0).toISOString()
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'reminder',
          fire_at_utc: expectedIso,
        }),
      )
    })
  })

  it('preserves manual destination and date/time overrides as the user keeps typing and beats late classifier responses', async () => {
    let resolveLateClassify: ((value: unknown) => void) | null = null
    let classifyCall = 0

    mockedApiPost.mockImplementation(async (path: string) => {
      if (path === '/capture/classify') {
        classifyCall += 1
        if (classifyCall === 1) {
          return {
            kind: 'reminder',
            text: 'Remind me to pay rent tomorrow at 9am',
            fire_at_utc: '2026-06-01T14:00:00.000Z',
            fire_at_local: '2026-06-01T09:00:00-05:00',
            has_time: true,
          }
        }
        return new Promise((resolve) => {
          resolveLateClassify = resolve
        })
      }
      if (path === '/capture/commit') {
        return { ok: true, kind: 'reminder', id: 'rem-55' }
      }
      return {}
    })

    render(<QuickCaptureModal open={true} onClose={vi.fn()} />)

    const input = screen.getByTestId('quick-capture-input')
    fireEvent.change(input, {
      target: { value: 'Remind me to pay rent tomorrow at 9am' },
    })

    await waitFor(() => {
      expect(screen.getByTestId('capture-kind-reminder')).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })

    // User manually overrides destination to Reminder and edits the date/time chips
    fireEvent.click(screen.getByTestId('capture-kind-reminder'))
    const dateInput = screen.getByTestId('quick-capture-date-input') as HTMLInputElement
    const timePicker = screen.getByTestId('quick-capture-time-picker') as HTMLInputElement
    fireEvent.change(dateInput, { target: { value: '2026-06-05' } })
    fireEvent.change(timePicker, { target: { value: '16:15' } })

    // User keeps typing, triggering a second classify call that arrives late with a different kind and time
    fireEvent.change(input, {
      target: { value: 'Remind me to pay rent tomorrow at 9am and verify receipt' },
    })

    await waitFor(() => {
      expect(classifyCall).toBe(2)
    })

    act(() => {
      resolveLateClassify?.({
        kind: 'memory',
        text: 'Pay rent and verify receipt',
        fire_at_utc: '2026-06-10T12:00:00.000Z',
        fire_at_local: '2026-06-10T07:00:00-05:00',
        has_time: true,
      })
    })

    await waitFor(() => {
      expect(screen.getByTestId('quick-capture-detected-badge')).toHaveTextContent(
        'Suggested: Memory',
      )
    })

    // Manual destination and manual date/time must both survive the late classifier response
    expect(screen.getByTestId('capture-kind-reminder')).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(screen.getByTestId('capture-kind-memory')).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    expect(dateInput.value).toBe('2026-06-05')
    expect(timePicker.value).toBe('16:15')

    fireEvent.click(screen.getByTestId('quick-capture-save-btn'))

    const expectedIso = new Date(2026, 5, 5, 16, 15, 0, 0).toISOString()
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/capture/commit',
        expect.objectContaining({
          kind: 'reminder',
          fire_at_utc: expectedIso,
        }),
      )
    })
  })

  it('hides the mic button on Windows and Linux desktop shells even when webkitSpeechRecognition exists', () => {
    class FakeSpeechRecognition {}
    Object.defineProperty(window, 'webkitSpeechRecognition', {
      configurable: true,
      writable: true,
      value: FakeSpeechRecognition,
    })

    try {
      window.yourOSNative = { isDesktopApp: true, platform: 'linux', invoke: vi.fn() }
      const { unmount } = render(<QuickCaptureModal open={true} onClose={vi.fn()} />)
      expect(screen.queryByTestId('quick-capture-mic-btn')).not.toBeInTheDocument()
      unmount()

      window.yourOSNative = { isDesktopApp: true, platform: 'windows', invoke: vi.fn() }
      const { unmount: unmountWin } = render(<QuickCaptureModal open={true} onClose={vi.fn()} />)
      expect(screen.queryByTestId('quick-capture-mic-btn')).not.toBeInTheDocument()
      unmountWin()

      window.yourOSNative = { isNativeMacApp: true, invoke: vi.fn() }
      const { unmount: unmountMac } = render(<QuickCaptureModal open={true} onClose={vi.fn()} />)
      expect(screen.getByTestId('quick-capture-mic-btn')).toBeInTheDocument()
      unmountMac()

      window.yourOSNative = {
        isDesktopApp: true,
        platform: 'windows',
        voiceCaptureVerified: true,
        invoke: vi.fn(),
      }
      render(<QuickCaptureModal open={true} onClose={vi.fn()} />)
      expect(screen.getByTestId('quick-capture-mic-btn')).toBeInTheDocument()
    } finally {
      delete window.yourOSNative
      clearSpeechGlobals()
    }
  })
})

describe('TopBar Quick Capture trigger and shortcut', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.clearAllMocks()
    clearSpeechGlobals()
    useNotificationStore.setState({
      notifications: [],
      toastIds: [],
      firedKeys: new Set<string>(),
      persistentToastIds: new Set<string>(),
    })
    useNotificationsStore.setState({
      notifications: [],
      wsConnected: false,
      snapshotReceived: false,
    })
    useAppStore.setState({
      osName: 'yourOS',
      chatOpen: false,
      chatWidth: 400,
    })
    fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({
        active: false,
        suppressed_count: 0,
        pending_digest: false,
      }),
    } as Response)
  })

  afterEach(() => {
    fetchSpy?.mockRestore()
  })

  it('opens QuickCaptureModal when clicking quick-capture-btn in TopBar and closes on Escape', async () => {
    render(
      <BrowserRouter>
        <TopBar />
      </BrowserRouter>,
    )
    await act(async () => {})

    expect(screen.queryByTestId('quick-capture-modal')).not.toBeInTheDocument()

    const btn = screen.getByTestId('quick-capture-btn')
    expect(btn).toHaveAttribute('aria-label', 'Quick capture')
    expect(btn).toHaveAttribute('title', 'Quick capture (Ctrl+Shift+K)')

    fireEvent.click(btn)
    expect(screen.getByTestId('quick-capture-modal')).toBeInTheDocument()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByTestId('quick-capture-modal')).not.toBeInTheDocument()
  })

  it('labels the quick capture shortcut with Cmd on a Mac', async () => {
    const platformSpy = vi.spyOn(window.navigator, 'platform', 'get').mockReturnValue('MacIntel')
    render(
      <BrowserRouter>
        <TopBar />
      </BrowserRouter>,
    )
    await act(async () => {})
    expect(screen.getByTestId('quick-capture-btn')).toHaveAttribute('title', 'Quick capture (Cmd+Shift+K)')
    platformSpy.mockRestore()
  })

  it('opens QuickCaptureModal when pressing Cmd+Shift+K', async () => {
    render(
      <BrowserRouter>
        <TopBar />
      </BrowserRouter>,
    )
    await act(async () => {})

    expect(screen.queryByTestId('quick-capture-modal')).not.toBeInTheDocument()

    fireEvent.keyDown(window, { key: 'K', metaKey: true, shiftKey: true })
    expect(screen.getByTestId('quick-capture-modal')).toBeInTheDocument()
  })
})
