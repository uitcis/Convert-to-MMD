"""A-Pose 输入校验与提示文案（纯 Python，不依赖 bpy）。

A-Pose 转换需要 6 个身体参考字段全部有效，缺一项就没法建立完整的身体
坐标系或对齐手臂链。原先的校验分散在 operator 里、且只覆盖「空/不存在」
两种状态的一部分：

  - 只校验了上半身/首，手臂字段留到进入编辑模式后才用下标直接取，
    某项为空时抛 KeyError，用户看到的是
    「转换 A-Pose 时出错：'bpy_prop_collection[key]: key "" not found'」；
  - 「未设置」与「骨骼不存在」不区分，也不说明是哪一侧、哪个部位；
  - 提示里用的是内部字段名（left_lower_arm），不是面板上的骨骼名。

本模块把「检查」与「措辞」集中到一处，返回结构化结果，便于测试，
也便于 operator 一次性列出全部问题而不是一次报一个。

用语约定（与面板一致）：left=s 侧别，part=部位，
label 是 MMD 面板上的骨骼名（左腕/左ひじ/上半身…）。
"""

import math

try:
    from . import mapping_detect as detect
except ImportError:  # 纯 Python 单测（sys.path 含 tools/）
    import mapping_detect as detect

# (字段名, 面板骨骼名, 侧别, 部位, 在 A-Pose 里的作用)
APOSE_FIELDS = (
    ("upper_body_bone", "上半身", "center", "躯干", "确定身体上下方向"),
    ("neck_bone", "首", "center", "躯干", "确定身体上下方向"),
    ("left_upper_arm_bone", "左腕", "left", "上臂", "确定身体左右轴并旋转"),
    ("right_upper_arm_bone", "右腕", "right", "上臂", "确定身体左右轴并旋转"),
    ("left_lower_arm_bone", "左ひじ", "left", "小臂", "对齐上臂末端"),
    ("right_lower_arm_bone", "右ひじ", "right", "小臂", "对齐上臂末端"),
)

SIDE_LABELS = {"left": "左侧", "right": "右侧", "center": "躯干"}

# 上半身/首只在「可用且位置不同」时用于定上下方向；缺任一或位置重合时，
# 改由 infer_up_axis() 从左右上臂给出的横轴 + 配对骨中点几何推断，
# 因此不再是硬必需。四个上肢字段仍必需（横轴 + 旋转目标）。
UP_FIELDS = frozenset(("upper_body_bone", "neck_bone"))

# 状态说明：空值 / 指向的骨骼在骨架里找不到
KIND_EMPTY = "empty"
KIND_MISSING = "missing"
KIND_DUPLICATE = "duplicate"

REQUIREMENT_TEXT = (
    "A-Pose 需要这 4 项都指向存在的骨骼：左腕/右腕（定左右轴并旋转）、"
    "左ひじ/右ひじ（对齐上臂末端）；上半身/首可选，"
    "缺失时由骨架几何推断上下方向"
)


class _HeadProxy:
    """给 _named_side_pairs 用的轻量代理：只需要 head。"""
    __slots__ = ("head",)

    def __init__(self, head):
        self.head = head


def _vsub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vadd(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vmul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _vdot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vunit(v):
    length = math.sqrt(_vdot(v, v))
    if length < 1e-9:
        return None
    return _vmul(v, 1.0 / length)


def _depth_of(name, parents):
    """父链深度；遇自环/环立即停下，避免畸形骨架死循环。"""
    depth = 0
    seen = {name}
    current = parents.get(name)
    while current and current not in seen:
        depth += 1
        seen.add(current)
        current = parents.get(current)
    return depth


def infer_up_axis(heads, parents, left_name, right_name):
    """从左右上臂给出的横轴 + 成对骨中点推断身体纵轴（骨架局部空间）。

    输入 heads 为 name -> (x, y, z)，parents 为 name -> parent_name。
    返回 (up_tuple, reason)；失败时 up_tuple 为 None，reason 说明原因。

    判据：
      1. 横轴 = 左右上臂 head 差（这是已经确认的硬证据，不需要骨名规则）；
      2. 所有左右成对骨的中点沿身高排开（肩/肘/腕/髋/膝/踝），
         投影到垂直于横轴的平面后，最大方差方向就是纵轴——手指在
         A-Pose 下向前张开会沿前后轴散开，所以只取父链较浅的一半配对；
      3. 符号由根骨定：躯干在根骨上方，使配对中点均值高于根骨投影的方向
         为上。根骨可能被马尾/头发顶得更高，取投影最低的根。
    """
    if not heads or left_name not in heads or right_name not in heads:
        return None, "左右上臂骨不存在"
    side = _vunit(_vsub(heads[left_name], heads[right_name]))
    if side is None:
        return None, "左右上臂骨位置重合，横轴退化"

    features = {name: _HeadProxy(head) for name, head in heads.items()}
    pairs = detect._named_side_pairs(features, include_middle=True)
    pairs = [(l, r) for l, r in pairs if l in heads and r in heads]
    if len(pairs) < 3:
        return None, f"左右成对骨只有 {len(pairs)} 对，不足以拟合纵轴"

    depths = sorted(
        (_depth_of(l, parents) + _depth_of(r, parents)) * 0.5 for l, r in pairs)
    cut = depths[max(0, len(depths) // 2 - 1)]
    shallow = [(l, r) for l, r in pairs
               if (_depth_of(l, parents) + _depth_of(r, parents)) * 0.5 <= cut]
    if len(shallow) < 3:
        shallow = pairs

    midpoints = [_vmul(_vadd(heads[l], heads[r]), 0.5) for l, r in shallow]
    mean = _vmul((sum(p[0] for p in midpoints),
                  sum(p[1] for p in midpoints),
                  sum(p[2] for p in midpoints)), 1.0 / len(midpoints))

    # 垂直横轴的平面内找最大方差方向：显式 2D 协方差的解析特征向量。
    # 不用幂迭代——迭代起点若恰好与最大方差方向正交，会收敛到零向量而退化。
    axes = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    e1 = max(axes, key=lambda a: _vdot(a, a) - _vdot(a, side) ** 2)
    e1_proj = _vsub(e1, _vmul(side, _vdot(e1, side)))
    e1 = _vunit(e1_proj)
    if e1 is None:
        return None, "无法构造横轴法平面"
    e2 = _vunit((side[1] * e1[2] - side[2] * e1[1],
                 side[2] * e1[0] - side[0] * e1[2],
                 side[0] * e1[1] - side[1] * e1[0]))
    if e2 is None:
        return None, "无法构造横轴法平面"

    aa = bb = cc = 0.0
    for point in midpoints:
        p = _vsub(point, mean)
        u, v = _vdot(p, e1), _vdot(p, e2)
        aa += u * u
        bb += u * v
        cc += v * v
    if aa + cc < 1e-12:
        return None, "成对骨中点重合，纵轴拟合退化"
    theta = 0.5 * math.atan2(2.0 * bb, aa - cc)
    c, s = math.cos(theta), math.sin(theta)
    up = _vunit(_vadd(_vmul(e1, c), _vmul(e2, s)))
    if up is None:
        return None, "纵轴拟合退化"

    roots = [_vmul(heads[name], 1.0) for name in heads
             if name not in parents or not parents[name]]
    if roots:
        root = min(roots, key=lambda p: _vdot(p, up))
        if _vdot(mean, up) < _vdot(root, up):
            up = _vmul(up, -1.0)

    return _vunit(up), f"上臂横轴 + {len(shallow)} 对成对骨中点(共 {len(pairs)} 对)"


def collect_issues(getter, existing_bones):
    """收集全部不可用的字段。

    Args:
        getter: 取字段值，可为 dict 或 scene（用 .get 不通用，故传函数）
        existing_bones: 骨架里实际存在的骨骼名集合

    Returns:
        list[dict]：每项含 field / label / side / part / role / kind / value
    """
    existing = existing_bones
    issues = []
    seen = {}
    for field, label, side, part, role in APOSE_FIELDS:
        # 上半身/首只在可用时作为 up 轴的第一候选；缺失或指向不存在的骨，
        # 都交给 infer_up_axis() 从骨架几何推断，不能拦住一键流程。
        optional = field in UP_FIELDS
        value = (getter(field) or "").strip()
        if not value:
            if optional:
                continue
            issues.append({
                "field": field, "label": label, "side": side, "part": part,
                "role": role, "kind": KIND_EMPTY, "value": "",
            })
            continue
        if value not in existing:
            if optional:
                continue
            issues.append({
                "field": field, "label": label, "side": side, "part": part,
                "role": role, "kind": KIND_MISSING, "value": value,
            })
            continue
        if optional:
            continue
        # 同一根骨被多个必需字段占用：上层坐标系会退化（左右轴为 0），
        # 属于配置错误，同样要提前拦下。
        first = seen.get(value)
        if first is not None:
            issues.append({
                "field": field, "label": label, "side": side, "part": part,
                "role": role, "kind": KIND_DUPLICATE, "value": value,
                "other_label": first,
            })
            continue
        seen[value] = label
    return issues


def describe_issue(issue):
    """把单个问题写成一句可直接展示的话。"""
    side_label = SIDE_LABELS.get(issue["side"], "")
    # 躯干类字段的侧别与部位同名，避免出现「躯干躯干」
    where = (side_label if side_label == issue["part"]
             else f"{side_label}{issue['part']}")
    if issue["kind"] == KIND_EMPTY:
        return f"{issue['label']}（{where}，未设置）"
    if issue["kind"] == KIND_MISSING:
        return f"{issue['label']}（{where}，骨骼 '{issue['value']}' 不存在）"
    return (f"{issue['label']}（{where}，与{issue['other_label']}"
            f"指向同一根骨骼 '{issue['value']}'）")


def build_message(issues, requirement=REQUIREMENT_TEXT):
    """拼成一条可放进 report 的提示：先列问题，再给出输入要求。"""
    if not issues:
        return ""
    parts = [describe_issue(issue) for issue in issues]
    head = (f"无法执行 A-Pose，{len(parts)} 项骨骼不可用："
            if len(parts) > 1 else "无法执行 A-Pose：")
    return head + "、".join(parts) + "。" + requirement


def build_detail_lines(issues, requirement=REQUIREMENT_TEXT):
    """多行明细（打印到控制台/信息面板，便于逐条核对）。"""
    lines = ["[A-Pose] 前置校验未通过："]
    for issue in issues:
        lines.append(f"  - {describe_issue(issue)}（用于{issue['role']}）")
    lines.append(f"  要求：{requirement}")
    return lines
