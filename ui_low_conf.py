"""低置信度字段列表：固定行数、超出滚动，可定位到对应骨骼。

列表只负责显示与定位，字段本身的字符串（scene.auto_map_low_confidence）
与标红用的字段名（scene.auto_map_low_conf_fields）保持不变。
"""

import bpy

from . import bone_utils


class AutoMapLowConfItem(bpy.types.PropertyGroup):
    """一条低置信度记录。"""

    label: bpy.props.StringProperty(name="字段", default="")
    bone: bpy.props.StringProperty(name="已填入骨骼", default="")
    score: bpy.props.FloatProperty(name="置信度", default=0.0, precision=2)
    reason: bpy.props.StringProperty(name="原因", default="")


class OBJECT_UL_auto_map_low_conf(bpy.types.UIList):
    """两列：字段名 / 已填入骨骼与分数。"""

    bl_idname = "OBJECT_UL_auto_map_low_conf"

    def draw_item(self, context, layout, data, item, icon, active_data,
                  active_propname, index):
        row = layout.row(align=True)
        split = row.split(factor=0.45, align=True)
        split.label(text=item.label)
        right = split.row(align=True)
        right.label(text=item.bone or "（空）")
        right.label(text=f"{item.score:.2f}")


def refresh_low_conf_items(scene, rows):
    """按 (label, bone, score, reason) 重建列表。"""
    items = scene.auto_map_low_conf_items
    items.clear()
    for label, bone, score, reason in rows:
        item = items.add()
        item.label = label
        item.bone = bone or ""
        item.score = score
        item.reason = reason or ""
    scene.auto_map_low_conf_index = 0 if items else -1


class OBJECT_OT_locate_low_conf_bone(bpy.types.Operator):
    """选中列表中该字段填入的骨骼"""

    bl_idname = "object.locate_low_conf_bone"
    bl_label = "定位到该骨"
    bl_description = "选中低置信度字段填入的骨骼，并在视图中框显"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = context.scene
        items = scene.auto_map_low_conf_items
        index = scene.auto_map_low_conf_index
        if not (0 <= index < len(items)):
            self.report({'WARNING'}, "请先在列表中选择一项")
            return {'CANCELLED'}

        item = items[index]
        armature = bone_utils.resolve_armature(context)
        if not armature:
            self.report({'WARNING'}, "未选择骨架对象")
            return {'CANCELLED'}

        bone = armature.data.bones.get(item.bone)
        if bone is None:
            self.report({'WARNING'}, f"骨架中找不到骨骼：{item.bone or '（空）'}")
            return {'CANCELLED'}

        context.view_layer.objects.active = armature
        armature.select_set(True)
        if armature.mode != 'POSE':
            try:
                bpy.ops.object.mode_set(mode='POSE')
            except RuntimeError:
                self.report({'WARNING'}, "无法进入姿态模式，已取消定位")
                return {'CANCELLED'}

        pose_bone = armature.pose.bones.get(bone.name)
        if pose_bone is None:
            self.report({'WARNING'}, f"骨架中找不到姿态骨：{bone.name}")
            return {'CANCELLED'}
        for other in armature.pose.bones:
            other.select = False
        pose_bone.select = True
        armature.data.bones.active = bone

        # 框显依赖 3D 视图上下文，拿不到时只保留选中
        if context.screen:
            for area in context.screen.areas:
                if area.type != 'VIEW_3D':
                    continue
                with context.temp_override(area=area, region=area.regions[-1]):
                    try:
                        bpy.ops.view3d.view_selected()
                    except RuntimeError:
                        pass
                break
        return {'FINISHED'}
