"""Sandboxed rendering and runtime gates for 2D SVG frontend samples.

Model-generated HTML is untrusted. Each sample renders in its own subprocess running headless Chromium
(Playwright) with its OS sandbox, software rendering (SwiftShader, so pixels do not depend on the host
GPU), and a dead proxy. The page is served from memory at a reserved origin; every request except the page
itself is aborted and fails the sample. Pages never see file:// URLs. The parent kills the subprocess when
it exceeds its time budget, which also fails the sample.
"""

import argparse
import errno
import hashlib
import io
import json
import os
import random
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from nwb.util import read_json, write_json

ORIGIN = "http://nwb.invalid"
RENDER_TIMEOUT = 180  # seconds for one sample, including browser start
STEP_TIMEOUT_MS = 20_000
PREVIEW_FPS = 12
DIFF_LEVEL = 8  # a pixel differs when any channel differs by more than this
DETERMINISM_LIMIT = 0.001  # share of differing pixels allowed when the same time is rendered again
LOOP_LIMIT = 0.01  # between t = 0 and t = D
MOTION_MIN = 0.005  # some keyframe must differ from t = 0 by more than this
VIEW_FOV = 35  # shared with frontend_blender so its harness ID stays unchanged

def _kill_tree_nt(proc: subprocess.Popen) -> None:
    """Kill the renderer and its browser processes on Windows, falling back to proc.kill()."""
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    try:
        proc.kill()  # in case taskkill is unavailable or failed
    except OSError:
        pass


if os.name == "nt":
    import msvcrt

    # The renderer runs in its own process group so a console Ctrl+C does not reach it directly.
    _SUBPROCESS_OPTIONS = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}

    def _lock(file) -> None:
        """Block until this process holds the lock file's first byte."""
        file.seek(0)
        while True:
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                time.sleep(0.5)

    def _unlock(file) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

    _kill_tree = _kill_tree_nt
else:
    import fcntl

    _SUBPROCESS_OPTIONS = {"start_new_session": True}

    def _lock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_EX)

    def _unlock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)

    def _kill_tree(proc: subprocess.Popen) -> None:
        """Kill the renderer's session, which includes its browser processes."""
        os.killpg(proc.pid, signal.SIGKILL)

# Runs before any page script, in every frame. Calls to forbidden APIs are reported through a console.debug
# captured here, so a page cannot erase the evidence.
FORBIDDEN_TAG = "__nwb_forbidden__ "
INIT_SCRIPT = """
(() => {
  const debug = console.debug.bind(console), report = name => debug('%(tag)s' + name);
  const record = (name, result) => function () { report(name); return result; };
  for (const name of ['setTimeout', 'setInterval', 'requestAnimationFrame', 'requestIdleCallback'])
    window[name] = record(name, 0);
  window.fetch = function () { report('fetch'); return new Promise(() => {}); };
  for (const name of ['XMLHttpRequest', 'WebSocket', 'EventSource', 'Worker', 'SharedWorker', 'RTCPeerConnection',
                      'Image', 'createImageBitmap'])
    window[name] = function () { report(name); throw new TypeError(name + ' is not available'); };
  if (navigator.sendBeacon) navigator.sendBeacon = record('sendBeacon', false);
  URL.createObjectURL = record('URL.createObjectURL', '');
})();
""" % {"tag": FORBIDDEN_TAG}

# Elements that could show raster or external content. The live DOM is read through the DevTools protocol,
# which page scripts cannot intercept and which includes closed shadow roots; author shadow roots fail too.
FORBIDDEN_ELEMENTS = {"img", "image", "picture", "iframe", "frame", "object", "embed", "video", "audio", "source",
                      "track", "foreignobject", "canvas", "link", "base", "portal"}


def dom_problems(cdp) -> set[str]:
    found, stack = set(), [cdp.send("DOM.getDocument", {"depth": -1, "pierce": True})["root"]]
    while stack:
        node = stack.pop()
        name = (node.get("localName") or "").lower()
        if node.get("nodeType") == 1 and (name in FORBIDDEN_ELEMENTS
                                          or (name == "meta" and "http-equiv" in node.get("attributes", [])[::2])):
            found.add(name)
        shadows = node.get("shadowRoots", [])
        if any(r.get("shadowRootType") != "user-agent" for r in shadows):
            found.add("shadow root")
        stack += node.get("children", []) + shadows + ([node["contentDocument"]] if "contentDocument" in node else [])
    return found


SEEK_2D = """t => {
  for (const a of document.getAnimations()) { a.pause(); a.currentTime = t; }
  for (const s of document.querySelectorAll('svg')) { s.pauseAnimations(); s.setCurrentTime(t / 1000); }
}"""

INSPECT_2D = """() => ({
  animations: document.getAnimations().length,
  smil: document.querySelectorAll('animate, animateTransform, animateMotion, set').length,
  scripted: typeof window.nwb?.render === 'function',
})"""


def _image_modules():
    try:
        from PIL import Image, ImageChops
    except ImportError as exc:
        raise ValueError("frontend rendering requires the 'frontend' extra: uv sync --extra frontend") from exc
    return Image, ImageChops


def harness_id() -> str:
    """Identifies the 2D rendering harness code; changing it re-renders every 2D sample."""
    # Hash LF line endings so a CRLF checkout (Git's autocrlf on Windows) gets the same ID.
    digest = hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


def diff_fraction(a: bytes, b: bytes) -> float:
    Image, ImageChops = _image_modules()
    x, y = Image.open(io.BytesIO(a)).convert("RGB"), Image.open(io.BytesIO(b)).convert("RGB")
    if x.size != y.size:
        return 1.0
    r, g, bl = ImageChops.difference(x, y).split()
    histogram = ImageChops.lighter(ImageChops.lighter(r, g), bl).histogram()
    return sum(histogram[DIFF_LEVEL + 1:]) / (x.width * x.height)


def page_document(html: str, head: str = "") -> str:
    """The served page: the model's document with a margin reset."""
    inject = head + "<style>html,body{margin:0;padding:0;overflow:hidden;background:#fff}</style>"
    for tag in (r"<head\b[^>]*>", r"<html\b[^>]*>"):
        if m := re.search(tag, html, re.I):
            return html[:m.end()] + inject + html[m.end():]
    return inject + html


def render_page(html: str, kind: str, width: int, height: int, duration_ms: int, timestamps: list[int],
                out_dir: Path) -> dict:
    """Render one 2D SVG sample in this process and return its runtime gates and evidence."""
    from playwright.sync_api import Error as PlaywrightError, sync_playwright

    if not kind.startswith("2d-"):
        raise ValueError(f"unsupported web kind: {kind!r}")
    animated = kind.split("-")[1] in ("s2", "s3")
    times = timestamps if animated else [0]
    document = page_document(html).encode()
    # The CSP blocks every image, font, frame, and connection; scripts may only be inline.
    csp = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
           "script-src 'unsafe-inline' 'unsafe-eval'")
    gates, errors, blocked, forbidden, elements = [], [], [], [], set()
    timing = {"declarative": False, "scripted": False}
    evidence: dict = {"frames": []}
    out_dir.mkdir(parents=True, exist_ok=True)

    def route(r):
        url = r.request.url
        if url == f"{ORIGIN}/index.html":
            return r.fulfill(status=200, body=document, headers={"Content-Type": "text/html; charset=utf-8",
                                                                  "Content-Security-Policy": csp})
        blocked.append(url[:200])
        return r.abort()

    def console(m):
        if m.text.startswith(FORBIDDEN_TAG):
            forbidden.append(m.text.removeprefix(FORBIDDEN_TAG)[:100])
        elif m.type == "error":
            errors.append(f"console.error: {m.text}"[:500])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, chromium_sandbox=True, proxy={"server": "http://127.0.0.1:9"},
                                    # Software rendering keeps 2D SVG pixels GPU-independent; main-thread animation keeps seeks exact.
                                    args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-threaded-animation",
                                          "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
        context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                      service_workers="block", accept_downloads=False)
        context.route("**/*", route)
        context.route_web_socket("**/*", lambda ws: (blocked.append(ws.url[:200]), ws.close()))
        context.add_init_script(INIT_SCRIPT)
        page = context.new_page()
        page.set_default_timeout(STEP_TIMEOUT_MS)
        page.on("pageerror", lambda e: errors.append(f"uncaught: {e}"[:500]))
        page.on("console", console)
        cdp = context.new_cdp_session(page)

        def inspect() -> None:
            """Checks repeated after every render, since a page can change itself while rendering."""
            elements.update(dom_problems(cdp))
            info = page.evaluate(INSPECT_2D)
            timing["declarative"] |= bool(info["animations"] or info["smil"])
            timing["scripted"] |= info["scripted"]

        def shot() -> bytes:
            try:
                return page.screenshot(type="png", animations="allow", caret="initial")
            except PlaywrightError as e:
                # Chromium on Windows occasionally fails the first capture after load; capturing has no
                # side effects on the paused page, so one retry cannot change the result.
                if "Unable to capture screenshot" not in str(e):
                    raise
                return page.screenshot(type="png", animations="allow", caret="initial")

        def render_at(t: int) -> bytes:
            draw(t)
            inspect()
            return shot()

        try:
            page.goto(f"{ORIGIN}/index.html", wait_until="load")
            inspect()
            if not animated:
                draw = lambda t: None  # noqa: E731
                evidence["mode"] = "static"
            elif timing["declarative"] == timing["scripted"]:
                draw = None  # both or neither; reported below
            elif timing["declarative"]:
                draw = lambda t: page.evaluate(SEEK_2D, t)  # noqa: E731
                evidence["mode"] = "declarative"
            else:
                draw = lambda t: page.evaluate("t => window.nwb.render(t)", t)  # noqa: E731
                evidence["mode"] = "render(t)"
            if draw is not None:
                render_at(times[0])  # warm-up: the first seek after load can reach the compositor one frame late
                shots = []
                for i, t in enumerate(times):
                    shots.append(render_at(t))
                    (out_dir / f"frame_{i:02d}.png").write_bytes(shots[-1])
                    evidence["frames"].append({"file": f"frame_{i:02d}.png", "t": t})
                # Every time again, in a fixed shuffled order, so state carried between calls shows up.
                order = list(range(len(times)))
                random.Random(len(times)).shuffle(order)
                repeat = {times[i]: diff_fraction(shots[i], render_at(times[i])) for i in order}
                checks = {"determinism_diff": max(repeat.values())}
                if animated:
                    loop = {t: diff_fraction(shots[i], render_at(t + duration_ms)) for i, t in enumerate(times)}
                    checks["loop_diff"] = max(loop.values())
                    checks["motion_diff"] = max(diff_fraction(shots[0], s) for s in shots[1:])
                    step = 1000 / PREVIEW_FPS
                    previews = [render_at(round(k * step)) for k in range(int(duration_ms // step) or 1)]
                    _save_gif(previews, out_dir / "preview.gif", round(step))
                    evidence["preview"] = "preview.gif"
                evidence["checks"] = checks
                if checks["determinism_diff"] > DETERMINISM_LIMIT:
                    t = max(repeat, key=repeat.get)
                    gates.append(f"non-deterministic: rendering t={t} again changed {repeat[t]:.1%} of pixels")
                if animated and checks["loop_diff"] > LOOP_LIMIT:
                    t = max(loop, key=loop.get)
                    gates.append(f"does not loop: t={t} and t={t + duration_ms} differ in {loop[t]:.1%} of pixels")
                if animated and checks["motion_diff"] <= MOTION_MIN:
                    gates.append("static animation: no keyframe differs from t=0")
            else:
                (out_dir / "failed.png").write_bytes(shot())
                evidence["failed_screenshot"] = "failed.png"
        except PlaywrightError as e:
            gates.append(f"render failed: {str(e).splitlines()[0][:300]}")
        finally:
            context.close()
            browser.close()
    if not animated and (timing["declarative"] or timing["scripted"]):
        gates.append("animation in a static task")
    elif animated and timing["declarative"] and timing["scripted"]:
        gates.append("uses both declarative animation and window.nwb.render")
    elif animated and not timing["declarative"] and not timing["scripted"]:
        gates.append("no animation: neither declarative animation nor window.nwb.render")
    if elements:
        gates.append(f"forbidden elements: {', '.join(sorted(elements))}")
    if forbidden:
        gates.append(f"forbidden API calls: {', '.join(sorted(set(forbidden)))}")
    if blocked:
        gates.append(f"network requests: {', '.join(blocked[:5])}")
    if errors:
        gates.append(f"page errors: {errors[0]}")
    return {"gates": gates, "errors": errors[:20], "blocked": blocked[:20], "forbidden": sorted(set(forbidden)),
            "elements": sorted(elements), "timing": timing, **evidence}


def _save_gif(frames: list[bytes], path: Path, duration: int) -> None:
    Image, _ = _image_modules()
    images = [Image.open(io.BytesIO(f)).convert("RGB") for f in frames]
    images[0].save(path, save_all=True, append_images=images[1:], duration=duration, loop=0)


def render_current(record: dict, render_dir: Path) -> dict | None:
    """The render of exactly this sample with the current harness, or None."""
    path = render_dir / "render.json"
    if not path.is_file():
        return None
    render = read_json(path)
    if render.get("html_sha256") != record.get("html_sha256") or render.get("harness") != harness_id():
        return None
    # An interrupted re-render can leave render.json behind without the images it lists.
    files = [e["file"] for e in render.get("frames", []) + render.get("views", [])]
    files += [render[k] for k in ("preview", "failed_screenshot") if render.get(k)]
    if not all((render_dir / f).is_file() for f in files):
        return None
    return render


def render_sample(record: dict, timestamps: list[int], render_dir: Path) -> dict:
    """Render in a killable subprocess and write render.json."""
    started = time.monotonic()
    base = {"html_sha256": record.get("html_sha256"), "harness": harness_id(), "kind": record["kind"]}
    if record.get("html") is None:
        result = {"gates": ["no html to render"]}
    else:
        render_dir.mkdir(parents=True, exist_ok=True)
        for old in [*render_dir.glob("*.png"), *render_dir.glob("*.gif")]:
            old.unlink()
        job = render_dir / "job.json"
        write_json(job, {"html": record["html"], "kind": record["kind"], "width": record["width"],
                         "height": record["height"], "duration_ms": record["duration_ms"], "timestamps": timestamps})
        # UTF-8 both ways, so gates quoting page content survive non-UTF-8 locale code pages.
        proc = subprocess.Popen([sys.executable, "-m", "nwb.frontend_render", str(job)],
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8", errors="replace", **_SUBPROCESS_OPTIONS)
        try:
            stdout, stderr = proc.communicate(timeout=RENDER_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            result = {"gates": [f"render timed out after {RENDER_TIMEOUT}s"]}
        else:
            if proc.returncode == 0:
                result = json.loads(stdout.strip().splitlines()[-1])
            else:
                raise RuntimeError(f"renderer exited {proc.returncode}: {stderr.strip()[-800:]}")
        job.unlink(missing_ok=True)
    (render_dir / "page.html").parent.mkdir(parents=True, exist_ok=True)
    if record.get("html") is not None:
        (render_dir / "page.html").write_text(record["html"], encoding="utf-8")
    render = {**base, **result, "seconds": round(time.monotonic() - started, 1)}
    write_json(render_dir / "render.json", render)
    return render


def render_all(corpus, run_dir: Path, force: bool = False, only: set[Path] | None = None) -> tuple[int, int]:
    """Render samples without a current render (all, or those in `only`). Renders are serialized across
    processes by a lock in the run directory, and each sample is checked again under the lock."""
    from nwb.frontend import is_animated, samples

    todo = [(p, r) for p, r in samples(run_dir) if (only is None or p in only)
            and (force or render_current(r, p.with_suffix("")) is None)]
    print(f"rendering {len(todo)} samples", file=sys.stderr)
    failed = 0
    lock_path = run_dir / "frontend" / ".render.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        for n, (path, record) in enumerate(todo, 1):
            _lock(lock)
            try:
                if not force and render_current(record, path.with_suffix("")) is not None:
                    status = "rendered by another process"
                else:
                    task = corpus.task(record["task"])
                    timestamps = [f.timestamp_ms for f in task.frames] if is_animated(record["kind"]) else [0]
                    try:
                        render = render_sample(record, timestamps, path.with_suffix(""))
                        status = "ok" if not render["gates"] else "GATES " + "; ".join(render["gates"])[:300]
                    except (RuntimeError, ValueError, OSError) as e:
                        failed += 1
                        status = f"ERROR {e}"[:300]
            finally:
                _unlock(lock)
            print(f"[{n}/{len(todo)}] render {path.relative_to(run_dir).with_suffix('')} {status}", file=sys.stderr)
    return len(todo) - failed, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render one frontend sample job (internal).")
    parser.add_argument("job", type=Path)
    args = parser.parse_args(argv)
    job = read_json(args.job)
    result = render_page(job["html"], job["kind"], job["width"], job["height"], job["duration_ms"],
                         job["timestamps"], args.job.parent)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
