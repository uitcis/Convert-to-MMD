"""自动骨骼映射的 Blender 侧特征提取。

打分与约束求解已抽到 mapping_core.py（不依赖 bpy，可独立测试）。
本模块只负责从骨架/网格提取特征，并把求解结果交回调用方。
"""

import re

import bpy

from . import mapping_core as core
from . import mapping_detect as detect
from . import merge_plan as core_plan

FIELD_ORDER = core.FIELD_ORDER
field_label = core.field_label
CONFIDENCE_THRESHOLD = core.CONFIDENCE_THRESHOLD
MIN_CANDIDATE_SCORE = core.MIN_CANDIDATE_SCORE
MIRROR_TOLERANCE = core.MIRROR_TOLERANCE

# 供外部核对当前口径：原始贡献分 / 合计 1.00。
# 权重不贡献分数，只作否决条件（见 mapping_core.weight_gate_violated）。
EVIDENCE_WEIGHTS = {
    "name": core.NAME_EXACT / core.RAW_TOTAL,
    "topology": core.TOPO_MAX / core.RAW_TOTAL,
    "geometry_side": core.SIDE_MAX / core.RAW_TOTAL,
    "geometry_height": core.HEIGHT_MAX / core.RAW_TOTAL,
    "geometry_direction": core.DIRECTION_MAX / core.RAW_TOTAL,
}


# 影响顶点的高度直方图：归一化高度 0~1 等分 64 桶（每桶 1.56% 身高）。
# 权重门槛从桶里取 5%/95% 加权分位数，避免单个离群顶点决定边界。
WEIGHT_HIST_BINS = 64


class BoneFeature:
    """单根骨骼的几何/拓扑/权重特征。"""

    __slots__ = ("name", "head", "tail", "depth", "depth_pct", "children",
                 "child_count", "z_pct", "x", "length", "parent",
                 "weight_sum", "weight_centroid", "weight_hist", "weight_far",
                 "radius_sum", "radius_weight")

    def __init__(self, bone, depth, max_depth, z_min, span, up_axis):
        self.name = bone.name
        self.head = bone.head_local.copy()
        self.tail = bone.tail_local.copy()
        self.parent = bone.parent.name if bone.parent else None
        self.depth = depth
        self.depth_pct = depth / max_depth if max_depth else 0.0
        self.children = [c.name for c in bone.children]
        self.child_count = len(self.children)
        self.length = (self.tail - self.head).length
        up = self.head[up_axis]
        self.z_pct = (up - z_min) / span if span else 0.0
        self.x = self.head.x
        self.weight_sum = 0.0
        self.weight_centroid = None
        # 影响顶点的高度分布（归一化到 0~1 的加权直方图）：
        # 权重门槛用它算加权分位数区间，避免单个离群顶点决定边界。
        self.weight_hist = [0.0] * WEIGHT_HIST_BINS
        self.weight_far = 0.0
        # 蒙皮包络：受该骨影响的顶点到「骨段线」的平均距离（权重加权）。
        # 这是「粗细」——人一眼分腿与发束最直接的证据，与骨名无关。
        # 无蒙皮网格、或该骨没有任何顶点影响时保持 0，表示「未知」。
        self.radius_sum = 0.0
        self.radius_weight = 0.0

    @property
    def radius(self):
        """蒙皮包络半径（骨架局部空间）；未知时返回 None。"""
        if self.radius_weight <= 1e-9:
            return None
        return self.radius_sum / self.radius_weight



def _bound_meshes(armature):
    meshes = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        bound = obj.parent == armature
        if not bound:
            bound = any(m.type == "ARMATURE" and m.object == armature
                        for m in obj.modifiers)
        if bound:
            meshes.append(obj)
    return meshes


def _point_segment_distance(point, head, tail, length):
    """点到骨段 a→b 的欧氏距离；骨长为 0 时退化为到 head 的距离。

    用纯浮点运算（不用 Vector 运算），因为它要对每个顶点 × 每根影响骨
    各算一次，蒂法那类 2900 骨的骨架上有百万次调用。
    """
    ax, ay, az = head[0], head[1], head[2]
    dx, dy, dz = tail[0] - ax, tail[1] - ay, tail[2] - az
    px, py, pz = point[0] - ax, point[1] - ay, point[2] - az
    if length <= 1e-12:
        return (px * px + py * py + pz * pz) ** 0.5
    t = (px * dx + py * dy + pz * dz) / (length * length)
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    ex, ey, ez = px - t * dx, py - t * dy, pz - t * dz
    return (ex * ex + ey * ey + ez * ez) ** 0.5


def _collect_skin_seams(armature, features):
    """统计每根骨的影响顶点、两骨接缝，以及每根骨独占皮肤的中心。

    接缝 = 同一顶点上两根骨的权重都超过 SEAM_WEIGHT，是「这两根骨在同
    一块皮肤上相邻」的直接证据。手掌靠它认出来：掌骨与每根指骨的第 1
    节之间必然有接缝，前臂、腕、头饰都没有这种一对多的接缝。
    anchor 以网格为参照：每个顶点只归给权重最大的那根骨，这块独占
    皮肤的中心就是该骨在网格上的实际位置，骨骼去匹配它。
    """
    try:
        inv = armature.matrix_world.inverted()
    except (ValueError, RuntimeError):
        inv = None
    meshes = _bound_meshes(armature)
    if not meshes:
        meshes = [obj for obj in bpy.data.objects
                  if obj.type == "MESH"
                  and any(group.name in features
                          for group in obj.vertex_groups)]
    vcount = {}
    adj = {}
    owned_sum = {}
    owned_count = {}
    bounds = {}
    for mesh_obj in meshes:
        group_to_bone = {group.index: group.name
                         for group in mesh_obj.vertex_groups
                         if group.name in features}
        if not group_to_bone:
            continue
        try:
            matrix = ((inv @ mesh_obj.matrix_world) if inv is not None
                      else mesh_obj.matrix_world)
        except (ValueError, RuntimeError):
            matrix = mesh_obj.matrix_world
        for vertex in mesh_obj.data.vertices:
            pairs = [(group_to_bone[element.group], element.weight)
                     for element in vertex.groups
                     if element.group in group_to_bone
                     and element.weight > detect.SEAM_WEIGHT]
            if not pairs:
                continue
            co = matrix @ vertex.co
            names = [name for name, _weight in pairs]
            for name in names:
                vcount[name] = vcount.get(name, 0) + 1
                box = bounds.get(name)
                if box is None:
                    bounds[name] = [co[0], co[1], co[2],
                                    co[0], co[1], co[2]]
                else:
                    if co[0] < box[0]:
                        box[0] = co[0]
                    if co[1] < box[1]:
                        box[1] = co[1]
                    if co[2] < box[2]:
                        box[2] = co[2]
                    if co[0] > box[3]:
                        box[3] = co[0]
                    if co[1] > box[4]:
                        box[4] = co[1]
                    if co[2] > box[5]:
                        box[5] = co[2]
            for i in range(len(names)):
                for j in range(i + 1, len(names)):
                    key = ((names[i], names[j]) if names[i] <= names[j]
                           else (names[j], names[i]))
                    adj[key] = adj.get(key, 0) + 1
            top = max(pairs, key=lambda pair: pair[1])[0]
            total = owned_sum.get(top)
            if total is None:
                owned_sum[top] = [co[0], co[1], co[2]]
            else:
                total[0] += co[0]
                total[1] += co[1]
                total[2] += co[2]
            owned_count[top] = owned_count.get(top, 0) + 1
    anchor = {}
    for name, count in owned_count.items():
        total = owned_sum[name]
        anchor[name] = (total[0] / count, total[1] / count, total[2] / count)
    return vcount, adj, anchor, bounds


def _collect_weight_stats(armature, features, z_min, span, up_axis):
    """按顶点组权重统计每根骨骼的权重和、权重质心与影响高度直方图。

    直方图把（骨架局部空间的）归一化高度划成 WEIGHT_HIST_BINS 个等宽桶，
    桶内累加顶点权重；越出 0~1 的权重记入 weight_far，供权重门槛判断
    「数据是否可信」。
    """
    try:
        inv = armature.matrix_world.inverted()
    except (ValueError, RuntimeError):
        inv = None
    for mesh_obj in _bound_meshes(armature):
        group_to_bone = {}
        for idx, group in enumerate(mesh_obj.vertex_groups):
            if group.name in features:
                group_to_bone[idx] = group.name
        if not group_to_bone:
            continue
        try:
            matrix = (inv @ mesh_obj.matrix_world) if inv is not None else mesh_obj.matrix_world
        except (ValueError, RuntimeError):
            matrix = mesh_obj.matrix_world
        for vertex in mesh_obj.data.vertices:
            if not vertex.groups:
                continue
            co = matrix @ vertex.co
            if span > 0:
                z_norm = (co[up_axis] - z_min) / span
                bin_index = int(z_norm * WEIGHT_HIST_BINS)
            else:
                bin_index = -1
            in_range = 0 <= bin_index < WEIGHT_HIST_BINS
            for element in vertex.groups:
                bone_name = group_to_bone.get(element.group)
                if not bone_name or element.weight <= 1e-4:
                    continue
                feature = features[bone_name]
                feature.weight_sum += element.weight
                if feature.weight_centroid is None:
                    feature.weight_centroid = co.copy()
                else:
                    feature.weight_centroid += co
                if in_range:
                    feature.weight_hist[bin_index] += element.weight
                else:
                    feature.weight_far += element.weight


def _collect_envelope(armature, features):
    """蒙皮包络半径：受骨影响的顶点到骨段线的平均距离，按身高归一。

    必须在**世界空间**里算：网格与骨架可能不同缩放（ElfGirl 骨架对象
    0.01、网格 0.01，但骨数据与顶点数据差 100 倍），父级/修改器还带
    parent inverse。只要两边都过各自 matrix_world，量出来的就是屏幕上
    看到的真实粗细。
    """
    meshes = [obj for obj in _bound_meshes(armature) if obj.vertex_groups]
    if not meshes:
        return
    world = armature.matrix_world
    heads, tails, lens = {}, {}, {}
    for name, feature in features.items():
        a = world @ feature.head
        b = world @ feature.tail
        heads[name] = a
        tails[name] = b
        lens[name] = (b - a).length
    up_values = [heads[name][2] for name in heads]
    span = max(up_values) - min(up_values)
    if span <= 1e-9:
        return
    for mesh_obj in meshes:
        group_to_bone = {idx: group.name
                         for idx, group in enumerate(mesh_obj.vertex_groups)
                         if group.name in features}
        if not group_to_bone:
            continue
        matrix = mesh_obj.matrix_world
        for vertex in mesh_obj.data.vertices:
            if not vertex.groups:
                continue
            # 世界坐标：一次变换供其所有影响骨复用
            co = matrix @ vertex.co
            for element in vertex.groups:
                bone_name = group_to_bone.get(element.group)
                if not bone_name or element.weight <= 1e-4:
                    continue
                feature = features[bone_name]
                distance = _point_segment_distance(
                    co, heads[bone_name], tails[bone_name], lens[bone_name])
                feature.radius_sum += distance * element.weight
                feature.radius_weight += element.weight
    for feature in features.values():
        if feature.radius_weight > 1e-9:
            feature.radius_sum /= span


class _HeadOnly:
    """给左右配对判定用的轻量代理：只需要 head 坐标。"""

    __slots__ = ("head",)

    def __init__(self, head):
        self.head = head


class _GeoNode:
    """给几何身体划分用的轻量代理：head/tail/父子/深度/骨长。"""

    __slots__ = ("name", "head", "tail", "parent", "children", "depth",
                 "length")


def _geo_up_axis(bones):
    """用几何身体划分定高度轴，返回 (axis, up_vector) 或 None。

    腿是人形自带的铅垂线：找两条互相平行、垂得最远的分支，其平均方向
    取反就是「上」。这比 `_pick_up_axis` 的「配对中点分布最广」多一层
    解剖证据——后者依赖「肩肘髋踝沿身高排开」，站架/坐姿下会被前后跨度
    干扰（DNF 全骨点云 PCA 的 up 偏 18°）。

    只在解析成功且高置信时采信，并且要求「上」足够贴近某条坐标轴
    （|分量| ≥ 0.9），否则返回 None 让调用方回退原判据——45° 旋转的
    骨架用轴索引表达不了，硬取会退化成掷硬币。
    """
    if len(bones) < 8:
        return None
    nodes = {}
    for bone in bones:
        node = _GeoNode()
        node.name = bone.name
        node.head = tuple(bone.head_local)
        node.tail = tuple(bone.tail_local)
        node.parent = bone.parent.name if bone.parent else None
        node.children = []
        node.depth = 0
        node.length = (bone.tail_local - bone.head_local).length
        nodes[bone.name] = node
    for node in nodes.values():
        if node.parent in nodes:
            nodes[node.parent].children.append(node.name)
    for node in nodes.values():
        depth, current = 0, node.parent
        while current in nodes:
            depth += 1
            current = nodes[current].parent
        node.depth = depth
    try:
        plan = core.parse_body_plan(nodes)
    except Exception:                                   # noqa: BLE001
        return None
    if not plan or not plan["confident"]:
        return None
    up = plan["up"]
    axis = max(range(3), key=lambda i: abs(up[i]))
    if abs(up[axis]) < 0.9:
        return None
    return axis, up


def _pick_up_axis(bones, from_pairs_only=False):
    """选择骨骼的高度轴（兼容横躺/侧躺模型）。

    旧判据是「根骨沿唯一子骨链的跨度最大」，但骨架在根骨处就分叉时
    （hip 直接分出脊柱与两条腿），唯一子骨链长度只有 1、跨度全为 0，
    于是回退到包围盒——而张开的双臂会把 X 撑成最大跨度。实测服装子
    骨架 XF-dForce / Cute Casual Top 因此把 up 判成 X，高度带全部失效。

    新判据只用**左右配对骨**这一组证据，同时定出两个轴：
      side 轴 = 左右骨坐标差最大的轴（左右一定是这条轴分开的）；
      up   轴 = 每对中点分布最广的轴（肩/肘/髋/踝沿身高排开），排除 side。
    两者互斥且来自同一组证据，不会出现 up == side（leviathan 实测
    up=X、side=X，全盘错位）。配对不足时才回退到主链跨度 / 包围盒。

    from_pairs_only=True 时，配对证据不足直接返回 None，把后面两条弱判据
    （主链跨度 / 包围盒）留给调用方决定要不要用——build_features 在这种情况下
    会先试几何身体划分（腿的方向），比「包围盒最大的轴」可靠得多。
    """
    heads = {bone.name: _HeadOnly(bone.head_local) for bone in bones}
    side_axis = core.detect_side_axis(heads) if heads else None
    if heads and side_axis is not None:
        depths = {}
        for bone in bones:
            depth = 0
            current = bone.parent
            while current is not None:
                depth += 1
                current = current.parent
            depths[bone.name] = depth
        pairs = []
        for left_name, right_name in core._named_side_pairs(
                heads, include_middle=True):
            if left_name not in heads or right_name not in heads:
                continue
            depth = (depths.get(left_name, 0) + depths.get(right_name, 0)) * 0.5
            pairs.append((depth, heads[left_name].head, heads[right_name].head))
        if len(pairs) >= 3:
            # 只用**浅层配对**：肩/肘/髋/膝/踝沿身高排开，能代表身体主轴；
            # 手指是最深的一批，A-pose 下五指向前张开，中点沿前后轴散得
            # 比肩到踝还宽——不过滤会把 DNF 的高度轴判成 Y（实测 center
            # 骨全体填进马尾，链断 0→2）。取深度不深于中位数的那一半。
            pairs.sort(key=lambda item: item[0])
            keep = pairs[:max(3, len(pairs) // 2)]
            midpoints = [((l[0] + r[0]) * 0.5, (l[1] + r[1]) * 0.5,
                          (l[2] + r[2]) * 0.5) for _d, l, r in keep]
            others = [axis for axis in range(3) if axis != side_axis]
            spreads = {axis: max(p[axis] for p in midpoints)
                       - min(p[axis] for p in midpoints) for axis in others}
            best = max(others, key=lambda axis: spreads[axis])
            if spreads[best] > 0:
                return best

    if from_pairs_only:
        return None

    children = {}
    for bone in bones:
        children.setdefault(bone.parent.name if bone.parent else "", [])
        if bone.parent is not None:
            children[bone.parent.name].append(bone.name)

    def chain_length(start):
        """从 start 出发，沿唯一子骨走到底，统计经过的骨数。"""
        count = 0
        current = start
        seen = set()
        while current and current not in seen:
            seen.add(current)
            count += 1
            kids = children.get(current, [])
            if len(kids) != 1:
                break
            current = kids[0]
        return count

    roots = [b.name for b in bones if b.parent is None]
    lengths = [0, 0, 0]
    for axis in range(3):
        # 每个轴上各条主链的长度取最大
        best = 0
        for root in roots:
            best = max(best, chain_length(root))
        lengths[axis] = best
    # 三轴的主链长度相同（链与轴无关），所以改用「主链在该轴上的
    # 坐标跨度」：身高方向上脊柱首尾落差最大。
    spans = []
    for axis in range(3):
        widest = 0.0
        for root in roots:
            coords = []
            current = root
            seen = set()
            while current and current not in seen:
                seen.add(current)
                node = next((b for b in bones if b.name == current), None)
                if node is None:
                    break
                coords.append(node.head_local[axis])
                kids = children.get(current, [])
                if len(kids) != 1:
                    break
                current = kids[0]
            if len(coords) >= 2:
                widest = max(widest, max(coords) - min(coords))
        spans.append(widest)
    best = max(range(3), key=lambda i: spans[i])
    if spans[best] > 0:
        return best
    coords = [b.head_local for b in bones]
    extents = [max(c[i] for c in coords) - min(c[i] for c in coords)
               for i in range(3)]
    return max(range(3), key=lambda i: extents[i])


detect_side_axis = core.detect_side_axis


MERGE_SECONDARY_KEY = core_plan.SECONDARY_BONES_KEY


def _frame_bones(armature, bones):
    """身高/上轴标定用的骨骼集合。

    合并进来的次骨架骨骼可能与主骨架在空间上错开（如 blue04 的第一
    人称骨架整体低 1.64m），若一起参与标定，主骨架的高度会被拉长一倍，
    归一化高度全部偏移。合并时把次骨架骨骼名记在骨架属性里，标定时
    只用主骨架骨骼。
    """
    raw = armature.get(MERGE_SECONDARY_KEY) if hasattr(armature, "get") else None
    if not isinstance(raw, str) or not raw:
        return bones
    secondary = {name for name in raw.split("\n") if name}
    primary = [bone for bone in bones if bone.name not in secondary]
    return primary if len(primary) >= 8 else bones


def build_features(armature):
    """返回 (features, span, diagonal, z_min, up_axis)。"""
    bones = [b for b in armature.data.bones if b.name]
    # 只过滤本工具明确生成的辅助骨。不能用 `\.L\.\d+$`：
    # Blender 对重名骨会自动生成 `DEF-Forearm.L.001` 这类合法名称，
    # 旧过滤只删左侧、不删右侧 `.R.001`，会把左臂父链截断，继而导致
    # 手掌→前臂→上臂→肩的手臂域只剩一根末端手骨。
    bones = [b for b in bones
             if not re.search(r"(_dummy_|_shadow_)", b.name)]
    if not bones:
        return {}, 0.0, 0.0, 0.0, 2
    frame_bones = _frame_bones(armature, bones)

    max_depth = 0
    depth_map = {}
    for bone in bones:
        depth = 0
        current = bone.parent
        while current is not None:
            depth += 1
            current = current.parent
        depth_map[bone.name] = depth
        max_depth = max(max_depth, depth)

    up_axis = _pick_up_axis(frame_bones, from_pairs_only=True)
    if up_axis is None:
        # 配对证据不足（命名自由 / 服装子骨架 / 只有半身）：先试几何身体
        # 划分——腿的平均方向就是「上」，比「主链跨度最大」和「包围盒最大」
        # 这两条弱判据可靠。解析不出人形再退回原判据，保持原有行为。
        geo = _geo_up_axis(frame_bones)
        up_axis = geo[0] if geo is not None else _pick_up_axis(frame_bones)
    up_values = [b.head_local[up_axis] for b in frame_bones]
    z_min, z_max = min(up_values), max(up_values)
    span = z_max - z_min

    features = {}
    for bone in bones:
        features[bone.name] = BoneFeature(
            bone, depth_map[bone.name], max_depth, z_min, span, up_axis)

    _collect_weight_stats(armature, features, z_min, span, up_axis)
    # 蒙皮接缝：手指推断的主证据。没绑网格时清空，让推断退回纯几何判据。
    vcount, adj, anchor, bounds = _collect_skin_seams(armature, features)
    if vcount:
        detect.set_skin_seams(features, vcount, adj, anchor, bounds)
    else:
        detect.clear_skin_seams()
    _collect_envelope(armature, features)
    for feature in features.values():
        if feature.weight_centroid is not None and feature.weight_sum > 0:
            feature.weight_centroid = feature.weight_centroid / feature.weight_sum

    diagonal = 0.0
    if features:
        pts = [f.head for f in features.values()]
        mins = tuple(min(p[i] for p in pts) for i in range(3))
        maxs = tuple(max(p[i] for p in pts) for i in range(3))
        diagonal = sum((maxs[i] - mins[i]) ** 2 for i in range(3)) ** 0.5
    return features, span, diagonal, z_min, up_axis


def solve_mapping(armature):
    """执行特征提取与方案 C 求解，返回 (assignments, low_conf, stats)。"""
    features, span, diagonal, z_min, up_axis = build_features(armature)
    if not features:
        return {}, [], {}
    side_axis = detect_side_axis(features, up_axis)
    return core.solve(FIELD_ORDER, features, span, diagonal, z_min,
                      up_axis, side_axis)


def invalidate_preset_cache():
    """预设导入后由操作符调用。"""
    core.invalidate_preset_cache()
