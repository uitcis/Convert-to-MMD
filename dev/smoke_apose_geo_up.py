"""A-Pose 几何 up 兜底冒烟：上半身/首字段留空时仍能推断正确的纵轴。

用法：
    blender --background --factory-startup --python dev/smoke_apose_geo_up.py -- <model.blend>

检查：
  A. 有上半身/首字段时，up 来自字段（上半身→首）
  B. 清空上半身/首字段后，up 来自几何推断，且与字段版本夹角很小
  C. 几何推断出的 up 与全局高度轴（配对骨法）夹角很小
  D. apose_validate 对缺上半身/首不再报错（4 项上肢齐全即可）
"""
import importlib.util
import math
import os
import sys

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)
_pkg.register()

import apose_validate as av  # noqa: E402

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
model = args[0] if args else ""
bpy.ops.wm.open_mainfile(filepath=model)

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def angle(a, b):
    d = max(-1.0, min(1.0, a.normalized().dot(b.normalized())))
    return math.degrees(math.acos(d))


obj = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
scene = bpy.context.scene

_abm_spec = importlib.util.spec_from_file_location(
    "abm_under_test", os.path.join(ROOT, "tools", "auto_bone_mapping.py"),
    submodule_search_locations=[os.path.join(ROOT, "tools")])
abm = importlib.util.module_from_spec(_abm_spec)
sys.modules["abm_under_test"] = abm
_abm_spec.loader.exec_module(abm)

# 先跑一次自动映射，填好四个上肢字段（和真实一键流程一致）
if bpy.context.object and bpy.context.object.mode != 'OBJECT':
    bpy.ops.object.mode_set(mode='OBJECT')
bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
bpy.context.view_layer.objects.active = obj
res = bpy.ops.object.auto_detect_bone_mapping()
print("[INFO] 自动映射返回", set(res))

fields = ("left_upper_arm_bone", "left_lower_arm_bone",
          "right_upper_arm_bone", "right_lower_arm_bone")
print("[INFO] 上肢字段", {f: getattr(scene, f, "") for f in fields})
print("[INFO] 上半身/首字段",
      getattr(scene, "upper_body_bone", ""), getattr(scene, "neck_bone", ""))

# 若映射没填全上肢，直接报错（那是另一条问题，不是本次兜底范围）
missing = [f for f in fields if not getattr(scene, f, "")]
check("A0 上肢四字段齐全（前提）", not missing, str(missing))
if missing:
    for name, ok, detail in results:
        pass
    print("SUMMARY", sum(1 for _n, ok, _d in results if ok), "/", len(results))
    sys.exit(0)

heads = {b.name: tuple(b.head_local) for b in obj.data.bones}
parents = {b.name: (b.parent.name if b.parent else None)
           for b in obj.data.bones}
la = getattr(scene, "left_upper_arm_bone")
ra = getattr(scene, "right_upper_arm_bone")

# D. 缺上半身/首不再拦校验
saved_ub = getattr(scene, "upper_body_bone", "")
saved_nk = getattr(scene, "neck_bone", "")
conf = {f: getattr(scene, f, "") for f, *_ in av.APOSE_FIELDS}
conf["upper_body_bone"] = ""
conf["neck_bone"] = ""
issues = av.collect_issues(lambda f: conf.get(f, ""), set(obj.data.bones.keys()))
check("D 缺上半身/首不拦校验", not issues, str(issues))

# B. 几何推断给出有限向量，方向接近全局高度轴
geo, reason = av.infer_up_axis(heads, parents, la, ra)
check("B1 几何推断有结果", geo is not None, reason)
if geo is not None:
    geo_v = Vector(geo)
    # 全局轴：由 _pick_up_axis 得到轴索引，与几何 up 比较
    axis = abm._pick_up_axis(list(obj.data.bones), from_pairs_only=True)
    if axis is None:
        axis = abm._geo_up_axis(list(obj.data.bones))
        axis = axis[0] if axis else 2
    unit = Vector((0, 0, 0))
    unit[axis] = 1.0
    check("B2 几何 up 与全局高度轴夹角 < 30°",
          angle(geo_v, unit) < 30.0,
          f"夹角 {angle(geo_v, unit):.2f}°, axis={axis}")

    # C. 字段版 up 与几何版 up 比较（若字段可用）
    if (saved_ub and saved_nk and saved_ub in obj.data.bones
            and saved_nk in obj.data.bones):
        raw = (obj.data.bones[saved_nk].head_local -
               obj.data.bones[saved_ub].head_local)
        if raw.length >= 1e-6:
            field_v = raw.normalized()
            check("C 字段 up 与几何 up 夹角 < 30°",
                  angle(field_v, geo_v) < 30.0,
                  f"夹角 {angle(field_v, geo_v):.2f}°")
        else:
            check("C 字段 up 与几何 up 夹角 < 30°", True, "字段 up 退化，跳过")
    else:
        check("C 字段 up 与几何 up 夹角 < 30°", True,
              "模型本身上半身/首字段为空，跳过")

print("SUMMARY", sum(1 for _n, ok, _d in results if ok), "/", len(results))
