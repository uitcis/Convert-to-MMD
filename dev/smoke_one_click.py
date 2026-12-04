"""一键全流程冒烟测试。

用法：
    blender --background --factory-startup --python dev/smoke_one_click.py -- <model.blend>

检查：
  A. 无骨架时调用不抛异常，且返回 CANCELLED（失败路径）
  B. 真实工程上一键全流程（开自动识别、关 mmdtools）跑完 7 步：
     返回 FINISHED，MMD 骨名存在、IK 骨存在、骨骼集合已建
  C. 关闭自动识别时跳过该步（步骤数 6），仍返回 FINISHED
"""
import os
import sys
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
blend = argv[0] if argv else ""

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def armatures():
    return [o for o in bpy.data.objects if o.type == 'ARMATURE']


def active_armature():
    for obj in armatures():
        return obj
    return None


# --- A. 失败路径：没有骨架 ---------------------------------------------
bpy.ops.wm.read_factory_settings(use_empty=True)
try:
    res = bpy.ops.object.convert_to_mmd_one_click()
    check("A 无骨架不抛异常并返回 CANCELLED",
          'CANCELLED' in res, f"返回 {set(res)}")
except Exception as exc:  # noqa: BLE001
    check("A 无骨架不抛异常并返回 CANCELLED", False, f"抛异常 {exc}")

# --- B. 真实工程完整流程 ----------------------------------------------
if not blend:
    check("B 操作符已注册",
          hasattr(bpy.ops.object, "convert_to_mmd_one_click"))
    failed = [name for name, ok, _d in results if not ok]
    print(f"RESULT {len(results) - len(failed)}/{len(results)} 通过")
    if failed:
        print("FAILED:", failed)
    sys.exit(0)

bpy.ops.wm.open_mainfile(filepath=blend)
arm = active_armature()
check("B 找到骨架", arm is not None, arm.name if arm else "")
if arm is not None:
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    scene = bpy.context.scene
    scene.one_click_auto_map = True
    scene.one_click_mmd_tools = False
    res = bpy.ops.object.convert_to_mmd_one_click()
    check("B 一键全流程返回 FINISHED", 'FINISHED' in res, f"返回 {set(res)}")

    arm = active_armature()
    names = {b.name for b in arm.data.bones}
    check("B 已重命名为 MMD 骨名", "頭" in names and "左腕" in names,
          f"骨数 {len(names)}")
    check("B 已建 IK 骨骼", "左足ＩＫ" in names and "右足ＩＫ" in names)
    has_coll = hasattr(arm.data, "collections")
    coll_count = len(arm.data.collections) if has_coll else len(arm.data.groups)
    check("B 已建骨骼集合", coll_count > 0, f"集合数 {coll_count}")
    check("B 自动映射摘要已写入", bool(scene.auto_map_summary),
          scene.auto_map_summary[:60])

    # --- C. 关掉自动识别 -------------------------------------------------
    scene.one_click_auto_map = False
    res = bpy.ops.object.convert_to_mmd_one_click()
    check("C 关闭自动识别后仍返回 FINISHED", 'FINISHED' in res,
          f"返回 {set(res)}")

failed = [name for name, ok, _d in results if not ok]
print(f"RESULT {len(results) - len(failed)}/{len(results)} 通过")
if failed:
    print("FAILED:", failed)
