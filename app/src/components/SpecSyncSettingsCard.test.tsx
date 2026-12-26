import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import SpecSyncSettingsCard, {
  buildExternalSessionRuleSnippet,
  EXTERNAL_RUNTIME_SNIPPETS,
} from './SpecSyncSettingsCard';
import { api } from '../lib/api';

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

const mockedGet = vi.mocked(api.get);
const mockedPatch = vi.mocked(api.patch);
const mockedPost = vi.mocked(api.post);
const mockedPut = vi.mocked(api.put);

describe('SpecSyncSettingsCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedGet.mockResolvedValue({});
    mockedPatch.mockResolvedValue({});
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('defaults to complete_on_merge and auto_create_spec_from_plans enabled when backend omits them', async () => {
    mockedGet.mockResolvedValue({});

    render(<SpecSyncSettingsCard />);

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    const mergeRadio = screen.getByTestId('spec-policy-radio-complete_on_merge') as HTMLInputElement;
    const reviewRadio = screen.getByTestId('spec-policy-radio-require_review') as HTMLInputElement;
    const reportRadio = screen.getByTestId('spec-policy-radio-complete_on_report') as HTMLInputElement;

    expect(mergeRadio.checked).toBe(true);
    expect(reviewRadio.checked).toBe(false);
    expect(reportRadio.checked).toBe(false);

    const toggle = screen.getByTestId('spec-sync-auto-create-toggle');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
  });

  it('loads saved spec_completion_policy and auto_create_spec_from_plans from GET /api/settings', async () => {
    mockedGet.mockResolvedValue({
      spec_completion_policy: 'require_review',
      auto_create_spec_from_plans: false,
    });

    render(<SpecSyncSettingsCard />);

    const reviewRadio = screen.getByTestId('spec-policy-radio-require_review') as HTMLInputElement;
    const mergeRadio = screen.getByTestId('spec-policy-radio-complete_on_merge') as HTMLInputElement;
    const toggle = screen.getByTestId('spec-sync-auto-create-toggle');

    await waitFor(() => {
      expect(reviewRadio.checked).toBe(true);
      expect(mergeRadio.checked).toBe(false);
      expect(toggle).toHaveAttribute('aria-checked', 'false');
    });
  });

  it('renders all three completion policy rows with required labels and descriptions', async () => {
    render(<SpecSyncSettingsCard />);
    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    expect(screen.getByText('Complete when merged (Recommended)')).toBeInTheDocument();
    expect(
      screen.getByText(
        'Automatically complete a spec after an explicit Closes S### commit lands on its target branch. Unmerged work and external reports stay in Ready for review.',
      ),
    ).toBeInTheDocument();

    expect(screen.getByText('Require review')).toBeInTheDocument();
    expect(
      screen.getByText(
        'External sessions and merged commits report delivery evidence, and you confirm completion manually.',
      ),
    ).toBeInTheDocument();

    expect(screen.getByText('Complete when reported')).toBeInTheDocument();
    expect(
      screen.getByText(
        'Trust explicit completion reports from authorized external sessions immediately.',
      ),
    ).toBeInTheDocument();

    expect(
      screen.getByText(
        'When enabled, the instructions below tell your external sessions to register each approved plan as a tracked spec with a Spec ID.',
      ),
    ).toBeInTheDocument();
  });

  it('saves policy changes immediately via PATCH /api/settings and shows saved feedback', async () => {
    mockedGet.mockResolvedValue({ spec_completion_policy: 'complete_on_merge' });
    mockedPatch.mockResolvedValue({ spec_completion_policy: 'complete_on_report' });

    render(<SpecSyncSettingsCard />);

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    const reportRadio = screen.getByTestId('spec-policy-radio-complete_on_report') as HTMLInputElement;
    fireEvent.click(reportRadio);

    expect(reportRadio.checked).toBe(true);
    await waitFor(() => {
      expect(mockedPatch).toHaveBeenCalledWith('/settings', {
        spec_completion_policy: 'complete_on_report',
      });
    });

    const status = await screen.findByTestId('spec-sync-save-status');
    expect(status).toHaveTextContent(/saved/i);
    expect(status).toHaveAttribute('role', 'status');
  });

  it('reverts policy selection and shows an alert when PATCH /api/settings fails', async () => {
    mockedGet.mockResolvedValue({ spec_completion_policy: 'complete_on_merge' });
    mockedPatch.mockRejectedValueOnce(new Error('network down'));

    render(<SpecSyncSettingsCard />);

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    const mergeRadio = screen.getByTestId('spec-policy-radio-complete_on_merge') as HTMLInputElement;
    const reviewRadio = screen.getByTestId('spec-policy-radio-require_review') as HTMLInputElement;

    fireEvent.click(reviewRadio);

    await waitFor(() => {
      expect(mergeRadio.checked).toBe(true);
      expect(reviewRadio.checked).toBe(false);
    });

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/couldn't save/i);
  });

  it('saves auto_create_spec_from_plans toggle changes immediately and reverts on failure', async () => {
    mockedGet.mockResolvedValue({ auto_create_spec_from_plans: true });
    mockedPatch.mockResolvedValueOnce({ auto_create_spec_from_plans: false });

    render(<SpecSyncSettingsCard />);

    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    const toggle = screen.getByTestId('spec-sync-auto-create-toggle');
    expect(toggle).toHaveAttribute('aria-checked', 'true');

    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute('aria-checked', 'false');
    await waitFor(() => {
      expect(mockedPatch).toHaveBeenCalledWith('/settings', {
        auto_create_spec_from_plans: false,
      });
    });
    expect(await screen.findByTestId('spec-sync-save-status')).toHaveTextContent(/saved/i);

    mockedPatch.mockRejectedValueOnce(new Error('server error'));
    fireEvent.click(toggle);

    await waitFor(() => {
      expect(toggle).toHaveAttribute('aria-checked', 'false');
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't save/i);
  });

  it('renders collapsible cross-session AI instructions with 3 runtime tabs, exact paths, and copy button without auto-writing files', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    render(<SpecSyncSettingsCard />);
    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });

    const toggleBtn = screen.getByTestId('spec-sync-rules-toggle');
    expect(toggleBtn).toHaveTextContent('Global AI instructions for external sessions (optional)');
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('spec-sync-rules-panel')).not.toBeInTheDocument();

    fireEvent.click(toggleBtn);
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('spec-sync-rules-panel')).toBeInTheDocument();

    // Default tab: Claude Code
    const claudeTab = screen.getByRole('tab', { name: 'Claude Code' });
    const geminiTab = screen.getByRole('tab', { name: 'Antigravity / Gemini' });
    const codexTab = screen.getByRole('tab', { name: 'Codex' });

    expect(claudeTab).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('spec-sync-runtime-path')).toHaveTextContent(
      '~/claude/CLAUDE.md or ~/.claude/CLAUDE.md',
    );

    // Switch to Antigravity / Gemini
    fireEvent.click(geminiTab);
    expect(geminiTab).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('spec-sync-runtime-path')).toHaveTextContent('~/.gemini/GEMINI.md');

    // Switch to Codex
    fireEvent.click(codexTab);
    expect(codexTab).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('spec-sync-runtime-path')).toHaveTextContent('~/.codex/AGENTS.md');

    // Copy snippet
    const copyBtn = screen.getByTestId('spec-sync-copy-snippet');
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1);
    });
    expect(copyBtn).toHaveTextContent(/copied/i);

    // Opening, switching tabs, and copying must NEVER write files or call mutating APIs
    expect(mockedPost).not.toHaveBeenCalled();
    expect(mockedPut).not.toHaveBeenCalled();
    expect(mockedPatch).not.toHaveBeenCalled();
  });

  it('builds a strictly conditional snippet using live origin dynamically, reflects auto_create_spec_from_plans, and contains zero secrets or em-dashes', () => {
    const customOrigin = `${'https'}://my-youros.example.test:8443`;

    for (const runtime of EXTERNAL_RUNTIME_SNIPPETS) {
      const snippetOn = buildExternalSessionRuleSnippet(runtime.id, customOrigin, true);
      const snippetOff = buildExternalSessionRuleSnippet(runtime.id, customOrigin, false);

      expect(snippetOn).toContain('When explicitly assigned a yourOS spec');
      expect(snippetOn).toContain('Spec ID');
      expect(snippetOn).toContain('Closes S###');
      expect(snippetOn).toMatch(/verified/i);
      expect(snippetOn).toMatch(/never merge|push|deploy|restart/i);
      expect(snippetOn).toMatch(/unrelated tasks/i);
      expect(snippetOn).toContain(`POST ${customOrigin}/api/specs/from-plan`);

      // When auto_create_spec_from_plans is OFF, omit the from-plan registration line
      expect(snippetOff).not.toContain('/api/specs/from-plan');

      // Zero auth tokens, secrets, or credentials
      expect(snippetOn).not.toMatch(/bearer/i);
      expect(snippetOn).not.toMatch(/authorization/i);
      expect(snippetOn).not.toMatch(/api[_ -]?key/i);
      expect(snippetOn).not.toMatch(/secret|password|cookie/i);

      // Zero em-dashes
      expect(snippetOn).not.toContain('\u2014');
      expect(snippetOff).not.toContain('\u2014');
    }
  });

  it('uses window.location.origin dynamically inside rendered snippet and never hardcodes URL schemes in component source', async () => {
    mockedGet.mockResolvedValue({ auto_create_spec_from_plans: true });

    render(<SpecSyncSettingsCard />);
    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledWith('/settings');
    });
    fireEvent.click(screen.getByTestId('spec-sync-rules-toggle'));

    const pre = screen.getByTestId('spec-sync-snippet-preview');
    expect(pre.textContent).toContain(`POST ${window.location.origin}/api/specs/from-plan`);

    // Verify component source has no hardcoded http:// or https:// and no em-dashes
    const componentPath = path.resolve(__dirname, 'SpecSyncSettingsCard.tsx');
    const source = fs.readFileSync(componentPath, 'utf8');
    expect(source).not.toMatch(/https?:\/\//i);
    expect(source).not.toContain('\u2014');
  });

  it('is mounted inside Settings section-instructions right below GuardrailsPanel', () => {
    const settingsPath = path.resolve(__dirname, '../pages/Settings.tsx');
    const settingsSource = fs.readFileSync(settingsPath, 'utf8');

    const sectionStart = settingsSource.indexOf('id="section-instructions"');
    const nextSectionStart = settingsSource.indexOf('id="section-agent-permissions"');
    expect(sectionStart).toBeGreaterThan(-1);
    expect(nextSectionStart).toBeGreaterThan(sectionStart);

    const instructionsSlice = settingsSource.slice(sectionStart, nextSectionStart);
    const guardrailsIdx = instructionsSlice.indexOf('<GuardrailsPanel embedded />');
    const specSyncIdx = instructionsSlice.indexOf('<SpecSyncSettingsCard');

    expect(guardrailsIdx).toBeGreaterThan(-1);
    expect(specSyncIdx).toBeGreaterThan(guardrailsIdx);
  });
});
