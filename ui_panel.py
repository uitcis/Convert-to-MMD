import bpy
import os

from . import bone_utils
from .operators.load_preset_operator import OBJECT_OT_load_preset


class OBJECT_PT_skeleton_hierarchy(bpy.types.Panel):
    bl_label = "Convert to MMD"
    bl_idname = "OBJECT_PT_convert_to_mmd"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Convert to MMD"

    def draw(self, context):
        layout = self.layout
        scene = context.scene


        # 解析骨架：活动对象是网格时沿 ARMATURE 修改器回溯。
        # 绘制是只读操作，不能改变用户的活动对象，因此 ensure_active=False
        obj = bone_utils.resolve_armature(context, ensure_active=False)
        if not obj:
            layout.menu("TOPBAR_MT_file_import", text="Import", icon='IMPORT')
            return

        # 低置信度字段集合：用于把对应行标红提示
        low_conf_fields = set(
            name for name in scene.auto_map_low_conf_fields.split(",") if name
        )

        # 骨字段行统一渲染：名称列固定 10%，右侧按 N 列均分，列间以 "|"
        # 分隔；每列内部再按 10% 切出「取骨」按钮，其余留给骨骼搜索框。
        # 单骨 / 左右成对 / 手指三节共用这一套比例计算——此前三处各写一遍
        # 嵌套 split，比例各改各的，名称列宽度反复不一致。
        def _field_cells(container, count, divider_ratio=0.02,
                         divider_text="|"):
            """把容器切成 count 列，列间插入分隔符，逐列产出子容器。"""
            remaining = 1.0
            width = (1 - (count - 1) * divider_ratio) / count
            for index in range(count):
                if index:
                    container = container.split(
                        factor=divider_ratio / remaining, align=True)
                    container.label(text=divider_text)
                    remaining -= divider_ratio
                cell = container.split(
                    factor=(1 if index == count - 1 else width / remaining),
                    align=True)
                if index < count - 1:
                    remaining -= width
                yield cell
                container = cell

        def _bone_field(layout, label_text, props):
            """一行骨字段：名称标签 + N 组（取骨按钮 + 骨骼搜索框）。"""
            row = layout.row(align=True)
            if any(prop in low_conf_fields for prop in props):
                row.alert = True
            split_name = row.split(factor=0.1, align=True)
            split_name.label(text=label_text)
            split_action = split_name.split(factor=1, align=True)
            for cell, prop_name in zip(_field_cells(split_action, len(props)),
                                       props):
                sub = cell.column(align=True).row(align=True).split(
                    factor=0.1, align=True)
                sub.operator(
                    "object.fill_from_selection_specific",
                    text="",
                    icon='ZOOM_SELECTED'
                ).bone_property = prop_name
                sub.prop_search(scene, prop_name, obj.data, "bones", text="")

        def add_bone_row_with_button(layout, label_text, prop_name):
            _bone_field(layout, label_text, (prop_name,))

        def add_symmetric_bones_with_buttons(layout, label_text, left_prop,
                                             right_prop):
            _bone_field(layout, label_text, (left_prop, right_prop))

        def add_finger_bones_with_buttons(layout, label_text, first_prop,
                                          second_prop, third_prop):
            _bone_field(layout, label_text, (first_prop, second_prop,
                                             third_prop))

        # 添加选项卡按钮 - 移动到条件判断外部，使其始终可见
        row = layout.row()
        row.prop(scene, "my_enum", expand=True)
        if scene.my_enum == 'option1':

            # 预设与自动识别：置于面板最上方，先定映射再走流程
            row = layout.row(align=True)
            row.prop(scene, "preset_enum", text="")
            row.operator("object.import_preset", text="导入预设")
            row.operator("object.export_preset", text="导出预设")
            row.operator("object.clear_bone_selection", text="", icon='X')

            row = layout.row(align=True)
            row.operator("object.auto_detect_bone_mapping",
                         text="自动识别骨骼映射", icon='AUTO')

            # 一键全流程：只按顺序调用下面各单步按钮，自身不改任何数据；
            # 下面原有的各步按钮保持原样，需要单独执行时照旧点它们。
            row = layout.row()
            row.scale_y = 1.2
            row.operator("object.convert_to_mmd_one_click",
                         text="一键全流程", icon='PLAY')
            opts = layout.row(align=True)
            opts.prop(scene, "one_click_auto_map", text="先自动识别骨骼映射")
            opts.prop(scene, "one_click_mmd_tools", text="含 mmdtools 转换")

            layout.separator()

            # 转换流程按钮区块：置于主界面最上方，便于快速访问
            row = layout.row()
            row.operator("object.convert_to_apose", text="转换为A-Pose")
            row.operator("object.correct_bones", text="归正骨架位置")

            row = layout.row()
            row.operator("object.rename_to_mmd", text="1.重命名为MMD")
            row.operator("object.complete_missing_bones", text="2.重建标准骨骼")

            row = layout.row()
            row.operator("object.add_mmd_ik", text="3.添加MMD IK")
            row.operator("object.create_bone_group", text="4.创建骨骼集合")

            layout.prop(scene, "preserve_original_materials",
                        text="保留原材质（仅转换模型结构）")
            layout.operator("object.use_mmd_tools_convert", text="5.使用mmdtools转换格式")

            layout.separator()

            # 自动映射依据报告入口
            row = layout.row(align=True)
            row.operator("object.view_auto_mapping_report",
                         text="查看依据", icon='TEXT')

            # 自动映射摘要与低置信度提示（低置信度字段已照填，对应行标红）
            if scene.auto_map_summary:
                box = layout.box()
                box.label(text=scene.auto_map_summary, icon='INFO')
                if len(scene.auto_map_low_conf_items):
                    col = box.column(align=True)
                    col.label(text="以下字段置信度不足，已填入，请核对：",
                              icon='ERROR')
                    col.template_list(
                        "OBJECT_UL_auto_map_low_conf", "",
                        scene, "auto_map_low_conf_items",
                        scene, "auto_map_low_conf_index",
                        rows=6,
                    )
                    col.operator("object.locate_low_conf_bone",
                                 text="定位到该骨", icon='ZOOM_SELECTED')


            main_col = layout.column(align=True)
            # 全ての親到下半身骨骼部分
            full_body_box = main_col.box()
            col = full_body_box.column()
            add_bone_row_with_button(col, "操作中心", "control_center_bone")
            add_bone_row_with_button(col, "全ての親", "all_parents_bone")
            add_bone_row_with_button(col, "センター", "center_bone")
            add_bone_row_with_button(col, "グルーブ", "groove_bone")
            add_bone_row_with_button(col, "腰", "hip_bone")
            add_bone_row_with_button(col, "下半身", "lower_body_bone")
            add_bone_row_with_button(col, "上半身*", "upper_body_bone")
            add_bone_row_with_button(col, "首*", "neck_bone")
            add_bone_row_with_button(col, "頭*", "head_bone")

            # 上半身部分
            upper_body_box = main_col.box()
            col = upper_body_box.column()
            # 左右指示行：与下方成对行共用同一套列宽（名称列 + 两列）
            header_row = col.row(align=True)
            header_split = header_row.split(factor=0.1, align=True)
            header_split.label(text="")
            header_action = header_split.split(factor=1, align=True)
            for cell, text in zip(_field_cells(header_action, 2,
                                               divider_text=""),
                                  ("左侧", "右侧")):
                sub = cell.split(factor=0.1, align=True)
                sub.label(text="")
                sub.label(text=text)

            # 上半身2~5由系统根据上半身和首骨骼自动检测
            add_symmetric_bones_with_buttons(col, "目", "left_eye_bone", "right_eye_bone")
            add_symmetric_bones_with_buttons(col, "肩*", "left_shoulder_bone", "right_shoulder_bone")
            add_symmetric_bones_with_buttons(col, "腕*", "left_upper_arm_bone", "right_upper_arm_bone")
            add_symmetric_bones_with_buttons(col, "ひじ*", "left_lower_arm_bone", "right_lower_arm_bone")
            add_symmetric_bones_with_buttons(col, "手首*", "left_hand_bone", "right_hand_bone")

            # 下半身部分
            lower_body_box = main_col.box()
            col = lower_body_box.column()
            add_symmetric_bones_with_buttons(col, "足*", "left_thigh_bone", "right_thigh_bone")
            add_symmetric_bones_with_buttons(col, "ひざ*", "left_calf_bone", "right_calf_bone")
            add_symmetric_bones_with_buttons(col, "足首*", "left_foot_bone", "right_foot_bone")
            add_symmetric_bones_with_buttons(col, "足先EX", "left_toe_bone", "right_toe_bone")

            fingers_box = main_col.box()
            col = fingers_box.column()
            add_finger_bones_with_buttons(col, "左親指", "left_thumb_0", "left_thumb_1", "left_thumb_2")
            add_finger_bones_with_buttons(col, "左人指", "left_index_1", "left_index_2", "left_index_3")
            add_finger_bones_with_buttons(col, "左中指", "left_middle_1", "left_middle_2", "left_middle_3")
            add_finger_bones_with_buttons(col, "左薬指", "left_ring_1", "left_ring_2", "left_ring_3")
            add_finger_bones_with_buttons(col, "左小指", "left_pinky_1", "left_pinky_2", "left_pinky_3")

            add_finger_bones_with_buttons(col, "右親指", "right_thumb_0", "right_thumb_1", "right_thumb_2")
            add_finger_bones_with_buttons(col, "右人指", "right_index_1", "right_index_2", "right_index_3")
            add_finger_bones_with_buttons(col, "右中指", "right_middle_1", "right_middle_2", "right_middle_3")
            add_finger_bones_with_buttons(col, "右薬指", "right_ring_1", "right_ring_2", "right_ring_3")
            add_finger_bones_with_buttons(col, "右小指", "right_pinky_1", "right_pinky_2", "right_pinky_3")

        # 次标准骨骼选项卡
        elif scene.my_enum == 'option2':
            # 上部分：次标准骨骼
            secondary_bones_box = layout.box()
            secondary_bones_box.label(text="次标准骨骼", icon='BONE_DATA')
            
            # 添加合并足部骨骼链按钮
            row = secondary_bones_box.row()
            row.operator("object.merge_leg_bones", text="1.合并足部骨骼链", icon='MOD_VERTEX_WEIGHT')
            # 添加腿部D骨骼按钮
            row = secondary_bones_box.row()
            row.operator("object.add_leg_d_bones", text="2.添加腿部D骨骼", icon='BONE_DATA')
            # 添加合并手臂骨骼链按钮
            row = secondary_bones_box.row()
            row.operator("object.merge_arm_bones", text="1.合并手臂骨骼链", icon='MOD_VERTEX_WEIGHT')
            #添加捩骨骼按钮
            row = secondary_bones_box.row()
            row.operator("object.add_twist_bone", text="2.添加捩骨骼", icon='BONE_DATA')
            #添加肩P骨骼按钮
            row = secondary_bones_box.row()
            row.operator("object.add_shoulder_p_bones", text="3.添加肩P骨骼", icon='BONE_DATA')
            
            chest_physics_box = layout.box()
            chest_physics_box.label(text="胸物理", icon='PHYSICS')

            col = chest_physics_box.column(align=True)
            
            # 胸親父级骨骼选择
            add_bone_row_with_button(col, "胸親父级", "breast_parent_bone")
            
            # 胸上 2 骨骼选择（左右对称）
            add_symmetric_bones_with_buttons(col, "权重骨（胸上 2）", "left_chest_bone", "right_chest_bone")

            chest_physics_box.separator(factor=0.5)

            hint = chest_physics_box.column(align=True)
            hint.scale_y = 0.75
            hint.label(text="选中已有权重骨骼，自动构建胸物理：", icon='INFO')
            hint.label(text="→ 重命名为 左胸上2 / 右胸上2")
            hint.label(text="→ 创建 左/右胸上 / 左/右胸親 / 左/右胸下 父级骨骼链")
            hint.label(text="→ 创建 8 个刚体 + 9 个弹簧约束")

            chest_physics_box.separator(factor=0.5)
            row = chest_physics_box.row()
            row.scale_y = 1.4
            row.operator("object.auto_physics_builder", text="自动构建胸部物理", icon='PLAY')

            # 身体刚体构建
            body_rigid_box = layout.box()
            body_rigid_box.label(text="身体刚体", icon='PHYSICS')

            body_rigid_box.separator(factor=0.3)

            hint = body_rigid_box.column(align=True)
            hint.scale_y = 0.75
            hint.label(text="尝试通过计算网格自动设置身体刚体", icon='INFO')

            body_rigid_box.separator(factor=0.3)

            row = body_rigid_box.row()
            row.scale_y = 1.2
            row.operator("object.build_simple_body_rigid", text="构建简易身体刚体", icon='ADD')

        # 通用工具选项卡
        elif scene.my_enum == 'option3':
            general_tools_box = layout.box()
            general_tools_box.label(text="通用工具", icon='TOOL_SETTINGS')

            row = general_tools_box.row()
            row.operator("object.clear_all_bone_constraints", text="清除所有骨骼约束", icon='CONSTRAINT')
            row.operator("object.clear_all_bone_drivers", text="清除所有骨骼驱动器", icon='DRIVER')
            row = general_tools_box.row()
            row.operator("object.clear_unweighted_bones", text="清理无权重骨骼", icon='X')
            row = general_tools_box.row()
            row.operator("object.auto_connect_parent_bones", text="自动连接父级骨骼", icon='BONE_DATA')
            row.operator("object.unlock_all_bones", text="解锁所有骨骼", icon='UNLOCKED')
            row = general_tools_box.row()
            row.operator("object.align_bone_tails_to_children", text="尾部对齐子级头部", icon='SNAP_ON')
            row = general_tools_box.row()
            row.operator("object.align_forearm_from_selection", text="对齐骨骼", icon='ARROW_LEFTRIGHT')
            row.operator("object.calculate_bone_rolls", text="设置骨骼扭转", icon='FILE_REFRESH')
            row = general_tools_box.row()
            row.operator("object.convert_bones_rotation_to_quaternion", text="转换为四元数旋转", icon='ORIENTATION_GLOBAL')
            row = general_tools_box.row(align=True)
            row.operator("object.merge_selected_bones_weights", text="合并所选骨骼权重", icon='MOD_VERTEX_WEIGHT')
            row.operator("object.merge_selected_bones_and_weights", text="合并骨骼及权重", icon='MOD_VERTEX_WEIGHT')


            row = general_tools_box.row()
            row.operator("object.export_selected_bones_info", text="导出所选骨骼信息", icon='EXPORT')
            row.operator("object.export_selected_bones_constraints", text="导出所选骨骼约束关系", icon='EXPORT')

            # 备份管理工具
            general_tools_box.separator(factor=0.3)
            backup_row = general_tools_box.row()
            backup_row.operator("object.cleanup_backups", text="清理骨架备份", icon='TRASH')
            backup_row.label(text="释放内存和文件空间")