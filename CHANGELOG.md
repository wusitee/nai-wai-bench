# Changelog

All notable changes are documented here in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) style.
Software releases use semantic versions; suite ids version the evaluation panels and keys independently.

## Unreleased

- Add Naiwa v2 (`--suite naiwa-v2`): 24 silent clips in three games (restore a cut-up clip, the same with a degraded
  picture, put six copies of a dance in order). Every model watches through the same frame viewer with a fixed frame
  budget, and the edit fixes the key, so scoring is local. The ranking stays outside the NaiWai Index. Releases now
  select a run of this suite and publish it as the playable Clips page. See [the suite documentation](docs/naiwa-v2.md).
- Add `agent_command` for ACP models whose usual command turns MCP tools off, and support MCP calls in Antigravity 1.6.
- Extend the 0.1.0 comparison to 27 models through `rel-0.1-with-2026-12` and `rel-0.1-naihub-with-2026-12`, adding
  Claude Opus 5.6, Kimi K3.2 Flash, GPT-6.3-Astra, DeepSeek-V4.1-Flash-1214, GLM-5.4, Hy4, and Gemini 4 Carbon,
  Hydrogen, and Neon at high effort. Earlier observations and verdicts are unchanged. Kimi K3.2 Flash is listed
  without a Visual detail rank or index because Moonshot's service rejects one of the 24 images; see
  [the release notes](docs/releases.md#selected-comparison). Save archived core and Nai-hub runs at other efforts for
  GPT-6.3-Astra (`low`, `medium`, `xhigh`), DeepSeek-V4.1-Flash-1214 (`off`, `low`, `max`), GLM-5.4 (`low`, `medium`,
  `xhigh`, `max`), and Hy4 (`off`), outside the release.
- Select `frontend-2026-12` for the Rebuild pages: six recent models on the default tasks as 2D SVG pages and Blender
  scenes, with render fidelity scores. It replaces `frontend-pilot`, which stays saved.
- Let the pi backend run the Blender modeling tasks, in an isolated agent directory that exposes only the Blender tools.
- List a model on the overview's Meme ID and Visual detail cards when only that suite ranks it.
- Accept Kimi Code's tool-loading call in the Blender tool audit when every tool it loads is an allowed Blender tool.
- Record GPT-6.3-Astra annotations for all 24 Visual detail images and a review of all eight distinct
  core images. Both Astra annotators and their effort variants are flagged in the Visual detail and
  index rankings. The scoring keys and judge prompts are unchanged.
- Add offline appearance and motion scoring to frontend reports and release pages. Use
  `nwb frontend score --snapshot` to evaluate existing saved renders. Building the release now
  requires Pillow (`uv run --extra data nwb release`). The NaiWai Index and release pins are unchanged.
- Add the opt-in 18-second `relay` reconstruction task with 18 visible poses and 18 withheld frames.
  `nwb frontend collect --input gif` sends an animated reference to compatible clients.
- Add cost guardrails to the experimental frontend track (#23). Before spending anything,
  `nwb frontend collect` prints the selected tasks and kinds and a per-model cost estimate. The estimate
  prices earlier samples' token use at list prices, and kinds without history are listed as not
  estimated. On a terminal, collect then asks before starting (`--yes` skips the question).
  `--max-cost USD` stops starting calls once the budget is spent. A failed call that the provider still
  billed keeps its reported usage in the sample's `meta`, counts against the budget, and is appended to
  `runs/<run>/failed_calls.jsonl`; for the Claude Code backend this covers output-limit errors.
  `docs/frontend.md` lists measured per-kind costs, and `docs/contributing-results.md` marks the track as
  optional and high-cost.
- Retire the three.js 3D web track (`3d-*`) in the experimental frontend track in favor of Blender 3D
  (`blender-*`), removing the vendored three.js package, three.js prompts, and browser 3D rendering/gates.
  `nwb frontend collect --kinds` now defaults to `all` (`2d` SVG + `blender` 3D; pass `--kinds 2d` on
  Windows, without Blender, or for non-MCP backends). The 2D rendering harness ID changes (existing 2D
  renders in working runs will be re-rendered on the next `nwb frontend render`), while `blender_harness_id()`
  is unchanged. Retired `3d-*` files in working runs are skipped by `render` and `report` (with a warning),
  `sync` refuses to drop retired `3d-*` samples from working runs or existing snapshots, and historical
  published snapshots containing `3d-*` samples (such as `frontend-pilot` pinned in `releases/0.1.0.toml`)
  remain readable for release builds.
- Tag frontend panel tasks with a focus (`expression`, `motion`, `scene`) next to their difficulty, and add
  `nwb frontend collect --sample N [--seed S] [--focus ...] [--difficulty ...]`, which draws N tasks spread
  across focuses and difficulties instead of running a fixed list. The draw is recorded in the run, so
  every model collected into it is given the same tasks. The default tasks change from `001`, `004`, `007`,
  `008` (three of them motion tasks) to `001`, `007`, `009`, one per focus.
- Add a token bill to release sites (`bill/`, summarized on the overview): total tokens for running the
  benchmark, summed from every unique saved call under `results/`, and for building it, from the
  coding-agent usage snapshot `results/agent-usage.json` (`scripts/agent_usage.py`). The page breaks usage
  down by track and by model and reasoning effort, compares output tokens per task across efforts on
  shared tasks, and credits contributors with the `nwb contributions` ranking.
- Add run-time summaries to reports and suite pages: retained-call totals and per-track, per-model,
  and judge breakdowns, timing coverage, median/slowest tasks, and collection spans that distinguish
  resumed-session gaps and parallel calls from cumulative client time.
- Add Chinese/English origin-evidence text diagnostics and a sourced Naiwa origin guide, reviewed on
  2026-11-05 against the initial Bilibili investigation, its pinned screenshots, and the creator's
  origin-confirmation follow-up. Distinguish the early Xingye avatar from the later laughing variant,
  and historical prompt speculation from newly written reconstruction guidance. Existing ranked panels,
  generation prompts, retained judgments, and release inputs remain unchanged.
- Add the experimental frontend track (`nwb frontend collect|render|score|report|sync`).
  Models rebuild animated GIFs as inline SVG pages or Blender scenes. SVG pages that fail a
  gate get one revision by default (`--revise all` revises every page). Release manifests select
  a saved frontend run under `[frontend]` for the 复刻 Rebuild pages (`frontend/`). The 0.1.0
  comparison uses `frontend-pilot`. The track stays outside the NaiWai Index.
- Present the `core` and `naihub-v1` visual rankings as 识梗 Meme ID and 看图 Visual detail, and combine them
  in the versioned 奶蛙指数 · NaiWai Index (Meme ID 1/3, Visual detail 2/3, with paired bootstrap intervals).
  Release sites open with the index and write `index.json`; suite pages move to `meme-id/` and
  `visual-detail/`, and `naihub-v1/` redirects. Image generation moves to an experimental section outside
  the index.
- Add Qwen4-Max through the Qwen Token Plan's CN endpoint as a pi custom provider at max effort
  (`qwen4-max-pi`, run by the endpoint as xhigh) and at the standard high effort (`qwen4-max-pi-high`), and
  select both in the 0.1.0 comparison through `rel-0.1-with-qwen4-max` and `rel-0.1-naihub-with-qwen4-max`;
  earlier observations and verdicts are unchanged. Save the max row's frontend-track run as
  `qwen4-max-frontend` (not selected in the release). Save archived core and Nai-hub runs of the same model
  at the other efforts (`qwen4-max-pi-{off,minimal,low,medium,xhigh}`), outside the release.
- Add GPT-6.2-Astra through Codex (isolated-v1) at the standard high effort (`gpt-6.2-astra`) and select it
  in the 0.1.0 comparison through `rel-0.1-with-gpt-6.2-astra` and `rel-0.1-naihub-with-gpt-6.2-astra`;
  earlier observations and verdicts are unchanged. Save archived core and Nai-hub runs of the same model at
  low, medium, and xhigh (`gpt-6.2-astra-{low,medium,xhigh}`), outside the release, and the four efforts'
  frontend-track run as `gpt-6.2-astra-frontend` (not selected in the release).
- Add GPT-6.2-Sol through Codex (isolated-v1) at the standard high effort (`gpt-6.2-sol`) and select it in
  the 0.1.0 comparison through `rel-0.1-with-gpt-6.2-sol` and `rel-0.1-naihub-with-gpt-6.2-sol`; earlier
  observations and verdicts are unchanged. Save archived core and Nai-hub runs of the same model at low,
  medium, and xhigh (`gpt-6.2-sol-{low,medium,xhigh}`), outside the release, and the four efforts'
  frontend-track run as `gpt-6.2-sol-frontend` (not selected in the release).
- Label egg-alpha as "egg-alpha · likely Qwen 4": its input token counts match Qwen4-Max's within about
  two tokens on identical prompts and images. Its vendor remains undisclosed.
- Add GLM-5.3-Flash, the GLM Coding Plan's GLM-5.3 model with image input, run through pi's built-in
  `zai-coding-cn` provider at high effort (`glm-5.3-flash-pi`), and select it in the 0.1.0 comparison through
  `rel-0.1-with-glm-5.3-flash-and-images-2.6` and `rel-0.1-naihub-with-glm-5.3-flash`, retaining the
  Images 2.6 additions; earlier observations and verdicts are unchanged.
- Add ChatGPT Images 2.6 (`chatgpt-images-2.6`, Codex built-in image generation) to the experimental image
  track and select it in the 0.1.0 comparison through `rel-0.1-with-images-2.6`. That run also adds Opus 5.5
  verdicts for the October `chatgpt-image` row, which had none under the Opus-only judge policy; no existing
  verdicts change.
- Add egg-alpha, an undisclosed preview model on the TokenRhythm router, run through pi at high effort, and
  select it in the 0.1.0 comparison through `rel-0.1-with-egg-alpha` and `rel-0.1-naihub-with-egg-alpha`;
  earlier rows are unchanged. The pi backend now resends provider-rate-limited (HTTP 429) prompts after the
  provider's retry hint.
- Select Claude Fable 5.1 (high) in the 0.1.0 comparison through the merged runs `rel-0.1-with-fable-5.1`
  and `rel-0.1-naihub-with-fable-5.1`, matching the published site; earlier rows are unchanged.
- Use Opus 5.5 as the sole default judge and for the selected 0.1.0 core comparison, including
  self-judgments; retain other judges' raw verdicts and score reports, sites, snapshots, exports, and merges
  with each track's configured judge pool unless `--judges` selects another recorded pool. `nwb judge --judges`
  only chooses which judges to call.
- Add Gemini 4 Argon and max-effort configurations of GPT-6.1-Sol, GPT-6-Astra, GPT-6.1 Terra,
  GPT-6-Luna, and Claude Opus/Sonnet/Haiku 5.5, with saved core understanding runs judged by reduced
  judge sets; the 0.1.0 release selection is unchanged.
- Record the costliest `modelUsage` entry as a Claude result's `resolved_model`. Claude Code also lists
  auxiliary models there, so earlier Claude records can name `claude-haiku-5-5` for answers and
  judgments the requested model produced, as their reported costs show.
- Add the Claude Fable 5.1 configuration to the maintained model registry, with a saved Nai-hub v1 run.
- Start the Claude and Codex CLIs through their resolved executables and read their output as UTF-8,
  so npm `.cmd` shims and non-UTF-8 console code pages on Windows work; recorded command templates
  keep the bare command name, and arguments that `cmd.exe` would reinterpret are refused.
- Add `nwb merge` to combine separately collected runs into a fresh run for a release manifest.
- Refuse settings-mismatched successful results before any request unless `--force` is explicit;
  leave collection logs and snapshots unchanged on no-op collection commands.
- Support the recorded `legacy-v1` and `isolated-v1` Codex tool profiles and disclose the retained
  comparison's mixed subject/judge profiles in scores, row labels, and release documentation.
- Save portable JSON/image snapshots to `results/` after collection, judging, and reporting; restore
  missing working runs from these checked-in results, with per-file checksum validation.
- Reconcile the maintained collector, scorer, reports, and raw bundle exporter with the 0.1.0 results
  format, retaining support for legacy timestamp-based judgments.
- Add an offline release build driven by a manifest of suite runs, normalized input hashes, and judge
  selections. Publishing uses the same build and requires an explicit manifest.
- Include the GPT-6.1 Terra and GPT-5.6-Sol comparison configurations in the maintained model registry.
- Add the `pi` backend (pi coding agent in RPC mode), which confirms the selected model, thinking level, and
  image input before prompting.
- Run other providers' models through Claude Code from an entry's `env` or a CC Switch provider; such entries
  must supply their own key, inherited Anthropic credentials are withheld from these endpoints, and Claude
  Code's cost estimate is not retained.
- Add GLM-5.3 and GLM-5.3-Flash through dsh's pi-ai routes for Zhipu's GLM providers.
- Show `awaiting judges` for panels whose missing cells and repetitions are collected but unjudged, and
  document collecting and sharing results without judge access.
- Add the Claude Fable 5.1 max-effort configuration with saved core and Nai-hub v1 runs, and save Opus 5.5
  and GPT-6.1-Sol judgments for both Fable core runs, scored with the Opus-only default.

## [0.1.0] - 2026-10-25

### Added

- First versioned release: `core` and `naihub-v1` suites, separate visual-understanding and image-generation
  rankings, fixed-panel coverage, answer keys, text diagnostics, and matched no-image controls.
- Vendor-aware LLM judges (three vendors for image generation), contributing-judge counts, content and
  judge-prompt freshness checks.
- Recorded effective settings, effort labels, neutral staged image names, UTC collection dates and revisions;
  mixed settings or alternate routes cannot receive a rank. Legacy settings remain explicitly unrecorded.
- Paired cluster-bootstrap score intervals and rank ranges; repeated-answer consistency for naihub-v1.
- Token coverage, client time, list API price estimates, and separate subject/judge resource accounting.
- `nwb --version`, deterministic sanitized results bundles (`nwb export`), and site download links.
- Benchmark card and a canary marker in benchmark data, bundles, and generated pages.

### Known limitations / planned for 1.0

- Naihub-v1 keys are GPT-6-Astra annotations pending human validation.
- LLM judges have not yet been human-audited.
- Current image-generation results use one repetition per cell.
- Small, deliberately selected panels yield fragile orderings; intervals do not support population claims.
- Human-validated keys and a human judge audit are prerequisites for 1.0, not claims of this release.
