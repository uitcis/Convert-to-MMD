# -*- coding: utf-8 -*-
"""冒烟测试：尾部对齐子级头部操作符（只读工程，不写盘）。

用法：
    blender -b --factory-startup --python dev/smoke_align_tails.py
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

from convert_to_mmd.tools import align_bone_tails_operator as op  # noqa: E402

op.register()

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)

data = bpy.data.armatures.new("TestArm")
obj = bpy.data.objects.new("TestArm", data)
bpy.context.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj
obj.select_set(True)

bpy.ops.object.mode_set(mode='EDIT')
eb = data.edit_bones


def add(name, head, tail, parent=None):
    bone = eb.new(name)
    bone.head = head
    bone.tail = tail
    if parent:
        bone.parent = parent
        bone.use_connect = False
    bone.select = True
    return bone


a = add("A", (0, 0, 0), (0, 0, 1.0))
b = add("B", (0, 0, 1.2), (0, 0, 2.0), a)
c = add("C", (0, 0, 2.3), (0, 0, 3.0), b)
add("D", (0.1, 0, 3.3), (0.1, 0, 3.6), c)
add("E", (0.5, 0, 3.3), (0.5, 0, 3.6), c)

mode_before = obj.mode
result = bpy.ops.object.align_bone_tails_to_children()

checks = []
checks.append(("编辑模式调用返回 FINISHED", result == {'FINISHED'}))
checks.append(("A.tail == B.head", (a.tail - b.head).length < 1e-6))
checks.append(("B.tail == C.head", (b.tail - c.head).length < 1e-6))
checks.append(("C.tail 未被改动（子骨分歧）", abs(c.tail.z - 3.0) < 1e-6))
checks.append(("模式保持 %s" % mode_before, obj.mode == mode_before))

bpy.ops.object.align_bone_tails_to_children()
checks.append(("二次调用幂等", (a.tail - b.head).length < 1e-6
               and (b.tail - c.head).length < 1e-6))

bpy.ops.object.mode_set(mode='OBJECT')
result2 = bpy.ops.object.align_bone_tails_to_children()
checks.append(("物体模式调用后回到 OBJECT", result2 == {'FINISHED'}
               and obj.mode == 'OBJECT'))

for name, ok in checks:
    print("%-30s %s" % (name, "OK" if ok else "FAIL"))
print("SMOKE", "PASS" if all(ok for _n, ok in checks) else "FAIL")

op.unregister()
