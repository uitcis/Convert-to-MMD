"""骨架绑定网格的唯一查询实现。

判定：Armature 修改器指向该骨架，或父级就是该骨架（取并集）。
被 bone_utils.get_bound_meshes、armature_merge、auto_bone_mapping、
clear_unweighted_bones 共用——此前这四处各写了一份同样的循环。
"""
import bpy


def bound_meshes(armature):
    meshes = []
    for obj in bpy.data.objects:
        if obj.type != 'MESH':
            continue
        if obj.parent == armature or any(
                mod.type == 'ARMATURE' and mod.object == armature
                for mod in obj.modifiers):
            meshes.append(obj)
    return meshes
