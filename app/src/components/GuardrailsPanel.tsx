import { useCallback, useEffect, useMemo, useState } from "react";
import ConfirmModal from "./ConfirmModal";
import RuleActivityModal from "./RuleActivityModal";
import { api } from "../lib/api";

// ---- Types from /api/rules ----

export type ParamType = "list[str]" | "int" | "bool" | "str" | string;

export interface RuleParamMeta {
  type: ParamType;
  label: string;
  help?: string;
}

export interface RuleMeta {
  title: string;
  description: string;
  category: string;
  params: Record<string, RuleParamMeta>;
}

export interface Rule {
  key: string;
  enabled: boolean;
  params: Record<string, unknown>;
  meta: RuleMeta;
  default_enabled: boolean;
  source: "default" | "user" | string;
}

export const EVERYDAY_GUARDRAIL_KEYS = [
  "bash_guards",
  "home_scan_guard",
  "isolation_bridge",
  "post_commit_auto_close",
  "incremental_commit_warning",
] as const;

const EVERYDAY_GUARDRAIL_COPY: Record<
  string,
  { title: string; description: string }
> = {
  bash_guards: {
    title: "Block risky shell commands",
    description:
      "Prevents hanging network calls without timeouts, accidental dev-server starts, and unlabeled git stashes.",
  },
  home_scan_guard: {
    title: "Protect personal Mac folders",
    description:
      "Stops agents from scanning your home folder, Desktop, Documents, Downloads, or iCloud Drive.",
  },
  isolation_bridge: {
    title: "Isolate editing agents in separate copies",
    description:
      "Routes code-editing agent requests into isolated git worktrees while letting read-only lookups run directly.",
  },
  post_commit_auto_close: {
    title: "Auto-close tasks from commits",
    description:
      "Closes linked tasks automatically when a commit message references them.",
  },
  incremental_commit_warning: {
    title: "Warn when too many uncommitted files pile up",
    description:
      "Reminds you to commit your work before stacking too many unsaved file changes.",
  },
};

function getRuleDisplay(rule: Rule): { title: string; description: string } {
  const fallback = EVERYDAY_GUARDRAIL_COPY[rule.key];
  const title = rule.meta?.title?.trim() || fallback?.title || rule.key;
  const description =
    rule.meta?.description?.trim() || fallback?.description || "";
  return { title, description };
}

function normalizeRulesResponse(payload: unknown): Rule[] {
  if (Array.isArray(payload)) {
    return payload as Rule[];
  }
  if (
    payload &&
    typeof payload === "object" &&
    Array.isArray((payload as { rules?: unknown }).rules)
  ) {
    return (payload as { rules: Rule[] }).rules;
  }
  return [];
}

// ---- Small toast ----

interface ToastState {
  id: number;
  kind: "success" | "error";
  message: string;
}

function Toast({ toast }: { toast: ToastState | null }) {
  if (!toast) return null;
  const cls =
    toast.kind === "success"
      ? "bg-emerald-700 dark:bg-green-900/95 border-emerald-600 dark:border-green-700 text-white"
      : "bg-red-700 dark:bg-red-900/95 border-red-600 dark:border-red-700 text-white";
  return (
    <div
      role="status"
      aria-live="polite"
      data-testid={`toast-${toast.kind}`}
      className={`fixed bottom-6 right-6 z-50 border rounded-lg px-4 py-3 text-sm shadow-2xl ${cls}`}
    >
      {toast.message}
    </div>
  );
}

// ---- Toggle ----

function Toggle({
  checked,
  onChange,
  testId,
  disabled,
  label,
}: {
  checked: boolean;
  onChange: () => void;
  testId?: string;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onChange}
      className={`relative w-11 h-6 rounded-full transition-colors flex-shrink-0 ${
        checked ? "bg-blue-500" : "bg-slate-200 dark:bg-slate-700"
      } ${disabled ? "opacity-50 cursor-not-allowed" : ""}`}
    >
      <span
        className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform ${
          checked ? "translate-x-5" : ""
        }`}
      />
    </button>
  );
}

// ---- Param editors ----

function paramToInputString(value: unknown, type: ParamType): string {
  if (type === "list[str]") {
    if (Array.isArray(value)) return value.join(", ");
    return "";
  }
  if (type === "int") {
    if (typeof value === "number") return String(value);
    if (typeof value === "string") return value;
    return "";
  }
  if (typeof value === "string") return value;
  if (value == null) return "";
  return String(value);
}

function parseParamInput(raw: string, type: ParamType): unknown {
  if (type === "list[str]") {
    return raw
      .split(",")
      .map((s) => s.trim())
      .filter((s) => s.length > 0);
  }
  if (type === "int") {
    const n = parseInt(raw, 10);
    return Number.isNaN(n) ? 0 : n;
  }
  return raw;
}

interface ParamFieldProps {
  ruleKey: string;
  paramKey: string;
  meta: RuleParamMeta;
  value: unknown;
  onCommit: (paramKey: string, newValue: unknown) => void;
}

function ParamField({
  ruleKey,
  paramKey,
  meta,
  value,
  onCommit,
}: ParamFieldProps) {
  const testIdBase = `rule-${ruleKey}-param-${paramKey}`;
  if (meta.type === "bool") {
    const checked = Boolean(value);
    return (
      <label className="flex items-start gap-2.5 text-sm text-slate-700 dark:text-slate-300 cursor-pointer">
        <input
          type="checkbox"
          data-testid={testIdBase}
          checked={checked}
          onChange={() => onCommit(paramKey, !checked)}
          className="mt-0.5 w-4 h-4 rounded border-slate-300 dark:border-slate-600 bg-slate-50 dark:bg-slate-800 text-blue-600 focus:ring-blue-500"
        />
        <span className="flex flex-col">
          <span className="font-medium text-slate-800 dark:text-slate-200 text-xs">
            {meta.label}
          </span>
          {meta.help && (
            <span className="text-slate-500 dark:text-slate-400 text-xs mt-0.5">
              {meta.help}
            </span>
          )}
        </span>
      </label>
    );
  }

  return (
    <ParamTextLikeField
      ruleKey={ruleKey}
      paramKey={paramKey}
      meta={meta}
      value={value}
      onCommit={onCommit}
    />
  );
}

function ParamTextLikeField({
  ruleKey,
  paramKey,
  meta,
  value,
  onCommit,
}: ParamFieldProps) {
  const initial = paramToInputString(value, meta.type);
  const [draft, setDraft] = useState(initial);

  useEffect(() => {
    setDraft(paramToInputString(value, meta.type));
    // Re-sync draft when the upstream rule value changes (e.g. after reset).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const testIdBase = `rule-${ruleKey}-param-${paramKey}`;
  const commit = () => {
    const parsed = parseParamInput(draft, meta.type);
    const same =
      meta.type === "list[str]"
        ? Array.isArray(value) &&
          Array.isArray(parsed) &&
          (value as unknown[]).length === (parsed as unknown[]).length &&
          (value as unknown[]).every(
            (v, i) => v === (parsed as unknown[])[i],
          )
        : parsed === value;
    if (!same) onCommit(paramKey, parsed);
  };

  const inputType = meta.type === "int" ? "number" : "text";

  return (
    <label className="flex flex-col gap-1 text-xs">
      <span className="font-medium text-slate-700 dark:text-slate-300">
        {meta.label}
      </span>
      {meta.help && (
        <span className="text-slate-500 dark:text-slate-400 text-xs">
          {meta.help}
        </span>
      )}
      <input
        type={inputType}
        data-testid={testIdBase}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        className="bg-slate-50 dark:bg-slate-800 border border-slate-300 dark:border-slate-700 text-slate-900 dark:text-white text-sm rounded-md px-2.5 py-1.5 focus:outline-none focus:border-blue-500"
      />
    </label>
  );
}

// ---- Compact rule row ----

interface RuleRowProps {
  rule: Rule;
  expanded: boolean;
  onToggleExpand: (ruleKey: string) => void;
  onToggle: (rule: Rule, next: boolean) => void;
  onParamChange: (rule: Rule, paramKey: string, value: unknown) => void;
  onReset: (rule: Rule) => void;
  onOpenActivity: (rule: Rule) => void;
}

function RuleRow({
  rule,
  expanded,
  onToggleExpand,
  onToggle,
  onParamChange,
  onReset,
  onOpenActivity,
}: RuleRowProps) {
  const { title, description } = getRuleDisplay(rule);
  const paramEntries = Object.entries(rule.meta?.params ?? {});

  return (
    <div data-testid={`rule-card-${rule.key}`} className="px-4 py-3">
      <div className="flex items-center justify-between gap-4">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h4 className="text-sm font-medium text-slate-900 dark:text-slate-100">
              {title}
            </h4>
            {rule.source === "user" && (
              <span
                data-testid={`rule-source-${rule.key}`}
                className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:border-blue-500/30"
              >
                Customized
              </span>
            )}
          </div>
          {description && (
            <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
              {description}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <button
            type="button"
            data-testid={`rule-customize-${rule.key}`}
            aria-expanded={expanded}
            onClick={() => onToggleExpand(rule.key)}
            className={`px-2.5 py-1 text-xs font-medium rounded-md border transition-colors ${
              expanded
                ? "border-blue-300 dark:border-blue-500/40 bg-blue-50 dark:bg-blue-500/10 text-blue-700 dark:text-blue-300"
                : "border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white"
            }`}
          >
            Customize
          </button>
          <Toggle
            checked={rule.enabled}
            onChange={() => onToggle(rule, !rule.enabled)}
            testId={`rule-toggle-${rule.key}`}
            label={`Enable ${title}`}
          />
        </div>
      </div>

      {expanded && (
        <div
          data-testid={`rule-drawer-${rule.key}`}
          className="mt-3 pt-3 border-t border-slate-200/80 dark:border-slate-800/80 space-y-3"
        >
          {paramEntries.length > 0 ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {paramEntries.map(([paramKey, paramMeta]) => (
                <ParamField
                  key={paramKey}
                  ruleKey={rule.key}
                  paramKey={paramKey}
                  meta={paramMeta}
                  value={rule.params?.[paramKey]}
                  onCommit={(pk, v) => onParamChange(rule, pk, v)}
                />
              ))}
            </div>
          ) : (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              No extra settings for this guardrail.
            </p>
          )}

          <div className="flex items-center gap-4 pt-1 text-xs">
            <button
              type="button"
              data-testid={`rule-reset-${rule.key}`}
              onClick={() => onReset(rule)}
              className="text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
            >
              Reset to default
            </button>
            <button
              type="button"
              data-testid={`rule-activity-link-${rule.key}`}
              onClick={() => onOpenActivity(rule)}
              className="text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors"
            >
              Recent activity
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

// ---- GuardrailsPanel ----

export interface GuardrailsPanelProps {
  embedded?: boolean;
}

export function GuardrailsPanel({ embedded = false }: GuardrailsPanelProps) {
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [resetAllOpen, setResetAllOpen] = useState(false);
  const [activityRule, setActivityRule] = useState<Rule | null>(null);

  const showToast = useCallback(
    (kind: "success" | "error", message: string) => {
      const t: ToastState = { id: Date.now(), kind, message };
      setToast(t);
      setTimeout(() => {
        setToast((current) => (current && current.id === t.id ? null : current));
      }, 3000);
    },
    [],
  );

  const loadRules = useCallback(async () => {
    setLoadError(null);
    try {
      const payload = await api.get<Rule[] | { rules?: Rule[] }>("/rules");
      setRules(normalizeRulesResponse(payload));
    } catch {
      setLoadError("Couldn't load rules. Try again.");
    }
  }, []);

  useEffect(() => {
    loadRules();
  }, [loadRules]);

  const { primaryRules, advancedRules } = useMemo(() => {
    const list = rules ?? [];
    const byKey = new Map(list.map((r) => [r.key, r]));
    const everydaySet = new Set<string>(EVERYDAY_GUARDRAIL_KEYS);
    const curated: Rule[] = [];
    for (const key of EVERYDAY_GUARDRAIL_KEYS) {
      const found = byKey.get(key);
      if (found) curated.push(found);
    }
    const rest = list.filter((r) => !everydaySet.has(r.key));

    // If none of the everyday guardrail keys are present, show every rule directly.
    if (curated.length === 0) {
      return { primaryRules: list, advancedRules: [] as Rule[] };
    }
    return { primaryRules: curated, advancedRules: rest };
  }, [rules]);

  const toggleExpand = useCallback((ruleKey: string) => {
    setExpandedKeys((prev) => ({ ...prev, [ruleKey]: !prev[ruleKey] }));
  }, []);

  const patchRule = useCallback(
    async (
      rule: Rule,
      body: { enabled?: boolean; params?: Record<string, unknown> },
    ) => {
      const prevSnapshot = rules;
      setRules((current) =>
        (current ?? []).map((r) =>
          r.key !== rule.key
            ? r
            : {
                ...r,
                enabled: body.enabled !== undefined ? body.enabled : r.enabled,
                params: body.params
                  ? { ...r.params, ...body.params }
                  : r.params,
                source: "user",
              },
        ),
      );
      try {
        const updated = await api.put<Rule>(
          `/rules/${encodeURIComponent(rule.key)}`,
          body,
        );
        setRules((current) =>
          (current ?? []).map((r) => (r.key === updated.key ? updated : r)),
        );
        showToast("success", "Saved. Active on next tool call.");
      } catch {
        setRules(prevSnapshot ?? null);
        showToast("error", "Couldn't save. Try again.");
      }
    },
    [rules, showToast],
  );

  const handleToggle = useCallback(
    (rule: Rule, next: boolean) => {
      patchRule(rule, { enabled: next });
    },
    [patchRule],
  );

  const handleParamChange = useCallback(
    (rule: Rule, paramKey: string, value: unknown) => {
      patchRule(rule, { params: { [paramKey]: value } });
    },
    [patchRule],
  );

  const handleResetRule = useCallback(
    async (rule: Rule) => {
      try {
        await api.post("/rules/reset", { key: rule.key });
        showToast("success", "Saved. Active on next tool call.");
        await loadRules();
      } catch {
        showToast("error", "Couldn't save. Try again.");
      }
    },
    [loadRules, showToast],
  );

  const handleResetAll = useCallback(async () => {
    setResetAllOpen(false);
    try {
      await api.post("/rules/reset", {});
      showToast("success", "Saved. Active on next tool call.");
      await loadRules();
    } catch {
      showToast("error", "Couldn't save. Try again.");
    }
  }, [loadRules, showToast]);

  const activeActivityDisplay = activityRule
    ? getRuleDisplay(activityRule)
    : null;

  return (
    <div data-testid="guardrails-panel" className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        {embedded ? (
          <div>
            <h3 className="text-base font-semibold text-slate-900 dark:text-white">
              Agent Guardrails
            </h3>
            <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
              Safety defaults your agents follow automatically.
            </p>
          </div>
        ) : (
          <div>
            <p className="text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
              Everyday guardrails
            </p>
          </div>
        )}
        <button
          type="button"
          data-testid="reset-all-rules"
          onClick={() => setResetAllOpen(true)}
          className="px-3 py-1.5 text-xs font-medium border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800/80 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white rounded-lg transition-colors shrink-0"
        >
          Reset all
        </button>
      </div>

      {loadError && (
        <div
          className="bg-red-50 dark:bg-red-900/40 border border-red-200 dark:border-red-800 text-red-700 dark:text-red-200 text-sm rounded-lg px-4 py-3"
          data-testid="rules-load-error"
        >
          {loadError}
        </div>
      )}

      {rules && rules.length === 0 && !loadError && (
        <div
          className="text-slate-500 dark:text-slate-400 text-sm"
          data-testid="rules-empty"
        >
          No rules available.
        </div>
      )}

      {primaryRules.length > 0 && (
        <div
          data-testid="primary-rules-list"
          className="bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-xl divide-y divide-slate-200/80 dark:divide-slate-800/80"
        >
          {primaryRules.map((rule) => (
            <RuleRow
              key={rule.key}
              rule={rule}
              expanded={Boolean(expandedKeys[rule.key])}
              onToggleExpand={toggleExpand}
              onToggle={handleToggle}
              onParamChange={handleParamChange}
              onReset={handleResetRule}
              onOpenActivity={(r) => setActivityRule(r)}
            />
          ))}
        </div>
      )}

      {advancedRules.length > 0 && (
        <div className="space-y-2">
          <button
            type="button"
            data-testid="advanced-rules-toggle"
            aria-expanded={advancedOpen}
            onClick={() => setAdvancedOpen((prev) => !prev)}
            className="w-full flex items-center justify-between gap-3 px-4 py-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/40 hover:bg-slate-100/80 dark:hover:bg-slate-900/70 text-left transition-colors"
          >
            <div>
              <span className="text-sm font-medium text-slate-800 dark:text-slate-200">
                Advanced hook rules ({advancedRules.length})
              </span>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                Internal developer hooks for power users.
              </p>
            </div>
            <span
              aria-hidden="true"
              className={`text-xs text-slate-500 dark:text-slate-400 transition-transform ${
                advancedOpen ? "rotate-180" : ""
              }`}
            >
              ▾
            </span>
          </button>

          {advancedOpen && (
            <div
              data-testid="advanced-rules-list"
              className="bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-xl divide-y divide-slate-200/80 dark:divide-slate-800/80"
            >
              {advancedRules.map((rule) => (
                <RuleRow
                  key={rule.key}
                  rule={rule}
                  expanded={Boolean(expandedKeys[rule.key])}
                  onToggleExpand={toggleExpand}
                  onToggle={handleToggle}
                  onParamChange={handleParamChange}
                  onReset={handleResetRule}
                  onOpenActivity={(r) => setActivityRule(r)}
                />
              ))}
            </div>
          )}
        </div>
      )}

      <ConfirmModal
        open={resetAllOpen}
        title="Reset all rules?"
        message="This removes every change you made and puts each rule back to its default setting. You can change them again afterwards."
        confirmLabel="Reset all"
        cancelLabel="Cancel"
        danger
        onConfirm={handleResetAll}
        onCancel={() => setResetAllOpen(false)}
      />

      <RuleActivityModal
        open={activityRule != null}
        ruleKey={activityRule?.key ?? ""}
        ruleTitle={activeActivityDisplay?.title ?? ""}
        onClose={() => setActivityRule(null)}
      />

      <Toast toast={toast} />
    </div>
  );
}

export default GuardrailsPanel;
