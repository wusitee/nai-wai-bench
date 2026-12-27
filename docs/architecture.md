# Architecture

[Open the interactive architecture board](architecture.html).

nai-wai-bench is a file-based Python CLI. Benchmark definitions, model settings, working observations,
portable results, and generated publications have separate roles.

```mermaid
flowchart TD
    D["bench/: tasks, keys, rubric, images"] --> C["cli.py + config.py"]
    M["models.toml + local overrides"] --> C
    C --> T["tracks.py: jobs, resume, parallel execution"]
    T --> B["backends/: Codex, Claude, pi, ACP, HTTP API"]
    B --> R["runs/&lt;run&gt;/: working answers and generated images"]
    R --> J["judge.py: free-form and image judgments"]
    J --> B
    B --> V["runs/&lt;run&gt;/judgments/: verdicts"]
    R --> S["scoring.py: local keys, aggregation, eligibility"]
    V --> S
    D --> S
    S --> P["report.py / site.py: HTML and assets"]
    R --> E["bundle.py: portable normalized records"]
    V --> E
    S --> E
    E --> G["results.py: results/&lt;suite&gt;/&lt;run&gt;/"]
    G -->|"restore missing working run"| R
    G -->|"normal Git commit/push"| O["source repository"]
    F["releases/*.toml: runs, input hashes, judges"] --> L["release.py: offline validation and build"]
    R --> L
    L --> P
    L --> Z["downloadable raw ZIP bundles"]
    P --> H["CI on main: GitHub Pages deployment"]
    Z --> H
```

## Collection and backends

`cli.py` selects suites, items, tiers, animals, models, and repetitions. `config.py` loads the task files
and model registry, validates fixtures, and fingerprints collection settings. `tracks.py` creates jobs
and runs them through a thread pool. Each result is written atomically; successful jobs are reused only
when their recorded identity matches. Errors remain recorded for retry.
The whole batch is checked before requests: a successful record with different settings requires a
new run or explicit `--force`. A no-op writes no collection log and does not refresh snapshots.

The backends share `Request` and `Response`. Codex, Claude Code, and pi drive their logged-in CLIs
(Claude Code also reaches other providers' Anthropic-compatible endpoints); ACP drives configured agents
such as DeepSeek Harness, Kimi, and Antigravity; the OpenAI-compatible backend uses HTTP directly. CLI/ACP calls use temporary working directories, attachments receive neutral names, and
understanding calls disable or reject tools and record attempted tool use. [Clip tasks](naiwa-v2.md) are the
exception: their model may call one MCP tool, the frame viewer in `clip_mcp.py`. Generated images have a
separate verbatim-prompt audit. Usage, timing, effective settings, collection revision, and available
vendor image provenance are retained with the observations.

## Scoring paths

| Panel | Inputs | Scoring | Ranking |
|---|---|---|---|
| Meme ID understanding (`core`) | 13 visual tasks, eight text diagnostics, four blind controls | Nine visual recognition tasks use LLM judges; four visual grounding tasks use local keys | Equal item weight across the 13 visual tasks |
| Visual detail understanding (`naihub-v1`) | 24 visual tasks and 24 blind controls | Seven fields per image, scored locally | All seven fields correct earns 100; otherwise 0, averaged by image |
| Clips (`naiwa-v2`) | 24 silent MP4 files, viewed through a frame tool with a fixed budget | Edit keys, scored locally | Every field correct earns 100; otherwise 0. Separate ranking outside the index |
| Standard generation (experimental) | Six default animals × five tiers | LLM judges rate weighted style traits and target-animal identity | 30-cell panel; overall = style × identity / 2 |
| Optional state transfer | Core: three sources; Nai-hub: eight sources | Extraction uses local keys; generated transfers are unscored | Separate diagnostics and galleries |

`judge.py` sends free-form answers or generated images to configured judges through the same backends.
`scoring.py` performs local grading and aggregates the recorded judgments without model calls. Judges
from other vendors take precedence, with a fallback to available judges when none are independent.

Only complete, balanced panels with homogeneous recorded settings receive ranks. Freshness checks
cover subject prompts, target content or legacy timestamps, current judge prompts, and visual evidence
paths. Tool-contaminated answers are excluded. Generation ranking requires verified verbatim prompts;
verified provider refusals count as zero. Text answers, blind controls, and optional state tasks remain
diagnostics. Release builds combine the two visual rankings into the NaiWai Index (`naiwai_index()`,
Visual detail weighted 2:1); image generation stays outside it.

Reports also expose contributing judges, coverage, paired cluster-bootstrap intervals, repetition
consistency, and usage/price diagnostics. The methodology describes their limits. `contributions.py` prices
every saved call in `results/` at list API prices and ranks contributors by Git authorship of the records
([contribution credit](contributing-results.md#contribution-credit)). `bill.py` sums the same calls into
the release site's token bill, by track and by model and reasoning effort, and adds the recorded
coding-agent usage ([token bill](releases.md#token-bill)).
Recorded Codex `legacy-v1` and `isolated-v1` collector profiles are shown per row and in collection
metadata. The retained comparison mixes these profiles, so observed model differences are confounded
with collector configuration; see [release conditions](releases.md#selected-comparison).

## Storage and publication

| Location | Role | Git behavior |
|---|---|---|
| `bench/`, `models.toml`, `src/` | Definitions, configured models, implementation | Tracked |
| `runs/<run>/` | Resumable working observations, judgments, and local reports | Ignored |
| `results/<suite>/<run>/` | Sanitized portable observations, generated images, scores, and checksum metadata | Included in normal source commits |
| `results/frontend/<run>/` | Frontend-track records, gate summary, and WebP renders for release pages (`nwb frontend sync`) | Included in normal source commits |
| `results/contributors.toml` | Optional contribution-credit corrections for `nwb contributions` | Tracked when present |
| `results/agent-usage.json` | Snapshot of coding-agent tokens spent building the benchmark (`scripts/agent_usage.py`) | Tracked when present |
| `releases/*.toml` | Explicit comparison selection and normalized input pins | Tracked |
| `site/` or `--out` | Generated pages, assets, scores, bundles, and build metadata | Default output ignored |
| `models.local.toml` | Local settings and credential references | Ignored |

Collection, judging, and reporting refresh `results/` unless `--no-sync` is set. The snapshot and ZIP
export share the same normalization logic. Restoration checks file hashes and suite membership, and
fills a missing working run; existing working runs take precedence. Saving results updates files for
the normal Git workflow. The benchmark does not issue Git commits or pushes during collection.

`release.py` restores missing selected runs, validates the manifest's version, input hashes and judge
selection, and rejects stale judgments before producing every suite page, the NaiWai Index overview
(including 1-pass 37-task normalized output-token and API-cost curves from `curves_site.py`, which
also loads extra registered `models.toml` effort sweeps under `results/` only after verifying snapshot
suite identity, input SHA-256 digests, `scores.json` checksums, recomputed current-rubric scores and
zero stale judgments via `scoring.aggregate`, matching judge pool, and consistent model settings across
both suites), and raw
bundles. It also verifies the pinned saved frontend run and builds its pages (`frontend_site.py`), which
show recorded renders and never run model code. `frontend_scoring.py` matches timestamps and groups
scores by task, settings and input mode. `frontend_metrics.py` measures appearance and motion on
working PNGs or verified publication media. See [render fidelity](frontend.md#render-fidelity). The
token bill page (`bill_site.py`) covers every saved call rather than the selected runs. After each
push to `main`, CI builds the published manifest and deploys it to GitHub Pages. See [release operations](releases.md) and [scoring details](design.md).
