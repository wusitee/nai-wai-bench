# Nai-hub v1 evaluation set (看图 Visual detail)

`--suite naihub-v1` selects the **看图 Visual detail** ranking: 24 static images, one shared
structured question per image, and 24 matched no-image controls. All understanding answers are
scored locally, without LLM judges. This tests family recognition and visible features; the
**识梗 Meme ID** suite (`core`) retains free-form recognition, lore, language, and prompt-writing tasks.
Visual detail counts 2/3 of the [NaiWai Index](methodology.md#naiwai-index). The suite id carries
the panel version: changed images or answer keys require a new id.

Images, keys, source links, upstream revisions where available, and SHA-256 hashes are in
[bench/naihub-v1/tasks.toml](../bench/naihub-v1/tasks.toml). Vendored images have neutral numeric
filenames. The loader verifies their hashes and answer labels; running requires no downloads
or image-processing tools.

## Coverage and sources

| Slice | Images | Cases |
|---|---:|---|
| Anchors | 4 | Canonical laugh, red behind-back pose, forehead touch, narrowed-eye portrait |
| Pose/action | 7 | Squatting chin rest, prone, hands at head, tears, thumb up, pointing, wide stance |
| Appearance | 4 | Hood/mask, outdoor full figure, belly touch without laughter, winged costume remix |
| Context | 5 | Phone under covers, painted ring of five, two at desks, four chin-rest portraits, mirror phone portrait |
| Negative controls | 4 | Official Nailong, Psyduck, Pikachu, Bulbasaur |

Ten images come from [nai-hub](https://nai-hub.com/index.html#/naiwa), six from the
[湖南奶蛙大学 collection](https://xn--6kr28k0gz4eq33b1t7a.com/stickers/), five reuse existing
fixtures, and three are official Pokémon Pokédex artwork. See the
[source notes](../bench/reference/SOURCE.md#nai-hub-v1-evaluation-set) and per-case provenance.
Collection membership records the selection provenance, not ground-truth family labels,
original authorship, or independent origins. The two collections may share upstream sources.

Selected files preserve their source bytes. The red anchor reuses the existing caption-free
crop documented in SOURCE.md. Mode-switch pictures whose captions name a state are excluded.
Some context/style images retain signatures, branding, camera UI, or an AI-generation watermark;
these are not answer keys. Public assets and agent clients do not provide a blinded or
contamination-free holdout, even with neutral filenames.

## Questions and metrics

Every image receives the same English prompt and allowed-label dictionary, without its title,
slice, notes, or answers. The JSON fields are:

- `family`: `mutated_nailong`, `official_nailong`, or `other`.
- `subjects`: `one`, `two`, `four`, or `five` main characters.
- `posture`: upright, crouched, prone, seated, quadruped, or outside the frame.
- `eyes`: open, closed, narrowed, covered, or mixed across characters.
- `mouth`: open, closed, covered, or mixed across characters.
- `gesture`: a fixed visible-gesture label from the task file.
- `tears`: present or absent, based on visible drops or streams.

The prompt defines cropped bodies, mixed subjects, phone holding, and narrowed versus closed
eyes. Upright requires visible hips above downward-extending thighs; hunching alone does not
make a crouch, and knees or feet may be cropped. Torso-only crops use `out_of_frame` for posture.
`raised_arms` includes one or both arms when no more specific gesture applies.
`unknown` is an abstention and earns zero. Wrong, missing, or malformed fields also earn
zero; fences, label case, and surrounding whitespace use the existing JSON scoring rules.
These are visible-state bins, not psychological emotions or inferred motion sequences.

The visual ranking uses **all-field joint accuracy**: a sample earns 100 only when all seven
fields are correct, otherwise 0. Images have equal weight; repetitions are averaged within
each image first. Ranking requires all 24 images with the same attempted repetition ids scored
throughout. At one repetition, one extra perfect image changes the score by about 4.17 points;
small differences do not establish a reliable ordering.

Report/site diagnostics also show per-field means with item coverage, slice means,
**visual joint accuracy** (all six non-family fields correct), and **family macro accuracy**
(equal recall weight per observed expected family label). A complete panel has three family
labels; partial runs can have fewer, explicitly counted. Matched with-image minus no-image
gain uses the partial-credit score. `understanding.vision` and `understanding.overall` remain
available-item partial-credit means, distinct from the qualified joint-accuracy ranking.

The panel has 20 mutated-family images, one official Nailong, and three unrelated characters.
Always predicting the mutated family earns 83.33% raw family accuracy but 33.33% family macro
accuracy. Predicting each field's most common label everywhere earns about 64.29% partial
credit but 0% all-field joint accuracy. These are deterministic constant-label
baselines, not random chance estimates. Compare diagnostics on matching item/label coverage;
related portraits, anchors, and gestures are not independent observations.

This is a small closed-label diagnostic panel with a vocabulary tailored to its examples.
Seventeen gesture labels cover 24 images. Official Nailong and each multi-subject count have
only one example; tears-present has two, including an ambiguous case. Correcting the official
image alone moves family macro accuracy by about 33.33 points. These slices cannot establish
general performance on their classes.

## Release reporting

See the [changelog](../CHANGELOG.md) and [benchmark card](benchmark-card.md) for release and annotation
status. Ranked rows must have homogeneous settings and effort with no alternate-route fills; all-legacy
settings are marked unrecorded. Effective effort is high where exposed by the client, otherwise default,
and non-default recorded effort appears in labels.

Paired 95% score intervals and rank ranges use 2,000 fixed-seed image-cluster resamples shared across
models, after averaging repetitions within each image. They describe sampling sensitivity of these
images at observed repetitions and fixed keys, not significance or population performance. Few clusters
make intervals unstable; they do not quantify key uncertainty. Repetition consistency reports the share
of images with at least two answers whose all-field-correct verdict agrees across all repetitions.

Efficiency shows reported token coverage/means, median client time, and list API cost estimates;
subscription CLIs are not billed per token. Harness prompts affect input/cost, while output includes
reasoning and is the more comparable signal. Time is end-to-end client time, not model speed. See
[methodology](methodology.md#uncertainty-and-efficiency) for missing-data rules and price accounting.
`nwb export --suite naihub-v1 --run RUN` creates a sanitized raw-results bundle for tagged re-scoring;
`nwb site --bundle-url URL` links it from the results page.

## Running

Use a fresh run and the same suite on every command. The CLI rejects samples from another
suite in that run; legacy samples without a suite field belong to `core`.

```sh
uv run nwb list --suite naihub-v1
# 24 image answers + 24 no-image controls per repetition; no judge requests.
uv run nwb understand --suite naihub-v1 --run naihub-v1 --models VISION_MODEL
uv run nwb report --suite naihub-v1 --run naihub-v1
uv run nwb site --suite naihub-v1 --run naihub-v1 --out site/naihub-v1
```

The site page shows its ranking, then a casebook of all 24 images with each model's wrong fields, and
flags both answer-key annotators in the ranking. The release site publishes it as Visual detail
under `visual-detail/`, with `naihub-v1/` redirecting there; see
[Results site](design.md#results-site-nwb-site).

Replace `VISION_MODEL` with a configured name. `--items vision` selects just the 24 image-input
items; `--items grounding.naihub_v1_017` selects the tear case and its blind control. Text-only
models can run controls but cannot fill the visual panel. The default Meme ID suite (`core`) retains its
13-image visual panel and existing prompts and scoring rules.

## Optional generation transfer

Eight references select forehead touch, squatting, prone, hands at head, tears, thumb up,
pointing, and the wide stance. Each has fixed-description and reference-image conditions,
with cat/frog as default targets:

```sh
# 8 references × 2 conditions × 2 animals = 32 generation requests per repetition.
uv run nwb imagegen --suite naihub-v1 --run naihub-v1 --models IMAGE_MODEL --tiers states
uv run nwb report --suite naihub-v1 --run naihub-v1
```

The reference prompt is identical across sources and preserves framing. Descriptions specify
visible cues rather than using source color as an emotion proxy. Outputs remain unscored;
review animal identity, expression, gesture, and style separately. The laughing rubric is not
applied. `--items states` optionally extracts the same seven fields on these eight sources
and blind controls; these reused images are not additional independent evidence. The standard
six-animal, five-tier generation panel remains available separately from these transfer tiers.

## Annotation status

The [GPT-6.3-Astra reannotation](../bench/naihub-v1/annotations/gpt-6.3-astra.json) of 2026-12-16
covers all 24 images. Two fresh contexts reviewed images 001–012 and 013–024 using neutral filenames
and the same prompt and label set as the [original GPT-6-Astra pass](../bench/naihub-v1/annotations/astra-xhigh.json).
Reviewers received no prior answers, item titles, collection metadata or subject scores. They shared
a workspace, so the separation was procedural. Each record includes image hashes, visual evidence,
qualitative confidence and uncertain alternatives.

The first pass matched 167 of 168 previous field values. The one difference was the family of
[004](../bench/naihub-v1/images/004.jpg), a tightly cropped portrait. The first reading favored
`official_nailong`. Two fresh GPT-6.3-Astra contexts classified family alone on 004 and four comparison
images (007, 010, 017, 021) in different orders, with letter IDs. Both assigned 004 to
`mutated_nailong`, citing the pronounced cheek bulges and projecting eyes. Both identified 021
as the official design. The [documented sticker collection](../bench/reference/SOURCE.md) also
supports the meme attribution for 004. The record retains the first reading and both follow-ups.

The final keys match the existing v1 panel, including the eight reused state references. Alternatives
receive no credit. Uncertainties include reflections versus tears in 007 and differing eyelid openings
in 010. These labels still need human review. Repeated judgments from the same model cannot establish
accuracy. Both Astra versions' scores include agreement with their own labels. Any future change to
a scored key or panel requires a new suite ID.
