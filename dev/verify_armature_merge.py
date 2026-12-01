"""多骨架自动合并的端到端验证（Blender 内运行，不保存文件）。

用法：
  blender.exe -b <model.blend> --factory-startup --python verify_armature_merge.py \
      -- <标签> [--e2e]

输出 MERGE_* / MAP_* 行，便于外部 grep 汇总。
校验项：世界位置误差、总骨数、重名残留、网格绑定、备份存在；
随后继续跑自动映射（可选再跑重命名→重建→IK→A-Pose）。
"""

import hashlib
import importlib.util
import os
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
LABEL = argv[0] if argv else "model"
E2E = "--e2e" in argv
SYNTHETIC = "--synthetic" in argv
MODEL = "" if SYNTHETIC else bpy.data.filepath

sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

results = []


def log(*args):
    print(*args, flush=True)


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    log(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def load_addon():
    spec = importlib.util.spec_from_file_location(
        "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
        submodule_search_locations=[ROOT])
    module = importlib.util.module_from_spec(spec)
    sys.modules["convert_to_mmd"] = module
    spec.loader.exec_module(module)
    if not hasattr(bpy.types, "OBJECT_OT_auto_detect_bone_mapping"):
        module.register()
    return module


def md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bound_meshes(armature):
    meshes = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        if obj.parent == armature or any(
                mod.type == "ARMATURE" and mod.object == armature
                for mod in obj.modifiers):
            meshes.append(obj)
    return meshes


def select(obj):
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


digest_before = md5(MODEL) if MODEL else ""
load_addon()

from convert_to_mmd.tools import armature_merge  # noqa: E402
from convert_to_mmd.tools import auto_bone_mapping as abm  # noqa: E402
from convert_to_mmd.tools.merge_plan import plan_bone_names  # noqa: E402

# ---- 合成用例：两套同名骨架（只差 FP/TP 一个词），同名骨应原地并成一根，
#      既不加前缀也不重复新建
SYNTHETIC_SPECS = [
    ("Root", (0.0, 0.0, 0.0), (0.0, 0.0, 0.1), None),
    ("Pelvis", (0.0, 0.0, 1.0), (0.0, 0.0, 1.1), "Root"),
    ("Spine", (0.0, 0.0, 1.1), (0.0, 0.0, 1.3), "Pelvis"),
    ("Head", (0.0, 0.0, 1.6), (0.0, 0.0, 1.8), "Spine"),
    ("L_Clavicle", (0.1, 0.0, 1.45), (0.2, 0.0, 1.45), "Spine"),
    ("L_UpperArm", (0.2, 0.0, 1.45), (0.4, 0.0, 1.2), "L_Clavicle"),
    ("L_Hand", (0.4, 0.0, 1.2), (0.5, 0.0, 1.1), "L_UpperArm"),
    ("L_Thigh", (0.1, 0.0, 1.0), (0.1, 0.0, 0.6), "Pelvis"),
    ("L_Calf", (0.1, 0.0, 0.6), (0.1, 0.0, 0.1), "L_Thigh"),
    ("L_Foot", (0.1, 0.0, 0.1), (0.2, 0.0, 0.0), "L_Calf"),
    ("R_Clavicle", (-0.1, 0.0, 1.45), (-0.2, 0.0, 1.45), "Spine"),
    ("R_UpperArm", (-0.2, 0.0, 1.45), (-0.4, 0.0, 1.2), "R_Clavicle"),
    ("R_Hand", (-0.4, 0.0, 1.2), (-0.5, 0.0, 1.1), "R_UpperArm"),
    ("R_Thigh", (-0.1, 0.0, 1.0), (-0.1, 0.0, 0.6), "Pelvis"),
    ("R_Calf", (-0.1, 0.0, 0.6), (-0.1, 0.0, 0.1), "R_Thigh"),
    ("R_Foot", (-0.1, 0.0, 0.1), (-0.2, 0.0, 0.0), "R_Calf"),
]


def build_synthetic_rig(name):
    data = bpy.data.armatures.new(f"{name}_data")
    armature = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(armature)
    select(armature)
    bpy.ops.object.mode_set(mode="EDIT")
    for bone_name, head, tail, parent in SYNTHETIC_SPECS:
        bone = data.edit_bones.new(bone_name)
        bone.head = head
        bone.tail = tail
        if parent:
            bone.parent = data.edit_bones[parent]
    bpy.ops.object.mode_set(mode="OBJECT")
    mesh_data = bpy.data.meshes.new(f"{name}_mesh")
    mesh_data.from_pydata([(0.2, 0.0, 1.45), (0.4, 0.0, 1.2), (0.0, 0.0, 1.7)],
                          [], [(0, 1, 2)])
    mesh = bpy.data.objects.new(f"{name}_mesh", mesh_data)
    bpy.context.scene.collection.objects.link(mesh)
    mesh.parent = armature
    modifier = mesh.modifiers.new("Armature", "ARMATURE")
    modifier.object = armature
    head_group = mesh.vertex_groups.new(name="Head")
    head_group.add([2], 1.0, "REPLACE")
    arm_group = mesh.vertex_groups.new(name="L_UpperArm")
    arm_group.add([0, 1], 1.0, "REPLACE")
    return armature


def run_synthetic():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    build_synthetic_rig("Hero_FP")
    build_synthetic_rig("Hero_TP")
    fp_mesh = bpy.data.objects["Hero_FP_mesh"]
    pre_bones = {arm.name: len(arm.data.bones)
                 for arm in bpy.data.objects if arm.type == "ARMATURE"}
    report = armature_merge.merge_for_mapping(bpy.data.objects["Hero_FP"])
    merged_count = sum(item["count"] for item in report["merged_duplicates"])
    log(f"MERGE_REPORT main={report['main']} total_bones={report['total_bones']} "
        f"merged={merged_count} anchor={report['anchor']}")
    check("SYNTH_MAIN 主骨架", report["main"] == "Hero_TP", report["main"])
    check("SYNTH_MERGE 同名骨全部原地合并",
          merged_count == len(SYNTHETIC_SPECS),
          f"{merged_count}/{len(SYNTHETIC_SPECS)}")
    check("SYNTH_NO_NEW 没有重复新建骨", report["added_bones"] == 0,
          f"新增 {report['added_bones']}")
    check("SYNTH_NODUP 无重名残留", not report["duplicate_names"],
          str(report["duplicate_names"]))
    check("SYNTH_TOTAL 总骨数不变",
          report["total_bones"] == sum(pre_bones.values()),
          f"{report['total_bones']}/{sum(pre_bones.values())}")
    check("SYNTH_WORLD 世界位置误差",
          report["head_error"] < 1e-6 and report["tail_error"] < 1e-6,
          f"{report['head_error']:.2e}/{report['tail_error']:.2e}")
    check("SYNTH_VGROUP 顶点组沿用同名、不改名",
          all(fp_mesh.vertex_groups.get(name) is not None
              for name in ("Head", "L_UpperArm")),
          str([group.name for group in fp_mesh.vertex_groups]))
    check("SYNTH_BINDING 网格绑到主骨架",
          report["mesh_binding_ok"] and fp_mesh.parent.name == "Hero_TP",
          f"parent={fp_mesh.parent.name if fp_mesh.parent else None}")
    check("SYNTH_BACKUP 备份存在", report["backup_exists"],
          report["backup_collection"])
    main = bpy.data.objects["Hero_TP"]
    check("SYNTH_KEEP 主骨架原骨名保留",
          all(name in main.data.bones for name, *_ in SYNTHETIC_SPECS), "")
    failed = [name for name, ok in results if not ok]
    log(f"MERGE_SUMMARY synthetic: {len(results) - len(failed)}/{len(results)} 通过"
        + (f"，失败 {failed}" if failed else ""))
    return 1 if failed else 0


if SYNTHETIC:
    sys.exit(run_synthetic())

log(f"MERGE_MODEL {LABEL} {MODEL}")
log(f"MERGE_MD5_BEFORE {digest_before}")

# 合并前快照：骨骼世界头/尾、网格绑定、备份期望骨数
pre = {}
for armature in [o for o in bpy.data.objects if o.type == "ARMATURE"]:
    pre[armature.name] = {
        "bones": {
            bone.name: (armature.matrix_world @ bone.head_local,
                        armature.matrix_world @ bone.tail_local)
            for bone in armature.data.bones
        },
        "meshes": [mesh.name for mesh in bound_meshes(armature)],
        "mesh_parented": {mesh.name: mesh.parent == armature
                          for mesh in bound_meshes(armature)},
    }

groups = armature_merge.find_character_groups()
log(f"MERGE_GROUPS {len(groups)} "
    + " | ".join("+".join(arm.name for arm in group) for group in groups))

# 预期新建/并入骨数与世界位置（独立于合并函数重算一遍）
expected = {}
expected_main_name = None
expected_main_span = None
expected_added = 0
expected_merged = 0
merged_group = groups[0] if groups else []
if merged_group:
    main = armature_merge._pick_main(merged_group)
    expected_main_name = main.name
    expected_main_span = abm.build_features(main)[1]
    existing = {bone.name for bone in main.data.bones}
    for bone in main.data.bones:
        expected[bone.name] = (main.matrix_world @ bone.head_local,
                               main.matrix_world @ bone.tail_local, main.name)
    for other in merged_group:
        if other == main:
            continue
        mapping, merged = plan_bone_names([b.name for b in other.data.bones],
                                          existing)
        expected_merged += len(merged)
        for bone in other.data.bones:
            if bone.name in merged:
                continue  # 同名骨并进主骨架，位置以主骨架为准
            expected[mapping[bone.name]] = (
                other.matrix_world @ bone.head_local,
                other.matrix_world @ bone.tail_local,
                other.name,
            )
        expected_added += len(other.data.bones) - len(merged)
        log(f"MERGE_PLAN {other.name} -> {main.name} 同名并入 {len(merged)} 骨，"
            f"新建 {len(other.data.bones) - len(merged)} 骨")

if groups:
    report = armature_merge.merge_for_mapping(groups[0][0])
else:
    report = armature_merge.merge_for_mapping(
        next((o for o in bpy.data.objects if o.type == "ARMATURE"), None))

if not groups:
    armature = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    check("MERGE_SKIP 单骨架不合并",
          report.get("merged") is False and report.get("reason") == "single",
          f"reason={report.get('reason')}")
    check("MERGE_COUNT 骨架数量未变",
          len([o for o in bpy.data.objects if o.type == "ARMATURE"]) == len(pre),
          f"{len(pre)}")
    no_backup = not any(armature_merge.BACKUP_COLLECTION_PREFIX in c.name
                        for c in bpy.data.collections)
    check("MERGE_NO_BACKUP 未产生备份集合", no_backup)
else:
    armature = report.get("armature")
    select(armature)
    log("MERGE_REPORT " + " | ".join(
        f"{key}={report[key]}" for key in
        ("main", "anchor", "total_bones", "added_bones", "head_error",
         "tail_error", "roll_error_deg", "backup_collection", "backup_exists",
         "mesh_binding_ok")))
    for item in report["secondaries"]:
        log(f"MERGE_SECONDARY {item['name']} bones={item['bones']} backup={item['backup']}")
    for item in report["bindings"]:
        log(f"MERGE_MESH {item['name']} mod={item['armature_modifiers']} "
            f"vg_renamed={item['vertex_groups_renamed']} "
            f"parent_ok={item['parent_ok']} modifier_ok={item['modifier_ok']}")
    if report["merged_duplicates"]:
        for item in report["merged_duplicates"][:20]:
            log(f"MERGE_DUP {item['armature']}: {item['count']} 根同名骨并入")
    for warning in report["warnings"][:10]:
        log(f"MERGE_WARN {warning}")

    main_bones = len(pre[armature.name]["bones"])
    check("MERGE_MAIN 主骨架选择",
          armature.name == expected_main_name,
          f"{armature.name}")
    check("MERGE_TOTAL 总骨数 = 主骨架 + 新建",
          report["total_bones"] == main_bones + expected_added
          and len(armature.data.bones) == main_bones + expected_added,
          f"{report['total_bones']} / 期望 {main_bones + expected_added}")
    check("MERGE_ADDED 次骨架骨骼按同名规则并入",
          report["added_bones"] == expected_added,
          f"新增 {report['added_bones']} / 期望 {expected_added}")
    merged_report = sum(item["count"] for item in report["merged_duplicates"])
    check("MERGE_MERGED 同名骨并入数一致",
          merged_report == expected_merged,
          f"{merged_report} / 期望 {expected_merged}")
    check("MERGE_WORLD 骨骼世界位置误差 < 0.1mm",
          report["head_error"] < 1e-4 and report["tail_error"] < 1e-4,
          f"头 {report['head_error']:.8f} m，尾 {report['tail_error']:.8f} m")
    check("MERGE_ROLL roll 误差 < 0.1°",
          report["roll_error_deg"] < 0.1,
          f"{report['roll_error_deg']:.6f}°")

    # 独立复算：每根预置骨骼的世界头/尾
    max_head = max_tail = 0.0
    missing = []
    for name, (head, tail, source) in expected.items():
        bone = armature.data.bones.get(name)
        if bone is None:
            missing.append(name)
            continue
        max_head = max(max_head,
                       ((armature.matrix_world @ bone.head_local) - head).length)
        max_tail = max(max_tail,
                       ((armature.matrix_world @ bone.tail_local) - tail).length)
    check("MERGE_INDEPENDENT 逐骨世界位置复核",
          not missing and max_head < 1e-4 and max_tail < 1e-4,
          f"缺 {len(missing)} 骨，头误差 {max_head:.8f}，尾误差 {max_tail:.8f}")

    names = [bone.name for bone in armature.data.bones]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    check("MERGE_DUPLICATE 无重名残留", not duplicates, str(duplicates))

    binding_ok = True
    for mesh_name in (name for info in pre.values() for name in info["meshes"]):
        mesh = bpy.data.objects.get(mesh_name)
        if mesh is None:
            binding_ok = False
            continue
        targets = {mod.object for mod in mesh.modifiers if mod.type == "ARMATURE"}
        if targets != {armature}:
            binding_ok = False
        if mesh.parent is not None and mesh.parent != armature:
            # 只允许原本就挂在非骨架对象（如空物体）下的网格
            binding_ok = False
    check("MERGE_BINDING 所有网格绑到主骨架", binding_ok)

    collection = bpy.data.collections.get(report["backup_collection"])
    backup_bones = {obj.name: len(obj.data.bones) for obj in
                    (collection.objects if collection else [])}
    ok_backup = bool(collection) and all(
        name in backup_bones for name in report["backup_objects"])
    for key, info in pre.items():
        suffix = f"{key}{armature_merge.BACKUP_SUFFIX}"
        matches = [name for name in backup_bones if name.startswith(suffix)]
        if not matches:
            ok_backup = False
        else:
            ok_backup = ok_backup and backup_bones[matches[0]] == len(info["bones"])
    check("MERGE_BACKUP 备份存在且骨数一致", ok_backup,
          f"{report['backup_objects']} -> {backup_bones}")
    check("MERGE_ANCHOR 次骨架根挂在主骨架根下",
          report["anchor"] in armature.data.bones,
          str(report["anchor"]))

    span_after = abm.build_features(armature)[1]
    check("MERGE_FRAME 身高标定仍按主骨架",
          abs(span_after - expected_main_span) < 1e-4,
          f"{expected_main_span:.4f} -> {span_after:.4f}")

# ---------------------------------------------------------------- 自动映射
res = bpy.ops.object.auto_detect_bone_mapping()
check("MAP_OPERATOR 自动映射执行", res == {"FINISHED"}, str(res))
scene = bpy.context.scene
armature = bpy.context.view_layer.objects.active
if armature is None or armature.type != "ARMATURE":
    armature = next(o for o in bpy.data.objects if o.type == "ARMATURE")
log(f"MAP_SUMMARY {scene.auto_map_summary}")
key_fields = ("center_bone", "groove_bone", "upper_body_bone", "lower_body_bone",
              "neck_bone", "head_bone", "left_shoulder_bone", "right_shoulder_bone",
              "left_upper_arm_bone", "right_upper_arm_bone",
              "left_lower_arm_bone", "right_lower_arm_bone",
              "left_hand_bone", "right_hand_bone",
              "left_thigh_bone", "right_thigh_bone",
              "left_calf_bone", "right_calf_bone",
              "left_foot_bone", "right_foot_bone")
log("MAP_KEY " + " | ".join(f"{field}={getattr(scene, field, '') or '∅'}"
                            for field in key_fields))
log("MAP_LOW_CONF " + scene.auto_map_low_confidence.replace("\n", " | "))
log(f"MAP_REPORT {scene.auto_map_report_path}")

# 自动映射选中的骨骼是否属于合并后骨架、是否重复占骨
filled = {field: getattr(scene, field) for field in
          ("center_bone", "upper_body_bone", "lower_body_bone", "neck_bone",
           "head_bone", "left_upper_arm_bone", "right_upper_arm_bone",
           "left_thigh_bone", "right_thigh_bone") if getattr(scene, field, "")}
missing_fields = [field for field, bone in filled.items()
                  if bone not in armature.data.bones]
check("MAP_VALID 填写的骨骼都在合并后骨架中", not missing_fields,
      str(missing_fields))

if E2E:
    select(armature)
    res = bpy.ops.object.rename_to_mmd()
    check("E2E_1 重命名为MMD", res == {"FINISHED"}, str(res))
    res = bpy.ops.object.complete_missing_bones()
    check("E2E_2 重建标准骨骼", res == {"FINISHED"}, str(res))
    res = bpy.ops.object.add_mmd_ik()
    check("E2E_3 添加MMD IK", res == {"FINISHED"}, str(res))
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    ik = [name for name in ("左足ＩＫ", "右足ＩＫ", "左つま先ＩＫ", "右つま先ＩＫ")
          if name in armature.data.bones]
    check("E2E_4 IK 骨骼已创建", len(ik) == 4, str(ik))
    select(armature)
    res = bpy.ops.object.convert_to_apose()
    check("E2E_5 转换为A-Pose", res == {"FINISHED"}, str(res))

digest_after = md5(MODEL)
check("FILE_UNCHANGED 原始文件未被修改", digest_after == digest_before,
      digest_after)

log("")
failed = [name for name, ok in results if not ok]
log(f"MERGE_SUMMARY {LABEL}: {len(results) - len(failed)}/{len(results)} 通过"
    + (f"，失败 {failed}" if failed else ""))
sys.exit(1 if failed else 0)
