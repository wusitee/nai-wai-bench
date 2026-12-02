"""Phase 1 (untrusted build): execute model-authored scene.py inside sandboxed Blender and save scene.blend.

Usage (inside bwrap):
    blender -b --factory-startup --offline-mode --disable-autoexec --python-exit-code 1 \
        --python /harness/build.py -- /job/build_job.json
"""

import json
import sys
import traceback
from pathlib import Path

import bpy


def _clear_handlers() -> None:
    """Remove any app handlers the script registered so nothing fires on save or later."""
    for name in dir(bpy.app.handlers):
        if name.startswith("_"):
            continue
        attr = getattr(bpy.app.handlers, name, None)
        if isinstance(attr, list):
            attr.clear()


def _disable_text_autorun() -> None:
    """Clear auto-register flags on any embedded Text datablocks (belt-and-suspenders with --disable-autoexec)."""
    for text in bpy.data.texts:
        if hasattr(text, "use_module"):
            text.use_module = False


def main() -> int:
    argv = sys.argv
    if "--" not in argv:
        print("build.py: missing -- <job.json>", file=sys.stderr)
        return 2
    job_path = Path(argv[argv.index("--") + 1])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    script_path = Path(job["script"])
    blend_out = Path(job["blend_out"])
    result_out = Path(job["result_out"])

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = 1000
    scene.render.fps_base = 1.0

    code = script_path.read_text(encoding="utf-8")
    ns = {"__name__": "__main__", "__file__": str(script_path)}
    try:
        exec(compile(code, "scene.py", "exec"), ns)
    except BaseException as exc:
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            pass
        else:
            tb = traceback.format_exc()
            result_out.write_text(json.dumps({
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": tb[-4000:],
            }, ensure_ascii=False), encoding="utf-8")
            return 0

    _clear_handlers()
    _disable_text_autorun()

    # Keep any scene datablock clean and save to the expected location.
    blend_out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_out), check_existing=False, copy=False)
    result_out.write_text(json.dumps({
        "ok": True,
        "version": list(bpy.app.version),
        "version_string": bpy.app.version_string,
        "build_hash": bpy.app.build_hash.decode("utf-8", "replace")
        if isinstance(bpy.app.build_hash, bytes) else str(bpy.app.build_hash),
    }, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
