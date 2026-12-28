"""Build the Naiwa v2 clips from pinned community GIFs, using Pillow and FFmpeg.

Every key follows from the edit. The script also solves each encoded clip from its pixels alone and keeps
only edits where that solution agrees with the key."""

import argparse
import hashlib
import io
import json
import math
import random
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageSequence, ImageStat

from nwb.config import find_root

FPS = 15
CARD = 9  # frames of black title card before every piece or round
TRIM = 0.12  # seconds removed from both ends of every piece, so that its length says nothing about its place
LAG = 6  # frames between one dancer and the next
DANCERS = 6  # in rows of three
CELL = 140
LETTERS = "ABCDEFGH"
# Source GIF: number of pieces.
RECUT = {"0228": 7, "0192": 6, "0157": 6, "0043": 6, "0227": 5, "0003": 7, "0014": 7, "0106": 5}
FRIED = {"0117": 7, "0107": 7, "0115": 5, "0017": 5, "0111": 6, "0030": 5, "0114": 5, "0010": 5}
# How far the second-best arrangement of a degraded clip must be behind, in average joins.
LEAD = 0.25
# How much closer a dancer's pose must be to its follower's pose LAG frames later than to any other dancer's.
GAP = 12
ENCODING = 2  # added to GAP before encoding, which blurs small differences
# Three rounds each. Clips from 021 on are degraded.
CANON = [
    ("0118", "0229", "0007"),
    ("0113", "0006", "0098"),
    ("0009", "0123", "0109"),
    ("0004", "0121", "0025"),
    ("0016", "0118", "0006"),
    ("0113", "0009", "0007"),
    ("0025", "0109", "0016"),
    ("0006", "0118", "0113"),
]


class Source:
    """A GIF as a function of time."""

    def __init__(self, path):
        self.frames, self.ends, self.seconds = [], [], 0
        with Image.open(path) as gif:
            for frame in ImageSequence.Iterator(gif):
                self.frames.append(frame.convert("RGB"))
                self.seconds += (frame.info.get("duration") or 100) / 1000  # browsers show such frames for 0.1 s
                self.ends.append(self.seconds)

    def at(self, t):
        return next((f for f, end in zip(self.frames, self.ends, strict=True) if t < end - 1e-6), self.frames[-1])


def fetch(root, name, cache):
    urls = {Path(x["url"]).stem.removeprefix("naiwa_"): x["url"]
            for x in json.loads((root / "bench/frontend-v1/source-index.json").read_text(encoding="utf-8"))}
    path = cache / f"{name}.gif"
    if not path.is_file():
        repo, revision, file = urls[name].split("/", 2)
        url = f"https://cdn.jsdelivr.net/gh/{repo}/NaiLoong@{revision}/{file}"
        request = urllib.request.Request(url, headers={"User-Agent": "nai-wai-bench"})
        path.write_bytes(urllib.request.urlopen(request, timeout=90).read())
    return Source(path)


def fry(image, seed):
    """Shrink to 28 pixels, add grain, and save as a low-quality JPEG three times."""
    scale = 28 / min(image.size)
    small = image.resize([round(v * scale) for v in image.size], Image.Resampling.BILINEAR)
    rng = random.Random(seed)
    grain = Image.new("L", small.size)
    grain.putdata([min(255, max(0, round(rng.gauss(128, 14)))) for _ in range(small.width * small.height)])
    small = ImageChops.add(small, grain.convert("RGB"), offset=-128)
    for _ in range(3):
        buffer = io.BytesIO()
        small.save(buffer, "JPEG", quality=12)
        small = Image.open(buffer).convert("RGB")
    return small.resize(image.size, Image.Resampling.BICUBIC)


def card(size, text):
    image = Image.new("RGB", size, "black")
    ImageDraw.Draw(image).text((size[0] / 2, size[1] / 2), text, font=ImageFont.load_default(min(size) // 3),
                               fill="white", anchor="mm")
    return image


def distance(a, b):
    small = [i.resize((60, 60), Image.Resampling.BILINEAR) for i in (a, b)]
    return sum(ImageStat.Stat(ImageChops.difference(*small)).mean)


def restore(pieces, first=None):
    """The order and reversed slots with the smoothest joins, and its lead over the runner-up in average joins.

    Playing a whole film backwards joins equally well. Without a known `first` slot the result can therefore be the
    mirror of the key, and the mirror does not count as a runner-up."""
    n = len(pieces)
    states = [(i, back) for i in range(n) for back in (False, True)]
    ends = {(i, back): pieces[i][::-1 if back else 1] for i, back in states}
    cost = {(a, b): distance(ends[a][-1], ends[b][0]) for a in states for b in states if a[0] != b[0]}
    mirror = lambda path: tuple((i, not back) for i, back in reversed(path))
    best = []  # the two smoothest arrangements

    def extend(path, total):
        if len(best) == 2 and total >= best[1][0]:
            return
        if len(path) == n:
            if first is not None or all(mirror(path) != other for _, other in best):
                best[:] = sorted([*best, (total, path)])[:2]
            return
        for state in states:
            if all(state[0] != i for i, _ in path):
                extend((*path, state), total + cost[path[-1], state])

    for state in states:
        if first in (None, state[0]):
            extend((state,), 0)
    (total, path), (second, _) = best
    order, back = "".join(LETTERS[i] for i, _ in path), "".join(sorted(LETTERS[i] for i, b in path if b))
    return (order, back), (second - total) / (total / (n - 1))


def mirrored(order, back):
    return order[::-1], "".join(sorted(set(order) - set(back)))


def recut(source, count, rng, seed, fried):
    """Cut a clip into equal pieces, shuffle them, and play some backwards.

    A key and its mirror are equally likely, so the way the puzzle was drawn does not hint at the direction."""
    width, height = (v // 2 * 2 for v in source.frames[0].size)
    order = list(range(count))
    while any(abs(b - a) == 1 for a, b in zip(order, order[1:])):
        rng.shuffle(order)
    back = set(rng.sample(range(count), rng.randint(1, count - 1)))
    length = source.seconds / count
    pieces = []
    for slot, index in enumerate(order):
        start = index * length + TRIM
        piece = [source.at(start + i / FPS).crop((0, 0, width, height)) for i in range(round((length - 2 * TRIM) * FPS))]
        if fried:
            piece = [fry(f, f"{seed}/{slot}/{i}") for i, f in enumerate(piece)]
        pieces.append(piece[::-1] if slot in back else piece)
    return pieces, {"order": "".join(LETTERS[order.index(i)] for i in range(count)),
                    "reversed": "".join(LETTERS[s] for s in sorted(back))}


def rejoins(pieces, key, fried):
    """Whether the smoothest joins give the key."""
    order, back = key["order"], key["reversed"]
    if fried:  # the prompt names the first piece, because the degraded action may not show which way time runs
        found, lead = restore(pieces, LETTERS.index(order[0]))
        return found == (order, back) and lead >= LEAD
    return restore(pieces)[0] in ((order, back), mirrored(order, back))


def canon(sources, rng, seed, fried):
    """Copies of one dance per round, each LAG frames later than the one before, in shuffled positions."""
    rounds, key = [], {}
    for number, source in enumerate(sources, 1):
        side = min(source.frames[0].size)
        square = lambda f: f.crop(((f.width - side) // 2, (f.height - side) // 2, (f.width + side) // 2,
                                   (f.height + side) // 2)).resize((CELL, CELL), Image.Resampling.LANCZOS)
        order = rng.sample(range(DANCERS), DANCERS)
        for draw in range(100):
            begin, sheets = rng.random() * source.seconds, []
            for i in range(3 * FPS):
                sheet = Image.new("RGB", (3 * CELL, DANCERS // 3 * CELL))
                for late, c in enumerate(order):
                    cell = square(source.at((begin + (i - late * LAG) / FPS) % source.seconds))
                    sheet.paste(fry(cell, f"{seed}/{number}/{draw}/{i}/{c}") if fried else cell, (c % 3 * CELL, c // 3 * CELL))
                sheets.append(sheet)
                if i >= LAG and not follows(sheets[i - LAG], sheet, order, GAP + ENCODING):
                    break
            else:
                break
        else:
            raise ValueError(f"round {number}: the dancers cannot be told apart for three seconds")
        rounds.append(sheets)
        key[str(number)] = "".join(str(c + 1) for c in order)
    return rounds, key


def follows(before, after, order, gap=GAP):
    """Whether two frames LAG apart are enough to see who follows whom."""
    then, now = ([sheet.crop((c % 3 * CELL, c // 3 * CELL, (c % 3 + 1) * CELL, (c // 3 + 1) * CELL)) for c in order]
                 for sheet in (before, after))
    apart = [[distance(pose, other) for other in now] for pose in then]
    own = [apart[a].pop(a + 1) for a in range(len(order) - 1)]  # every dancer but the last has a follower
    # Without the second test, a rotated order could look as good when the picture is degraded.
    return all(min(others) - match >= gap for others, match in zip(apart, own)) and min(apart[-1]) > max(gap, *own)


def decode(path, size):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True, timeout=300).stdout
    step = size[0] * size[1] * 3
    return [Image.frombytes("RGB", size, raw[i:i + step]) for i in range(0, len(raw), step)]


def encode(path, frames):
    width, height = frames[0].size
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
                    "-r", str(FPS), "-i", "-", "-map_metadata", "-1", "-c:v", "libx264", "-threads", "1", "-crf", "27",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)],
                   input=b"".join(f.tobytes() for f in frames), check=True, timeout=300)


def build(out, cache):
    root = find_root()
    for directory in (out, cache):
        directory.mkdir(parents=True, exist_ok=True)
    plan = [("recut", (name,), n) for name, n in RECUT.items()] + [("fried", (name,), n) for name, n in FRIED.items()]
    plan += [("canon", names, 0) for names in CANON]
    cases = []
    for number, (project, names, count) in enumerate(plan, 1):
        path, fried = out / f"{number:03}.mp4", project == "fried" or number > 20
        sources = [fetch(root, name, cache) for name in names]
        for attempt in range(20):
            seed = f"naiwa-v2/{path.stem}/{attempt}"
            rng = random.Random(seed)
            parts, answers = (canon(sources, rng, seed, fried) if project == "canon"
                              else recut(sources[0], count, rng, seed, fried))
            size, reel, ranges = parts[0][0].size, [], []
            for name, part in zip(sorted(answers) if project == "canon" else LETTERS, parts):
                reel += [card(size, name)] * CARD
                ranges.append((len(reel), len(reel) + len(part)))
                reel += part
            encode(path, reel)
            shown = decode(path, size)
            parts = [shown[a:b] for a, b in ranges]
            if (all(follows(*pair, [int(c) - 1 for c in order]) for sheets, order in zip(parts, answers.values())
                    for pair in zip(sheets, sheets[LAG:])) if project == "canon" else rejoins(parts, answers, fried)):
                break
        else:
            raise ValueError(f"{path.name}: no edit could be solved from its pixels")
        # The times of each part's first and last frame, rounded up so that asking for them returns those frames.
        spans = [[math.ceil(i * 100 / FPS) / 100 for i in (a, b - 1)] for a, b in ranges]
        cases.append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "project": project,
                      "sources": list(names), "spans": spans, "answers": answers})
        print(path.name, project, *names, answers, f"attempt {attempt}", flush=True)
    (out / "cases.json").write_text(json.dumps(cases, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, help="keep downloaded GIFs here")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temporary:
        build(args.out, args.cache or Path(temporary))
