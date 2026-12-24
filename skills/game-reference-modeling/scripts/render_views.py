"""Offline Blender orthographic shape check. Output goes into a new directory only."""
import argparse
import json
import math
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from audit_model import audit
from view_records import image_digests, load_reference, verify_unchanged


def shape_studio(result, center, span, pixels):
    source = bpy.context.scene
    graph = bpy.context.evaluated_depsgraph_get()
    # Normalize only this temporary studio so a watch and a city block get equal lighting.
    fit = Matrix.Scale(1 / span, 4) @ Matrix.Translation(-center)
    fit = fit @ Matrix.Scale(source.unit_settings.scale_length, 4)
    scene = bpy.data.scenes.new("Shape check")
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    scene.cycles.max_bounces = 1
    scene.render.resolution_percentage = 100
    scene.render.resolution_x = scene.render.resolution_y = pixels
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.render.use_compositing = False
    scene.render.use_sequencer = False
    scene.world = bpy.data.worlds.new("Diffusion")
    scene.world.color = (0.45, 0.45, 0.45)
    material = bpy.data.materials.new("Neutral clay")
    material.diffuse_color = (0.58, 0.58, 0.58, 1.0)
    material.roughness = 0.88
    for entry in result["meshes"]:
        shape = source.objects[entry["name"]].evaluated_get(graph)
        mesh = bpy.data.meshes.new_from_object(shape, depsgraph=graph)
        mesh.materials.clear()
        mesh.materials.append(material)
        obj = bpy.data.objects.new("Sample", mesh)
        scene.collection.objects.link(obj)
        obj.matrix_world = fit @ shape.matrix_world
    camera = bpy.data.cameras.new("Orthographic")
    camera.type = "ORTHO"
    camera.ortho_scale = 1.0
    scene.camera = bpy.data.objects.new("Camera", camera)
    scene.collection.objects.link(scene.camera)
    lamp = bpy.data.lights.new("Soft box", "AREA")
    lamp.energy = 65
    lamp.size = 1.5
    light = bpy.data.objects.new("Key", lamp)
    scene.collection.objects.link(light)
    return scene, light


def framing(args):
    """单次预览可自动取景。跨版本对照冻结基准镜头，包括旧版记录里的隐含中心。"""
    if not args.match:
        return None, None
    if any(value is not None for value in (args.frame, args.front, args.span_m, args.pixels)):
        raise ValueError("--match 不能覆盖基准拍摄参数")
    ref, args.front, source = load_reference(args.match, args.exclude)
    args.frame, args.pixels, args.span_m = ref["frame"], ref["pixels"], ref["span_m"]
    if "center_m" in ref:
        center = Vector(ref["center_m"])
    else:
        center = (Vector(ref["min_m"]) + Vector(ref["max_m"])) * 0.5
    if len(center) != 3 or not all(map(math.isfinite, center)):
        raise ValueError("基准中心无效")
    return center, source


def silhouette_delta(reference, current, pixels):
    """只比较本工具同机位的透明灰模，边界使用屏幕坐标。"""
    masks, boxes = [], []
    for path in (reference, current):
        image = bpy.data.images.load(str(path), check_existing=False)
        try:
            if tuple(image.size) != (pixels, pixels) or image.depth != 32:
                raise ValueError("需要同分辨率的透明灰模 PNG")
            rgba = np.empty(pixels * pixels * 4, dtype=np.float32)
            image.pixels.foreach_get(rgba)
            mask = rgba.reshape(pixels, pixels, 4)[::-1, :, 3] >= 0.5
            rows = np.flatnonzero(mask.any(axis=1))
            cols = np.flatnonzero(mask.any(axis=0))
            if not len(rows) or mask.all():
                raise ValueError("视图缺少可比较的轮廓")
            masks.append(mask)
            boxes.append(np.array([cols[0], rows[0], cols[-1], rows[-1]]))
        finally:
            bpy.data.images.remove(image)
    overlap = np.count_nonzero(masks[0] & masks[1])
    union = np.count_nonzero(masks[0] | masks[1])
    return dict(mask_iou=round(overlap / union, 6), delta_ltrb_px=(boxes[1] - boxes[0]).tolist())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path)
    parser.add_argument("--exclude", action="append", default=[], help="按完整对象名排除布景，可重复指定")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--match", type=Path, help="基准灰模的 views.json，固定同机位并比较透明轮廓")
    parser.add_argument("--frame", type=int)
    parser.add_argument("--pixels", type=int)
    parser.add_argument("--span-m", type=float)
    parser.add_argument("--front", choices=("-Y", "+Y", "-X", "+X"))
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    out = args.out.resolve()
    if out.exists():
        raise FileExistsError("请选择尚不存在的输出目录")
    center, source = framing(args)
    pixels = args.pixels if args.pixels is not None else 768
    if not 128 <= pixels <= 4096:
        raise ValueError("请在 128 到 4096 像素之间选择边长")
    result = audit(args.model.resolve(), args.frame if args.frame is not None else 1, args.exclude)
    low, high = Vector(result["min_m"]), Vector(result["max_m"])
    if center is None:
        center = (low + high) * 0.5
    extent = max(result["size_m"])
    span = args.span_m if args.span_m is not None else 1.08 * extent
    if not math.isfinite(span) or extent <= 0 or span <= extent:
        raise ValueError("取景宽度需大于模型最大边长，单位为米")
    if max(abs(x) for point in (low, high) for x in point - center) >= span / 2:
        raise ValueError("模型超出基准取景，请检查单位、位置或用同一宽度重拍各版")
    scene, light = shape_studio(result, center, span, pixels)
    face = args.front or "-Y"
    front = Vector((1, 0, 0)) if face.endswith("X") else Vector((0, 1, 0))
    if face.startswith("-"):
        front.negate()
    up = Vector((0, 0, 1))
    views = {"front": front, "side": up.cross(front), "back": -front}
    out.mkdir(parents=True, exist_ok=False)
    for name, direction in views.items():
        scene.camera.location = direction * 2
        scene.camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
        light.location = direction * 1.5 + up * 1.1 - up.cross(direction) * 0.75
        light.rotation_euler = (-light.location).to_track_quat("-Z", "Y").to_euler()
        path = out / (name + ".png")
        scene.render.filepath = str(path)
        status = bpy.ops.render.render(scene=scene.name, write_still=True)
        if "FINISHED" not in status or not path.is_file():
            raise RuntimeError("视图生成失败 " + name)
        if args.match:
            result.setdefault("comparison", {})[name] = silhouette_delta(args.match.parent / path.name, path, pixels)
    result.update(span_m=span, pixels=pixels, center_m=list(center), camera_directions={k: list(v) for k, v in views.items()})
    result["view_sha256"] = image_digests(out)
    if source:
        verify_unchanged(args.match, source)
        result["reference"] = source
    with (out / "views.json").open("x") as target:
        json.dump(result, target, ensure_ascii=False, indent=2, allow_nan=False)
    print("MODEL_VIEWS_OK", result["file"], "span_m", span, "frame", result["frame"], flush=True)


if __name__ == "__main__":
    main()
