"""Stdlib-only JSON-RPC 2.0 stdio MCP server for iterative Blender 3D modeling (`nwb_blender`).

Exposes 4 tools over a sandboxed `BlenderWorkspace`:
  - `read_scene`
  - `write_scene(code)`
  - `edit_scene(old_string, new_string)`
  - `render_preview(times, views)` -> structured gate/scene JSON + MCP `ImageContent` PNGs

Enforces server-side budgets (`max_tool_calls`, `max_previews`, `max_blender_seconds`), persists and
reloads budget state via `audit.jsonl` across server restarts, catches tool exceptions cleanly as
`isError` responses, and treats `workspace/scene.py` as the single source of truth.
"""

import argparse
import base64
import hashlib
import json
import sys
import time
from pathlib import Path

from nwb import __version__
from nwb.frontend_blender import (
    BUILD_TIMEOUT,
    DEFAULT_BUDGET,
    MAX_KB,
    PREVIEW_TIMEOUT,
    VIEWS,
    preview_scene,
    static_gates_blender,
)
from nwb.provenance import utc_now

SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
SERVER_INFO = {"name": "nwb_blender", "version": __version__}
MAX_PREVIEW_TIMES = 8

TOOL_SCHEMAS = [
    {
        "name": "read_scene",
        "description": "Read the current workspace scene.py file with line numbers and remaining tool/preview budget.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "write_scene",
        "description": (
            f"Replace the entire workspace scene.py with `code` (UTF-8, max {MAX_KB} KB). "
            "Runs fast static AST checks immediately and returns any static gate errors."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Complete Blender Python script for scene.py."},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "name": "edit_scene",
        "description": (
            "Edit workspace scene.py by replacing one exact occurrence of `old_string` with `new_string`. "
            "Fails if `old_string` is missing or appears more than once. Runs static checks on the result."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_string": {"type": "string", "description": "Exact unique snippet currently in scene.py."},
                "new_string": {"type": "string", "description": "Replacement text."},
            },
            "required": ["old_string", "new_string"],
            "additionalProperties": False,
        },
    },
    {
        "name": "render_preview",
        "description": (
            "Build scene.py and render low-sample Cycles previews in the exact sandboxed harness, "
            "returning automated gate checks, per-character 3D geometry & camera-framing stats, and the "
            "rendered PNG images directly. `times` (list of ms, default [0], max 8) selects reference-camera "
            "timestamps; `views` (subset of ['side','back','three_quarter','top'], default all 4 on static or "
            "[] if omitted on multi-frame animated previews) selects Z-up novel views at t=0."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "times": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Timestamps in milliseconds to render from scene.camera (default [0]).",
                },
                "views": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(VIEWS)},
                    "description": "Novel views at t=0 from ['side', 'back', 'three_quarter', 'top'].",
                },
            },
            "additionalProperties": False,
        },
    },
]


class BlenderWorkspace:
    """Stateful workspace backing the `nwb_blender` MCP server."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        kind: str,
        width: int,
        height: int,
        duration_ms: int = 0,
        timestamps: list[int] | None = None,
        budget: dict | None = None,
        audit_path: Path | None = None,
        device: str | None = None,
        blender_exe: str | None = None,
        bwrap_exe: str | None = None,
        preview_fn=preview_scene,
    ):
        self.workspace_dir = Path(workspace_dir)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.scene_path = self.workspace_dir / "scene.py"
        self.audit_path = Path(audit_path) if audit_path is not None else (self.workspace_dir / "audit.jsonl")
        self.kind = kind
        self.width = int(width)
        self.height = int(height)
        self.duration_ms = int(duration_ms)
        self.timestamps = list(timestamps) if timestamps else [0]
        self.device = device
        self.blender_exe = blender_exe
        self.bwrap_exe = bwrap_exe
        merged = {**DEFAULT_BUDGET, **(budget or {})}
        self.max_tool_calls = int(merged["max_tool_calls"])
        self.max_previews = int(merged["max_previews"])
        self.max_blender_seconds = float(merged["max_blender_seconds"])
        self.tool_calls = 0
        self.previews = 0
        self.blender_seconds = 0.0
        self._next_call_id = 1
        self._preview_fn = preview_fn
        self._reload_budget_from_audit()

    def _reload_budget_from_audit(self) -> None:
        """Rebuild budget counters from audit.jsonl so restarts or mid-render kills never refund budget."""
        if not self.audit_path.is_file():
            return
        calls: dict[int, dict] = {}
        max_id = 0
        legacy_id = 0
        for line in self.audit_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            cid = item.get("call_id")
            if isinstance(cid, int) and cid > 0:
                max_id = max(max_id, cid)
                rec = calls.setdefault(cid, {"charge_call": False, "charge_preview": False})
            else:
                legacy_id -= 1
                rec = calls.setdefault(legacy_id, {"charge_call": not item.get("budget_exhausted"), "charge_preview": False})
            if item.get("charge_call"):
                rec["charge_call"] = True
            if item.get("charge_preview"):
                rec["charge_preview"] = True
                rec["started_epoch"] = item.get("started_epoch")
                rec["call_cap"] = item.get("call_cap")
            if item.get("tool") == "render_preview" and item.get("seconds") is not None:
                rec["charge_preview"] = True
                rec["seconds"] = float(item["seconds"])

        now = time.time()
        for rec in calls.values():
            if rec["charge_call"]:
                self.tool_calls += 1
            if rec["charge_preview"]:
                self.previews += 1
                if "seconds" in rec:
                    self.blender_seconds += rec["seconds"]
                else:
                    # Process was killed mid-render before finalizing: charge elapsed wall time up to call_cap.
                    cap = float(rec.get("call_cap") or (BUILD_TIMEOUT + PREVIEW_TIMEOUT))
                    started = rec.get("started_epoch")
                    elapsed = max(1.0, now - float(started)) if isinstance(started, (int, float)) else cap
                    self.blender_seconds += min(cap, elapsed)
        self._next_call_id = max_id + 1

    def budget_status(self) -> dict:
        return {
            "tool_calls_used": self.tool_calls,
            "tool_calls_remaining": max(0, self.max_tool_calls - self.tool_calls),
            "previews_used": self.previews,
            "previews_remaining": max(0, self.max_previews - self.previews),
            "blender_seconds_used": round(self.blender_seconds, 2),
            "blender_seconds_remaining": round(max(0.0, self.max_blender_seconds - self.blender_seconds), 2),
        }

    def _log(self, tool: str, summary: dict) -> None:
        entry = {"time": utc_now(), "tool": tool, **summary, "budget": self.budget_status()}
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            stream.flush()

    def call_tool(self, name: str, arguments: dict | None) -> tuple[list[dict], bool]:
        """Dispatch one MCP tool call, persisting budget charges before execution and catching errors cleanly."""
        args = arguments if isinstance(arguments, dict) else {}
        call_id = self._next_call_id
        self._next_call_id += 1
        if self.tool_calls >= self.max_tool_calls:
            msg = f"tool call budget exhausted ({self.max_tool_calls} max tool calls)"
            self._log(name, {
                "call_id": call_id, "phase": "end", "charge_call": False,
                "ok": False, "error": msg, "budget_exhausted": True,
            })
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True

        self.tool_calls += 1
        self._log(name, {"call_id": call_id, "phase": "start", "charge_call": True})
        try:
            if name == "read_scene":
                return self._read_scene(call_id)
            if name == "write_scene":
                return self._write_scene(args, call_id)
            if name == "edit_scene":
                return self._edit_scene(args, call_id)
            if name == "render_preview":
                return self._render_preview(args, call_id)
            msg = f"unknown tool: {name!r}"
            self._log(name, {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg})}], True
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            self._log(name, {"call_id": call_id, "phase": "end", "ok": False, "error": msg[:500]})
            return [{"type": "text", "text": json.dumps({"error": msg[:1000], "budget": self.budget_status()})}], True

    def _read_scene(self, call_id: int) -> tuple[list[dict], bool]:
        if not self.scene_path.is_file():
            payload = {"exists": False, "content": "", "lines": 0, "bytes": 0, "budget": self.budget_status()}
            self._log("read_scene", {"call_id": call_id, "phase": "end", "ok": True, "exists": False})
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], False
        text = self.scene_path.read_text(encoding="utf-8")
        numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(text.splitlines(), 1))
        payload = {
            "exists": True,
            "lines": len(text.splitlines()),
            "bytes": len(text.encode("utf-8")),
            "static_gates": static_gates_blender(text, self.kind),
            "budget": self.budget_status(),
            "content": numbered,
        }
        self._log("read_scene", {"call_id": call_id, "phase": "end", "ok": True, "bytes": payload["bytes"]})
        return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], False

    def _write_scene(self, args: dict, call_id: int) -> tuple[list[dict], bool]:
        code = args.get("code")
        if not isinstance(code, str):
            msg = "write_scene requires string argument 'code'"
            self._log("write_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg})}], True
        size = len(code.encode("utf-8"))
        if size > MAX_KB * 1024:
            msg = f"scene.py exceeds {MAX_KB} KB limit ({size} bytes)"
            self._log("write_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg, "bytes": size})
            return [{"type": "text", "text": json.dumps({"error": msg, "bytes": size, "budget": self.budget_status()})}], True
        self.scene_path.write_text(code, encoding="utf-8")
        gates = static_gates_blender(code, self.kind)
        payload = {
            "saved": True,
            "bytes": size,
            "lines": len(code.splitlines()),
            "static_gates": gates,
            "budget": self.budget_status(),
        }
        self._log("write_scene", {"call_id": call_id, "phase": "end", "ok": not gates, "bytes": size, "static_gates": gates})
        return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], False

    def _edit_scene(self, args: dict, call_id: int) -> tuple[list[dict], bool]:
        old = args.get("old_string")
        new = args.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str):
            msg = "edit_scene requires string arguments 'old_string' and 'new_string'"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg})}], True
        if not old:
            msg = "edit_scene requires non-empty 'old_string'"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg})}], True
        if not self.scene_path.is_file():
            msg = "scene.py does not exist yet; call write_scene first"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True
        current = self.scene_path.read_text(encoding="utf-8")
        count = current.count(old)
        if count == 0:
            msg = "old_string not found in scene.py"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True
        if count > 1:
            msg = f"old_string matched {count} times in scene.py; provide more surrounding context"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True
        updated = current.replace(old, new, 1)
        size = len(updated.encode("utf-8"))
        if size > MAX_KB * 1024:
            msg = f"edited scene.py exceeds {MAX_KB} KB limit ({size} bytes)"
            self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": False, "error": msg, "bytes": size})
            return [{"type": "text", "text": json.dumps({"error": msg, "bytes": size, "budget": self.budget_status()})}], True
        self.scene_path.write_text(updated, encoding="utf-8")
        gates = static_gates_blender(updated, self.kind)
        payload = {
            "saved": True,
            "bytes": size,
            "lines": len(updated.splitlines()),
            "static_gates": gates,
            "budget": self.budget_status(),
        }
        self._log("edit_scene", {"call_id": call_id, "phase": "end", "ok": not gates, "bytes": size, "static_gates": gates})
        return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], False

    def _render_preview(self, args: dict, call_id: int) -> tuple[list[dict], bool]:
        if self.previews >= self.max_previews:
            msg = f"preview budget exhausted ({self.max_previews} max previews)"
            self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "error": msg, "budget_exhausted": True})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True
        remaining = self.max_blender_seconds - self.blender_seconds
        if remaining <= 0.5:
            msg = f"Blender render time budget exhausted ({self.max_blender_seconds:.0f}s max wall time)"
            self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "error": msg, "budget_exhausted": True})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True
        if not self.scene_path.is_file():
            msg = "scene.py does not exist yet; call write_scene first"
            self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
            return [{"type": "text", "text": json.dumps({"error": msg, "budget": self.budget_status()})}], True

        code = self.scene_path.read_text(encoding="utf-8")
        script_sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
        static = static_gates_blender(code, self.kind)
        if static:
            payload = {"gates": static, "rendered": [], "budget": self.budget_status()}
            self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "static_gates": static, "script_sha256": script_sha})
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], True

        animated = self.kind.split("-")[1] == "s2"
        raw_times = args.get("times")
        if raw_times is None:
            times: list[int | float] = [0]
        else:
            if not isinstance(raw_times, list) or not all(
                isinstance(t, (int, float)) and not isinstance(t, bool) for t in raw_times
            ):
                msg = "'times' must be a list of numbers (ms)"
                self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
                return [{"type": "text", "text": json.dumps({"error": msg})}], True
            if not animated:
                times = [0]
            else:
                cap = max(self.duration_ms * 2, 1000)
                times = [float(t) for t in raw_times[:MAX_PREVIEW_TIMES] if 0 <= float(t) <= cap]
                if not times:
                    times = [0]

        raw_views = args.get("views")
        if raw_views is None:
            views = [] if len(times) > 1 else list(VIEWS)
        else:
            if not isinstance(raw_views, list) or any(v not in VIEWS for v in raw_views):
                msg = f"'views' must be a list drawn from {list(VIEWS)}"
                self._log("render_preview", {"call_id": call_id, "phase": "end", "ok": False, "error": msg})
                return [{"type": "text", "text": json.dumps({"error": msg})}], True
            views = list(dict.fromkeys(raw_views))

        # Reserve preview slot & wall-time start on disk BEFORE running Blender so mid-render kills cannot refund.
        call_cap = min(float(BUILD_TIMEOUT + PREVIEW_TIMEOUT), remaining)
        self.previews += 1
        self._log("render_preview", {
            "call_id": call_id,
            "phase": "preview_start",
            "charge_preview": True,
            "started_epoch": time.time(),
            "call_cap": round(call_cap, 2),
            "script_sha256": script_sha,
            "times": times,
            "views": views,
        })
        started = time.monotonic()
        result: dict | None = None
        images: list[tuple[str, bytes]] = []
        err_text: str | None = None
        try:
            kwargs = {
                "kind": self.kind,
                "width": self.width,
                "height": self.height,
                "duration_ms": self.duration_ms,
                "times": times,
                "views": views,
            }
            if self._preview_fn is preview_scene:
                kwargs.update(
                    max_seconds=call_cap,
                    device=self.device,
                    blender_exe=self.blender_exe,
                    bwrap_exe=self.bwrap_exe,
                )
            result, images = self._preview_fn(code, **kwargs)
        except Exception as exc:
            err_text = f"{type(exc).__name__}: {exc}"
        finally:
            elapsed = time.monotonic() - started
            self.blender_seconds += elapsed
            rendered_views = [v["view"] for v in (result or {}).get("views", []) if isinstance(v, dict) and v.get("view")]
            rendered_frames = len((result or {}).get("frames", []))
            self._log("render_preview", {
                "call_id": call_id,
                "phase": "end",
                "ok": err_text is None and not (result or {}).get("gates", []),
                "script_sha256": script_sha,
                "times": times,
                "views": views,
                "rendered_frames": rendered_frames,
                "rendered_views": rendered_views,
                "images": len(images),
                "seconds": round(elapsed, 2),
                **({"gates": result.get("gates", [])} if result is not None else {}),
                **({"error": err_text[:500]} if err_text is not None else {}),
            })

        if err_text is not None or result is None:
            return [{"type": "text", "text": json.dumps({"error": err_text or "preview failed", "budget": self.budget_status()})}], True

        report = {
            "gates": result.get("gates", []),
            "scene": result.get("scene", {"characters": []}),
            "rendered": [label for label, _ in images],
            "seconds": round(elapsed, 2),
            "budget": self.budget_status(),
        }
        if result.get("checks"):
            report["checks"] = result["checks"]
        for extra in ("error", "traceback", "stderr_tail", "stdout_tail"):
            if result.get(extra):
                report[extra] = result[extra]

        content: list[dict] = [{"type": "text", "text": json.dumps(report, ensure_ascii=False)}]
        for _label, png in images:
            content.append({
                "type": "image",
                "data": base64.b64encode(png).decode("ascii"),
                "mimeType": "image/png",
            })
        return content, False


def negotiate_protocol(requested: str | None) -> str:
    """Negotiate MCP protocol version cleanly: echo if supported, else return newest supported."""
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOLS:
        return requested
    return SUPPORTED_PROTOCOLS[-1]


def handle_rpc(workspace: BlenderWorkspace, msg: dict) -> dict | None:
    """Process one JSON-RPC 2.0 request/notification. Returns a response dict, or None for notifications."""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if req_id is None:
        return None

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    try:
        if method == "initialize":
            proto = negotiate_protocol(params.get("protocolVersion") if isinstance(params, dict) else None)
            return ok({
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            })
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOL_SCHEMAS})
        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return err(-32602, "tools/call requires params.name")
            content, is_error = workspace.call_tool(params["name"], params.get("arguments"))
            return ok({"content": content, "isError": is_error})
        return err(-32601, f"method not found: {method}")
    except Exception as exc:
        return err(-32603, f"internal error: {type(exc).__name__}: {exc}")


def serve_stdio(workspace: BlenderWorkspace, stdin=None, stdout=None) -> int:
    """Run newline-delimited JSON-RPC 2.0 loop over stdio."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    for raw in in_stream:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {exc}"}}
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue
        if not isinstance(msg, dict):
            continue
        resp = handle_rpc(workspace, msg)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0


def summarize_audit(audit_path: Path, *, final_script_sha256: str | None = None) -> dict:
    """Read audit.jsonl into a compact summary for sample `meta`, collapsing start/end rows per call_id."""
    summary = {
        "tool_calls": 0,
        "previews": 0,
        "blender_seconds": 0.0,
        "budget_exhausted": False,
        "tools": {},
        "previewed_views": [],
        "previewed_final_script": False,
    }
    if not audit_path.is_file():
        return summary
    calls: dict[int, dict] = {}
    legacy_id = 0
    views_seen: set[str] = set()
    for line in audit_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        cid = item.get("call_id")
        if isinstance(cid, int) and cid > 0:
            rec = calls.setdefault(cid, {"tool": item.get("tool", "unknown"), "preview": False})
        else:
            legacy_id -= 1
            rec = calls.setdefault(legacy_id, {"tool": item.get("tool", "unknown"), "preview": False})
        if item.get("tool"):
            rec["tool"] = item["tool"]
        if item.get("charge_preview"):
            rec["preview"] = True
            rec.setdefault("call_cap", item.get("call_cap"))
        if item.get("seconds") is not None and rec["tool"] == "render_preview":
            rec["preview"] = True
            rec["seconds"] = float(item["seconds"])
            for v in item.get("rendered_views") or ():
                views_seen.add(str(v))
            if final_script_sha256 and item.get("script_sha256") == final_script_sha256 and item.get("images", 0) > 0:
                summary["previewed_final_script"] = True
        if item.get("budget_exhausted"):
            summary["budget_exhausted"] = True

    for rec in calls.values():
        tool = rec["tool"]
        summary["tool_calls"] += 1
        summary["tools"][tool] = summary["tools"].get(tool, 0) + 1
        if rec["preview"]:
            summary["previews"] += 1
            if "seconds" in rec:
                summary["blender_seconds"] = round(summary["blender_seconds"] + rec["seconds"], 2)
    summary["previewed_views"] = sorted(views_seen)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="nwb_blender stdio MCP server (internal).")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    workspace = BlenderWorkspace(
        Path(cfg["workspace"]),
        kind=cfg["kind"],
        width=cfg["width"],
        height=cfg["height"],
        duration_ms=cfg.get("duration_ms", 0),
        timestamps=cfg.get("timestamps"),
        budget=cfg.get("budget"),
        audit_path=Path(cfg["audit_path"]) if cfg.get("audit_path") else None,
        device=cfg.get("device"),
        blender_exe=cfg.get("blender_exe"),
        bwrap_exe=cfg.get("bwrap_exe"),
    )
    return serve_stdio(workspace)


if __name__ == "__main__":
    sys.exit(main())
