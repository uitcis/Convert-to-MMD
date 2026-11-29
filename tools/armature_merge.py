"""自动合并同一角色的多套骨架，供自动映射前调用。

有些模型把同一角色拆成多套骨架（例如第一人称 `FP` 与第三人称 `TP`
各绑定一份网格）。自动映射只看一套骨架，会漏掉另一半身体的骨骼，
因此映射前先合并：

1. 找出「同一角色」的骨架组：
   - 共享网格：同一个网格的 Armature 修改器/父级同时指向多套骨架；
   - 命名变体：两套骨架名称只差一个词（如 FP/TP），且各自绑定的网格
     名称也只差同一个词，并且两套骨架都含左右两侧肢体（排除左右半身
     拆件的误判）。
2. 合并前备份：主骨架（合并前）与所有次骨架各复制一份，放进独立的
   备份集合并隐藏。
3. 合并：次骨架的骨骼按世界矩阵写入主骨架，逐骨保持头/尾世界位置与
   roll；与主骨架重名的骨骼加来源前缀（如 `FP_`）并记录映射。
4. 次骨架的根骨挂到主骨架的「上半身」或「全ての親」下；两者都不存在
   时（映射前的原始骨架通常如此）挂到主骨架根骨，并在报告里注明。
5. 次骨架绑定的网格：Armature 修改器改指主骨架，父级改挂主骨架（保持
   世界矩阵），顶点组按重命名表同步改名。
6. 删除次骨架对象，合并后校验世界位置误差、总骨数、重名残留、网格
   绑定与备份，结果写入映射依据报告。

纯字符串/命名规划函数不依赖 bpy，便于单测。
"""

import math
import time

import bpy
from mathutils import Vector

from .merge_plan import (
    SECONDARY_BONES_KEY, has_both_sides, plan_bone_names, source_prefix,
    variant_pair,
)

BACKUP_SUFFIX = "_merge_backup"
BACKUP_COLLECTION_PREFIX = "MMD骨架合并备份_"
# 次骨架根骨的挂点优先级；都不存在时退到主骨架根骨
ANCHOR_NAMES = ("上半身", "全ての親")


# ---------------------------------------------------------------- 检测

def _armature_objects():
    return [obj for obj in bpy.data.objects if obj.type == "ARMATURE"]


def _bound_meshes(armature):
    """绑定到该骨架的网格（修改器或父级任一指向即算）。"""
    bound = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        targets = {mod.object for mod in obj.modifiers
                   if mod.type == "ARMATURE" and mod.object}
        if obj.parent and obj.parent.type == "ARMATURE":
            targets.add(obj.parent)
        if armature in targets:
            bound.append(obj)
    return bound


def _mesh_armatures(mesh):
    """网格绑定的全部骨架（共享网格的判据）。"""
    arms = set()
    if mesh.parent and mesh.parent.type == "ARMATURE":
        arms.add(mesh.parent)
    for mod in mesh.modifiers:
        if mod.type == "ARMATURE" and mod.object:
            arms.add(mod.object)
    return {arm for arm in arms if arm.type == "ARMATURE"}


def _same_character_by_name(first, second):
    """命名变体判据：骨架名与各自绑定网格名都只差同一个词。"""
    pair = variant_pair(first.name, second.name)
    if pair is None:
        return False
    index, token_a, token_b = pair
    meshes_a = _bound_meshes(first)
    meshes_b = _bound_meshes(second)
    if not meshes_a or not meshes_b:
        return False
    for mesh_a in meshes_a:
        for mesh_b in meshes_b:
            mesh_diff = variant_pair(mesh_a.name, mesh_b.name)
            if (mesh_diff and mesh_diff[0] == index
                    and mesh_diff[1].lower() == token_a.lower()
                    and mesh_diff[2].lower() == token_b.lower()):
                return True
    return False


def find_character_groups():
    """返回「同一角色」的骨架分组（每组 >= 2 套骨架，按名称排序）。"""
    arms = _armature_objects()
    index_of = {arm.name: index for index, arm in enumerate(arms)}
    parent = list(range(len(arms)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first, second):
        root_first, root_second = find(first), find(second)
        if root_first != root_second:
            parent[root_second] = root_first

    # 1) 共享网格
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        owners = [index_of[arm.name] for arm in _mesh_armatures(obj)
                  if arm.name in index_of]
        for other in owners[1:]:
            union(owners[0], other)

    # 2) 命名变体（两个条件都成立才合并，避免误伤左右半身拆件）
    for first_index, first in enumerate(arms):
        for second in arms[first_index + 1:]:
            second_index = index_of[second.name]
            if find(first_index) == find(second_index):
                continue
            if not has_both_sides(first.data.bones.keys()):
                continue
            if not has_both_sides(second.data.bones.keys()):
                continue
            if _same_character_by_name(first, second):
                union(first_index, second_index)

    groups = {}
    for index, arm in enumerate(arms):
        groups.setdefault(find(index), []).append(arm)
    result = [sorted(group, key=lambda item: item.name)
              for group in groups.values() if len(group) > 1]
    return sorted(result, key=lambda group: group[0].name)


def _pick_main(group):
    """主骨架：绑定网格最多者优先，其次骨骼最多者。"""
    return max(group, key=lambda arm: (len(_bound_meshes(arm)),
                                       len(arm.data.bones), arm.name))


# ---------------------------------------------------------------- 合并

def _unique_object_name(base):
    name = base
    counter = 1
    while name in bpy.data.objects:
        name = f"{base}.{counter:03d}"
        counter += 1
    return name


def _make_active(obj):
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _backup_collection():
    name = f"{BACKUP_COLLECTION_PREFIX}{time.strftime('%Y%m%d_%H%M%S')}"
    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
    return collection


def _backup(armature, collection):
    """复制骨架对象与数据到备份集合（隐藏），返回副本对象。"""
    duplicate = armature.copy()
    duplicate.data = armature.data.copy()
    duplicate.name = _unique_object_name(f"{armature.name}{BACKUP_SUFFIX}")
    collection.objects.link(duplicate)
    duplicate.hide_viewport = True
    duplicate.hide_render = True
    return duplicate


def _anchor_name(edit_bones):
    for name in ANCHOR_NAMES:
        if name in edit_bones:
            return name
    roots = [bone.name for bone in edit_bones if bone.parent is None]
    return roots[0] if roots else None


def _reparent_mesh(mesh, old_armature, new_armature):
    """修改器改指新骨架、父级改挂新骨架（保持世界矩阵），返回改动的修改器数。"""
    changed = 0
    for mod in mesh.modifiers:
        if mod.type == "ARMATURE" and mod.object == old_armature:
            mod.object = new_armature
            changed += 1
    if mesh.parent == old_armature:
        world = mesh.matrix_world.copy()
        mesh.parent = new_armature
        mesh.matrix_world = world
    return changed


def _reparent_other_children(old_armature, new_armature):
    reparented = 0
    for child in list(old_armature.children):
        if child.type == "MESH":
            continue
        world = child.matrix_world.copy()
        child.parent = new_armature
        child.matrix_world = world
        reparented += 1
    return reparented


def _collect_bone_specs(armature, mapping):
    """把次骨架骨骼转成待创建规格（世界空间，父骨先于子骨）。"""
    depths = {}
    for bone in armature.data.bones:
        depth = 0
        current = bone.parent
        while current is not None:
            depth += 1
            current = current.parent
        depths[bone.name] = depth
    rotation = armature.matrix_world.to_3x3()
    specs = []
    for bone in sorted(armature.data.bones,
                       key=lambda item: (depths[item.name], item.name)):
        local = bone.matrix_local.to_3x3()
        specs.append({
            "old": bone.name,
            "new": mapping[bone.name],
            "parent": bone.parent.name if bone.parent else None,
            "head": armature.matrix_world @ bone.head_local,
            "tail": armature.matrix_world @ bone.tail_local,
            "z_axis": rotation @ (local @ Vector((0.0, 0.0, 1.0))),
            "connect": bone.use_connect,
        })
    return specs


def _create_bones(main, spec_groups):
    """在主骨架编辑模式里按世界位置创建骨骼，返回 (记录, 锚点名, 警告)。"""
    created = []
    warnings = []
    _make_active(main)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        edit_bones = main.data.edit_bones
        anchor = _anchor_name(edit_bones)
        anchor_bone = edit_bones.get(anchor) if anchor else None
        to_main = main.matrix_world.inverted()
        to_main_rotation = to_main.to_3x3()
        for prefix, specs in spec_groups:
            new_names = {spec["old"]: spec["new"] for spec in specs}
            for spec in specs:
                bone = edit_bones.new(spec["new"])
                bone.head = to_main @ spec["head"]
                bone.tail = to_main @ spec["tail"]
                if (bone.tail - bone.head).length < 1e-6:
                    bone.tail = bone.head + Vector((0.0, 0.0, 1e-5))
                    warnings.append(f"{spec['new']} 为零长度骨骼，尾部沿 +Z 补 1e-5")
                roll_axis = to_main_rotation @ spec["z_axis"]
                if roll_axis.length > 1e-9:
                    try:
                        bone.align_roll(roll_axis.normalized())
                    except (ValueError, RuntimeError):
                        warnings.append(f"{spec['new']} roll 对齐失败")
                parent_name = spec["parent"]
                if parent_name in new_names:
                    parent_bone = edit_bones.get(new_names[parent_name])
                else:
                    parent_bone = anchor_bone
                bone.parent = parent_bone
                connected = False
                if spec["connect"] and parent_bone is not None:
                    if (bone.head - parent_bone.tail).length < 1e-5:
                        bone.use_connect = True
                        connected = True
                    else:
                        warnings.append(f"{spec['new']} 原为连接骨但头尾不接，改为普通父子")
                elif parent_bone is None:
                    warnings.append(f"{spec['new']} 找不到可挂的父骨，保持为根")
                created.append({
                    "old": spec["old"],
                    "new": spec["new"],
                    "world_head": spec["head"].copy(),
                    "world_tail": spec["tail"].copy(),
                    "world_z": spec["z_axis"].normalized(),
                    "use_connect": connected,
                    "prefix": prefix,
                })
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    return created, anchor, warnings


def _rename_vertex_groups(mesh, mapping, warnings):
    """顶点组按重命名表改名（只处理真正改名的），返回 旧名 -> 新名。"""
    renamed = {}
    for old, new in mapping.items():
        if old == new:
            continue
        group = mesh.vertex_groups.get(old)
        if group is None:
            continue
        if new in mesh.vertex_groups:
            warnings.append(f"{mesh.name} 顶点组 {old} 无法改名为 {new}（已存在同名组）")
            continue
        group.name = new
        renamed[old] = new
    return renamed


def _measure(main, created, pre_bone_count):
    """合并后校验：世界位置/roll 误差、总骨数、重名残留。"""
    bpy.context.view_layer.update()
    matrix = main.matrix_world
    rotation = matrix.to_3x3()
    head_error = tail_error = roll_error = 0.0
    for item in created:
        bone = main.data.bones.get(item["new"])
        if bone is None:
            continue
        head_error = max(head_error,
                         ((matrix @ bone.head_local) - item["world_head"]).length)
        tail_error = max(tail_error,
                         ((matrix @ bone.tail_local) - item["world_tail"]).length)
        z_axis = rotation @ (bone.matrix_local.to_3x3() @ Vector((0.0, 0.0, 1.0)))
        if z_axis.length <= 1e-9:
            continue
        z_axis.normalize()
        dot = max(-1.0, min(1.0, z_axis.dot(item["world_z"])))
        roll_error = max(roll_error, math.acos(dot))
    names = [bone.name for bone in main.data.bones]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    return {
        "head_error": head_error,
        "tail_error": tail_error,
        "roll_error_deg": math.degrees(roll_error),
        "total_bones": len(names),
        "added_bones": len(names) - pre_bone_count,
        "duplicate_names": duplicates,
    }


def merge_group(main, others):
    """把 others 合并进 main，返回可直接写入报告的字典。"""
    report = {
        "merged": True,
        "main": main.name,
        "secondaries": [],
        "renamed": [],
        "warnings": [],
        "bindings": [],
        "backup_objects": [],
        "pre_main_bones": len(main.data.bones),
    }
    collection = _backup_collection()
    backup_ok = True
    main_backup = _backup(main, collection)
    report["backup_objects"].append(main_backup.name)

    # 备份次骨架，并记录每个次骨架绑定的网格（合并前）
    mesh_bindings = []
    mappings = {}
    for other in others:
        duplicate = _backup(other, collection)
        report["backup_objects"].append(duplicate.name)
        if len(duplicate.data.bones) != len(other.data.bones):
            backup_ok = False
        had_parent = {mesh.name: mesh.parent == other
                      for mesh in _bound_meshes(other)}
        mesh_bindings.append((other, _bound_meshes(other), had_parent))
        report["secondaries"].append({
            "name": other.name,
            "bones": len(other.data.bones),
            "backup": duplicate.name,
        })

    existing = {bone.name for bone in main.data.bones}
    spec_groups = []
    for index, other in enumerate(others):
        pair = variant_pair(main.name, other.name)
        prefix = source_prefix(pair[2]) if pair else f"S{index + 1}_"
        old_names = [bone.name for bone in other.data.bones]
        mapping = plan_bone_names(old_names, existing, prefix)
        mappings[other.name] = mapping
        conflict = {old: new for old, new in mapping.items() if old != new}
        if conflict:
            report["renamed"].extend(
                {"armature": other.name, "from": old, "to": new}
                for old, new in sorted(conflict.items()))
        spec_groups.append((prefix, _collect_bone_specs(other, mapping)))

    created, anchor, warnings = _create_bones(main, spec_groups)
    report["anchor"] = anchor
    report["warnings"].extend(warnings)
    # 记下次骨架骨骼名：特征提取只用主骨架骨骼标定身高/上轴
    main[SECONDARY_BONES_KEY] = "\n".join(item["new"] for item in created)

    # 网格改绑 + 顶点组改名
    for other, meshes, had_parent in mesh_bindings:
        mapping = mappings[other.name]
        for mesh in meshes:
            changed = _reparent_mesh(mesh, other, main)
            renamed = _rename_vertex_groups(mesh, mapping, report["warnings"])
            report["bindings"].append({
                "name": mesh.name,
                "armature_modifiers": changed,
                "vertex_groups_renamed": len(renamed),
                "parent_ok": mesh.parent == main if had_parent[mesh.name] else True,
                "modifier_ok": all(mod.object == main for mod in mesh.modifiers
                                   if mod.type == "ARMATURE"),
            })
        _reparent_other_children(other, main)

    # 删除次骨架对象，只保留备份
    for other, _meshes, _had_parent in mesh_bindings:
        data = other.data
        bpy.data.objects.remove(other, do_unlink=True)
        if data.users == 0:
            bpy.data.armatures.remove(data)

    report.update(_measure(main, created, report["pre_main_bones"]))
    report["backup_collection"] = collection.name
    report["backup_exists"] = (backup_ok
                               and all(name in bpy.data.objects
                                       for name in report["backup_objects"]))
    report["mesh_binding_ok"] = all(
        item["parent_ok"] and item["modifier_ok"] for item in report["bindings"])
    return report


def merge_for_mapping(armature):
    """自动映射前调用：检测同一角色的多套骨架并合并。

    Returns:
        dict: merged=True 时包含合并与校验结果；merged=False 时只有
              `reason`（single / none），调用方照常继续映射。
    """
    if armature is None or armature.type != "ARMATURE":
        return {"merged": False, "reason": "none"}
    groups = find_character_groups()
    group = next((item for item in groups if armature in item), None)
    if group is None:
        return {"merged": False, "reason": "single"}
    main = _pick_main(group)
    others = [item for item in group if item != main]
    report = merge_group(main, others)
    report["armature"] = bpy.data.objects.get(main.name)
    return report


def format_report_lines(report):
    """把合并结果转成映射依据报告里的文本行。"""
    if not report or not report.get("merged"):
        return []
    lines = [
        "",
        "=" * 64,
        "自动合并多骨架",
        "=" * 64,
        f"主骨架：{report['main']}（合并前 {report['pre_main_bones']} 根）",
    ]
    for item in report["secondaries"]:
        lines.append(f"已合并次骨架：{item['name']}（{item['bones']} 根）"
                     f"，备份 {item['backup']}")
    lines.append(f"合并后总骨数：{report['total_bones']} 根"
                 f"（新增 {report['added_bones']} 根）")
    lines.append(f"次骨架根挂点：{report.get('anchor') or '无'}")
    lines.append(f"世界位置误差：头 {report['head_error']:.6f} m，"
                 f"尾 {report['tail_error']:.6f} m，"
                 f"roll {report['roll_error_deg']:.4f}°")
    lines.append(f"重名残留：{len(report['duplicate_names'])} 处"
                 + (f"（{', '.join(report['duplicate_names'][:10])}）"
                    if report["duplicate_names"] else ""))
    if report["renamed"]:
        lines.append(f"重名骨改名：{len(report['renamed'])} 根")
        for item in report["renamed"][:30]:
            lines.append(f"    {item['armature']}: {item['from']} -> {item['to']}")
        if len(report["renamed"]) > 30:
            lines.append(f"    ……其余 {len(report['renamed']) - 30} 根见合并映射")
    else:
        lines.append("重名骨改名：无")
    for item in report["bindings"]:
        lines.append(f"网格 {item['name']}：修改器 {item['armature_modifiers']} 个改指主骨架，"
                     f"顶点组改名 {item['vertex_groups_renamed']} 个")
    lines.append(f"备份：{report['backup_collection']}"
                 f"（{len(report['backup_objects'])} 个骨架副本，"
                 f"{'存在' if report['backup_exists'] else '缺失'}）")
    if report["warnings"]:
        lines.append(f"合并提示：{len(report['warnings'])} 条")
        for warning in report["warnings"][:10]:
            lines.append(f"    {warning}")
    return lines
