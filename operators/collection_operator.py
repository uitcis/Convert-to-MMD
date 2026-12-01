import re
import unicodedata

import bpy
from bpy.props import BoolProperty
from functools import lru_cache

from .. import bone_utils

# Blender 重名时追加的副本后缀：上半身.001
_DUP_SUFFIX = re.compile(r"\.\d{3}$")


def normalize_bone_name(name):
    """骨名归一化后再和预设比对。

    MMD 预设里写的是全角（左足ＩＫ、左親指０），别的工具导出来的常是
    半角（左足IK、左親指0）；「补全骨骼」重复执行还会造出「上半身.001」。
    这些写法差异不该让骨留在原集合里分不出去。
    """
    text = unicodedata.normalize("NFKC", name or "")
    text = _DUP_SUFFIX.sub("", text)
    return text.strip().lower().replace(" ", "").replace("_", "")

@lru_cache(maxsize=None)
def load_bone_presets():
    from ..bone_map_and_group import mmd_bone_group
    all_bones = set()
    try:
        valid_groups = []
        for group in mmd_bone_group:
            if not isinstance(group, dict):
                continue
            if 'name' not in group or 'bones' not in group:
                continue
            if not isinstance(group['bones'], list):
                continue
            valid_groups.append(group)

        if not valid_groups:
            raise ValueError("bone_map_and_group.py中未找到有效的骨骼分组配置")

        preset_dict = {}
        group_visibility = {}
        for p in valid_groups:
            if p['name'] not in preset_dict:
                cleaned_bones = list({b.strip() for b in p['bones'] if b.strip()})
                preset_dict[p['name']] = cleaned_bones
                group_visibility[p['name']] = p.get('visible', True)
        all_bones.update(*(p['bones'] for p in valid_groups))
        return preset_dict, all_bones, group_visibility
    except Exception as e:
        print(f"加载骨骼分组配置失败: {str(e)}")
    return {}, set(), {}

BONE_GROUP_PRESETS, PRESET_BONES, GROUP_VISIBILITY = load_bone_presets()

# 无归属骨骼的兜底集合：沿用预设里已有的「その他」，不再另建一个英文 other，
# 否则集合列表里会同时出现语义重复的两个“其他”。
CATCH_ALL_GROUP = "その他"

class OBJECT_OT_create_bone_group(bpy.types.Operator):
    bl_idname = "object.create_bone_group"
    bl_label = "创建骨骼集合"
    bl_description = "根据Blender版本自动创建骨骼组或骨骼集合"

    use_presets: BoolProperty(
        name="使用预设分组",
        description="使用预定义的骨骼分组配置",
        default=True
    )

    def execute(self, context):
        obj = bone_utils.resolve_armature(context)
        if not obj:
            self.report({'WARNING'}, "未选择骨架对象")
            return {'CANCELLED'}

        if self.use_presets and not BONE_GROUP_PRESETS:
            self.report({'WARNING'}, "未找到有效的骨骼分组配置，请检查bone_map_and_group.py文件")
            return {'CANCELLED'}

        # 骨骼集合在编辑模式下读不到、也分不了：Collection.bones 会返回空并刷
        # "not available in armature edit mode" 警告；而且编辑模式里刚加/刚改名的骨
        # 还没同步进 armature.bones。所以先切到物体模式，做完就停在那儿，不再切回。
        if context.mode == 'EDIT_ARMATURE':
            if not self._switch_mode(context, obj, 'OBJECT'):
                self.report({'WARNING'}, "编辑模式下无法分配骨骼集合，请先切换到物体模式或姿态模式")
                return {'CANCELLED'}

        # 根据API特性自动适配版本
        if hasattr(obj.data, 'collections'):
            self.create_bone_collections(obj)
        else:
            self.create_bone_groups(obj)

        return {'FINISHED'}

    @staticmethod
    def _switch_mode(context, obj, mode):
        try:
            with context.temp_override(object=obj, active_object=obj,
                                       selected_objects=[obj],
                                       selected_editable_objects=[obj]):
                bpy.ops.object.mode_set(mode=mode)
            return True
        except RuntimeError as e:
            print(f"[骨骼集合] 切换到 {mode} 模式失败: {e}")
            return False

    def _report_changes(self, changes, preset_count=0, catch_all=0):
        """通知栏只留一行汇总；逐骨明细打到控制台，方便排查。"""
        for line in changes:
            print(f"[骨骼集合] {line}")
        if not changes:
            self.report({'INFO'}, "骨骼集合已符合预设，无需调整")
            return
        summary = f"骨骼集合已更新：{preset_count} 根归入 MMD 预设集合"
        if catch_all:
            summary += f"，{catch_all} 根无对应预设放入「{CATCH_ALL_GROUP}」"
        self.report({'INFO'}, summary)

    @staticmethod
    def _bones_by_normalized_name(bone_dict):
        """归一化骨名 -> 实际骨名列表（可能有多根，如 上半身 与 上半身.001）。"""
        by_norm = {}
        for name in bone_dict:
            by_norm.setdefault(normalize_bone_name(name), []).append(name)
        return by_norm

    def _preset_owner_map(self, bone_dict, by_norm=None):
        """骨名 -> 目标预设集合名（同一骨骼只取第一个预设组）。"""
        by_norm = by_norm or self._bones_by_normalized_name(bone_dict)
        owner = {}
        for group_name, bones in BONE_GROUP_PRESETS.items():
            for preset_name in bones:
                for name in by_norm.get(normalize_bone_name(preset_name), ()):
                    owner.setdefault(name, group_name)
        return owner

    def create_bone_collections(self, obj):
        armature = getattr(obj, 'data', None)
        if not armature:
            return

        bone_dict = {b.name: b for b in armature.bones}
        existing = {coll.name: coll for coll in armature.collections}
        changes = []
        by_norm = self._bones_by_normalized_name(bone_dict)
        owner = self._preset_owner_map(bone_dict, by_norm)

        # 骨名几乎不命中预设时，多半还没做 1~3 步（重命名 / 重建 / IK）：
        # 这时点「创建骨骼集合」会把整条骨架倒进兜底集合，看起来就是“分得不对”。
        total = len(bone_dict)
        hit = len(owner)
        if total and hit / total < 0.2:
            self.report({'WARNING'},
                        f"只有 {hit}/{total} 根骨名命中 MMD 预设，"
                        f"请先完成「1.重命名为MMD → 2.重建标准骨骼 → 3.添加MMD IK」"
                        f"再执行本步骤；本次仍按预设归组，其余骨放入「{CATCH_ALL_GROUP}」")

        # 补建缺失的预设集合；已有集合（含用户自建）保持原样
        for group_name, bones in BONE_GROUP_PRESETS.items():
            if not any(by_norm.get(normalize_bone_name(b)) for b in bones):
                continue
            coll = existing.get(group_name)
            if coll is None:
                coll = armature.collections.new(group_name)
                coll.is_visible = GROUP_VISIBILITY.get(group_name, True)
                existing[group_name] = coll

        # 归组（始终严格校正）：
        # 预设骨骼只保留在目标集合，从其它集合移除（集合本身不删）；
        # 用户自建集合和非预设骨骼不受影响。
        preset_changes = 0
        for bone_name, target_name in owner.items():
            bone = bone_dict[bone_name]
            target = existing.get(target_name)
            if target is None:
                continue
            current = [coll for coll in armature.collections
                       if bone_name in {b.name for b in coll.bones}]
            in_target = target in current
            extras = [coll for coll in current if coll != target]
            if extras:
                for coll in extras:
                    coll.unassign(bone)
                preset_changes += 1
                changes.append(
                    f"{bone_name}: {', '.join(c.name for c in extras)} → {target_name}")
            if not in_target:
                target.assign(bone)
                if not extras:
                    preset_changes += 1
                    changes.append(f"{bone_name}: 无 → {target_name}")

        # 预设骨已经归位；剩下的骨折腾到兜底集合——包括那些只待在旧集合
        # （Layer 1 / Unused bones / No children 这类导入或绑定留下的分组）
        # 里的骨。不搬的话，点完「创建骨骼集合」看起来还有一大半骨没分出去。
        mmd_names = set(BONE_GROUP_PRESETS) | {CATCH_ALL_GROUP}
        members = {}
        for coll in armature.collections:
            for bone in coll.bones:
                members.setdefault(bone.name, []).append(coll)
        leftovers = []
        for name, bone in bone_dict.items():
            if name in owner:
                continue
            colls = members.get(name, [])
            if any(coll.name in mmd_names for coll in colls):
                continue
            leftovers.append((bone, colls))
        if leftovers:
            coll = existing.get(CATCH_ALL_GROUP)
            if coll is None:
                coll = armature.collections.new(CATCH_ALL_GROUP)
                coll.is_visible = GROUP_VISIBILITY.get(CATCH_ALL_GROUP, True)
                existing[CATCH_ALL_GROUP] = coll
            for bone, colls in leftovers:
                for old in colls:
                    old.unassign(bone)
                coll.assign(bone)
                from_names = ", ".join(c.name for c in colls) or "无"
                changes.append(f"{bone.name}: {from_names} → {CATCH_ALL_GROUP}")

        self._report_changes(changes, preset_changes, len(leftovers))

    def create_bone_groups(self, obj):
        bone_dict = {b.name: b for b in obj.data.bones}

        # 批量创建骨骼组
        groups_to_create = [g for g in BONE_GROUP_PRESETS
                            if g not in obj.pose.bone_groups]

        with bpy.context.temp_override(selected_objects=[obj],
                                       active_object=obj):
            for group_name in groups_to_create:
                bpy.ops.pose.group_add()
                obj.pose.bone_groups[-1].name = group_name

        group_dict = {g.name: g for g in obj.pose.bone_groups}
        owner = self._preset_owner_map(bone_dict)
        changes = []
        preset_changes = 0

        for bone_name, target_name in owner.items():
            pose_bone = obj.pose.bones.get(bone_name)
            target = group_dict.get(target_name)
            if pose_bone is None or target is None:
                continue
            if pose_bone.bone_group is None:
                pose_bone.bone_group = target
                preset_changes += 1
                changes.append(f"{bone_name}: 无 → {target_name}")
            elif pose_bone.bone_group != target:
                # 始终按预设严格归组
                preset_changes += 1
                changes.append(f"{bone_name}: {pose_bone.bone_group.name} → {target_name}")
                pose_bone.bone_group = target

        # 计算未分配骨骼
        remaining_bones = [
            name for name, pose_bone in ((b.name, b) for b in obj.pose.bones)
            if pose_bone.bone_group is None
        ]
        print(f'总骨骼数: {len(bone_dict)} 未分配: {len(remaining_bones)}')

        if remaining_bones:
            other_group = (group_dict.get(CATCH_ALL_GROUP)
                           or obj.pose.bone_groups.new(name=CATCH_ALL_GROUP))
            for b in remaining_bones:
                if pose_bone := obj.pose.bones.get(b):
                    pose_bone.bone_group = other_group
                    changes.append(f"{b}: 无 → {CATCH_ALL_GROUP}")

        self._report_changes(changes, preset_changes, len(remaining_bones))
