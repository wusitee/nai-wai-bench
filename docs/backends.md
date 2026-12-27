# Backends and models

English | [简体中文](backends.zh-CN.md) | [繁體中文](backends.zh-Hant.md)

Most models run through agent CLIs that are already installed and logged in on your machine, so the
benchmark uses existing subscriptions or the CLIs' own provider configuration: Codex, Claude Code (also
for other providers' Anthropic-compatible endpoints), pi, and ACP agents. The `openai` backend calls an
OpenAI-compatible API with a key.
Models are configured in `models.toml`; put machine-specific paths or extra models in `models.local.toml`
(git-ignored), which is merged per model.

Every agent call starts in a fresh, empty temporary directory so agents never load this repository's
`AGENTS.md`/`CLAUDE.md` or other project context. The Claude, Codex, and pi CLIs are started through the
executable found on `PATH` at call time (on Windows, the npm `.cmd` shim) and their output is read as
UTF-8; the recorded command template keeps the bare command name. `cmd.exe` parses a `.cmd` shim's
command line again, so a call is refused when an argument, such as the shim path or an attachment path
under `TEMP`, contains `% ! & | < > ^`; use a plain `TEMP` path or a native executable instead.

Every attachment is copied at call time into a separate fresh temporary directory as `image-1.<ext>`,
`image-2.<ext>`, and so on, preserving order. This covers subject stimuli, generation references, and
judges' reference and generated images. Codex receives only these neutral paths through `--image`;
ACP and pi image blocks contain base64 data and MIME type, with no URI or name; Claude uses base64
sources; the OpenAI backend uses data URLs. Logical repository/run-relative paths remain in records only.
Generated-image collection excludes input copies by content hash. The API backend starts no agent process
and sends no working directory; all CLI/ACP processes use fresh temporary working directories.

Every sample records `meta.client`: the CLI name and version, ACP `agentInfo` name and version, or API host. Image samples also record `meta.c2pa`, the vendor-declared generators and action descriptions read from C2PA content credentials without verifying signatures. Missing credentials are recorded as `null`.

An empty understanding answer is recorded as an error and retried on the next run. Some ACP agents end
their turn without text when their API cannot be reached.

## Collection settings and metadata

`effort` is shared across backends: Codex sets `model_reasoning_effort` (the legacy `reasoning` key is
still accepted), Claude passes `--effort`, pi passes `--thinking`, and ACP sets its advertised session
option. The configured ACP `effort_option` selects that option explicitly; otherwise the `thought_level`
category is used.
DeepSeek uses `reasoning_effort=high`; Kimi uses `thinking=high`, below its `max` setting. Gemini's `high`
is encoded in its model id and recorded with `effort_source="model-id"`. The image relay stays `low`.
An unavailable or unconfirmed ACP or pi setting fails with `BackendError`; unsupported API effort also fails.
`default` leaves the client's effort control unset.

Each subject/judge record stores sanitized `settings` and a 16-hex `settings_id`. Settings include the
backend, configured model, effort/source, requested ACP config, command template, hashes of referenced
repository files, and the hostname of an OpenAI- or Anthropic-compatible endpoint. Environment names may
be recorded; their values and API keys are excluded. Labels, prices, and timeouts do not change identity. Changed settings or referenced patches
prevent reuse of cached samples; successful records require a new run or explicit `--force` before
replacement. Image jobs additionally require `input_names="neutral"`. ACP also records
all reported current session values as `meta.session_config`. `meta.resolved_model` holds the model the
client reports, or `null` when unavailable. Judge freshness uses the target JSON's SHA-256, so replacing
its bytes invalidates a judgment even when its modification time is preserved.

Every written result, including errors, has `collected.started_at`, `finished_at` (UTC), `revision`, and
`nwb_version`. Revision is captured once per process and gains `+dirty` when `bench/`, `src/`, `config/`,
or `models.toml` differ from HEAD. A collection invocation that executes jobs appends its UTC time, argv,
revision, version, and involved models' settings to `runs/<run>/collection.jsonl`.

Raw `meta.usage` is retained. `meta.tokens` normalizes these counters:

| Counter | Meaning |
|---|---|
| `input` | All input, including cache reads and writes |
| `cached_input` | Input served from cache |
| `cache_write` | Input written to cache, when reported |
| `output` | All output, including reasoning/thinking |
| `reasoning` | The reasoning subset of output, when reported |

Missing counters are `null`, never inferred as zero. Codex output already includes reasoning. Claude
input sums `input_tokens`, `cache_creation_input_tokens`, and `cache_read_input_tokens`; its reported
dollar estimate is retained as both `cost_usd` and `cost_usd_reported`, except for custom endpoints, where
it would apply Anthropic prices. OpenAI-compatible usage maps prompt/completion counters and their
cache/reasoning details. pi reports uncached input, so normalized input adds its `cacheRead` and
`cacheWrite`; output includes its `reasoning` subset. pi reports counters a provider omits as 0.
`meta.usage` sums these counters and pi's list-price `cost` over the turn's assistant messages; the cost is
retained as `cost_usd_reported`, also for subscription logins. ACP accepts per-call `inputTokens`,
`outputTokens`, `thoughtTokens`, `cachedReadTokens`, and `cachedWriteTokens` from prompt results,
usage notifications, or `_meta`. When a native ACP `totalTokens` proves that cache counters are
additional to `inputTokens`, normalization adds them to input; otherwise input is treated as inclusive.
The checked dsh and Kimi clients' automatic notifications report only context occupancy (`usage_update.used/size`), retained as `meta.usage_updates`; that is not billable usage.
Kimi Code CLI 2.3.1 also exposes `/usage`, a local command returning session input/output totals without
another model call. Kimi entries opt in with `usage_command="/usage"`; each sample uses a fresh session,
so those totals cover its one subject or judge prompt. Output includes thinking; cache/reasoning subsets
remain unknown. The command must be advertised before it is sent. Its text and any parse/request error
are stored in `meta.usage_command`, separate from the answer; parsed counters set
`meta.tokens_source="usage-command"` without changing raw `meta.usage`. Unrecognized totals stay unknown.
The checked dsh client advertises no comparable command, so its normalized tokens remain unavailable.
Antigravity's usage availability has not been verified. Legacy records without these fields remain
readable; their missing telemetry stays unknown.

## Model fields

| Field | Meaning |
|---|---|
| `backend` | `codex`, `claude`, `pi`, `acp`, or `openai` |
| `vendor` | Used to keep judges from scoring their own vendor's models |
| `model` | Model id passed to the backend (pi: `provider/id`) |
| `label` | Display name in the results site (defaults to the model entry name) |
| `can` | Any of `text`, `vision` (accepts images), `image` (generates images) |
| `effort` | Reasoning level, or `default` when no graded control is exposed |
| `reasoning` | Legacy Codex alias for `effort` |
| `effort_option` | ACP option id for effort (e.g. `reasoning_effort` or `thinking`) |
| `effort_source` | `model-id` when effort is encoded in the model id |
| `tool_profile` | Codex only: versioned `legacy-v1` or `isolated-v1` text/vision command configuration |
| `command` | ACP only: agent command; `~`, `${VAR}`, and `${NWB_ROOT}` (repository root) are expanded |
| `env` | ACP, Claude, and pi: extra environment, expanded like `command`; only variable names are recorded |
| `config` | ACP only: session config options to set, as `{ id = "value" }` |
| `usage_command` | ACP only: opt-in advertised local command for session token totals (currently Kimi `/usage`) |
| `auth` | ACP only: an auth method id to call `authenticate` with before each session |
| `base_url`, `api_key_env` | OpenAI only: API base URL (ending in `/v1`) and the environment variable holding the key |
| `cc_switch` | OpenAI and Claude: name of a [CC Switch](https://github.com/farion1231/cc-switch) provider to take the endpoint and key from |
| `timeout` | Seconds per call (default 600) |

## Codex (`backend = "codex"`)

Runs `codex exec --json` with the ChatGPT login from `codex login` (respects `CODEX_HOME`). The harness
passes `--ignore-user-config`, `--sandbox read-only`, and `web_search="disabled"`, and turns off the `apps`
feature (whose connector has its own web search), browser use, and computer use. Image generation is
disabled for text calls.

**Isolation limitation.** `--ignore-user-config` does not prevent Codex from loading global instructions (`$CODEX_HOME/AGENTS.md`) and installed skills. A fresh working directory excludes repository context, but does not make Codex calls context-free. Use a dedicated, logged-in `CODEX_HOME` without personal instructions or skills for a clean benchmark. Earlier smoke samples used the normal user home.

**Image generation** (`can = ["image"]`) uses Codex's built-in `image_gen` tool. The chat model is told to
pass the benchmark prompt to the tool verbatim; images are copied from
`$CODEX_HOME/generated_images/<thread>/`. The harness then reads the session rollout
(`$CODEX_HOME/sessions/**/rollout-*-<thread>.jsonl`) and records in `meta.audit` how many `image_gen` calls
were made and whether each received the prompt unchanged. Reference-tier prompts attach the reference image
with `--image`.

The tool has no model parameter: Codex (through at least 0.168 prereleases) requests `gpt-image-2`, and
OpenAI's service chooses the image model behind it. Neither the tool result nor the image's C2PA credentials
(`ChatGPT` / `gpt-image`) name the effective model or variant, so an image-model version is identified only
by collection date and Codex version (`meta.client`).

When the image tool's result reports `moderation_blocked`, the provider's safety system rejected the
request or its output. The sample is then recorded with `refused` and no images instead of an error.
A refusal is a model outcome: it is not retried automatically (`--force` regenerates it), and when its
prompt audit is verbatim it scores 0 in the ranking panel.

### Codex tool profiles

`tool_profile="legacy-v1"` preserves the original text/vision command: web search plus the `apps`,
`browser_use`, `browser_use_external`, and `computer_use` features are disabled, along with image
generation for understanding/judge calls. Shell, image-viewing, and agent features remain available;
attempted tool use still contaminates an understanding answer.

`tool_profile="isolated-v1"` adds these eleven disabled features for text/vision calls:
`shell_tool`, `unified_exec`, `multi_agent`, `multi_agent_v2`, `plugins`, `skill_search`, `goals`,
`sleep_tool`, `view_image`, `collaboration_modes`, and `default_mode_request_user_input`.
The flags follow the effort argument and precede neutral image attachments, matching the retained
isolated collection commands. Generation relays retain their image-tool configuration in either profile.

The profile is reflected in the command fingerprint. The retained Sol/Astra baseline uses `legacy-v1`;
Terra, GPT-5.6-Sol, GPT-6.2-Astra, and GPT-6.2-Sol rows use `isolated-v1`. Reports identify these conditions per row and in collection
metadata. These historical rows do not constitute a uniform collection protocol; see
[the selected comparison](releases.md#selected-comparison). To collect a controlled comparison, select
the same profile for its subject configurations and use a new run name. Individual legacy executable
paths and current environment-variable command templates can also produce different settings IDs.

## Claude (`backend = "claude"`)

Runs `claude -p` with the Claude Code login. Tools, MCP servers, and settings sources are disabled, and the
coding-agent system prompt is replaced with a neutral one. Images are sent as content blocks via
`--input-format stream-json`. Text and vision only.

A reply that reaches Claude Code's output-token limit is continued in further turns after Claude Code's own
"Output token limit hit" user prompt, and fails after several continuations. The answer is the text of every
turn in order (Claude Code's `result` holds only the last text block), and `meta.turns` records the turn count.
For a model it does not recognize, Claude Code requests 32,000 output tokens per turn unless
`CLAUDE_CODE_MAX_OUTPUT_TOKENS` is set (at most 128,000). The variable is inherited from the collector's
environment and is not part of the settings identity, so keep it the same within a run.

### Other providers through Claude Code

Claude Code can run another provider's model through an Anthropic-compatible endpoint. Because settings
sources are disabled, the endpoint comes from the model entry: `env` sets `ANTHROPIC_BASE_URL` and a key
variable, or `cc_switch` takes the environment of a CC Switch Claude Code provider (the `env` object
CC Switch writes into Claude Code's settings). Explicit `env` values override CC Switch values. `model` is
passed to `--model` and must be the provider's model id.

```toml
[models."deepseek-v4-pro-cc"]
label = "DeepSeek-V4-Pro (Claude Code)"
backend = "claude"
vendor = "deepseek"
model = "deepseek-v4-pro"
effort = "default"
env = { ANTHROPIC_BASE_URL = "https://api.deepseek.com/anthropic", ANTHROPIC_AUTH_TOKEN = "${DEEPSEEK_API_KEY}" }
can = ["text"]
```

When an entry sets `ANTHROPIC_BASE_URL`, it must also provide `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_API_KEY`;
otherwise the call fails, because Claude Code would fall back to its own login. Inherited `ANTHROPIC_*`
variables and `CLAUDE_CODE_OAUTH_TOKEN` are removed from the call's environment, so Anthropic credentials
never reach the other provider. Inherited Bedrock, Vertex, and Foundry routing switches are also removed
so the request reaches the configured endpoint. The settings record the endpoint hostname, the CC Switch
provider name, and environment variable names, never their values. Claude Code's
cost estimate is not retained for these entries. Use `effort = "default"` unless the provider documents
support for Claude Code's effort control; the harness cannot confirm that the endpoint applied it. Set
`vendor` to the model's vendor so judge independence still applies. Images are sent as for Anthropic
models; list `vision` only if the endpoint accepts image blocks.

## pi (`backend = "pi"`)

Runs the [pi coding agent](https://github.com/earendil-works/pi) (`@earendil-works/pi-coding-agent`) in RPC
mode (`pi --mode rpc`), using pi's subscription logins, API-key environment variables, and custom providers
from `~/.pi/agent/models.json` (or `PI_CODING_AGENT_DIR`). This reaches any provider pi supports, including
local OpenAI-compatible servers. Sessions are not saved, and tools, extensions (including pi's built-in MCP
support), skills, prompt templates, themes, context files, and automatic network activity such as catalog
refreshes are disabled. The coding-agent system prompt is replaced with a neutral one, global `SYSTEM.md`
and `APPEND_SYSTEM.md` files are not loaded, and pi still adds the temporary working directory. pi's
automatic retry is turned off, because pi ends the turn before retrying. A provider rate-limit error (HTTP 429)
is instead resent in a fresh session after the provider's retry-after hint, honored up to the call's `timeout`
(without a hint: 5, 10, 20… seconds, at most 120), up to six times; an error that leads with another HTTP status is
not retried; `meta.rate_limit_retries` counts these and `meta.seconds` covers the final attempt. Other
failed samples are retried on the next run. Text and vision only.

`model` must name the model exactly as `provider/id` or `id`. Because pi falls back to another model and
clamps unsupported thinking levels without failing, the harness reads the session state before prompting
and fails when the selected model, the thinking level, or the model's image input differs from the request.
An id missing from pi's model registry inherits the capabilities of the provider's default model; declare
it in pi's `models.json` so its image input and reasoning support are accurate. `effort` is a pi thinking
level (`off`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`), or `default` to keep pi's configured
level; the session's level is recorded in `meta.session_config`.

```toml
[models."qwen3-vl-pi"]
label = "Qwen3-VL (pi, OpenRouter)"
backend = "pi"
vendor = "alibaba"
model = "openrouter/qwen/qwen3-vl-235b-a22b-instruct"
effort = "default"
can = ["text", "vision"]
```

pi still reads its global `settings.json`, which can set defaults such as the thinking level. For a clean,
reproducible configuration, point `env = { PI_CODING_AGENT_DIR = "~/.pi-nwb" }` at a dedicated, logged-in
pi directory. For MCP agent tasks (such as Blender 3D modeling), pi runs with `--no-builtin-tools`,
`--no-extensions --extension builtin:mcp`, and `--tools <allowed>` against an isolated temporary
`PI_CODING_AGENT_DIR` containing only copied auth/model/settings files plus the per-sample `mcp.json`
(`autoEnableCodemode: false`, `exposure: "direct"`). In MCP mode pi's in-session auto-retry stays enabled
and the harness waits for `agent_settled`, enforcing `max_turns` via `turn_end` events and preserving work
with `stop_reason = "max_turns"` when the cap is reached.

### TokenRhythm (`egg-alpha`, `hy4`, `neohorse-1.5-flash-preview`, `glm-5.4`)

TokenRhythm's Chat Completions endpoint (`https://tokenrhythm.studio/v1`) is declared in
`~/.pi-nwb/models.json` under the `tokenrhythm` provider (`apiKey` may be a literal, `$NAME`, or `!command`):

- `egg-alpha` is an undisclosed preview model (`thinkingFormat = "openai"`, `effort = "high"`).
- `hy4` is Tencent Hy4 (`contextWindow: 1048576`, `maxTokens: 65536`, `thinkingFormat = "openai"`). Hy4 exposes
  a binary thinking switch: graded `reasoning_effort` values (`low` through `max`) run deep thinking
  (`effort = "high"`), while `reasoning_effort: "none"` disables thinking (`hy4-off`, requiring
  `"thinkingLevelMap": { "off": "none", ... }` in `models.json` so `--thinking off` sends `"none"` rather than
  omitting `reasoning_effort`).
- `glm-5.4` is Zhipu GLM-5.4 (`contextWindow: 1048576`, `maxTokens: 131072`, `thinkingFormat = "openai"`).
  Thinking is always on (`enable_thinking: false` fails with `REASONING_REQUIRED`), and `reasoning_effort`
  scales across `low`, `medium`, `high`, `xhigh`, and `max` (`glm-5.4-low`, `glm-5.4-medium`, `glm-5.4`,
  `glm-5.4-xhigh`, `glm-5.4-max`; declare `"thinkingLevelMap": {"off": null, "minimal": "minimal", "low": "low",
  "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}` in `models.json` so pi exposes `xhigh`
  and `max`).
- `neohorse-1.5-flash-preview` is TokenRhythm's preview agentic model (`contextWindow: 1048576`,
  `maxTokens: 128000`). Its endpoint rejects graded `reasoning_effort` values (`low`/`medium`/`high`) with
  HTTP 400, enables thinking when `reasoning_effort` is omitted (`effort = "default"`), and disables thinking
  only when `reasoning_effort: "none"` (`neohorse-1.5-flash-preview-off`). Its `models.json` entry therefore
  overrides `compat` with `"thinkingFormat": "qwen"` and `"supportsReasoningEffort": false`, and sets
  `"samplingParamsByThinkingLevel": {"off": {"reasoning_effort": "none"}}` so `off` sends `"none"` while
  `default` omits `reasoning_effort`. Collect preview models with `--jobs 1` to respect stricter concurrency limits.

```json
{
  "providers": {
    "tokenrhythm": {
      "baseUrl": "https://tokenrhythm.studio/v1",
      "api": "openai-completions",
      "apiKey": "$TOKENRHYTHM_API_KEY",
      "compat": { "thinkingFormat": "openai", "supportsReasoningEffort": true,
                  "supportsDeveloperRole": false, "supportsStore": false },
      "models": [{ "id": "egg-alpha", "reasoning": true, "input": ["text", "image"],
                   "contextWindow": 1000000, "maxTokens": 128000,
                   "cost": { "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0 } }]
    }
  }
}
```

With `thinkingFormat = "openai"`, pi sends its thinking level as `reasoning_effort`, so `effort = "high"`
applies. The router rate-limits bursts with HTTP 429 (`MODEL_CALL_FAILED`, with `retryAfterSeconds`), so
collect with `--jobs 1`.

The label "likely Qwen 4" comes from token counts, not from the router. On the same pi prompts, egg-alpha's
input token counts differ from Qwen4-Max's and qwen4-max-preview's by 1–2 tokens on average. Qwen 3.8 and 3.7
models differ by about 10 tokens, and GLM-5.3-Flash by about 21. On the 24 Nai-hub images, comparing each
model's smallest count over three repetitions, 23 of egg-alpha's counts are within two tokens of Qwen4-Max's.
Matching counts suggest the same tokenizer and image preprocessing, not the same model or checkpoint, so
`vendor` stays `undisclosed`.

### Zhipu GLM (`glm-5.3-flash-pi`)

`glm-5.3-flash-pi` runs GLM-5.3-Flash through pi's built-in `zai-coding-cn` provider (the open.bigmodel.cn
GLM Coding Plan endpoint, key in `ZAI_CODING_CN_API_KEY`), so no `models.json` entry is needed. In that
provider's catalog GLM-5.3-Flash is the only GLM-5.3 model with image input; pi maps `effort = "high"` to
`reasoning_effort: "high"`. Some vision prompts send the model into very long reasoning that does not
finish; the entry allows 900 seconds per call, and timed-out samples are retried on the next run.
The entry's token prices are estimates from pi-ai 1.5.0's model catalog, rather than independently
verified official rates; Coding Plan subscriptions are not billed per token.

### Qwen Token Plan (`qwen4-max-pi`)

`qwen4-max-pi` runs Qwen4-Max through the Qwen Token Plan individual edition. pi 1.5.0's built-in
`qwen-token-plan-individual` provider does not list `qwen4-max` and points at the international endpoint,
which rejects keys issued in mainland China, so `~/.pi-nwb/models.json` declares a provider for the
CN endpoint:

```json
{
  "providers": {
    "qwen-token-plan-cn-individual": {
      "baseUrl": "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
      "api": "openai-completions",
      "apiKey": "$QWEN_TOKEN_PLAN_API_KEY",
      "compat": { "thinkingFormat": "qwen", "supportsReasoningEffort": true, "supportsStrictMode": true,
                  "supportsDeveloperRole": false, "supportsStore": false },
      "models": [{ "id": "qwen4-max", "reasoning": true, "input": ["text", "image"],
                   "contextWindow": 1000000, "maxTokens": 131072,
                   "cost": { "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0 },
                   "thinkingLevelMap": { "off": "none", "minimal": "minimal", "low": "low", "medium": "medium",
                                         "high": "high", "xhigh": "xhigh", "max": "max" } }]
    }
  }
}
```

The endpoint accepts `reasoning_effort` values `none`, `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, and
`max`, but `qwen4-max` has three thinking levels, `low`, `high`, and `xhigh`; Qwen's [model
notes](https://docs.qwencloud.com/developer-guides/getting-started/latest-model) map `minimal` to `low`,
`medium` to `high`, and `max` to `xhigh`, and `none`/`off` turn thinking off. `qwen4-max-pi` records pi's
requested `max`, which runs at `xhigh`; `qwen4-max-pi-high` is the same model at the standard `high`. The
`qwen4-max-pi-{off,minimal,low,medium,xhigh}` entries cover the remaining efforts; their saved runs
(`qwen4-max-<effort>-core`, `qwen4-max-<effort>-naihub`) are archived outside the release, and the alias pairs
serve as repeat runs of one setting. Token Plan usage is billed in subscription Credits, not per token; the
entry's `price` is Alibaba Cloud's pay-as-you-go list price for `qwen4-max` in the China (Beijing) region, the
same for thinking and non-thinking modes. The plan limits concurrent agents by tier (1–2 on Lite, 2–3 on
Essential), so collect with `--jobs 2` or fewer.

## ACP agents (`backend = "acp"`)

Any agent that speaks the [Agent Client Protocol](https://agentclientprotocol.com) over stdio. The client
sends `initialize`, optional `authenticate`, `session/new`, sets `model` and `config` options through
`session/set_config_option` (or `session/set_model` for agents that only offer that), then
`session/prompt`. It offers no file system or terminal capabilities. Permission requests are rejected for
text and vision prompts and approved for image generation.

For image generation the client collects images returned inline in tool results, files written to the
session directory, and image paths mentioned in tool calls, dropping duplicates and copies of the input
images. Tool calls whose title or kind mentions "image" are audited for the verbatim prompt, as with Codex.

Some agents run tools without asking permission, so every tool call is recorded in `meta.tools_used`;
understanding answers with any tool call are marked `contaminated` and not scored. Disable tools in the
agent itself where possible:

- **DeepSeek Harness** (`dsh`): `config/dsh-no-tools.patch.yml` is applied with `--patch` and disables the
  web, shell, file, working-directory, skill, subagent, todo, goal, and plan-mode plugins. New dsh releases
  can add tool plugins; after upgrading, check the composed tree with `--dump-config` and extend the patch.
  The ACP agent accepts images only when its default model takes image input, whatever model the session
  selects, so `deepseek-v4.1-flash` also applies `config/dsh-flash-default.patch.yml`. DeepSeek-V4-Pro is
  text-only. dsh adds its own context: each image is annotated with its SHA-256 and the path of a
  content-addressed copy under the dsh home directory, and a runtime-context message states the temporary
  working directory and file policy. Its ACP `agentInfo` version (`deepseek-harness-acp 0.0.1`) does not
  follow dsh releases, so `meta.client` does not identify the dsh version.

  Zhipu GLM models use dsh's pi-ai routes from `config/dsh-glm.patch.yml`: `zai-coding-cn`
  (open.bigmodel.cn, key in `ZAI_CODING_CN_API_KEY`) and `zai` (api.z.ai, key in `ZAI_API_KEY`). Both
  catalogs point at the GLM Coding Plan endpoints; set a route's `baseURL` in another patch to use a different
  endpoint. The `glm-5.3` and `glm-5.3-flash` entries use `zai-coding-cn`. GLM-5.3 is text-only;
  GLM-5.3-Flash accepts images and applies `config/dsh-glm-flash-default.patch.yml`, for the reason above.
  For Z.ai, override `model` with `'["zai","glm-5.3"]'` in `models.local.toml`; a Z.ai vision entry needs
  a default-model patch that names `zai`.
- **Kimi Code** (`kimi acp`): `config = { mode = "default" }` makes every tool call ask for approval, which
  the harness rejects for understanding prompts. Plan mode is unsuitable: K3 drafts a plan and repeatedly
  tries to leave plan mode or ask the user a question, until the call times out.
  Vision calls can be slow and occasionally hang until the timeout; rerun to retry. The agent needs access
  to `api.kimi.com`; where that host is blocked it ends every turn without text.

The initialized agent name and version are saved in `meta.client`; generated images are inspected for vendor-declared `meta.c2pa` provenance without signature verification.

### Antigravity (Gemini)

Antigravity is not on `PATH`. Point the Gemini entries at it with environment variables (or override
`command`/`env` in `models.local.toml`):

- `NWB_AGY_ACP`: the standalone `agy_acp_server` executable used by `gemini-4-argon` and `gemini-image`.
  T3 Code installs one under `~/.t3/tools/antigravity-acp/<platform>/versions/<release>/agy_acp_server.par`.
- `NWB_AGY_CLI`: the Antigravity CLI 1.5+ (`antigravity`) executable used by `gemini-4-carbon*`,
  `gemini-4-hydrogen*`, and `gemini-4-neon*`, which launch `<NWB_AGY_CLI> acp` with
  `config/antigravity-no-tools` so built-in skills and tools are disabled.
- `NWB_AGY_HOME`: a Gemini home directory (`GEMINI_HOME`) holding `antigravity-acp/settings.json` with
  `{"auth": {"type": "oauth-personal"}}` and a saved login. The directory T3 Code's Antigravity provider
  has already logged in, `~/.t3/userdata/providers/antigravity/<id>/`, works.

The server needs access to `cloudcode-pa.googleapis.com`. Where that host is blocked, sessions fail with
`EOF occurred in violation of protocol`; route it through a working proxy first.

`gemini-image` uses Antigravity's built-in `generate_image` tool; reference-tier calls pass the attached
reference image to it as an input path.

## OpenAI-compatible APIs (`backend = "openai"`)

Sends one Chat Completions request (`POST {base_url}/chat/completions`) with a neutral system prompt, the
prompt, and images as base64 data URLs. No tools are offered, so this is a plain model call. Rate limits and
server errors are retried with backoff. Text and vision only.

Credentials come from `base_url` plus the `api_key_env` environment variable, or from `cc_switch`: the
named provider's pi or codex configuration in CC Switch's database (`~/.cc-switch/cc-switch.db`, or
`CC_SWITCH_DB`), read at run time so the key is never copied into this repository. Explicit `base_url` and
`api_key_env` override the CC Switch values.

The Xiaomi MiMo entries use the CC Switch provider `Xiaomi MiMo Token Plan`. The Token Plan endpoint serves
`mimo-v2.6-pro` and `mimo-v2.6-flash`, both of which accept images.

[MiMo's API reference](https://mimo.mi.com/docs/en-US/api/chat/openai-api) documents
`thinking.type=enabled|disabled`, enabled by default, with no graded reasoning-effort parameter.
MiMo entries therefore use `effort="default"`; the harness sends no speculative effort parameter.
