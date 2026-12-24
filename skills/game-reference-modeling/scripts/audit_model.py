"""Read a model in an isolated Blender background session. No save or external services."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
import numpy as np


def load_model(path):
    if not bpy.app.background or bpy.data.filepath or "--factory-startup" not in sys.argv:
        raise RuntimeError("请使用独立的后台进程和 --factory-startup，模型路径放在 -- 之后")
    if not path.is_file():
        raise FileNotFoundError(path.name)
    suffix = path.suffix.lower()
    if suffix == ".blend":
        status = bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
    elif suffix in (".glb", ".gltf", ".fbx"):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if suffix == ".fbx":
            status = bpy.ops.import_scene.fbx(filepath=str(path), anim_offset=0)
        else:
            status = bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        raise ValueError("仅支持 .blend / .fbx / .glb / .gltf")
    if "FINISHED" not in status:
        raise RuntimeError("导入未完成")


def inspect_mesh(obj, factor):
    mesh = obj.to_mesh()
    try:
        # 未倒角的引导线常常远大于成品，只有求值成面的曲线才参与轮廓。
        if not len(mesh.vertices) or (obj.type != "MESH" and not mesh.polygons):
            return None
        coords = np.empty((len(mesh.vertices), 3), dtype=np.float32)
        mesh.vertices.foreach_get("co", coords.ravel())
        transform = np.asarray(obj.matrix_world)
        # A 3-column contraction avoids padded BLAS matrices on Apple silicon.
        coords = (np.einsum("ij,nj->ni", transform[:3, :3], coords) + transform[:3, 3]) * factor
        if not np.isfinite(coords).all():
            raise ValueError("发现非有限坐标 " + obj.name)
        mesh.calc_loop_triangles()
        return dict(name=obj.name, vertices=len(coords), triangles=len(mesh.loop_triangles),
                    min_m=coords.min(0).tolist(), max_m=coords.max(0).tolist(),
                    uv_channels=len(mesh.uv_layers), materials=[m.name if m else None for m in mesh.materials])
    finally:
        obj.to_mesh_clear()


def audit(path, frame, exclude=()):
    load_model(path)
    scene = bpy.context.scene
    scene.frame_set(frame)
    graph = bpy.context.evaluated_depsgraph_get()
    meshes, rigs = [], []
    skipped = set(exclude)
    if skipped.difference(scene.objects.keys()):
        raise ValueError("排除对象不存在，请核对完整对象名")
    for obj in scene.objects:
        if obj.hide_render or obj.name in skipped:
            continue
        if obj.type == "ARMATURE":
            rigs.append(dict(name=obj.name, bones=len(obj.data.bones)))
        if obj.type in {"MESH", "CURVE", "SURFACE", "FONT"}:
            data = inspect_mesh(obj.evaluated_get(graph), scene.unit_settings.scale_length)
            if data:
                data["source_type"] = obj.type
                meshes.append(data)
    if not meshes:
        raise ValueError("指定帧没有可检查的网格")
    low = np.min([item["min_m"] for item in meshes], axis=0)
    high = np.max([item["max_m"] for item in meshes], axis=0)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    images = []
    for image in bpy.data.images:
        if image.source != "FILE":
            continue
        original = Path(bpy.path.abspath(image.filepath, library=image.library))
        state = "packed" if image.packed_file else "local" if original.is_file() else "missing"
        images.append(dict(name=image.name, state=state, color_space=image.colorspace_settings.name))
    return dict(file=path.name, sha256=digest, frame=frame, blender=bpy.app.version_string, excluded=sorted(skipped),
                size_m=(high-low).tolist(), min_m=low.tolist(), max_m=high.tolist(), meshes=meshes,
                triangles=sum(item["triangles"] for item in meshes), armatures=rigs, images=images)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path)
    parser.add_argument("--exclude", action="append", default=[], help="按完整对象名排除布景，可重复指定")
    parser.add_argument("--frame", type=int, default=1)
    parser.add_argument("--height-m", type=float)
    parser.add_argument("--tolerance-m", type=float)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if (args.height_m is None) != (args.tolerance_m is None):
        raise ValueError("目标高度和允许误差需要同时指定")
    if args.height_m is not None:
        if not all(map(math.isfinite, [args.height_m, args.tolerance_m])) or args.height_m <= 0 or args.tolerance_m < 0:
            raise ValueError("目标高度或允许误差无效")
    result = audit(args.model.resolve(), args.frame, args.exclude)
    print("MODEL_AUDIT", json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)
    if args.height_m is not None and abs(result["size_m"][2] - args.height_m) > args.tolerance_m:
        raise ValueError("实际高度超出指定范围")


if __name__ == "__main__":
    main()
