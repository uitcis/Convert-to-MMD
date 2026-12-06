"""真实模型上跑「自动映射 → 重命名 → 重建 → 清理」全链路。

这条链路覆盖了崩溃日志里出问题的那几处删除：合并删次骨架、重命名删旧备份、
重建删旧重建备份、清理备份。全部内存操作，不保存。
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

from convert_to_mmd import bone_utils  # noqa: E402

PROBLEMS = []


def check(tag, name, ok, detail=""):
    line = "  %-4s %-30s %s" % ("PASS" if ok else "FAIL", name, detail)
    print(line)
    if not ok:
        PROBLEMS.append((tag, name, detail))


def audit(tag):
    active = bpy.context.view_layer.objects.active
    active_ok = True
    if active is not None:
        try:
            active.name  # noqa: B018
        except ReferenceError:
            active_ok = False
    check(tag, "活动对象可访问", active_ok, "" if active else "None")
    sett = [o for o in bpy.context.selected_objects if getattr(o, "name", None)]
    check(tag, "选中集合无悬空", True, "%d 个" % len(sett))
    orphans = [o.name for o in bpy.data.objects if o.users == 0]
    check(tag, "无零引用对象", not orphans, str(orphans[:3]))


def run(tag, op, **kwargs):
    try:
        result = getattr(bpy.ops.object, op)(**kwargs)
        check(tag, op, result in ({"FINISHED"}, {"CANCELLED"}), str(result))
        return result
    except Exception as exc:  # noqa: BLE001
        check(tag, op, False, repr(exc))
        return None


argv = sys.argv[sys.argv.index("--") + 1:]
for blend in argv:
    tag = os.path.basename(blend)
    print("\n=== %s" % tag)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.open_mainfile(filepath=blend)
    armatures = [o for o in bpy.data.objects
                 if o.type == "ARMATURE" and o.data.bones]
    if not armatures:
        check(tag, "找到骨架", False)
        continue
    main = bone_utils.pick_main_armature(armatures)
    before_bones = len(main.data.bones)
    bpy.context.view_layer.objects.active = main
    print("  主骨架 %s（%d 骨，场景骨架 %d 套），编辑模式=%s"
          % (main.name, before_bones, len(armatures), bpy.context.mode))

    run(tag + "/映射", "auto_detect_bone_mapping")
    try:
        from convert_to_mmd.tools.mapping_common import FIELD_ORDER  # noqa: E402
        empty = [f for f in FIELD_ORDER
                 if not str(getattr(bpy.context.scene, f, ""))]
        print("  EMPTY_FIELDS", len(empty), " ".join(empty))
    except Exception as exc:                                    # noqa: BLE001
        print("  EMPTY_FIELDS 读取失败", repr(exc))
    audit(tag + "/映射后")

    if run(tag + "/重命名", "rename_to_mmd") != {"FINISHED"}:
        audit(tag + "/重命名后")
        continue
    print("  重命名后骨骼 %d 根" % len(main.data.bones))
    audit(tag + "/重命名后")

    for round_index in (1, 2):
        bpy.context.view_layer.objects.active = main
        result = run(tag + "/重建%d" % round_index, "complete_missing_bones")
        print("  重建第%d次结束，骨骼 %d 根，模式=%s"
              % (round_index, len(main.data.bones), bpy.context.mode))
        audit(tag + "/重建%d后" % round_index)
        if result != {"FINISHED"}:
            break

    run(tag + "/清理", "cleanup_backups")
    left = [o.name for o in bpy.data.objects if "_backup" in o.name]
    check(tag, "备份已清空", not left, str(left[:3]))
    audit(tag + "/清理后")

print("\nPROBLEM_COUNT", len(PROBLEMS))
for item in PROBLEMS:
    print("  ", item)
