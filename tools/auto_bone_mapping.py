"""自动骨骼映射的 Blender 侧特征提取。

打分与约束求解已抽到 mapping_core.py（不依赖 bpy，可独立测试）。
本模块只负责从骨架/网格提取特征，并把求解结果交回调用方。
"""

import re

import bpy
import numpy as np
from mathutils import Vector

from . import mapping_core as core
from . import mapping_detect as detect
from . import merge_plan as core_plan
from .mesh_bind import bound_meshes as _bound_meshes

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

# 蒙皮网格的空间一致性门槛（单位：骨架对角线）。
# 「带 armature 修改器指向本骨架」只说明绑定关系成立，不说明这套网格
# 真的是这套骨架的皮肤——导出文件常把同骨架体系的**其他角色**的服装
# 留在场景里（DAZ Genesis 8 服装共用骨名），它们绑定到当前骨架却摆在
# 几十米外。一旦算进来，接缝、独占锚点、包围盒全被别人的皮肤污染，
# 手指排序直接错乱（实测 RE2 的 lHand 锚点被拉到 58 米外）。
# 判据取**两个包围盒的间隔**：只要网格有一端碰到骨架就不排除，避免
# 骨架本身退化（扁平道具骨架）时把正常网格误判成外来物。
# 实测 114 套骨架：正常网格间隔 ≤0.035，外来服装 ≥62，中间完全空。
SKIN_SPATIAL_TOL = 1.0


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


def _mat4_np(matrix):
    """mathutils 4x4 矩阵 -> numpy 数组（批量变换顶点用）。"""
    return np.array([[matrix[row][col] for col in range(4)]
                     for row in range(4)], dtype=np.float64)


def _transform(coords, mat4):
    """对 N×3 顶点数组做一次 4x4 仿射变换。"""
    return coords @ mat4[:3, :3].T + mat4[:3, 3]


def _flat_vertex_groups(mesh):
    """把网格的顶点组摊平成 (顶点索引, 组索引, 权重) 三个平行数组。

    这趟 Python 循环是唯一避不开的 bpy 访问；数学运算全部交给 numpy，
    不再每个顶点做一次 mathutils 矩阵乘法与向量累加。
    """
    vertex_ids = []
    group_ids = []
    weights = []
    for index, vertex in enumerate(mesh.vertices):
        for element in vertex.groups:
            vertex_ids.append(index)
            group_ids.append(element.group)
            weights.append(element.weight)
    return (np.asarray(vertex_ids, dtype=np.int64),
            np.asarray(group_ids, dtype=np.int64),
            np.asarray(weights, dtype=np.float64))


def _unbound_skin_meshes(features):
    """骨架没有绑定网格时的退路：找不绑任何骨架、但顶点组撞上骨名的网格。

    必须排除绑到**别的**骨架上的网格——它们的顶点组名常与当前骨架同名
    （同一角色拆出的服装/备份骨架）。一旦算进来，这套骨架会拿到别人的
    接缝、锚点与包围盒，手指与手掌推断就建立在错误数据上。
    """
    meshes = []
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        if not any(group.name in features for group in obj.vertex_groups):
            continue
        if obj.parent is not None and obj.parent.type == "ARMATURE":
            continue
        if any(mod.type == "ARMATURE" and mod.object is not None
               for mod in obj.modifiers):
            continue
        meshes.append(obj)
    return meshes


def _collect_skin_data(armature, features, z_min, span, up_axis,
                       spatial_check=True):
    """一趟遍历同时算出权重统计、蒙皮接缝与包络半径。

    三项统计原本各扫一遍全部顶点、每遍重算一次 matrix @ vertex.co，实测
    build_features 的耗时基本等于这三趟之和。合成一趟后：坐标用
    foreach_get 读出、numpy 一次变换出骨架局部与世界两份数组，权重质心、
    高度直方图、接缝计数、包围盒、点到骨段距离全部用 numpy 累加。

    返回 (vcount, adj, anchor, bounds)，供 detect.set_skin_seams 登记。
    """
    names = list(features)
    bone_count = len(names)
    if not bone_count:
        return {}, {}, {}, {}
    name_index = {name: i for i, name in enumerate(names)}

    bound = _bound_meshes(armature)
    seam_meshes = bound or _unbound_skin_meshes(features)
    bound_names = {obj.name for obj in bound}

    try:
        inv = armature.matrix_world.inverted()
    except (ValueError, RuntimeError):
        inv = None
    world_np = _mat4_np(armature.matrix_world)
    inv_np = _mat4_np(inv) if inv is not None else None

    # 包络必须在世界空间算：网格与骨架可能不同缩放，父级/修改器还带
    # parent inverse，两边都过各自 matrix_world 才是屏幕上看到的粗细。
    heads_local = np.array([features[name].head[:] for name in names],
                           dtype=np.float64)
    tails_local = np.array([features[name].tail[:] for name in names],
                           dtype=np.float64)
    head_w = _transform(heads_local, world_np)
    tail_w = _transform(tails_local, world_np)
    segment = tail_w - head_w
    length_w = np.sqrt((segment * segment).sum(axis=1))
    # 「上」的方向由 up_axis 决定（横躺模型不是世界 Z），并跟着骨架旋转
    # 转到世界空间；骨架未旋转时与直接取该轴分量完全等价。
    up_local = np.zeros(3, dtype=np.float64)
    up_local[up_axis] = 1.0
    up_world = world_np[:3, :3] @ up_local
    up_norm = float(np.linalg.norm(up_world))
    if up_norm > 1e-12:
        up_world = up_world / up_norm
    else:
        up_world = up_local
    projected = head_w @ up_world
    envelope_span = float(projected.max() - projected.min())
    do_envelope = envelope_span > 1e-9

    # 骨架在世界空间的包围盒与对角线：蒙皮网格的空间一致性判据参照物。
    skel_lo = head_w.min(axis=0)
    skel_hi = head_w.max(axis=0)
    skel_diag = float(np.linalg.norm(skel_hi - skel_lo))
    do_spatial = spatial_check and skel_diag > 1e-9
    used_meshes = 0

    weight_sum = np.zeros(bone_count, dtype=np.float64)
    centroid_sum = np.zeros((bone_count, 3), dtype=np.float64)
    hist_sum = np.zeros(bone_count * WEIGHT_HIST_BINS, dtype=np.float64)
    far_sum = np.zeros(bone_count, dtype=np.float64)
    radius_sum = np.zeros(bone_count, dtype=np.float64)
    radius_weight = np.zeros(bone_count, dtype=np.float64)

    vcount_arr = np.zeros(bone_count, dtype=np.int64)
    bounds_lo = np.full(bone_count * 3, np.inf, dtype=np.float64)
    bounds_hi = np.full(bone_count * 3, -np.inf, dtype=np.float64)
    owned_sum = np.zeros((bone_count, 3), dtype=np.float64)
    owned_count = np.zeros(bone_count, dtype=np.int64)
    adj = {}

    for mesh_obj in seam_meshes:
        mesh = mesh_obj.data
        vertex_count = len(mesh.vertices)
        group_count = len(mesh_obj.vertex_groups)
        if not vertex_count or not group_count:
            continue
        lookup = np.full(group_count, -1, dtype=np.int64)
        for idx, group in enumerate(mesh_obj.vertex_groups):
            bone = name_index.get(group.name)
            if bone is not None:
                lookup[idx] = bone
        if not (lookup >= 0).any():
            continue

        vertex_ids, group_ids, weights = _flat_vertex_groups(mesh)
        if not vertex_ids.size:
            continue
        bones = lookup[np.clip(group_ids, 0, group_count - 1)]
        known = (bones >= 0) & (group_ids < group_count)

        coords = np.empty(vertex_count * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", coords)
        coords = coords.reshape(-1, 3).astype(np.float64)
        coords_world = _transform(coords, _mat4_np(mesh_obj.matrix_world))
        coords_local = (_transform(coords_world, inv_np)
                        if inv_np is not None else coords_world)

        # ---- 空间一致性：绑定关系成立 ≠ 这套网格是这套骨架的皮肤 ----
        # 判两个包围盒的间隔（见 SKIN_SPATIAL_TOL）。必须放在所有统计之前：
        # 外来服装一旦进入接缝/锚点/包围盒，这套骨架就会拿到别人的皮肤。
        if do_spatial:
            skin_mask = known & (weights > 1e-4)
            if skin_mask.any():
                skin_pts = coords_world[vertex_ids[skin_mask]]
                sep = np.maximum(
                    0.0,
                    np.maximum(skel_lo - skin_pts.max(axis=0),
                               skin_pts.min(axis=0) - skel_hi))
                if float(np.linalg.norm(sep)) > SKIN_SPATIAL_TOL * skel_diag:
                    continue
        used_meshes += 1

        # ---- 蒙皮接缝 ----
        seam_mask = known & (weights > detect.SEAM_WEIGHT)
        if seam_mask.any():
            sb = bones[seam_mask]
            sv = vertex_ids[seam_mask]
            sw = weights[seam_mask]
            vcount_arr += np.bincount(sb, minlength=bone_count)
            pts = coords_local[sv]
            # 包围盒：按骨排序后分段取 min/max
            order_b = np.argsort(sb, kind="stable")
            sb_sorted = sb[order_b]
            pts_sorted = pts[order_b]
            starts = np.concatenate(
                ([0], np.flatnonzero(np.diff(sb_sorted)) + 1))
            lo = np.minimum.reduceat(pts_sorted, starts, axis=0)
            hi = np.maximum.reduceat(pts_sorted, starts, axis=0)
            bone_ids = sb_sorted[starts]
            for axis in range(3):
                slot = bone_ids * 3 + axis
                bounds_lo[slot] = np.minimum(bounds_lo[slot], lo[:, axis])
                bounds_hi[slot] = np.maximum(bounds_hi[slot], hi[:, axis])
            # 接缝计数：同一顶点上的骨两两配对
            order_v = np.argsort(sv, kind="stable")
            sv_sorted = sv[order_v]
            sb_by_vertex = sb[order_v]
            _uniq, start_idx, counts = np.unique(
                sv_sorted, return_index=True, return_counts=True)
            for k in np.flatnonzero(counts >= 2):
                begin = int(start_idx[k])
                group_bones = sb_by_vertex[begin:begin + int(counts[k])]
                for i in range(len(group_bones)):
                    first = names[group_bones[i]]
                    for j in range(i + 1, len(group_bones)):
                        second = names[group_bones[j]]
                        key = ((first, second) if first <= second
                               else (second, first))
                        adj[key] = adj.get(key, 0) + 1
            # 独占皮肤中心：每个顶点只归给权重最大的那根骨（同权取靠前者）
            vmax = np.zeros(vertex_count, dtype=np.float64)
            np.maximum.at(vmax, sv, sw)
            top_hits = np.flatnonzero(sw >= vmax[sv])
            top_v, first_pos = np.unique(sv[top_hits], return_index=True)
            top_b = sb[top_hits[first_pos]]
            top_pts = coords_local[top_v]
            owned_count += np.bincount(top_b, minlength=bone_count)
            for axis in range(3):
                owned_sum[:, axis] += np.bincount(
                    top_b, weights=top_pts[:, axis], minlength=bone_count)

        # ---- 权重统计 / 包络：只认真正绑定到本骨架的网格 ----
        if mesh_obj.name not in bound_names:
            continue
        weight_mask = known & (weights > 1e-4)
        if not weight_mask.any():
            continue
        wb = bones[weight_mask]
        wv = vertex_ids[weight_mask]
        ww = weights[weight_mask]
        weight_sum += np.bincount(wb, weights=ww, minlength=bone_count)
        local_pts = coords_local[wv]
        # 加权质心 Σ(w·co)/Σw，与 weight_sum 同为加权口径。
        # 旧实现漏乘 ww，多影响顶点会把质心拉到网格包围盒外；这里只在
        # 手指排序的网格锚点兜底用（mapping_detect._mesh_anchor），
        # 有接缝锚点时不走，但口径本身必须自洽。
        for axis in range(3):
            centroid_sum[:, axis] += np.bincount(
                wb, weights=ww * local_pts[:, axis], minlength=bone_count)
        if span > 0:
            # floor 而非 int()：int() 向零截断，略低于骨架最低点的顶点会被
            # 记进第 0 桶而不是 weight_far，脚底/裙摆下沿正好落在这个区间。
            bin_per_vertex = np.floor(
                (coords_local[:, up_axis] - z_min) / span
                * WEIGHT_HIST_BINS).astype(np.int64)
        else:
            bin_per_vertex = np.full(vertex_count, -1, dtype=np.int64)
        bins = bin_per_vertex[wv]
        in_range = (bins >= 0) & (bins < WEIGHT_HIST_BINS)
        if in_range.any():
            hist_sum += np.bincount(
                wb[in_range] * WEIGHT_HIST_BINS + bins[in_range],
                weights=ww[in_range],
                minlength=bone_count * WEIGHT_HIST_BINS)
        if (~in_range).any():
            far_sum += np.bincount(wb[~in_range], weights=ww[~in_range],
                                   minlength=bone_count)

        if do_envelope:
            world_pts = coords_world[wv]
            origin = head_w[wb]
            delta = segment[wb]
            seg_len = length_w[wb]
            rel = world_pts - origin
            valid = seg_len > 1e-12
            t = np.zeros_like(seg_len)
            np.divide((rel * delta).sum(axis=1), seg_len * seg_len,
                      out=t, where=valid)
            np.clip(t, 0.0, 1.0, out=t)
            offset = rel - t[:, None] * delta
            distance = np.sqrt((offset * offset).sum(axis=1))
            if not valid.all():
                distance[~valid] = np.sqrt(
                    (rel[~valid] * rel[~valid]).sum(axis=1))
            radius_sum += np.bincount(wb, weights=distance * ww,
                                      minlength=bone_count)
            radius_weight += np.bincount(wb, weights=ww,
                                         minlength=bone_count)

    for i, name in enumerate(names):
        feature = features[name]
        if weight_sum[i] > 0.0:
            feature.weight_sum += float(weight_sum[i])
            feature.weight_centroid = Vector(centroid_sum[i].tolist())
            row = hist_sum[i * WEIGHT_HIST_BINS:(i + 1) * WEIGHT_HIST_BINS]
            target = feature.weight_hist
            for k in range(WEIGHT_HIST_BINS):
                target[k] += float(row[k])
            feature.weight_far += float(far_sum[i])
        if radius_weight[i] > 1e-9:
            feature.radius_sum += float(radius_sum[i])
            feature.radius_weight += float(radius_weight[i])
    # 包络半径按身高归一（与原实现一致：只在有数据时归一）
    if do_envelope:
        for feature in features.values():
            if feature.radius_weight > 1e-9:
                feature.radius_sum /= envelope_span

    vcount = {}
    bounds = {}
    anchor = {}
    for i, name in enumerate(names):
        if vcount_arr[i] > 0:
            vcount[name] = int(vcount_arr[i])
            base = i * 3
            bounds[name] = [float(bounds_lo[base + axis]) for axis in range(3)]
            bounds[name] += [float(bounds_hi[base + axis])
                             for axis in range(3)]
        if owned_count[i] > 0:
            count = int(owned_count[i])
            anchor[name] = tuple(float(owned_sum[i, axis]) / count
                                 for axis in range(3))
    # 全部网格都被判成外来物 → 判据对这套骨架不适用（骨架包围盒退化到
    # 无法当参照物）。退回不过滤重跑一遍，宁可放过不可错杀；上一趟所有
    # 统计都被 continue 跳过，没有往 features 写任何东西，重跑是干净的。
    if spatial_check and seam_meshes and not used_meshes:
        return _collect_skin_data(armature, features, z_min, span, up_axis,
                                  spatial_check=False)
    return vcount, adj, anchor, bounds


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


def _precollect_weight_sums(armature, bones):
    """轻量预扫描：只统计每根骨的蒙皮权重总和，供身高标定使用。

    与完整 `_collect_skin_data` 用同一批网格（绑定网格 + 顶点组撞名
    的未绑定网格），但只读顶点组索引与权重，不做坐标变换、接缝、
    包络与直方图——那些都需要 span，而 span 正是本函数要帮着定准的。

    返回 {骨名: 权重和}。没有蒙皮时返回空表，此时身高标定退回原判据。
    """
    names = [b.name for b in bones]
    name_index = {name: i for i, name in enumerate(names)}
    sums = [0.0] * len(names)
    bound = _bound_meshes(armature)
    meshes = list(bound) + [m for m in _unbound_skin_meshes(name_index)
                            if m not in bound]
    for mesh_obj in meshes:
        mesh = mesh_obj.data
        if not mesh.vertices or not mesh_obj.vertex_groups:
            continue
        lookup = np.full(len(mesh_obj.vertex_groups), -1, dtype=np.int64)
        for idx, group in enumerate(mesh_obj.vertex_groups):
            hit = name_index.get(group.name)
            if hit is not None:
                lookup[idx] = hit
        if not (lookup >= 0).any():
            continue
        _vids, gids, weights = _flat_vertex_groups(mesh)
        mapped = lookup[np.clip(gids, 0, len(lookup) - 1)]
        ok = mapped >= 0
        if not ok.any():
            continue
        per_bone = np.bincount(mapped[ok], weights=weights[ok],
                               minlength=len(names))
        for i, value in enumerate(per_bone):
            sums[i] += float(value)
    return {name: weight for name, weight in zip(names, sums) if weight > 0}


# 身高标定用「带蒙皮权重的骨」界定身体范围，明显超出这个范围、又完全
# 不带权重的孤立骨视为挂点道具，不参与身高标定。
# 5% 身高是保守阈值：正常骨（含头顶呆毛、裙摆）都在带权重骨的范围内或
# 仅略微超出；只有 rig-properties 这类属性骨才远离身体（实测超出 35%）。
_HEIGHT_OUTLIER_MARGIN = 0.05


def _exclude_weightless_height_props(bones, up_axis, weight_sums):
    """身高标定前排除身体范围外的零权重挂点骨，避免 span 被撑大。

    Rigify 的 `rig-properties` 是一根零权重属性骨，挂在根控制器下、
    位置在头顶上方（实测 10.79 而带权重的身体顶只有 7.99）。若拿它
    标定身高，所有归一化高度被压低 ~26%，头/肩/上半身的权重高度带
    覆盖率跌破阈值而被整列否决——四肢正常、中心骨全空。

    判据用**真实蒙皮权重**界定身体范围（几何猜测会误伤道具书这类
    合法小骨架）：
      ① 先算出所有带权重骨在高度轴上的 min/max = 身体范围；
      ② 骨的高度超出身体范围至少 5% 身高（明显脱离身体，而非刚好
         在边界外的脚趾/发梢）；
      ③ 自身无蒙皮权重。

    只有「明显超出身体范围 + 零权重」两条同时满足才排除。全身无蒙皮
    （纯 rig / 单元测试）时 weight_sums 为空，直接返回原列表。
    """
    if len(bones) < 12 or not weight_sums:
        return bones
    weighted = [b.head_local[up_axis] for b in bones
                if weight_sums.get(b.name, 0.0) > 0]
    if not weighted:
        return bones
    body_lo, body_hi = min(weighted), max(weighted)
    margin = (body_hi - body_lo) * _HEIGHT_OUTLIER_MARGIN
    if margin <= 0:
        return bones
    threshold = body_hi + margin
    # ① 整棵子树零权重、且伸到身体顶部以上的**根子树**：整棵不参与标定。
    #
    # 这类是独立挂点/装饰骨架（飘在头顶的花枝、法球、武器挂点）。只排
    # 最高一根不够——第二、第三根仍能撑大 span：踏雪寻梅的 Recall_* 花枝
    # 从原点一路伸到身体顶上方 65%（头顶 3.63 vs 带权重头顶 2.18），
    # 排掉最高一根后 span 仍是 3.57 而非 2.24，全身 z_pct 被压低到 60%，
    # 首/頭/上半身/下半身的权重高度带整列被否决。
    #
    # 只认「根子树」：DAZ Genesis 8 的眉毛/眼睛/发梢等零权重骨挂在
    # 带权重的 Head 下面，不是根；批量排除会把它们算丢，span 基准偏移。
    children = {b.name: [] for b in bones}
    roots = []
    for bone in bones:
        parent = bone.parent.name if bone.parent else None
        if parent in children:
            children[parent].append(bone.name)
        else:
            roots.append(bone.name)
    by_name = {b.name: b for b in bones}
    order = []
    stack = list(roots)
    while stack:
        name = stack.pop()
        order.append(name)
        stack.extend(children[name])
    subtree_weight = {}
    subtree_top = {}
    for name in reversed(order):
        total = max(0.0, float(weight_sums.get(name, 0.0) or 0.0))
        top = by_name[name].head_local[up_axis]
        for child in children[name]:
            total += subtree_weight[child]
            top = max(top, subtree_top[child])
        subtree_weight[name] = total
        subtree_top[name] = top
    drop = set()
    for name in roots:
        if subtree_weight[name] <= 0.0 and subtree_top[name] > threshold:
            drop.update(_subtree_names(children, name))
    # ② 兜底：仍留在范围内的最高零权重骨（如挂在带权重骨下的高挂点），
    # 只排最高一根。为什么不排底部：脚下的根骨（Dummy_Root / Bip001
    # 的 root）与脚趾末端常常零权重但在身体范围内或略低，排掉它们会把
    # z_min 抬高，全身归一化全错（实测 WhiteSnow 主骨架 35/35 → 35/31）。
    above = [b for b in bones
             if b.name not in drop
             and b.head_local[up_axis] > threshold
             and weight_sums.get(b.name, 0.0) <= 0]
    if above:
        top = max(above, key=lambda b: b.head_local[up_axis])
        drop.add(top.name)
    if not drop:
        return bones
    kept = [b for b in bones if b.name not in drop]
    return kept if len(kept) >= 12 else bones


def _subtree_names(children, root):
    """子树内全部骨名（含根）。"""
    names = [root]
    seen = {root}
    index = 0
    while index < len(names):
        for child in children.get(names[index], ()):
            if child not in seen:
                seen.add(child)
                names.append(child)
        index += 1
    return names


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
    # 身高标定排除身体范围外的零权重挂点骨（Rigify 的 rig-properties 等）：
    # 先轻量扫一遍顶点组拿蒙皮权重（只需组索引与权重，不需要 span），
    # 用它界定身体范围再定 span。必须在 up_axis 确定之后做。
    # 只影响 span/z_min 的标定，不删 bone、不影响 features 与后续求解。
    weight_sums = _precollect_weight_sums(armature, frame_bones)
    frame_bones = _exclude_weightless_height_props(
        frame_bones, up_axis, weight_sums)
    up_values = [b.head_local[up_axis] for b in frame_bones]
    z_min, z_max = min(up_values), max(up_values)
    span = z_max - z_min

    features = {}
    for bone in bones:
        features[bone.name] = BoneFeature(
            bone, depth_map[bone.name], max_depth, z_min, span, up_axis)

    # 权重统计、蒙皮接缝、包络半径合成一趟顶点遍历（见 _collect_skin_data）。
    # 蒙皮接缝是手指推断的主证据；没绑网格时清空，让推断退回纯几何判据。
    vcount, adj, anchor, bounds = _collect_skin_data(
        armature, features, z_min, span, up_axis)
    if vcount:
        detect.set_skin_seams(features, vcount, adj, anchor, bounds)
    else:
        detect.clear_skin_seams()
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
