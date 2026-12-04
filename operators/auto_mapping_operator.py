"""自动骨骼映射操作符：把求解结果写回现有预设字段。"""

import datetime
import json
import os
import tempfile

import bpy

from .. import bone_utils
from .. import ui_low_conf
from ..tools.armature_merge import (
    discard_backups, format_report_lines, merge_all_then_decide,
    merge_for_mapping,
)
from ..tools.auto_bone_mapping import (
    FIELD_ORDER, field_label, invalidate_preset_cache, solve_mapping,
)


def _report_path(armature_name=""):
    """本次运行的独立报告路径。

    文件名带时间戳与骨架名，避免同时开两个 Blender 时互相覆盖上一次报告。
    """
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = (armature_name or "").strip() or "armature"
    safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_"
                   for ch in name)[:40]
    return os.path.join(
        tempfile.gettempdir(),
        f"convert_to_mmd_mapping_report_{stamp}_{safe}.txt")


def _build_report(filled, low_conf, stats, armature_name):
    """生成可读的映射依据文本报告。"""
    lines = [
        "Convert to MMD - 自动骨骼映射依据",
        f"生成时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"骨架对象：{armature_name}",
        f"骨骼数量：{stats.get('bone_count', 0)} 根",
        f"填写结果：{stats.get('filled', 0)}/{len(FIELD_ORDER)} 字段，"
        f"平均置信度 {stats.get('average', 0.0):.2f}",
        f"搜索节点：{stats.get('search_nodes', 0)}"
        + ("（超出时间预算，返回当前最优）" if stats.get("search_timeout") else ""),
    ]
    lines += format_report_lines(stats.get("merge"))
    lines += [
        "",
        "=" * 64,
        "已填写字段（按置信度降序）",
        "=" * 64,
    ]
    for field, candidate in sorted(filled.items(),
                                   key=lambda kv: kv[1]["score"], reverse=True):
        parts = candidate.get("parts", {})
        geometry = sum(parts.get(key, 0.0)
                       for key in ("side", "height", "direction"))
        derived = "（拓扑推导）" if candidate.get("derived") else ""
        guess = "（置信度不足，建议核对）" if candidate.get("low_confidence") else ""
        lines.append(
            f"{field_label(field)}  {candidate['bone']}  "
            f"{candidate['score']:.2f}{derived}{guess}"
        )
        lines.append(
            f"    名称 {parts.get('name', 0.0):.2f}  "
            f"拓扑 {parts.get('topology', 0.0):.2f}  "
            f"几何 {geometry:.2f}  "
            f"权重 {parts.get('weight', 0.0):.2f}"
        )
        if candidate.get("reason"):
            lines.append(f"    依据：{candidate['reason']}")

    lines += [
        "",
        "=" * 64,
        f"需人工核对（{len(low_conf)} 项）",
        "=" * 64,
    ]
    if low_conf:
        for field, score, reason in low_conf:
            lines.append(f"{field_label(field)}  置信度 {score:.2f}（{reason}）")
    else:
        lines.append("无")

    lines += [
        "",
        "说明：名称为原始贡献分（合计 1.20），置信度为归一到 0~1 后的值。",
        "      低于 0.55 的字段仍会填入，但在面板标红提示，需人工核对。",
    ]
    return "\n".join(lines)


class OBJECT_OT_auto_detect_bone_mapping(bpy.types.Operator):
    """自动识别骨骼映射"""
    bl_idname = "object.auto_detect_bone_mapping"
    bl_label = "自动识别骨骼映射"
    bl_description = (
        "根据名称、拓扑、几何、权重四类证据打分并做全局约束求解，"
        "把结果写入下方预设字段；置信度不足的字段照常填入但在面板高亮警告"
    )
    bl_options = {'REGISTER', 'UNDO'}

    keep_backups: bpy.props.BoolProperty(
        name="保留合并备份",
        description=("合并定稿后先不删中间备份，把备份名单记在场景里，"
                     "由调用方（一键全流程）在整条流程成功后再清理"),
        default=False,
    )

    def execute(self, context):
        armature = bone_utils.resolve_armature(context)
        if not armature:
            self.report({'WARNING'}, "未选择骨架对象")
            return {'CANCELLED'}

        scene = context.scene

        # 先清空所有字段，避免上一次的旧结果混入
        for field in FIELD_ORDER:
            if hasattr(scene, field):
                setattr(scene, field, "")
        scene.auto_map_low_conf_items.clear()
        scene.auto_map_low_conf_index = -1

        # 预设可能在上次运行后被导入/修改，名称库必须重建
        invalidate_preset_cache()

        # 先把所有骨架并成一套，在合并结果上识别，再按识别结果裁掉「没有
        # 符合条件的骨骼」的骨架：并 -> 识别 -> 依识别结果定合并名单。
        try:
            outcome = merge_all_then_decide(armature, solve_mapping)
        except Exception as exc:  # 合并中途失败时骨架可能只并了一半，不能继续
            self.report({'WARNING'}, f"自动合并多骨架失败，已中止：{exc}")
            return {'CANCELLED'}
        armature = outcome["armature"] or armature
        merge_report = outcome["report"]
        filled = outcome["filled"]
        low_conf = outcome["low_conf"]
        stats = outcome["stats"]
        if merge_report:
            if merge_report.get("dropped"):
                self.report({'INFO'}, "未参与识别、已退回独立的骨架："
                            + "、".join(merge_report["dropped"]))
            if merge_report.get("duplicate_names"):
                self.report({'WARNING'}, "合并后仍有重名骨骼："
                            + "、".join(merge_report["duplicate_names"][:5]))
            if not merge_report.get("mesh_binding_ok"):
                self.report({'WARNING'}, "合并后有网格未正确绑定到主骨架，请检查")
            if self.keep_backups:
                # 一键全流程里先留着：后面任何一步失败，场景都还能退回
                # 合并前的次骨架，而不是停在「已合并、无备份」的半转换态。
                pending = {
                    "backup_objects": list(
                        merge_report.get("backup_objects") or []),
                    "backup_collection": merge_report.get("backup_collection"),
                }
                scene.one_click_pending_backups = json.dumps(
                    pending, ensure_ascii=False)
                if pending["backup_objects"]:
                    self.report({'INFO'},
                                f"已保留合并备份 {len(pending['backup_objects'])} 个"
                                "（一键全流程成功后再清理）")
            else:
                # 合并已定稿：中间用于退回次骨架的备份不再保留
                removed = discard_backups(merge_report)
                if removed:
                    self.report({'INFO'}, f"已清理合并备份 {removed} 个")
        stats["merge"] = merge_report

        for field, candidate in filled.items():
            setattr(scene, field, candidate["bone"])

        summary = (
            f"已填写 {stats['filled']}/{len(FIELD_ORDER)} 字段，"
            f"平均置信度 {stats['average']:.2f}，可识别骨骼 {stats['bone_count']} 根"
        )
        if merge_report:
            summary = (
                f"已合并 {len(merge_report['secondaries'])} 套次骨架"
                f"（新增 {merge_report['added_bones']} 骨），" + summary)
        if stats["low_conf"]:
            summary += f"，{stats['low_conf']} 个字段置信度不足（已标红）"

        low_conf_lines = [f"{field_label(field)} {score:.2f}（{reason}）"
                          for field, score, reason in low_conf]
        scene.auto_map_summary = summary
        # 记下映射依据的是哪套骨架：字段是场景级共享的，切到另一套
        # 骨架再执行 A-Pose 等步骤时，能据此给出「用错骨架」的提示
        scene.auto_map_armature = armature.name
        scene.auto_map_low_confidence = "\n".join(low_conf_lines)
        scene.auto_map_low_conf_fields = ",".join(
            field for field, _score, _reason in low_conf)
        ui_low_conf.refresh_low_conf_items(scene, [
            (field_label(field),
             (filled.get(field) or {}).get("bone", ""),
             score, reason)
            for field, score, reason in low_conf
        ])

        # 写临时报告，路径保存到场景属性
        path = _report_path(armature.name)
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(_build_report(filled, low_conf, stats, armature.name))
            scene.auto_map_report_path = path
        except OSError as exc:
            # 报告写不出来时「查看依据」会失效，必须在通知栏说一声
            self.report({'WARNING'}, f"映射依据报告写入失败，无法查看依据：{exc}")

        self.report({'INFO'}, summary)
        return {'FINISHED'}


class OBJECT_OT_view_auto_mapping_report(bpy.types.Operator):
    """打开自动骨骼映射依据报告"""
    bl_idname = "object.view_auto_mapping_report"
    bl_label = "查看映射依据"
    bl_description = "用系统默认文本编辑器打开最近一次的映射依据报告"
    bl_options = {'REGISTER'}

    def execute(self, context):
        path = getattr(context.scene, "auto_map_report_path", "")
        if not path or not os.path.isfile(path):
            self.report({'WARNING'}, "尚无映射依据，请先点击「自动识别骨骼映射」")
            return {'CANCELLED'}
        try:
            os.startfile(path)  # Windows 系统默认程序
        except AttributeError:  # 非 Windows 平台
            import subprocess
            try:
                subprocess.Popen(["xdg-open", path])
            except OSError as exc:
                self.report({'WARNING'}, f"无法打开报告: {exc}")
                return {'CANCELLED'}
        except OSError as exc:
            self.report({'WARNING'}, f"无法打开报告: {exc}")
            return {'CANCELLED'}
        return {'FINISHED'}
