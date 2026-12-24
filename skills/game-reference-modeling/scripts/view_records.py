"""只核对本地多视图记录。相似度及艺术效果仍须实际看图。"""
import hashlib
import json
import math
import re


def image_digests(folder):
    """核对整组视图，防止混入同名旧图。"""
    result = {}
    for name in ("front", "side", "back"):
        image = folder / (name + ".png")
        if not image.is_file():
            raise ValueError("缺少基准视图 " + name)
        digest = hashlib.sha256()
        with image.open("rb") as stream:
            for block in iter(lambda: stream.read(1048576), b""):
                digest.update(block)
        result[name] = digest.hexdigest()
    return result


def load_reference(path, exclude):
    """返回固定的机位和来源。保留无图像摘要旧版，但不得把它标为已验证。"""
    raw = path.read_bytes()
    ref = json.loads(raw)
    if not isinstance(ref, dict) or not re.fullmatch("[0-9a-f]{64}", str(ref.get("sha256"))):
        raise ValueError("缺少有效的基准模型摘要")
    if sorted(set(exclude)) != ref.get("excluded", []):
        raise ValueError("排除对象与基准不一致，请按同一范围复拍")
    faces = {(0, -1, 0): "-Y", (0, 1, 0): "+Y", (1, 0, 0): "+X", (-1, 0, 0): "-X"}
    views = ref.get("camera_directions")
    front = views.get("front") if isinstance(views, dict) else None
    if not isinstance(front, list) or front not in [list(v) for v in faces]:
        raise ValueError("正视方向无效")
    x, y, _ = front
    if views.get("side") != [-y, x, 0] or views.get("back") != [-x, -y, 0]:
        raise ValueError("三视图机位不一致，需核对基准")
    frame, pixels, span = (ref.get(k) for k in ("frame", "pixels", "span_m"))
    if (type(frame) is not int or type(pixels) is not int or not 128 <= pixels <= 4096
            or type(span) not in (int, float) or not math.isfinite(span) or span <= 0):
        raise ValueError("基准拍摄参数无效")
    digests = image_digests(path.parent)
    recorded = "view_sha256" in ref
    if recorded and ref["view_sha256"] != digests:
        raise ValueError("基准视图与记录不符，需核对来源或重新拍摄")
    source = dict(model_sha256=ref["sha256"], record_sha256=hashlib.sha256(raw).hexdigest(),
                  view_sha256=digests, recorded_images_match=recorded)
    return ref, faces[tuple(front)], source


def verify_unchanged(path, source):
    if (image_digests(path.parent) != source["view_sha256"] or
            hashlib.sha256(path.read_bytes()).hexdigest() != source["record_sha256"]):
        raise ValueError("渲染期间基准发生变化，不能接受本次对照")
