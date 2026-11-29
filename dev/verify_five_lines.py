"""五线结构解析的合成骨架鲁棒性验证（Blender 内运行，不保存文件）。

覆盖：无命名、单侧不对称、带旋转/缩放（含厘米单位 + 0.01 缩放）的骨架。
输出 FIVE_* / PASS / FAIL 行。
"""

import os
import sys

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}", flush=True)


BONES = [
    ("Hips", None, (0.0, 0.0, 0.95)),
    ("Spine", "Hips", (0.0, 0.0, 1.20)),
    ("Chest", "Spine", (0.0, 0.0, 1.45)),
    ("Neck", "Chest", (0.0, 0.0, 1.60)),
    ("Head", "Neck", (0.0, 0.0, 1.75)),
    ("LeftShoulder", "Chest", (0.06, 0.0, 1.45)),
    ("LeftArm", "LeftShoulder", (0.18, 0.0, 1.45)),
    ("LeftForeArm", "LeftArm", (0.42, 0.0, 1.40)),
    ("LeftHand", "LeftForeArm", (0.64, 0.0, 1.35)),
    ("RightShoulder", "Chest", (-0.06, 0.0, 1.45)),
    ("RightArm", "RightShoulder", (-0.18, 0.0, 1.45)),
    ("RightForeArm", "RightArm", (-0.42, 0.0, 1.40)),
    ("RightHand", "RightForeArm", (-0.64, 0.0, 1.35)),
    ("LeftUpLeg", "Hips", (0.10, 0.0, 0.92)),
    ("LeftLeg", "LeftUpLeg", (0.10, 0.0, 0.50)),
    ("LeftFoot", "LeftLeg", (0.10, 0.0, 0.08)),
    ("RightUpLeg", "Hips", (-0.10, 0.0, 0.92)),
    ("RightLeg", "RightUpLeg", (-0.10, 0.0, 0.50)),
    ("RightFoot", "RightLeg", (-0.10, 0.0, 0.08)),
]


def build_armature(name, factor=1.0, rotation=(0, 0, 0), scale=1.0,
                   raise_left_arm=False, local_y_up=False):
    data = bpy.data.armatures.new(f"{name}_data")
    armature = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    armature.rotation_euler = rotation
    armature.scale = (scale, scale, scale)
    bpy.ops.object.mode_set(mode="EDIT")
    for bone_name, parent, head in BONES:
        if local_y_up:
            # 局部 Y 轴向上（UE/XPS 常见），再由物体 +90°X 旋转回世界 Z 上
            head = Vector((head[0], head[2], 0.0)) * factor
            tail = head + Vector((0.0, 0.12, 0.0)) * factor
        else:
            head = Vector(head) * factor
            tail = head + Vector((0.0, 0.0, 0.12)) * factor
        if raise_left_arm and bone_name in ("LeftArm", "LeftForeArm", "LeftHand"):
            head += Vector((0.0, 0.30, 0.50)) * factor
            tail += Vector((0.0, 0.30, 0.50)) * factor
        bone = data.edit_bones.new(bone_name)
        bone.head = head
        bone.tail = tail
        if parent:
            bone.parent = data.edit_bones[parent]
    bpy.ops.object.mode_set(mode="OBJECT")
    armature.select_set(False)
    return armature


def build_unnamed():
    """无 L/R 命名的骨架：五线解析仍应分出左右。"""
    mapping = {}
    for index, (name, parent, head) in enumerate(BONES):
        mapping[name] = (f"Bone{index:02d}",
                         mapping[parent][0] if parent in mapping else None)
    data = bpy.data.armatures.new("Unnamed_data")
    armature = bpy.data.objects.new("Unnamed", data)
    bpy.context.scene.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    positions = {name: head for name, _parent, head in BONES}
    for name, _parent, _head in BONES:
        new_name = mapping[name][0]
        parent_name = mapping[name][1]
        bone = data.edit_bones.new(new_name)
        bone.head = Vector(positions[name])
        bone.tail = bone.head + Vector((0.0, 0.0, 0.12))
        if parent_name:
            bone.parent = data.edit_bones[parent_name]
    bpy.ops.object.mode_set(mode="OBJECT")
    armature.select_set(False)
    return armature


def load_addon():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
        submodule_search_locations=[ROOT])
    module = importlib.util.module_from_spec(spec)
    sys.modules["convert_to_mmd"] = module
    spec.loader.exec_module(module)
    return module


load_addon()
from convert_to_mmd.tools import auto_bone_mapping as abm  # noqa: E402
from convert_to_mmd.tools import mapping_core as core  # noqa: E402

for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

# ---- 1) 无命名骨架
unnamed = build_unnamed()
features, span, diagonal, z_min, up = abm.build_features(unnamed)
side = abm.detect_side_axis(features, up)
lines = core.detect_five_lines(features, up, side)
check("FIVE_UNNAMED_FRAME", up == 2 and side == 0,
      f"up={up} side={side}")
check("FIVE_UNNAMED_MIDLINE", abs(lines["midline"]) < 1e-6,
      f"{lines['midline']:.6f}")
check("FIVE_UNNAMED_LIMBS",
      len(lines["arms"]) == 2 and len(lines["legs"]) == 2,
      f"arms={len(lines['arms'])} legs={len(lines['legs'])}")
check("FIVE_UNNAMED_LEFT_POSITIVE",
      features[lines["arms"]["left"][0]].head[0] > 0,
      lines["arms"]["left"][0])

# ---- 2) 旋转 + 0.01 缩放（局部厘米单位）
identity = build_armature("Identity")
rotated = build_armature("Rotated", factor=100.0,
                         rotation=(1.5707963, 0.0, 0.0), scale=0.01,
                         local_y_up=True)
frame_r = {}
for armature in (identity, rotated):
    feats, span, _diag, _zmin, up = abm.build_features(armature)
    side = abm.detect_side_axis(feats, up)
    lines = core.detect_five_lines(feats, up, side)
    frame_r[armature.name] = (up, side, lines)
    print(f"FIVE_FRAME {armature.name} up={up} side={side} "
          f"midline={lines['midline']:.6f} arms={len(lines['arms'])} "
          f"legs={len(lines['legs'])} score={lines['score']}")
up_i, side_i, lines_i = frame_r["Identity"]
up_r, side_r, lines_r = frame_r["Rotated"]
check("FIVE_ROT_UP_AXIS", up_i == 2 and up_r == 1, f"{up_i}/{up_r}")
check("FIVE_ROT_SIDE_AXIS", side_i == 0 and side_r == 0, f"{side_i}/{side_r}")
check("FIVE_ROT_MIDLINE", abs(lines_r["midline"]) < 1e-6,
      f"{lines_r['midline']:.6f}")
check("FIVE_ROT_LIMBS",
      len(lines_r["arms"]) == 2 and len(lines_r["legs"]) == 2, "")

filled_i, _low_i, _stats_i = abm.solve_mapping(identity)
filled_r, _low_r, _stats_r = abm.solve_mapping(rotated)
diffs = []
for field in filled_i:
    left_bone = filled_i[field]["bone"]
    right_bone = filled_r.get(field, {}).get("bone")
    if left_bone != right_bone:
        diffs.append(f"{field}: {left_bone} -> {right_bone}")
check("FIVE_ROT_MAPPING_IDENTICAL", not diffs,
      f"{len(filled_i)} 字段，差异 {len(diffs)}: {diffs[:5]}")
check("FIVE_ROT_MAPPING_FILLED", len(filled_r) >= len(filled_i),
      f"{len(filled_i)}/{len(filled_r)}")

# ---- 3) 不对称姿态：举左手
asym = build_armature("Asym", raise_left_arm=True)
feats, span, _diag, _zmin, up = abm.build_features(asym)
side = abm.detect_side_axis(feats, up)
lines = core.detect_five_lines(feats, up, side)
symmetric = core.detect_symmetry(feats, span, side, up)
check("FIVE_ASYM_LIMBS",
      len(lines["arms"]) == 2 and len(lines["legs"]) == 2,
      f"arms={len(lines['arms'])} legs={len(lines['legs'])}")
check("FIVE_ASYM_MIDLINE", abs(lines["midline"]) < 1e-6,
      f"{lines['midline']:.6f}")
check("FIVE_ASYM_SYMMETRY", symmetric[0] is False,
      f"symmetric={symmetric[0]} error={symmetric[1]:.4f}")

# ---- 4) 单侧骨架：只有左臂左腿，不应崩溃
single = build_armature("Single")
bpy.context.view_layer.objects.active = single
single.select_set(True)
bpy.ops.object.mode_set(mode="EDIT")
for bone in list(single.data.edit_bones):
    if bone.name.startswith("Right"):
        single.data.edit_bones.remove(bone)
bpy.ops.object.mode_set(mode="OBJECT")
single.select_set(False)
feats, span, _diag, _zmin, up = abm.build_features(single)
side = abm.detect_side_axis(feats, up)
lines = core.detect_five_lines(feats, up, side)
try:
    filled_single, _low, _stats = abm.solve_mapping(single)
    crashed = False
except Exception as exc:  # noqa: BLE001
    crashed = True
    filled_single = {}
    print("FIVE_SINGLE_ERROR", exc)
check("FIVE_SINGLE_NO_CRASH", not crashed, f"fields={len(filled_single)}")
check("FIVE_SINGLE_SCORE", lines["score"] < 4,
      f"score={lines['score']} midline={lines['midline']:.4f}")

failed = [name for name, ok in results if not ok]
print(f"FIVE_SUMMARY {len(results) - len(failed)}/{len(results)} 通过"
      + (f"，失败 {failed}" if failed else ""))
sys.exit(1 if failed else 0)
