"""Phase 2 (trusted render & gates): load scene.blend with --disable-autoexec, verify data-level and
3D volume gates, and render deterministic Cycles frames and Z-up novel views.

Usage (inside bwrap):
    blender -b --factory-startup --offline-mode --disable-autoexec --python-exit-code 1 \
        /job/in/scene.blend --python /harness/render.py -- /job/in/render_job.json
"""

import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

VIEWS = {
    "side": (90.0, 10.0),
    "back": (180.0, 10.0),
    "three_quarter": (45.0, 20.0),
    "top": (0.0, 80.0),
}
FORBIDDEN_MODIFIERS = {
    "CLOTH",
    "COLLISION",
    "DYNAMIC_PAINT",
    "EXPLODE",
    "FLUID",
    "MESH_CACHE",
    "MESH_SEQUENCE_CACHE",
    "PARTICLE_INSTANCE",
    "PARTICLE_SYSTEM",
    "SOFT_BODY",
}
FORBIDDEN_GN_NODES = {
    "GeometryNodeIsViewport",
    "GeometryNodeSimulationInput",
    "GeometryNodeSimulationOutput",
    "GeometryNodeBake",
}
ALLOWED_BUILTIN_IMAGE_TYPES = {"RENDER_RESULT", "COMPOSITING"}
FORBIDDEN_IMAGE_SOURCES = {"FILE", "SEQUENCE", "MOVIE", "TILED"}
MAX_IMAGE_DIM = 64
MIN_DEPTH_RATIO = 0.3
MIN_PCA_THICKNESS_RATIO = 0.10
MIN_CHAR_TRIANGLES = 12
VIEW_FOV_DEG = 35.0


def seek_ms(scene, t_ms: float) -> None:
    """Seek using fps=1000, fps_base=1.0 (1 frame = 1 ms exact). Never wraps modulo duration."""
    whole = math.floor(float(t_ms))
    sub = float(t_ms) - whole
    scene.frame_set(whole, subframe=sub)


def _enable_oidn(scene, *, use_gpu: bool = False) -> bool:
    """Enable OpenImageDenoise when supported by this Blender build."""
    has_opt = getattr(bpy.app.build_options, "openimagedenoise", None)
    if has_opt is False:
        scene.cycles.use_denoising = False
        return False
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.cycles.use_denoising = True
        if hasattr(scene.cycles, "denoising_use_gpu"):
            scene.cycles.denoising_use_gpu = bool(use_gpu)
        if hasattr(scene.cycles, "denoising_input_passes"):
            scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
        return True
    except (AttributeError, TypeError, ValueError):
        scene.cycles.use_denoising = False
        return False


def _select_cycles_device(scene, requested: str) -> tuple[str, list[str]]:
    """Select Cycles compute backend ('OPTIX', 'CUDA', or 'CPU')."""
    req = (requested or "auto").strip().lower()
    if req == "cpu":
        scene.cycles.device = "CPU"
        return "CPU", []

    candidates = ("OPTIX", "CUDA") if req == "auto" else (req.upper(),)
    addon = bpy.context.preferences.addons.get("cycles")
    prefs = addon.preferences if addon is not None else None
    if prefs is not None:
        for backend in candidates:
            try:
                prefs.compute_device_type = backend
                prefs.get_devices()
                gpu_devs = [d for d in prefs.devices if d.type == backend]
                if gpu_devs:
                    for d in prefs.devices:
                        d.use = (d.type == backend)
                    scene.cycles.device = "GPU"
                    return backend, [d.name for d in gpu_devs]
            except Exception:
                continue

    if req != "auto":
        raise RuntimeError(f"requested Cycles GPU device {req!r} is not available in this sandbox")
    scene.cycles.device = "CPU"
    return "CPU", []


def _enforce_frame_render_settings(scene, width: int, height: int, samples: int, oidn: bool, use_gpu: bool) -> None:
    """Re-apply deterministic Cycles, view-layer, and color-management settings after every frame seek."""
    scene.render.engine = "CYCLES"
    scene.cycles.device = "GPU" if use_gpu else "CPU"
    scene.cycles.samples = int(samples)
    scene.cycles.seed = 0
    scene.cycles.use_animated_seed = False
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.shading_system = False
    if hasattr(scene.cycles, "use_layer_samples"):
        scene.cycles.use_layer_samples = "IGNORE"
    if hasattr(scene.cycles, "time_limit"):
        scene.cycles.time_limit = 0.0
    scene.cycles.use_denoising = bool(oidn)
    if oidn:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        if hasattr(scene.cycles, "denoising_use_gpu"):
            scene.cycles.denoising_use_gpu = bool(use_gpu)
        if hasattr(scene.cycles, "denoising_input_passes"):
            scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"

    scene.display_settings.display_device = "sRGB"
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0
    if hasattr(scene.view_settings, "use_curve_mapping"):
        scene.view_settings.use_curve_mapping = False
    if hasattr(scene.view_settings, "use_white_balance"):
        scene.view_settings.use_white_balance = False

    scene.render.film_transparent = False
    scene.render.use_compositing = False
    if hasattr(scene, "use_nodes"):
        scene.use_nodes = False
    scene.render.use_sequencer = False
    scene.render.use_stamp = False
    scene.render.use_motion_blur = False
    scene.render.use_border = False
    scene.render.use_crop_to_border = False
    scene.render.use_simplify = False
    if hasattr(scene.render, "use_multiview"):
        scene.render.use_multiview = False
    if hasattr(scene.render, "use_single_layer"):
        scene.render.use_single_layer = True
    scene.render.resolution_x = int(width)
    scene.render.resolution_y = int(height)
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = 1.0
    scene.render.pixel_aspect_y = 1.0
    img_settings = scene.render.image_settings
    img_settings.file_format = "PNG"
    img_settings.color_mode = "RGB"
    img_settings.color_depth = "8"
    if hasattr(img_settings, "color_management"):
        img_settings.color_management = "FOLLOW_SCENE"
    scene.render.use_file_extension = False

    # Background mode renders every enabled view layer even with use_single_layer=True; disable extras.
    vl = bpy.context.view_layer
    for other_vl in scene.view_layers:
        if hasattr(other_vl, "use"):
            other_vl.use = (other_vl == vl)
    if hasattr(vl, "samples"):
        vl.samples = 0
    vl_cycles = getattr(vl, "cycles", None)
    if vl_cycles is not None and hasattr(vl_cycles, "use_denoising"):
        vl_cycles.use_denoising = bool(oidn)


def configure_cycles(scene, width: int, height: int, samples: int, requested_device: str = "auto") -> tuple[bool, str, list[str]]:
    """Force deterministic Cycles rendering with Standard view transform."""
    scene.render.engine = "CYCLES"
    active_device, device_names = _select_cycles_device(scene, requested_device)
    use_gpu = active_device != "CPU"
    oidn = _enable_oidn(scene, use_gpu=use_gpu)
    _enforce_frame_render_settings(scene, width, height, samples, oidn, use_gpu)
    return oidn, active_device, device_names


def _iter_all_node_trees():
    seen = set()
    containers = [
        *list(bpy.data.materials),
        *list(bpy.data.worlds),
        *list(bpy.data.lights),
        *list(bpy.data.scenes),
    ]
    for item in containers:
        nt = getattr(item, "node_tree", None)
        if nt is not None and nt.as_pointer() not in seen:
            seen.add(nt.as_pointer())
            yield f"{type(item).__name__} '{item.name}'", nt
    for ng in bpy.data.node_groups:
        if ng.as_pointer() not in seen:
            seen.add(ng.as_pointer())
            yield f"NodeGroup '{ng.name}'", ng


def _iter_all_anim_datablocks():
    collections = (
        "objects", "meshes", "curves", "surfaces", "metaballs", "materials", "worlds",
        "cameras", "lights", "lightprobes", "shape_keys", "armatures", "collections",
        "scenes", "lattices", "node_groups", "volumes", "hair_curves", "pointclouds",
    )
    for attr in collections:
        block = getattr(bpy.data, attr, None)
        if block is None:
            continue
        for item in block:
            anim = getattr(item, "animation_data", None)
            if anim is not None:
                yield f"{attr}:{item.name}", anim
            nt = getattr(item, "node_tree", None)
            if nt is not None and getattr(nt, "animation_data", None) is not None:
                yield f"{attr}:{item.name}.node_tree", nt.animation_data


_FORBIDDEN_SCENE_ANIM_PREFIXES = (
    "render.",
    "cycles.",
    "view_settings.",
    "display_settings.",
)


def _iter_action_fcurves(action):
    if action is None:
        return
    if hasattr(action, "fcurves"):
        for fc in action.fcurves:
            yield fc
    if hasattr(action, "layers"):
        for layer in action.layers:
            for strip in getattr(layer, "strips", ()):
                for bag in getattr(strip, "channelbags", ()):
                    for fc in getattr(bag, "fcurves", ()):
                        yield fc


def _iter_anim_fcurves(anim):
    if anim is None:
        return
    yield from _iter_action_fcurves(getattr(anim, "action", None))
    for track in getattr(anim, "nla_tracks", ()):
        for strip in getattr(track, "strips", ()):
            yield from _iter_action_fcurves(getattr(strip, "action", None))


def check_data_gates(scene) -> list[str]:
    """Data-level runtime gates inspecting every datablock in the loaded .blend before any evaluation."""
    problems: list[str] = []

    if scene.camera is None or scene.camera.type != "CAMERA":
        problems.append("scene.camera is missing or not a CAMERA")
    if scene.render.fps != 1000 or abs(scene.render.fps_base - 1.0) > 1e-9:
        problems.append(
            f"scene timing must be fps=1000, fps_base=1.0 (got fps={scene.render.fps}, fps_base={scene.render.fps_base})"
        )

    for img in bpy.data.images:
        if img.type in ALLOWED_BUILTIN_IMAGE_TYPES and img.source == "VIEWER" and not img.filepath and not img.packed_file:
            continue
        reasons = []
        if img.source in FORBIDDEN_IMAGE_SOURCES:
            reasons.append(f"source={img.source}")
        if img.packed_file is not None:
            reasons.append("packed_file")
        if img.filepath or getattr(img, "filepath_raw", ""):
            reasons.append("non-empty filepath")
        w, h = int(img.size[0]), int(img.size[1])
        gw = int(getattr(img, "generated_width", 0))
        gh = int(getattr(img, "generated_height", 0))
        if max(w, gw) > MAX_IMAGE_DIM or max(h, gh) > MAX_IMAGE_DIM:
            reasons.append(f"dimensions {max(w, gw)}x{max(h, gh)} > {MAX_IMAGE_DIM}x{MAX_IMAGE_DIM}")
        if reasons:
            problems.append(f"forbidden image '{img.name}': {', '.join(reasons)}")

    if len(bpy.data.libraries) > 0:
        problems.append(f"linked libraries are forbidden ({len(bpy.data.libraries)})")
    if len(bpy.data.movieclips) > 0:
        problems.append(f"movieclips are forbidden ({len(bpy.data.movieclips)})")
    if len(bpy.data.sounds) > 0:
        problems.append(f"sounds are forbidden ({len(bpy.data.sounds)})")
    if len(bpy.data.cache_files) > 0:
        problems.append(f"cache_files are forbidden ({len(bpy.data.cache_files)})")

    for vol in getattr(bpy.data, "volumes", ()):
        if vol.filepath or getattr(vol, "packed_file", None) is not None or getattr(vol, "is_sequence", False):
            problems.append(f"file-backed volume '{vol.name}' is forbidden")

    for font in bpy.data.fonts:
        if font.filepath not in ("", "<builtin>") or font.packed_file is not None:
            problems.append(f"non-builtin font '{font.name}' is forbidden")

    for attr in ("grease_pencils", "grease_pencils_v3"):
        gp_block = getattr(bpy.data, attr, None)
        if gp_block is not None and len(gp_block) > 0:
            problems.append(f"Grease Pencil datablocks are forbidden ({len(gp_block)})")
            break

    for cam in bpy.data.cameras:
        if len(cam.background_images) > 0:
            problems.append(f"camera '{cam.name}' has background_images")

    for obj in bpy.data.objects:
        if obj.type in ("GPENCIL", "GREASEPENCIL"):
            problems.append(f"Grease Pencil object '{obj.name}' is forbidden")
        if obj.type == "EMPTY" and obj.empty_display_type == "IMAGE":
            problems.append(f"image EMPTY object '{obj.name}' is forbidden")
        if obj.rigid_body is not None or obj.rigid_body_constraint is not None:
            problems.append(f"rigid body simulation on '{obj.name}' is forbidden")
        if len(obj.particle_systems) > 0:
            problems.append(f"particle systems on '{obj.name}' are forbidden")
        for mod in obj.modifiers:
            if mod.type in FORBIDDEN_MODIFIERS:
                problems.append(f"forbidden modifier {mod.type} on '{obj.name}'")
            elif mod.type == "OCEAN" and (getattr(mod, "is_cached", False) or getattr(mod, "filepath", "")):
                problems.append(f"cached OCEAN modifier on '{obj.name}' is forbidden")
            elif mod.type == "NODES":
                if getattr(mod, "bake_directory", ""):
                    problems.append(f"Geometry Nodes bake_directory on '{obj.name}' is forbidden")
                for bake in getattr(mod, "bakes", ()):
                    if getattr(bake, "directory", ""):
                        problems.append(f"Geometry Nodes bake cache on '{obj.name}' is forbidden")

    for vl in scene.view_layers:
        if getattr(vl, "use_freestyle", False):
            fs = getattr(vl, "freestyle_settings", None)
            if fs is not None and getattr(fs, "mode", None) == "SCRIPT":
                problems.append(f"Freestyle SCRIPT mode on view layer '{vl.name}' is forbidden")

    for label, anim in _iter_all_anim_datablocks():
        for fc in anim.drivers:
            drv = fc.driver
            if drv is None:
                continue
            if drv.type == "SCRIPTED" and not drv.is_simple_expression:
                problems.append(f"non-simple Python driver on {label}: {drv.expression[:80]!r}")
            if label.startswith("scenes:") and fc.data_path.startswith(_FORBIDDEN_SCENE_ANIM_PREFIXES):
                problems.append(f"driven scene render setting '{fc.data_path}' on {label} is forbidden")
        if label.startswith("scenes:"):
            for fc in _iter_anim_fcurves(anim):
                if fc.data_path.startswith(_FORBIDDEN_SCENE_ANIM_PREFIXES):
                    problems.append(f"animated scene render setting '{fc.data_path}' on {label} is forbidden")

    for label, nt in _iter_all_node_trees():
        for node in nt.nodes:
            bl_id = getattr(node, "bl_idname", "")
            if bl_id == "ShaderNodeScript":
                problems.append(f"ShaderNodeScript (OSL) in {label} is forbidden")
            elif bl_id == "ShaderNodeTexIES":
                if getattr(node, "mode", "") == "EXTERNAL" or bool(getattr(node, "filepath", "")):
                    problems.append(f"external ShaderNodeTexIES in {label} is forbidden")
            elif bl_id.startswith("GeometryNodeImport") or bl_id in FORBIDDEN_GN_NODES:
                problems.append(f"forbidden Geometry Node {bl_id} in {label}")

    return problems


def _const_float_input(sock) -> float | None:
    """Resolve an unlinked float socket or one driven directly by a ShaderNodeValue."""
    if sock is None:
        return None
    if not sock.is_linked:
        try:
            return float(sock.default_value)
        except (TypeError, ValueError):
            return None
    from_node = sock.links[0].from_node
    if getattr(from_node, "bl_idname", "") == "ShaderNodeValue" and from_node.outputs:
        try:
            return float(from_node.outputs[0].default_value)
        except (TypeError, ValueError):
            return None
    return None


def _shader_is_invisible(node, depth: int = 0) -> bool:
    if node is None or depth > 8:
        return False
    bl_id = getattr(node, "bl_idname", "")
    if bl_id in ("ShaderNodeBsdfTransparent", "ShaderNodeHoldout"):
        return True
    if bl_id == "ShaderNodeBsdfPrincipled":
        alpha = _const_float_input(node.inputs.get("Alpha"))
        return alpha is not None and alpha <= 0.02
    if bl_id == "ShaderNodeMixShader":
        fac = _const_float_input(node.inputs.get("Fac"))
        s1 = node.inputs[1].links[0].from_node if len(node.inputs) > 1 and node.inputs[1].is_linked else None
        s2 = node.inputs[2].links[0].from_node if len(node.inputs) > 2 and node.inputs[2].is_linked else None
        invis1 = s1 is None or _shader_is_invisible(s1, depth + 1)
        invis2 = s2 is None or _shader_is_invisible(s2, depth + 1)
        if fac is not None and fac <= 0.02:
            return invis1
        if fac is not None and fac >= 0.98:
            return invis2
        return invis1 and invis2
    return False


def _material_is_invisible(mat) -> bool:
    """Detect materials that paint nothing (Transparent/Holdout/zero-alpha Principled/MixShader)."""
    if mat is None:
        return False
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        return False
    outputs = [n for n in nt.nodes if n.bl_idname == "ShaderNodeOutputMaterial" and n.is_active_output]
    if not outputs:
        outputs = [n for n in nt.nodes if n.bl_idname == "ShaderNodeOutputMaterial"]
    if not outputs:
        return False
    surf = outputs[0].inputs.get("Surface")
    if surf is None or not surf.is_linked:
        return False
    return _shader_is_invisible(surf.links[0].from_node)


def _collect_render_visible_in_layer(lc, parent_hidden: bool = False) -> tuple[set, set]:
    """Return (visible_collections, visible_objects) under a LayerCollection tree, respecting
    exclude, hide_render, indirect_only, and holdout."""
    hidden = (
        parent_hidden
        or lc.exclude
        or lc.collection.hide_render
        or getattr(lc, "indirect_only", False)
        or getattr(lc, "holdout", False)
    )
    vis_cols = set()
    vis_objs = set()
    if not hidden:
        vis_cols.add(lc.collection)
        for obj in lc.collection.objects:
            if (
                not obj.hide_render
                and getattr(obj, "visible_camera", True)
                and not getattr(obj, "is_holdout", False)
                and not getattr(obj, "is_shadow_catcher", False)
            ):
                vis_objs.add(obj)
    for child in lc.children:
        c_cols, c_objs = _collect_render_visible_in_layer(child, hidden)
        vis_cols |= c_cols
        vis_objs |= c_objs
    return vis_cols, vis_objs


def _find_characters_layer(view_layer):
    """Locate the 'Characters' LayerCollection in the active view layer."""
    def walk(lc, parent_hidden: bool):
        hidden = (
            parent_hidden
            or lc.exclude
            or lc.collection.hide_render
            or getattr(lc, "indirect_only", False)
            or getattr(lc, "holdout", False)
        )
        if lc.collection.name == "Characters":
            return lc, hidden
        for child in lc.children:
            found = walk(child, hidden)
            if found is not None:
                return found
        return None

    return walk(view_layer.layer_collection, False)


class _RenderEquivalentSync:
    """Temporarily mirror render visibility, modifier render switches, subsurf render_levels, curve
    render resolution, and instancer render visibility into viewport state so evaluated_depsgraph_get()
    and scene.ray_cast() match Cycles render evaluation."""

    def __init__(self, scene, view_layer, *, camera_only: bool = True):
        self.scene = scene
        self.view_layer = view_layer
        self.camera_only = camera_only
        self._saved_obj: list[tuple] = []
        self._saved_col: list[tuple] = []
        self._saved_lc: list[tuple] = []
        self._saved_mod: list[tuple] = []
        self._saved_curve: list[tuple] = []
        self._saved_simplify: bool = False

    def _sync_layer_collections(self, lc) -> None:
        self._saved_lc.append((lc, lc.hide_viewport))
        lc.hide_viewport = (
            lc.exclude
            or lc.collection.hide_render
            or getattr(lc, "indirect_only", False)
            or getattr(lc, "holdout", False)
        )
        for child in lc.children:
            self._sync_layer_collections(child)

    def __enter__(self):
        self._saved_simplify = self.scene.render.use_simplify
        self.scene.render.use_simplify = False
        for col in bpy.data.collections:
            self._saved_col.append((col, col.hide_viewport))
            col.hide_viewport = col.hide_render
        self._sync_layer_collections(self.view_layer.layer_collection)
        for obj in bpy.data.objects:
            prev_inst = getattr(obj, "show_instancer_for_viewport", True)
            prev_vl_hide = None
            try:
                prev_vl_hide = obj.hide_get(view_layer=self.view_layer)
                obj.hide_set(False, view_layer=self.view_layer)
            except RuntimeError:
                prev_vl_hide = None
            self._saved_obj.append((obj, obj.hide_viewport, prev_inst, prev_vl_hide))
            hidden = obj.hide_render or (self.camera_only and not getattr(obj, "visible_camera", True))
            if getattr(obj, "is_holdout", False) or (self.camera_only and getattr(obj, "is_shadow_catcher", False)):
                hidden = True
            obj.hide_viewport = hidden
            if hasattr(obj, "show_instancer_for_viewport") and hasattr(obj, "show_instancer_for_render"):
                obj.show_instancer_for_viewport = obj.show_instancer_for_render
            for mod in obj.modifiers:
                prev_levels = getattr(mod, "levels", None) if mod.type in ("SUBSURF", "MULTIRES") else None
                self._saved_mod.append((mod, mod.show_viewport, prev_levels))
                mod.show_viewport = mod.show_render
                if prev_levels is not None and hasattr(mod, "render_levels"):
                    mod.levels = mod.render_levels
            if obj.type == "CURVE" and obj.data is not None:
                res_u = getattr(obj.data, "resolution_u", None)
                r_res_u = getattr(obj.data, "render_resolution_u", 0)
                if res_u is not None and r_res_u:
                    self._saved_curve.append((obj.data, res_u))
                    obj.data.resolution_u = r_res_u
        return self

    def __exit__(self, exc_type, exc, tb):
        self.scene.render.use_simplify = self._saved_simplify
        for curve, res_u in self._saved_curve:
            curve.resolution_u = res_u
        for mod, sv, levels in self._saved_mod:
            mod.show_viewport = sv
            if levels is not None:
                mod.levels = levels
        for lc, hv in self._saved_lc:
            lc.hide_viewport = hv
        for col, hv in self._saved_col:
            col.hide_viewport = hv
        for obj, hv, prev_inst, prev_vl_hide in self._saved_obj:
            obj.hide_viewport = hv
            if prev_vl_hide is not None:
                try:
                    obj.hide_set(prev_vl_hide, view_layer=self.view_layer)
                except RuntimeError:
                    pass
            if hasattr(obj, "show_instancer_for_viewport"):
                obj.show_instancer_for_viewport = prev_inst


def _visible_mesh_world_coords(eval_obj, mesh, matrix_world, *, material_override=None) -> tuple[int, np.ndarray]:
    """Return `(visible_triangle_count, Nx3 world coordinates)` using vectorized numpy extraction,
    respecting ViewLayer.material_override, object-linked material slots, invisible materials,
    and zero-area triangles."""
    mesh.calc_loop_triangles()
    n_tris = len(mesh.loop_triangles)
    n_verts = len(mesh.vertices)
    if n_tris == 0 or n_verts == 0:
        return 0, np.empty((0, 3), dtype=np.float64)

    if material_override is not None:
        if _material_is_invisible(material_override):
            return 0, np.empty((0, 3), dtype=np.float64)
        invis: set[int] = set()
    else:
        # Read effective material slots on the object (covers both DATA-linked and OBJECT-linked overrides).
        mats = [slot.material for slot in eval_obj.material_slots]
        invis = {i for i, m in enumerate(mats) if _material_is_invisible(m)}

    tri_verts = np.empty(n_tris * 3, dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices", tri_verts)
    tri_verts = tri_verts.reshape(n_tris, 3)

    coords = np.empty(n_verts * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", coords)
    coords = coords.reshape(n_verts, 3)

    mw = np.array(matrix_world, dtype=np.float64)
    world_coords = coords @ mw[:3, :3].T + mw[:3, 3]

    # Filter out invisible material slots and degenerate zero-area triangles.
    mask = np.ones(n_tris, dtype=bool)
    if invis:
        mat_idx = np.empty(n_tris, dtype=np.int32)
        mesh.loop_triangles.foreach_get("material_index", mat_idx)
        for idx in invis:
            mask &= (mat_idx != idx)
    if not np.any(mask):
        return 0, np.empty((0, 3), dtype=np.float64)

    v0 = world_coords[tri_verts[mask, 0]]
    v1 = world_coords[tri_verts[mask, 1]]
    v2 = world_coords[tri_verts[mask, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    nonzero = areas > 1e-12
    tri_count = int(np.count_nonzero(nonzero))
    if tri_count == 0:
        return 0, np.empty((0, 3), dtype=np.float64)

    valid_tris = tri_verts[mask][nonzero]
    used_indices = np.unique(valid_tris)
    return tri_count, world_coords[used_indices]


def inspect_characters(scene) -> tuple[list[str], dict, dict]:
    """Validate Characters collection and render-equivalent 3D volume at t=0."""
    problems: list[str] = []
    seek_ms(scene, 0)
    view_layer = bpy.context.view_layer
    found = _find_characters_layer(view_layer)
    if found is None:
        return ["'Characters' collection not found in active scene"], {"characters": []}, {}
    chars_lc, chars_hidden = found
    if chars_hidden:
        return ["'Characters' collection is excluded or hidden from render"], {"characters": []}, {}

    child_lcs = list(chars_lc.children)
    if not child_lcs:
        return ["'Characters' collection must contain at least one named child collection per character"], {
            "characters": []
        }, {}

    char_info_list = []
    all_world_chunks: list[np.ndarray] = []
    all_char_objects: set = set()
    per_char_centers: list[Vector] = []

    with _RenderEquivalentSync(scene, view_layer, camera_only=True):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        depsgraph.update()
        ref_cam_eval = scene.camera.evaluated_get(depsgraph)
        ref_cam_pos_t0 = ref_cam_eval.matrix_world.translation.copy()
        cam_inv = np.array(ref_cam_eval.matrix_world.inverted(), dtype=np.float64)
        layer_mat_override = getattr(view_layer, "material_override", None)

        char_specs = []
        for child_lc in child_lcs:
            _, vis_objs = _collect_render_visible_in_layer(child_lc, False)
            all_char_objects |= vis_objs
            char_specs.append((child_lc.collection.name, vis_objs))

        for name, vis_objs in char_specs:
            if not name.strip():
                problems.append("character collection has an empty name")
            world_chunks: list[np.ndarray] = []
            tri_total = 0
            obj_count = 0

            for inst in depsgraph.object_instances:
                orig = inst.object.original
                if inst.is_instance:
                    # For instances, ONLY the instancer object's membership in this character counts
                    # (never external instances referencing a character's source object).
                    parent_orig = inst.parent.original if inst.parent is not None else None
                    if parent_orig not in vis_objs or parent_orig.hide_render:
                        continue
                    all_char_objects.add(orig)
                else:
                    if orig not in vis_objs or orig.hide_render:
                        continue
                if inst.object.type not in ("MESH", "CURVE", "SURFACE", "META", "FONT"):
                    continue
                if (
                    not getattr(inst.object, "visible_camera", True)
                    or getattr(inst.object, "is_holdout", False)
                    or getattr(inst.object, "is_shadow_catcher", False)
                ):
                    continue

                mesh = None
                try:
                    mesh = inst.object.to_mesh()
                    if mesh is None or len(mesh.vertices) == 0:
                        continue
                    tris, pts = _visible_mesh_world_coords(
                        inst.object, mesh, inst.matrix_world, material_override=layer_mat_override,
                    )
                    if tris == 0 or pts.shape[0] == 0:
                        continue
                    tri_total += tris
                    obj_count += 1
                    world_chunks.append(pts)
                finally:
                    if mesh is not None:
                        inst.object.to_mesh_clear()

            if not world_chunks:
                width = height = depth = ratio = pca_ratio = 0.0
                framing = None
            else:
                pts = np.concatenate(world_chunks, axis=0)
                all_world_chunks.append(pts)
                wmin = pts.min(axis=0)
                wmax = pts.max(axis=0)
                per_char_centers.append(Vector(((wmin + wmax) * 0.5).tolist()))

                cam_pts = pts @ cam_inv[:3, :3].T + cam_inv[:3, 3]
                csize = cam_pts.max(axis=0) - cam_pts.min(axis=0)
                width, height, depth = float(csize[0]), float(csize[1]), float(csize[2])
                ratio = depth / max(width, 1e-9)

                # Oriented minimum-extent check via SVD/PCA to catch tilted 2D flat cutouts.
                centered = pts - pts.mean(axis=0)
                if centered.shape[0] >= 3:
                    _, _, vt = np.linalg.svd(centered, full_matrices=False)
                    proj = centered @ vt.T
                    extents = np.sort(proj.max(axis=0) - proj.min(axis=0))
                    pca_ratio = float(extents[0] / max(float(extents[1]), 1e-9))
                else:
                    pca_ratio = 0.0

                # Subsample up to 2048 points for NDC framing summary.
                sample_pts = pts[:: max(1, pts.shape[0] // 2048)]
                ndcs = [world_to_camera_view(scene, ref_cam_eval, Vector(p.tolist())) for p in sample_pts]
                framing = {
                    "x_min": round(min(float(n.x) for n in ndcs), 3),
                    "x_max": round(max(float(n.x) for n in ndcs), 3),
                    "y_min": round(min(float(n.y) for n in ndcs), 3),
                    "y_max": round(max(float(n.y) for n in ndcs), 3),
                    "in_front_fraction": round(float(np.mean(cam_pts[:, 2] < 0.0)), 3),
                }

            char_info_list.append({
                "name": name,
                "objects": obj_count,
                "triangles": tri_total,
                "width": round(width, 4),
                "height": round(height, 4),
                "depth": round(depth, 4),
                "ratio": round(ratio, 4),
                "pca_ratio": round(pca_ratio, 4),
                "framing": framing,
            })

            label = name or "<unnamed>"
            if tri_total < MIN_CHAR_TRIANGLES:
                problems.append(f"{label} has {tri_total} visible triangles (minimum {MIN_CHAR_TRIANGLES})")
            elif not (ratio >= MIN_DEPTH_RATIO):
                problems.append(f"{label} is flat: depth/width {ratio:.2f} < {MIN_DEPTH_RATIO}")
            elif not (pca_ratio >= MIN_PCA_THICKNESS_RATIO):
                problems.append(f"{label} is flat (tilted sheet): thickness ratio {pca_ratio:.2f} < {MIN_PCA_THICKNESS_RATIO}")

    all_pts = np.concatenate(all_world_chunks, axis=0) if all_world_chunks else np.empty((0, 3), dtype=np.float64)
    geom = {
        "world_pts": all_pts,
        "char_objects": all_char_objects,
        "char_centers": per_char_centers,
        "ref_cam_pos": ref_cam_pos_t0,
    }
    return problems, {"characters": char_info_list}, geom


def _bounding_sphere(pts: np.ndarray) -> tuple[Vector, float]:
    bmin = pts.min(axis=0)
    bmax = pts.max(axis=0)
    center_arr = (bmin + bmax) * 0.5
    radius = float(np.linalg.norm(pts - center_arr, axis=1).max()) if pts.shape[0] else 0.0
    return Vector(center_arr.tolist()), max(radius, 1e-6)


def render_novel_view(
    scene,
    view_name: str,
    out_path: Path,
    geom: dict,
    width: int,
    height: int,
    samples: int,
    oidn: bool,
    use_gpu: bool,
) -> list[str]:
    """Render one Z-up novel view at t=0, disabling camera-bound timeline markers and iteratively
    hiding non-character occluders."""
    pts = geom.get("world_pts")
    if pts is None or pts.shape[0] == 0:
        return []
    view_layer = bpy.context.view_layer
    center, radius = _bounding_sphere(pts)
    # Reuse the evaluated reference camera position captured at t=0 so animated cameras do not shift novel views.
    ref_pos = geom["ref_cam_pos"].copy() if geom.get("ref_cam_pos") is not None else scene.camera.matrix_world.translation.copy()
    front = ref_pos - center
    front.z = 0.0
    if front.length_squared < 1e-12:
        front = Vector((0.0, -1.0, 0.0))
    front.normalize()

    yaw_deg, elev_deg = VIEWS[view_name]
    horiz = Matrix.Rotation(math.radians(yaw_deg), 3, "Z") @ front
    elev = math.radians(elev_deg)
    up = Vector((0.0, 0.0, 1.0))
    direction = (horiz * math.cos(elev) + up * math.sin(elev)).normalized()

    fov_rad = math.radians(VIEW_FOV_DEG)
    half_v = fov_rad * 0.5
    half_h = math.atan(math.tan(half_v) * (width / max(height, 1)))
    half = min(half_v, half_h)
    dist = (radius / math.sin(half)) * 1.05
    cam_pos = center + direction * dist

    cam_data = bpy.data.cameras.new(f"__nwb_view_{view_name}")
    cam_data.sensor_fit = "VERTICAL"
    cam_data.angle = fov_rad
    cam_data.clip_start = max(dist * 1e-3, 0.01)
    cam_data.clip_end = dist + radius * 100.0
    cam_obj = bpy.data.objects.new(f"__nwb_view_{view_name}", cam_data)
    cam_obj.location = cam_pos
    cam_obj.rotation_euler = (center - cam_pos).to_track_quat("-Z", "Y").to_euler()
    scene.collection.objects.link(cam_obj)

    char_objects = geom.get("char_objects") or set()
    targets = list(geom.get("char_centers") or [center])
    if center not in targets:
        targets.append(center)

    saved_markers = [(m, m.camera) for m in scene.timeline_markers]
    hidden: list[tuple] = []
    hidden_set: set = set()
    prev_cam = scene.camera
    try:
        # Clear camera-bound timeline markers so frame_set(0) / render cannot snap back to ref_cam.
        for m, _ in saved_markers:
            m.camera = None
        seek_ms(scene, 0)

        with _RenderEquivalentSync(scene, view_layer, camera_only=True):
            depsgraph = bpy.context.evaluated_depsgraph_get()
            depsgraph.update()
            # Map instanced source objects back to non-character instancer parents for ray_cast occluders.
            instancer_by_source: dict = {}
            for inst in depsgraph.object_instances:
                if inst.is_instance and inst.parent is not None:
                    p_orig = inst.parent.original
                    if p_orig not in char_objects:
                        instancer_by_source.setdefault(inst.object.original, set()).add(p_orig)

            for _ in range(64):
                found_new = False
                for target in targets:
                    vec = target - cam_pos
                    max_dist = vec.length - 1e-4
                    if max_dist <= 0.0:
                        continue
                    ray_dir = vec.normalized()
                    hit, _loc, _norm, _idx, hit_obj, _mat = scene.ray_cast(
                        depsgraph, cam_pos, ray_dir, distance=max_dist
                    )
                    if not hit or hit_obj is None:
                        continue
                    orig = hit_obj.original
                    if orig in char_objects:
                        continue
                    to_hide = [orig]
                    if orig in instancer_by_source:
                        to_hide.extend(instancer_by_source[orig])
                    for candidate in to_hide:
                        if candidate in char_objects or candidate in hidden_set:
                            continue
                        hidden.append((candidate, candidate.hide_render))
                        hidden_set.add(candidate)
                        candidate.hide_render = True
                        candidate.hide_viewport = True
                        found_new = True
                if not found_new:
                    break
                depsgraph.update()

        scene.camera = cam_obj
        _enforce_frame_render_settings(scene, width, height, samples, oidn, use_gpu)
        if scene.camera != cam_obj:
            raise RuntimeError("scene.camera was overridden before novel view render")
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True, layer=view_layer.name)
        return [o.name for o, _ in hidden][:50]
    finally:
        for m, m_cam in saved_markers:
            m.camera = m_cam
        scene.camera = prev_cam
        for orig, prev_hide_render in hidden:
            orig.hide_render = prev_hide_render
        scene.collection.objects.unlink(cam_obj)
        bpy.data.objects.remove(cam_obj, do_unlink=True)
        bpy.data.cameras.remove(cam_data, do_unlink=True)
        bpy.context.evaluated_depsgraph_get().update()


def _render_at(scene, t_ms: float, out_path: Path, width: int, height: int, samples: int, oidn: bool, use_gpu: bool) -> None:
    seek_ms(scene, t_ms)
    _enforce_frame_render_settings(scene, width, height, samples, oidn, use_gpu)
    scene.render.filepath = str(out_path)
    bpy.ops.render.render(write_still=True, layer=bpy.context.view_layer.name)


def _gif_schedule(duration_ms: int, fps: int) -> list[tuple[float, int]]:
    """Compute `(timestamp_ms, delay_ms)` frames whose GIF centisecond delays sum to `duration_ms`."""
    total_cs = max(1, round(duration_ms / 10.0))
    count = max(1, round(duration_ms * fps / 1000.0))
    edges = [round(k * total_cs / count) for k in range(count + 1)]
    schedule: list[tuple[float, int]] = []
    for k in range(count):
        delay_cs = max(1, edges[k + 1] - edges[k])
        schedule.append((edges[k] * 10.0, delay_cs * 10))
    # Adjust last delay if min-clamping caused overshoot on ultra-short durations.
    diff_ms = sum(d for _, d in schedule) - total_cs * 10
    if diff_ms != 0 and schedule[-1][1] - diff_ms >= 10:
        t_last, d_last = schedule[-1]
        schedule[-1] = (t_last, d_last - diff_ms)
    return schedule


def main() -> int:
    argv = sys.argv
    if "--" not in argv:
        print("render.py: missing -- <render_job.json>", file=sys.stderr)
        return 2
    job_path = Path(argv[argv.index("--") + 1])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    result_out = Path(job["result_out"])

    width = int(job["width"])
    height = int(job["height"])
    samples = int(job["samples"])
    preview_samples = int(job.get("preview_samples", samples))
    mode = job.get("mode", "full")  # "full" or "preview"
    animated = bool(job.get("animated", False))
    duration_ms = int(job.get("duration_ms", 0))
    times = [float(t) for t in job.get("times", [0])]
    views = [v for v in job.get("views", []) if v in VIEWS]
    preview_fps = int(job.get("preview_fps", 12))
    requested_device = str(job.get("device", "auto"))

    scene = bpy.context.scene
    data_gates = check_data_gates(scene)
    # Short-circuit BEFORE any scene evaluation/depsgraph update when data-level security gates fail.
    if data_gates:
        evidence = {
            "gates": data_gates,
            "oidn": False,
            "device": requested_device.upper() if requested_device != "auto" else "CPU",
            "gpu_devices": [],
            "scene": {"characters": []},
            "frames": [],
            "views": [],
            "determinism": [],
            "loop": [],
            "gif_frames": [],
        }
        result_out.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
        return 0

    oidn, active_device, device_names = configure_cycles(scene, width, height, samples, requested_device)
    use_gpu = active_device != "CPU"

    char_problems, scene_stats, geom = inspect_characters(scene)
    gates = list(char_problems)

    evidence: dict = {
        "gates": gates,
        "oidn": oidn,
        "device": active_device,
        "gpu_devices": device_names,
        "scene": scene_stats,
        "frames": [],
        "views": [],
        "determinism": [],
        "loop": [],
        "gif_frames": [],
    }

    # In preview mode, still render even if character volume/collection gates failed so the agent can see
    # its framing and depth mistakes. In full mode, render full outputs only when all gates pass.
    if mode == "preview" or not gates:
        for i, t in enumerate(times):
            fname = f"frame_{i:02d}.png"
            _render_at(scene, t, out_dir / fname, width, height, samples, oidn, use_gpu)
            evidence["frames"].append({"file": fname, "t": int(t) if float(t).is_integer() else t})

        if views and geom.get("world_pts") is not None and geom["world_pts"].shape[0] > 0:
            for view_name in views:
                vname = f"view_{view_name}.png"
                hidden = render_novel_view(scene, view_name, out_dir / vname, geom, width, height, samples, oidn, use_gpu)
                evidence["views"].append({"file": vname, "view": view_name, "t": 0, "hidden": hidden})

        if mode == "full":
            if animated and len(times) >= 2:
                repeat_indices = list(dict.fromkeys([len(times) - 1, (len(times) - 1) // 2]))
            else:
                repeat_indices = [0]
            for ri, idx in enumerate(repeat_indices):
                t = times[idx]
                dname = f"det_{ri:02d}.png"
                _render_at(scene, t, out_dir / dname, width, height, samples, oidn, use_gpu)
                evidence["determinism"].append({"file": dname, "frame_index": idx, "t": t})

            if animated and duration_ms > 0:
                for i, t in enumerate(times):
                    lname = f"loop_{i:02d}.png"
                    _render_at(scene, t + duration_ms, out_dir / lname, width, height, samples, oidn, use_gpu)
                    evidence["loop"].append({"file": lname, "frame_index": i, "t": t, "t_wrapped": t + duration_ms})

                for k, (t_ms, delay_ms) in enumerate(_gif_schedule(duration_ms, preview_fps)):
                    gname = f"gif_{k:03d}.png"
                    _render_at(scene, t_ms, out_dir / gname, width, height, preview_samples, oidn, use_gpu)
                    evidence["gif_frames"].append({"file": gname, "t": round(t_ms, 2), "duration_ms": delay_ms})

    result_out.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
