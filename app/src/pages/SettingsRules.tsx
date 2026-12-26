import { Link } from "react-router-dom";
import PageShell from "../components/PageShell";
import { PageHeader } from "../components/ui";
import GuardrailsPanel, { type Rule } from "../components/GuardrailsPanel";

export type { Rule };

export default function SettingsRules() {
  return (
    <PageShell title="Rules" fullHeight>
      <div className="flex-1 overflow-y-auto px-6 pb-8 pt-2 max-w-4xl">
        <div className="mb-3">
          <Link
            to="/settings"
            data-testid="back-to-settings-link"
            className="inline-flex items-center gap-1.5 text-sm font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
          >
            ← Back to Settings
          </Link>
        </div>
        <PageHeader
          title="Agent Guardrails"
          subtitle="Safety defaults your agents follow automatically."
        />
        <GuardrailsPanel />
      </div>
    </PageShell>
  );
}
