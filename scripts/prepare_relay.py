"""Draw the original Star relay fixture offline with the pinned Pillow data extra."""

import argparse
import hashlib
import io
import json
from math import cos, pi, sin, tau
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / "bench" / "frontend-relay-v1"
W, H = 400, 240
STEP_MS, DURATION_MS = 50, 18_000
AA = 3
INK, LIGHT = "#442641", "#fff7cb"


def tween(t, keys):
    """Ease between adjacent poses. Flight and jumping use their own ballistic paths."""
    for left, right in zip(keys, keys[1:]):
        if t <= right[0]:
            u = (t - left[0]) / (right[0] - left[0])
            k = u * u * (3 - 2 * u)
            return tuple(a + k * (b - a) for a, b in zip(left[1:], right[1:]))
    return keys[-1][1:]


def hop(t, start, end, height):
    u = (t - start) / (end - start)
    return max(0, height * 4 * u * (1 - u))


# Time, frog and rabbit x, their vertical scales, star x and y before jumps.
POSES = [
    (0,    96, 306, 1,    1,    145, 130),
    (1,    88, 302, .82,  1,    129, 157),
    (1.3, 108, 302, 1.07, 1,    164, 105),
    (2,   103, 302, 1,    1.04, 204, 105),
    (2.7, 103, 296, 1,    1.07, 242, 105),
    (3,   103, 305, 1,    .84,  265, 144),
    (3.6, 103, 308, 1,    1,    262, 127),
    (4,   103, 314, 1,    .84,  268, 146),
    (4.3, 104, 310, 1,    1,    260, 130),
    (5,   113, 284, 1.04, 1,    234, 130),
    (5.7, 115, 258, 1,    1,    208, 130),
    (6,   115, 254, 1,    .85,  214, 151),
    (6.4, 115, 267, .92,  1,    214, 126),
    (7,   111, 275, .82,  1,    184, 178),
    (7.8,  96, 283, .87,  1,    146, 126),
    (8,    88, 286, .83,  1,    124, 151),
    (8.5,  87, 290, 1,    1,    134, 120),
    (9,    76, 303, .83,  1,    111, 156),
    (9.3,  97, 303, 1.07, 1,    151, 102),
    (10,   96, 303, 1,    1,    200, 102),
    (10.7, 96, 301, 1,    1.06, 246, 102),
    (11,   96, 310, 1,    .84,  272, 144),
    (11.4, 96, 307, 1,    1,    260, 130),
    (12,  122, 279, 1,    1,    229, 130),
    (12.6,145, 255, 1,    1,    200, 128),
    (13,  145, 255, .8,   .8,   200, 154),
    (13.4,145, 255, 1.08, 1.08, 200, 102),
    (14,  143, 257, 1,    1,    200, 102),
    (15,  117, 283, 1,    1,    187, 102),
    (15.8, 96, 304, 1.07, 1,    150, 102),
    (16,   91, 304, .83,  1,    130, 146),
    (16.5, 96, 306, 1,    .9,   145, 130),
    (17,   96, 306, 1,    1,    145, 130),
    (17.6, 96, 306, .9,   .9,   145, 139),
    (18,   96, 306, 1,    1,    145, 130),
]

# Time, camera center, magnification. The pan follows the hand-offs.
CAMERA = [
    (0, 200, 120, 1), (1, 178, 131, 1.1), (2, 200, 108, 1.02),
    (3.5, 238, 128, 1.21), (5, 220, 109, 1.14), (6, 215, 132, 1.2),
    (7, 191, 143, 1.28), (8.5, 163, 122, 1.2), (10, 200, 100, 1),
    (11, 226, 130, 1.09), (13, 200, 126, 1.37), (14.5, 200, 94, 1.05),
    (16, 182, 123, 1.09), (17, 200, 110, 1), (18, 200, 120, 1),
]


class Canvas:
    """Draw in world coordinates. A depth of zero fixes a layer to the screen."""

    def __init__(self, t):
        self.image = Image.new("RGB", (W * AA, H * AA))
        self.draw = ImageDraw.Draw(self.image)
        self.camera = tween(t, CAMERA)
        self.layer(0)

    def layer(self, depth):
        x, y, z = self.camera
        self.zoom = AA * (1 + depth * (z - 1))
        self.ox = W * AA / 2 - (W / 2 + depth * (x - W / 2)) * self.zoom
        self.oy = H * AA / 2 - (H / 2 + depth * (y - H / 2)) * self.zoom

    def point(self, x, y):
        return round(self.ox + x * self.zoom), round(self.oy + y * self.zoom)

    def oval(self, x, y, rx, ry, color, edge=None, width=2):
        self.draw.ellipse([self.point(x - rx, y - ry), self.point(x + rx, y + ry)],
                          fill=color, outline=edge, width=round(width * self.zoom))

    def poly(self, points, color):
        self.draw.polygon([self.point(*p) for p in points], color)

    def line(self, points, color, width=1):
        self.draw.line([self.point(*p) for p in points], color, round(width * self.zoom), joint="curve")

    def stroke(self, points, color, width):
        self.line(points, color, width)
        for x, y in points:
            self.oval(x, y, width / 2, width / 2, color)

    def sparkle(self, x, y, radius, color):
        self.poly([(x + radius * k * cos(i * pi / 4), y + radius * k * sin(i * pi / 4))
                   for i, k in enumerate([1, .28] * 4)], color)


def landscape(c, t):
    phase = tau * t / 18
    for y in range(160):
        r, g, b = tween(y, [(0, 113, 92, 172), (68, 246, 142, 147), (142, 255, 211, 132)])
        c.line([(0, y), (400, y)], (round(r), round(g), round(b)), 2)
    c.layer(.22)
    for i in range(24):
        c.sparkle((i * 107) % 430 - 15, 8 + (i * 43) % 71, 2 + sin(phase * 4 + i), LIGHT)
    for r, color in [(47, "#ffb587"), (40, "#ffd48e"), (34, LIGHT)]:
        c.oval(200, 116, r, r, color)
    for x, y, w in [(7, 74, 46), (112, 50, 25), (275, 80, 28), (370, 43, 44)]:
        x += 10 * sin(phase + y)
        for dx, dy, r in [(-.4, -.1, .39), (0, -.25, .46), (.5, 0, .33), (0, .05, 1)]:
            c.oval(x + dx * w, y + dy * w, r * w, min(r * .8, .15 if r == 1 else 1) * w, "#ffd0ad")
        c.stroke([(x - w, y + .17 * w), (x + .8 * w, y + .17 * w)], "#ffe7af", 2)
    for depth, color, height in [(.4, "#bd718f", 35), (.56, "#785688", 21)]:
        c.layer(depth)
        for i in range(-1, 10):
            x = 50 * i + height
            c.oval(x, 148, 50, height * (.7 + .27 * cos(i * 2)), color)
    c.layer(.65)
    c.poly([(-100, 140), (500, 140), (500, 240), (-100, 240)], "#795f96")
    for i in range(7):
        x = 200 + 9 * sin(phase * 4 + i)
        c.stroke([(x - 40 + i * 3, 141 + i * 5), (x + 40 - i * 3, 141 + i * 5)], "#ffaf92", 4)
    for i in range(52):
        x, y = (i * 73) % 460 - 30 + 6 * sin(phase * 3 + i), 143 + (i * 13) % 36
        c.stroke([(x, y), (x + 3 + i % 11, y)], "#ffdbac" if abs(x - 200) < 50 else "#c68da7", 1.4)


def pier(c):
    c.layer(1)
    c.poly([(-100, 174), (500, 174), (500, 300), (-100, 300)], "#ac5462")
    for i in range(-7, 8):
        x = 200 + i * 40
        c.poly([(x, 175), (x + 38, 175), (1.45 * (x + 38) - 90, 220),
                (1.45 * x - 90, 220)], "#e48b69" if i % 2 else "#f99f73")
        c.oval(200 + (x - 195) * 1.38, 215, 1.7, 1, "#ad5562")
    c.line([(-100, 175), (500, 175)], "#ffd889", 3)
    c.line([(-100, 220), (500, 220)], "#ffcd85", 4)
    c.line([(-100, 228), (500, 228)], "#803f57", 4)
    for x in (18, 382):
        c.stroke([(x, 124), (x, 189)], INK, 19)
        c.stroke([(x, 124), (x, 189)], "#8d4557", 14)
        for y in (145, 150, 155):
            c.stroke([(x - 9, y), (x + 9, y)], "#e89b6d", 4)
        c.oval(x, 106, 14, 20, "#ff665b", INK, 2.4)
        c.oval(x, 106, 8, 17, "#ffaf50")
        c.sparkle(x, 106, 7, LIGHT)
        for y in (88, 124):
            c.stroke([(x - 7, y), (x + 7, y)], INK, 5)


def character(c, t, x, lift, scale, star, frog):
    """Local coordinates face the other player. The near paw follows the star."""
    d = 1 if frog else -1
    y = 193 - lift
    skin, shade = ("#ffcc35", "#ee782c") if frog else ("#67dbe1", "#308cbf")
    scarf = "#097b90" if frog else "#eb3d4d"
    bob = sin(tau * t) * 1.5
    head = y - 69 * scale + bob
    wave = sin(tau * t * 2)
    c.oval(x, 194, 44 - lift * .35, 6 - lift * .06, "#aa505a")
    for side in (-1, 1):
        c.oval(x + side * 18, y - 4 - (lift * .14 if side == d else 0), 15, 7, shade, INK, 2.5)
    # Scarf tails and far arm.
    c.poly([(x - d * 22, head + 16), (x - d * 56, head + 19 + wave * 4),
            (x - d * 47, head + 26), (x - d * 55, head + 33), (x - d * 19, head + 31)], scarf)
    raise_arm = max(hop(t, 1, 3, 1), hop(t, 9, 11, 1), hop(t, 13, 16, 1), hop(t, 16, 18, 1))
    if not frog:
        # Keep waving across the seam as the celebration becomes a new round.
        until_start = min(t, 18 - t)
        if until_start < 2:
            raise_arm = max(raise_arm, (1 + cos(pi * until_start / 2)) / 2)
    outer = [(x - d * 22, head + 29), (x - d * (39 + 9 * raise_arm), head + 39 - raise_arm * (57 + 5 * wave))]
    c.stroke(outer, INK, 20)
    c.stroke(outer, skin, 15)
    c.oval(x, y - 34 * scale, 35, 33 * scale, shade, INK, 2.7)
    c.oval(x, y - 38 * scale, 32, 28 * scale, skin)
    c.oval(x + d * 5, y - 26 * scale, 23, 20 * scale, LIGHT)
    c.stroke([(x - 23, head + 22), (x, head + 27), (x + 23, head + 22)], INK, 14)
    c.stroke([(x - 23, head + 22), (x, head + 27), (x + 23, head + 22)], scarf, 10)
    if not frog:
        for side in (-1, 1):
            tip = (x + side * (23 + wave * 3) - lift * .22, head - (55 + 5 * side) * scale)
            ear = [(x + side * 14, head - 16), tip]
            c.stroke(ear, INK, 22)
            c.stroke(ear, skin, 17)
            c.stroke(ear, "#ff9c97", 8)
    c.oval(x, head, 42, 29, skin, INK, 2.7)
    if frog:
        for side in (-1, 1):
            c.oval(x + side * 21, head - 20, 17, 17, skin, INK, 2.7)
        c.oval(x, head - 6, 36, 20, skin)
    else:
        c.oval(x + d * 5, head + 10, 29, 16, LIGHT)
        c.oval(x + d * 5, head + 2, 4, 2.8, INK)
    laughing = 16.3 < t < 17.7
    blink = laughing or (t + (.47 if frog else 0)) % 3 < .12
    for side in (-1, 1):
        ex, ey = x + side * (21 if frog else 17) + d * 3, head - (16 if frog else 5)
        c.oval(x + side * 28, head + 7, 7, 4, "#ff8c78")
        if blink:
            c.stroke([(ex - 5, ey), (ex, ey - 4), (ex + 5, ey)], INK, 2.5)
        else:
            c.oval(ex, ey, 9, 11, "#fff9dd")
            ex += max(-3, min(3, (star[0] - ex) / 22))
            ey += max(-3, min(3, (star[1] - ey) / 17))
            c.oval(ex, ey, 6, 8, INK)
            c.oval(ex - 1, ey - 3, 2, 2, "white")
    mx = x + d * 5
    if laughing or raise_arm > .5:
        c.oval(mx, head + 11, 10, 8, INK)
        c.oval(mx, head + 14, 6, 3, "#ff7781")
    else:
        c.stroke([(mx - 7, head + 8), (mx - 4, head + 11), (mx, head + 12),
                  (mx + 4, head + 11), (mx + 7, head + 8)], INK, 2.3)
    hand_x = x + d * min(54, max(23, d * (star[0] - x) - 8))
    hand_y = max(head - 16, min(y - 19, star[1] + 7))
    arm = [(x + d * 22, head + 34), (x + d * 36, head + 40), (hand_x, hand_y)]
    c.stroke(arm, INK, 21)
    c.stroke(arm, skin, 16)
    c.oval(hand_x - 2, hand_y - 3, 3, 2, LIGHT)


def draw_frame(t):
    t %= DURATION_MS / 1000
    c = Canvas(t)
    landscape(c, t)
    pier(c)
    fx, bx, fs, bs, x, y = tween(t, POSES)
    jump = hop(t, 4.3, 5.7, 38)
    cheer = hop(t, 16.5, 17.5, 27)
    y -= jump + cheer
    angle = .18 * sin(t * pi)
    # Horizontal velocity stays constant through the low pass's single bounce.
    for start, end, left, right, rise in [(1.3, 2.7, 164, 242, 68), (6.4, 7.8, 214, 146, 0),
                                          (9.3, 10.7, 151, 246, 76), (13.4, 15.8, 200, 150, 82)]:
        if start <= t <= end:
            u = (t - start) / (end - start)
            x = left + (right - left) * u
            y -= hop(t, start, end, rise)
            angle += tau * u
    character(c, t, fx, cheer, fs, (x, y), True)
    character(c, t, bx, jump + cheer, bs, (x, y), False)
    for radius, color in [(17, INK), (14, "#ff5948"), (11, "#ffdf37")]:
        points = [(x + radius * k * sin(angle + i * pi / 5), y - radius * k * cos(angle + i * pi / 5))
                  for i, k in enumerate([1, .58] * 5)]
        c.poly(points, color)
        c.stroke(points + points[:1], color, 4)
    c.sparkle(x - 1, y - 1, 4, LIGHT)
    for i in range(5):
        a = i * tau / 5 + t * pi / 3
        r = 25 + hop(t, 13.6, 15.6, 26)
        c.sparkle(x + r * sin(a), y - r * cos(a), 3 + 2 * cos(3 * a), LIGHT)
    c.layer(1.3)
    for direction in (-1, 1):
        for i in range(13):
            x = 200 + direction * (117 + 11 * i)
            c.oval(x, 263 - i * 2, 19, 29 + 8 * sin(i * 7), "#443155")
            c.stroke([(x, 257 - i * 2), (x - direction * 8, 241 - i * 2)], "#74436c", 5)
    return c.image.resize((W, H), Image.Resampling.LANCZOS)


def gif(images, delay):
    output = io.BytesIO()
    images[0].save(output, "GIF", save_all=True, append_images=images[1:], duration=delay, loop=0, optimize=False)
    return output.getvalue()


def generate():
    # One palette across the whole loop avoids per-frame quantization flicker.
    sheet = Image.new("RGB", (W, H * 6))
    for i, t in enumerate((0, 2, 5, 7, 13, 14.5)):
        sheet.paste(draw_frame(t), (0, H * i))
    palette = sheet.quantize(colors=256)
    sequence = [draw_frame(ms / 1000).quantize(palette=palette, dither=Image.Dither.NONE)
                for ms in range(0, DURATION_MS, STEP_MS)]
    reference = gif(sequence, STEP_MS)
    files = {"reference.gif": reference}
    frames = []
    with Image.open(io.BytesIO(reference)) as source:
        for i, ms in enumerate(range(0, DURATION_MS, 500)):
            source.seek(ms // STEP_MS)
            image = source.convert("RGB")
            path = f"frame_{i:02d}.png"
            output = io.BytesIO()
            image.save(output, "PNG", compress_level=9)
            files[path] = output.getvalue()
            frames.append({"file": path, "timestamp_ms": ms, "sha256": hashlib.sha256(files[path]).hexdigest()})
    # Preserve the same palette indices. Requantizing RGB can change visible pixels.
    files["input.gif"] = gif(sequence[::1000 // STEP_MS], 1000)
    manifest = {"title": "Star relay at sunset", "width": W, "height": H, "duration_ms": DURATION_MS,
                "sha256": hashlib.sha256(reference).hexdigest(),
                "input_sha256": hashlib.sha256(files["input.gif"]).hexdigest(), "frames": frames}
    files["frames.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true", help="regenerate GIFs, PNGs and manifest")
    mode.add_argument("--check", action="store_true", help="compare regenerated bytes with the committed fixture")
    args = parser.parse_args()
    if args.prepare:
        ROOT.mkdir(parents=True, exist_ok=True)
    for name, data in generate().items():
        path = ROOT / name
        if args.prepare:
            path.write_bytes(data)
        elif not path.is_file() or path.read_bytes() != data:
            parser.error(f"{path} differs from the generated fixture")
    print("Star relay fixture prepared" if args.prepare else "Star relay fixture verified")


if __name__ == "__main__":
    main()
