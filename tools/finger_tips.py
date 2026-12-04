"""手指末端骨对齐到蒙皮指尖的共用逻辑。"""

import bpy

from mathutils import Vector

# 场景字段：映射结果中的手指末端（用于「尾部对齐子级」工具）
FINGER_TIP_FIELDS = (
    "left_thumb_2", "right_thumb_2",
    "left_index_3", "right_index_3",
    "left_middle_3", "right_middle_3",
    "left_ring_3", "right_ring_3",
    "left_pinky_3", "right_pinky_3",
)

# MMD 标准名：重建标准骨骼时使用
FINGER_TIP_BONES = (
    "左親指２", "右親指２",
    "左人指３", "右人指３",
    "左中指３", "右中指３",
    "左薬指３", "右薬指３",
    "左小指３", "右小指３",
)


def collect_finger_tips(armature, bone_names):
    """一次遍历绑定网格，返回 {骨名: 强权重顶点列表 [(权重, 骨架局部坐标)]}。"""
    inv = armature.matrix_world.inverted()
    buckets = {name: [] for name in bone_names}
    for mesh_obj in bpy.data.objects:
        if mesh_obj.type != 'MESH':
            continue
        if not any(mod.type == 'ARMATURE' and mod.object == armature
                   for mod in mesh_obj.modifiers):
            continue
        group_names = {}
        for name in bone_names:
            group = mesh_obj.vertex_groups.get(name)
            if group is not None:
                group_names[group.index] = name
        if not group_names:
            continue
        to_local = inv @ mesh_obj.matrix_world
        for vertex in mesh_obj.data.vertices:
            for item in vertex.groups:
                name = group_names.get(item.group)
                if name is not None and item.weight > 0.05:
                    buckets[name].append((item.weight, to_local @ vertex.co))
    return buckets


def finger_tip_from_entries(entries, head):
    """取权重接近最强的那批顶点里、离骨头最远的 3 个的平均作为指尖。"""
    if not entries:
        return None
    strongest = max(weight for weight, _co in entries)
    threshold = max(0.5, strongest * 0.8)
    strong = [co for weight, co in entries if weight >= threshold]
    if not strong:
        return None
    strong.sort(key=lambda co: (co - head).length)
    top = strong[-3:]
    tip = Vector((0.0, 0.0, 0.0))
    for co in top:
        tip += co
    return tip / len(top)


def apply_finger_tip(bone, tip):
    """把 bone.tail 设到指尖。指尖点退化（近 0）时不动并返回 False。

    不比较原方向、也不限制新长度相对旧长度的比例：不少模型的末端指骨
    本身很短或朝错方向，按网格修正后长度变化可能很大。
    """
    if tip is None:
        return False
    old_vec = bone.tail - bone.head
    new_vec = tip - bone.head
    if new_vec.length < 1e-4:
        return False
    if (old_vec - new_vec).length <= 1e-5:
        return False
    bone.tail = tip
    return True
