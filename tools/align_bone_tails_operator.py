import bpy

from .. import bone_utils

# 判定「同一个点」的容差（骨架空间，单位与场景一致）
EPS = 1e-5


def _same_point(a, b):
    return (a - b).length <= EPS


class OBJECT_OT_align_bone_tails_to_children(bpy.types.Operator):
    """把所选骨骼的尾部移动到子级骨骼的头部"""

    bl_idname = "object.align_bone_tails_to_children"
    bl_label = "骨骼尾部对齐子级"
    bl_description = ("将所选骨骼的尾部移动到其子级骨骼的头部；"
                      "有多个子级且头部不重合时跳过，避免拉歪骨骼")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        # 骨架编辑模式下 context.mode 是 EDIT_ARMATURE，不是 EDIT
        mode = context.mode
        return mode in {'OBJECT', 'POSE'} or mode.startswith('EDIT')

    def execute(self, context):
        obj = bone_utils.resolve_armature(context)
        if not obj:
            self.report({'WARNING'}, "请选择一个骨架对象")
            return {'CANCELLED'}

        original_mode = obj.mode
        if original_mode != 'EDIT':
            bpy.ops.object.mode_set(mode='EDIT')
        edit_bones = obj.data.edit_bones

        selected = [bone for bone in edit_bones if bone.select]
        moved = 0
        unchanged = 0
        skipped = []

        for bone in selected:
            children = [child for child in bone.children if child != bone]
            if not children:
                continue
            # 子骨头部必须落在同一点，否则无法判断尾该往哪走
            target = children[0].head.copy()
            if any(not _same_point(child.head, target)
                   for child in children[1:]):
                skipped.append((bone.name, [child.name for child in children]))
                continue
            if _same_point(bone.tail, target):
                unchanged += 1
                continue
            bone.tail = target
            moved += 1

        if obj.mode != original_mode:
            bpy.ops.object.mode_set(mode=original_mode)

        for name, child_names in skipped:
            message = (f"{name} 的子骨头部不重合"
                       f"（{', '.join(child_names)}），已跳过")
            self.report({'WARNING'}, message)
            print(f"[尾部对齐] {message}")

        summary = f"已对齐 {moved} 个骨骼尾部"
        if unchanged:
            summary += f"，{unchanged} 个本就对齐"
        if skipped:
            summary += f"，跳过 {len(skipped)} 个多子骨分歧的骨骼"
        self.report({'INFO'}, summary)
        return {'FINISHED'}


def register():
    bpy.utils.register_class(OBJECT_OT_align_bone_tails_to_children)


def unregister():
    bpy.utils.unregister_class(OBJECT_OT_align_bone_tails_to_children)
