import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../lib/api';

export type SpecCompletionPolicy =
  | 'complete_on_merge'
  | 'require_review'
  | 'complete_on_report';

export type ExternalRuntimeId = 'claude' | 'gemini' | 'codex';

interface SpecSyncSettingsResponse {
  spec_completion_policy?: unknown;
  auto_create_spec_from_plans?: unknown;
}

export interface SpecCompletionPolicyOption {
  value: SpecCompletionPolicy;
  label: string;
  description: string;
}

export const SPEC_COMPLETION_POLICY_OPTIONS: readonly SpecCompletionPolicyOption[] = [
  {
    value: 'complete_on_merge',
    label: 'Complete when merged (Recommended)',
    description:
      'Automatically complete a spec after an explicit Closes S### commit lands on its target branch. Unmerged work and external reports stay in Ready for review.',
  },
  {
    value: 'require_review',
    label: 'Require review',
    description:
      'External sessions and merged commits report delivery evidence, and you confirm completion manually.',
  },
  {
    value: 'complete_on_report',
    label: 'Complete when reported',
    description:
      'Trust explicit completion reports from authorized external sessions immediately.',
  },
];

export interface ExternalRuntimeSnippetMeta {
  id: ExternalRuntimeId;
  label: string;
  filePath: string;
}

export const EXTERNAL_RUNTIME_SNIPPETS: readonly ExternalRuntimeSnippetMeta[] = [
  {
    id: 'claude',
    label: 'Claude Code',
    filePath: '~/claude/CLAUDE.md or ~/.claude/CLAUDE.md',
  },
  {
    id: 'gemini',
    label: 'Antigravity / Gemini',
    filePath: '~/.gemini/GEMINI.md',
  },
  {
    id: 'codex',
    label: 'Codex',
    filePath: '~/.codex/AGENTS.md',
  },
];

function normalizeSpecCompletionPolicy(value: unknown): SpecCompletionPolicy {
  if (
    value === 'complete_on_merge' ||
    value === 'require_review' ||
    value === 'complete_on_report'
  ) {
    return value;
  }
  return 'complete_on_merge';
}

function getLiveOrigin(): string {
  if (
    typeof window !== 'undefined' &&
    window.location?.origin &&
    window.location.origin !== 'null'
  ) {
    return window.location.origin;
  }
  return '';
}

export function buildExternalSessionRuleSnippet(
  _runtime: ExternalRuntimeId,
  origin: string,
  autoCreateSpecFromPlans: boolean,
): string {
  const cleanOrigin = origin.replace(/\/+$/, '');
  const lines = [
    '## yourOS Spec Sync (optional, conditional)',
    '',
    'When explicitly assigned a yourOS spec (or handed a yourOS Spec ID such as S###):',
    '- Preserve the Spec ID and linked repository across planning, commits, and status updates.',
    '- Follow the report-back instructions included in the supplied handoff prompt.',
    '- Report only acceptance criteria you actually verified, along with concrete evidence of what you ran and observed.',
    '- Reference the Spec ID in commits, and include `Closes S###` on the final commit when the work is finished.',
    '- Never merge, push, deploy, or restart a live app solely because a spec was implemented unless explicitly asked.',
    '- Never contact yourOS for unrelated tasks that do not belong to an assigned yourOS spec.',
  ];

  if (autoCreateSpecFromPlans) {
    const endpoint = cleanOrigin
      ? `${cleanOrigin}/api/specs/from-plan`
      : '/api/specs/from-plan';
    lines.push(
      `- When a newly approved plan is finalized in an external session, register it as a tracked spec via \`POST ${endpoint}\`.`,
    );
  }

  return lines.join('\n');
}

export default function SpecSyncSettingsCard() {
  const [policy, setPolicy] = useState<SpecCompletionPolicy>('complete_on_merge');
  const [autoCreateSpecFromPlans, setAutoCreateSpecFromPlans] = useState<boolean>(true);
  const [saveStatus, setSaveStatus] = useState<string | null>(null);
  const [saveIsError, setSaveIsError] = useState<boolean>(false);
  const [rulesOpen, setRulesOpen] = useState<boolean>(false);
  const [activeRuntime, setActiveRuntime] = useState<ExternalRuntimeId>('claude');
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'error'>('idle');

  const policyDirtyRef = useRef<boolean>(false);
  const autoCreateDirtyRef = useRef<boolean>(false);
  const statusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .get<SpecSyncSettingsResponse>('/settings')
      .then((data) => {
        if (cancelled || !data || typeof data !== 'object') return;
        if (!policyDirtyRef.current && data.spec_completion_policy !== undefined) {
          setPolicy(normalizeSpecCompletionPolicy(data.spec_completion_policy));
        }
        if (!autoCreateDirtyRef.current && data.auto_create_spec_from_plans !== undefined) {
          setAutoCreateSpecFromPlans(Boolean(data.auto_create_spec_from_plans));
        }
      })
      .catch(() => {
        // Keep safe defaults if initial settings fetch fails.
      });

    return () => {
      cancelled = true;
      if (statusTimerRef.current) clearTimeout(statusTimerRef.current);
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  const flashSaveStatus = (message: string, isError: boolean) => {
    setSaveStatus(message);
    setSaveIsError(isError);
    if (statusTimerRef.current) clearTimeout(statusTimerRef.current);
    if (!isError) {
      statusTimerRef.current = setTimeout(() => {
        setSaveStatus(null);
      }, 3000);
    }
  };

  const handlePolicyChange = async (nextPolicy: SpecCompletionPolicy) => {
    if (nextPolicy === policy) return;
    const previous = policy;
    policyDirtyRef.current = true;
    setPolicy(nextPolicy);
    setSaveStatus(null);
    setSaveIsError(false);

    try {
      await api.patch('/settings', { spec_completion_policy: nextPolicy });
      flashSaveStatus('Saved', false);
    } catch {
      setPolicy(previous);
      flashSaveStatus("Couldn't save your change. Try again.", true);
    }
  };

  const handleAutoCreateToggle = async () => {
    const previous = autoCreateSpecFromPlans;
    const next = !previous;
    autoCreateDirtyRef.current = true;
    setAutoCreateSpecFromPlans(next);
    setSaveStatus(null);
    setSaveIsError(false);

    try {
      await api.patch('/settings', { auto_create_spec_from_plans: next });
      flashSaveStatus('Saved', false);
    } catch {
      setAutoCreateSpecFromPlans(previous);
      flashSaveStatus("Couldn't save your change. Try again.", true);
    }
  };

  const selectedRuntime =
    EXTERNAL_RUNTIME_SNIPPETS.find((r) => r.id === activeRuntime) ??
    EXTERNAL_RUNTIME_SNIPPETS[0];

  const liveOrigin = getLiveOrigin();
  const activeSnippet = useMemo(
    () =>
      buildExternalSessionRuleSnippet(
        selectedRuntime.id,
        liveOrigin,
        autoCreateSpecFromPlans,
      ),
    [selectedRuntime.id, liveOrigin, autoCreateSpecFromPlans],
  );

  const handleCopySnippet = async () => {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(activeSnippet);
      } else {
        throw new Error('Clipboard unavailable');
      }
      setCopyStatus('copied');
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => setCopyStatus('idle'), 2500);
    } catch {
      setCopyStatus('error');
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => setCopyStatus('idle'), 3000);
    }
  };

  return (
    <div data-testid="spec-sync-settings-card" className="space-y-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-base font-semibold text-slate-900 dark:text-white">
            External spec sync
          </h3>
          <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
            Control how specs worked on in external coding sessions complete and sync back.
          </p>
        </div>
        {saveStatus && (
          <span
            data-testid="spec-sync-save-status"
            role={saveIsError ? 'alert' : 'status'}
            className={`text-xs font-medium shrink-0 ${
              saveIsError
                ? 'text-red-600 dark:text-red-400'
                : 'text-emerald-600 dark:text-emerald-400'
            }`}
          >
            {saveStatus}
          </span>
        )}
      </div>

      {/* 1. External spec completion policy */}
      <div>
        <p className="text-sm font-medium text-slate-800 dark:text-slate-200 mb-2">
          External spec completion policy
        </p>
        <div
          role="radiogroup"
          aria-label="External spec completion policy"
          className="space-y-2.5"
        >
          {SPEC_COMPLETION_POLICY_OPTIONS.map((opt) => {
            const selected = policy === opt.value;
            return (
              <label
                key={opt.value}
                data-testid={`spec-policy-option-${opt.value}`}
                className={`flex items-start gap-3 p-3.5 rounded-lg border cursor-pointer transition-colors ${
                  selected
                    ? 'border-blue-500 bg-blue-50/80 dark:border-blue-500/80 dark:bg-blue-950/35'
                    : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50 hover:border-slate-300 dark:hover:border-slate-600'
                }`}
              >
                <input
                  type="radio"
                  name="spec-completion-policy"
                  value={opt.value}
                  checked={selected}
                  onChange={() => handlePolicyChange(opt.value)}
                  data-testid={`spec-policy-radio-${opt.value}`}
                  className="mt-1 accent-blue-600 dark:accent-blue-500"
                />
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-medium text-slate-900 dark:text-slate-100">
                    {opt.label}
                  </p>
                  <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                    {opt.description}
                  </p>
                </div>
              </label>
            );
          })}
        </div>
      </div>

      {/* 2. Automatically track approved plans as specs */}
      <div className="pt-4 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between gap-4">
        <div className="pr-2">
          <p className="text-sm font-medium text-slate-900 dark:text-slate-100">
            Automatically track approved plans as specs
          </p>
          <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
            When enabled, the instructions below tell your external sessions to register each approved plan as a tracked spec with a Spec ID.
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={autoCreateSpecFromPlans}
          aria-label="Automatically track approved plans as specs"
          data-testid="spec-sync-auto-create-toggle"
          onClick={handleAutoCreateToggle}
          className={`relative w-11 h-6 rounded-full transition-colors flex-shrink-0 ${
            autoCreateSpecFromPlans ? 'bg-blue-600 dark:bg-blue-500' : 'bg-slate-300 dark:bg-slate-700'
          }`}
        >
          <span
            className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform ${
              autoCreateSpecFromPlans ? 'translate-x-5' : ''
            }`}
          />
        </button>
      </div>

      {/* 3. Opt-in Cross-Session AI Rule Snippets */}
      <div className="pt-4 border-t border-slate-200 dark:border-slate-800 space-y-3">
        <button
          type="button"
          data-testid="spec-sync-rules-toggle"
          aria-expanded={rulesOpen}
          onClick={() => setRulesOpen((prev) => !prev)}
          className="w-full flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-900/40 hover:bg-slate-100/80 dark:hover:bg-slate-800/70 text-left transition-colors"
        >
          <div>
            <span className="text-sm font-medium text-slate-900 dark:text-slate-100">
              Global AI instructions for external sessions (optional)
            </span>
            <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
              Copy a conditional rule block into your tool settings if you work on specs outside this window. Nothing is written automatically.
            </p>
          </div>
          <span
            aria-hidden="true"
            className={`text-xs text-slate-500 dark:text-slate-400 transition-transform shrink-0 ${
              rulesOpen ? 'rotate-180' : ''
            }`}
          >
            ▾
          </span>
        </button>

        {rulesOpen && (
          <div
            data-testid="spec-sync-rules-panel"
            className="rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900/60 p-4 space-y-3"
          >
            {/* Runtime tabs */}
            <div
              role="tablist"
              aria-label="External AI runtime"
              className="flex flex-wrap gap-2"
            >
              {EXTERNAL_RUNTIME_SNIPPETS.map((runtime) => {
                const isSelected = runtime.id === selectedRuntime.id;
                return (
                  <button
                    key={runtime.id}
                    type="button"
                    role="tab"
                    aria-selected={isSelected}
                    data-testid={`spec-sync-tab-${runtime.id}`}
                    onClick={() => {
                      setActiveRuntime(runtime.id);
                      setCopyStatus('idle');
                    }}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
                      isSelected
                        ? 'border-blue-600 bg-blue-600 text-white dark:border-blue-500 dark:bg-blue-600 dark:text-white'
                        : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-700'
                    }`}
                  >
                    {runtime.label}
                  </button>
                );
              })}
            </div>

            {/* Verified file path + Copy button */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div className="text-xs text-slate-600 dark:text-slate-300">
                <span>Paste into: </span>
                <code
                  data-testid="spec-sync-runtime-path"
                  className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-mono"
                >
                  {selectedRuntime.filePath}
                </code>
              </div>
              <button
                type="button"
                data-testid="spec-sync-copy-snippet"
                onClick={handleCopySnippet}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-blue-600 hover:bg-blue-500 text-white transition-colors shrink-0"
              >
                {copyStatus === 'copied'
                  ? 'Copied'
                  : copyStatus === 'error'
                    ? "Couldn't copy"
                    : 'Copy snippet'}
              </button>
            </div>

            {/* Snippet preview */}
            <pre
              data-testid="spec-sync-snippet-preview"
              className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800 text-xs text-slate-800 dark:text-slate-200 font-mono whitespace-pre-wrap break-words overflow-x-auto"
            >
              {activeSnippet}
            </pre>

            <p className="text-xs text-slate-500 dark:text-slate-400">
              Opt-in only: yourOS never modifies your local instruction files automatically, and this snippet contains no credentials.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
