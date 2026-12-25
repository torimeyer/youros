import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { SwitchNotice } from './SwitchNotice'

describe('SwitchNotice', () => {
  beforeEach(() => localStorage.clear())

  it('uses calm plain-English singular copy on the first switch', () => {
    render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    const notice = screen.getByRole('status')
    expect(notice).toHaveTextContent(
      'Gemini will include earlier messages from this chat so it has the full context.',
    )
    expect(notice.textContent ?? '').not.toContain('Switching to')
    expect(notice.textContent ?? '').not.toContain('That sends it to')
    expect(notice.textContent ?? '').not.toContain('\u2014')
  })

  it('uses calm plain-English plural copy when multiple new models are included', () => {
    render(<SwitchNotice going={['gemini', 'codex']} answered={['claude']} />)
    const notice = screen.getByRole('status')
    expect(notice).toHaveTextContent(
      'Gemini and Codex will include earlier messages from this chat so they have the full context.',
    )
    expect(notice.textContent ?? '').not.toContain('\u2014')
  })

  it.each([
    ['a new chat', ['gemini'], []],
    ['the same model', ['claude'], ['claude']],
    ['a model already in this chat', ['gemini'], ['claude', 'gemini']],
  ])('stays quiet for %s', (_name, going, answered) => {
    const { container } = render(<SwitchNotice going={going} answered={answered} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('is remembered per model after Keep context', () => {
    const first = render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    fireEvent.click(screen.getByRole('button', { name: 'Keep context' }))
    expect(first.container).toBeEmptyDOMElement()
    first.unmount()

    const again = render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(again.container).toBeEmptyDOMElement()
    again.unmount()

    render(<SwitchNotice going={['claude']} answered={['gemini']} />)
    expect(screen.getByRole('status')).toHaveTextContent(
      'Claude will include earlier messages from this chat so it has the full context.',
    )
  })

  it('shows Start fresh when onStartFresh is provided and invokes it cleanly', () => {
    const onStartFresh = vi.fn()
    render(
      <SwitchNotice
        going={['codex']}
        answered={['claude']}
        onStartFresh={onStartFresh}
      />,
    )

    const startFreshBtn = screen.getByTestId('switch-notice-start-fresh')
    expect(startFreshBtn).toHaveTextContent('Start fresh')
    fireEvent.click(startFreshBtn)

    expect(onStartFresh).toHaveBeenCalledTimes(1)
    // Choosing Start fresh should not suppress future notices when keeping context.
    expect(localStorage.getItem('youros-switch-notice-seen')).toBeNull()
  })

  it('hides Start fresh when onStartFresh is not provided', () => {
    render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(screen.queryByTestId('switch-notice-start-fresh')).toBeNull()
  })

  it('survives damaged saved data', () => {
    localStorage.setItem('youros-switch-notice-seen', '{broken')
    render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(screen.getByRole('status')).toBeInTheDocument()
  })
})
