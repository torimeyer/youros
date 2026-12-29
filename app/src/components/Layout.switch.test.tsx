import { act, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { useAppStore } from '../stores/app'
import { Layout } from './Layout'

vi.mock('./Sidebar', () => ({ Sidebar: () => null }))
vi.mock('./ChatPanel', () => ({ ChatPanel: () => <Holds name="chat" /> }))
vi.mock('./UniversalSearch', () => ({ UniversalSearch: () => <Holds name="search" /> }))

let loaded = 'private'
/** Any part of the app that keeps what it loaded. */
function Holds({ name }: { name: string }) {
  const [data] = useState(loaded)
  return <p>{name}: {data}</p>
}

beforeEach(() => {
  loaded = 'private'
  window.matchMedia = vi.fn().mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })
  useAppStore.setState({ chatOpen: true })
})
afterEach(() => act(() => exitDemoMode()))

it.each([
  ['Demo Mode turns on', () => enterDemoMode()],
  ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
])('nothing any page had loaded stays on screen when %s', async (_what, change) => {
  render(
    <MemoryRouter><Routes><Route element={<Layout />}><Route index element={<Holds name="page" />} /></Route></Routes></MemoryRouter>,
  )
  for (const name of ['page', 'chat', 'search']) expect(await screen.findByText(`${name}: private`)).toBeInTheDocument()
  loaded = 'new'
  act(change)
  act(() => useAppStore.setState({ chatOpen: true }))
  expect(screen.queryByText(/private/)).not.toBeInTheDocument()
  expect(screen.getByText('page: new')).toBeInTheDocument()
})
