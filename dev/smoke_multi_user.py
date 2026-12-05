"""多用户网格下 apply_armature_transforms 的端到端冒烟测试。

用法：
    blender --background --factory-startup --python dev/smoke_multi_user.py

覆盖两类场景：
  A. 网格数据还被层级外的对象引用 —— 应自动拆成单用户，transform_apply 成功
  B. 数据只有一个引用者 —— 不应产生拆分提示，行为与原来一致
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

from convert_to_mmd import bone_utils  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def make_scene(shared):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    arm_data = bpy.data.armatures.new("ArmData")
    arm = bpy.data.objects.new("Arm", arm_data)
    bpy.context.scene.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    bone = arm_data.edit_bones.new("Bone")
    bone.head = (0.0, 0.0, 0.0)
    bone.tail = (0.0, 0.0, 1.0)
    bpy.ops.object.mode_set(mode='OBJECT')

    bpy.ops.mesh.primitive_cube_add()
    child = bpy.context.object
    child.name = "Child"
    child.parent = arm
    child.rotation_euler = (0.3, 0.0, 0.0)
    child.scale = (2.0, 2.0, 2.0)
    old_data = child.data
    old_data.name = "Shared"

    if shared:
        bpy.ops.mesh.primitive_cube_add()
        outside = bpy.context.object
        outside.name = "Outside"
        outside.data = old_data
    else:
        outside = None
    bpy.context.view_layer.update()
    return arm, child, old_data, outside


# --- A. 层级外还有引用者 ------------------------------------------------
arm, child, old_data, outside = make_scene(shared=True)
notes = []
ok = bone_utils.apply_armature_transforms(bpy.context, arm, notes)
check("A 应用变换成功", ok, "notes=%s" % notes)
check("A 共享网格已拆成单用户", child.data != old_data,
      "child=%s old=%s" % (child.data.name, old_data.name))
check("A 层级外对象的数据未被改动", outside.data == old_data)
check("A 有可回传的中文提示", any("单用户" in n for n in notes), str(notes))
check("A 物体变换已被烘掉",
      max(abs(v) for v in child.rotation_euler) < 1e-5
      and max(abs(v - 1.0) for v in child.scale) < 1e-5,
      "rot=%s scale=%s" % (tuple(child.rotation_euler), tuple(child.scale)))

# --- B. 只有一个引用者 ---------------------------------------------------
arm, child, old_data, _ = make_scene(shared=False)
notes = []
ok = bone_utils.apply_armature_transforms(bpy.context, arm, notes)
check("B 应用变换成功", ok)
check("B 未产生拆分提示", not notes, str(notes))
check("B 数据块未替换", child.data == old_data)

failed = [name for name, ok, _d in results if not ok]
print("RESULT %d/%d 通过" % (len(results) - len(failed), len(results)))
if failed:
    print("FAILED:", failed)
sys.exit(1 if failed else 0)
