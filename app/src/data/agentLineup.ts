/**
 * The agents people can pick, as shown before the computer answers. The full
 * versions, with their questions, come from GET /agents/persona-templates and
 * live in api/services/agent_lineup.py. agentLineup.test.ts keeps them equal.
 */
export type AgentGroup = 'daily' | 'research' | 'projects'

export interface LineupAgent {
  id: string
  group: AgentGroup
  name: string
  icon: string
  description: string
}

export const AGENT_GROUPS: { id: AgentGroup; heading: string }[] = [
  { id: 'daily', heading: 'Your day' },
  { id: 'research', heading: 'Research and decisions' },
  { id: 'projects', heading: 'Projects and code' },
]

export const AGENT_LINEUP: LineupAgent[] = [
  { id: "builtin-plan-my-day", group: "daily", name: "Plan My Day", icon: "today", description: "Looks at your open tasks and calendar and gives you a realistic plan for today." },
  { id: "builtin-meeting-prep", group: "daily", name: "Meeting Prep", icon: "groups", description: "Finds your next meeting, looks up the people and company, and writes a one-page brief." },
  { id: "builtin-inbox-catch-up", group: "daily", name: "Inbox Catch-Up", icon: "mark_email_read", description: "Finds the emails that need you, says why, and drafts the replies. It never sends anything." },
  { id: "builtin-follow-up-for-me", group: "daily", name: "Follow Up for Me", icon: "forward_to_inbox", description: "Finds people who never answered you and things you said you would do, and drafts the nudges." },
  { id: "builtin-what-did-i-miss", group: "daily", name: "What Did I Miss?", icon: "history", description: "Catches you up after time away: what changed, what was decided, and what needs you." },
  { id: "builtin-weekly-update", group: "daily", name: "Weekly Update", icon: "campaign", description: "Writes your update from what you really finished this week, ready to send." },
  { id: "builtin-deep-research", group: "research", name: "Deep Research", icon: "travel_explore", description: "Answers a question from several real sources, with links and what they disagree on." },
  { id: "builtin-compare-my-options", group: "research", name: "Compare My Options", icon: "balance", description: "Checks products, services or vendors against what you need, and picks one." },
  { id: "builtin-competitor-watch", group: "research", name: "Competitor Watch", icon: "monitoring", description: "Finds what your competitors changed lately and what it means for you." },
  { id: "builtin-home-trip-planner", group: "research", name: "Trip Planner", icon: "flight_takeoff", description: "Plans a trip day by day, with a rough budget and what to book first." },
  { id: "builtin-plan-a-feature", group: "projects", name: "Plan a Feature", icon: "architecture", description: "Reads your project and turns an idea into a clear plan with steps you can start on." },
  { id: "builtin-fix-a-bug", group: "projects", name: "Fix a Bug", icon: "bug_report", description: "Finds the real cause, fixes it, and adds a test so it stays fixed." },
  { id: "builtin-check-my-changes", group: "projects", name: "Check My Changes", icon: "fact_check", description: "Reviews the changes you have not shipped yet and runs the tests. It never edits your files." },
  { id: "builtin-explain-project", group: "projects", name: "Explain This Project", icon: "map", description: "Gives you a plain-language tour of a project, and what changed lately if you have been away." },
]
