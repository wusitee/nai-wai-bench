# Experimental frontend track

Models reconstruct animations as 2D inline SVG pages or Blender 3D scenes modeled in Python.
Scripted gates check the output contract. [Render fidelity](#render-fidelity) measures appearance
and motion against the reference. The gallery pairs the images for human review. The track stays
outside the NaiWai Index.

Score a saved run offline with Pillow. No browser, Blender, model calls, or judge credentials are needed.

```sh
uv run --extra data nwb frontend score --snapshot --run frontend-pilot
mkdir -p site
uv run --extra data nwb frontend score --snapshot --run '*' --html > site/frontend-scores.html
```

The HTML scorecard compares all saved runs without pooling their samples. Use the filters to match
task, stage, input mode and renderer. The table lists the run, settings ID and harness ID under each
model. Use `--json` for the full summary including per-frame scores. With `--run '*'` the JSON is keyed
by run name. See [Running the track](#running-the-track) to collect new samples.

## Corpus

The [task manifest](../bench/frontend-v1/tasks.toml) contains nine panel GIFs and one unranked showcase.
Task `001` is the first 2D and 3D pilot. Each GIF has eight timestamped keyframes with neutral filenames,
six yes/no questions per frame, and separate side, back, three-quarter, and top checklists.

`collect` uses the manifest's `default_tasks` (`001`, `007`, `009`, one per focus below) unless
`--tasks` or `--sample` selects others. Memory kinds run independently of the GIF selection.
A page costs tens of thousands of output tokens, so the default
set keeps a model's run affordable; the other tasks are collected on request. Validation requires the
default set to hold exactly one task per focus.

Each panel task has a difficulty and a focus, the property it mainly tests: `expression` (face and eye
states with little body motion), `motion` (limb or full-body movement on a plain background), or `scene`
(a background setting, a second character, or both). Each focus has three tasks with both
difficulties. `collect --sample N` draws N panel tasks instead of `--tasks`: focuses take turns in a seeded
order, and each turn takes that focus's task whose difficulty is least represented so far, so three tasks
cover every focus and both difficulties. `--focus` and `--difficulty` restrict the pool, and `--seed`
fixes the draw (by default a new seed is chosen and printed). The draw is recorded in
`runs/<run>/frontend/selection.json`, and later `--sample` calls in that run reuse it, so models added to
the run later are given the same tasks. Different sampling options in the same run are refused.

| Task | Upstream asset | Viewport | Duration (s) | Eligibility / difficulty / focus | Reference GIF |
|---|---|---|---:|---|---|
| 001 | naiwa_0001 | 240 × 242 | 1.5 | panel / easy / scene | [Two characters at a school desk, one rubbing the other's belly](../bench/frontend-v1/assets/001/reference.gif) |
| 002 | naiwa_0002 | 240 × 240 | 5.99 | panel / medium / scene | [Character crossing a sunlit living room in a thinking pose, then saluting](../bench/frontend-v1/assets/002/reference.gif) |
| 003 | naiwa_0019 | 304 × 300 | 0.74 | panel / easy / expression | [Front-facing character standing still and jiggling](../bench/frontend-v1/assets/003/reference.gif) |
| 004 | naiwa_0045 | 244 × 240 | 1.2 | panel / easy / motion | [Front-facing character pumping both fists](../bench/frontend-v1/assets/004/reference.gif) |
| 005 | naiwa_0012 | 240 × 240 | 3.67 | panel / easy / expression | [Close-up character swaying with shy smiles](../bench/frontend-v1/assets/005/reference.gif) |
| 006 | naiwa_0034 | 240 × 246 | 3.2 | panel / medium / scene | [Green character rubbing the belly of a pink character lying on a bed](../bench/frontend-v1/assets/006/reference.gif) |
| 007 | naiwa_0026 | 240 × 294 | 5.54 | panel / medium / motion | [Full-body character dancing and turning sideways](../bench/frontend-v1/assets/007/reference.gif) |
| 008 | naiwa_0048 | 216 × 216 | 1.22 | panel / medium / motion | [Full-body character laughing and bouncing between a crouch and standing](../bench/frontend-v1/assets/008/reference.gif) |
| 009 | naiwa_0096 | 240 × 240 | 4.39 | panel / medium / expression | [Character in a tank top holding in laughter, then laughing](../bench/frontend-v1/assets/009/reference.gif) |
| 010 | naiwa_0017 | 300 × 300 | 5 | showcase / showcase | [Laughing characters falling through the sky over mountains](../bench/frontend-v1/assets/010/reference.gif) |

The panel has one or two main characters per GIF, fixed or simple camera motion, and durations at most
six seconds. Task `002` has a drifting camera and an exit/re-entry; its nearly empty frames assess the
room rather than an occluded pose. Task `003` deliberately has subtle motion. The crowd and moving
camera in task `010` are exceptions reserved for showcase use.

## Long animation challenge

`--tasks relay` selects [Star relay at sunset](../bench/frontend-relay-v1/reference.gif), an original
18-second, 400 × 240 loop at 20 fps. A frog and a rabbit trade a star on a pier. Separate throws,
a low pass, a jump, a shared toss and a celebration require coordinated hands, weight shifts, object
trajectories and expression changes as the camera pans and zooms. The task tests reconstruction
outside the meme corpus. It is opt-in and separate from the fixed trio, `--tasks all` and random draws.

The model sees 18 poses at whole seconds 0 through 17. The harness renders 36 times at 500 ms
intervals, including 17.5 s before the loop closes. The intermediate poses are withheld from
collection and revision feedback. Both the reference and the schedule are public, so this tests
interpolation from sparse input without claiming a secret holdout. The reference animation admits
many plausible reconstructions between poses. The score rewards similarity to this particular one.

[The generator](../scripts/prepare_relay.py) draws the loop offline. The
[manifest](../bench/frontend-relay-v1/frames.json) pins the full GIF, the anchor-only GIF and all
36 decoded PNGs. The manifest digest is part of the sample identity. Run
`uv run --extra data python scripts/prepare_relay.py --check` to regenerate in memory and verify
the bytes. `--prepare` writes the generated files. Keep changed challenges under new versioned IDs.

## Animation input

- `--input frames` (default) supplies timestamped PNGs for animation and revision. The ten original
  GIF tasks use eight frames each. Relay uses 18.
- `--input gif` sends one animated GIF in place of those PNGs. The ten original tasks send the
  full source GIF, which can include more poses than the frame condition. Relay sends
  [only the 18 visible poses](../bench/frontend-relay-v1/input.gif), held for one second each.
  The intended reconstruction moves continuously between them.
- Step 1 always receives the first still. Memory tasks receive no reference. SVG revision feedback
  includes the model's own rendered stills at visible timestamps.

Choose GIF mode only for a client and model that read animated attachments. Some clients reject
GIFs or silently pass only the first frame. The record identifies the requested transport and
input hash. Actual decoding inside the provider is unobserved. Use separate runs for the two
conditions. Resuming or revising an animation with a different input mode is refused.

## Provenance and timing

The ten original tasks use the [source index](../bench/frontend-v1/source-index.json) from
[Nai-hub's animated collection](https://nai-hub.com/data/naiwa/animated.json). Each records its
upstream title, immutable 40-character Git revision, jsDelivr URL, byte SHA-256, dimensions, GIF frame
count, total duration, and camera/selection notes. The original GIF bytes are unchanged. Neutral asset
paths are `assets/<task>/reference.gif` and `assets/<task>/frame_00.png` through `frame_07.png`.
The benchmark canary GUID is retained in the manifest.

GIF delays are preserved, including variable delays. Eight targets span the first through final
source frame starts. Each target selects the nearest distinct source frame while reserving enough
frames for later samples; ties prefer the earlier frame. Keyframe records contain the selected source
index, its actual cumulative start time in integer milliseconds, and the PNG hash. The last keyframe
occurs before the loop duration; it is not an extra copy at the loop boundary.

Pillow 13.0.0 decodes the GIF's composited full-resolution RGBA frames, respecting disposal, and writes
PNG files with compression level 9 and optimization disabled. No crop, resize, synthesis, or retiming
is applied. Metadata and filenames are provenance, not extra model input.

## Checklist interpretation

Checklists were drafted by Claude Opus 5.5 from timestamped contact sheets and have **not** been
human-validated. GPT-6.1-Sol performed visual spot checks and tooling QA. Every question describes an observable property expected to receive **yes** for a
faithful reconstruction. The questions are review prompts shown in the gallery, not subject
prompts.

Novel-view questions are structural priors: bodies should have volume, facial features belong on the
front, and visible pale belly patches belong on the front. A single source view does not establish
hidden geometry. These questions do not claim reference-truth side/back images or require invented
hidden markings. Novel views apply to the static scene or animation at t=0, so their questions avoid later motion states.
The view names denote the Blender harness cameras described under [Scene contract and two-phase sandbox](#scene-contract-and-two-phase-sandbox).

Review points include task `005`'s partially closed eyes, task `007`'s initial eye state, and task
`009`'s small eye/brow details. Task `006` intentionally avoids the hidden pink character's face and
an unreadable hand. Some showcase questions describe absence while still expecting yes.

## Local preparation and validation

Install the optional data dependency and validate the committed corpus without model calls:

```sh
uv sync --extra data
uv run --extra data python scripts/prepare_frontend.py --check bench/frontend-v1/tasks.toml
uv run --extra data pytest tests/test_frontend_data.py
```

Validation checks the captured index hash and pinned URL membership, GIF hashes and decoded metadata,
canonical sample selection, neutral PNG paths, PNG hashes and composited pixels, and checklist structure.
It uses only local files. It does not certify the visual truth of checklist wording.

Restore keyframe PNGs from the vendored GIFs:

```sh
uv run --extra data python scripts/prepare_frontend.py --prepare bench/frontend-v1/tasks.toml
```

All generated PNG hashes must match the frozen manifest before any file is written. A different
encoder or dependency version cannot silently replace the corpus. To draft metadata for another
local GIF, direct scratch output to the ignored working directory:

```sh
uv run --extra data python scripts/prepare_frontend.py --sample /path/to/reference.gif \
  --output-dir .scratch/frontend-candidate
```

Changing reference bytes, sampling, or checklist meanings changes the experimental evaluation inputs;
freeze reviewed inputs before collecting comparisons. The core and Nai-hub suite commands do not load
this corpus; it has its own `nwb frontend` command.

## Task kinds

| Kind | Input | Output |
|---|---|---|
| `2d-s1` | `frame_00` | Static inline SVG |
| `2d-s2` | The same model's `2d-s1` page, animation input and timestamps | Animated SVG |
| `2d-mem` | No image, only a request to draw 大笑奶龙 from memory | Static inline SVG |
| `2d-s3` | The `2d-s2` page, its gate results, the animation input and renders at visible times | Revised animated SVG page |
| `2d-mem2` | The `2d-mem` page, its gate results and its render | Revised static SVG page |
| `blender-s1` | `frame_00` (iterative MCP modeling) | Static Blender Python script (`scene.py`) |
| `blender-s2` | Workspace pre-populated with `blender-s1`'s `scene.py`, animation input and timestamps | Animated Blender Python script (`scene.py`) |
| `blender-mem` | No image: "build 大笑奶龙 in 3D in Blender from memory" | Static Blender Python script (`scene.py`) |

Each later kind builds on the sample of the same model and rep, even when that sample failed its gates:
step 2 on step 1, and each revision kind on the page it revises. The record stores the source sample
path, hash, and static gate result under `depends_on`. Recollecting a sample makes every sample built on
it, directly or through another sample, stale: they are ignored by rendering, reports, and later
collection stages until collected again.

The 2D revision kinds give a model one check-and-revise round, used as a repair: by default `collect`
revises only pages that failed a static or runtime gate, including replies without a page. In the runs
that revised every page, a revision of a passing page was usually a near copy of it and cost about as
much as the page itself, while revisions of failed pages mostly passed. A page that failed because the
subject used tools is not revised, since its revision would fail with it. `--revise all` revises every
page. Revisions already in a run stay part of it under either setting. The prompt embeds the source task's prompt,
the page and its static and runtime gate results. Attachments include the animation input for GIF
tasks and the harness renders at visible times. A page that failed before rendering
contributes the harness's failure screenshot, if any. The model is shown copies of the rendered images,
kept in `<kind>__r<rep>.inputs/` beside the revision sample, so later re-renders of the source cannot change
the record of what it saw; `depends_on` also records the render's harness ID, gate results, and the copies'
paths and hashes, and a revision whose copies are missing or changed is stale. The model replies with a
complete page, which is gated like its source kind.
Memory kinds are independent of the GIF tasks (task id `mem`, 240 × 240); their review checklist is
`[memory]` in the task manifest, which follows the image-generation traits in `bench/rubric.toml`.

[Prompts](../bench/frontend-v1/prompts.toml) state every contract. For 2D kinds, a reply must contain an
` ```html ` block; the last one counts. Shared 2D rules: offline, a W × H viewport at device pixel ratio 1,
no raster images (`<img>`, `<image>`, `url()` other than `url(#id)`, `data:` URIs, base64), no external
resources or network APIs, no timers or animation frames, at most 256 KB, and no uncaught exceptions or
console errors. Breaking any rule fails the sample's gates.

- **2D (inline SVG):** one inline `<svg viewBox="0 0 W H">`, one named `<g>` per character with nested named
  parts; no `<foreignObject>`, `<canvas>`, or nested `<svg>`. Step 1 and memory pages, including their
  revisions, are static (no script, SMIL, CSS animations, or transitions). Step 2 and its revision use
  exactly one timing method: declarative
  animation (CSS, SMIL, or Web Animations), which the harness pauses and seeks, or
  `window.nwb = { render(t) }`. The loop period is the GIF duration D, and t = 0 is `frame_00`.

The earlier three.js web track (`3d-*`) is retired. Historical snapshots containing these samples
(such as `frontend-pilot`) remain available for offline scoring with
`--snapshot` and for release builds.

## Blender 3D agent modeling

The `blender-*` kinds (`blender-s1`, `blender-s2`, `blender-mem`) evaluate iterative 3D modeling in
Blender 5.3 with Cycles rendering (`Standard` view transform, look `None`, exposure `0`, gamma `1`).
Prompts pin the Blender major.minor series (`5.3`) so patch upgrades do not change prompt hashes. There
are no separate `s3` or `mem2` revision kinds because models inspect harness previews directly during each
stage.

### Agentic MCP workflow

Supported official CLI harnesses (`claude`, `codex`, `acp` such as Antigravity and Kimi, and `pi`) attach only
the `nwb_blender` stdio MCP server (`nwb.blender_mcp`). Claude Code, Codex, and pi disable built-in shell,
file, and web tools via CLI flags; pi runs in an isolated temporary `PI_CODING_AGENT_DIR` carrying only
copied auth/model/settings files and a per-sample `mcp.json` (`autoEnableCodemode: false`, `exposure: "direct"`),
loading only `builtin:mcp` and allowlisting `mcp__nwb_blender__*`. ACP harnesses must advertise and confirm a `mode = "default"`
permission-gating session option (and are aborted immediately if the mode changes or disappears
mid-session); Antigravity 1.5+ also loads a per-session `PreToolUse` hook that denies every non-MCP tool
before execution, while ACP agents that auto-approve built-in read tools (such as Kimi) have those calls
recorded and failed by the post-run tool audit. The audit permits Kimi's deferred-schema loader call only when
it loads nothing but the `nwb_blender` tools. ACP entries with `no-tools` patches or agent profiles (such
as Antigravity entries configured with `antigravity-no-tools` / `--agent nwb-no-tools` for single-turn runs)
and unsupported backends (`openai`) fail at preflight before any model calls; to run Antigravity CLI
models on Blender MCP tasks, override `command` in `models.local.toml` without `--add-dir …/antigravity-no-tools`
and `--agent nwb-no-tools` so the ACP harness's per-session `PreToolUse` hook enforces MCP-only isolation.
The server wraps a per-sample
workspace and exposes four tools under server-side budgets (`max_tool_calls`, `max_previews`,
`max_blender_seconds`) reserved prior to execution in and reloaded from `audit.jsonl` (which also records
`previewed_views` and `previewed_final_script`):

- `read_scene` — read `scene.py` with line numbers and remaining budget;
- `write_scene(code)` — replace `scene.py` (at most 256 KB) and return static AST gate results;
- `edit_scene(old_string, new_string)` — single-occurrence edit with static AST gate results;
- `render_preview(times, views)` — run the exact two-phase sandboxed Blender harness at low preview samples,
  returning automated gate results, per-character 3D geometry and camera-framing stats, and the rendered PNGs
  as MCP `ImageContent` blocks.

Workspace `scene.py` is the sole graded artifact (markdown code blocks in the final text are ignored). If
Claude Code or pi hits `max_turns` (`50`), its `scene.py`, usage, and audit are preserved with
`stop_reason = "max_turns"`. For `blender-s2`, the workspace is pre-populated with the same model's
`blender-s1` `scene.py` (recorded in `depends_on`) rather than embedding the script in the prompt. Any tool
call outside `nwb_blender` (other than pure in-memory planning checklists such as `todo_list` /
`SetTodoList`) fails the sample and taints dependent stages. Static AST checks are enforced as
`static_gates` (and returned immediately by `write_scene`/`edit_scene`), while OS/security isolation is
enforced by the two-phase sandbox and Phase 2 checks.

### Scene contract and two-phase sandbox

Both `nwb frontend render` and every agent `render_preview` run Blender inside a fail-closed bubblewrap
(`bwrap`) sandbox (`--unshare-all`, `--hostname nwb-sandbox`, `--die-with-parent`, `--new-session`,
`--clearenv`, minimal read-only `/usr` and Blender shared-library mounts, bounded 256 MB `--tmpfs /tmp`,
cgroup `MemoryMax=8G`, `MemorySwapMax=0`, `OOMPolicy=kill`, and `TasksMax=256` via `systemd-run --user`, `RLIMIT_FSIZE`,
`RLIMIT_CORE=0`, CPU thread cap, bounded host stdio tail readers, bounded directory entry/byte quotas,
and hard timeout with process-group SIGKILL). If `blender`, `bwrap`, or a working user cgroup scope is
missing (unless explicitly bypassed with `NWB_BLENDER_ALLOW_NO_CGROUP=1`), Blender stages fail at preflight
without an unsandboxed fallback.

The directory limit is 256 entries. Full animated Relay renders allow 320 entries in Phase 2 to
accommodate 295 outputs including loop checks and 216 preview frames. The byte limit remains 384 MiB.
The updated Blender harness ID invalidates cached working renders, including those for shorter tasks.

1. **Phase 1 (build, CPU-only sandbox):** mounts `scene.py` read-only and binds only two pre-created
   writable output files (`scene.blend` and `build_result.json`) inside a read-only `/job/out` directory
   so untrusted code cannot allocate host files or directories. Runs `blender_scripts/build.py` on an
   empty scene with `scene.render.fps = 1000` and `scene.render.fps_base = 1.0` (`1 frame = 1 ms`),
   clears `bpy.app.handlers`, disables text auto-run, and streams `scene.blend` out from bounded `/tmp`.
2. **Phase 2 (render and gates):** opens `scene.blend` read-only in a fresh sandbox with
   `--disable-autoexec` and `--disable-depsgraph-on-file-load` so data gates run before any scene
   evaluation, running only trusted `blender_scripts/render.py`. Forces deterministic single-view,
   single-layer Cycles settings (`seed = 0`, `use_animated_seed = False`, `use_adaptive_sampling = False`,
   `shading_system = False`, `use_layer_samples = 'IGNORE'`, `use_multiview = False`, `time_limit = 0`,
   OpenImageDenoise when available, `sRGB` display device, `Standard` view transform,
   `image_settings.color_management = 'FOLLOW_SCENE'`, no compositing, sequencer, stamp, or motion blur)
   before and after every frame seek. By default (`NWB_BLENDER_DEVICE=auto`), Phase 2 mounts only narrow
   NVIDIA compute nodes and sysfs metadata (`/dev/nvidiactl`, `/dev/nvidia-uvm`, `/dev/nvidia[0-9]*`,
   `/dev/nvidia-caps/*`, `/opt/cuda`, `/sys/module/nvidia*`, PCI sysfs), verifies Cycles GPU (`OPTIX`,
   then `CUDA`) with a tiny trusted render, and falls back to `CPU` (including retrying once on CPU if a
   GPU render crashes or times out); set `NWB_BLENDER_DEVICE=cpu|cuda|optix` to pin a backend.
   Data-level gates run before any evaluation or rendering and reject external/packed/>64 px images, linked
   libraries, movieclips, sounds, cache files, file-backed volumes, non-builtin fonts, Grease Pencil, camera
   background images, image Empties, non-simple Python drivers, animated/driven scene render/Cycles/color
   settings, `ShaderNodeScript`, external `ShaderNodeTexIES`, `GeometryNodeImport*`, `GeometryNodeIsViewport`,
   `GeometryNodeSimulation*`, `GeometryNodeBake`, Geometry Nodes bake caches, physics/particle simulations,
   and cached simulation modifiers. At `t = 0`, each named child collection under `Characters` must have
   render-visible 3D geometry (evaluated with render-equivalent visibility, modifiers, `ViewLayer.material_override`,
   object-linked material slots, shadow-catcher exclusion, and instancer visibility) meeting minimum triangle
   count, camera-space `depth / width >= 0.3`, and PCA minimum thickness `>= 0.10` (single-mesh sculpts are
   allowed). Z-up novel views (`side`, `back`, `three_quarter`, `top`, FOV 35°) reuse the `t = 0` reference
   camera transform, clear timeline camera markers around renders, and hide occluding non-character geometry
   via iterative `scene.ray_cast`. Animated scenes evaluate keyframes, reverse-order determinism repeats,
   unwrapped `t + D` loop frames, and 12 fps preview GIF frames whose centisecond delays sum to `duration_ms`.
3. **Phase 3 (parent verification):** enforces bounded metadata JSON parsing, verifies exact expected
   manifest filenames, finite timestamps, indices, GIF frame schedule, and regular non-symlink PNGs of exact
   `W × H`, computes `determinism_diff`, `loop_diff`, and `motion_diff` in Pillow, writes `preview.gif` and
   `render.json` keyed on `script_sha256` and `blender_harness_id()`. Local `scene.blend` stays under
   `runs/<run>/frontend/` for inspection; `nwb frontend sync` publishes only `scene.py` (in the sample
   record), `render.json`, and WebP renders.

## Rendering and gates (2D SVG)

Model HTML is untrusted. `nwb.frontend_render` renders each 2D sample in its own subprocess with
Playwright's headless Chromium, using its OS sandbox, software rendering (SwiftShader, so pixels do not
depend on the host GPU), main-thread animation (so seeking is exact), and a dead proxy. The page is served
from memory at `http://nwb.invalid/` with a Content Security Policy that
allows only inline scripts and styles, so images, fonts, frames, and connections are refused; every request
other than the page itself is also aborted. Pages never see `file://` URLs. A sample that exceeds 180
seconds is killed.

Static gates read the source and are recomputed whenever samples are loaded, so gate fixes apply to
earlier samples. A sample whose subject used or requested a tool (`tools_used` or tool permission requests
in its metadata) fails, as does every sample built on it. Static gates check the HTML block, size,
forbidden elements and URLs, the inline `<svg>` and `viewBox`, and static-only rules for step 1 and memory
pages and their revisions. APIs that comments may mention (`fetch`, timers) are checked at runtime instead.
Runtime gates fail a sample on:

- requests or WebSockets, CSP violations, page errors, and `console.error`;
- calls to timers, `fetch`, `XMLHttpRequest`, workers, `Image`, and similar APIs; these are replaced before
  page scripts run and report through a console channel the page cannot clear;
- forbidden elements in the live DOM after any render (`img`, `image`, `iframe`, `object`, `video`,
  `foreignObject`, `canvas`, `link`, ...), including elements created by script, and any author shadow
  root. The DOM is read through the DevTools protocol, which page scripts cannot intercept;
- animation in a static page, or both or neither timing method in an animated page, rechecked after every
  render;
- determinism: rendering every keyframe time again, in a shuffled order after other renders, changes
  more than 0.1% of pixels;
- animated kinds (step 2 and its revision): no keyframe differs from t = 0 by more than 0.5% of pixels, or any keyframe time t and
  t + D differ by more than 1%. A motion whose period divides D also passes; reviewers compare
  keyframes.

The renderer writes `frame_NN.png` at each keyframe time (only `frame_00` for static kinds) and a 12 fps
`preview.gif` for the animated kinds. `render.json` records gates and evidence, and a render whose listed
images are missing counts as not rendered; changing the renderer re-renders every 2D sample.

## Render fidelity

`render-fidelity-v1` compares the reference-camera stills at the specified timestamps. It never
executes a submission or evaluates its source code. A rendered sample that fails a gate scores 0.
A missing render, incomplete sequence or timestamp mismatch has no score. Failed collection
requests and stale dependency chains are absent from the sample set. Memory tasks and novel views
have no reference score. Static samples use only the first frame.

The following diagnostics are on a 0–100 scale. Identical sequences score 100. Composite alpha over
white and resize each RGB frame to 64 × 64 with bilinear interpolation. For signed maps A and B,
define overlap as `100 × (1 − sum(abs(A − B)) / sum(abs(A) + abs(B)))`, summing across pixels,
channels and the transitions being compared. Two all-zero maps have overlap 100.

1. **Appearance** combines color and structure. Color is `100 × (1 − RGB RMSE / 255)`.
   Structure is the overlap of signed differences between Gaussian blurs with radii 1.25 and 2.5.
   Each frame earns the geometric mean of both values. Appearance averages those frame scores.
   Relay also reports the appearance mean on withheld frames alone.
2. **Motion** compares signed RGB changes between consecutive frames, including the last-to-first
   transition. Resize the 64 × 64 frames to 24 × 24 using bilinear interpolation and blur at radius
   0.75 before differencing. For Relay, compute overlap into the withheld frames and out of them
   separately and take their geometric mean. Holding every supplied pose until the next one scores
   zero on motion, even when every visible pose is exact.
3. **Fidelity** equals appearance for stills and `sqrt(appearance × motion)` for animations.
   The table averages repetitions within a task. A `default` row averages tasks 001, 007 and 009
   equally only when all three have scores for the same repetition IDs under one recorded settings ID,
   model, input and stage. Revisions stay separate, even when the original failed.

These are pixel-based diagnostics without human calibration. They can favor matching backgrounds or
camera motion, penalize small timing offsets and miss errors in hands, expressions, depth or movement
between samples. Use the gallery to inspect those details. The original checklist questions are
review aids only. A model that roughly matches the layout can satisfy them while losing fine detail.

## Running the track

```sh
uv sync --extra frontend
uv run --extra frontend playwright install chromium
uv run --extra frontend nwb frontend collect --run relay-frames --models gpt-6.1-sol --tasks relay --kinds 2d-s1,2d-s2
uv run --extra frontend nwb frontend render --run relay-frames
uv run --extra frontend nwb frontend score --run relay-frames
uv run --extra frontend nwb frontend report --run relay-frames
```

By default, `collect` runs the three default tasks and the memory task once with `--kinds all`
(five SVG kinds and three Blender kinds). `--tasks all` selects the ten original GIFs. Select
`--tasks relay` explicitly for the long challenge, or use `--sample 3 --seed 7` to draw three
panel tasks as described under [Corpus](#corpus).

`--kinds` accepts groups (`2d`, `blender`, `all`) or comma-separated kinds. The default includes
Blender and requires Linux, Blender 5.3, `bwrap` and a supported MCP backend (`claude`, `codex` or
`acp`). Use `--kinds 2d` on Windows, without Blender or with a non-MCP backend.

Collection starts with step 1 and memory samples, continues with step 2, then renders the selected
SVG source samples before requesting revisions. A lock in the run directory serializes renders
across processes. Missing dependencies count as failures. `collect` reports unnecessary revisions
as skipped.
Subject calls may take up to 30 minutes. Samples are `runs/<run>/frontend/<model>/<task>/<kind>__r<rep>.json`,
and renders are in the directory with the same stem. `report` writes `runs/<run>/frontend/summary.json`
and `gallery.html` with per-frame comparisons, the score table, gates and links to source as text.
`score` reads current evidence without writing to the run. Collection and rendering skip finished
work unless `--force` is set.

### Cost and budget

The frontend track costs far more per model than the two ranked suites, and it is optional for
contributors. Median subject calls in the saved results, across all models:

| Kind | Output tokens | Model time |
|---|---:|---:|
| `2d-s1` | 8,700 | 3 min |
| `2d-s2` | 18,500 | 6 min |
| `2d-s3` | 24,200 | 7 min |
| `2d-mem` | 3,700 | 1.3 min |
| `2d-mem2` | 4,700 | 2 min |

At list prices, the default tasks with `--kinds 2d` and one rep (11 samples) come to about $2 for
`gpt-6.2-sol`, $2.50 for `opus-5.5` and $16 for `fable-5.2-xhigh`. High-effort models can cost several
times their median. The Blender 3D kinds run multi-turn tool loops and have no saved history yet. One
contributor's pilot of the earlier full corpus spent about $74 at list prices before finishing half of
one model's samples
([#23](https://github.com/wusitee/nai-wai-bench/issues/23)).

Before spending anything, `collect` prints the tasks and kinds it will run and a per-model estimate
(`nwb.frontend_cost`). The estimate prices earlier samples' token use at each model's `price` in
`models.toml`, using the model's own samples when it has at least three. It shows the median sample as
"typical" and the 90th percentile as "high", and counts every revision as needed, so it is an upper
bound on samples. Kinds without history are listed as not estimated. On a terminal, `collect` then asks
before saving a new sample selection or starting collection. Use `--yes` to skip the question.
Non-interactive runs never ask.

`--max-cost USD` caps the command's spending at the selected models' list prices. Every selected model
needs finite, nonnegative input and output rates. The budget uses reported cost when token usage
is incomplete. If neither is available, collection stops with an error. Once the cap is reached,
no new call starts and later stages are skipped. Calls already
running finish, so a run can go over by at most its `--jobs` calls. Rerunning the command resumes. A call
can fail after the provider has billed it, for example when Claude Code reaches its output limit. When the
client reports that usage, the error is saved in the sample's `meta`, counts against the budget, and is
appended to `runs/<run>/failed_calls.jsonl`, which keeps it after a retry replaces the sample. Priced
at list prices, the estimate does not use Claude Code's own `total_cost_usd`. For cheaper runs, combine
`--sample N`, `--kinds 2d` or single kinds such as `2d-s1`, and `--revise failed` (the default).

## Publishing

Release builds read saved results, not working runs. Save a reviewed run as Git-ready results:

```sh
uv run --extra frontend nwb frontend sync --run relay-frames
```

`sync` writes `results/frontend/<run>/`: the sanitized records of the samples that `report` lists
(home-directory prefixes replaced with `~`), `summary.json` (gate results, display labels with the
recorded effort, the harness ID, and the task metadata the pages need), and every current render with
its `render.json`. Renders and reference GIFs are re-encoded as WebP (stills at quality 85, loops at
quality 70 with each frame's delay kept), or kept as the original file when that is smaller; `render.json`
names the saved files. `snapshot.json` lists every file's SHA-256, and `sync` prints the digest that a
release manifest pins. Unchanged files are left untouched, and files no longer produced are removed. The
saved results are a publication record: the revision input copies are not saved, and re-rendering or
collecting more needs the working run. `sync` refuses to run if the working run or the existing saved
snapshot contains retired `3d-*` samples so archived three.js results are never silently deleted (and
`report` warns on stderr when retired `3d-*` samples are skipped).

The release manifest's `[frontend]` table selects the saved run and its digest (see
[releases](releases.md)). `nwb release` verifies every checksum and the digest, then writes `frontend/`:
an overview with fidelity and gate tables, `scores.json` and one page per task. Release builds and
`score --snapshot` recompute fidelity on verified snapshot media. A standalone snapshot is checked
against its own digest. The release also requires the manifest pin. Lossy encoding can change scores
slightly compared with working PNGs. Compare runs using the same source.

Each task page pairs the reference GIF and visible keyframes with each model's still, animation
and optional revision. The page marks passing SVG submissions without a revision as such. Keyframe
comparisons, 3D harness views, gate failures and a plain-text `source.txt` for each submission load only when
a card is opened. The pages never run model code. Images are lazy-loaded with fixed dimensions,
offscreen cards skip rendering (`content-visibility`), and readers who prefer reduced motion get
first frames instead of loops.

