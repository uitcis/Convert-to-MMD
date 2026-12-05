# -*- coding: utf-8 -*-
"""冒烟测试：低置信度列表的填充、显示数据与定位（只读模型）。

用法：
    blender -b --factory-startup --python dev/smoke_low_conf_list.py -- <model.blend>
    不传模型时按 --models-dir 列出的候选里挑第一个存在的。
"""
import importlib.util
import os
import sys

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
print("LISTTYPE", bpy.types.OBJECT_UL_auto_map_low_conf.bl_idname)

# 优先用命令行传入的模型；否则从常见位置里挑第一个存在的，
# 避免把某台开发机的绝对路径写死进仓库导致脚本换机器就崩。
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
MODEL = argv[0] if argv else ""
if not MODEL or not os.path.isfile(MODEL):
    candidates = [
        r"D:\Users\ASUS\3D Objects\王者世界镜\镜.blend",
        r"E:\3D Objects\downloaded_models\DNFDUEL\gai.blend",
        r"E:\3D Objects\downloaded_models\Gley\TFD_Gley.blend",
    ]
    MODEL = next((p for p in candidates if os.path.isfile(p)), "")
if not MODEL:
    raise SystemExit("找不到测试模型，请用 -- <model.blend> 指定")
print("MODEL", MODEL)
bpy.ops.wm.open_mainfile(filepath=MODEL)

# 取骨骼最多的骨架作为主骨架
armature = max(
    (obj for obj in bpy.data.objects if obj.type == 'ARMATURE'),
    key=lambda obj: len(obj.data.bones))
# 不用 bpy.ops.object.select_all：某些多场景 .blend 打开后 poll() 失败。
# 直接改选中状态即可，后续 operator 只依赖 active object。
for obj in bpy.context.view_layer.objects:
    obj.select_set(False)
armature.select_set(True)
bpy.context.view_layer.objects.active = armature
print("ARMATURE", armature.name, len(armature.data.bones))

result = bpy.ops.object.auto_detect_bone_mapping()
scene = bpy.context.scene
str_lines = [line for line in scene.auto_map_low_confidence.splitlines() if line]
items = scene.auto_map_low_conf_items

print("RESULT", result)
print("SUMMARY", scene.auto_map_summary)
print("STR_COUNT", len(str_lines))
print("LIST_COUNT", len(items))
for item in items[:4]:
    print("ITEM", item.label, "|", item.bone or "(空)", "|",
          "%.2f" % item.score, "|", item.reason)

checks = []
checks.append(("自动映射返回 FINISHED", result == {'FINISHED'}))
checks.append(("列表条数与字符串行数一致", len(items) == len(str_lines)))
checks.append(("每项字段名非空", all(item.label for item in items)))
checks.append(("选中项默认合法",
               len(items) == 0 or 0 <= scene.auto_map_low_conf_index < len(items)))

# 定位：低置信项里 bone 可能为空（字段被否决），这类项没有可定位的骨。
# 选第一个非空 bone 的项来验证；若全为空，则验证 operator 不崩溃。
locate_ok = False
target = ""
index_with_bone = next(
    (i for i, item in enumerate(items) if item.bone), None)
if index_with_bone is not None:
    scene.auto_map_low_conf_index = index_with_bone
    target = items[index_with_bone].bone
    bpy.ops.object.locate_low_conf_bone()
    pose_bone = armature.pose.bones.get(target)
    locate_ok = bool(pose_bone and pose_bone.select)
else:
    # 全部为空时，operator 应当优雅返回而不抛异常
    try:
        bpy.ops.object.locate_low_conf_bone()
        locate_ok = True
    except Exception:
        locate_ok = False
print("LOCATE", "bone=%s selected=%s" % (target or "(全空)", locate_ok))
checks.append(("定位后目标骨被选中", locate_ok))

for name, ok in checks:
    print("%-28s %s" % (name, "OK" if ok else "FAIL"))
print("SMOKE", "PASS" if all(ok for _n, ok in checks) else "FAIL")

_pkg.unregister()
