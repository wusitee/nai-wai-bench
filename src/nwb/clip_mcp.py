"""Stdlib-only stdio MCP server that lets any vision model watch one clip frame by frame.

Exposes `view_frames(times)`, which returns the PNG frames shown at those times under a fixed frame budget. Every
returned frame counts, including repeats. Calls are appended to `audit.jsonl`, which holds the only count, so a
restarted or second server shares the budget. Requires `ffmpeg` and `ffprobe`.
"""

import argparse
import base64
import json
import math
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from nwb import __version__
from nwb.frontend_render import _lock, _unlock

SERVER = "clip"
TOOL = "view_frames"
PROTOCOL = "clip-frames-v2"  # part of the collection settings; change it when the tool's behaviour changes
PNG = b"\x89PNG\r\n\x1a\n"


class Clip:
    def __init__(self, path: Path, budget: int, audit: Path):
        self.path, self.budget, self.audit = path, budget, audit
        probe = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-of", "json",
             "-show_entries", "stream=width,height,r_frame_rate,nb_read_frames", str(path)], timeout=60))["streams"][0]
        self.size = f"{probe['width']}x{probe['height']}"
        self.rate = float(Fraction(probe["r_frame_rate"]))
        self.count = int(probe["nb_read_frames"])
        self.seconds = self.count / self.rate

    def schema(self) -> dict:
        return {
            "name": TOOL,
            "description": (
                f"View frames of the attached clip ({self.size}, {self.seconds:.2f} seconds, {self.rate:g} fps, no sound). "
                "Returns the frame shown at each given time as a PNG with its timestamp. "
                f"You may view {self.budget} frames in total, across all calls; viewing a frame again counts again. "
                "A call that asks for more than what is left returns only the first ones."),
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
            "inputSchema": {
                "type": "object", "required": ["times"], "additionalProperties": False,
                "properties": {"times": {"type": "array", "minItems": 1, "items": {"type": "number"},
                                         "description": f"seconds from the start, each from 0 to {self.seconds:.2f}"}}},
        }

    def view(self, times) -> list[dict]:
        if not isinstance(times, list) or not times:
            raise ValueError("times must be a list of numbers")
        wanted = [min(self.count - 1, max(0, int(float(t) * self.rate + 1e-6))) for t in times]
        text = lambda value: {"type": "text", "text": value}
        # Another server of the same session must not count the budget while this one is using it.
        with self.audit.with_suffix(".lock").open("a") as lock:
            _lock(lock)
            try:
                left = self.budget - sum(len(view["frames"]) for view in views(self.audit))
                wanted = wanted[:max(0, left)]
                if not wanted:
                    return [text("No frames left. Answer now.")]
                pictures = self._decode(sorted(set(wanted)))
                # Rounded up, so that asking for a returned time gives the same frame.
                shown = [math.ceil(i * 1000 / self.rate - 1e-6) / 1000 for i in wanted]
                with self.audit.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"times": times, "frames": shown}) + "\n")
            finally:
                _unlock(lock)
        content = []
        for i, moment in zip(wanted, shown):
            content += [text(f"Frame at {moment:.3f} s"),
                        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(pictures[i]).decode()}]
        return [*content, text(f"{left - len(wanted)} frames left.")]

    def _decode(self, numbers: list[int]) -> dict[int, bytes]:
        chosen = "+".join(f"eq(n\\,{i})" for i in numbers)
        raw = subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", str(self.path), "-vf", f"select={chosen}", "-fps_mode", "passthrough",
             "-f", "image2pipe", "-c:v", "png", "-"], timeout=60)
        pictures = [PNG + part for part in raw.split(PNG)[1:]]
        if len(pictures) != len(numbers):
            raise ValueError("could not decode every frame")
        return dict(zip(numbers, pictures))


def views(audit: Path) -> list[dict]:
    """Every answered call: the requested times and the times of the returned frames."""
    return [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()] if audit.is_file() else []


def reply(clip: Clip, method: str, params: dict) -> dict:
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER, "version": __version__}}
    if method == "tools/list":
        return {"tools": [clip.schema()]}
    if method == "tools/call":
        try:
            if params.get("name") != TOOL:
                raise ValueError("unknown tool")
            return {"content": clip.view(**params.get("arguments") or {})}
        except (TypeError, ValueError, OverflowError, OSError, subprocess.SubprocessError) as exc:
            # Exception text can carry the clip's location.
            return {"content": [{"type": "text", "text": f"error: {type(exc).__name__}"}], "isError": True}
    return {}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clip", type=Path, required=True)
    parser.add_argument("--budget", type=int, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    clip = Clip(args.clip, args.budget, args.audit)
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("id") is not None:
            result = reply(clip, message.get("method"), message.get("params") or {})
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)


if __name__ == "__main__":
    main()
