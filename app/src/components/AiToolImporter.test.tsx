import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import AiToolImporter from './AiToolImporter'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockApiGet = vi.mocked(api.get)
const mockApiPost = vi.mocked(api.post)

const SAMPLE_SOURCES = {
  sources: [
    {
      id: 'claude',
      name: 'Claude',
      available: true,
      path_hint: '~/.claude',
      item_count: 12,
      summary: 'Plans, project instructions, and saved memories',
    },
    {
      id: 'antigravity',
      name: 'Antigravity',
      available: true,
      path_hint: '~/.gemini/antigravity',
      item_count: 1,
      summary: 'Workspace artifacts and notes',
    },
    {
      id: 'codex',
      name: 'Codex',
      available: false,
      path_hint: '~/.codex',
      item_count: 0,
      summary: 'Not installed on this computer',
    },
  ],
}

const SAMPLE_CLAUDE_PREVIEW = {
  source: 'claude',
  available: true,
  items: [
    {
      id: 'claude:plan-1',
      kind: 'plan',
      title: 'Launch checklist',
      subtitle: '~/.claude/plans/launch-checklist.md',
      destination: 'specs',
      size_bytes: 2048,
      updated_at: '2026-12-20T10:00:00Z',
    },
    {
      id: 'claude:memory-1',
      kind: 'memory',
      title: 'Team preferences',
      subtitle: '~/.claude/projects/main/memory/MEMORY.md',
      destination: 'memory',
      size_bytes: 512,
      updated_at: '2026-12-21T12:00:00Z',
    },
    {
      id: 'claude:instructions-1',
      kind: 'instructions',
      title: 'Project guidelines',
      subtitle: '~/.claude/CLAUDE.md',
      destination: 'specs',
      size_bytes: 1024,
      updated_at: '2026-12-22T09:00:00Z',
    },
  ],
  skipped_secret_files: 2,
}

describe('AiToolImporter', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApiGet.mockImplementation((path: string) => {
      if (path === '/import/sources') return Promise.resolve(SAMPLE_SOURCES)
      if (path === '/import/preview/claude') return Promise.resolve(SAMPLE_CLAUDE_PREVIEW)
      if (path === '/import/preview/codex') {
        return Promise.resolve({
          source: 'codex',
          available: false,
          items: [],
          skipped_secret_files: 0,
        })
      }
      return Promise.resolve({})
    })
    mockApiPost.mockResolvedValue({
      ok: true,
      imported_count: 2,
      redacted_secrets_count: 1,
      imported: [
        { id: 'claude:plan-1', title: 'Launch checklist', destination: 'specs' },
        { id: 'claude:instructions-1', title: 'Project guidelines', destination: 'specs' },
      ],
    })
  })

  it('renders all three source cards with detected item counts and unavailable state', async () => {
    render(<AiToolImporter />)

    const card = screen.getByTestId('ai-tool-importer')
    expect(within(card).getByRole('heading', { name: 'Import from your AI tools' })).toBeInTheDocument()
    expect(
      within(card).getByText(
        'Bring in existing plans, project instructions, and memories from Claude, Antigravity, or Codex. Everything stays local and secret files are skipped automatically.'
      )
    ).toBeInTheDocument()

    const claudeBtn = screen.getByTestId('import-source-claude')
    const antigravityBtn = screen.getByTestId('import-source-antigravity')
    const codexBtn = screen.getByTestId('import-source-codex')

    expect(claudeBtn).toHaveTextContent('Import from Claude')
    expect(antigravityBtn).toHaveTextContent('Import from Antigravity')
    expect(codexBtn).toHaveTextContent('Import from Codex')

    await waitFor(() => {
      expect(mockApiGet).toHaveBeenCalledWith('/import/sources')
      expect(claudeBtn).toHaveTextContent('12 items found')
      expect(antigravityBtn).toHaveTextContent('1 item found')
      expect(codexBtn).toHaveTextContent('Not found on this computer')
    })
  })

  it('fetches preview on click and displays checklist items, badges, and skipped secret note', async () => {
    render(<AiToolImporter />)

    await waitFor(() => {
      expect(screen.getByTestId('import-source-claude')).toHaveTextContent('12 items found')
    })

    fireEvent.click(screen.getByTestId('import-source-claude'))

    const panel = await screen.findByTestId('import-preview-panel')
    expect(mockApiGet).toHaveBeenCalledWith('/import/preview/claude')

    expect(within(panel).getByText('Launch checklist')).toBeInTheDocument()
    expect(within(panel).getByText('Team preferences')).toBeInTheDocument()
    expect(within(panel).getByText('Project guidelines')).toBeInTheDocument()

    expect(within(panel).getByText('Plan')).toBeInTheDocument()
    expect(within(panel).getByText('Instructions')).toBeInTheDocument()
    expect(within(panel).getAllByText('Specs').length).toBeGreaterThanOrEqual(2)
    expect(within(panel).getAllByText('Memory').length).toBeGreaterThanOrEqual(1)

    expect(within(panel).getByText('Skipped 2 credential files automatically')).toBeInTheDocument()
    expect(screen.getByTestId('import-apply-btn')).toHaveTextContent('Import selected (3)')
  })

  it('toggles checkboxes, supports Clear and Select all, posts selected IDs, and shows confirmation banner', async () => {
    render(<AiToolImporter />)
    fireEvent.click(screen.getByTestId('import-source-claude'))

    const panel = await screen.findByTestId('import-preview-panel')

    // Clear all selections
    fireEvent.click(within(panel).getByRole('button', { name: 'Clear' }))
    expect(screen.getByTestId('import-apply-btn')).toHaveTextContent('Import selected (0)')
    expect(screen.getByTestId('import-apply-btn')).toBeDisabled()

    // Select all again
    fireEvent.click(within(panel).getByRole('button', { name: 'Select all' }))
    expect(screen.getByTestId('import-apply-btn')).toHaveTextContent('Import selected (3)')

    // Uncheck the second item (Team preferences)
    const checkboxes = within(panel).getAllByRole('checkbox') as HTMLInputElement[]
    expect(checkboxes).toHaveLength(3)
    fireEvent.click(checkboxes[1])
    expect(checkboxes[1].checked).toBe(false)
    expect(screen.getByTestId('import-apply-btn')).toHaveTextContent('Import selected (2)')

    // Submit import
    fireEvent.click(screen.getByTestId('import-apply-btn'))

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/import/apply', {
        source: 'claude',
        item_ids: ['claude:plan-1', 'claude:instructions-1'],
      })
    })

    const banner = await screen.findByTestId('import-result-banner')
    expect(banner).toHaveTextContent('Imported 2 items into yourOS.')
    expect(banner).toHaveTextContent('1 secret was redacted automatically.')
  })

  it('supports pasting a custom note into Specs via custom_upload even when source is unavailable locally', async () => {
    mockApiPost.mockResolvedValueOnce({
      ok: true,
      imported_count: 1,
      redacted_secrets_count: 0,
      imported: [{ id: 'custom-1', title: 'ChatGPT Roadmap', destination: 'specs' }],
    })

    render(<AiToolImporter />)

    await waitFor(() => {
      expect(screen.getByTestId('import-source-codex')).toHaveTextContent('Not found on this computer')
    })

    // Still clickable when unavailable locally
    fireEvent.click(screen.getByTestId('import-source-codex'))
    const panel = await screen.findByTestId('import-preview-panel')

    // Open collapsible custom upload form
    fireEvent.click(within(panel).getByRole('button', { name: /Paste or upload a file from Claude\.ai \/ ChatGPT/i }))

    fireEvent.change(screen.getByTestId('import-custom-title'), {
      target: { value: 'ChatGPT Roadmap' },
    })
    fireEvent.change(screen.getByTestId('import-custom-content'), {
      target: { value: '# Q3 Plan\nShip the importer.' },
    })

    const applyBtn = screen.getByTestId('import-apply-btn')
    expect(applyBtn).toHaveTextContent('Import selected (1)')
    expect(applyBtn).not.toBeDisabled()

    fireEvent.click(applyBtn)

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/import/apply', {
        source: 'codex',
        item_ids: [],
        custom_upload: {
          title: 'ChatGPT Roadmap',
          content: '# Q3 Plan\nShip the importer.',
          destination: 'specs',
        },
      })
    })

    const banner = await screen.findByTestId('import-result-banner')
    expect(banner).toHaveTextContent('Imported 1 item into yourOS.')
  })

  it('supports uploading a .md file into the custom upload form', async () => {
    render(<AiToolImporter />)
    fireEvent.click(screen.getByTestId('import-source-codex'))
    const panel = await screen.findByTestId('import-preview-panel')

    fireEvent.click(within(panel).getByRole('button', { name: /Paste or upload a file from Claude\.ai \/ ChatGPT/i }))

    const fileInput = screen.getByTestId('import-custom-file') as HTMLInputElement
    const file = new File(['# Exported Notes\nKeep replies concise.'], 'claude-notes.md', {
      type: 'text/markdown',
    })
    Object.defineProperty(file, 'text', {
      value: () => Promise.resolve('# Exported Notes\nKeep replies concise.'),
    })

    fireEvent.change(fileInput, { target: { files: [file] } })

    await waitFor(() => {
      expect((screen.getByTestId('import-custom-title') as HTMLInputElement).value).toBe('claude-notes')
      expect((screen.getByTestId('import-custom-content') as HTMLTextAreaElement).value).toBe(
        '# Exported Notes\nKeep replies concise.'
      )
    })
  })

  it('closes the preview panel when Cancel is clicked', async () => {
    render(<AiToolImporter />)
    fireEvent.click(screen.getByTestId('import-source-claude'))
    const panel = await screen.findByTestId('import-preview-panel')

    fireEvent.click(within(panel).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByTestId('import-preview-panel')).not.toBeInTheDocument()
  })

  it('handles empty legacy API responses and failed requests without crashing', async () => {
    mockApiGet.mockResolvedValueOnce({})
    const { unmount } = render(<AiToolImporter />)

    await waitFor(() => {
      expect(screen.getByTestId('import-source-claude')).toHaveTextContent('Not found on this computer')
      expect(screen.getByTestId('import-source-antigravity')).toHaveTextContent('Not found on this computer')
      expect(screen.getByTestId('import-source-codex')).toHaveTextContent('Not found on this computer')
    })
    unmount()

    mockApiGet.mockRejectedValueOnce(new Error('offline'))
    mockApiGet.mockRejectedValueOnce(new Error('preview failed'))
    render(<AiToolImporter />)

    await waitFor(() => {
      expect(screen.getByTestId('import-source-claude')).toHaveTextContent('Not found on this computer')
    })

    fireEvent.click(screen.getByTestId('import-source-claude'))
    const panel = await screen.findByTestId('import-preview-panel')
    expect(within(panel).getByRole('alert')).toHaveTextContent(/Could not scan/i)
  })

  it('renders Guardrail / Skill and Chat rules badges and supports custom upload to rules', async () => {
    mockApiGet.mockImplementation((path: string) => {
      if (path === '/import/sources') return Promise.resolve(SAMPLE_SOURCES)
      if (path === '/import/preview/antigravity') {
        return Promise.resolve({
          source: 'antigravity',
          available: true,
          items: [
            {
              id: 'ag:skill-plan-audit',
              kind: 'skill',
              title: 'Plan Audit',
              subtitle: 'Antigravity skill (plan-audit)',
              destination: 'rules',
              size_bytes: 1500,
              updated_at: '2026-12-24T10:00:00Z',
            },
          ],
          skipped_secret_files: 0,
        })
      }
      return Promise.resolve({})
    })
    mockApiPost.mockResolvedValueOnce({
      ok: true,
      imported_count: 2,
      redacted_secrets_count: 0,
      imported: [
        { id: 'ag:skill-plan-audit', title: 'Plan Audit', destination: 'rules' },
        { id: 'custom-rule', title: 'Personal Guardrails', destination: 'rules' },
      ],
    })

    render(<AiToolImporter />)
    fireEvent.click(screen.getByTestId('import-source-antigravity'))

    const panel = await screen.findByTestId('import-preview-panel')
    expect(within(panel).getByText('Plan Audit')).toBeInTheDocument()
    expect(within(panel).getByText('Guardrail / Skill')).toBeInTheDocument()
    expect(within(panel).getByText('Chat rules')).toBeInTheDocument()

    // Also open custom upload and choose the new rules destination
    fireEvent.click(within(panel).getByRole('button', { name: /Paste or upload a file from Claude\.ai \/ ChatGPT/i }))
    const destSelect = screen.getByTestId('import-custom-destination') as HTMLSelectElement
    expect(within(destSelect).getByRole('option', { name: 'Chat rules & guardrails' })).toBeInTheDocument()
    fireEvent.change(destSelect, { target: { value: 'rules' } })
    expect(destSelect.value).toBe('rules')

    fireEvent.change(screen.getByTestId('import-custom-title'), {
      target: { value: 'Personal Guardrails' },
    })
    fireEvent.change(screen.getByTestId('import-custom-content'), {
      target: { value: 'Always verify file paths before writing plans.' },
    })

    fireEvent.click(screen.getByTestId('import-apply-btn'))

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('/import/apply', {
        source: 'antigravity',
        item_ids: ['ag:skill-plan-audit'],
        custom_upload: {
          title: 'Personal Guardrails',
          content: 'Always verify file paths before writing plans.',
          destination: 'rules',
        },
      })
    })
  })
})
