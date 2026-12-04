"""一键全流程：按面板顺序依次调用现有各步操作符。

不改动任何单步按钮的行为，只做编排：
    自动识别骨骼映射（可选） → 转换为A-Pose → 归正骨架位置
    → 1.重命名为MMD → 2.重建标准骨骼 → 3.添加MMD IK → 4.创建骨骼集合
    → 5.使用mmdtools转换格式（可选）

任一步未完成（返回 CANCELLED 或抛异常）即停止，后续步骤不执行，
并在通知栏说明停在哪一步、前面哪些步骤已经做完。
"""

import json

import bpy

from .. import bone_utils
from ..tools.armature_merge import discard_backups

# (面板上的步骤名, 操作符 idname)
STEP_AUTO_MAP = ("自动识别骨骼映射", "object.auto_detect_bone_mapping")
STEP_APOSE = ("转换为A-Pose", "object.convert_to_apose")
STEP_CORRECT = ("归正骨架位置", "object.correct_bones")
STEP_RENAME = ("1.重命名为MMD", "object.rename_to_mmd")
STEP_COMPLETE = ("2.重建标准骨骼", "object.complete_missing_bones")
STEP_IK = ("3.添加MMD IK", "object.add_mmd_ik")
STEP_COLLECTION = ("4.创建骨骼集合", "object.create_bone_group")
STEP_MMD_TOOLS = ("5.使用mmdtools转换格式", "object.use_mmd_tools_convert")

CORE_STEPS = (STEP_APOSE, STEP_CORRECT, STEP_RENAME, STEP_COMPLETE,
              STEP_IK, STEP_COLLECTION)


class OBJECT_OT_convert_to_mmd_one_click(bpy.types.Operator):
    """按顺序执行整套转换流程"""

    bl_idname = "object.convert_to_mmd_one_click"
    bl_label = "一键全流程"
    bl_description = (
        "依次执行：自动识别骨骼映射（可选）→ 转换为A-Pose → 归正骨架位置 → "
        "1.重命名为MMD → 2.重建标准骨骼 → 3.添加MMD IK → 4.创建骨骼集合 → "
        "5.使用mmdtools转换格式（可选）。任一步未完成即停止并说明停在哪一步"
    )
    bl_options = {'REGISTER', 'UNDO'}

    def _to_object_mode(self, context, obj):
        """把骨架切回物体模式，避免上一步残留的模式让下一步 poll 失败。"""
        if context.mode == 'OBJECT':
            return True
        try:
            with context.temp_override(object=obj, active_object=obj,
                                       selected_objects=[obj],
                                       selected_editable_objects=[obj]):
                bpy.ops.object.mode_set(mode='OBJECT')
            return True
        except RuntimeError as exc:
            print(f"[一键全流程] 切换到物体模式失败: {exc}")
            return False

    def _run_step(self, context, label, idname, props=None):
        """执行一步。返回 (是否成功, 失败原因)。"""
        armature = bone_utils.resolve_armature(context)
        if armature is None:
            return False, "找不到骨架对象（请先选中骨架或绑定到骨架的网格）"
        if not self._to_object_mode(context, armature):
            return False, "无法把骨架切回物体模式"

        print(f"[一键全流程] 开始：{label}（{idname}）")
        try:
            operator = getattr(bpy.ops.object, idname.split(".", 1)[1])
            result = operator(**props) if props else operator()
        except Exception as exc:  # 操作符 poll 失败或内部抛错
            print(f"[一键全流程] 失败：{label} -> {exc}")
            return False, str(exc)

        if 'FINISHED' not in result:
            print(f"[一键全流程] 未完成：{label} 返回 {set(result)}")
            return False, "该步骤报告未完成（详见通知栏与控制台）"

        print(f"[一键全流程] 完成：{label}")
        return True, ""

    def _discard_pending_backups(self, context):
        """整条流程成功后才清理合并备份。返回清理掉的备份数量。"""
        scene = context.scene
        raw = getattr(scene, "one_click_pending_backups", "") or ""
        scene.one_click_pending_backups = ""
        if not raw:
            return 0
        try:
            report = json.loads(raw)
        except (ValueError, TypeError):
            return 0
        try:
            return discard_backups(report)
        except Exception as exc:  # 清理失败不影响已经完成的转换
            print(f"[一键全流程] 清理合并备份失败: {exc}")
            return 0

    def _pending_backup_hint(self, context):
        """失败时告诉用户备份还在不在。"""
        raw = getattr(context.scene, "one_click_pending_backups", "") or ""
        if not raw:
            return ""
        try:
            report = json.loads(raw)
        except (ValueError, TypeError):
            return ""
        names = report.get("backup_objects") or []
        if not names:
            return ""
        return (f"合并备份仍保留 {len(names)} 个（{names[0]} 等），"
                "可用于退回合并前的次骨架")

    def execute(self, context):
        scene = context.scene

        steps = []
        if getattr(scene, "one_click_auto_map", True):
            steps.append(STEP_AUTO_MAP)
        steps.extend(CORE_STEPS)
        if getattr(scene, "one_click_mmd_tools", False):
            steps.append(STEP_MMD_TOOLS)

        done = []
        for index, (label, idname) in enumerate(steps, start=1):
            # 自动识别这步先别删合并备份：后面任何一步失败，场景都还能退回
            props = {"keep_backups": True} if idname == STEP_AUTO_MAP[1] else None
            ok, reason = self._run_step(context, label, idname, props)
            if not ok:
                remaining = [name for name, _id in steps[index:]]
                tail = ("；后续未执行：" + " → ".join(remaining)) if remaining else ""
                backup_hint = self._pending_backup_hint(context)
                if backup_hint:
                    tail += "；" + backup_hint
                message = (f"一键全流程在第 {index} 步「{label}」停止：{reason}。"
                           f"已完成：{' → '.join(done) or '无'}{tail}。"
                           "可按 Ctrl+Z 撤销整轮")
                self.report({'WARNING'}, message)
                return {'CANCELLED'}
            done.append(label)

        removed = self._discard_pending_backups(context)
        tail = f"（已清理合并备份 {removed} 个）" if removed else ""
        self.report({'INFO'}, "一键全流程完成：" + " → ".join(done) + tail)
        return {'FINISHED'}


def register():
    bpy.utils.register_class(OBJECT_OT_convert_to_mmd_one_click)


def unregister():
    bpy.utils.unregister_class(OBJECT_OT_convert_to_mmd_one_click)


if __name__ == "__main__":
    register()
