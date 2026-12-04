# -*- coding: utf-8 -*-
"""冒烟测试：手指末端骨尾部对齐到蒙皮指尖。

用法：
    blender -b --factory-startup --python dev/smoke_finger_tips.py
"""
import importlib.util
import os
import sys

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PKG = "ctm_tips_smoke"
_spec = importlib.util.spec_from_file_location(
    PKG, os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
_mod = importlib.util.module_from_spec(_spec)
sys.modules[PKG] = _mod
_spec.loader.exec_module(_mod)
_mod.register()

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)

data = bpy.data.armatures.new("Arm")
obj = bpy.data.objects.new("Arm", data)
bpy.context.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj
obj.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
eb = data.edit_bones
hand = eb.new("hand")
hand.head, hand.tail = (0, 0.2, 1.0), (0, 0, 1.0)
f1 = eb.new("f1")
f1.head, f1.tail = (0, 0, 1.0), (0, 0, 1.02)
f1.parent = hand
f2 = eb.new("f2")
f2.head, f2.tail = (0, 0, 1.02), (0, 0, 1.04)
f2.parent = f1
f3 = eb.new("f3")
f3.head, f3.tail = (0, 0, 1.04), (0, 0, 1.05)
f3.parent = f2
# 无子骨、但不在手指字段里的骨，应该保持不动
other = eb.new("other_tip")
other.head, other.tail = (0.3, 0, 1.0), (0.3, 0, 1.05)
bpy.ops.object.mode_set(mode='OBJECT')

# 指尖顶点位于 (0, -0.3, 1.04)，沿手指方向伸出
mesh = bpy.data.meshes.new("M")
mesh.from_pydata([(0, -0.3, 1.04), (0.01, 0, 1.04), (-0.01, 0, 1.04)], [], [])
mesh.update()
mobj = bpy.data.objects.new("M", mesh)
bpy.context.collection.objects.link(mobj)
mod = mobj.modifiers.new("Armature", 'ARMATURE')
mod.object = obj
group = mobj.vertex_groups.new(name="f3")
group.add([0], 1.0, 'REPLACE')

sc = bpy.context.scene
sc.left_index_3 = "f3"

bpy.ops.object.mode_set(mode='EDIT')
for bone in data.edit_bones:
    bone.select = bone.name in {"f3", "other_tip"}
ret = bpy.ops.object.align_bone_tails_to_children()
bpy.ops.object.mode_set(mode='OBJECT')

tip = data.bones["f3"].tail_local
expected = Vector((0, -0.3, 1.04))
other_tail = data.bones["other_tip"].tail_local

checks = [
    ("返回 FINISHED", ret == {'FINISHED'}),
    ("f3 尾部到达指尖", (tip - expected).length < 1e-4),
    ("非手指末端骨未被改动",
     (other_tail - Vector((0.3, 0, 1.05))).length < 1e-6),
]
for name, ok in checks:
    print("%-26s %s" % (name, "OK" if ok else "FAIL"))
print("TIP", tuple(round(v, 4) for v in tip))
print("SMOKE", "PASS" if all(ok for _n, ok in checks) else "FAIL")
