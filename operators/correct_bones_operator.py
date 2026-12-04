import bpy
import math

from mathutils import Matrix, Vector

from .. import bone_utils


def _align_facing(obj, scene):
    """把角色前方转到世界 -Y（Blender 正面，MMD 导出约定）。

    前方由「左肩 − 右肩」×「身体上方向」得出；若脚尖方向与之相反，
    说明左右字段可能填反，改用脚尖方向。返回旋转角度（度），
    无法判断时返回 None。
    """
    db = obj.data.bones
    left = getattr(scene, "left_upper_arm_bone", "")
    right = getattr(scene, "right_upper_arm_bone", "")
    if not (left and right and left in db and right in db):
        return None

    mw3 = obj.matrix_world.to_3x3()
    neck = getattr(scene, "neck_bone", "")
    upper = getattr(scene, "upper_body_bone", "")
    if neck and upper and neck in db and upper in db:
        up = mw3 @ (db[neck].head_local - db[upper].head_local)
    else:
        up = Vector((0.0, 0.0, 1.0))
    if up.length < 1e-6:
        up = Vector((0.0, 0.0, 1.0))
    up.normalize()

    lat = mw3 @ (db[left].head_local - db[right].head_local)
    lat = lat - up * lat.dot(up)
    if lat.length < 1e-6:
        return None
    fwd = lat.normalized().cross(up).normalized()

    toe = getattr(scene, "left_toe_bone", "")
    foot = getattr(scene, "left_foot_bone", "")
    if toe and foot and toe in db and foot in db:
        toe_dir = mw3 @ (db[toe].head_local - db[foot].head_local)
        toe_dir = toe_dir - up * toe_dir.dot(up)
        if toe_dir.length > 1e-6:
            toe_dir.normalize()
            if fwd.dot(toe_dir) < 0:
                fwd = toe_dir

    if fwd.xy.length < 1e-6:   # 人物躺倒，前方落在竖直轴上
        return None

    angle = math.atan2(-fwd.x, -fwd.y)
    rot = Matrix.Rotation(angle, 4, 'Z')

    # 骨架与所有绑定网格一起转；挂在骨架下的中间父级也纳入，
    # 只对「父级不在集合内」的根对象应用，避免重复变换。
    pool = {obj}
    for mesh_obj in bpy.data.objects:
        if mesh_obj.type != 'MESH':
            continue
        if not any(mod.type == 'ARMATURE' and mod.object == obj
                   for mod in mesh_obj.modifiers):
            continue
        chain = []
        item = mesh_obj
        linked = False
        while item is not None:
            if item is obj:
                linked = True
                break
            chain.append(item)
            item = item.parent
        if linked:
            # 挂在骨架下的网格及其中间父级：只转最上层，子级跟随
            pool.update(chain)
        else:
            # 没有父子关系、仅靠修改器绑定的网格：自己作为根一起转
            pool.add(mesh_obj)
    for item in pool:
        if item.parent is None or item.parent not in pool:
            item.matrix_world = rot @ item.matrix_world
    bpy.context.view_layer.update()
    return math.degrees(angle)


class OBJECT_OT_correct_bones(bpy.types.Operator):
    """归正骨骼：创建备份、设置原点并取消动画，如果骨骼原点已在正确位置，则不需要点击"""
    bl_idname = "object.correct_bones"
    bl_label = "Correct Bones"

    def execute(self, context):
        obj = bone_utils.resolve_armature(context)
        if not obj:
            self.report({'WARNING'}, "没有选择骨架对象")
            return {'CANCELLED'}

        scene = context.scene
        
        # 获取上半身骨骼
        upper_body_bone_name = getattr(scene, "upper_body_bone", None)
        if not upper_body_bone_name:
            self.report({'WARNING'}, "请先设置上半身骨骼")
            return {'CANCELLED'}

        upper_body_bone = obj.pose.bones.get(upper_body_bone_name)
        if not upper_body_bone:
            self.report({'WARNING'}, f"未找到上半身骨骼：{upper_body_bone_name}")
            return {'CANCELLED'}

        # 获取上半身骨骼的头部位置（世界坐标）
        upper_body_bone_obj = obj.data.bones.get(upper_body_bone_name)
        if not upper_body_bone_obj:
            self.report({'WARNING'}, f"未找到骨骼数据：{upper_body_bone_name}")
            return {'CANCELLED'}

        # 创建骨架备份（校验通过后再创建，避免失败时留下备份对象）
        backup_data = obj.data.copy()
        backup_data.name = f"{obj.data.name}_backup"
        backup_obj = bpy.data.objects.new(f"{obj.name}_backup", backup_data)
        bpy.context.collection.objects.link(backup_obj)

        backup_obj.matrix_world = obj.matrix_world
        backup_obj.hide_viewport = True
        backup_obj.hide_render = True

        self.report({'INFO'}, f"已创建骨架备份：{backup_obj.name}")

        # 计算目标原点位置（世界坐标）：X 为上半身骨骼的 X，Y 和 Z 为 0
        target_location = obj.matrix_world @ upper_body_bone_obj.head_local
        target_origin = (target_location.x, target_location.y, 0.0)
        
        # 保存骨架对象当前的位置
        original_location = obj.location.copy()
        
        # 将 3D 游标移动到目标原点位置
        original_cursor_location = context.scene.cursor.location.copy()
        context.scene.cursor.location = target_origin
        
        original_mode = obj.mode
        # origin_set 需要在物体模式下执行
        if original_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        
        # 记录进入时的选择状态，结束时恢复
        original_selected = list(context.selected_objects)
        original_active = context.view_layer.objects.active

        # 选择骨架对象
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        context.view_layer.objects.active = obj
        
        # 使用 origin_set 操作符将原点设置到 3D 游标位置
        bpy.ops.object.origin_set(type='ORIGIN_CURSOR', center='MEDIAN')
        
        # 将骨架坐标归零
        obj.location = (0.0, 0.0, 0.0)
        context.view_layer.update()

        # 归正朝向：把角色前方转到 Blender / MMD 约定的 -Y，只绕世界 Z 轴转。
        # 前方 = 左肩上臂 head 差 × 身体上方向；左右字段不全时跳过并提示。
        rotated_deg = _align_facing(obj, scene)
        if rotated_deg is None:
            self.report({'WARNING'},
                        "左右上臂骨骼未设置，已跳过朝向归正（位置与动画仍已归正）")
        elif abs(rotated_deg) > 0.5:
            self.report({'INFO'}, f"已绕 Z 轴旋转 {rotated_deg:.1f}° 归正面朝向")

        # 清除所有骨骼的姿势变换（pose 数据属性，任意模式下均可重置，无需切换姿态模式）
        for pb in obj.pose.bones:
            if pb.rotation_mode == 'QUATERNION':
                pb.rotation_quaternion.identity()
            elif pb.rotation_mode == 'AXIS_ANGLE':
                pb.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
            else:
                pb.rotation_euler.zero()
            pb.scale = (1.0, 1.0, 1.0)
            pb.location = (0.0, 0.0, 0.0)
        
        # 删除所有动作（动画）
        if obj.animation_data:
            obj.animation_data.action = None
            if obj.animation_data.nla_tracks:
                for track in obj.animation_data.nla_tracks:
                    obj.animation_data.nla_tracks.remove(track)
        # 重新加载视图
        context.view_layer.update()

        # 恢复进入时的模式
        if obj.mode != original_mode:
            bpy.ops.object.mode_set(mode=original_mode)

        # 恢复 3D 游标与进入时的选择状态
        scene.cursor.location = original_cursor_location
        for selected_obj in context.selected_objects:
            selected_obj.select_set(False)
        for selected_obj in original_selected:
            selected_obj.select_set(True)
        context.view_layer.objects.active = original_active
        
        self.report({'INFO'}, "已归正骨骼：设置原点并清除动画")
        return {'FINISHED'}


def register():
    bpy.utils.register_class(OBJECT_OT_correct_bones)


def unregister():
    bpy.utils.unregister_class(OBJECT_OT_correct_bones)


if __name__ == "__main__":
    register()
