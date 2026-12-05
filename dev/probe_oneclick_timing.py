"""单场景一键全流程计时：打开工程 → 跑一次完整一键 → 分步耗时。

用法：
    blender --background --factory-startup --python dev/probe_oneclick_timing.py -- <model.blend>

输出 ONECLICK 行：各步骤耗时（秒）、总耗时、是否 FINISHED。
用于回答「用户点一键后要等多久」。
"""
import os
import sys
import time
import importlib.util

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)
_pkg.register()

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
if not argv:
    print("用法：-- <model.blend>")
    sys.exit(1)

t0 = time.perf_counter()
bpy.ops.wm.open_mainfile(filepath=argv[0])
open_s = time.perf_counter() - t0

arm = next((o for o in bpy.data.objects if o.type == "ARMATURE"
            and o.data.bones), None)
if arm is None:
    print("ONECLICK\tNO_ARMATURE")
    sys.exit(1)

bpy.context.view_layer.objects.active = arm
arm.select_set(True)
scene = bpy.context.scene
scene.one_click_auto_map = True
scene.one_click_mmd_tools = False

# 逐个 operator 计时（一键内部就是这些步骤的顺序调用）
STEPS = (
    ("自动映射", "object.auto_detect_bone_mapping", {"keep_backups": True}),
    ("A-Pose", "object.convert_to_apose", None),
    ("归正位置", "object.correct_bones", None),
    ("重命名", "object.rename_to_mmd", None),
    ("重建骨骼", "object.complete_missing_bones", None),
    ("MMD IK", "object.add_mmd_ik", None),
    ("骨骼集合", "object.create_bone_group", None),
)

timings = []
for label, idname, props in STEPS:
    t = time.perf_counter()
    try:
        res = bpy.ops.object.__getattr__(idname.split(".")[-1])(
            **(props or {}))
        ok = "FINISHED" in res
    except Exception as exc:
        ok = False
        label += "(%s)" % type(exc).__name__
    timings.append((label, time.perf_counter() - t, ok))

total = sum(t for _l, t, _o in timings)
parts = " ".join("%s=%.3f%s" % (l.replace(" ", "_"), t, "" if o else "!")
                 for l, t, o in timings)
print("ONECLICK\t%s\topen=%.3f\ttotal=%.3f\t%s" % (
    os.path.basename(argv[0]), open_s, total, parts))
