# Plans, Workflows, and Run Until Done

This guide explains how yourOS helps you pick up plan work where you left off, run repeatable workflows one verified stage at a time, and supervise unattended runs within clear limits you approve upfront.

---

## 1. Resume Work

Open any plan on your Mac or a paired phone to see what is finished, what is left, and **one clear next step**.

### One clear next step on Mac and phone
- yourOS calculates the next action from your saved plan, linked tasks, verification checks, and review status instead of keeping a second checklist that can drift out of sync.
- Paired phones with **View**, **Interact**, or **Full control** access can read plan progress and linked tasks without exposing keys or private local folder paths. When an action requires your Mac, yourOS shows **Continue on Mac**.
- Opening a plan, previewing a stage, or reading a progress card never starts an AI worker on its own.

### Hand off between Claude, Codex, and Gemini in the same folder
- **Resume work** and **Choose AI** check whether the previous agent is still running first. If it is still working, yourOS opens that live session instead of starting a duplicate worker.
- Before handing over, yourOS shows exactly what will be sent and to which AI: the goal, the current plan revision, open review findings, remaining checks, recent commits, and any uncommitted files.
- Switching to a different AI always asks for your confirmation before sharing project context.
- **Uncommitted edits are preserved.** Handing work to another AI continues in the same folder and branch without resetting, cleaning, or discarding unsaved changes.

### Work done outside yourOS
Work completed in another editor or in Terminal moves through three separate states: **Found**, **Linked**, and **Verified**. Finding or linking outside work never marks it verified automatically.

- **Uncommitted changes:** Shown with the count of changed files and left untouched.
- **Commits that name the plan:** Linked automatically.
- **Commits on the plan branch without the plan ID:** Listed under **Found, not linked** with **Link** and **Unlink** controls recorded as human actions.
- **Terminal test runs:** You can record **I ran the tests** as a reported note while keeping automated verification distinct, or run the checks directly in yourOS.
- **Manual fixes after a review finding:** When a new commit lands after a review finding, yourOS offers a fresh review on the updated code.

### Private delivery report
- Open **View evidence** on any plan to inspect the goal, every check and its proof, review findings, repairs, and open items. Anything unverified or out of date is labeled plainly.
- Export a local copy after previewing it first. The saved report uses an approved field list so secret keys and private machine folder paths never enter the file.

---

## 2. Reusable Workflows

Pick a ready-made process for a plan, or save a workflow that worked and reuse it in another project without learning a complex workflow editor.

### Ready-made plan workflows

| Workflow | Stages | What must be true at the end |
|---|---|---|
| **Quick change** | Implement, Test, Review | Change is made, tests pass, and independent review accepts it |
| **Fix a bug** | Reproduce, Diagnose, Fix, Regression test, Review | A test that failed before now passes, and independent review accepts it |
| **Feature development** | Research, Plan, Implement, Verify, Review | Scope is approved, required checks pass, and independent review accepts it |
| **Research** | Investigate, Compare, Validate, Recommend | Sources are listed, claims are checked, and the document is delivered |
| **Release readiness** | Audit, Test, Verify, Approve | Checks pass and a person approves; nothing is deployed automatically |
| **Friends Review** | Two independent AI reviews, Sort findings, Repair | Two AIs review the same saved version separately without seeing each other's findings first, and confirmed problems are repaired (pausing for you after three rounds) |

### One verified stage at a time
- In Plans, **Build** advances a workflow **one stage at a time** when you approve that stage. Plans without a workflow continue to work as before.
- Four facts stay separate and one never stands in for another:
  - **Finished:** The AI worker ended normally.
  - **Verified:** Required automated checks passed on the current code and plan version.
  - **Reviewed:** An independent AI reviewer accepted the current version.
  - **Approved:** A person accepted the exact delivered result.
- **File scope and isolated copies:** Editing stages list the files they expect to touch and run in an isolated copy of your project. If a step needs another file, it pauses and asks you first. If an agent changes a file outside the agreed list, yourOS flags it afterward and refuses to accept or merge it.
- **Locked workflow versions:** An active run stays on the workflow version it started with. Editing a workflow affects future runs only unless you explicitly confirm updating an active run (which clears any earlier proof affected by the change).

### Save a sanitized workflow for reuse
- Save any workflow that worked so you can run it again in a second project.
- Saved workflows copy **only** stages, order, roles, and rules. Project folder paths, keys, past test results, and old approvals are stripped out, and custom instructions are checked for paths, addresses, or key-like strings before saving.
- When you apply a saved workflow to another project, yourOS asks for that project's own test command, app folder, target branch, and passing criteria.

---

## 3. Run Until Done

When you want a workflow to keep moving through its stages while you step away, **Run Until Done** runs until the agreed checks pass or a limit you set is reached.

### One upfront limits summary before every run
Nothing starts until you review and agree to the run summary:

| Limit or rule | Default starting value |
|---|---|
| **What finished means** | The workflow's required checks |
| **Which AI runs each step** | Your choice per step (Claude, Codex, or Gemini) |
| **Maximum agent starts** | `10` total across steps, retries, reviews, repairs, and handoffs |
| **Maximum repair rounds per finding** | Your review setting (`2` by default) |
| **Maximum running time** | `60` minutes (hard stop; paused time and approval wait time do not count) |
| **How it is paid for** | Your connected AI subscription (pauses if subscription quota runs out) |
| **Maximum paid API spending** | `$0` by default; using a paid key requires your explicit approval and a dollar cap |
| **Allowed actions** | Edit an isolated copy of the project; never merge, deploy, or publish |
| **Required human approvals** | Plan approval, any sensitive action or limit raise, and final acceptance (kept separate) |

- Every agent launched by a run shares the **same** start, time, repair, and spending counters.
- An AI, script, or earlier one-time exception can never raise a limit on its own. Raising a limit always pauses and requires a person to approve that specific new limit on the host computer (Touch ID or Mac password on macOS, Windows Hello or verified local Windows password in the Windows desktop app, or your current-user password via Polkit in the Linux `.deb` desktop app; headless servers, terminal-only Windows or Linux installs without the desktop helper, and `.AppImage` without the host Polkit policy fail closed).

### Choose the AI for each step
- Pick Claude, Codex, or Gemini for individual workflow stages, including multi-AI **Friends Review**.
- If a chosen AI is not installed, signed out, or hits its usage cooldown, yourOS pauses and explains why so you can wait or choose another AI. It never silently switches to a different AI behind your back, and it asks again before sending project context to a new AI.

### Pause, Stop, and restart recovery
- **Pause:** Active workers finish their current turn, and no new steps launch until you resume.
- **Stop:** Records the stopped state to disk immediately, shuts down active agent processes and anything they started, shows **Stopping** until process shutdown is confirmed (naming anything that could not be confirmed), and keeps every file change safe for you to inspect.
- **Restart safety:** If your Mac restarts mid-run, yourOS reconnects to any worker still alive, marks unclear steps as interrupted, and never restarts interrupted work automatically.

### Supervise from your phone or iPad
Connect privately over Tailscale HTTPS from your paired iPhone or iPad:

| Paired device permission | See progress | Pause or Stop | Start a run | Request a limit raise | Final acceptance |
|---|---|---|---|---|---|
| **View** | Yes | No | No | No | No |
| **Interact** | Yes | Yes | No | No | No |
| **Full control** | Yes | Yes | Yes | Yes (requests from phone, approved on your computer) | No (this computer only) |

- Before showing a pairing QR code in **Settings > Phone & iPad Access**, yourOS checks whether Tailscale on your computer is connected, stopped, signed out, not installed, or unconfirmed, and gives plain-English setup guidance without ever changing your network settings automatically.
