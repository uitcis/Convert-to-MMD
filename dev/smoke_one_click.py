"""一键全流程冒烟测试。

用法：
    blender --background --factory-startup --python dev/smoke_one_click.py -- <model.blend> [多骨架模型.blend]

检查：
  A. 无骨架时调用不抛异常，且返回 CANCELLED（失败路径）
  B. 真实工程上一键全流程（开自动识别、关 mmdtools）跑完 7 步：
     返回 FINISHED，MMD 骨名存在、IK 骨存在、骨骼集合已建
  C. 关闭自动识别时跳过该步（步骤数 6），仍返回 FINISHED
  D. 多骨架工程：整条流程成功 → 合并备份被清理、暂存名单清空
  E. 多骨架工程：最后一步（mmdtools，未安装）失败 → 合并备份仍保留
"""
import json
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
multi_blend = argv[1] if len(argv) > 1 else ""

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

# --- D/E. 多骨架工程：合并备份的清理时机 --------------------------------
if multi_blend:
    from convert_to_mmd.tools.armature_merge import (
        BACKUP_COLLECTION_PREFIX, BACKUP_SUFFIX,
    )

    def backup_objects():
        return [o.name for o in bpy.data.objects
                if o.name.endswith(BACKUP_SUFFIX)]

    def backup_collections():
        return [c.name for c in bpy.data.collections
                if c.name.startswith(BACKUP_COLLECTION_PREFIX)]

    def make_meshes_single_user():
        """多用户网格会让 transform_apply 直接报错（既有局限），
        测试成功路径前先把网格数据拆成单用户。"""
        for obj in bpy.data.objects:
            if obj.type == 'MESH' and obj.data.users > 1:
                obj.data = obj.data.copy()

    # D：整条流程成功 → 备份清掉、暂存名单清空
    bpy.ops.wm.open_mainfile(filepath=multi_blend)
    make_meshes_single_user()
    arm = active_armature()
    scene = bpy.context.scene
    if arm is not None:
        bpy.context.view_layer.objects.active = arm
        arm.select_set(True)
        scene.one_click_auto_map = True
        scene.one_click_mmd_tools = False
        res = bpy.ops.object.convert_to_mmd_one_click()
        check("D 多骨架一键全流程返回 FINISHED", 'FINISHED' in res,
              f"返回 {set(res)}")
        check("D 成功后暂存备份名单已清空",
              not scene.one_click_pending_backups,
              scene.one_click_pending_backups[:40])
        check("D 成功后备份对象与集合已清理",
              not backup_objects() and not backup_collections(),
              f"残留对象 {backup_objects()} 集合 {backup_collections()}")

    # E：最后一步失败（未装 mmd_tools）→ 备份必须留着
    bpy.ops.wm.open_mainfile(filepath=multi_blend)
    arm = active_armature()
    scene = bpy.context.scene
    if arm is not None:
        bpy.context.view_layer.objects.active = arm
        arm.select_set(True)
        scene.one_click_auto_map = True
        scene.one_click_mmd_tools = True   # 未装 MMD Tools 时该步必然失败
        res = bpy.ops.object.convert_to_mmd_one_click()
        check("E 末步失败时返回 CANCELLED", 'CANCELLED' in res,
              f"返回 {set(res)}")
        raw = scene.one_click_pending_backups
        pending = []
        if raw:
            try:
                pending = json.loads(raw).get("backup_objects") or []
            except (ValueError, TypeError):
                pending = []
        # 名单里可能含已被 _restore_secondary 改回原名的条目（次骨架被裁掉
        # 时备份会还原成原骨架），所以只要求仍有备份对象与备份集合在场。
        check("E 失败后暂存名单仍在", bool(pending), f"名单 {len(pending)} 个")
        check("E 失败后合并备份仍保留",
              bool(backup_objects()) and bool(backup_collections()),
              f"备份对象 {backup_objects()} 集合 {backup_collections()}")

failed = [name for name, ok, _d in results if not ok]
print(f"RESULT {len(results) - len(failed)}/{len(results)} 通过")
if failed:
    print("FAILED:", failed)
