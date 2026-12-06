from mathutils import Matrix, Vector
import bpy

try:  # 作为插件包导入
    from .tools.single_user import split_shared_data
except (ImportError, ValueError):  # 独立导入（sys.path 含项目根）
    from tools.single_user import split_shared_data

def _tag_ui_redraw(context):
    """请求界面重绘，让 Outliner 丢弃刚被删除的数据块条目。"""
    screen = getattr(context, "screen", None)
    for area in getattr(screen, "areas", []) or []:
        try:
            area.tag_redraw()
        except (RuntimeError, ReferenceError):
            pass


def safe_remove_object(obj, context=None):
    """删除对象，但先把它的活动/选中身份摘干净。

    直接 bpy.data.objects.remove() 时，若对象仍是被选中的活动对象，
    Outliner（尤其切到 Data Blocks 视图后）会继续缓存这个已释放的 ID，
    下一帧绘制限制按钮（outliner_draw_restrictbuts）读到悬空指针会崩溃。
    所以先取消选中、清掉 active、从集合摘除，再删对象并请求重绘。

    Returns:
        bool: 是否确实删除了对象
    """
    if obj is None:
        return False
    context = context or bpy.context

    try:
        obj.select_set(False)
    except (RuntimeError, ReferenceError):
        pass

    view_layer = getattr(context, "view_layer", None)
    try:
        if view_layer is not None and view_layer.objects.active == obj:
            view_layer.objects.active = None
    except (RuntimeError, ReferenceError):
        pass

    try:
        for collection in list(obj.users_collection):
            collection.objects.unlink(obj)
    except (RuntimeError, ReferenceError):
        pass

    bpy.data.objects.remove(obj, do_unlink=True)
    _tag_ui_redraw(context)
    return True


def context_mode_to_mode_set(context_mode):
    """将 context.mode 的枚举值转换为 bpy.ops.object.mode_set 接受的模式。

    context.mode 返回 'EDIT_ARMATURE' 等带对象类型后缀的上下文模式，
    而 mode_set 只接受 'OBJECT' / 'EDIT' / 'POSE'，直接传回会触发
    TypeError: enum "EDIT_ARMATURE" not found in ('OBJECT', 'EDIT', 'POSE')。

    Args:
        context_mode: context.mode 的值

    Returns:
        str: 'OBJECT' / 'EDIT' / 'POSE' 之一
    """
    if context_mode in ('OBJECT', 'POSE'):
        return context_mode
    if context_mode.startswith('EDIT'):
        return 'EDIT'
    # WEIGHT_PAINT 等无法用 mode_set 恢复的模式，退回 OBJECT
    return 'OBJECT'

def resolve_armature(context, ensure_active=True):
    """解析当前上下文指向的骨架对象。

    活动对象是骨架时直接返回；活动对象是网格时，沿 ARMATURE 修改器回溯
    其绑定的骨架（与面板显示逻辑一致）。

    ensure_active=True 时会把找到的骨架设为活动对象，以保证后续
    bpy.ops（模式切换、变换、选择等）作用在骨架上；面板绘制等只读场景
    应传 False，避免仅打开面板就改变用户的活动对象。

    Returns:
        bpy.types.Object | None: 骨架对象；无法解析时返回 None
    """
    obj = context.active_object
    if obj and obj.type == 'ARMATURE':
        return obj

    armature = None
    if obj and obj.type == 'MESH':
        for mod in obj.modifiers:
            if mod.type == 'ARMATURE' and mod.object:
                try:
                    if mod.object.type == 'ARMATURE' and mod.object.name in bpy.data.objects:
                        armature = mod.object
                        break
                except (ReferenceError, RuntimeError):
                    continue

    if armature and ensure_active and context.active_object is not armature:
        try:
            armature.select_set(True)
            context.view_layer.objects.active = armature
        except (ReferenceError, RuntimeError):
            return None

    return armature


def check_duplicate_bone_fields(fields):
    """检查骨骼字段是否重复指向同一根骨骼。

    Args:
        fields: 可迭代的 (显示名, 骨骼名) 对；骨骼名为空时忽略

    Returns:
        str | None: 冲突提示文本；没有重复时返回 None
    """
    seen = {}
    for label, name in fields:
        if not name:
            continue
        if name in seen:
            return f"{seen[name]}与{label}指向同一根骨骼 '{name}'，请先修正选择"
        seen[name] = label
    return None


def create_or_update_bone(edit_bones, name, head_position, tail_position, use_connect=False, parent_name=None, use_deform=True):
    bone = edit_bones.get(name)
    if bone:
        bone.head = head_position
        bone.tail = tail_position
        bone.use_connect = use_connect
        bone.parent = edit_bones.get(parent_name) if parent_name else None
        bone.use_deform = use_deform
    else:
        bone = edit_bones.new(name)
        bone.head = head_position
        bone.tail = tail_position
        bone.use_connect = use_connect
        bone.parent = edit_bones.get(parent_name) if parent_name else None
        bone.use_deform = use_deform
    return bone



def _bone_hierarchy_depth(bone):
    """骨骼在骨架层级中的深度（根骨骼为 0）。"""
    depth = 0
    while bone.parent:
        depth += 1
        bone = bone.parent
    return depth


def _is_identity_matrix(matrix, tolerance=1e-6):
    """判断矩阵是否为单位矩阵（用于跳过没有姿势变化的骨骼）。"""
    for i in range(4):
        for j in range(4):
            expected = 1.0 if i == j else 0.0
            if abs(matrix[i][j] - expected) > tolerance:
                return False
    return True


def _backup_and_remove_shape_keys(mesh_obj):
    """备份网格的全部形态键（含基础键）后删除，返回可直接恢复的备份列表。

    transform_apply 无法作用于带形态键的网格，需要先移除形态键，
    应用变换后再按新的基础网格恢复（形态键增量按应用后的线性变换换算）。
    """
    keys_data = mesh_obj.data.shape_keys
    if not keys_data or not keys_data.key_blocks:
        return []

    basis = keys_data.key_blocks[0]
    backup = []
    for key_block in keys_data.key_blocks:
        deltas = {}
        if key_block != basis:
            for i, v in enumerate(key_block.data):
                delta = v.co - basis.data[i].co
                if delta.length > 1e-9:
                    deltas[i] = delta.copy()
        backup.append({
            'name': key_block.name,
            'deltas': deltas,
            'relative_key': key_block.relative_key.name if key_block.relative_key else None,
            'slider_min': key_block.slider_min,
            'slider_max': key_block.slider_max,
            'mute': key_block.mute,
            'value': key_block.value,
        })

    for key_block in list(keys_data.key_blocks)[::-1]:
        mesh_obj.shape_key_remove(key_block)
    return backup


def _restore_shape_keys(mesh_obj, backup, delta_matrix):
    """按备份恢复形态键，增量坐标按 delta_matrix 做同样的线性变换。"""
    if not backup:
        return
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.context.view_layer.objects.active = mesh_obj
    mesh_obj.select_set(True)

    bpy.ops.object.shape_key_add(from_mix=False)
    basis = mesh_obj.data.shape_keys.key_blocks[0]
    basis.name = backup[0]['name']
    # 新建 Basis 的 value 在 4.5 默认为 0（5.x 为 1），需按备份恢复
    basis.value = backup[0]['value']
    restored = {basis.name: basis}

    for item in backup[1:]:
        key_block = mesh_obj.shape_key_add(name=item['name'], from_mix=False)
        for index, delta in item['deltas'].items():
            key_block.data[index].co = basis.data[index].co + (delta_matrix @ delta)
        key_block.slider_min = item['slider_min']
        key_block.slider_max = item['slider_max']
        key_block.mute = item['mute']
        key_block.value = item['value']
        relative_name = item['relative_key']
        if relative_name and relative_name in restored:
            key_block.relative_key = restored[relative_name]
        restored[item['name']] = key_block


def get_bound_meshes(armature):
    """返回所有绑定到该骨架的网格：Armature 修改器指向它，或父级是它（取并集）。"""
    meshes = []
    for obj in bpy.data.objects:
        if obj.type != 'MESH':
            continue
        has_armature_modifier = any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        if obj.parent == armature or has_armature_modifier:
            meshes.append(obj)
    return meshes


def _aabb(points):
    """点列的轴对齐包围盒 (min, max)，无点返回 None。"""
    iterator = iter(points)
    try:
        first = next(iterator)
    except StopIteration:
        return None
    lo = first.copy()
    hi = first.copy()
    for point in iterator:
        for axis in range(3):
            if point[axis] < lo[axis]:
                lo[axis] = point[axis]
            elif point[axis] > hi[axis]:
                hi[axis] = point[axis]
    return lo, hi


def _mesh_bounds(objects):
    points = []
    for obj in objects:
        matrix = obj.matrix_world
        points.extend(matrix @ Vector(corner) for corner in obj.bound_box)
    return _aabb(points)


def _armature_bounds(armature):
    points = []
    matrix = armature.matrix_world
    for bone in armature.data.bones:
        points.append(matrix @ bone.head_local)
        points.append(matrix @ bone.tail_local)
    return _aabb(points)


def _axis_ratio(a_lo, a_hi, m_lo, m_hi, axis):
    """同一轴上骨架尺寸与网格尺寸的吻合度，1 为完全一致。"""
    span = a_hi[axis] - a_lo[axis]
    ref = m_hi[axis] - m_lo[axis]
    if span <= 1e-9 or ref <= 1e-9:
        return 0.0
    return min(span, ref) / max(span, ref)


def pick_main_armature(armatures=None):
    """多骨架工程里挑角色主骨架：骨架范围与全网网格范围最接近的那套。

    只看最长的两轴（身高、展宽），第三轴不参与——部分骨架带体外 IK 目标，
    厚度方向会把包围盒撑大。尺寸几乎并列（差 0.05 内）时取骨数最多的，
    因为控制骨更全。退回顺序：无网格时纯按骨数。
    """
    if armatures is None:
        armatures = [obj for obj in bpy.data.objects if obj.type == 'ARMATURE']
    armatures = [obj for obj in armatures if obj.type == 'ARMATURE']
    if not armatures:
        return None
    if len(armatures) == 1:
        return armatures[0]

    meshes = [obj for obj in bpy.data.objects if obj.type == 'MESH']
    mesh_box = _mesh_bounds(meshes) if meshes else None

    scored = []
    for armature in armatures:
        score = 0.0
        box = _armature_bounds(armature)
        if box and mesh_box:
            ratios = sorted(
                (_axis_ratio(box[0], box[1], mesh_box[0], mesh_box[1], axis)
                 for axis in range(3)),
                reverse=True)
            score = (ratios[0] + ratios[1]) / 2.0
        scored.append((score, len(armature.data.bones), armature.name, armature))

    best = max(item[0] for item in scored)
    close = [item for item in scored if item[0] >= best - 0.05]
    close.sort(key=lambda item: (-item[1], item[2]))
    return close[0][3]


def apply_armature_transforms(context, armature_obj=None, notes=None):
    """自动应用骨架和网格对象的变换。

    notes 可传一个空列表，用来把「已拆分共享网格」等信息回传给调用方报告；
    不改变返回值语义（成功 True / 失败 False）。
    """
    notes = notes if notes is not None else []
    try:
        # 确保在对象模式
        if bpy.context.object and bpy.context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        
        # 获取骨架对象
        armature = armature_obj or resolve_armature(context, ensure_active=False)
        if not armature or armature.type != 'ARMATURE':
            print("未找到骨架对象")
            return False

        # transform_apply 只会改写静置骨骼数据，不会补偿姿势骨骼的位移/旋转，
        # 骨架带非静置姿势时直接应用缩放会让姿势偏移按 1/scale 放大（模型跑偏）。
        # 因此先记录每根骨骼在骨架空间的变形量，应用后按新静置姿态还原。
        # 触发判据用 matrix_basis（真正存储的 loc/rot/scale），不用 pb.matrix 与
        # matrix_local 推导：直接改骨骼数据（如脚本烘焙）后 pb.matrix 缓存可能
        # 停留在旧静置姿态，推导会得出整骨架的假变形，把视觉方位错误还原。
        # 记录前先 update_tag 强制姿势矩阵重算，保证 pb.matrix 与当前静置数据一致。
        armature.update_tag()
        context.view_layer.update()
        linear = armature.matrix_basis.to_3x3().to_4x4()
        posed = any(not _is_identity_matrix(pose_bone.matrix_basis)
                    for pose_bone in armature.pose.bones) if armature.pose else False
        pose_deforms = {}
        if posed:
            for pose_bone in armature.pose.bones:
                deform = pose_bone.matrix @ pose_bone.bone.matrix_local.inverted()
                if not _is_identity_matrix(deform):
                    pose_deforms[pose_bone.name] = deform

        # 选择骨架层级：transform_apply 只会作用在这批对象上
        bpy.ops.object.select_all(action='DESELECT')
        armature.select_set(True)
        bpy.context.view_layer.objects.active = armature
        bpy.ops.object.select_hierarchy(direction='CHILD', extend=True)

        # 共享数据块只要还有一个引用者没被选中，transform_apply 就会报
        # "Cannot apply to a multi user" 并中断整条流程。这里只拆真正挡路的那批，
        # 并且放在形态键备份之前，保证备份落在最终要被烘的数据块上。
        copied, failed = split_shared_data(
            list(bpy.context.selected_objects), bpy.data.objects)
        if copied:
            message = "已将 %d 个共享网格拆为单用户：%s" % (
                len(copied), "、".join(copied[:3]) +
                ("等" if len(copied) > 3 else ""))
            print("[应用变换] " + message)
            notes.append(message)
        if failed:
            reason = "无法拆分共享数据：" + "；".join(
                "%s(%s)" % item for item in failed)
            print("[应用变换] " + reason)
            notes.append(reason)
            bpy.ops.object.select_all(action='DESELECT')
            armature.select_set(True)
            bpy.context.view_layer.objects.active = armature
            return False

        # 带形态键的网格无法直接应用变换：先备份并移除形态键，应用后再恢复
        # 记录应用前后的世界矩阵，用于把形态键增量换算到新的网格数据空间
        if hasattr(context, "view_layer"):
            context.view_layer.update()
        shape_key_backups = []
        for child in armature.children_recursive:
            if child.type != 'MESH' or not child.data.shape_keys:
                continue
            if not child.visible_get():
                continue
            try:
                backup = _backup_and_remove_shape_keys(child)
            except RuntimeError as e:
                print(f"备份形态键失败 {child.name}: {e}")
                continue
            if backup:
                shape_key_backups.append(
                    (child, backup, child.matrix_world.copy()))

        applied = False
        try:
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
            applied = True
        finally:
            if shape_key_backups:
                context.view_layer.update()
                for child, backup, world_before in shape_key_backups:
                    try:
                        if applied:
                            delta_matrix = (child.matrix_world.inverted()
                                            @ world_before).to_3x3()
                        else:
                            delta_matrix = Matrix.Identity(3)
                        _restore_shape_keys(child, backup, delta_matrix)
                    except RuntimeError as e:
                        print(f"恢复形态键失败 {child.name}: {e}")

        # 按层级从根到叶依次还原姿势（父骨骼先更新，子骨骼才能正确解算）
        if pose_deforms:
            linear_inverted = linear.inverted()
            posed_bones = sorted(
                (pb for pb in armature.pose.bones if pb.name in pose_deforms),
                key=lambda pb: _bone_hierarchy_depth(pb.bone)
            )
            current_depth = None
            for pose_bone in posed_bones:
                depth = _bone_hierarchy_depth(pose_bone.bone)
                if current_depth is not None and depth != current_depth:
                    context.view_layer.update()
                pose_bone.matrix = (linear @ pose_deforms[pose_bone.name]
                                    @ linear_inverted @ pose_bone.bone.matrix_local)
                current_depth = depth
            context.view_layer.update()

        # 选择回骨架
        bpy.ops.object.select_all(action='DESELECT')
        armature.select_set(True)
        bpy.context.view_layer.objects.active = armature
        
        return True

    except Exception as e:
        print(f"应用变换时出错: {str(e)}")
        return False


def calculate_skeleton_height(edit_bones):
    """计算骨架高度
    
    Args:
        edit_bones: 编辑模式下的骨骼集合
        
    Returns:
        float: 骨架高度
    """
    min_z = float('inf')
    max_z = -float('inf')
    for bone in edit_bones:
        min_z = min(min_z, bone.head.z, bone.tail.z)
        max_z = max(max_z, bone.head.z, bone.tail.z)
    return max_z - min_z


def calculate_bone_length(edit_bones):
    """计算骨架高度并返回八分之一骨架高度作为bone_length"""
    # 获取骨架高度
    skeleton_height = calculate_skeleton_height(edit_bones)
    # 定义八分之一骨架高度
    bone_length = skeleton_height * 0.125
    return bone_length


def check_and_scale_skeleton(obj):
    """检测骨架高度并自动缩放
    
    Args:
        obj: 骨架对象
        
    Returns:
        tuple: (是否进行了缩放, 缩放因子, 原始高度)
    """
    # 切换到对象模式应用当前旋转
    bpy.ops.object.mode_set(mode='OBJECT')
    # 骨架数据被别的骨架共用时，transform_apply 同样会拒绝；先拆成单用户
    copied, failed = split_shared_data([obj], bpy.data.objects)
    if copied:
        print("[缩放骨架] 已将共享骨架数据拆为单用户：" + "、".join(copied))
    if failed:
        raise RuntimeError("骨架数据无法拆成单用户：" + "；".join(
            "%s(%s)" % item for item in failed))
    # 应用当前旋转
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    
    # 切换到编辑模式
    bpy.ops.object.mode_set(mode='EDIT')
    edit_bones = obj.data.edit_bones
    
    # 获取骨架高度
    skeleton_height = calculate_skeleton_height(edit_bones)
    
    scale_factor = 1.0
    scaled = False
    
    # 检查高度并计算缩放因子
    if skeleton_height > 10:
        # 计算缩放因子：10m→0.1，100m→0.01，类推
        temp_height = skeleton_height
        while temp_height > 10:
            scale_factor *= 0.1
            temp_height *= 0.1
        
        # 切换到对象模式
        bpy.ops.object.mode_set(mode='OBJECT')

        # 解除父级时保留世界矩阵，避免骨架/模型跳位
        if obj.parent:
            world_before_unparent = obj.matrix_world.copy()
            obj.parent = None
            obj.matrix_world = world_before_unparent
            bpy.context.view_layer.update()

        # 记录缩放前的骨架与子物体世界矩阵，缩放后按比例校正子物体
        obj_world_before = obj.matrix_world.copy()
        children_world = {
            child.name: child.matrix_world.copy()
            for child in obj.children_recursive
        }

        # 重置缩放
        obj.scale = (1.0, 1.0, 1.0)
        # 缩放
        obj.scale *= scale_factor
        bpy.context.view_layer.update()
        obj_world_scaled = obj.matrix_world.copy()

        # 使用apply_armature_transforms应用变换
        context = bpy.context
        apply_armature_transforms(context, obj)

        # 应用后校正子物体位置：旋转/缩放已由 transform_apply 烘进子物体数据，
        # 这里只修正世界位置，避免再次叠加缩放导致子物体被二次缩小
        if children_world:
            relative = obj_world_scaled @ obj_world_before.inverted()
            corrected = 0
            for child in obj.children_recursive:
                saved = children_world.get(child.name)
                if saved is None:
                    continue
                expected_pos = relative @ saved.translation
                current = child.matrix_world.copy()
                if (current.translation - expected_pos).length > 1e-4:
                    current.translation = expected_pos
                    child.matrix_world = current
                    corrected += 1
            if corrected:
                print(f"[缩放] 已校正 {corrected} 个子物体的世界位置")
                bpy.context.view_layer.update()
        scaled = True


    
    return scaled, scale_factor, skeleton_height


# ---- 骨骼扭转（roll）规则 ----
# 范围1 · 局部轴骨骼（手臂链 + 扭转骨 + 手指）：左右侧分别用全局 ±Z
#     命中特征：肩/腕/ひじ/手首（手臂链）、捩（扭转骨）、
#               親指/人指/中指/薬指/小指（手指）。
#     左侧(名含 .L 或以「左」开头) → 全局 +Z；右侧(名含 .R 或以「右」开头) → 全局 -Z。
# 范围2 · 其余所有骨骼：按「头部是否高于尾部」用全局 ±Y
#     head 高于 tail（世界 Z 更大）→ 全局 +Y；否则 → 全局 -Y。
# （全局轴均按骨架世界矩阵转到骨架局部空间，处理骨架自身旋转。）

_ARM_HINTS = ("肩", "腕", "ひじ", "手首")                    # 手臂链：肩/上腕/腕/ひじ/手首
_TWIST_HINTS = ("捩",)                                      # 扭转骨（捩骨）
_FINGER_HINTS = ("親指", "人指", "中指", "薬指", "小指")      # 手指
_LOCAL_AXIS_HINTS = _ARM_HINTS + _TWIST_HINTS + _FINGER_HINTS


def _is_left(name):
    """骨骼是否属于左侧（名含 .L 或以「左」开头）。"""
    return (".L" in name) or name.startswith("左")


def _is_right(name):
    """骨骼是否属于右侧（名含 .R 或以「右」开头）。"""
    return (".R" in name) or name.startswith("右")


def _is_local_axis_bone(name):
    """是否局部轴骨骼（手臂链/扭转骨/手指），用全局 ±Z。"""
    return any(h in name for h in _LOCAL_AXIS_HINTS)


# 全局轴 MMD 标准骨骼特征（躯干/头/腿/重心/IK 等），用于「是否为 MMD 骨架」检测。
_MMD_GLOBAL_HINTS = (
    "センター", "グルーブ", "腰", "上半身", "下半身",
    "首", "頭", "足", "ひざ", "足首", "つま先", "足先", "腿",
    "全ての親", "操作中心",
)


def _is_mmd_bone(name):
    """是否为 MMD 标准骨骼（局部轴或全局轴任一命中，或含 IK）。"""
    if _is_local_axis_bone(name):
        return True
    if any(h in name for h in _MMD_GLOBAL_HINTS):
        return True
    if 'IK' in name.upper():
        return True
    return False


def count_mmd_bones(edit_bones):
    """统计可识别的 MMD 标准骨骼数量，用于判定骨架是否为 MMD。"""
    return sum(1 for b in edit_bones if _is_mmd_bone(b.name))


def calculate_auto_bone_roll(edit_bones, armature_obj=None):
    """按骨骼名与几何方向计算扭转（roll），复刻 Blender「Shift+N 重算扭转」的全局轴语义。

    规则：
    - 局部轴骨骼（手臂链/扭转骨/手指）：左侧 → 全局 +Z，右侧 → 全局 -Z。
    - 其余所有骨骼：head 高于 tail（世界 Z 更大）→ 全局 +Y，否则 → 全局 -Y。

    全局轴均按骨架世界矩阵转到骨架局部空间，处理骨架自身旋转。
    返回 (adjusted, local_count, fallback_count)：
        adjusted       实际发生变化的骨骼数
        local_count    按 ±Z 处理的局部轴骨骼数
        fallback_count 按 ±Y 处理的其余骨骼数
    """
    # 世界轴转到骨架局部空间（处理骨架自身旋转，等价于 Shift+N 的「全局」语义）
    if armature_obj is not None:
        inv_rot = armature_obj.matrix_world.to_3x3().inverted()
        mw = armature_obj.matrix_world
    else:
        inv_rot = None
        mw = None

    def to_local(v):
        return (inv_rot @ v) if inv_rot is not None else v

    g_pos_z = to_local(Vector((0.0, 0.0, 1.0)))
    g_neg_z = to_local(Vector((0.0, 0.0, -1.0)))
    g_pos_y = to_local(Vector((0.0, 1.0, 0.0)))
    g_neg_y = to_local(Vector((0.0, -1.0, 0.0)))

    adjusted = 0
    local_count = 0
    fallback_count = 0

    for bone in edit_bones:
        # 零长度骨骼无法定义方向，跳过
        if (bone.tail - bone.head).length < 1e-6:
            continue

        try:
            current_roll = bone.roll
            if _is_local_axis_bone(bone.name):
                # 局部轴骨骼：左侧 +Z，右侧 -Z（复刻 Shift+N 全局 ±Z）
                bone.align_roll(g_neg_z if _is_right(bone.name) else g_pos_z)
                local_count += 1
            else:
                # 其余骨骼：head 高于 tail → +Y，否则 -Y
                if mw is not None:
                    head_w = mw @ bone.head
                    tail_w = mw @ bone.tail
                else:
                    head_w = bone.head
                    tail_w = bone.tail
                bone.align_roll(g_pos_y if head_w.z > tail_w.z else g_neg_y)
                fallback_count += 1

            if abs(bone.roll - current_roll) > 0.001:
                adjusted += 1
        except ReferenceError:
            # 骨骼已被移除，忽略
            continue

    return adjusted, local_count, fallback_count