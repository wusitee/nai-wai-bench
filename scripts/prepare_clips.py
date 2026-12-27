"""Build the Naiwa v2 clips from pinned community GIFs, using Pillow and FFmpeg.

Every key follows from the edit. The script also solves each clip from its pixels alone and keeps
only edits where that solution agrees with the key."""

import argparse
import hashlib
import io
import json
import random
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageSequence, ImageStat

from nwb.config import find_root

FPS = 15
CARD = 9  # frames of black title card before every piece or round
TRIM = 0.12  # seconds removed on both sides of every cut
LAG = 2 / FPS
CELL = 140
LETTERS = "ABCDEFGH"
# Source GIF: number of pieces.
RECUT = {"0228": 7, "0192": 6, "0157": 6, "0043": 6, "0227": 5, "0003": 7, "0014": 7, "0096": 5}
FRIED = {"0117": 7, "0107": 7, "0115": 5, "0017": 5, "0111": 6, "0030": 5, "0114": 5, "0015": 5}
# How far the second-best arrangement of a degraded clip must be behind, in average joins.
LEAD = 0.25
# Six rounds each. Clips from 021 on are degraded.
OFFBEAT = [
    ("0118", "0045", "0113", "0026", "0048", "0229"),
    ("0097", "0010", "0104", "0124", "0045", "0118"),
    ("0048", "0026", "0109", "0113", "0097", "0010"),
    ("0229", "0118", "0104", "0045", "0124", "0109"),
    ("0113", "0048", "0118", "0010", "0026", "0045"),
    ("0104", "0097", "0229", "0109", "0048", "0118"),
    ("0010", "0124", "0045", "0104", "0113", "0026"),
    ("0109", "0229", "0097", "0118", "0104", "0048"),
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


def recut(source, count, seed, fried):
    """Cut a clip into pieces, shuffle them, and play some backwards."""
    rng = random.Random(seed)
    width, height = (v // 2 * 2 for v in source.frames[0].size)
    order = list(range(count))
    while any(b - a == 1 for a, b in zip(order, order[1:])):
        rng.shuffle(order)
    back = set(rng.sample(range(count), rng.randint(1, count // 2)))
    length = source.seconds / count
    reel, pieces, spans = [], [], []
    for slot, index in enumerate(order):
        start = index * length + (TRIM if index else 0)
        end = (index + 1) * length - (TRIM if index < count - 1 else 0)
        piece = [source.at(start + i / FPS).crop((0, 0, width, height)) for i in range(round((end - start) * FPS))]
        if fried:
            piece = [fry(f, f"{seed}/{slot}/{i}") for i, f in enumerate(piece)]
        if slot in back:
            piece.reverse()
        reel += [card((width, height), LETTERS[slot])] * CARD
        spans.append([round(len(reel) / FPS, 2), round((len(reel) + len(piece)) / FPS, 2)])
        reel += piece
        pieces.append(piece)
    key = ("".join(LETTERS[order.index(i)] for i in range(count)), "".join(LETTERS[s] for s in sorted(back)))
    if fried:  # the prompt names the first piece, because the degraded action may not show which way time runs
        found, lead = restore(pieces, order.index(0))
        solved = found == key and lead >= LEAD
    else:
        solved = restore(pieces)[0] in (key, mirrored(*key))
    return solved, reel, spans, dict(zip(("order", "reversed"), key, strict=True))


def offbeat(sources, seed, fried):
    """Nine synchronized copies per round, one of them late."""
    rng = random.Random(seed)
    size = (3 * CELL, 3 * CELL)
    solved, reel, spans, key = True, [], [], {}
    for number, source in enumerate(sources, 1):
        side = min(source.frames[0].size)
        square = lambda f: f.crop(((f.width - side) // 2, (f.height - side) // 2, (f.width + side) // 2,
                                   (f.height + side) // 2)).resize((CELL, CELL), Image.Resampling.LANCZOS)
        late, begin = rng.randrange(9), rng.random() * source.seconds
        reel += [card(size, str(number))] * CARD
        spans.append([round(len(reel) / FPS, 2), round(len(reel) / FPS + 3, 2)])
        apart = [0.0] * 9
        for i in range(3 * FPS):
            t = begin + i / FPS
            on, off = (square(source.at(v % source.seconds)) for v in (t, t - LAG))
            cells = [off if c == late else on for c in range(9)]
            if fried:
                cells = [fry(f, f"{seed}/{number}/{i}/{c}") for c, f in enumerate(cells)]
            sheet = Image.new("RGB", size)
            for c, f in enumerate(cells):
                sheet.paste(f, (c % 3 * CELL, c // 3 * CELL))
                apart[c] += distance(f, cells[(c + 1) % 9]) + distance(f, cells[(c + 4) % 9])
            reel.append(sheet)
        # Both comparison partners differ from the late cell; other cells meet it at most once.
        solved &= max(range(9), key=apart.__getitem__) == late
        key[str(number)] = str(late + 1)
    return solved, reel, spans, key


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
    plan += [("offbeat", names, 0) for names in OFFBEAT]
    cases = []
    for number, (project, names, count) in enumerate(plan, 1):
        path = out / f"{number:03}.mp4"
        sources = [fetch(root, name, cache) for name in names]
        for attempt in range(20):
            seed = f"naiwa-v2/{path.stem}/{attempt}"
            solved, reel, spans, answers = (offbeat(sources, seed, number > 20) if project == "offbeat"
                                            else recut(sources[0], count, seed, project == "fried"))
            if solved:
                break
        else:
            raise ValueError(f"{path.name}: no edit could be solved from its pixels")
        encode(path, reel)
        cases.append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "project": project,
                      "sources": list(names), "spans": spans, "answers": answers})
        print(path.name, project, *names, answers, f"attempt {attempt}")
    (out / "cases.json").write_text(json.dumps(cases, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, help="keep downloaded GIFs here")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temporary:
        build(args.out, args.cache or Path(temporary))
