"""Fail-closed two-phase sandboxed Blender rendering, static AST gating, and parent verification.

Model-authored Blender Python (`scene.py`) is untrusted. Both Phase 1 (building `scene.blend` from
`scene.py`) and Phase 2 (loading `scene.blend` with `--disable-autoexec`, running data/3D gates, and
rendering Cycles frames) execute inside a fail-closed bubblewrap (`bwrap`) sandbox with minimal
read-only runtime mounts, `--unshare-all`, `--hostname nwb-sandbox`, `--clearenv`, bounded `--tmpfs`,
cgroup `MemoryMax=8G` and `TasksMax=256` via `systemd-run --user`, `RLIMIT_FSIZE`, `RLIMIT_CORE=0`,
CPU thread cap, bounded host stdio tail readers, writable-dir size watchdog, and hard timeout with
process-group SIGKILL. Phase 3 runs in the parent process to strictly verify the expected manifest,
regular non-symlink PNGs of exact `W x H`, pixel diffs in Pillow, `preview.gif`, and `render.json`.
"""

import ast
import functools
import glob
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: module stays importable so web runs and pytest collection work cleanly
    fcntl = None

try:
    import resource
except ImportError:
    resource = None

from nwb.frontend_render import (
    DETERMINISM_LIMIT,
    DIFF_LEVEL,
    LOOP_LIMIT,
    MOTION_MIN,
    VIEW_FOV,
    diff_fraction,
)
from nwb.util import read_json, write_json

MAX_KB = 256
BUILD_TIMEOUT = 120
RENDER_TIMEOUT = 600
PREVIEW_TIMEOUT = 120
MCP_TOOL_TIMEOUT_SEC = BUILD_TIMEOUT + PREVIEW_TIMEOUT + 60
FINAL_SAMPLES = 32
PREVIEW_GIF_SAMPLES = 8
AGENT_PREVIEW_SAMPLES = 12
PREVIEW_FPS = 12
MEMORY_MAX = "8G"
TASKS_MAX = 256
TMPFS_BYTES = 256 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_JOB_DIR_BYTES = 384 * 1024 * 1024
MAX_JOB_DIR_FILES = 256
# The trusted long render writes 36 poses twice, four views, two checks, 216 previews and a manifest.
MAX_LONG_RENDER_FILES = 320
MAX_BLEND_BYTES = 256 * 1024 * 1024
MAX_META_JSON_BYTES = 1024 * 1024
MAX_STDIO_TAIL = 65536
BLENDER_THREADS = min(8, os.cpu_count() or 4)
MIN_DEPTH_RATIO = 0.3
MIN_PCA_THICKNESS_RATIO = 0.10
MIN_CHAR_TRIANGLES = 12
MAX_IMAGE_DIM = 64

# Pinned Blender major.minor series stated in prompts so patch upgrades (5.3.0 -> 5.3.1) do not change
# prompt_sha256 and silently re-collect paid samples.
BLENDER_PROMPT_VERSION = "5.3"

VIEWS = ("side", "back", "three_quarter", "top")
PNG_NAME = re.compile(r"^[a-z0-9_]+\.png$")
SCRIPTS_DIR = Path(__file__).resolve().parent / "blender_scripts"

BLENDER_MCP_SERVER = "nwb_blender"
BLENDER_MCP_TOOLS = ("read_scene", "write_scene", "edit_scene", "render_preview")
DEFAULT_BUDGET = {
    "max_tool_calls": 40,
    "max_previews": 12,
    "max_blender_seconds": 300,
}
DEFAULT_MAX_TURNS = 50
SUPPORTED_AGENT_BACKENDS = ("claude", "codex", "acp", "pi")

# Stable agent settings dict included in `model_settings` (never temp paths, interpreter paths, or Blender version).
BLENDER_AGENT_SETTINGS = {
    "protocol": "mcp",
    "server": BLENDER_MCP_SERVER,
    "tools": list(BLENDER_MCP_TOOLS),
    "budget": dict(DEFAULT_BUDGET),
    "max_turns": DEFAULT_MAX_TURNS,
}

VALID_DEVICES = ("auto", "cpu", "cuda", "optix")

# Policy values baked into `blender_harness_id()`. Dynamically probed host GPU availability stays in
# `render.json` provenance rather than the harness ID so host GPU/driver changes do not invalidate renders.
RENDER_POLICY = {
    "engine": "CYCLES",
    "view_transform": "Standard",
    "final_samples": FINAL_SAMPLES,
    "preview_gif_samples": PREVIEW_GIF_SAMPLES,
    "preview_fps": PREVIEW_FPS,
    "diff_level": DIFF_LEVEL,
    "determinism_limit": DETERMINISM_LIMIT,
    "loop_limit": LOOP_LIMIT,
    "motion_min": MOTION_MIN,
    "view_fov": VIEW_FOV,
    "min_depth_ratio": MIN_DEPTH_RATIO,
    "min_pca_thickness_ratio": MIN_PCA_THICKNESS_RATIO,
    "min_char_triangles": MIN_CHAR_TRIANGLES,
    "max_image_dim": MAX_IMAGE_DIM,
}

ALLOWED_IMPORTS = frozenset({
    "array",
    "bisect",
    "bl_math",
    "bmesh",
    "bpy",
    "bpy_extras",
    "cmath",
    "collections",
    "colorsys",
    "copy",
    "dataclasses",
    "decimal",
    "enum",
    "fractions",
    "functools",
    "heapq",
    "itertools",
    "json",
    "math",
    "mathutils",
    "numbers",
    "numpy",
    "operator",
    "random",
    "re",
    "statistics",
    "struct",
    "typing",
})
FORBIDDEN_CALL_NAMES = frozenset({"open", "__import__", "eval", "exec", "compile", "breakpoint"})
FORBIDDEN_ATTR_CHAINS = frozenset({
    "bpy.ops.wm.append",
    "bpy.ops.wm.link",
    "bpy.ops.wm.open_mainfile",
    "bpy.ops.wm.save_as_mainfile",
    "bpy.ops.wm.save_mainfile",
    "bpy.ops.image.open",
    "bpy.ops.font.open",
    "bpy.ops.movieclip.open",
    "bpy.ops.sound.open",
    "bpy.ops.sound.open_mono",
    "bpy.data.images.load",
    "bpy.data.libraries.load",
    "bpy.data.fonts.load",
    "bpy.data.sounds.load",
    "bpy.data.movieclips.load",
})


@dataclass(frozen=True)
class BlenderInfo:
    executable: str
    bwrap: str
    version_string: str
    build_hash: str
    compute_device: str = "CPU"
    gpu_devices: tuple[str, ...] = ()


def requested_device(override: str | None = None) -> str:
    """Cycles compute backend requested via override or NWB_BLENDER_DEVICE ('auto', 'cpu', 'cuda', 'optix')."""
    dev = (override if override is not None else os.environ.get("NWB_BLENDER_DEVICE", "auto")).strip().lower() or "auto"
    if dev not in VALID_DEVICES:
        raise ValueError(f"invalid NWB_BLENDER_DEVICE {dev!r}; choose from: {', '.join(VALID_DEVICES)}")
    return dev


def _image_module():
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Blender rendering requires Pillow: uv sync --extra data") from exc
    return Image


def _attr_chain(node: ast.AST) -> str | None:
    parts = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def static_gates_blender(script: str | None, kind: str = "blender-s1") -> list[str]:
    """Fast, readable advisory AST checks on `scene.py` (the bwrap sandbox and Phase 2 data gates are
    the security boundary). Empty list passes."""
    if script is None or not script.strip():
        return ["no scene.py script"]
    failures: list[str] = []
    if len(script.encode("utf-8")) > MAX_KB * 1024:
        failures.append(f"larger than {MAX_KB} KB")
    try:
        tree = ast.parse(script, filename="scene.py")
    except SyntaxError as exc:
        failures.append(f"syntax error: {exc.msg} (line {exc.lineno})")
        return failures

    bad_imports: set[str] = set()
    bad_calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in ALLOWED_IMPORTS:
                    bad_imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                bad_imports.add("." * node.level + (node.module or ""))
            elif node.module:
                top = node.module.split(".", 1)[0]
                if top not in ALLOWED_IMPORTS:
                    bad_imports.add(node.module)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                bad_calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                chain = _attr_chain(node.func)
                if chain:
                    if chain in FORBIDDEN_ATTR_CHAINS:
                        bad_calls.add(chain)
                    elif chain.startswith("bpy.ops.import_"):
                        bad_calls.add(chain)
                    elif chain.startswith("bpy.ops.wm.") and chain.endswith("_import"):
                        bad_calls.add(chain)

    if bad_imports:
        failures.append(f"disallowed imports: {', '.join(sorted(bad_imports))}")
    if bad_calls:
        failures.append(f"disallowed loader/dynamic calls: {', '.join(sorted(bad_calls))}")
    return failures


_OPT_MOUNTS_CACHE: dict[str, tuple[str, ...]] = {}
_SYSTEMD_SCOPE_CACHE: dict[str, bool] = {}


def _deadline_timeout(default_sec: float, deadline: float | None, phase: str) -> float:
    if deadline is None:
        return default_sec
    rem = deadline - time.monotonic()
    if rem <= 0.5:
        raise TimeoutError(f"render budget exhausted during {phase}")
    return min(default_sec, rem)


def _discover_opt_mounts(blender_exe: str, *, deadline: float | None = None) -> tuple[str, ...]:
    """Discover minimal read-only `/opt/<subdir>` paths needed by Blender (e.g. ROCm/oneAPI libs on Arch
    or `/opt/blender` tarball installs). Never mounts `/home`, `/tmp`, `/var`, `/etc`, or the repo."""
    resolved = Path(blender_exe).resolve()
    key = str(resolved)
    if key in _OPT_MOUNTS_CACHE:
        return _OPT_MOUNTS_CACHE[key]
    mounts: set[str] = set()
    parts = resolved.parts
    if len(parts) >= 3 and parts[1] == "opt":
        mounts.add(f"/opt/{parts[2]}")
    probe_timeout = _deadline_timeout(15.0, deadline, "mount discovery")
    timed_out = False
    try:
        out = subprocess.run(["ldd", str(resolved)], capture_output=True, text=True, timeout=probe_timeout)
        for line in out.stdout.splitlines():
            m = re.search(r"=>\s+(/\S+)", line)
            if not m:
                continue
            lib_path = Path(m.group(1))
            lparts = lib_path.parts
            if len(lparts) >= 3 and lparts[1] == "opt":
                mounts.add(f"/opt/{lparts[2]}")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        if deadline is not None:
            raise TimeoutError("render budget exhausted during mount discovery") from exc
    except OSError:
        pass
    result = tuple(sorted(p for p in mounts if os.path.isdir(p)))
    if not timed_out:
        _OPT_MOUNTS_CACHE[key] = result
    return result


def _systemd_scope_available(*, deadline: float | None = None) -> bool:
    """Check whether `systemd-run --user --scope` with MemoryMax, MemorySwapMax=0, OOMPolicy=kill, and TasksMax works."""
    if "ok" in _SYSTEMD_SCOPE_CACHE:
        return _SYSTEMD_SCOPE_CACHE["ok"]
    if shutil.which("systemd-run") is None:
        _SYSTEMD_SCOPE_CACHE["ok"] = False
        return False
    probe_timeout = _deadline_timeout(10.0, deadline, "cgroup check")
    try:
        res = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet",
             "-p", f"MemoryMax={MEMORY_MAX}", "-p", "MemorySwapMax=0",
             "-p", "OOMPolicy=kill", "-p", f"TasksMax={TASKS_MAX}",
             "--", "true"],
            capture_output=True, text=True, timeout=probe_timeout,
        )
        ok = res.returncode == 0
        _SYSTEMD_SCOPE_CACHE["ok"] = ok
        return ok
    except subprocess.TimeoutExpired as exc:
        if deadline is not None:
            raise TimeoutError("render budget exhausted during cgroup check") from exc
        return False
    except OSError:
        _SYSTEMD_SCOPE_CACHE["ok"] = False
        return False


_systemd_scope_available.cache_clear = _SYSTEMD_SCOPE_CACHE.clear


def _sandbox_host_env(use_systemd: bool) -> dict[str, str]:
    """Minimal environment for spawning `bwrap` (never forwards API keys or OAuth tokens)."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if use_systemd:
        for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


def _gpu_device_binds() -> list[str]:
    """Minimal NVIDIA compute nodes and PCI/module sysfs mounts for trusted Phase 2 GPU rendering only."""
    args: list[str] = []
    candidates = [
        "/dev/nvidiactl",
        "/dev/nvidia-uvm",
        *sorted(glob.glob("/dev/nvidia[0-9]*")),
        *sorted(glob.glob("/dev/nvidia-caps/*")),
    ]
    for path in candidates:
        if os.path.exists(path) and not os.path.isdir(path):
            args += ["--dev-bind", path, path]
    if args:
        if os.path.isdir("/opt/cuda"):
            args += ["--ro-bind", "/opt/cuda", "/opt/cuda"]
        if os.path.isdir("/sys/bus/pci"):
            args += ["--ro-bind", "/sys/bus/pci", "/sys/bus/pci"]
        for pci_root in sorted(glob.glob("/sys/devices/pci*")):
            if os.path.isdir(pci_root):
                args += ["--ro-bind", pci_root, pci_root]
        # CUDA's cuInit() reads NVIDIA kernel-module metadata under /sys/module/nvidia*.
        for mod_dir in sorted(glob.glob("/sys/module/nvidia*")):
            if os.path.isdir(mod_dir):
                args += ["--ro-bind", mod_dir, mod_dir]
    return args


def _build_bwrap_cmd(
    bwrap_exe: str,
    blender_exe: str,
    *,
    binds: list[tuple[str, str, bool]],
    chdir: str,
    blender_args: list[str],
    allow_gpu: bool = False,
    require_cgroup: bool = True,
    use_systemd: bool | None = None,
    deadline: float | None = None,
) -> tuple[list[str], bool]:
    """Construct a fail-closed bubblewrap command line wrapping Blender.

    `binds` is a list of `(host_path, sandbox_path, writable)`.
    `allow_gpu` is ONLY enabled for trusted Phase 2 rendering (never Phase 1 untrusted `scene.py`).
    """
    if not bwrap_exe or not os.path.isfile(bwrap_exe):
        raise ValueError("bwrap (bubblewrap) is required for sandboxed Blender execution")
    if not blender_exe or not os.path.isfile(blender_exe):
        raise ValueError("blender executable not found")

    if use_systemd is None:
        use_systemd = _systemd_scope_available(deadline=deadline) if deadline is not None else _systemd_scope_available()
    if require_cgroup and not use_systemd and os.environ.get("NWB_BLENDER_ALLOW_NO_CGROUP") != "1":
        raise ValueError(
            "systemd-run --user --scope (for cgroup MemoryMax/TasksMax enforcement) is unavailable; "
            "ensure a user systemd session (XDG_RUNTIME_DIR) is active or set NWB_BLENDER_ALLOW_NO_CGROUP=1"
        )

    resolved_blender = str(Path(blender_exe).resolve())
    cmd: list[str] = [bwrap_exe, "--ro-bind", "/usr", "/usr"]

    for link_path in ("/bin", "/lib", "/lib64"):
        if os.path.islink(link_path):
            cmd += ["--symlink", os.readlink(link_path), link_path]
        elif os.path.isdir(link_path):
            cmd += ["--ro-bind", link_path, link_path]

    cmd += ["--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache"]

    opt_mounts = _discover_opt_mounts(resolved_blender, deadline=deadline) if deadline is not None else _discover_opt_mounts(resolved_blender)
    for opt_dir in opt_mounts:
        cmd += ["--ro-bind", opt_dir, opt_dir]

    cmd += [
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(TMPFS_BYTES), "--tmpfs", "/tmp",
        "--ro-bind", str(SCRIPTS_DIR), "/harness",
    ]
    if allow_gpu:
        cmd += _gpu_device_binds()

    for host_path, sandbox_path, writable in binds:
        cmd += ["--bind" if writable else "--ro-bind", str(host_path), sandbox_path]

    cmd += [
        "--unshare-all",
        "--hostname", "nwb-sandbox",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PATH", "/usr/bin",
        "--chdir", chdir,
        resolved_blender,
        *blender_args,
    ]

    if use_systemd:
        cmd = [
            "systemd-run", "--user", "--scope", "--quiet",
            "-p", f"MemoryMax={MEMORY_MAX}",
            "-p", "MemorySwapMax=0",
            "-p", "OOMPolicy=kill",
            "-p", f"TasksMax={TASKS_MAX}",
            "--", *cmd,
        ]
    return cmd, use_systemd


def _rlimit_preexec():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _drain_tail(stream, limit: int, out: list[bytes]) -> None:
    """Drain a pipe into a bounded tail buffer so noisy untrusted output cannot OOM the parent."""
    buf = bytearray()
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > limit * 2:
                del buf[: len(buf) - limit]
    except (OSError, ValueError):
        pass
    finally:
        if len(buf) > limit:
            del buf[: len(buf) - limit]
        out.append(bytes(buf))
        try:
            stream.close()
        except OSError:
            pass


def _dir_quota_exceeded(watch_dir: Path, max_bytes: int, max_entries: int) -> str | None:
    """Bounded O(max_entries) traversal counting all directory entries (files, dirs, symlinks) and bytes."""
    total_bytes = 0
    total_entries = 0
    stack = [str(watch_dir)]
    try:
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        total_entries += 1
                        if total_entries > max_entries:
                            return f"writable sandbox directory exceeded {max_entries} entries"
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total_bytes += st.st_size
                            if total_bytes > max_bytes:
                                return f"writable sandbox directory exceeded {max_bytes // (1024 * 1024)} MB"
            except OSError:
                continue
    except OSError:
        return None
    return None


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _run_sandboxed(
    cmd: list[str],
    *,
    timeout: float,
    use_systemd: bool,
    watch_dir: Path | None = None,
    max_entries: int = MAX_JOB_DIR_FILES,
) -> tuple[int, str, str, bool, str | None]:
    """Run a sandboxed command with `RLIMIT_FSIZE`, `RLIMIT_CORE=0`, bounded stdio tail buffers,
    writable-dir quota watchdog, and SIGKILL on timeout or quota breach.

    Returns `(returncode, stdout_tail, stderr_tail, timed_out, quota_error)`.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_sandbox_host_env(use_systemd),
        start_new_session=True,
        preexec_fn=_rlimit_preexec,
    )
    out_buf: list[bytes] = []
    err_buf: list[bytes] = []
    t_out = threading.Thread(target=_drain_tail, args=(proc.stdout, MAX_STDIO_TAIL, out_buf), daemon=True)
    t_err = threading.Thread(target=_drain_tail, args=(proc.stderr, MAX_STDIO_TAIL, err_buf), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(0.5, float(timeout))
    timed_out = False
    quota_err: str | None = None
    while proc.poll() is None:
        if watch_dir is not None:
            quota_err = _dir_quota_exceeded(watch_dir, MAX_JOB_DIR_BYTES, max_entries)
            if quota_err is not None:
                _kill_group(proc)
                break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            _kill_group(proc)
            break
        try:
            proc.wait(timeout=min(0.25, remaining))
            break
        except subprocess.TimeoutExpired:
            continue

    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.wait(timeout=5)
    t_out.join(timeout=5)
    t_err.join(timeout=5)
    stdout = (out_buf[0] if out_buf else b"").decode("utf-8", errors="replace")
    stderr = (err_buf[0] if err_buf else b"").decode("utf-8", errors="replace")
    rc = proc.returncode if proc.returncode is not None else -9
    return rc, stdout, stderr, timed_out, quota_err


def _probe_cycles_device(
    bwrap_exe: str, blender_exe: str, req: str, *, deadline: float | None = None,
) -> tuple[str, tuple[str, ...], bool]:
    """Verify Cycles OPTIX/CUDA GPU rendering with a tiny trusted render inside the Phase 2 bwrap sandbox."""
    if req == "cpu":
        return "CPU", (), False
    if not glob.glob("/dev/nvidia[0-9]*"):
        if req != "auto":
            raise ValueError(f"NWB_BLENDER_DEVICE={req!r} requested, but no /dev/nvidia* devices exist")
        return "CPU", (), False
    probe_expr = (
        "import bpy, json\n"
        "s = bpy.context.scene\n"
        "s.render.engine = 'CYCLES'\n"
        "s.cycles.samples = 1\n"
        "s.cycles.use_denoising = False\n"
        "s.render.resolution_x = 16; s.render.resolution_y = 16; s.render.resolution_percentage = 100\n"
        "s.render.filepath = '/tmp/probe.png'\n"
        "prefs = bpy.context.preferences.addons['cycles'].preferences\n"
        f"cands = ('OPTIX', 'CUDA') if {req!r} == 'auto' else ({req.upper()!r},)\n"
        "found = ('CPU', [])\n"
        "for b in cands:\n"
        "  try:\n"
        "    prefs.compute_device_type = b; prefs.get_devices()\n"
        "    devs = [d.name for d in prefs.devices if d.type == b]\n"
        "    if not devs: continue\n"
        "    for d in prefs.devices: d.use = (d.type == b)\n"
        "    s.cycles.device = 'GPU'\n"
        "    bpy.ops.render.render(write_still=True)\n"
        "    found = (b, devs); break\n"
        "  except Exception:\n"
        "    continue\n"
        "print('NWB_DEVICE:' + json.dumps(list(found)))\n"
    )
    cmd, use_systemd = _build_bwrap_cmd(
        bwrap_exe,
        blender_exe,
        binds=[],
        chdir="/tmp",
        blender_args=["-b", "--factory-startup", "--offline-mode", "--disable-autoexec", "--python-expr", probe_expr],
        allow_gpu=True,
        require_cgroup=False,
        deadline=deadline,
    )
    probe_timeout = _deadline_timeout(45.0, deadline, "Cycles GPU probe")
    rc, stdout, stderr, timed_out, _ = _run_sandboxed(cmd, timeout=probe_timeout, use_systemd=use_systemd)
    if not timed_out and rc == 0:
        for line in stdout.splitlines():
            if line.startswith("NWB_DEVICE:"):
                backend, devs = json.loads(line.removeprefix("NWB_DEVICE:"))
                if backend != "CPU":
                    return str(backend), tuple(str(d) for d in devs), False
    if req != "auto":
        detail = (stderr or stdout).strip()[-400:]
        raise ValueError(
            f"NWB_BLENDER_DEVICE={req!r} requested, but a trusted Cycles {req.upper()} render failed"
            + (f": {detail}" if detail else "")
        )
    return "CPU", (), timed_out


_BLENDER_INFO_CACHE: dict[tuple[str, str | None, str | None], BlenderInfo] = {}


def _blender_info_for(
    req: str,
    blender_override: str | None = None,
    bwrap_override: str | None = None,
    *,
    deadline: float | None = None,
) -> BlenderInfo:
    """Verify `blender` and `bwrap` are installed and run `blender --version` inside the sandbox."""
    key = (req, blender_override, bwrap_override)
    if key in _BLENDER_INFO_CACHE:
        return _BLENDER_INFO_CACHE[key]
    bwrap_exe = bwrap_override or shutil.which("bwrap")
    if not bwrap_exe:
        raise ValueError("Blender tasks require bubblewrap (`bwrap`) on PATH; unsandboxed execution is refused")
    blender_exe = blender_override or shutil.which("blender")
    if not blender_exe:
        raise ValueError("Blender tasks require `blender` on PATH")

    cmd, use_systemd = _build_bwrap_cmd(
        bwrap_exe,
        blender_exe,
        binds=[],
        chdir="/tmp",
        blender_args=["--version"],
        require_cgroup=True,
        deadline=deadline,
    )
    ver_timeout = _deadline_timeout(30.0, deadline, "Blender discovery")
    rc, stdout, stderr, timed_out, _ = _run_sandboxed(cmd, timeout=ver_timeout, use_systemd=use_systemd)
    if timed_out:
        raise TimeoutError("sandboxed blender --version timed out")
    if rc != 0:
        detail = (stderr or stdout).strip()[-600:]
        raise ValueError(f"sandboxed blender --version failed (exit {rc}): {detail}")

    ver_match = re.search(r"Blender\s+([^\s\n]+)", stdout)
    hash_match = re.search(r"build hash:\s*([^\s\n]+)", stdout)
    if not ver_match:
        raise ValueError(f"could not parse Blender version from: {stdout[:300]!r}")
    version_string = ver_match.group(1)
    build_hash = hash_match.group(1) if hash_match else "unknown"
    compute_device, gpu_devices, probe_timed_out = _probe_cycles_device(
        bwrap_exe, blender_exe, req, deadline=deadline,
    )
    info = BlenderInfo(blender_exe, bwrap_exe, version_string, build_hash, compute_device, gpu_devices)
    # Never poison the cache with a CPU fallback caused only by a shortened deadline on the GPU probe.
    if not (probe_timed_out and deadline is not None):
        _BLENDER_INFO_CACHE[key] = info
    return info


_blender_info_for.cache_clear = _BLENDER_INFO_CACHE.clear


def blender_info(
    *,
    device: str | None = None,
    blender_exe: str | None = None,
    bwrap_exe: str | None = None,
    deadline: float | None = None,
) -> BlenderInfo:
    return _blender_info_for(requested_device(device), blender_exe, bwrap_exe, deadline=deadline)


def blender_harness_id() -> str:
    """Identifies the Blender harness code, render policy, and Blender version/build hash."""
    info = blender_info()
    digest = hashlib.sha256()
    for path in (
        Path(__file__).resolve(),
        SCRIPTS_DIR / "build.py",
        SCRIPTS_DIR / "render.py",
    ):
        digest.update(path.read_bytes())
    digest.update(json.dumps(RENDER_POLICY, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    digest.update(f"{info.version_string}:{info.build_hash}".encode("utf-8"))
    return digest.hexdigest()[:16]


def preflight(models=()) -> BlenderInfo:
    """Preflight POSIX sandbox support, `blender`, `bwrap`, cgroup scope, Pillow, Blender version, and backends."""
    if fcntl is None or resource is None:
        raise RuntimeError("Blender agent sandbox requires Linux/POSIX (fcntl, resource, bwrap)")
    _image_module()
    info = blender_info()
    major_minor = ".".join(info.version_string.split(".")[:2])
    if major_minor != BLENDER_PROMPT_VERSION:
        raise ValueError(
            f"Blender prompt contract pins Blender {BLENDER_PROMPT_VERSION}.x, "
            f"but installed Blender is {info.version_string}"
        )
    unsupported = [f"{m.name} ({m.backend})" for m in models if m.backend not in SUPPORTED_AGENT_BACKENDS]
    if unsupported:
        raise ValueError(
            f"Blender agent modeling supports backends {', '.join(SUPPORTED_AGENT_BACKENDS)} only; "
            f"unsupported model(s): {', '.join(unsupported)}"
        )
    # Refuse ACP entries explicitly configured with tool-disabling patches (e.g. dsh-no-tools.patch.yml, antigravity-no-tools).
    disabled_acp = [
        m.name for m in models
        if m.backend == "acp" and any("no-tools" in str(arg) for arg in m.options.get("command", []))
    ]
    if disabled_acp:
        raise ValueError(
            f"ACP model(s) {', '.join(disabled_acp)} disable tools via their command config and cannot run MCP Blender tasks; "
            "override `command` in models.local.toml without no-tools flags to run Blender MCP"
        )
    return info


def _verify_regular_file(base_dir: Path, name: str, *, max_bytes: int | None = None,
                         pattern: re.Pattern | None = None) -> Path:
    """Verify `base_dir / name` matches optional strict filename pattern, stays inside `base_dir`,
    and is a regular non-symlink file."""
    if not isinstance(name, str) or (pattern is not None and not pattern.fullmatch(name)):
        raise ValueError(f"invalid sandbox filename {name!r}")
    path = base_dir / name
    if path.is_symlink():
        raise ValueError(f"sandbox output {name!r} is a symlink")
    if not path.is_file():
        raise ValueError(f"sandbox output {name!r} is missing")
    resolved = path.resolve()
    if not resolved.is_relative_to(base_dir.resolve()):
        raise ValueError(f"sandbox output {name!r} escapes output directory")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError(f"sandbox output {name!r} is empty")
    if max_bytes is not None and size > max_bytes:
        raise ValueError(f"sandbox output {name!r} exceeds size limit ({size} bytes)")
    return path


def _verify_png(base_dir: Path, name: str, width: int, height: int) -> bytes:
    """Verify a regular non-symlink PNG of exact `width x height` with a safe filename."""
    Image = _image_module()
    path = _verify_regular_file(base_dir, name, max_bytes=32 * 1024 * 1024, pattern=PNG_NAME)
    raw = path.read_bytes()
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format != "PNG":
                raise ValueError(f"{name!r} is {img.format}, not PNG")
            if img.size != (width, height):
                raise ValueError(f"{name!r} is {img.size[0]}x{img.size[1]}, expected {width}x{height}")
            img.load()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"invalid PNG {name!r}: {exc}") from exc
    return raw


def _save_gif(frames: list[bytes], path: Path, durations: list[int] | int) -> None:
    Image = _image_module()
    images = [Image.open(io.BytesIO(f)).convert("RGB") for f in frames]
    images[0].save(path, save_all=True, append_images=images[1:], duration=durations, loop=0)


def _trim_tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


def _is_finite_num(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _expected_gif_schedule(duration_ms: int, fps: int) -> list[tuple[float, int]]:
    """Exact expected `(timestamp_ms, delay_ms)` schedule matching `render.py:_gif_schedule`."""
    total_cs = max(1, round(duration_ms / 10.0))
    count = max(1, round(duration_ms * fps / 1000.0))
    edges = [round(k * total_cs / count) for k in range(count + 1)]
    schedule: list[tuple[float, int]] = []
    for k in range(count):
        delay_cs = max(1, edges[k + 1] - edges[k])
        schedule.append((edges[k] * 10.0, delay_cs * 10))
    diff_ms = sum(d for _, d in schedule) - total_cs * 10
    if diff_ms != 0 and schedule[-1][1] - diff_ms >= 10:
        t_last, d_last = schedule[-1]
        schedule[-1] = (t_last, d_last - diff_ms)
    return schedule


def _verify_phase2_manifest(
    phase2: object,
    *,
    p2_out: Path,
    mode: str,
    animated: bool,
    width: int,
    height: int,
    duration_ms: int,
    times: list[int | float],
    views: list[str],
) -> tuple[list[str], list[tuple[dict, bytes]], list[tuple[dict, bytes]], dict, list[tuple[bytes, int]], list[tuple[str, bytes]]]:
    """Parent-side strict verification of Phase 2's JSON manifest and PNG outputs.

    Enforces exact expected cardinality, filenames, timestamps, indices, and non-empty completeness
    when `gates == []` so a truncated or malformed Phase 2 result can never pass.
    """
    if not isinstance(phase2, dict):
        raise ValueError("render_result.json must be a JSON object")
    raw_gates = phase2.get("gates")
    if not isinstance(raw_gates, list) or not all(isinstance(g, str) for g in raw_gates):
        raise ValueError("render_result.json has invalid 'gates'")

    gates = list(raw_gates)
    raw_frames = phase2.get("frames", [])
    raw_views = phase2.get("views", [])
    if not isinstance(raw_frames, list) or not isinstance(raw_views, list):
        raise ValueError("render_result.json has invalid 'frames' or 'views'")

    verified_frames: list[tuple[dict, bytes]] = []
    verified_views: list[tuple[dict, bytes]] = []
    preview_images: list[tuple[str, bytes]] = []

    seen_frame_files: set[str] = set()
    for i, entry in enumerate(raw_frames):
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            raise ValueError(f"malformed frame entry at index {i}")
        fname = entry["file"]
        if fname in seen_frame_files:
            raise ValueError(f"duplicate frame file {fname!r}")
        seen_frame_files.add(fname)
        raw = _verify_png(p2_out, fname, width, height)
        verified_frames.append((entry, raw))
        preview_images.append((f"frame t={entry.get('t')}ms ({fname})", raw))

    seen_views: set[str] = set()
    for i, entry in enumerate(raw_views):
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str) or entry.get("view") not in VIEWS:
            raise ValueError(f"malformed view entry at index {i}")
        vname = entry["view"]
        if vname in seen_views:
            raise ValueError(f"duplicate view {vname!r}")
        seen_views.add(vname)
        raw = _verify_png(p2_out, entry["file"], width, height)
        verified_views.append((entry, raw))
        preview_images.append((f"view {vname} ({entry['file']})", raw))

    checks: dict = {}
    gif_frames: list[tuple[bytes, int]] = []

    if mode == "full" and not gates:
        # Strict completeness checks: every expected frame, view, determinism repeat, loop frame, and GIF frame must exist.
        expected_frame_files = [f"frame_{i:02d}.png" for i in range(len(times))]
        if [e["file"] for e, _ in verified_frames] != expected_frame_files:
            raise ValueError(f"incomplete frame manifest: got {[e['file'] for e, _ in verified_frames]}, expected {expected_frame_files}")
        for (entry, _), expected_t in zip(verified_frames, times):
            got_t = entry.get("t")
            if not _is_finite_num(got_t) or abs(float(got_t) - float(expected_t)) > 1e-6:
                raise ValueError(f"frame {entry['file']} timestamp mismatch: got {got_t!r}, expected {expected_t!r}")

        expected_view_files = [f"view_{v}.png" for v in views]
        if [e["view"] for e, _ in verified_views] != list(views):
            raise ValueError(f"incomplete view manifest: got {[e['view'] for e, _ in verified_views]}, expected {list(views)}")
        if [e["file"] for e, _ in verified_views] != expected_view_files:
            raise ValueError(f"view filename mismatch: got {[e['file'] for e, _ in verified_views]}, expected {expected_view_files}")
        for entry, _ in verified_views:
            if not _is_finite_num(entry.get("t")) or abs(float(entry["t"])) > 1e-6:
                raise ValueError(f"view {entry['view']} timestamp must be 0, got {entry.get('t')!r}")

        det_entries = phase2.get("determinism")
        expected_det_indices = (
            list(dict.fromkeys([len(times) - 1, (len(times) - 1) // 2])) if animated and len(times) >= 2 else [0]
        )
        if not isinstance(det_entries, list) or len(det_entries) != len(expected_det_indices):
            raise ValueError(f"incomplete determinism manifest: expected {len(expected_det_indices)} entries")
        det_diffs: dict[float, float] = {}
        for ri, (entry, expected_idx) in enumerate(zip(det_entries, expected_det_indices)):
            expected_file = f"det_{ri:02d}.png"
            if (
                not isinstance(entry, dict)
                or entry.get("frame_index") != expected_idx
                or entry.get("file") != expected_file
                or not _is_finite_num(entry.get("t"))
                or abs(float(entry["t"]) - float(times[expected_idx])) > 1e-6
            ):
                raise ValueError(f"invalid determinism entry at {ri}: {entry!r}")
            raw = _verify_png(p2_out, expected_file, width, height)
            det_diffs[times[expected_idx]] = diff_fraction(verified_frames[expected_idx][1], raw)
        checks["determinism_diff"] = max(det_diffs.values())
        if checks["determinism_diff"] > DETERMINISM_LIMIT:
            worst_t = max(det_diffs, key=det_diffs.get)
            gates.append(f"non-deterministic: rendering t={worst_t} again changed {det_diffs[worst_t]:.1%} of pixels")

        if animated:
            loop_entries = phase2.get("loop")
            if not isinstance(loop_entries, list) or len(loop_entries) != len(times):
                raise ValueError(f"incomplete loop manifest: expected {len(times)} entries")
            loop_diffs: dict[float, float] = {}
            for i, entry in enumerate(loop_entries):
                expected_file = f"loop_{i:02d}.png"
                if (
                    not isinstance(entry, dict)
                    or entry.get("frame_index") != i
                    or entry.get("file") != expected_file
                    or not _is_finite_num(entry.get("t"))
                    or abs(float(entry["t"]) - float(times[i])) > 1e-6
                    or not _is_finite_num(entry.get("t_wrapped"))
                    or abs(float(entry["t_wrapped"]) - float(times[i] + duration_ms)) > 1e-6
                ):
                    raise ValueError(f"invalid loop entry at {i}: {entry!r}")
                raw = _verify_png(p2_out, expected_file, width, height)
                loop_diffs[times[i]] = diff_fraction(verified_frames[i][1], raw)
            checks["loop_diff"] = max(loop_diffs.values())
            if checks["loop_diff"] > LOOP_LIMIT:
                worst_t = max(loop_diffs, key=loop_diffs.get)
                gates.append(
                    f"does not loop: t={worst_t} and t={worst_t + duration_ms} differ in {loop_diffs[worst_t]:.1%} of pixels"
                )
            if len(verified_frames) > 1:
                checks["motion_diff"] = max(
                    diff_fraction(verified_frames[0][1], raw) for _, raw in verified_frames[1:]
                )
                if checks["motion_diff"] <= MOTION_MIN:
                    gates.append("static animation: no keyframe differs from t=0")

            raw_gif = phase2.get("gif_frames")
            expected_sched = _expected_gif_schedule(duration_ms, PREVIEW_FPS)
            if not isinstance(raw_gif, list) or len(raw_gif) != len(expected_sched):
                raise ValueError(
                    f"incomplete animated manifest: expected {len(expected_sched)} gif_frames, got "
                    f"{len(raw_gif) if isinstance(raw_gif, list) else type(raw_gif).__name__}"
                )
            for k, (entry, (exp_t, exp_delay)) in enumerate(zip(raw_gif, expected_sched)):
                expected_file = f"gif_{k:03d}.png"
                if (
                    not isinstance(entry, dict)
                    or entry.get("file") != expected_file
                    or not _is_finite_num(entry.get("t"))
                    or abs(float(entry["t"]) - round(exp_t, 2)) > 1.0
                    or not isinstance(entry.get("duration_ms"), int)
                    or isinstance(entry.get("duration_ms"), bool)
                    or entry["duration_ms"] != exp_delay
                ):
                    raise ValueError(f"malformed gif_frames entry at {k}: {entry!r}")
                raw = _verify_png(p2_out, expected_file, width, height)
                gif_frames.append((raw, exp_delay))
    elif mode == "preview" and animated and len(verified_frames) > 1:
        # Helpful preview diagnostics for animated scenes (motion & any t vs t + D pair requested).
        by_t = {round(float(e["t"]), 3): raw for e, raw in verified_frames if isinstance(e.get("t"), (int, float))}
        t0_raw = verified_frames[0][1]
        checks["motion_diff"] = round(max(diff_fraction(t0_raw, raw) for _, raw in verified_frames[1:]), 4)
        if duration_ms > 0:
            loop_pairs = [
                diff_fraction(raw, by_t[round(t + duration_ms, 3)])
                for t, raw in by_t.items()
                if round(t + duration_ms, 3) in by_t
            ]
            if loop_pairs:
                checks["loop_diff"] = round(max(loop_pairs), 4)

    return gates, verified_frames, verified_views, checks, gif_frames, preview_images


def _render_entry_limit(mode: str, animated: bool, duration_ms: int) -> int:
    return MAX_LONG_RENDER_FILES if mode == "full" and animated and duration_ms == 18_000 else MAX_JOB_DIR_FILES


def run_two_phase(
    script: str,
    *,
    kind: str,
    width: int,
    height: int,
    duration_ms: int,
    times: list[int | float],
    views: list[str],
    mode: str,
    samples: int,
    preview_samples: int = PREVIEW_GIF_SAMPLES,
    render_timeout: float = RENDER_TIMEOUT,
    max_total_seconds: float | None = None,
    device: str | None = None,
    blender_exe: str | None = None,
    bwrap_exe: str | None = None,
    out_dir: Path | None = None,
) -> tuple[dict, list[tuple[str, bytes]]]:
    """Execute Phase 1 (build), Phase 2 (render & scene gates), and Phase 3 (parent verification)."""
    deadline = (time.monotonic() + max(0.0, float(max_total_seconds))) if max_total_seconds is not None else None
    req_dev = requested_device(device)
    animated = kind.split("-")[1] == "s2"
    gates: list[str] = static_gates_blender(script, kind)
    if gates:
        return {
            "gates": gates, "mode": f"blender-cycles-{req_dev}", "frames": [], "views": [],
        }, []

    if deadline is not None and deadline - time.monotonic() <= 0.5:
        return {
            "gates": ["render budget exhausted before starting Blender"],
            "mode": f"blender-cycles-{req_dev}", "frames": [], "views": [],
        }, []

    try:
        info = blender_info(device=device, blender_exe=blender_exe, bwrap_exe=bwrap_exe, deadline=deadline)
    except TimeoutError as exc:
        return {
            "gates": [str(exc)],
            "mode": f"blender-cycles-{req_dev}", "frames": [], "views": [],
        }, []

    mode_tag = f"blender-cycles-{info.compute_device.lower()}"

    if deadline is not None and deadline - time.monotonic() <= 0.5:
        return {
            "gates": ["render budget exhausted before build phase"],
            "mode": mode_tag, "frames": [], "views": [],
            "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
        }, []

    with (
        tempfile.TemporaryDirectory(prefix="nwb-bl-p1in-") as p1in_str,
        tempfile.TemporaryDirectory(prefix="nwb-bl-p1out-") as p1out_str,
        tempfile.TemporaryDirectory(prefix="nwb-bl-p2in-") as p2in_str,
        tempfile.TemporaryDirectory(prefix="nwb-bl-p2out-") as p2out_str,
    ):
        p1_in = Path(p1in_str)
        p1_out = Path(p1out_str)
        p2_in = Path(p2in_str)
        p2_out = Path(p2out_str)

        # --- Phase 1: untrusted scene.py (read-only /job/in, read-only /job/out dir with ONLY 2 pre-created
        # writable output files so untrusted code can create ZERO host files/dirs/inodes) ---
        (p1_in / "scene.py").write_text(script, encoding="utf-8")
        write_json(p1_in / "build_job.json", {
            "script": "/job/in/scene.py",
            "blend_out": "/job/out/scene.blend",
            "result_out": "/job/out/build_result.json",
        })
        p1_blend_file = p1_out / "scene.blend"
        p1_res_file = p1_out / "build_result.json"
        p1_blend_file.write_bytes(b"")
        p1_res_file.write_bytes(b"")

        try:
            p1_cmd, p1_systemd = _build_bwrap_cmd(
                info.bwrap,
                info.executable,
                binds=[
                    (str(p1_in), "/job/in", False),
                    (str(p1_out), "/job/out", False),
                    (str(p1_blend_file), "/job/out/scene.blend", True),
                    (str(p1_res_file), "/job/out/build_result.json", True),
                ],
                chdir="/tmp",
                allow_gpu=False,
                deadline=deadline,
                blender_args=[
                    "-b", "--factory-startup", "--offline-mode", "--disable-autoexec",
                    "--python-exit-code", "1", "-t", str(BLENDER_THREADS),
                    "--python", "/harness/build.py", "--", "/job/in/build_job.json",
                ],
            )
            p1_timeout = _deadline_timeout(BUILD_TIMEOUT, deadline, "build setup")
        except TimeoutError as exc:
            return {
                "gates": [str(exc)],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []
        rc1, out1, err1, timed_out1, quota1 = _run_sandboxed(
            p1_cmd, timeout=p1_timeout, use_systemd=p1_systemd, watch_dir=p1_out
        )
        if quota1 is not None:
            return {
                "gates": [f"build failed: {quota1}"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []
        if timed_out1:
            return {
                "gates": [f"build timed out after {p1_timeout:.0f}s"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        build_res = None
        build_meta_err: str | None = None
        try:
            checked_res = _verify_regular_file(p1_out, "build_result.json", max_bytes=MAX_META_JSON_BYTES)
            parsed = json.loads(checked_res.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("ok"), bool):
                build_meta_err = "malformed build_result.json"
            else:
                err_val = parsed.get("error")
                tb_val = parsed.get("traceback")
                if (err_val is not None and not isinstance(err_val, str)) or (
                    tb_val is not None and not isinstance(tb_val, str)
                ):
                    build_meta_err = "invalid field types in build_result.json"
                else:
                    build_res = parsed
        except (ValueError, OSError, RecursionError) as exc:
            build_meta_err = str(exc)

        if rc1 != 0 or not build_res or not build_res.get("ok"):
            if rc1 in (-9, 137) and not build_res:
                err_msg = f"build exceeded memory limit ({MEMORY_MAX})"
            else:
                err_msg = (
                    (build_res or {}).get("error")
                    or _trim_tail(err1 or out1, 600)
                    or build_meta_err
                    or f"build exited {rc1}"
                )
            result = {
                "gates": [f"build failed: {err_msg[:300]}"],
                "mode": mode_tag, "frames": [], "views": [],
                "error": err_msg[:1000],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }
            if build_res and build_res.get("traceback"):
                result["traceback"] = build_res["traceback"][-2500:]
            elif err1.strip():
                result["stderr_tail"] = _trim_tail(err1, 2000)
            return result, []

        try:
            blend_path = _verify_regular_file(p1_out, "scene.blend", max_bytes=MAX_BLEND_BYTES)
        except ValueError as exc:
            return {
                "gates": [f"build failed: {exc}"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        if deadline is not None and deadline - time.monotonic() <= 0.5:
            return {
                "gates": ["render budget exhausted after build phase"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        # --- Phase 2: fresh sandbox, read-only scene.blend (--disable-depsgraph-on-file-load so data gates
        # run before any scene evaluation), trusted render.py only ---
        shutil.copyfile(blend_path, p2_in / "scene.blend")

        def _exec_phase2(run_device: str, run_out: Path) -> tuple[int, str, str, bool, str | None, float]:
            write_json(p2_in / "render_job.json", {
                "out_dir": "/job/out",
                "result_out": "/job/out/render_result.json",
                "width": width,
                "height": height,
                "samples": samples,
                "preview_samples": preview_samples,
                "mode": mode,
                "animated": animated,
                "duration_ms": duration_ms,
                "times": list(times),
                "views": list(views),
                "preview_fps": PREVIEW_FPS,
                "device": run_device.lower(),
            })
            p2_cmd, p2_systemd = _build_bwrap_cmd(
                info.bwrap,
                info.executable,
                binds=[(str(p2_in), "/job/in", False), (str(run_out), "/job/out", True)],
                chdir="/job/out",
                allow_gpu=(run_device != "CPU"),
                deadline=deadline,
                blender_args=[
                    "-b", "--factory-startup", "--offline-mode", "--disable-autoexec",
                    "--disable-depsgraph-on-file-load",
                    "--python-exit-code", "1", "-t", str(BLENDER_THREADS),
                    "/job/in/scene.blend",
                    "--python", "/harness/render.py", "--", "/job/in/render_job.json",
                ],
            )
            p2_t = _deadline_timeout(render_timeout, deadline, "render setup")
            rc, out, err, to, qe = _run_sandboxed(
                p2_cmd, timeout=p2_t, use_systemd=p2_systemd, watch_dir=run_out,
                max_entries=_render_entry_limit(mode, animated, duration_ms),
            )
            return rc, out, err, to, qe, p2_t

        try:
            rc2, out2, err2, timed_out2, quota2, p2_timeout = _exec_phase2(info.compute_device, p2_out)
            # Under `auto`, if a GPU Phase 2 crashes or times out, retry once cleanly on CPU (if budget remains).
            if (
                req_dev == "auto"
                and info.compute_device != "CPU"
                and quota2 is None
                and (rc2 != 0 or timed_out2)
                and (deadline is None or deadline - time.monotonic() > 2.0)
            ):
                for child in p2_out.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                rc2, out2, err2, timed_out2, quota2, p2_timeout = _exec_phase2("CPU", p2_out)
        except TimeoutError as exc:
            return {
                "gates": [str(exc)],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        if quota2 is not None:
            return {
                "gates": [f"render failed: {quota2}"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []
        if timed_out2:
            return {
                "gates": [f"render timed out after {p2_timeout:.0f}s"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []
        if rc2 in (-9, 137):
            return {
                "gates": [f"render exceeded memory limit ({MEMORY_MAX})"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []
        if rc2 != 0:
            detail = _trim_tail(err2 or out2, 600) or f"render exited {rc2}"
            if mode == "full":
                # Infrastructure crash during trusted Phase 2 must raise (so render_all retries later
                # rather than permanently recording an infra crash as a model gate failure).
                raise RuntimeError(f"Blender Phase 2 exited {rc2}: {detail[:300]}")
            return {
                "gates": [f"render failed: {detail[:300]}"],
                "mode": mode_tag, "frames": [], "views": [],
                "stderr_tail": _trim_tail(err2, 2000),
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        try:
            res_path = _verify_regular_file(p2_out, "render_result.json", max_bytes=MAX_META_JSON_BYTES)
            phase2 = read_json(res_path)
            gates, verified_frames, verified_views, checks, gif_frames, preview_images = _verify_phase2_manifest(
                phase2,
                p2_out=p2_out,
                mode=mode,
                animated=animated,
                width=width,
                height=height,
                duration_ms=duration_ms,
                times=times,
                views=views,
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            if mode == "full":
                raise RuntimeError(f"Phase 3 verification failed: {exc}") from exc
            return {
                "gates": [f"parent verification failed: {exc}"],
                "mode": mode_tag, "frames": [], "views": [],
                "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
            }, []

        active_dev = str(phase2.get("device") or info.compute_device).upper()
        evidence = {
            "gates": gates,
            "mode": f"blender-cycles-{active_dev.lower()}",
            "device": active_dev,
            "oidn": bool(phase2.get("oidn", False)),
            "scene": phase2.get("scene", {"characters": []}),
            "frames": [e for e, _ in verified_frames],
            "views": [e for e, _ in verified_views],
            "blender": {
                "version": info.version_string,
                "build_hash": info.build_hash,
                "device": active_dev,
                **({"gpu_devices": phase2["gpu_devices"]} if phase2.get("gpu_devices") else {}),
            },
        }
        if checks:
            evidence["checks"] = checks
        if mode == "preview" and out1.strip():
            evidence["stdout_tail"] = _trim_tail(out1, 1200)

        if mode == "full" and out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            for entry, raw in verified_frames:
                (out_dir / entry["file"]).write_bytes(raw)
            for entry, raw in verified_views:
                (out_dir / entry["file"]).write_bytes(raw)
            if gif_frames:
                _save_gif([raw for raw, _ in gif_frames], out_dir / "preview.gif", [d for _, d in gif_frames])
                evidence["preview"] = "preview.gif"
            # Keep scene.blend locally for inspection; `nwb frontend sync` never publishes it.
            shutil.copyfile(blend_path, out_dir / "scene.blend")
            (out_dir / "scene.py").write_text(script, encoding="utf-8")

        return evidence, preview_images


def preview_scene(
    script: str,
    *,
    kind: str,
    width: int,
    height: int,
    duration_ms: int,
    times: list[int | float],
    views: list[str],
    max_seconds: float | None = None,
    device: str | None = None,
    blender_exe: str | None = None,
    bwrap_exe: str | None = None,
) -> tuple[dict, list[tuple[str, bytes]]]:
    """Run the two-phase sandboxed harness at low preview samples for agent visual inspection."""
    return run_two_phase(
        script,
        kind=kind,
        width=width,
        height=height,
        duration_ms=duration_ms,
        times=times,
        views=views,
        mode="preview",
        samples=AGENT_PREVIEW_SAMPLES,
        render_timeout=PREVIEW_TIMEOUT,
        max_total_seconds=max_seconds,
        device=device,
        blender_exe=blender_exe,
        bwrap_exe=bwrap_exe,
    )


def render_current(record: dict, render_dir: Path) -> dict | None:
    """The current Blender render of exactly this sample with the current Blender harness, or None."""
    path = render_dir / "render.json"
    if not path.is_file():
        return None
    render = read_json(path)
    if render.get("script_sha256") != record.get("script_sha256") or render.get("harness") != blender_harness_id():
        return None
    files = [e["file"] for e in render.get("frames", []) + render.get("views", [])]
    files += [render[k] for k in ("preview", "failed_screenshot") if render.get(k)]
    if not all((render_dir / f).is_file() for f in files):
        return None
    return render


def render_sample(record: dict, timestamps: list[int], render_dir: Path) -> dict:
    """Render one Blender sample through the two-phase sandbox and write render.json."""
    started = time.monotonic()
    info = blender_info()
    base = {
        "script_sha256": record.get("script_sha256"),
        "harness": blender_harness_id(),
        "kind": record["kind"],
        "blender": {"version": info.version_string, "build_hash": info.build_hash, "device": info.compute_device},
    }
    script = record.get("script")
    render_dir.mkdir(parents=True, exist_ok=True)
    for old in [*render_dir.glob("*.png"), *render_dir.glob("*.gif"), render_dir / "scene.blend"]:
        old.unlink(missing_ok=True)
    if not isinstance(script, str) or not script.strip():
        result = {
            "gates": ["no scene.py script to render"],
            "mode": f"blender-cycles-{info.compute_device.lower()}",
            "frames": [],
            "views": [],
        }
    else:
        animated = record["kind"].split("-")[1] == "s2"
        times = timestamps if animated else [0]
        result, _ = run_two_phase(
            script,
            kind=record["kind"],
            width=record["width"],
            height=record["height"],
            duration_ms=record["duration_ms"],
            times=times,
            views=list(VIEWS),
            mode="full",
            samples=FINAL_SAMPLES,
            preview_samples=PREVIEW_GIF_SAMPLES,
            render_timeout=RENDER_TIMEOUT,
            out_dir=render_dir,
        )
        (render_dir / "scene.py").write_text(script, encoding="utf-8")
    render = {**base, **result, "seconds": round(time.monotonic() - started, 1)}
    write_json(render_dir / "render.json", render)
    return render


def render_all(corpus, run_dir: Path, force: bool = False, only: set[Path] | None = None) -> tuple[int, int]:
    """Render Blender samples without a current render, serialized by `.render.lock`."""
    from nwb.frontend import is_animated, is_blender, samples

    all_samples = [(p, r) for p, r in samples(run_dir) if is_blender(r["kind"]) and (only is None or p in only)]
    if not all_samples:
        return 0, 0
    preflight()
    todo = [(p, r) for p, r in all_samples if force or render_current(r, p.with_suffix("")) is None]
    print(f"rendering {len(todo)} Blender samples", file=sys.stderr)
    failed = 0
    lock_path = run_dir / "frontend" / ".render.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        for n, (path, record) in enumerate(todo, 1):
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if not force and render_current(record, path.with_suffix("")) is not None:
                    status = "rendered by another process"
                else:
                    task = corpus.task(record["task"])
                    timestamps = [f.timestamp_ms for f in task.frames] if is_animated(record["kind"]) else [0]
                    try:
                        render = render_sample(record, timestamps, path.with_suffix(""))
                        status = "ok" if not render["gates"] else "GATES " + "; ".join(render["gates"])[:300]
                    except (RuntimeError, ValueError, OSError, KeyError, IndexError, TypeError) as exc:
                        failed += 1
                        status = f"ERROR {exc}"[:300]
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            print(f"[{n}/{len(todo)}] render {path.relative_to(run_dir).with_suffix('')} {status}", file=sys.stderr)
    return len(todo) - failed, failed
