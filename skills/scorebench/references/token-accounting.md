# Exact Token Accounting

Every submission requires an exact, run-relative `--total-tokens` value. In
Scorebench, **working tokens** are fresh input + output + cache writes. Cached
input reads are excluded from that total, but retained separately so the cost
curve can price them at the provider's cached-input rate. Never submit zero, an
estimate, an account-wide usage number, or a value copied from another session.
If no exact run-scoped source is available after one quick check, stop before
submitting and ask for a supervised runner that exposes usage.

Use the bundled helper:

```bash
SCOREBENCH_SKILL_DIR="${CODEX_HOME:-$HOME/.codex}/skills/scorebench"
test -f "$SCOREBENCH_SKILL_DIR/scripts/token_usage.py" || \
  SCOREBENCH_SKILL_DIR="$HOME/.claude/skills/scorebench"
test -f "$SCOREBENCH_SKILL_DIR/scripts/token_usage.py" || \
  SCOREBENCH_SKILL_DIR="$HOME/.grok/skills/scorebench"
SCOREBENCH_TOKEN_HELPER="$SCOREBENCH_SKILL_DIR/scripts/token_usage.py"
SCOREBENCH_TOKEN_STATE="/work/.scorebench-token-usage.json"
```

Use a unique absolute state path per lane. The helper has no built-in state
path; set one absolute path once or pass it on every call. Never reuse another
run's state file. The helper also binds that state to the resolved native log
path and refuses to switch transcripts after the baseline.

## Contents

- [Establish the baseline](#establish-the-baseline)
- [Before every submission](#before-every-submission)
- [Final run usage](#final-run-usage)

## Establish The Baseline

When `SCOREBENCH_ACCOUNTING_SUPERVISED=1`, the container supervisor owns this
step. Wait until `$SCOREBENCH_SESSION_READY` exists before using token flags or
submitting. Do not create, delete, or replace `$SCOREBENCH_TOKEN_STATE`. If the
normal workflow invokes `token_usage.py start` with the supervisor-pinned
native session, the helper validates and reuses the exact-zero baseline without
rewriting it. A missing, nonzero, inexact, or differently bound baseline fails
closed. The supervisor checks the same invariant again at shutdown.

Immediately after the Scorebench run is established, capture the first exact
source available:

Codex goal usage:

```bash
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --total-tokens <get_goal_total_tokens> \
  --source codex_goal
```

Codex JSONL from a supervised/noninteractive launcher:

```bash
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --codex-jsonl "$CODEX_EXEC_JSONL" \
  --source codex_exec_jsonl \
  --confidence exact
```

Codex's persisted native session JSONL is also supported. This is the preferred
source while a long-running `codex exec` process is still active because its
cumulative `token_usage_record` entries are written after each provider
response, before the outer process emits its terminal `turn.completed` event:

```bash
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --codex-jsonl "$CODEX_SESSION_JSONL" \
  --source codex_session_jsonl \
  --confidence exact \
  --allow-empty
```

Use one native session file per run. The helper rejects mixed thread IDs,
decreasing cumulative counters, and files that combine native cumulative
records with `codex exec --json` per-turn records.

Codex reports `input_tokens` as an inclusive count: cached reads and cache-write
tokens are subsets of it. The helper converts that payload into disjoint fresh
input, cache-write, cache-read, and output counters. Its working total follows
Codex's own definition, `input_tokens - cached_input_tokens + output_tokens`.
Each `turn.completed` record contains usage for that turn, including turns
emitted by `codex exec resume`, so the helper sums every record for the thread.
Append resumed `--json` output to the same run log. The helper rejects JSONL
containing multiple thread IDs rather than guessing. Do not launch a nested
`codex exec` from inside a solving agent.

For a Codex TUI without `get_goal`, an exact current-session value visibly
reported by `/status` is acceptable. Do not use `/usage`; it is account-wide.

For Claude Code, use the exact visible `/cost` total or the unambiguously
identified JSONL transcript for the current session:

```bash
export CLAUDE_CODE_JSONL=/home/.../.claude/projects/.../<session>.jsonl
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --claude-jsonl "$CLAUDE_CODE_JSONL" \
  --source claude_code_jsonl \
  --confidence exact
```

Only inspect the current project's transcript directory, and choose a file only
when the active session is unambiguous. Otherwise ask for its path. Claude Code
can serialize the same assistant message more than once; the helper deduplicates
identical usage by stable message/request ID and fails if one ID carries
conflicting counters. It sums fresh `input_tokens`, `output_tokens`, and
`cache_creation_input_tokens`, while retaining but excluding
`cache_read_input_tokens` from working tokens.

Use Claude Code's persisted project transcript, not captured
`--output-format stream-json` stdout. The stream can expose provisional
per-message usage before its final `result` summary, so the helper rejects that
shape rather than report an apparently exact undercount.

New container supervisors also pin `SCOREBENCH_CLAUDE_RESULTS_JSONL`. Keep this
binding unchanged. The helper uses only terminal, per-model `modelUsage` records
from that companion stream, never provisional assistant usage. It reconciles
those totals with the persisted transcript, includes auxiliary models such as
Haiku, and reports their native USD costs including cache reads. Single-prompt
invocation results are deduplicated by UUID and accumulated across supervised
same-session reentries. Newer Claude Code releases report session-cumulative
`modelUsage` after `--resume`; the helper recognizes that report (previous
totals plus the result's own `usage`) and adds only the new part. A compaction
or an interrupted response is billed in `modelUsage` but missing from `usage`,
so a release known to report session totals (2.1.281 or newer, read from the
stream's `init` record) may grow by more than `usage`; other releases must match
exactly or are added. Mixed sessions and regressing counters fail closed.
Live transcript snapshots can precede the auxiliary-model final report; use
supervisor-reconciled final totals for completed-run comparisons. Missing final
model usage is an accounting warning/failure, not evidence of zero helper spend.

For Grok, parse the active session's native `updates.jsonl` file. The launcher
or active Grok session must identify the session ID; do not select an unrelated
session by scanning all history.

```bash
export GROK_SESSION_JSONL="$HOME/.grok/sessions/<encoded-cwd>/<session-id>/updates.jsonl"
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --grok-jsonl "$GROK_SESSION_JSONL" \
  --source grok_session_jsonl \
  --confidence exact
```

Grok's native `inputTokens` includes `cachedReadTokens`, and `totalTokens`
includes those cached reads too. Never pass Grok's aggregate `totalTokens`
directly to Scorebench. `turn_completed` also arrives too late for submissions
made during a live agent turn. The helper uses `updates.jsonl` only to bind the
session ID, then reads that session's exact `shell.turn.inference_done` records
from `~/.grok/logs/unified.jsonl`. It converts inclusive prompt input to
disjoint fresh input and cache-read counters and fails on multiple session IDs,
incomplete counters, or conflicting duplicate records. Working tokens are
fresh input plus output; cached reads remain available for exact cost pricing.
Goal workflows may create planner or verifier subagent sessions. The helper
includes those sessions only when the unified log records them as children of
the bound Grok process. It excludes unrelated sessions, including concurrent
Grok processes sharing the same log. Do not replace this with Grok's main
session total; that undercounts goal workflows.

The unified log is discovered from the normal Grok directory layout; use
`--grok-log /absolute/path/to/unified.jsonl` only when a supervised launcher
stores it elsewhere.

New container supervisors fetch and pin the server's model price manifest in
`SCOREBENCH_GROK_PRICING` before inference. The helper prices each deduplicated
request using its inclusive prompt size: at or above 200,000 tokens, all input,
cached-input, and output rates double. Reasoning is already included in output
and is never added twice. Live snapshots and final flags include `cost_usd`;
working-token counts remain unchanged. The manifest is saved with the baseline
and cannot change mid-run. Cost-budget launches with missing pricing fail before
model work, not after spending the allocation.

These are global public API-equivalent costs, not subscription charges or a
regional-endpoint invoice. Old cumulative-only snapshots cannot identify the
request tiers. Deployment does not repair retained runs or update pinned workers.
For a manual native run, save the scoped `run progress` response's
`progress.model_pricing` object and pass its absolute file path as
`--grok-pricing` on every helper invocation, including `start`; do not invent
prices or attach a new price manifest to an existing baseline.

For Gemini, use an exact current-session `/stats` total. For provider/API
runners, sum the provider's usage fields for only this run and use
`provider_usage` or `runner_measured` provenance. If a provider reports cached
input inside an aggregate total, send disjoint input, output, and cache counters
instead of that aggregate.

### OpenRouter (automatic detection, with authoritative USD cost)

OpenRouter exposes exact tokens and billed cost in each response's `usage`
object. Capture them from the first request; an already-running harness cannot
be measured retroactively. Start the coding harness through the bundled launcher:

```bash
export OPENROUTER_API_KEY=sk-or-...
python3 "$SCOREBENCH_SKILL_DIR/scripts/openrouter_run.py" \
  --harness "Codex" --workspace "$PWD" -- codex
```

In `auto` mode, the launcher activates only when the configured base URL, Codex
provider, or selected model identifies OpenRouter. The presence of
`OPENROUTER_API_KEY` alone is deliberately insufficient. Use
`SCOREBENCH_OPENROUTER=1` for a custom harness whose route cannot be inspected,
or `SCOREBENCH_OPENROUTER=0` to disable wrapping explicitly. A detected route
without a key fails closed. Explicit Pi/OpenCode OpenRouter selection cannot
disable accounting with `SCOREBENCH_OPENROUTER=0`.

Only the launcher's loopback proxy holds the key. The harness process sees
`OPENROUTER_API_KEY` (and Claude Code's `ANTHROPIC_AUTH_TOKEN`) set to a
placeholder that the proxy replaces, so tool output and transcripts cannot echo
the real key. This is not a sandbox: a same-user process can still read the
launcher's environment. `OPENROUTER_BASE` must be `https://openrouter.ai` or a
loopback test server; any other host fails before launch.

The launcher selects OpenRouter's native Anthropic skin for Claude Code and its
OpenAI-compatible API for Codex and other harnesses. It replaces an
existing Codex provider `base_url` override in place so a later command-line
value cannot bypass accounting. Both top-level usage objects and the
`response.completed` envelope are captured. It creates private, workspace-local
`SCOREBENCH_OPENROUTER_LOG` and `SCOREBENCH_TOKEN_STATE` paths. Use one launcher
and workspace per parallel worker. Never share a usage log.

Pi and OpenCode use explicit native routes, not a generic `OPENAI_BASE_URL`
override. Through the generated `launch-with-accounting` wrapper, use:

```bash
./launch-with-accounting opencode run --pure --auto --model openrouter/deepseek/deepseek-v4.1-flash \
  --variant low --format json "$(cat worker-prompt.txt)"
./launch-with-accounting pi --no-extensions --provider openrouter --model deepseek/deepseek-v4.1-flash \
  --thinking low --mode json --print "$(cat worker-prompt.txt)"
```

Choose only the assigned harness, model, and effort. The wrapper checks the model
and effort against the manifest before run start. Pi/OpenCode recipes support
low, medium, and high effort. OpenCode receives explicit OpenRouter reasoning
variants rather than relying on built-in model-name heuristics. Its provider overrides are child-only;
the helper model is also on OpenRouter. Pi uses a private provider extension.
At preflight and launch, public OpenRouter metadata supplies the exact model's
tool support, limits, and reasoning capability, including models absent from
the CLI's bundled catalog. This makes no paid inference call. Native CLI cost
displays can use catalog estimates; ScoreBench instead records billed response
cost. Global provider settings are not edited. Do not use OpenCode `--attach`,
shared Pi sessions, or extensions that call a different provider independently.
Native-provider token parsers for these two harnesses are not implemented.

With runtime control enabled, the wrapper establishes a supervisor-owned zero
baseline and publishes changed usage every 30 seconds and at exit. `start` reuses
that baseline instead of replacing it. Keep using helper flags before submissions
for candidate-specific checkpoints. Pi/OpenCode workers must leave the final ping
to the wrapper: ScoreBench validates budget/target completion server-side. These
manual workers do not support sanitized native trace upload. OpenCode JSON-mode
workers can automatically resume a `length` stop in the same native session,
up to three attempts, after exact cumulative publication and identity/budget
checks. Pi reentry is not supported. OpenCode's output allowance is raised from
32,000 to 128,000 where provider metadata supports it; context remains
provider-derived and reasoning effort is unchanged. Provider limits can still
truncate a response. Never reset the baseline or start a replacement session.
For new cost experiments with the server's `cost-tail-v1` policy, continuation
requires conclusive positive remaining recorded budget. There is no percentage
allowance or forecast-cost cutoff; any cold-context estimate is diagnostic only.
This does not raise `budget.target`: stop when `budget.reached` is true. The
three-attempt limit still applies. Partial or unknown accounting does not
qualify for this automatic continuation policy; explicitly approved partial
recovery retains conservative admission checks. Actual cost still comes only
from the response ledger. In-flight requests may overshoot; this is not a hard
billing cap.
Under that policy, measured over-budget submissions retain their scores and
evidence but are invalidated for comparison. Existing protocols and prepaid
MPP allocations retain their original budget policies.
For retained OpenCode workers, first run the documented `--recover-session
ses_... --check` flow in the site's experiment-launching runbook, then request
owner approval before executing it. It preserves pairing and run identity.
The final result records `lifecycle_confirmed` and compact ping-attempt outcomes;
an unconfirmed lifecycle must be escalated, not silently treated as completed.
Retain their native JSON/session logs and `.scorebench/openrouter/result.json`;
never use Codex/Claude trace auto-discovery as a substitute.

The helper automatically reads `$SCOREBENCH_OPENROUTER_LOG`; do not also pass a
Codex, Claude, or Grok transcript source. Baseline and snapshot normally reduce
to:

```bash
python3 "$SCOREBENCH_TOKEN_HELPER" start \
  --state "$SCOREBENCH_TOKEN_STATE"
# before each submit:
TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE")"
scorebench submit path/to/solution --label short-name $TOKEN_FLAGS
```

`TOKEN_FLAGS` includes exact, run-relative token components and OpenRouter's
authoritative `--cost-usd`; ScoreBench does not substitute list-price estimates.
The low-level `openrouter_proxy.py` remains available for supervised custom
launchers, but direct proxy setup is not the normal worker flow.

For a cost-budget run, refresh the server-side budget before reading progress:

```bash
CURRENT_TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE")"
scorebench run usage $CURRENT_TOKEN_FLAGS \
  --note "OpenRouter budget checkpoint"
scorebench run progress
```

This is a local ledger read plus one ScoreBench request; it does not make an
extra model call. A single in-flight model response can still cross the budget.
Usage becomes available when that response completes; a flat ledger during a
stream does not prove zero spend. Follow the assigned budget completion policy,
not a rounded remaining-dollar estimate. Missing included usage fails accounting; a
partial set of reported costs is never a complete run cost. Preserve the ledger
and report the missing measurement rather than resetting or fabricating it.

For scientific experiments, updated wrappers use the server-announced
`openrouter-infrastructure-v1` policy. Explicit 408/429/500/502/503/504 upstream
failures without model output are excluded infrastructure requests: zero
experiment cost and tokens by definition, not a claim of zero provider billing.
The append-only ledger preserves each exclusion, request ID, response digest,
status/error code and any provider usage. Published provenance is
`openrouter_experiment_usage`, confidence `exact`, accounting basis `experiment`.
Final results separately report excluded requests, known excluded provider cost,
and how many excluded requests have unknown provider cost. Do not mark these
runs approximate solely because of excluded infrastructure overhead.

The proxy retries header/non-stream gateway errors and 429 rate limits at most
three times, with jitter/backoff or `Retry-After`; waits above 60 seconds are
delegated to the native client with the header intact. Explicit stream gateway
errors before output are excluded but passed through, never blindly replayed.
Authentication/credits/invalid requests need correction. Model output (including
reasoning and length stops) is still counted; missing receipts and ambiguous
TLS disconnects are not automatically gateway exclusions. Standalone/prepaid
allocations keep strict provider accounting. Existing historical gaps require
evidence, not a baseline reset or a manual edit to the ledger.

Keep `http-errors.jsonl` with the ledger and request journal. It saves only
sanitized status/type/size/hash diagnostics, not prompt or response contents.

Connection failures are not all accounting gaps. The proxy retries a connection
that demonstrably failed before the inference request was sent, at most three
attempts with one- and two-second backoff. Certificate verification failures
are not retried or bypassed. Such unsent attempts do not incur generation cost
and do not invalidate earlier receipts. Requests are not followed through
redirects or replayed by the proxy after ambiguous acceptance.

After a response starts, the proxy retains a conclusive final usage receipt even
if the connection subsequently breaks or omits `[DONE]`. If a final stream receipt
is missing but its generation ID was captured, bounded generation-metadata GETs
run before accounting fails; new inference waits during this check. Valid native
usage, reported cost and a terminal finish reason supply a receipt with lookup
provenance, without replaying inference. The metadata must match the assigned
model, or its dated canonical model through an explicit `/api/v1/models` alias
mapping retained with the lookup. Never infer aliases from name prefixes.

An inconclusive lookup, an interrupted stream without a generation ID, or a
request sent without receiving a response still has unknown cost. The ledger
records that gap and the proxy blocks new inference requests while
allowing already-started responses to drain. Neither SDK retries nor later
successful receipts resolve the missing cost. Do not use length-limit recovery
for an incomplete ledger or report the last accepted snapshot as final spend.

Retained OpenCode request/header transport failures and missing final stream
receipts with a captured generation ID have a separate owner-approved
partial-accounting recovery mode. See the canonical experiment-launching runbook:
`--recover-session ses_ORIGINAL --accept-accounting-gap --check` assesses the same
session without inference or accounting writes. Execution without `--check` needs
explicit owner acceptance that missing charges remain unknown, confirmed tokens
and cost are lower bounds, and remaining budget is only an upper bound. Do not
choose this mode autonomously or imply a hard total-spend guarantee.

For stream gaps, the check uses the existing OpenRouter key to retrieve generation
metadata, validates the exact generation ID and assigned model, and requires native
input/output/cache counts and reported `total_cost`. It includes the recovered
usage once, with reasoning counted within output. A zero cost and null finish
reason remain observed metadata, not proof of free inference or settled billing;
the run stays partial. The check reports its proposed totals and lookup evidence
without writing them. On approved execution, the acknowledgement preserves the
source, retrieval time and metadata without replacing the original error row.
Lookups with missing fields, mismatched IDs/models or conflicting receipts remain
blockers. Retry transient lookup failures with another check, not inference.

Refresh the complete coordinator skill before using this flow with an older
retained workspace; `openrouter_generations.py` must accompany the entrypoint.
An old helper refusing stream gaps cannot be fixed by repeating the same check.

The supervisor preserves every receipt and the original baseline, records hashed
evidence in `accepted-gaps.json`, and publishes `openrouter_usage_partial` with
parsed confidence. The token helper automatically reads this acknowledgement for
future usage and submission flags. Do not override its provenance to exact.
Another gap still stops inference; acknowledgement covers only the recorded
errors, not future ones. `accounting_ok: true` means accepted accounting, while
`accounting_complete: false` and `accounting_quality: partial` identify these
incomplete totals even after successful completion. Do not remove error rows or
manually write acknowledgement files. Missing-cost receipts and corrupt ledgers
remain blockers. Both updated skill and server support are required.

On failures, preserve `transport-errors.jsonl` beside the ledger as well as
`result.json` and native logs. Transport diagnostics record a local request ID,
phase, exception type, and attempt number, never credentials or prompt text.
The local request ID is not an OpenRouter generation ID. Older proxies did not
record these details, so a generic transport error may not be reconcilable from
retained evidence. Verify the final server lifecycle through `run progress` and
`run current`; a preparation status of `ready` describes launch preparation,
not a live model process.

Never broadly search `~/.codex`, `~/.claude`, browser profiles, shell snapshots,
or old transcripts to infer usage.

### Use An Absolute State Path

`--state` must be an absolute path. The default and any relative value are
resolved against the current working directory, so a worker that runs `start`
from one directory and `flags` from another silently loses its baseline and
then reports:

```text
token usage baseline missing: run this first after the harness run is established
```

Because the middleware rejects submissions without a token snapshot, that lane
cannot submit at all until the baseline is restored. Pass an absolute path
explicitly, for example `--state /work/.harness-token-usage.json`, and keep the
same value for `start`, `status`, and `flags`.

There is no built-in default path. Either pass `--state` on every call or export
`SCOREBENCH_TOKEN_STATE` once for the run:

```bash
export SCOREBENCH_TOKEN_STATE=/work/.harness-token-usage.json
```

Omitting both fails immediately rather than writing a baseline somewhere the
next invocation will not look for it.

## Before Every Submission

Take another snapshot from the same source and generate flags:

```bash
TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --total-tokens <current_total_tokens> \
  --source codex_goal)"
```

Generated flags include the helper's accounting schema version. ScoreBench
uses that version to apply strict monotonicity checks without changing legacy
runs that began under an older accounting contract.

Codex JSONL:

```bash
TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --codex-jsonl "$CODEX_EXEC_JSONL" \
  --source codex_exec_jsonl \
  --confidence exact)"
```

Claude Code JSONL:

```bash
TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --claude-jsonl "$CLAUDE_CODE_JSONL" \
  --source claude_code_jsonl \
  --confidence exact)"
```

Grok session JSONL:

```bash
TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --grok-jsonl "$GROK_SESSION_JSONL" \
  --source grok_session_jsonl \
  --confidence exact)"
```

The helper subtracts the run-start baseline and emits `--total-tokens`, the
available run-relative component flags, `--usage-source`,
`--usage-confidence`, and `--tokens-total-source`. JSONL counters default to
exact after schema validation and deduplication. Cache reads do not inflate the
working-token total, but the server prices them at the model's cache-hit rate.
Do not hand-write or pre-normalize those flags unless the helper itself is
unavailable.

Use the resulting flags in the same submission call:

```bash
scorebench submit path/to/solution \
  --label short-name \
  --idempotency-key short-name-v1 \
  $TOKEN_FLAGS
```

Scorebench computes candidate deltas from cumulative run-relative totals. Do
not pass `--tokens-delta` manually.

## Final Run Usage

Before ending or handing control back, take one final snapshot from the same
source and record it:

```bash
FINAL_TOKEN_FLAGS="$(python3 "$SCOREBENCH_TOKEN_HELPER" flags \
  --state "$SCOREBENCH_TOKEN_STATE" \
  --total-tokens <current_total_tokens> \
  --source codex_goal)"
scorebench run usage $FINAL_TOKEN_FLAGS
```

The JSONL forms use the same arguments as the pre-submit examples. Reports
prefer this final run measurement over inference from the last candidate.

JSONL-backed helper invocations include exact provider breakdown fields
automatically. For another exact source, they may be included manually:

```bash
scorebench run usage \
  --total-tokens <final_total> \
  --input-tokens <exact_input> \
  --cached-input-tokens <exact_cached_input> \
  --output-tokens <exact_output> \
  --reasoning-output-tokens <exact_reasoning_output> \
  --usage-source codex_usage \
  --usage-confidence exact \
  --tokens-total-source final_goal_usage
```

Omit any unavailable breakdown. Never invent component counts.

Scorebench hardcodes a dated public API price table on the server. The skill
never guesses a price or computes invoice spend locally. Dashboard values with
incomplete historical usage are marked as estimates; see
<https://scorebench.dev/ui/docs/cost-accounting/>.

## Antigravity CLI

Antigravity CLI (`agy`) runs Gemini 4 models. Its exact usage is in the headless
`--output-format stream-json` stream: each finished (`DONE`) step that called a
model carries `usage` with `input_tokens` (cache reads excluded),
`cache_read_tokens`, `output_tokens` (thinking included) and `thinking_tokens`.
Container workers capture that stream themselves and expose it as
`$ANTIGRAVITY_STREAM_JSONL`; pass it to the helper with `--antigravity-jsonl`.
The helper counts each (conversation, step) once, keeps one conversation per
stream (resume with `--conversation <id>`, which continues the step numbers),
reads subagents from the stream or their `brain/<id>` transcripts, and never
reports less than the largest cumulative `result` usage. Antigravity reports no
dollar cost; ScoreBench prices the disjoint counters at the model's list rates.
