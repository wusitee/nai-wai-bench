"""Offline pixel-based fidelity diagnostics for chronological frontend renders."""

import io
import math
from statistics import mean


def _frame(data: bytes, size: tuple[int, int] | None):
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "WEBP")) as source:
            if source.width * source.height > 1_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError("expected a single frontend frame of at most one megapixel")
            if size is not None and source.size != size:
                raise ValueError(f"frontend frame dimensions differ: {source.size}, expected {size}")
            image = Image.new("RGB", source.size, "white")
            rgba = source.convert("RGBA")
            image.paste(rgba, mask=rgba)
            return image
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid frontend frame, expected PNG or WebP") from exc


def _overlap(maps) -> float:
    """Normalized L1 similarity between signed RGB differences."""
    from PIL import ImageChops, ImageStat

    def mass(image):
        return sum(ImageStat.Stat(image).sum)

    # Pillow clips subtraction at zero. Comparing each sign separately preserves
    # polarity without clipping, including opposite changes at the same pixel.
    error = total = 0
    for (a, b), (prev_a, prev_b) in maps:
        for x, y in ((ImageChops.subtract(a, prev_a), ImageChops.subtract(b, prev_b)),
                     (ImageChops.subtract(prev_a, a), ImageChops.subtract(prev_b, b))):
            error += mass(ImageChops.difference(x, y))
            total += mass(x) + mass(y)
    return 100 * (1 - error / total) if total else 100.0


def compare(reference: list[bytes], rendered: list[bytes], *, interleaved: bool = False) -> dict:
    """Compare same-sized stills or paired keyframes. All scores are on a 0–100 scale."""
    if not reference or len(reference) != len(rendered):
        raise ValueError("expected equal, nonempty frontend frame sequences")
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageStat
    except ImportError as exc:
        raise ValueError("frontend scoring requires Pillow: uv sync --extra data") from exc

    size = None
    colors, structures, frames, motion_frames = [], [], [], []
    for source, result in zip(reference, rendered):
        a = _frame(source, size)
        size = a.size
        b = _frame(result, size)
        a, b = [image.resize((64, 64), Image.Resampling.BILINEAR) for image in (a, b)]
        error = ImageStat.Stat(ImageChops.difference(a, b)).sum2
        color = 100 * (1 - math.sqrt(mean(error) / (a.width * a.height)) / 255)
        # A difference of Gaussians detects edges without requiring exact pixel alignment.
        fine = [image.filter(ImageFilter.GaussianBlur(1.25)) for image in (a, b)]
        coarse = [image.filter(ImageFilter.GaussianBlur(2.5)) for image in (a, b)]
        structure = _overlap([(fine, coarse)])
        colors.append(color)
        structures.append(structure)
        frames.append(math.sqrt(color * structure))
        if len(reference) > 1:
            small = [image.resize((24, 24), Image.Resampling.BILINEAR) for image in (a, b)]
            motion_frames.append([image.filter(ImageFilter.GaussianBlur(0.75)) for image in small])

    appearance = mean(frames)
    # The first difference compares frame zero with the last frame of the loop.
    motion = None
    if motion_frames:
        changes = list(zip(motion_frames, motion_frames[-1:] + motion_frames[:-1]))
        if interleaved:
            # Require motion on both sides of the withheld poses. A slideshow that holds
            # each anchor until the next one matches only one half of the transitions.
            motion = math.sqrt(_overlap(changes[::2]) * _overlap(changes[1::2]))
        else:
            motion = _overlap(changes)
    return {"appearance": appearance, "motion": motion, "color": mean(colors), "structure": mean(structures),
            "score": math.sqrt(appearance * motion) if motion is not None else appearance, "frames": frames}
