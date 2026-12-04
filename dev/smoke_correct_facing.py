# -*- coding: utf-8 -*-
"""冒烟测试：归正骨骼时把面朝向转到 -Y，网格随骨架一起转。

用法：
    blender -b --factory-startup --python dev/smoke_correct_facing.py
"""
import importlib.util
import math
import os
import sys

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PKG = "ctm_facing_smoke"
_spec = importlib.util.spec_from_file_location(
    PKG, os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
_mod = importlib.util.module_from_spec(_spec)
sys.modules[PKG] = _mod
_spec.loader.exec_module(_mod)
_mod.register()


def build(turn_deg):
    """造一套面朝 -Y 转 turn_deg 的骨架 + 绑定网格。"""
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    rot = math.radians(turn_deg)

    def p(x, y, z):
        return Vector((x * math.cos(rot) - y * math.sin(rot),
                       x * math.sin(rot) + y * math.cos(rot), z))

    data = bpy.data.armatures.new("Arm")
    obj = bpy.data.objects.new("Arm", data)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    eb = data.edit_bones

    def add(name, head, tail, parent=None):
        b = eb.new(name)
        b.head, b.tail = head, tail
        if parent:
            b.parent = parent
        b.select = True
        return b

    upper = add("upper", p(0, 0, 1.0), p(0, 0, 1.2))
    neck = add("neck", p(0, 0, 1.2), p(0, 0, 1.6), upper)
    la = add("la", p(0.25, 0, 1.2), p(0.5, 0, 1.2), neck)
    ra = add("ra", p(-0.25, 0, 1.2), p(-0.5, 0, 1.2), neck)
    lf = add("lf", p(0.15, 0, 0.1), p(0.15, 0, 0.0), upper)
    lt = add("lt", p(0.15, 0, 0.0), p(0.15, -0.15, 0.0), lf)
    bpy.ops.object.mode_set(mode='OBJECT')

    mesh = bpy.data.meshes.new("M")
    mesh.from_pydata([(1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0)],
                     [], [(0, 1, 2, 3)])
    mesh.update()
    mobj = bpy.data.objects.new("M", mesh)
    bpy.context.collection.objects.link(mobj)
    mod = mobj.modifiers.new("Armature", 'ARMATURE')
    mod.object = obj

    sc = bpy.context.scene
    sc.upper_body_bone = "upper"
    sc.neck_bone = "neck"
    sc.left_upper_arm_bone = "la"
    sc.right_upper_arm_bone = "ra"
    sc.left_foot_bone = "lf"
    sc.left_toe_bone = "lt"
    return obj, mobj


def facing(obj):
    db = obj.data.bones
    mw3 = obj.matrix_world.to_3x3()
    up = (mw3 @ (db["neck"].head_local - db["upper"].head_local)).normalized()
    lat = mw3 @ (db["la"].head_local - db["ra"].head_local)
    lat = (lat - up * lat.dot(up)).normalized()
    return lat.cross(up).normalized()


checks = []
for turn, expect in ((0.0, 0.0), (90.0, -90.0), (180.0, 180.0)):
    obj, mobj = build(turn)
    before = facing(obj)
    before_v = obj.matrix_world @ Vector((1, 0, 0))
    ret = bpy.ops.object.correct_bones()
    after = facing(obj)
    after_v = obj.matrix_world @ Vector((1, 0, 0))
    mesh_v = mobj.matrix_world @ Vector((1, 0, 0))
    label = f"原朝向 {turn:.0f}°"
    checks.append((label + " 返回 FINISHED", ret == {'FINISHED'}))
    checks.append((label + " 转到 -Y",
                   after.dot(Vector((0, -1, 0))) > 0.999))
    checks.append((label + " 骨架与世界同步旋转",
                   (after_v - before_v).length > 0.5 or abs(turn) < 1e-6))
    checks.append((label + " 网格跟随骨架",
                   (mesh_v - after_v).length < 1e-4))
    print("CASE", turn, "before_fwd", tuple(round(v, 3) for v in before),
          "after_fwd", tuple(round(v, 3) for v in after),
          "loc", tuple(round(v, 4) for v in obj.location))

for name, ok in checks:
    print("%-34s %s" % (name, "OK" if ok else "FAIL"))
print("SMOKE", "PASS" if all(ok for _n, ok in checks) else "FAIL")
