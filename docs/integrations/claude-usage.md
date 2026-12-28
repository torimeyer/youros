# AI Usage Ledger, Privacy Exclusions, and Quota Semantics

## Overview

yourOS tracks local AI usage in a transactional SQLite ledger (`usage_ledger.db` in the yourOS data directory, managed by `api/services/usage_ledger.py`) rather than scanning raw logs on every request. All counts, token breakdowns, billing buckets, exports, and plan views read from this single normalized store.

## Data Sources and Incremental Ingestion

| Provider / Source | What is read | Normalization and Deduplication |
|---|---|---|
| Claude Code (`~/.claude/projects/*/*.jsonl` and `*/subagents/*.jsonl`) | Per-turn token counts (`input_tokens`, `output_tokens`, cache creation 5m/1h, cache reads), `credential` route evidence, and `quotaLimits` cooldown notices | Deduplicates repeated `message.id` streaming blocks and forked sessions with monotonic `MAX()` upserts (`claude:<message_id>`). Reconciles against `audit.jsonl` regardless of arrival order (`audit_req:<request_id>` vs `claude:<message_id>`) so one turn always produces 1 request, 1 token total, and 1 charge. |
| Codex CLI (`~/.codex/sessions/**/*.jsonl`, `archived_sessions`, `youros_home/codex-home`, and `state_*.sqlite` archives) | Turn token deltas, `rate_limits` snapshots (`five_hour`, `seven_day`), and archived thread totals | Subtracts `cached_input_tokens` from `input_tokens` when split fields exist, marks total-only records as `breakdown_available=false`, and skips duplicate status pings with unchanged cumulative totals. |
| Gemini CLI and Antigravity (`~/.gemini/tmp/*/chats/session-*.{json,jsonl}` and `~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl`) | Model turn tokens, separate Gemini `thoughts` tokens, and Antigravity `PLANNER_RESPONSE` (`DONE`) steps | Keeps Gemini thinking tokens additive to output (`total_tokens`) while Claude/Codex thinking tokens remain inside output without double-counting. Ignores `transcript_full.jsonl` and canceled turns. |
| Direct API / yourOS (`audit.jsonl`) | `chat.completion` and user-spawned `agent.spawned` rows | Reconciles overlapping `request_id`, `(session_id, turn_id)`, or `(session_id, ts_epoch, tokens)` against CLI transcripts. `agent.spawned` increments `agent_count`, never `model_request_count`. |

### Checkpoints, Rewrites, and Appends

- `usage_checkpoints` tracks `(source_path, inode, last_offset, last_mtime_ns, state_json)`.
- **Ordinary appends** seek directly to `last_offset` and import only newly completed newline-terminated lines; partial trailing fragments wait safely for the next pass.
- **Log rewrites or rotations** (inode change, truncation, or same-size rewrite with updated mtime) invalidate the checkpoint and atomically delete stale `usage_events` and `usage_quota_snapshots` for that `source_path` before re-indexing from byte `0`.

## Privacy Exclusions and Exports

- **Never stored**: Conversation prompts, assistant responses, tool payloads, and API keys/tokens are never copied into `usage_ledger.db` or returned by `/api/export/usage`.
- **Per-source toggles** (`usage_sources.json` via `GET/POST /api/costs/local-sources`):
  - `claude_history`, `codex_history`, and `gemini_history` default to `true`.
  - Disabling a source immediately hides `origin='external'` records for that provider across `/api/costs` totals, `by_journey`, single-journey queries (`/api/costs?journey_id=...`), and `/api/export/usage` (CSV and Markdown).
  - Exclusions survive `POST /api/costs/clear-ledger` and subsequent full reindexes (`GET /api/costs?refresh=true`).
  - If `usage_sources.json` is unreadable or corrupt, `load_local_sources_settings()` fails closed (returns all `false`) and stops importing external histories until fixed; failed preference writes return HTTP 500 without overwriting the last confirmed choice.
- **Export labeling**: Filtered CSV and Markdown exports (`/api/export/usage`) compute row totals strictly from the filtered entries matching the History view, while Markdown clearly separates the filtered entry total from the unfiltered full-period billing breakdown.

## Billing Separation and Versioned Pricing

- Billing method (`subscription`, `metered_api`, `unknown`) is driven by runtime/auth evidence in `api/services/usage_adapters/` and `api/services/usage_ledger.py`, never by guessing dollars for flat-rate plans.
- Subscription usage contributes `$0.00` to `estimated_api_charges_usd`; its metered reference cost is reported separately as `subscription_api_equivalent_usd`.
- Rates live in `api/services/usage_pricing.py` with `PRICING_VERSION`, `effective_date`, `verified_date`, and official provider documentation `source_url` entries. Unknown models and subscription placeholder identifiers remain `unpriced`.

## Quota Semantics (`/api/usage` and `/api/usage/model-limits`)

- **100% local policy**: `/api/usage` and `/api/usage/model-limits` never extract OAuth tokens from macOS Keychain or scrape external account endpoints.
- **Per-model rolling activity (`Last 5 hours` and `Last 7 days`)**: `UsageLedger.get_rolling_model_usage()` aggregates `event_kind = 'model_request'` rows over the trailing 5-hour and 7-day windows per `(provider, model)` while always keeping `origin = 'youros'` rows visible even when external history import is disabled. `GET /api/usage/model-limits` serves this fast (~10ms) summary for the chat model picker without recomputing full `/api/costs` totals.
- **Claude Code**: Live `stream-json` `rate_limit_event` messages from local in-app chats persist `unifiedWindows` (`five_hour` and `seven_day` utilization percentages and `resetsAt`) to `usage_quota_snapshots` under `source_path = "live:claude_cli"`. Local transcripts also record `quotaLimits` `rejected` cooldowns (`status="cooldown_rejected"`), which clear automatically once `resets_at_epoch` passes or a newer `claude_cli` response succeeds (`latest_request_epoch > observed_at_epoch`). When no local percentage or cooldown has been observed, `quota_windows` stays empty with zero fabricated progress bars.
- **Codex / ChatGPT plan**: `rate_limits` (`five_hour` and `seven_day`) are stored in `usage_quota_snapshots` scoped strictly by `(provider, account_key, window_key)`, fed both by local rollout transcripts and live `account/rateLimits/updated` notifications from in-app `codex app-server` turns (`source_path = "live:codex_app_server"`). Completed in-app Codex turns sum tokens across all tool steps and log a unique `codex_live:...` event using the model returned by `thread/start`:
  - `account_email` from `session_meta` (or the signed-in ChatGPT plan account at worker start) attributes snapshots to that specific account (case-insensitive).
  - Historical files without `account_email` are stored under `"unattributed"` rather than being stamped with whichever account happens to be signed in at import time.
  - Signed-in accounts only read snapshots matching their own `account_key` and never inherit `"unattributed"` or another account's readings across account switches or ledger rebuilds.
  - Once `resets_at_epoch <= now`, the window switches to `status="expired"` (`is_expired: true`) rather than claiming `0% used`.
- **Gemini / Antigravity**: Local runtimes do not emit quota percentages (`quota_available: false`, `quota_windows: []`). Antigravity CLI transcripts now extract the recorded `model` field (falling back to `"antigravity-unreported"` for Antigravity desktop logs, labeled honestly in UI as `"Google plan (model not reported by runtime)"`), and Gemini CLI aliases (`gemini-3.1-pro-preview`, `flash`, `flash-lite`) normalize onto their catalog model IDs.
