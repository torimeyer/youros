// Shared task and spec status utilities used across Tasks, Backlog, Timeline, and waves panels.

export interface ClearToBuildCheck {
  name: string;
  passed: boolean;
  detail: string;
  required: boolean;
}

export interface Task {
  id: string;
  title: string;
  status: string;
  priority: string;
  issue_type?: string;
  created_at?: string;
  closed_at?: string | null;
  closed_reason?: string | null;
  description?: string;
  goal?: string | null;
  due?: string | null;
  tags?: string[];
  label_ids?: string[];
  auto_label_ids?: string[];
  thread_id?: string | null;
  session_id?: string | null;
  child_task_count?: number;
  source?: string | null;
  source_ref?: string | null;
  pillar?: string | null;
  plan_path?: string | null;
  repo_path?: string | null;
  clear_to_build?: boolean;
  clear_to_build_checks?: ClearToBuildCheck[];
}

export interface TasksResponse {
  tasks: Task[];
  total?: number;
}

export const PRIORITY_BADGE_CLASSES: Record<string, string> = {
  P0: "bg-pink-500/15 text-pink-600 dark:text-pink-300 border-pink-500/30",
  P1: "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30",
  P2: "bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-500/30",
  P3: "bg-slate-500/15 text-slate-600 dark:text-slate-300 border-slate-500/30",
};

export function displaySpecStatus(status?: string | null): string {
  const normalized = (status || "draft").trim().toLowerCase();
  if (normalized === "in-progress" || normalized === "in_progress" || normalized === "building") {
    return "Building";
  }
  if (normalized === "complete" || normalized === "completed" || normalized === "done") {
    return "Complete";
  }
  if (normalized === "promoted" || normalized === "ready") {
    return "Ready";
  }
  return normalized.charAt(0).toUpperCase() + normalized.slice(1);
}

/**
 * Returns true if a task was auto-filed by the SessionStart hook and should
 * be hidden from user-facing views by default.
 *
 * Three detection rules (ordered cheapest first):
 *   1. description starts with "session-task:" (new hook format)
 *   2. description contains the old auto-filed sentinel phrase
 *   3. title matches the old hook format "Claude Code session claude-code-..."
 */
export function isSessionTask(t: { title: string; description?: string }): boolean {
  if (t.description?.startsWith("session-task:")) return true;
  if (t.description?.includes("Auto-filed by SessionStart hook")) return true;
  if (/^Claude Code session claude-code-/i.test(t.title)) return true;
  return false;
}
