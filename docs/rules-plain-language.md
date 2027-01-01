# yourOS Rules: Plain-Language Guide

These are the automatic checks that yourOS runs to protect your work. Think of them as a set of house rules the system enforces on your behalf, and on yourOS's behalf, so mistakes don't pile up silently.

Each entry has three lines:
- **What it does**: the plain English version
- **Why it exists**: the real reason it was added
- **What happens when it fires**: what you or yourOS will see

Rules marked **ON** are active right now. Rules marked **OFF** exist and can be turned on.

---

## Rules that are ON right now

### Task title quality check
**Status:** ON

**What it does:** Blocks creating a task if the title is too short, too vague, or starts with a throwaway phrase.

**Why it exists:** Vague titles like "fix stuff" or "misc" make the backlog unreadable. When a task has a real title, you can find it later, understand it at a glance, and assign it without guessing what it means.

**What happens when it fires:** yourOS gets a message saying the title is too short or looks like a placeholder, with a prompt to write something specific. The task is not created until the title is fixed.

> P0 and P1 tasks also require acceptance criteria (a description of what "done" looks like) before they can be created.

---

### Worktree safety guard
**Status:** ON

**What it does:** When an AI worker is running in its own isolated workspace, this check makes sure it saves changes to its own branch, not back to the main codebase.

**Why it exists:** A bug in 2026 caused a worker to accidentally save its changes directly to the main codebase instead of its isolated branch. That kind of mistake is hard to catch and hard to undo. This rule makes it structurally impossible.

**What happens when it fires:** The save operation is blocked. yourOS sees a message explaining that the command was missing a workspace address, so it can retry with the correct one.

---

### Don't commit to main from a worker branch
**Status:** ON

**What it does:** Blocks a worker from saving its changes directly to the main codebase when it should be saving to its own branch.

**Why it exists:** A specific incident (task →1346) where a worker committed directly to main instead of its isolated branch. The correct branch was right there; the worker just didn't use it. This rule closes that gap.

**What happens when it fires:** The save is blocked. The worker is told it is on the main branch and needs to switch to its own branch first.

---

### Don't close a task without proof it's done
**Status:** ON

**What it does:** Blocks closing a task unless at least one saved change on the main codebase actually references that task's ID.

**Why it exists:** Two tasks (→1365 and →1374) were marked complete overnight with no actual work behind them. The system accepted the close with zero verification. This rule requires real evidence (a saved change with the task number in the description) before a close goes through.

**What happens when it fires:** The close is blocked. yourOS sees a message saying no matching change was found and is given instructions for how to bypass the check in legitimate edge cases (work that landed without the ID in the title, or administrative closes).

---

### Don't delete an AI worker that's still running
**Status:** ON

**What it does:** Before the system removes a stale or quiet AI worker, it checks whether the worker's process is actually still alive.

**Why it exists:** A missed status ping alone is not proof a worker is dead. This rule adds a direct process check: if the worker's process is still running, it is not deleted no matter how quiet it has been.

**What happens when it fires:** The worker is not deleted. The reaper moves on. You won't notice it directly unless you're watching the agents list.

---

## Rules that exist but are OFF

These are turned off by default. Each one can be enabled if you want the behavior.

---

### Force agent spawning for certain commands
**Status:** OFF

**What it does:** When a message starts with "saa", "diagnose", or "fix", blocks yourOS from doing the work inline and requires it to start a dedicated AI worker instead.

**Why it exists:** Inline work bypasses the audit trail, parallel execution, and the Agents page visibility that makes tracking possible. This rule would enforce the "everything through agents" pattern as a hard rule rather than a soft expectation.

**What happens when it fires:** The inline action is blocked. yourOS must start a worker before proceeding.

---

### Protect against common command mistakes
**Status:** OFF

**What it does:** Catches several easy mistakes in terminal commands before they cause problems: running a web request without a timeout, starting a development server the wrong way, running a specific test runner directly instead of through the project's helper scripts, and accidentally assigning to protected system variables.

**Why it exists:** Each of these mistakes has caused a real incident: a hanging command with no timeout, a development server started outside of the correct lifecycle manager, or orphaned background processes. The rule prevents the mistake rather than diagnosing it afterward.

**What happens when it fires:** The command is blocked with a specific message explaining what to use instead. For example: "use scripts/dev-backend.sh instead of npm run dev."

---

### Warn when too many unsaved changes pile up
**Status:** OFF

**What it does:** Checks how many files have changes that haven't been saved to version control yet. If there are five or more, it surfaces a reminder to save before stacking more work.

**Why it exists:** More than five unsaved files means more to untangle if something goes wrong. Frequent saves keep the history clean and recovery easy. The threshold of five came from a review session in April 2026.

**What happens when it fires:** A non-blocking reminder appears at the top of the turn. Work is not stopped. It's just a nudge to commit before continuing.

---

### Auto-close tasks after certain saves
**Status:** OFF

**What it does:** After each save to version control, scans the description for a task reference (→NNN). If the save type is a fix, new feature, performance improvement, or refactor, the referenced task is automatically marked complete.

**Why it exists:** Closing tasks manually after a commit is easy to forget. Automation removes the step entirely for the most common case.

**What happens when it fires:** The matching task is closed automatically. Documentation saves, test saves, and maintenance saves do not trigger this; only fix, feat, perf, and refactor do.

---

### Nudge toward using yourOS's own tools
**Status:** OFF

**What it does:** When the system detects that yourOS is using generic AI tools instead of yourOS's own tool set, it reminds yourOS to use the yourOS versions instead. In advisory mode, it's a hint. In enforce mode, it's a block.

**Why it exists:** yourOS's tools track file history, detect conflicting edits, and write an audit log. Generic tools bypass all of that. Using the wrong tool means lost history and potential conflicts that are hard to detect.

**What happens when it fires:** In advisory mode (the default), a hint appears and the generic tool still runs. In enforce mode, the generic tool is blocked outright.

---

### Route AI worker tasks through the real isolation system
**Status:** OFF

**What it does:** When yourOS starts a new AI worker that will make changes, this rule intercepts the request and routes it through yourOS's backend instead of using the AI's native worker system. Read-only workers pass through unchanged.

**Why it exists:** yourOS's backend creates a proper isolated workspace for each worker. The AI's native system doesn't. Without this, workers making changes could step on each other or on the main codebase.

**What happens when it fires:** The worker request is silently redirected. From yourOS's perspective, the worker starts normally. The difference is that it gets a real isolated workspace.

---

### Re-read your rules on every turn
**Status:** OFF

**What it does:** At the start of every message, reads a file of behavioral rules and puts them at the top of yourOS's context so they stay active throughout a long session.

**Why it exists:** AI context windows have limits. In a long session, instructions from the beginning of a conversation can fade or be overwritten. This rule keeps the most important behavioral rules visible and enforced throughout.

**What happens when it fires:** Rules from the HUMANFILE appear at the top of every turn's context. You won't see them directly; they shape yourOS's behavior invisibly.

---

### Inject safety reminders into every turn
**Status:** OFF

**What it does:** Adds one or more safety enforcement blocks to every turn: a "receipts" check (no claiming something is done without real evidence), a "dead agent" check (no declaring a worker stalled without checking 3+ signals), and a "silent failure" check (no guessing at failure causes without checking whether the system is properly logged in first).

**Why it exists:** These specific reminders address real recurring failures where yourOS claimed work was done without verifying, or declared an agent dead based on too little evidence. Injecting the reminders into every turn means they can't be forgotten as context grows.

**What happens when it fires:** The reminders appear in the system context on every turn. You won't see them. They shape yourOS's behavior.

---

### Keep task statuses accurate
**Status:** OFF

**What it does:** Enforces that "in progress" tasks are being actively worked on right now, "pending" means waiting on you, and "complete" means the work is actually verified, not just finished.

**Why it exists:** Task states that don't match reality make the Agents page and task list misleading. A task showing as "in progress" while nothing is happening creates false confidence.

**What happens when it fires:** yourOS is nudged to update the task state when the current state doesn't match the actual situation.

---

### Block the watcher from being used as a file reader
**Status:** OFF

**What it does:** Blocks the Monitor tool (which is for watching live event streams) from being used to read a file once and return.

**Why it exists:** Monitor is designed for streaming: watching a log file grow, polling for changes, tailing an active process. Using it to read a static file is the wrong tool; it either hangs waiting for more output or returns partial results. This rule redirects to the right tool.

**What happens when it fires:** The Monitor call is blocked with a message saying to use a file read instead.

---

### Alert when a worker commits structure without substance
**Status:** OFF

**What it does:** When a background watcher detects that a worker saved changes that are purely structural setup (folders, empty files, boilerplate) with no real functionality, it queues a warning. This rule surfaces that warning in the next turn.

**Why it exists:** "Scaffold commits" look like progress but don't represent real delivered work. Surfacing them lets you know a worker may have stopped short, or may be about to ask for direction when it should be continuing.

**What happens when it fires:** A warning appears at the top of the next turn listing which worker made a scaffold commit and when. Warnings older than 30 minutes are silently dropped.

---

### Show open tasks when you ask to keep going
**Status:** OFF

**What it does:** When you say "keep going", "continue", "next", or similar and no workers are currently running, surfaces the list of open tasks so yourOS knows what to pick up.

**Why it exists:** Without this, "keep going" during an idle moment might produce nothing, or yourOS might pick up a task based on incomplete context. This rule makes the next action explicit.

**What happens when it fires:** The open task list appears in yourOS's context, with a directive to pick up the next item.

---

### Measure before fixing performance problems
**Status:** OFF (non-blocking advisory only)

**What it does:** When a message contains words like "slow", "hang", "timeout", or "blocking", reminds yourOS to measure the current performance before making changes.

**Why it exists:** Editing code to fix a slowdown you haven't measured often moves the wrong thing. A measurement first establishes a baseline and points to the actual bottleneck.

**What happens when it fires:** A hint appears suggesting a timing measurement step. It never blocks anything; it's purely advisory.

---

### Tell you which type of block stopped something
**Status:** OFF

**What it does:** When a tool is blocked, figures out whether the block came from one of yourOS's own rules or from a setting in Claude's configuration, and tells you clearly which one it was.

**Why it exists:** Claude Code shows the same generic "blocked" message whether yourOS's rules stopped something or a settings-level permission rule stopped it. Without this, diagnosing why something was blocked requires guessing. This rule removes the ambiguity.

**What happens when it fires:** If the block came from a settings rule (not a yourOS rule), a clear message says so and tells you where to look.

---

### Keep AI workers paired with watchers in focused mode
**Status:** OFF

**What it does:** When focused work mode is active (a specific file exists in your home folder), every time yourOS starts an AI worker it must also start a Monitor watcher in the same turn.

**Why it exists:** In focused mode, silence reads as "something died." Without a watcher, a long-running worker goes quiet with no progress signals. Pairing a watcher with every worker means there's always a visible status update coming through.

**What happens when it fires:** If yourOS tries to start a worker without a watcher in the same turn, the worker start is blocked. A message says to add a Monitor call before proceeding.

---

## Plans, Workflows, and Run Until Done safeguards

These built-in rules govern **Resume Work**, **Reusable Workflows**, and **Run Until Done** so unattended or multi-AI work never starts twice, hides unverified changes, or spends money by surprise.

---

### Start work once, never twice
**Status:** ON

**What it does:** Records each plan build or workflow step launch to disk before starting an AI worker, and returns the original launch record if Build or Start is pressed twice or retried after a brief disconnect.

**Why it exists:** Double-clicking Build, tapping from both Mac and phone, or reconnecting mid-request used to risk launching duplicate workers on the same task.

**What happens when it fires:** Only one worker starts. If a previous worker's outcome is unclear after a restart, yourOS marks it interrupted and asks you to check before starting anything new.

---

### Keep Finished, Verified, Reviewed, and Approved separate
**Status:** ON

**What it does:** Tracks four distinct facts on every plan and workflow stage: whether the worker ended normally (Finished), whether automated checks passed on the current version (Verified), whether an independent AI accepted the diff (Reviewed), and whether a person accepted the final result (Approved).

**Why it exists:** An agent finishing its turn does not prove the tests pass, and passing tests do not replace human sign-off. Editing the plan or landing a repair commit automatically clears earlier proof that no longer matches.

**What happens when it fires:** A workflow stage unlocks the next stage only after every check and review required for that stage has passed on the latest code. Work done outside yourOS is shown as Found or Linked until checks actually run.

---

### Enforce file-scope lists across Claude, Codex, and Gemini
**Status:** ON

**What it does:** Requires code-editing workflow stages to list the files they may touch, runs each editing worker in an isolated copy of your project, and checks afterward for any file modified outside that list.

**Why it exists:** Parallel or multi-stage workers across different AI providers need one consistent rule so stray edits never land in your main folder unnoticed.

**What happens when it fires:** If a stage needs an extra file, it pauses and asks you to add it. If a worker modifies a file outside the agreed list, yourOS flags the stray change afterward and refuses to accept or merge it.

---

### Require upfront limits and $0 default spend for Run Until Done
**Status:** ON

**What it does:** Requires your agreement on maximum agent starts (10 default), repair rounds (2 default), hard running time (60 minutes default), and a `$0` paid-API spending cap before an unattended run begins. Every worker, retry, handoff, review, and repair shares one counter.

**Why it exists:** Walking away from an automated run is only safe when time, retries, and costs have hard ceilings that no AI or background retry can raise on its own.

**What happens when it fires:** When any limit is reached, or if a chosen AI is unavailable, the run pauses and explains why. Raising a limit always requires a fresh human approval on your computer (Touch ID or Mac password on macOS, Windows Hello or verified local Windows password in the Windows desktop app, or your current-user password via Polkit in the Linux `.deb` desktop app; headless servers, terminal-only Windows or Linux installs without the desktop helper, and `.AppImage` without the host Polkit policy fail closed), and Stop shows **Stopping** until every worker process is confirmed shut down while keeping all changes.

---

*Last updated: December 2026.*
