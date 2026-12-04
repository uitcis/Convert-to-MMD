# -*- coding: utf-8 -*-
"""冒烟测试：低置信度列表的填充、显示数据与定位（只读模型）。

用法：
    blender -b --factory-startup --python dev/smoke_low_conf_list.py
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

MODEL = r"D:\Users\ASUS\3D Objects\王者世界镜\镜.blend"
bpy.ops.wm.open_mainfile(filepath=MODEL)

# 取骨骼最多的骨架作为主骨架
armature = max(
    (obj for obj in bpy.data.objects if obj.type == 'ARMATURE'),
    key=lambda obj: len(obj.data.bones))
bpy.ops.object.select_all(action='DESELECT')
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

locate_ok = False
target = ""
if len(items):
    target = items[scene.auto_map_low_conf_index].bone
    bpy.ops.object.locate_low_conf_bone()
    pose_bone = armature.pose.bones.get(target)
    locate_ok = bool(pose_bone and pose_bone.select)
print("LOCATE", "bone=%s selected=%s" % (target, locate_ok))
checks.append(("定位后目标骨被选中", locate_ok))

for name, ok in checks:
    print("%-28s %s" % (name, "OK" if ok else "FAIL"))
print("SMOKE", "PASS" if all(ok for _n, ok in checks) else "FAIL")

_pkg.unregister()
