import { beforeEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { SwitchNotice } from './SwitchNotice'

describe('SwitchNotice', () => {
  beforeEach(() => localStorage.clear())

  it('says which company gets the chat on the first switch', () => {
    render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(screen.getByRole('status')).toHaveTextContent('Gemini will get this chat so far')
    expect(screen.getByRole('status')).toHaveTextContent('sends it to Google')
  })

  it.each([
    ['a new chat', ['gemini'], []],
    ['the same model', ['claude'], ['claude']],
    ['a model already in this chat', ['gemini'], ['claude', 'gemini']],
  ])('stays quiet for %s', (_name, going, answered) => {
    const { container } = render(<SwitchNotice going={going} answered={answered} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('is remembered per model after Got it', () => {
    const first = render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    fireEvent.click(screen.getByText('Got it'))
    expect(first.container).toBeEmptyDOMElement()
    first.unmount()
    const again = render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(again.container).toBeEmptyDOMElement()
    again.unmount()
    render(<SwitchNotice going={['claude']} answered={['gemini']} />)
    expect(screen.getByRole('status')).toHaveTextContent('Anthropic')
  })

  it('survives damaged saved data', () => {
    localStorage.setItem('youros-switch-notice-seen', '{broken')
    render(<SwitchNotice going={['gemini']} answered={['claude']} />)
    expect(screen.getByRole('status')).toBeInTheDocument()
  })
})
