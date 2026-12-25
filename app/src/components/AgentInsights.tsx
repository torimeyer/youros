import { useState, useEffect } from "react";
import Icon from "./Icon";
import { api } from "../lib/api";
import { Card, Button } from "./ui";

export interface Recommendation {
  type: string;
  severity: "info" | "tip" | "warning" | string;
  message: string;
  related_template_id?: string | null;
}

export interface TemplateStat {
  template_id: string;
  template_name: string;
  spawn_count: number;
  completed_count: number;
  failed_count?: number;
  abandoned_count?: number;
  success_rate: number;
  median_duration_sec: number | null;
}

export interface AdjustmentSuggestion {
  type: string;
  value?: unknown;
  reason: string;
}

export interface Adjustment {
  template_id?: string;
  template_name: string;
  consecutive_failures: number;
  suggestions: AdjustmentSuggestion[];
}

export interface ProvenTemplate {
  template_id?: string;
  template_name: string;
  spawn_count: number;
  success_rate: number;
  promoted_at?: string;
}

const SEVERITY_STYLES: Record<string, { bg: string; text: string; icon: string }> = {
  warning: { bg: "bg-amber-500/10", text: "text-amber-600 dark:text-amber-400", icon: "warning" },
  tip: { bg: "bg-blue-500/10", text: "text-blue-600 dark:text-blue-400", icon: "lightbulb" },
  info: { bg: "bg-slate-500/10", text: "text-slate-600 dark:text-slate-400", icon: "info" },
  high: { bg: "bg-red-500/10", text: "text-red-600 dark:text-red-400", icon: "error" },
  medium: { bg: "bg-amber-500/10", text: "text-amber-600 dark:text-amber-400", icon: "warning" },
  low: { bg: "bg-slate-500/10", text: "text-slate-600 dark:text-slate-400", icon: "info" },
};

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "n/a";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const mins = Math.floor(seconds / 60);
  const secs = Math.round(seconds % 60);
  return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
}

function formatRate(rate: number): string {
  if (!Number.isFinite(rate)) return "0%";
  return `${Math.round(rate * 100)}%`;
}

function formatRunCount(count: number): string {
  const safe = Number.isFinite(count) ? count : 0;
  return `${safe} ${safe === 1 ? "run" : "runs"}`;
}

function formatOutcomeSummary(stat: TemplateStat): string {
  const failed = stat.failed_count ?? 0;
  const cancelled = stat.abandoned_count ?? 0;
  const parts: string[] = [];
  if (failed > 0) parts.push(`${failed} failed`);
  if (cancelled > 0) parts.push(`${cancelled} cancelled/interrupted`);
  return parts.length > 0 ? parts.join(", ") : "0 failed";
}

export interface AgentInsightsProps {
  embedded?: boolean;
}

export default function AgentInsights({ embedded = false }: AgentInsightsProps) {
  const [recommendations, setRecommendations] = useState<Recommendation[]>([]);
  const [stats, setStats] = useState<TemplateStat[]>([]);
  const [adjustments, setAdjustments] = useState<Adjustment[]>([]);
  const [proven, setProven] = useState<ProvenTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [promoting, setPromoting] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const [recsData, statsData, adjData, provenData] = await Promise.all([
          api.get<{ recommendations: Recommendation[] }>("/agent-patterns/recommendations"),
          api.get<{ stats: TemplateStat[] }>("/agent-patterns/template-stats"),
          api.get<{ adjustments: Adjustment[] }>("/agent-patterns/adjustments"),
          api.get<{ proven: ProvenTemplate[] }>("/agent-patterns/proven"),
        ]);
        if (cancelled) return;
        setRecommendations(recsData.recommendations || []);
        setStats(statsData.stats || []);
        setAdjustments(adjData.adjustments || []);
        setProven(provenData.proven || []);
      } catch {
        // graceful empty state
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, []);

  const handlePromote = async (templateName: string) => {
    setPromoting(templateName);
    try {
      await api.post(`/agent-patterns/promote/${encodeURIComponent(templateName)}`, {});
      const data = await api.get<{ proven: ProvenTemplate[] }>("/agent-patterns/proven");
      setProven(data.proven || []);
    } catch {
      // qualification check failed
    } finally {
      setPromoting(null);
    }
  };

  if (loading) {
    if (embedded) return null;
    return (
      <div className="flex items-center justify-center py-16">
        <Icon name="autorenew" size={24} className="animate-spin text-slate-500" />
      </div>
    );
  }

  const hasData = stats.length > 0;
  if (embedded && !hasData && recommendations.length === 0 && adjustments.length === 0) {
    return null;
  }

  const templateNameById = new Map<string, string>(
    stats.map((s) => [s.template_id, s.template_name]),
  );

  return (
    <div
      className={
        embedded
          ? "mt-6 bg-white/40 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl p-6 space-y-6"
          : "space-y-8 mt-4"
      }
      data-testid="agent-insights"
    >
      {embedded && (
        <div>
          <h2 className="text-lg font-semibold text-slate-900 dark:text-white">
            Template Insights
          </h2>
          <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
            Completion history and runtime patterns across past template runs.
          </p>
        </div>
      )}

      {/* Recommendations */}
      {recommendations.length > 0 && (
        <section>
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white mb-3 flex items-center gap-2">
            <Icon name="lightbulb" size={18} className="text-amber-600 dark:text-yellow-400" />
            Recommendations
          </h3>
          <div className="space-y-2">
            {recommendations.map((rec, i) => {
              const style = SEVERITY_STYLES[rec.severity] || SEVERITY_STYLES.info;
              const relatedName = rec.related_template_id
                ? templateNameById.get(rec.related_template_id)
                : undefined;
              return (
                <div key={i} className={`${style.bg} rounded-lg px-4 py-3 flex items-start gap-3`}>
                  <Icon name={style.icon} size={18} className={`${style.text} mt-0.5 shrink-0`} />
                  <div>
                    {relatedName && (
                      <span className="text-sm text-slate-900 dark:text-white font-medium block">
                        {relatedName}
                      </span>
                    )}
                    <p className="text-sm text-slate-700 dark:text-slate-300">{rec.message}</p>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Adjustments (failing templates) */}
      {adjustments.length > 0 && (
        <section>
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white mb-3 flex items-center gap-2">
            <Icon name="tune" size={18} className="text-orange-600 dark:text-orange-400" />
            Suggested adjustments
          </h3>
          <div className="space-y-2">
            {adjustments.map((adj, i) => (
              <div key={adj.template_id || `${adj.template_name}-${i}`} className="bg-orange-500/10 rounded-lg px-4 py-3">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-sm text-slate-900 dark:text-white font-medium">
                    {adj.template_name}
                  </span>
                  <span className="text-xs text-orange-600 dark:text-orange-400">
                    {adj.consecutive_failures} failures in a row
                  </span>
                </div>
                {Array.isArray(adj.suggestions) && adj.suggestions.length > 0 && (
                  <ul className="mt-1.5 space-y-1 text-sm text-slate-700 dark:text-slate-300 list-disc list-inside">
                    {adj.suggestions.map((s, idx) => (
                      <li key={`${s.type}-${idx}`}>{s.reason}</li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Template performance */}
      {hasData && (
        <section>
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white mb-3 flex items-center gap-2">
            <Icon name="analytics" size={18} className="text-blue-600 dark:text-blue-400" />
            Template performance
          </h3>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-slate-600 dark:text-slate-400 text-xs uppercase tracking-wider border-b border-slate-200 dark:border-slate-800">
                  <th className="text-left py-2 pr-4">Template</th>
                  <th className="text-right py-2 px-4">Sample</th>
                  <th className="text-right py-2 px-4">Completed without error</th>
                  <th className="text-right py-2 px-4">Other outcomes</th>
                  <th className="text-right py-2 px-4">Median time</th>
                  <th className="text-right py-2 pl-4"></th>
                </tr>
              </thead>
              <tbody>
                {stats.map((stat) => {
                  const isProven = proven.some(
                    (p) =>
                      (p.template_id && p.template_id === stat.template_id) ||
                      p.template_name === stat.template_name,
                  );
                  const rateColor =
                    stat.success_rate >= 0.8
                      ? "text-green-600 dark:text-green-400"
                      : stat.success_rate >= 0.5
                        ? "text-amber-600 dark:text-yellow-400"
                        : "text-red-600 dark:text-red-400";
                  return (
                    <tr
                      key={stat.template_id || stat.template_name}
                      className="border-b border-slate-200 dark:border-slate-800/50 hover:bg-slate-100 dark:hover:bg-slate-800/30"
                    >
                      <td className="py-2.5 pr-4 text-slate-900 dark:text-white">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-medium">{stat.template_name}</span>
                          {isProven && (
                            <span className="bg-green-500/20 text-green-600 dark:text-green-400 text-xs px-1.5 py-0.5 rounded-full">
                              proven
                            </span>
                          )}
                          {stat.spawn_count < 3 && (
                            <span className="bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 text-[11px] px-1.5 py-0.5 rounded">
                              Small sample
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="text-right py-2.5 px-4 text-slate-700 dark:text-slate-300 whitespace-nowrap">
                        {formatRunCount(stat.spawn_count)}
                      </td>
                      <td className={`text-right py-2.5 px-4 font-medium whitespace-nowrap ${rateColor}`}>
                        {formatRate(stat.success_rate)}{" "}
                        <span className="text-xs font-normal text-slate-500 dark:text-slate-400">
                          ({stat.completed_count}/{stat.spawn_count})
                        </span>
                      </td>
                      <td className="text-right py-2.5 px-4 text-xs text-slate-600 dark:text-slate-400 whitespace-nowrap">
                        {formatOutcomeSummary(stat)}
                      </td>
                      <td className="text-right py-2.5 px-4 text-slate-700 dark:text-slate-300 whitespace-nowrap">
                        {formatDuration(stat.median_duration_sec)}
                      </td>
                      <td className="text-right py-2.5 pl-4">
                        {!isProven && stat.spawn_count >= 2 && stat.success_rate >= 0.75 && (
                          <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => handlePromote(stat.template_name)}
                            disabled={promoting === stat.template_name}
                          >
                            {promoting === stat.template_name ? "..." : "Promote"}
                          </Button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Proven templates */}
      {proven.length > 0 && (
        <section>
          <h3 className="text-sm font-semibold text-slate-900 dark:text-white mb-3 flex items-center gap-2">
            <Icon name="verified" size={18} className="text-green-600 dark:text-green-400" />
            Proven templates
          </h3>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {proven.map((p) => (
              <Card key={p.template_id || p.template_name} className="p-4">
                <div className="flex items-center justify-between">
                  <span className="text-sm text-slate-900 dark:text-white font-medium">
                    {p.template_name}
                  </span>
                  <span className="text-green-600 dark:text-green-400 text-xs font-medium">
                    {formatRate(p.success_rate)}
                  </span>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                  {formatRunCount(p.spawn_count)}
                </p>
              </Card>
            ))}
          </div>
        </section>
      )}

      {/* Empty state (standalone mode only) */}
      {!embedded && !hasData && recommendations.length === 0 && adjustments.length === 0 && (
        <div className="text-center py-12">
          <Icon name="analytics" size={40} className="text-slate-500 mx-auto mb-3" />
          <p className="text-slate-600 dark:text-slate-400">No agent data yet.</p>
          <p className="text-slate-500 text-sm mt-1">
            Run a few agents and insights will appear here.
          </p>
        </div>
      )}
    </div>
  );
}
