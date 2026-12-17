# Evaluation methodology

English | [简体中文](methodology.zh-CN.md) | [繁體中文](methodology.zh-Hant.md)

This is a small, domain-specific benchmark of 大笑奶龙 / 奶蛙 knowledge, recognition, and animal-style
transfer. It is not a general intelligence or general image-quality benchmark. Two provisional
visual-understanding rankings, 识梗 Meme ID and 看图 Visual detail, are combined into the
[NaiWai Index](#naiwai-index); image generation is an experimental ranking outside the index. The
implemented scoring and coverage rules are described in [design.md](design.md).

The panels and budgets below describe the Meme ID suite (`core`). The Visual detail suite
([naihub-v1](naihub-eval-set.md)) uses 24 structured image questions and paired no-image controls,
with local answer keys, all-field joint accuracy, per-field diagnostics, and separate family macro
accuracy. Its labels remain provisional; it does not reproduce the Meme ID ranking protocol.

## Research basis

These are adaptations of established evaluation principles, not reproductions of the cited benchmarks
or claims of equivalent validation.

| Primary source | Useful principle | Application here |
|---|---|---|
| [GenEval (2023)](https://arxiv.org/abs/2310.11513) | Evaluate distinct visual properties rather than one global similarity score | Score pose, expression, rendering, and animal identity separately; publish trait and animal diagnostics |
| [TIFA (2023)](https://arxiv.org/abs/2303.11897) | Decompose faithfulness into answerable visual questions | Grounding probes have explicit pose/eye answer keys; generation judges assess individual traits with visible evidence |
| [GenEval 2 (2025)](https://github.com/facebookresearch/GenEval2) | Broaden concept coverage and audit whether evaluator scores remain aligned with people | Use six anatomically varied animals and retain inspectable images and rationales; the protocol below calls for a small human audit |
| [MMStar (2024)](https://arxiv.org/abs/2403.20330) | Check whether questions need the image and separate visual benefit from language priors | Ask identical grounding questions on different stimuli and withhold each image in a paired control |
| [MMBench (2024 revision)](https://arxiv.org/abs/2307.06281) | Match Chinese/English questions and check sensitivity to answer choices | Match knowledge, visual-memory, and prompt-writing tasks across languages; use semantic JSON labels instead of letter-choice positions |

This harness does not implement GenEval's detectors, TIFA's question-generation pipeline, GenEval 2's
Soft-TIFA probabilities, MMStar's training-leakage measurement, or MMBench's CircularEval. Their full
pipelines are unnecessary for this small corpus and can require substantially more inference or local
models. Fixed answer keys need no evaluator model, and existing reference-grounded trait judgments
remain inspectable without introducing a large evaluation stack.

## What the rankings measure

**Image generation** (experimental) uses six animals across five prompt tiers: 30 cells per model. Cat and panda test
familiar mammal identities; frog checks the meme's amphibian association; giraffe and octopus stress
transferring the pose onto different anatomy; elephant tests distinctive ears and trunk. This is a
purposeful small panel, not a representative sample of animals. Five tiers distinguish performance
with names, descriptions, and a reference. Their mean measures performance on this meme task across
prompt conditions, so inspect tier scores when comparing name recall with reference-based transfer.

**Visual understanding** (Meme ID) uses nine recognition questions and four grounding questions. Recognition
includes the canonical image in two languages, an animal remix, circulating variants, and official art
as a negative control. These tasks combine visual evidence with cultural knowledge. The four grounding
items ask the same pose and eye-state question about four different images; their answer keys contain
only directly observable properties. They test basic perception, not difficult visual reasoning.
Each of the 13 items has equal weight; the canonical image is intentionally tested twice for the
bilingual recognition check. The public images are reused across tasks, so 13 questions are not 13
independent visual examples.

**Text/language diagnostics** use four matched tasks per language: knowledge, visual description from
memory, and prompt writing for cat and giraffe. They use the same checklists across translations.
Language means exclude blind controls and must be compared on matching item coverage and judge panels.
An English prompt-writing answer can itself use another language: these tasks measure understanding of
the input language, not strict output-language compliance. The generation tiers are not translations
of a fully matched experiment, so their differences cannot isolate language alone.

**No-image controls** repeat the four grounding prompts without their images. Scores are matched by
case and repetition before computing visual gain. Refusals and `unknown` receive no correctness credit
in either condition. Therefore gain also depends on willingness to guess and instruction following;
it is evidence about this task's image dependence, not a pure measure of visual ability. A model that
always predicts open eyes already gets 75% on that field; report pose and eye answers when auditing,
and do not assume a 50% chance baseline for the overall score.

## NaiWai Index

Release builds rank models on the **奶蛙指数 · NaiWai Index**, a weighted mean of the two visual rankings:

    index = (Meme ID score + 2 × Visual detail score) / 3

Only models ranked in both components (complete, balanced panels under one setting) receive an index rank;
others are listed as partial. Visual detail counts double because it is the larger panel (24 images versus
13 tasks) and is scored entirely against local answer keys. Meme ID adds cultural knowledge, naming, and
aliases, but nine of its 13 tasks depend on one LLM judge, which also grades its own vendor's models in the
selected comparison. Each effort configuration is a separate row.

The components use different metrics: Meme ID awards partial credit per item, while Visual detail requires
all seven fields to be correct. Their scales are not calibrated against each other, so the index orders
models on this benchmark and is not an accuracy. Component scores and ranks are shown beside it because
the two skills diverge: a model can rank near the top of one component and near the bottom of the other.

Intervals and rank ranges pair each component's 2,000 cluster-bootstrap draws by draw number and apply the
same weights. This treats the components as independent samples, although five Visual detail images reuse
Meme ID stimuli, one as a crop. GPT-6.3-Astra [reannotated the panel](naihub-eval-set.md#annotation-status)
and retained the original GPT-6-Astra keys after review. The site flags both models because their
scores include agreement with their own labels. Human validation is pending.

The index definition is versioned (`index.json` records version and weights). Changing a component suite,
such as validated keys under a new suite id, or changing weights creates a new index version; scores from
different versions are not comparable.

## A constrained evaluation budget

Start with one repetition on the entire panel for every model. Broad, matched coverage is more useful
than many cat repetitions. Run counts below exclude failures and the judge's single allowed retry.

| Work per subject model | Calls at one repetition |
|---|---:|
| Generation panel | 30 image-generation requests |
| Generation judging with the default Opus judge | 30 vision-judge requests |
| Visual understanding | 13 answer requests |
| Text/language diagnostics | 8 answer requests |
| No-image controls | 4 answer requests |
| Judging all free-form understanding answers with the default Opus judge | 17 judge requests |
| Judging grounding answers and controls | 0 |

Claude Opus 5.5 is the sole default judge for both tracks, including Anthropic subjects. Use the same
configured pool across subjects and record it. When multiple judges are explicitly selected, other-vendor
judgments take precedence; same-vendor judgments contribute only when no independent judge is available.
Report, site, export, and snapshot scoring use the configured pools unless `--judges` overrides them;
`nwb judge --judges` only chooses which judges to call.
Published comparisons retain their manifest's pinned judge selection. Judge health is a
disagreement diagnostic, not proof of evaluator correctness or a reason to remove a judge merely
because it changes the ordering. Choose judge exclusions using fixed calibration cases before comparing
subject scores.

```sh
# Cheap visual-dependence diagnostic: four image inputs + four blind controls, no judge calls.
uv run nwb understand --run pilot --models MODEL --items grounding
uv run nwb report --run pilot

# Full comparable panels; understand also collects text diagnostics and blind controls.
uv run nwb understand --run comparison --models VISION_MODEL
uv run nwb imagegen --run comparison --models IMAGE_MODEL --animals default
uv run nwb judge --run comparison
uv run nwb report --run comparison
uv run nwb site --run comparison
```

Substitute configured model names from `nwb list`. Models without vision can run text diagnostics and
blind controls but cannot fill the visual ranking panel. `--items vision` omits text diagnostics and
controls if only the visual panel is needed. `--judges` on report/site changes which recorded judges
count; it does not launch model requests.

## Publication protocol and limitations

1. Freeze the task file, rubric, reference assets, model versions, access settings, repetition count,
   and judge pool before collecting comparison data. Retain the repository revision with exported results.
   Changing the default animal set or required vision items changes the panel and requires a new comparison.
2. Run every required cell. Retry infrastructure errors without selecting among successful outputs.
   A provider's safety refusal of the verbatim prompt is an outcome, scored 0 and not retried.
   Tool-contaminated answers and unverified/changed generation prompts remain ineligible. The harness
   checks prompt identity and sample freshness; it cannot guarantee identical hidden vendor settings.
3. Inspect a small fixed audit set before publication: the four grounding source images, the official-art
   negative control, and the same six generated cells per image model (one per default animal, tier chosen
   in advance). Hide model/vendor labels during the human audit. Include deliberately wrong pose/identity
   examples when calibrating judges. Record disagreements; do not silently edit scores after seeing ranks.
   The harness exposes outputs for this review but does not automate or certify human calibration.
4. Publish panel coverage, repetition counts, tier scores, prompt audits, contributing judges,
   text/no-image diagnostics, paired cluster-bootstrap intervals, and rank ranges. If an ordering needs
   more support, run the same additional full repetition for every competitor; do not select weak cells.
   Intervals are small-panel sensitivity estimates, not significance tests or population claims.

Sources are public, the corpus is tiny, and some recognition stimuli are synthetic. Images are staged
under neutral names; historical runs may have exposed semantic filenames. No contamination-free holdout or blinded-input guarantee is claimed. Correct
basic grounding does not establish knowledge of a meme's history; convincing lore does not establish that
a model used its image input. A weighted trait score also retains subjective choices, especially the
`vibe` trait. The knowledge ratio is a matched prompt-sensitivity diagnostic and may exceed one; it does
not identify training exposure. Costs in tokens, images, and latency depend on the configured providers;
the call counts above are a planning budget, not measured billing or new benchmark results.

## Uncertainty and efficiency

Reports publish 95% percentile intervals for each eligible panel score and rank range using 2,000
cluster-bootstrap resamples with fixed seed 6643. The same cluster draw is shared across all ranked
models. Naihub-v1 clusters are images; core understanding clusters are source images (the canonical
recognize_zh, recognize_en and grounding.laugh cells stay together, as do other recognition/grounding
pairs); generation clusters are animals with all five tiers. Repetitions are first averaged within each
cell. A draw samples the original number of clusters with replacement and averages all cells in those
clusters, preserving the original per-cell weighting. Exact equal scores share competition ranks;
score percentiles interpolate between ordered draws. Rank-range endpoints use the nearest-rank
(inverted-CDF) rule and are always integers.

The intervals describe sensitivity to sampling these items/animals, conditional on the observed
repetitions and fixed judges. They do not separately resample model responses or judges, measure label
uncertainty, test statistical significance, or justify population claims. Few clusters give wide or
unstable estimates; a degenerate interval does not establish certainty. Naihub-v1 repetition consistency
is the share of images with at least two answers whose all-field-correct verdict agrees across all
observed repetitions, including consistently incorrect verdicts.

Rank eligibility also requires a single settings id and effort across ranked cells and repetitions,
without alternate-route `meta.fill_note` records. Mixed conditions retain diagnostic scores but no rank;
entirely legacy settings are flagged as unrecorded. Effective reasoning effort is high when exposed by
the client and default/unexposed otherwise; labels show non-default recorded effort. Actual contributing
judges and sample counts are disclosed per row, because vendor exclusion can produce different panels.

The Efficiency table covers the fixed visual tasks: token coverage, reported-only mean input/output
(including reasoning) and reasoning tokens, median end-to-end client seconds (for pi samples resent after a
provider rate limit, only the final attempt), and estimated list API
cost per task and full panel. Missing fields are excluded from means and displayed as unavailable;
full-panel cost requires complete task coverage and usage. Prices include their source and as-of date
from `models.toml`. Input tokens include cached reads and cache writes: subtract those subsets from
ordinary input, price each at its configured rate (falling back to the input rate), then add output cost,
all per million tokens. Unknown cache subsets use the ordinary input rate. Subscription CLIs are not
billed per token: estimates are not actual spend. Input includes each client's harness prompt, so input
and cost describe running via that client. Output tokens are the more comparable efficiency signal.
Client time includes session/tool overhead and is not model speed. Generation usage diagnostics show
image counts and median client time; relay tokens do not measure generator cost. `scores.json` stores retained
whole-run subject totals and separate judge totals (cost to evaluate), including failed/stale attempts
still present on disk; overwritten retries are not a complete trial history.

The Run time tables in reports and suite pages cover all retained calls, with breakdowns by track,
subject model (total and per track), and judge. They show task/failure counts, timing coverage, summed
client seconds, median and maximum seconds per task, and the slowest task identity. Totals sum only
reported `meta.seconds`; missing timing stays unknown rather than counting as zero. Judge timing includes
stale and unselected judgments because those calls still consumed time. The fixed visual-panel timing
continues to use only that panel's retained tasks.

Collection span is the earliest `collected.started_at` to the latest `collected.finished_at` among
records with valid timezone-aware timestamp pairs; timestamp coverage is shown separately. This span
includes pauses between resumed sessions, and parallel calls overlap, so it is neither cumulative
client time nor an uninterrupted evaluation duration. Failed calls without `meta.seconds` can still
contribute timestamps. `scores.json` exposes overall/track timing under `efficiency.timing`, subject
timing under `efficiency.whole_run` (including a per-model `total`), and judge timing under
`efficiency.judges`. These are per-run, per-suite summaries, not totals across release suites or the
separate experimental frontend track.

See the [changelog](../CHANGELOG.md), [benchmark card](benchmark-card.md), and
[results bundle documentation](design.md#results-bundles) for releases and reproducible re-scoring.

## Cross-animal state transfer

The optional suite tests whether a source state transfers to another animal, rather than testing only
whether a generator can repeat the canonical laugh. The three source states are angry, facepalm, and
smug-looking, with cat and frog as the small default target panel. These are visible-expression/action
bins for the selected fixtures, not a universal or psychological emotion taxonomy.

For each state/animal pair, compare **reference-image transfer** with **fixed-description generation**.
The reference condition provides the source image and an identical state-neutral instruction; the
description condition gives explicit visible cues without an image. Source body color is not a success
criterion: the animal keeps its own colors and markings, so a red animal alone cannot count as an angry
transfer. For cropped portraits, preserve the framing and do not invent a gesture outside it.

The angry reference has its caption and emoji removed, and all three attachments have neutral filenames.
Otherwise a state-extraction model could answer from 「切换愤怒模式」 or a filename instead of the character.
Sources and the deterministic crop are documented in [SOURCE.md](../bench/reference/SOURCE.md).

The visual-understanding tasks separately extract state, eyes, mouth, and gesture, using the same prompt
on each source plus a no-image control. Local key matching costs **six subject calls and zero judge calls**
per model at one repetition. Those answers are diagnostic: generation uses fixed descriptions, so an
upstream extraction error does not silently change the task given to different image generators.
The fields are not balanced (all three mouths are closed), so do not assume a generic chance score;
inspect individual fields and the matched no-image controls.
Both conditions together cost **12 image requests per generator**, without expanding the default panel.

Generated outputs need human inspection; no LLM judge or canonical laughing score is applied. Review
the same state/animal pair across both conditions with model/vendor labels hidden. Record these criteria
separately before considering a transfer successful:

1. **Animal identity:** the target species is recognizable from meaningful features, not token ears on a
   red or yellow Nailong body.
2. **Expression:** visible eyes, brows, and mouth convey the source state. Generic happiness or a return
   to the canonical gaping laugh is a failure for these three states.
3. **Gesture/posture:** preserve the facepalm or behind-the-back posture when visible. For the smug
   close-up, check its half-lidded eyes and raised chin; do not require imaginary hands.
4. **Style:** keep the smooth, bulky 3D meme rendering. Report this separately from expression correctness.

A joint transfer success requires recognizable animal identity, the source expression, and any visible
gesture/posture. Inspect style independently so polish cannot compensate for an incorrect state. Publish
per-state, per-animal, and per-condition observations; do not merge this tiny optional suite into the two
core rankings. A reference advantage suggests useful visual conditioning on these examples, not proof of
general emotion understanding. With only one source per state, state, source artwork, and viewpoint are
confounded. Add a second independently sourced example per state before making broad transfer claims.

No human ratings are synthesized by the harness. Until a human review is collected, the generation
gallery has no transfer-accuracy score, and the predefined extraction labels remain provisional.
