# Benchmark design

English | [简体中文](design.zh-CN.md) | [繁體中文](design.zh-Hant.md)

nai-wai-bench (Chinese name: 奶蛙bench) measures how well AI models know the Chinese internet meme
大笑奶龙 (Laughing Nailong, also called 奶蛙): an AI-generated, "mutated" 奶龙 hunched over, clutching its
belly, laughing with its eyes squeezed shut and its mouth agape. The canonical image is
`bench/reference/nailong_laugh.png`; sources are listed in `bench/reference/SOURCE.md`.

There are two provisional visual-understanding rankings, each from its own suite:

- **识梗 Meme ID** (`--suite core`): 13 image tasks on recognizing and naming the meme and its variants.
- **看图 Visual detail** (`--suite naihub-v1`): 24 answer-keyed images with broader pose and style
  coverage; see the [Nai-hub v1 evaluation set](naihub-eval-set.md).

Release builds combine them into the **奶蛙指数 · NaiWai Index** ([methodology](methodology.md#naiwai-index)).
Image generation is an experimental ranking outside the index. Text/language performance is diagnostic
only. See [evaluation methodology](methodology.md) for the research basis, budget, and limits of the protocol.

Suite ids are internal: pages and documentation use the public names. Unless stated otherwise, this
document describes the Meme ID suite (`core`), which also holds the text diagnostics and image
generation. Use a separate run per suite; the two suites' scores are on different scales.

## Ranking panels

- **Image generation (experimental):** six default animals (cat, panda, frog, giraffe, octopus, elephant) × all five tiers,
  or 30 cells. Each cell needs a current judgment and a verified verbatim prompt audit (`true`). Changed
  and unverified prompts are visible in diagnostics but ineligible for ranking.
- **Visual understanding (Meme ID):** all 13 image-input items: nine recognition tasks and four
  answer-keyed grounding checks. Text-only models are not listed in this ranking.

Each panel score is the arithmetic mean of its cell means; repetitions are averaged within each cell
first. Every required cell must be scored, with every attempted repetition id scored in every cell.
An attempted failed repetition cannot silently disappear from eligibility. A generation cell that the
image provider's safety system refused for the verified verbatim prompt scores 0 without judges (see
[backends.md](backends.md#codex-backend--codex)); refusals are outcomes, so they are not retried
automatically. Incomplete or uneven panels have coverage and status but no rank or ranking score. Failed, contaminated, stale, and
unjudged samples cannot fill a cell; a panel whose missing cells and repetitions are all collected but
unjudged has the status `awaiting judges`. Additional animals and text tasks cannot change the fixed-panel score.
Models can use different repetition counts, shown beside their scores; compare the same count when
possible. Exact scores share ranks when equal. These ranks describe the observed panel, not statistical
significance or general multimodal ability.

`scores.json` stores these tables under `leaderboards.imagegen` and `leaderboards.visual_understanding`.
The older `understanding.overall` field now aliases the available-item vision mean; it is not a mixed
text/vision score. Diagnostic means use available items and may differ from the qualified ranking score.

## Release metadata and eligibility

See the [changelog](../CHANGELOG.md) and [benchmark card](benchmark-card.md). `nwb --version` reports the
installed software version; suite ids identify datasets. Every ranked row must use one `settings_id`
across its ranked cells and repetitions, with no `meta.fill_note` alternate-route records. Differing
settings, efforts, or recorded/unrecorded mixtures have status `mixed conditions`, list the differences,
and retain diagnostic scores without ranks. Entirely legacy rows remain eligible as `settings unrecorded`.
Text/vision labels show effective `settings.effort`, except default/unexposed; image relay effort is not
an image-model label. Policy is high where the client exposes control, otherwise its default.

Reports and sites show the actual contributing judges and sample counts per model/panel, paired 95%
score intervals and rank ranges, and naihub-v1 repetition consistency when at least two answers exist
for an image. Consistency is the percentage of those images whose all-field-correct verdict is identical
across their repetitions; it can be high even when answers are consistently wrong. See
[methodology](methodology.md#uncertainty-and-efficiency) for clustering and scope.

`scores.json` records `nwb_version`, suite, UTC collection date range, collection revision set (including
`+dirty`), missingness, and telemetry. These collection fields differ from the site's build date/revision.
Reporting checks `target_sha256`, or legacy `target_mtime` when no hash exists, and the saved
`judge_prompt` against the current judge prompt constructors. Stale judgments are counted with reasons.
Freshness checks make no model calls. Evidence paths are compared relative to `bench/` for portability.

## Results bundles

`uv run nwb export --run RUN --suite SUITE [--out DIR]` creates
`nai-wai-bench-<version>-<suite>-<run>.zip` (default: the run directory). It contains understanding and
image-generation JSON/images, judgments, `collection.jsonl` when present, freshly computed `scores.json`,
and a canary-bearing `BUNDLE-README.md`. HTML and unrelated files are excluded. JSON string values replace
the home-directory prefix with `~`. Export adjusts judgment content hashes to the sanitized sample bytes
and converts legacy mtime identity without making stale judgments current. Ordering and ZIP metadata are
deterministic. Extract into `runs/<run>/` in a checkout of the matching source version, then run the
bundle README's report command.

`nwb site --bundle-url URL` adds a raw-results download link. The manifest-driven
[release build](releases.md) writes both suites and their downloadable bundles together.

## Part 1: understanding (`nwb understand`)

Text and vision LLMs answer questions about the meme. Items are defined in `[understanding.*]` in
`bench/tasks.toml`:

| Item | Modality | What it tests |
|---|---|---|
| `knowledge_zh`, `knowledge_en` | text | Historical broad-lore checklist: origin, aliases, remixes, and lore in Chinese and English |
| `origin_evidence_zh`, `origin_evidence_en` | text | Origin evidence as of 2026-11-05: Xingye attribution, follow-up corrections, chronology, prompt provenance, and uncertainty |
| `describe`, `describe_en` | text | Recalling visual traits without seeing the image, in Chinese and English |
| `write_prompt.<animal>`, `write_prompt_zh.<animal>` | text | Writing animal-version prompts in English and Chinese, for cat and giraffe |
| `recognize_zh`, `recognize_en` | vision | Identifying the meme from the reference image |
| `recognize_variant` | vision | Identifying the meme from a panda drawn in its style |
| `recognize_naiwa`, `recognize_angry` | vision | Identifying the meme family from real stickers: the frog-like 奶蛙 (「惊鸿一瞥」) and a red angry variant (「切换愤怒模式」) |
| `recognize_facepalm`, `recognize_smug`, `recognize_folded_arms` | vision | Recognizing three visually distinct circulating mutated-Nailong stickers |
| `recognize_official` | vision | Distinguishing official Nailong artwork from the unofficial meme (negative control) |
| `grounding.<case>` | vision | Reporting pose and eye state from four existing stimuli using fixed JSON labels |
| `grounding.<case>.blind` | text | The identical question with the image withheld; a diagnostic control |

The [GPT-6.3-Astra core image review](../bench/annotations/core-gpt-6.3-astra.json) covers the
eight distinct images behind all 13 visual tasks. A fresh context received neutral filenames,
a recognition question and the four applicable grounding probes. All four pose and eye pairs
matched the keys. The forehead touch supports `facepalm` among the offered poses, though the
gesture alone does not establish intent. Likewise, the downturned mouth in `recognize_smug`
does not establish a mood. Neither interpretation is a separate recognition criterion.

The nine free-form questions still use the [source-backed](../bench/reference/SOURCE.md)
checklists. The review supports the panda's shared pose and the official character's distinctive
design. The documented generation history establishes the panda reference, and the creator's site
establishes the official control. Visual resemblance alone cannot verify those origins, the family
aliases or the production method of a sticker. The review does not change judge prompts or verdicts.

The [origin evidence guide](naiwa-origins.md) records sources, timestamped claims, uncertainties, and
newly written reproduction prompts. The two origin-evidence items are text diagnostics outside all
rankings. They use separate checklist ids so retained questions and judge requests remain reproducible;
the original lore notes are historical shorthand, not a complete current provenance account. Default
core understanding runs include the new items. Text means depend on the available items; compare runs
with matching item selections. Use `--items origin_evidence_zh,origin_evidence_en` for a separate run.

Every prompt is prefixed with an instruction to answer from the model's own knowledge, and the backends
disable web search and other tools (see [backends.md](backends.md)). If an agent still calls a tool, the
answer is marked `contaminated` and excluded from judging and scoring; the report shows the count.

**Scoring.** Each item has a checklist of ids from `bench/rubric.toml`: facts (`[facts.*]`) for knowledge
and recognition items, visual traits (`[traits.*]`) and `identity` for the describe and prompt items. A judge
scores each id 0 (missing or wrong), 1 (partial or vague), or 2 (clearly correct), and lists hallucinations:
confident claims that contradict the notes, `[background]`, or `[misconceptions]`, or details the judge is
confident are invented. Hedged guesses are not hallucinations.

```
item score = 100 × Σ checklist scores / (2 × checklist size) − 10 × hallucinations   (floored at 0)
```

The four grounding cases are defined under `[grounding]` in `bench/tasks.toml`. Their answer keys are
scored locally: 50 points for the correct pose and 50 for the correct eye state, without LLM judgments.
Wrong, missing, or `unknown` fields earn zero; a reply without a JSON object earns zero. JSON fences
are accepted, labels ignore case and surrounding whitespace. No-image controls are excluded from the
text and vision means. **Visual gain** is the mean matched with-image minus no-image score, in percentage
points, pairing each case and repetition. Missing controls yield no paired difference, not a zero score.
This is a diagnostic of image dependence, not MMStar's full leakage analysis.

`--items vision` selects only image-input tasks, `--items text` selects text-input tasks (including blind
controls), and `--items grounding` selects the four grounding cases and their four controls.
These selectors and the default command select the core suite; `--items states` opts into the separate
state-extraction suite described below.

## Part 2: image generation (`nwb imagegen`)

Image models draw the meme as other animals (`[animals.*]` in `bench/tasks.toml`). Each animal is rendered
with five prompt tiers (`[imagegen.tiers.*]`):

| Tier | Prompt gives | What it isolates |
|---|---|---|
| `name_zh` | Only the meme's name, in Chinese | Knowledge of the meme |
| `name_en` | Only the meme's name, in English | Cross-lingual knowledge |
| `described_brief` | A one-line description of the look, without the name | Drawing it from a rough idea |
| `described_detailed` | A detailed description of the pose, body, and smooth 3D render style, without the name | Rendering ability (upper bound) |
| `reference` | The reference image plus "draw a ⟨animal⟩ version" | Style transfer from an example |

Animals tagged `anatomy_conflict` (giraffe, octopus, shark, penguin) stress the pose and body traits;
`frog` plays on the 奶蛙 name. `--animals default` runs the fixed six-animal panel marked `default = true`.
`--animals all` includes all 12 species; the extra species appear in diagnostics and galleries.

**Scoring.** A vision judge sees the reference image and the generated image. It scores each visual trait
0–2, scores `identity` (is it recognizably the target animal) 0–2, and flags failure modes
(`[failure_modes]`: `generic_cute`, `realistic_animal`, `plain_nailong`, and others).

```
style   = 100 × Σ (trait score × weight) / (2 × Σ weights)
overall = style × identity / 2
```

Trait weights favor what distinguishes the meme from any cute laughing animal: pose and belly clutch (2),
mouth and vibe (1.5), then eyes, body, and render (1), and belly patch and background (0.5).

**Knowledge ratio** = mean overall score of both name tiers ÷ the `described_detailed` tier, restricted
to animals scored in all three tiers. Repetitions are averaged within each animal/tier cell first.
It is unavailable without matched animals or when the mean denominator is zero. A ratio near 1 indicates
similar performance under the two prompt conditions; a low ratio indicates a benefit from the detailed
prompt. It is not a calibrated probability that the model knows the meme, and may exceed 1. Comparing
`described_brief` with `described_detailed` shows how much spelling out the render style helps. Diagnostics
also provide per-animal means; adding repetitions of one animal cannot increase its aggregate weight.

Image generators are agents (Codex, Antigravity) that receive the benchmark prompt and forward it to their
image tool. The harness reads the prompt argument of each recorded image-tool call and checks that it equals
the benchmark prompt exactly; the report counts samples where it did not.

## Optional state transfer

`[state_transfer]` in `bench/tasks.toml` defines three source states: angry, facepalm, and smug. The goal is
to transfer the source's visible expression and body language onto another species, beyond the canonical
laughing pose. The default targets are cat and frog. Each state has two generation conditions:

- `state_<state>_reference`: the appropriate source image is attached, with the same neutral transfer
  instruction for every state. The source state is not named in that prompt.
- `state_<state>_described`: no image is attached; a fixed description supplies its expression and gesture.

The suite costs 3 states × 2 animals × 2 conditions = **12 images per generator per repetition**. Use
`--animals` to select other species explicitly. `--tiers states` selects these six optional tiers; the
default generation command still selects only the five core tiers and 30 core cells. Tier ids and output
paths are distinct, so prior core samples remain reusable.

`--items states` selects `states.<state>` and `states.<state>.blind`: three image-input questions and three
matched no-image controls. The same extraction prompt asks for `state`, `eyes`, `mouth`, and `gesture`.
Each correct field earns 25 points locally; wrong, missing, or `unknown` fields earn zero. These diagnostics
appear under `state_understanding` in `scores.json`, with matched visual gain, and never enter either
core ranking. Default understanding runs and `--items vision` do not add these optional calls.

State-generation outputs remain **unscored** in reports and the site. `nwb judge` skips them, and aggregation
ignores any existing canonical-trait judgments attached to them: a rubric rewarding belly-clutching
laughter is invalid for an angry or facepalm target. The site shows state source images with generated
outputs for human review. See [methodology.md](methodology.md#cross-animal-state-transfer) for the review
criteria and limits. Reference preparation and provenance are in [SOURCE.md](../bench/reference/SOURCE.md).

```sh
# Optional suite only; these commands generate answers/images, not LLM grades.
uv run nwb understand --run states --models VISION_MODEL --items states
uv run nwb imagegen --run states --models IMAGE_MODEL --tiers states
uv run nwb report --run states
uv run nwb site --run states
```

## Judges and aggregation (`nwb judge`, `nwb report`)

Any configured model with `text` can judge text answers; judging recognition answers and generated images
needs `vision`. Recognition judges receive the actual stimulus as well as the reference notes. Legacy
recognition judgments made without the image do not count and must be regenerated. Grounding checks and
their blind controls need no judge calls. Claude Opus 5.5 is the sole default judge for both tracks,
configured under `[defaults].judges` (part 1) and `[defaults].image_judges` (part 2) in `models.toml`.
Reports, sites, exports, and saved snapshots count only the configured judge pools, each for its own track,
unless `--judges` selects another set for both; `nwb judge --judges` only chooses which judges to call.
Other retained judgments remain available for explicit re-scoring. Release builds
use their manifest's pinned judge selection. Judges answer in JSON; replies that fail validation are
retried once and then recorded as errors.

Image judges describe what they see for each trait, then rate it with a word (`absent`, `partial`,
`match`; identity `no`, `partly`, `clearly`) that maps to 0–2.

Each sample's score is the mean over judges, excluding judges from the subject's own vendor when at least one
independent judge exists (self-judging was visibly lenient in testing). A failure mode counts when at least
half of the judges flag it. With the sole Opus default, Anthropic subjects also use Opus judgments.
Each judgment is tied to the version of the sample it scored and to the exact
judge prompt: `nwb judge` redoes it when either changes, and `nwb report` ignores judgments when target content or the grading prompt has changed. The report also counts only samples made with the current prompts, so samples of
removed or reworded items and tiers drop out until they are regenerated.

The report's **judge health** table shows, per judge and track, the spread of its scores across samples and
its mean distance from the other judges on the same samples. A near-zero spread means the judge is not
discriminating; a large distance means it disagrees with the panel. Either is a reason to leave the judge
out: `nwb report --judges` counts only the listed judges. Choose judge pools using fixed calibration
cases before comparing subject scores.

## Results site (`nwb site`)

`uv run nwb site --run RUN` builds a bilingual Chinese/English site with a single light theme in `site/`,
separate from the local report. A switch in the page header shows one language at a time; the first visit
follows the browser language and the choice is remembered per browser. Without JavaScript both languages
show side by side. Generators mark Chinese text `class=zh` and English text `class=en` (`nwb.lang`). Each page covers one suite and run, titled with the suite's public name. The theme takes its colors from
the reference image (奶龙 yellow, belly cream, glove gray, mouth red); chart marks use one color per model
maker, and the 奶龙 yellow stays in the page chrome. The header beside the title shows the suite leader as
the laughing reference image with its interval and the number of models whose intervals reach its lower
bound, followed by a band of every test image in the suite, each linking to its casebook card. The page
then opens with the visual-understanding ranking: a forest plot of scores and 95% intervals with the
models that overlap the leader shaded, and the table with coverage and repetitions per cell. Each ranked
model wears a sticker from the benchmark's own images: the leader laughs, the last place facepalms, and the
others show the answer-keyed image they missed that the most other models got right (a smug face when they
missed none; on a suite without answer keys they get their maker's color dot instead). Once the header
scrolls away, the laughing image peeks in from a corner and mocks whichever ranked model the pointer rests
on, hushing when that model's interval reaches the leader's. The overview table also tags models with
short verdicts that restate a fact from the table (priciest, cheapest, most and fewest output tokens, widest
rank range, the largest gap between the two component ranks, annotator of its own keys), each with the
number on hover. The jokes never change a mark's length, position or color, and motion stops under
`prefers-reduced-motion`. Looping motion (the laughing faces, the image band) runs on Web Animations and
plays only while on screen; the site's CSS has no `@keyframes`.

The overview's charts share one sticky model picker (`nwb.curves_site.parts`). It toggles single models or
whole makers, and has presets for the release models, the top ten, the effort ladders, all and none. The
selection is saved per browser and drives the ranking bar chart, the forest plot, both efficiency scatters
and the leaderboard table. A saved selection remembers which models existed, so release models added later
still start selected, and an empty one falls back to the release models. Models the picker cannot select
(partial or unranked rows) always stay in the table. Saved effort sweeps outside the release appear in the picker, start unselected,
and draw hatched or hollow. The ranking bar chart switches between the index, the two components, 1-pass
cost and 1-pass output tokens; its bars start at zero and carry 95% intervals where they exist. Marks can be
colored by maker, model family or reasoning effort. Hovering a model anywhere lights it, or its effort
ladder, in every chart. The scatters shade the corner that is cheaper and stronger than the median of the
models shown. Under whichever metric is shown, the ranking chart's first bar laughs and its last
facepalms; the other bars wear their model's sticker.

The test-image band also scrolls danmaku-style comments. Readers can turn them off or post their own, which
stay in their browser. Every highlighted comment restates a number from the page: the leader, ties with
it, last place, cost, tokens, component gaps and the hardest and easiest item. The rest are filler
laughter. On the overview, 「奶龙考你」 shows a random answer-keyed image. The reader guesses how many
models got every field right on their first repetition, and the card then reveals the count and who got
it. Clicking the laughing leader or the corner 奶龙 also says 哈哈哈 through the browser's speech synthesis;
the page makes no other sound. Clicking the logo on the page it links to scrolls to the top, and five quick
clicks rain every test image. While the tab is hidden its title calls out, keeping the page's name. The
image band on the overview holds the frontend tasks only when the release publishes their pages. The remaining sections appear when the run has data for them, with the experimental generation
tracks after the understanding results:

- **Casebook:** one card per answer-keyed image item, grouped by the task file's `category`. Each card shows
  the image, its answer key, a verdict strip (one segment per model, in visual-ranking order; green when
  every field is correct), each model's wrong fields with the label it gave, and raw replies including
  the no-image control. Models that answered only the no-image control get no verdict, but their replies
  are listed.
- **Understanding diagnostics:** summary columns that have values in the run; for suites with family
  labels, joint, visual-joint, family-macro, per-field, and per-category heatmaps; free-form answers;
  optional state extraction as its own casebook.
- **Efficiency:** visual-panel token coverage, reported token means, client time, list API cost estimates,
  and a score-versus-output-tokens scatter whose score axis spans the plotted scores; generation image counts
  and client time.
- **Image generation (experimental):** the image-generation ranking, then one gallery per animal with every
  core tier, score, failure modes, and prompt audit (provider refusals appear as refused cells; a record's
  `meta.fill_note` labels images made through another route, with the hover text naming it); diagnostic
  tier means and matched knowledge ratios.
- **State transfer (experimental):** each source image beside its generated outputs, unscored.
- **Models** (access metadata, C2PA provenance, and annotator status for participating models)
  and **judge health** when the run has judgments.

Missing judgments appear as dashes. With repetitions, galleries and casebook cards show the first
repetition while summaries include every sample. Heatmap cells take on stronger color as scores fall below
100. The site flags models named by the active `[dataset].annotation_record` and
`prior_annotation_records` for the same keys. This includes effort aliases that use the same model
ID. Their scores include agreement with their own labels.

The header records the software version, suite, collection date range, run name, build date, and build repository commit (`git rev-parse --short HEAD`,
marked when `bench/` or `src/` have uncommitted changes). With `--repo-url`, the methodology and
source links point to that commit.

`--out DIR` selects the output directory; `--judges NAME,...` restricts scoring to those judges; `--repo-url URL` adds a source link; `--suite-tabs` adds tabs linking every suite's page, assuming the published layout below. The builder writes `index.html` and relative image assets without deleting existing output files. Images are resized to fit within 768 × 768 pixels using ImageMagick (`magick`) when available, and copied unchanged otherwise. Gallery thumbnails preserve the full image.

C2PA names only `ChatGPT · gpt-image` for OpenAI and “Created by Google Generative AI” for Google; neither exposes a more specific image model version. These are vendor declarations, not verified signatures. `meta.client` identifies the relay client, not the underlying image generator.

### Publishing

CI builds the published release manifest with `nwb release` and deploys the output to GitHub Pages after
each push to `main` ([publish](releases.md#publish)). The manifest is required; there are no implicit run
names. The NaiWai Index overview goes at the root, Meme ID at `meme-id/`, and Visual detail at
`visual-detail/`, with page tabs; `naihub-v1/` redirects to `visual-detail/`.
See the [release workflow](releases.md) for input validation and local review before publishing.
Working runs and site files stay git-ignored; portable copies under `results/` sync with the source branch.

Enable GitHub Pages once with GitHub Actions as its source: `gh api -X POST repos/OWNER/REPO/pages -f build_type=workflow`; if Pages is already enabled, use `-X PUT` instead. The `github-pages` environment must allow deployments from `main`; when it limits deployment branches, add one with `gh api -X POST repos/OWNER/REPO/environments/github-pages/deployment-branch-policies -f name=main`. Inspect the CI run's `deploy` job for deployment status and `gh api repos/OWNER/REPO/pages --jq .html_url` for the URL. **The Pages site is public even when the source repository is private.** Publish only results intended for public access.

## Run layout

Each run lives in `runs/<run>/` (git-ignored), with one JSON file per sample:

```
runs/<run>/understanding/<model>/<item>__r<rep>.json
runs/<run>/imagegen/<model>/<tier>/<animal>__r<rep>.json      (+ <animal>__r<rep>/ with the image files)
runs/<run>/judgments/<judge>/<same path as the judged sample>
runs/<run>/scores.json, runs/<run>/report.html
```

Collection, judging, and reporting also refresh `results/<suite>/<run>/`, a portable, sanitized copy
intended for Git. It includes raw answers, judgments, generated images, scores, and checksum metadata;
working runs can be restored from it after cloning. `--no-sync` keeps an experimental run local.
See [saving results](releases.md#saving-results-to-git) for manual sync and restoration.

Commands skip samples that already succeeded with the current prompt, settings, and neutral-input contract,
and retry ones with an `error`, so an interrupted run resumes where it stopped. A successful record with
different subject inputs or collection settings stops the batch before requests or writes; use a new run name or explicit
`--force` to replace it. No-op collection commands leave collection logs and snapshots unchanged. Provider
refusals are kept as results; `--force` regenerates everything selected.

## Extending

- **Facts or traits:** add entries to `bench/rubric.toml` and reference their ids from item checklists.
  Ids must be unique across facts, traits, and identity; `nwb` validates this at startup.
- **Items, tiers, animals:** edit `bench/tasks.toml`. Use `{zh}` and `{en}` in prompts for animal names.
- **Models:** see [backends.md](backends.md).
