import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import SpecTemplateDetailsModal from './SpecTemplateDetailsModal'

const sampleTemplate = {
  id: 'build-a-website',
  name: 'Build a Website',
  description: 'Plan, design, build, and review a new website end to end.',
  icon: 'web',
  acceptance_criteria: ['A short PRD exists.', 'The landing page renders.'],
  tasks: ['Write the PRD', 'Build the frontend landing page'],
}

describe('SpecTemplateDetailsModal', () => {
  it('opens the modal and submits with the user-entered plan name and note', async () => {
    const onSubmit = vi.fn()
    const onClose = vi.fn()

    render(
      <SpecTemplateDetailsModal
        open={true}
        template={sampleTemplate}
        onClose={onClose}
        onSubmit={onSubmit}
      />,
    )

    // Modal is visible and shows the template name and description.
    expect(screen.getByTestId('spec-template-details-modal')).toBeInTheDocument()
    expect(screen.getByTestId('spec-template-details-description')).toHaveTextContent(
      sampleTemplate.description,
    )

    // The plan name input is prefilled with the template's name so the
    // user can ship as-is or tweak it.
    const titleInput = screen.getByTestId('spec-template-title-input') as HTMLInputElement
    expect(titleInput.value).toBe('Build a Website')

    // User edits both fields.
    fireEvent.change(titleInput, { target: { value: 'Launch Marketing Site' } })
    const noteInput = screen.getByTestId('spec-template-note-input') as HTMLTextAreaElement
    fireEvent.change(noteInput, {
      target: { value: 'Ship by end of quarter for the PM community.' },
    })

    // Click Create plan. onSubmit fires with the exact entered fields.
    fireEvent.click(screen.getByTestId('spec-template-apply'))

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1)
    })
    expect(onSubmit).toHaveBeenCalledWith({
      title: 'Launch Marketing Site',
      note: 'Ship by end of quarter for the PM community.',
    })
  })

  it('does not render when closed', () => {
    const onSubmit = vi.fn()
    const onClose = vi.fn()

    render(
      <SpecTemplateDetailsModal
        open={false}
        template={sampleTemplate}
        onClose={onClose}
        onSubmit={onSubmit}
      />,
    )

    expect(screen.queryByTestId('spec-template-details-modal')).toBeNull()
  })

  it('disables Create plan when the name is empty', () => {
    const onSubmit = vi.fn()
    const onClose = vi.fn()

    render(
      <SpecTemplateDetailsModal
        open={true}
        template={sampleTemplate}
        onClose={onClose}
        onSubmit={onSubmit}
      />,
    )

    const titleInput = screen.getByTestId('spec-template-title-input') as HTMLInputElement
    fireEvent.change(titleInput, { target: { value: '   ' } })

    const applyButton = screen.getByTestId('spec-template-apply') as HTMLButtonElement
    expect(applyButton.disabled).toBe(true)

    fireEvent.click(applyButton)
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('gates submission on required user_inputs and submits structured inputs with title and note', async () => {
    const onSubmit = vi.fn()
    const onClose = vi.fn()
    const templateWithInputs = {
      id: 'new-feature',
      name: 'New Feature',
      description: 'Define, build, and verify a new product capability.',
      icon: 'auto_awesome',
      acceptance_criteria: ['Feature works end to end.'],
      tasks: ['Implement the feature', 'Add tests'],
      user_inputs: [
        {
          key: 'goal',
          label: 'What should this feature do?',
          placeholder: 'Describe the core capability',
          type: 'textarea' as const,
          required: true,
        },
        {
          key: 'audience',
          label: 'Who is this for?',
          placeholder: 'Target user group',
          type: 'text' as const,
          required: false,
        },
        {
          key: 'deadline',
          label: 'Target date',
          placeholder: 'Optional date',
          type: 'text' as const,
          required: false,
        },
      ],
    }

    render(
      <SpecTemplateDetailsModal
        open={true}
        template={templateWithInputs}
        onClose={onClose}
        onSubmit={onSubmit}
      />,
    )

    const applyButton = screen.getByTestId('spec-template-apply') as HTMLButtonElement
    // Required input is empty, so Create spec stays disabled.
    expect(applyButton.disabled).toBe(true)
    fireEvent.click(applyButton)
    expect(onSubmit).not.toHaveBeenCalled()

    // Whitespace-only still keeps it disabled.
    const goalInput = screen.getByPlaceholderText('Describe the core capability') as HTMLTextAreaElement
    fireEvent.change(goalInput, { target: { value: '   ' } })
    expect(applyButton.disabled).toBe(true)

    // Filling the required input enables submission. Leave deadline blank/whitespace.
    fireEvent.change(goalInput, { target: { value: '  Add keyboard shortcuts  ' } })
    const audienceInput = screen.getByPlaceholderText('Target user group') as HTMLInputElement
    fireEvent.change(audienceInput, { target: { value: '  Power users  ' } })
    const deadlineInput = screen.getByPlaceholderText('Optional date') as HTMLInputElement
    fireEvent.change(deadlineInput, { target: { value: '   ' } })

    expect(applyButton.disabled).toBe(false)
    fireEvent.click(applyButton)

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1)
    })
    expect(onSubmit).toHaveBeenCalledWith({
      title: 'New Feature',
      note: 'What should this feature do?: Add keyboard shortcuts\nWho is this for?: Power users',
      inputs: {
        goal: 'Add keyboard shortcuts',
        audience: 'Power users',
      },
    })
  })
})
