# -*- coding: utf-8 -*-
"""量 A-Pose 转换前后的上臂/小臂空间角度（只读，不保存）。

用法：
    blender -b --factory-startup --python dev/probe_apose_arm.py
"""
import importlib.util
import math
import os
import sys

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PKG = "ctm_apose_probe"
_spec = importlib.util.spec_from_file_location(
    PKG, os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
_mod = importlib.util.module_from_spec(_spec)
sys.modules[PKG] = _mod
_spec.loader.exec_module(_mod)
_mod.register()

MODEL = (sys.argv[sys.argv.index("--") + 1]
         if "--" in sys.argv else
         r"D:\Users\ASUS\3D Objects\王者世界镜\镜.blend")
bpy.ops.wm.open_mainfile(filepath=MODEL)

arm = max((o for o in bpy.data.objects if o.type == 'ARMATURE'),
          key=lambda o: len(o.data.bones))
bpy.ops.object.select_all(action='DESELECT')
arm.select_set(True)
bpy.context.view_layer.objects.active = arm

result = bpy.ops.object.auto_detect_bone_mapping()
print("MAP", result)
sc = bpy.context.scene
FIELDS = {
    "upper_body_bone": "upper_body_bone",
    "neck_bone": "neck_bone",
    "left_upper_arm_bone": "left_upper_arm_bone",
    "right_upper_arm_bone": "right_upper_arm_bone",
    "left_lower_arm_bone": "left_lower_arm_bone",
    "right_lower_arm_bone": "right_lower_arm_bone",
}
for field in FIELDS:
    print("FIELD", field, "=", getattr(sc, field, ""))


def frame():
    db = arm.data.bones
    mw3 = arm.matrix_world.to_3x3()
    up = (mw3 @ (db[sc.neck_bone].head_local -
                 db[sc.upper_body_bone].head_local)).normalized()
    lat = mw3 @ (db[sc.left_upper_arm_bone].head_local -
                 db[sc.right_upper_arm_bone].head_local)
    lat = (lat - up * lat.dot(up)).normalized()
    fwd = lat.cross(up).normalized()
    return up, lat, fwd


def measure(tag):
    up, lat, fwd = frame()
    mw = arm.matrix_world
    print("----", tag)
    for side, upper, lower, hand in (
            ("L", sc.left_upper_arm_bone, sc.left_lower_arm_bone,
             sc.left_hand_bone),
            ("R", sc.right_upper_arm_bone, sc.right_lower_arm_bone,
             sc.right_hand_bone)):
        sh = mw @ arm.pose.bones[upper].head
        el = mw @ arm.pose.bones[lower].head
        hp = arm.pose.bones.get(hand)
        wr = mw @ (hp.head if hp else arm.pose.bones[lower].tail)
        du = (el - sh).normalized()
        dl = (wr - el).normalized()
        sign = 1.0 if du.dot(lat) >= 0 else -1.0
        elev_u = math.degrees(math.asin(max(-1, min(1, du.dot(up)))))
        elev_l = math.degrees(math.asin(max(-1, min(1, dl.dot(up)))))
        fwd_u = math.degrees(math.atan2(du.dot(fwd), du.dot(lat) * sign))
        fwd_l = math.degrees(math.atan2(dl.dot(fwd), dl.dot(lat) * sign))
        elbow = math.degrees(du.angle(dl))
        delta = wr - sh
        print("%s 上臂 下仰%6.2f 前倾%6.2f | 小臂 下仰%6.2f 前倾%6.2f"
              " | 肘角%5.2f | 腕-肩 up%+.3f left%+.3f fwd%+.3f"
              % (side, elev_u, fwd_u, elev_l, fwd_l, elbow,
                 delta.dot(up), delta.dot(lat) * sign, delta.dot(fwd)))


measure("转换前")
ret = bpy.ops.object.convert_to_apose()
print("APOSE", ret)
bpy.ops.object.mode_set(mode='POSE')
measure("转换后")
print("PROBE DONE")
