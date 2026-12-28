# Naiwa v2: clips

`--suite naiwa-v2` tests whether a model can follow motion in 24 short, silent 奶蛙 clips. Each clip was edited,
and the edit itself fixes the answer, so scoring is local and exact. The suite has its own ranking and does not
affect the NaiWai Index.

| Game | Clips | What was done to the clip | Answer | Total frames allowed |
|---|---|---|---|---|
| `recut` 剪辑师 | 001–008 | Cut into 5–7 equal pieces, shuffled, some pieces reversed | Original order and the reversed pieces | 2 × pieces |
| `fried` 包浆剪辑师 | 009–016 | The same, then shrunk to 28 pixels, grained, and saved as JPEG three times | The same; the prompt names the first piece | 2 × pieces |
| `canon` 谁先跳 | 017–024 | Three rounds of six copies of one dance, each 0.4 s later than the one before; 021–024 are degraded | The positions from first to last in every round | 6 |

## The shared frame viewer

Clients differ in how, and whether, they accept video. Every model therefore watches the clip through the same
MCP tool, `view_frames(times)` (`src/nwb/clip_mcp.py`). It returns the frames shown at those times as PNG and
counts every returned frame, repeats included, against the clip's total budget. The prompt gives the times of the first
and last frame of every piece or round. The budget keeps the conditions equal, limits cost, and makes choosing the frames part of the task.

Models need image input and an MCP-capable client: the `codex`, `claude`, `acp`, and `pi` backends. `nwb list --suite
naiwa-v2` prints them. Other tools stay blocked, as described in [Backends and models](backends.md). An answer is
excluded when the model called another tool, unless the runner turned that call down before it ran, and when its
record of viewed frames is missing or over the budget. Resuming a run skips excluded answers, so repeat one with
`--items` and `--force`; that decision depends only on the tool record, never on the score. Only the ACP backend can
tell that a call was turned down; elsewhere any other call excludes the answer. Kimi Code and Antigravity store
returned frames as files; reopening the files of the same session is allowed because the frames were already counted.

## Collect and score

Collection needs `ffmpeg` and `ffprobe` on `PATH`.

```sh
uv run nwb understand --suite naiwa-v2 --run clips --models gpt-6.3-astra --items recut.001   # one clip
uv run nwb understand --suite naiwa-v2 --run clips --models gpt-6.3-astra                     # all 24
uv run nwb report --suite naiwa-v2 --run clips
uv run nwb site --suite naiwa-v2 --run clips --out site-clips
```

The report and the site page let you play every game before opening the key. They also show each reply and which
frames the model viewed.

A clip scores 100 when every field of its key is right and 0 otherwise. Separators, letter case, and the order of the
reversed letters do not matter. The page also shows how many fields were right. A rank requires all 24 clips under one
setting. The 95% intervals resample clips.

## How the clips are made

`scripts/prepare_clips.py` builds the clips from community GIFs pinned in `bench/frontend-v1/source-index.json`:

```sh
uv run --extra data python scripts/prepare_clips.py --out bench/naiwa-v2
```

The script also solves every encoded clip from its pixels alone and keeps only edits where that solution agrees with
the key:

- **Editing games:** the smoothest joins must give the key or, on clean clips, the same film played backwards. Joins
  cannot tell those two apart, so clean clips use sources with a visible direction of time, chosen by hand. Degraded
  clips may hide that direction, so their prompt names the first piece, and the key must beat every other arrangement
  by a set margin (`LEAD`).
- **Dance game:** every two frames 0.4 s apart must show who follows whom by a set margin (`GAP`), so two well-chosen
  frames per round are enough.

`cases.json` records the source, piece times, key, and SHA-256 of every clip. Another FFmpeg version may encode
different bytes.

## Limits

- 24 clips are few. Models a few clips apart are not reliably different, and the strongest models are close to
  the ceiling on the clean clips.
- Frame budgets, sources, and the dance game were chosen after trial answers from several of the listed models. The
  published answers were collected afterwards on the final clips, but the difficulty is not independent of those models.
- The games test motion and careful looking, not knowledge of the meme.
- The clips have no sound. Only some of the clients accept audio, so sound could not be tested under equal conditions.
- The frame viewer measures reasoning over chosen stills. It says nothing about a model's native video input.
- The clips and keys are public. `tasks.toml` carries the benchmark's canary, but later models may have seen them.
