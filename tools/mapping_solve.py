"""约束求解：链校验、镜像误差、回溯搜索与求解主流程。

从 mapping_core.py 拆出（2026-11-29）。依赖其余三个映射子模块。
"""
import json
import math
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher
try:
    from .mapping_common import (
    CENTER_HEIGHT_CHAINS,
    CHAIN_PAIRS,
    CONFIDENCE_THRESHOLD,
    DERIVED_THRESHOLD,
    FILL_BONUS,
    MAX_CANDIDATES,
    MAX_SEARCH_NODES,
    MIN_CANDIDATE_SCORE,
    MIRROR_TOLERANCE,
    NO_AUTO_MATCH_FIELDS,
    SPARE_CANDIDATE_SCORE,
    TOPO_MAX,
    _CHAIN_INDEX,
    _FINGER_FIELD_SET,
    _trim_caches,
    center_bone_rank,
    field_bonus,
    field_label,
    finger_segment,
    load_preset_stats,
    priority_tier,
    solve_stage_rank,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_common import (
    CENTER_HEIGHT_CHAINS,
    CHAIN_PAIRS,
    CONFIDENCE_THRESHOLD,
    DERIVED_THRESHOLD,
    FILL_BONUS,
    MAX_CANDIDATES,
    MAX_SEARCH_NODES,
    MIN_CANDIDATE_SCORE,
    MIRROR_TOLERANCE,
    NO_AUTO_MATCH_FIELDS,
    SPARE_CANDIDATE_SCORE,
    TOPO_MAX,
    _CHAIN_INDEX,
    _FINGER_FIELD_SET,
    _trim_caches,
    center_bone_rank,
    field_bonus,
    field_label,
    finger_segment,
    load_preset_stats,
    priority_tier,
    solve_stage_rank,
)

try:
    from .mapping_detect import (
    POSTURE_UNKNOWN,
    SKELETON_HUMANOID,
    SKELETON_NON_HUMANOID,
    _compute_arm_domains,
    _compute_limb_domains,
    _find_palm_bones,
    _named_side_pairs,
    classify_skeleton,
    detect_five_lines,
    detect_left_positive,
    detect_midline,
    detect_posture,
    detect_spine_chain,
    detect_symmetry,
    infer_finger_roles,
    parse_body_plan,
    fit_regions_unified,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_detect import (
    POSTURE_UNKNOWN,
    SKELETON_HUMANOID,
    SKELETON_NON_HUMANOID,
    _compute_arm_domains,
    _compute_limb_domains,
    _find_palm_bones,
    _named_side_pairs,
    classify_skeleton,
    detect_five_lines,
    detect_left_positive,
    detect_midline,
    detect_posture,
    detect_spine_chain,
    detect_symmetry,
    infer_finger_roles,
    parse_body_plan,
    fit_regions_unified,
)

try:
    from .mapping_score import (
    _has_limb_semantics,
    score_candidate,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_score import (
    _has_limb_semantics,
    score_candidate,
)



# ---------------------------------------------------------------- 约束

def _is_ancestor(features, ancestor_name, descendant_name):
    if ancestor_name == descendant_name:
        return True
    current = features[descendant_name].parent
    while current:
        if current == ancestor_name:
            return True
        current = features[current].parent if current in features else None
    return False



def height_order_ok(field, bone, assignments, features, ctx):
    """中心骨的高度序是否成立：上侧字段的骨必须高于下侧字段的骨。

    这是独立于名称的几何证据——命名混乱的骨架也能靠位置定位。
    """
    up_axis = ctx.get("up_axis", 2)
    span = ctx.get("span") or 0.0
    # 容差：骨架很扁或两骨几乎同高时不算违反
    tolerance = span * 0.01 if span > 0 else 0.0
    here = features.get(bone)
    if here is None:
        return True
    for lower_field, upper_field in CENTER_HEIGHT_CHAINS:
        if field == upper_field and lower_field in assignments:
            other = features.get(assignments[lower_field]["bone"])
            if other is None:
                continue
            if here.head[up_axis] <= other.head[up_axis] + tolerance:
                return False
        elif field == lower_field and upper_field in assignments:
            other = features.get(assignments[upper_field]["bone"])
            if other is None:
                continue
            if here.head[up_axis] >= other.head[up_axis] - tolerance:
                return False
    return True



def chain_ok(field, bone, assignments, features, ctx=None):
    """字段候选是否满足拓扑与高度序约束。

    按字段预索引约束（_CHAIN_INDEX），只检查与该字段相关的几条，
    不遍历整张 CHAIN_PAIRS——回溯每个搜索节点都要调这里，
    约束表从 19 条涨到 39 条后，全表遍历会让大骨架（DNF 715 骨）
    提前撞上 MAX_SEARCH_NODES 搜索上限而退化。
    """
    for as_parent, other_field in _CHAIN_INDEX.get(field, ()):
        entry = assignments.get(other_field)
        if entry is None:
            continue
        other_bone = entry["bone"]
        if as_parent:
            # field 是父：bone 必须是 other 的祖先
            if not _is_ancestor(features, bone, other_bone):
                return False
        else:
            # field 是子：bone 必须挂在 other 之下
            if not _is_ancestor(features, other_bone, bone):
                return False
    if ctx is not None and not height_order_ok(field, bone, assignments,
                                              features, ctx):
        return False
    return True



def mirror_error(field, bone, assignments, features, ctx):
    """返回左右骨相对身高镜像误差；无对侧或无需配对时返回 0。"""
    if field.startswith("left_"):
        pair = "right_" + field[len("left_"):]
    elif field.startswith("right_"):
        pair = "left_" + field[len("right_"):]
    else:
        return 0.0
    if pair not in assignments:
        return 0.0
    other = assignments[pair]["bone"]
    if bone not in features or other not in features:
        return 0.0
    a, b = features[bone].head, features[other].head
    span = ctx["span"]
    if span <= 0:
        return 1.0
    axis = ctx["side_axis"]
    # 左右轴反向误差是主判据，其余两轴的一致性只作半权修正，
    # 避免三轴平均把「同侧误配」稀释到阈值以下。镜像基准取中轴，
    # 而不是世界原点——骨架整体偏移时按原点算会把两侧都算成误差。
    mid = ctx.get("midline") or 0.0
    error = abs((a[axis] - mid) + (b[axis] - mid))
    for other_axis in range(3):
        if other_axis != axis:
            error += 0.5 * abs(a[other_axis] - b[other_axis])
    return error / span



def _descendants(features, root_name):
    result = []
    stack = [c for c in features[root_name].children if c in features]
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(c for c in features[current].children if c in features)
    return result



# ---------------------------------------------------------------- 求解

def _solve_backtrack(candidates, field_order, features, ctx):
    """DFS，目标 = 总分 + 字段奖励 + 优先级奖励（可补全字段为低优先级）。"""
    # 求解顺序：先按解剖层级「从中心到末端」推进（中心 → 躯干 → 上肢
    # → 手/手指 → 下肢 → 脚），同层级内再按候选分从高到低。
    #
    # 层级顺序的意义：
    #   - 中心骨先定，不会被四肢字段抢走；
    #   - 上肢先于手/手指，臂骨不会被手指字段误认（手指骨细长、
    #     数量多，若先挑骨容易抢走臂骨）；
    #   - 父字段先于子字段，chain_ok 的父子约束才能生效
    #     （手首先于手指、上半身先于上半身2）。
    def sort_key(field):
        segment = finger_segment(field)
        return (
            # 核心骨（面板带 * 的 MMD 必需骨）**跨层级**优先拿候选骨。
            # 必须放在层级之前：只做「同层内优先」不够——扩展骨
            # （センター/グルーブ/腰/下半身）在 center/torso 层，
            # 比 足*/ひざ* 的 leg 层先处理，会抢先挑走大腿小腿，
            # 结果核心骨空着、扩展骨填上了（实测 mixamorig 骨架）。
            priority_tier(field),
            # 再按解剖层级「从中心到末端」
            solve_stage_rank(field),
            # 中心骨链内按解剖顺序（自下而上），父字段先于子字段，
            # 高度序约束才能在子字段判定时生效
            center_bone_rank(field),
            # 手指层内按节号递增：先根部落位，再向末端推算
            segment if segment is not None else 0,
            -max((c["score"] for c in candidates.get(field, [])),
                 default=0.0),
            len(candidates.get(field, [])))

    order = sorted(field_order, key=sort_key)
    # 没有候选的字段一点分都拿不到（DFS 里根本不会给它赋值），
    # 不能计入上界。否则上界虚高：一个空字段白送 FILL_BONUS(0.15)
    # + field_bonus(核心骨 0.12)，60 个字段就是 11 分，
    # 而最优解通常只有 10~20 分 —— 剪枝条件 total+remaining<=best
    # 永远不成立，退化成全树遍历。实测仅 10 根骨的服装骨架
    # （DashBikini_Bottom）也会跑满 200k 节点上限。
    # 顺带把空字段剔出 order：它们无论如何都填不上，留在搜索路径上
    # 只是白白增加 2^空字段数 的节点深度。
    order = [f for f in order if candidates.get(f)]
    count = len(order)
    gains = []
    for field in order:
        best = max(c["score"] for c in candidates[field])
        gains.append(best + FILL_BONUS + field_bonus(field))

    # 上界不能逐字段求和：同一根骨只能分给一个字段。若剩余 L 个字段
    # 的候选骨并集只有 U 根（L > U），实际最多填 U 个字段。
    # 服装/头发这类骨架常是十几个字段抢三五根骨（Flex_Bra 16 骨、
    # Nyao Tail 23 骨），简单求和得上界 15 分而最优解只有 4 分，
    # 虚高 4 倍 → 剪枝永不触发，200k 节点跑满。
    remaining = [0.0] * (count + 1)
    suffix_bones = [frozenset()] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix_bones[index] = (
            suffix_bones[index + 1]
            | frozenset(c["bone"] for c in candidates[order[index]]))
        pool = sorted(gains[index:], reverse=True)
        capacity = min(len(pool), len(suffix_bones[index]))
        remaining[index] = sum(pool[:capacity])

    # 先按同一顺序求一个贪心解当保底下界：搜索被节点上限截断时也有结果，
    # 且强下界能让后续剪枝提前生效。
    greedy = {}
    greedy_used = set()
    for field in order:
        for candidate in candidates.get(field, []):
            bone = candidate["bone"]
            if bone in greedy_used:
                continue
            if not chain_ok(field, bone, greedy, features, ctx):
                continue
            # 镜像约束只对左右对称的骨架生效：非对称骨架（举单手、
            # 侧身等）的左右对应骨本就不该对称，硬否决会错杀正确配对。
            if (ctx.get("symmetric", True)
                    and mirror_error(field, bone, greedy, features, ctx)
                    > MIRROR_TOLERANCE):
                continue
            greedy[field] = candidate
            greedy_used.add(bone)
            break
    best_value = sum(c["score"] + FILL_BONUS + field_bonus(f)
                     for f, c in greedy.items())
    best_assignment = dict(greedy)
    nodes = [0]

    def dfs(index, assignments, used, total):
        nonlocal best_value, best_assignment
        nodes[0] += 1
        if nodes[0] > MAX_SEARCH_NODES:
            return
        if total + remaining[index] <= best_value:
            return
        if index == len(order):
            if total > best_value:
                best_value = total
                best_assignment.clear()
                best_assignment.update(assignments)
            return

        field = order[index]
        gain = FILL_BONUS + field_bonus(field)
        for candidate in candidates.get(field, []):
            bone = candidate["bone"]
            if bone in used:
                continue
            if not chain_ok(field, bone, assignments, features, ctx):
                continue
            if (ctx.get("symmetric", True)
                    and mirror_error(field, bone, assignments, features, ctx)
                    > MIRROR_TOLERANCE):
                continue
            assignments[field] = candidate
            used.add(bone)
            dfs(index + 1, assignments, used, total + candidate["score"] + gain)
            del assignments[field]
            used.remove(bone)
        dfs(index + 1, assignments, used, total)  # 允许留空

    dfs(0, {}, set(), 0.0)
    return best_assignment, nodes[0]



def _refine_center_by_height(assignments, candidates, features, ctx):
    """用相对位置校正中心骨：高度序不成立时按位置重新指派。

    解剖依据（与名称无关）：躯干自下而上——下半身 → 上半身 →
    上半身2 → 首 → 頭；上半身一定在下半身上方。

    名称匹配失败或错配时，靠这套相对位置关系仍能把中心骨摆对。
    """
    up_axis = ctx.get("up_axis", 2)
    span = ctx.get("span") or 0.0
    tolerance = span * 0.01 if span > 0 else 0.0

    def height_of(field):
        candidate = assignments.get(field)
        if candidate is None:
            return None
        feature = features.get(candidate["bone"])
        return feature.head[up_axis] if feature is not None else None

    changed = True
    rounds = 0
    while changed and rounds < len(CENTER_HEIGHT_CHAINS):
        changed = False
        rounds += 1
        for lower_field, upper_field in CENTER_HEIGHT_CHAINS:
            lower_h = height_of(lower_field)
            upper_h = height_of(upper_field)
            if lower_h is None or upper_h is None:
                continue
            if lower_h < upper_h - tolerance:
                continue  # 高度序成立
            # 违反：把较高那个字段改指到更高的候选骨
            for field, other_field in ((upper_field, lower_field),
                                       (lower_field, upper_field)):
                pool = candidates.get(field) or []
                best = None
                for candidate in pool:
                    feature = features.get(candidate["bone"])
                    if feature is None:
                        continue
                    if field == upper_field:
                        if feature.head[up_axis] <= lower_h + tolerance:
                            continue
                    else:
                        if feature.head[up_axis] >= upper_h - tolerance:
                            continue
                    if best is None or candidate["score"] > best["score"]:
                        best = candidate
                if best is not None:
                    assignments[field] = best
                    changed = True
                    break



# 躯干语义关键词：主链上的过渡骨（脊柱/胸腔）常含这些词，
# 而马尾、牙齿、挂件等辅助骨不含。
_TORSO_SEMANTIC_TOKENS = ("spine", "chest", "torso", "ribcage", "sternum",
                           "body", "上半身", "胸", "背", "spine")



def _is_torso_semantic(bone_name):
    """骨名是否带躯干语义（脊柱/胸腔类过渡骨）。"""
    lower = bone_name.lower()
    return any(token in lower for token in _TORSO_SEMANTIC_TOKENS)



def _post_complete(assignments, candidates, field_order, features, ctx):
    """回溯后的确定性补全：主链、上半身链、胸部父骨。"""
    used = {c["bone"] for c in assignments.values()}

    for parent_field, child_field in CHAIN_PAIRS:
        if child_field in assignments or parent_field not in assignments:
            continue
        if child_field.startswith("upper_body"):
            continue
        parent_bone = assignments[parent_field]["bone"]
        best = None
        for bone_name in _descendants(features, parent_bone):
            if bone_name in used:
                continue
            candidate = score_candidate(child_field, features[bone_name], features, ctx)
            if (not candidate or candidate["score"] < CONFIDENCE_THRESHOLD
                    or not chain_ok(child_field, bone_name, assignments, features, ctx)):
                continue
            if best is None or candidate["score"] > best["score"]:
                best = candidate
        if best:
            assignments[child_field] = best
            used.add(best["bone"])

    if "upper_body_bone" in assignments and "neck_bone" in assignments:
        upper_name = assignments["upper_body_bone"]["bone"]
        neck_name = assignments["neck_bone"]["bone"]
        chain = []
        current = features[neck_name].parent
        while current:
            if current == upper_name:
                break
            chain.append(current)
            current = features[current].parent if current in features else None
        chain.reverse()
        # 中间链里挑出「躯干语义」的骨（Spine/Chest/上半身 等），
        # 排除马尾、牙齿、挂件这类挂在同一区间的辅助骨。
        preferred = [b for b in chain
                     if _is_torso_semantic(b)]
        fallback = [b for b in chain if b not in preferred]
        ordered_chain = preferred + fallback
        for index, field in enumerate(("upper_body2_bone", "upper_body3_bone",
                                       "upper_body4_bone", "upper_body5_bone")):
            if index >= len(ordered_chain):
                break
            bone_name = ordered_chain[index]
            if field in assignments or bone_name in used:
                continue
            candidate = score_candidate(field, features[bone_name], features, ctx)
            if candidate is None:
                continue
            # 推导不依赖打分门槛：骨在主链上就是依据。分数只用于
            # 决定是否高置信显示。
            candidate["derived"] = "upper_body_chain"
            if candidate["score"] < CONFIDENCE_THRESHOLD:
                candidate["low_confidence"] = True
            assignments[field] = candidate
            used.add(bone_name)

    # 胸親父级不再自动填写：它始终留空、不占骨（面板控件保留，供手填）。

    # 最后用相对位置校正中心骨的高度序
    try:
        _refine_center_by_height(assignments, candidates, features, ctx)
    except Exception:
        pass



def _demote_center(assignments, features, ctx):
    """センター 的落点修正：骨盆骨归下半身，且不能落在上半身之上。

    MMD 的 センター 是躯干控制器的根，解剖上在骨盆、是 上半身 的祖先。
    实测两套骨架的争抢结果相反——Mixamo 下半身=Hips、センター 空，
    TestMiku センター=Hips、下半身 空。这里显式固定「下半身优先」，
    控制器让位后留空并提示，由用户手填。

    返回被让位的 (field, reason)；没有改动时返回 None。
    """
    center = assignments.get("center_bone")
    if center is None:
        return None
    bone = center["bone"]
    feature = features.get(bone)
    if feature is None:
        return None
    if "lower_body_bone" not in assignments:
        candidate = score_candidate("lower_body_bone", feature, features, ctx)
        if (candidate is not None
                and chain_ok("lower_body_bone", bone, assignments, features, ctx)):
            assignments["lower_body_bone"] = candidate
            assignments.pop("center_bone", None)
            return ("center_bone", "让位给下半身（骨盆骨归下半身）")
    upper = assignments.get("upper_body_bone")
    if upper is not None and _is_ancestor(features, upper["bone"], bone):
        assignments.pop("center_bone", None)
        return ("center_bone", "落点在上半身之上，不适合作为センター")
    return None



def explain_missing(field, candidates, assignments, features, ctx):
    """说明一个高分字段为何未入选，替换笼统的「占用或约束冲突」。"""
    field_candidates = candidates.get(field, [])
    if not field_candidates:
        return "无有效候选"
    top = field_candidates[0]
    bone = top["bone"]
    owner = next((f for f, c in assignments.items() if c["bone"] == bone), None)
    if owner:
        return f"候选 {field_label(bone)} 已被 {field_label(owner)} 占用"
    if not chain_ok(field, bone, assignments, features, ctx):
        return "主链父子约束冲突"
    if ctx.get("symmetric", True):
        error = mirror_error(field, bone, assignments, features, ctx)
        if error > MIRROR_TOLERANCE:
            return f"左右镜像误差 {error:.2f} 超限"
    return "回溯搜索中未入选"



# 缺独立上臂骨时补出上臂的得分：直接父骨是小臂，这是拓扑事实，
# 只略低于小臂自身的置信度，避免被面板当成猜测标红。
UPPER_ARM_DERIVED_PENALTY = 0.10



def _repair_upper_arm_chain(assignments, features, ctx):
    """小臂缺少上臂父级时，把「肩字段吞掉的那根骨」还给上臂。

    XPS 一类骨架没有独立上臂：肩部只有 shoulder1（锁骨）和 shoulder2，
    shoulder2 的尾部直接接到 elbow（小臂）。映射会把 shoulder2 当成肩，
    上臂字段留空，重建阶段因缺左腕/右腕直接拒绝。

    判据是拓扑而非名字：小臂骨的直接父骨若明显偏离中轴，就是上臂。
    它若同时被同侧肩字段占用，把肩字段上移到它的父骨（锁骨）；父骨
    不存在或贴着中轴时清空肩字段，交给重建阶段补一根标准肩骨。
    """
    side_axis = ctx.get("side_axis", 0)
    midline = ctx.get("midline") or 0.0
    span = ctx.get("span") or 0.0
    changed = []
    for side in ("left", "right"):
        upper_field = f"{side}_upper_arm_bone"
        lower_field = f"{side}_lower_arm_bone"
        shoulder_field = f"{side}_shoulder_bone"
        if upper_field in assignments or lower_field not in assignments:
            continue
        lower = features.get(assignments[lower_field]["bone"])
        if lower is None or lower.parent not in features:
            continue
        arm = features[lower.parent]
        if span > 0 and abs(arm.head[side_axis] - midline) < span * 0.02:
            continue
        holder = next((field for field, entry in assignments.items()
                       if entry["bone"] == arm.name and field != shoulder_field),
                      None)
        if holder is not None:
            continue
        source = assignments[lower_field]
        assignments[upper_field] = {
            "bone": arm.name,
            "score": max(0.60, source.get("score", 0.0) - UPPER_ARM_DERIVED_PENALTY),
            "parts": {"name": 0.0, "topology": TOPO_MAX, "side": 0.0,
                      "height": 0.0, "direction": 0.0, "weight": 0.0},
            "reason": "骨架缺独立上臂骨，取小臂的直接父骨作为上臂",
            "derived": True,
        }
        changed.append((upper_field, arm.name))
        entry = assignments.get(shoulder_field)
        if entry is None or entry["bone"] != arm.name:
            continue
        parent = features.get(arm.parent)
        parent_ok = (parent is not None and span > 0
                     and abs(parent.head[side_axis] - midline) >= span * 0.01)
        moved = score_candidate(shoulder_field, parent, features, ctx) if parent_ok else None
        if moved is None and parent_ok:
            # 回溯能选中同侧锁骨，权重门槛却可能因该骨无蒙皮而否决
            # （Motoko 左锁骨实测）。名称明确是锁骨/肩时仍上移，避免
            # 左右一侧有肩、另一侧靠重建补出的不对称。
            lower_name = parent.name.lower()
            if any(token in lower_name for token in
                   ("clavicle", "shoulder", "collarbone", "锁骨", "肩")):
                moved = {
                    "bone": parent.name,
                    "score": max(0.60, entry.get("score", 0.0) - UPPER_ARM_DERIVED_PENALTY),
                    "parts": {"name": 0.0, "topology": TOPO_MAX, "side": 0.0,
                              "height": 0.0, "direction": 0.0, "weight": 0.0},
                    "reason": "取上臂骨的父骨作为肩（锁骨）",
                    "derived": True,
                }
        if moved is not None:
            taken = any(field != shoulder_field and item["bone"] == moved["bone"]
                        for field, item in assignments.items())
            if taken:
                moved = None
        if moved is not None:
            assignments[shoulder_field] = moved
        else:
            assignments.pop(shoulder_field, None)
    return changed




# 相对高度约束：第一个字段必须不高于第二个字段（沿身体向上）。
# 用比较法而不是绝对高度带——「下半身不能比上半身高、大腿不能比小腿高」
# 是任何体型都成立的结构事实，固定高度区间则要逐模型调刻度。
HEIGHT_ORDER_PAIRS = (
    ("lower_body_bone", "upper_body_bone"),
    ("upper_body_bone", "neck_bone"),
    ("neck_bone", "head_bone"),
) + tuple(
    (side + "_calf_bone", side + "_thigh_bone") for side in ("left", "right")
) + tuple(
    (side + "_foot_bone", side + "_calf_bone") for side in ("left", "right")
) + tuple(
    (side + "_toe_bone", side + "_foot_bone") for side in ("left", "right")
)

HEIGHT_ORDER_TOLERANCE = 0.02

# 左右成对字段：同一解剖部位左右两侧的高度必须基本一致。一侧明显更高，
# 说明那一侧拿到了别的骨（肩拿去当腕之类），比较后弃掉分低的一侧。
SIDE_PAIRS = tuple(
    ("left_" + stem, "right_" + stem)
    for stem in ("shoulder_bone", "upper_arm_bone", "lower_arm_bone",
                 "hand_bone", "thigh_bone", "calf_bone", "foot_bone",
                 "toe_bone", "eye_bone", "chest_bone")
)
SIDE_HEIGHT_TOLERANCE = 0.05

_MIRROR_TOKENS = (("left", "right"), ("_l_", "_r_"), ("_l", "_r"),
                  ("l_", "r_"), ("左", "右"), ("l.", "r."))


def _swap_side_chunk(chunk, right_token):
    """按原骨名的大小写风格改写左右记号：_L_ -> _R_、_l_ -> _r_、Left -> Right。"""
    result = []
    for index, char in enumerate(right_token):
        source = chunk[index] if index < len(chunk) else "a"
        result.append(char.upper() if source.isupper() else char.lower())
    return "".join(result)


def mirror_bone_name(name):
    """把骨名里的左右记号翻转，用于「右侧应当等于左侧的镜像」。"""
    lowered = name.lower()
    candidates = []
    for left, right in _MIRROR_TOKENS:
        index = lowered.find(left)
        if index < 0:
            continue
        chunk = name[index:index + len(left)]
        candidates.append(name[:index]
                          + _swap_side_chunk(chunk, right)
                          + name[index + len(left):])
    return candidates


def _lookup_bone(features, name):
    """按骨名查特征，查不到再做一次不区分大小写的匹配。"""
    feature = features.get(name)
    if feature is not None:
        return feature
    lowered = name.lower()
    for key, value in features.items():
        if key.lower() == lowered:
            return value
    return None


def _mirror_for(feature, features, ctx):
    """找与 feature 左右对称的同名骨（高度接近、侧向坐标反号）。"""
    side_axis = ctx.get("side_axis", 0)
    up_axis = ctx.get("up_axis", 2)
    for candidate_name in mirror_bone_name(feature.name):
        if candidate_name == feature.name:
            continue
        candidate = _lookup_bone(features, candidate_name)
        if candidate is None:
            continue
        if abs(candidate.head[up_axis] - feature.head[up_axis]) > SIDE_HEIGHT_TOLERANCE:
            continue
        if candidate.head[side_axis] * feature.head[side_axis] >= 0:
            continue
        return candidate
    return None


def _enforce_side_height(assignments, features, ctx, low_conf, reported):
    """左右同名字段高度必须一致：不一致时用对侧骨的镜像补齐/替换。

    只凭分数判断左右各选各的，很容易一侧拿到眼骨、另一侧拿到马尾骨
    （ElfGirl 实测：right_eye 比 left_eye 低 0.277 身高）。左右同名字段
    高度必须一致，所以以分高的一侧为准，用它的镜像骨修正另一侧。
    """
    up_axis = ctx.get("up_axis", 2)
    changed = 0
    for left_field, right_field in SIDE_PAIRS:
        left = assignments.get(left_field)
        right = assignments.get(right_field)
        if not left or not right:
            continue
        left_bone = features.get(left["bone"])
        right_bone = features.get(right["bone"])
        if left_bone is None or right_bone is None:
            continue
        delta = abs(left_bone.head[up_axis] - right_bone.head[up_axis])
        if delta <= SIDE_HEIGHT_TOLERANCE:
            continue
        keep, drop_field, drop_item = ((left, right_field, right)
                                       if left.get("score", 0.0) > right.get("score", 0.0)
                                       else (right, left_field, left))
        keep_bone = features.get(keep["bone"])
        mirror = _mirror_for(keep_bone, features, ctx) if keep_bone else None
        if mirror is not None:
            assignments[drop_field] = {
                "bone": mirror.name,
                "score": max(0.55, keep.get("score", 0.0) - 0.10),
                "parts": dict(keep.get("parts") or {}),
                "reason": "左右对称推导：取 %s 的镜像骨（原候选高度不一致）"
                          % keep["bone"],
                "derived": "side_mirror",
            }
            if drop_field not in reported:
                reported.add(drop_field)
                low_conf.append((drop_field, 0.0,
                                 "原候选与对侧差 %.3f 身高，已改为镜像骨 %s"
                                 % (delta, mirror.name)))
        else:
            assignments.pop(drop_field, None)
            if drop_field not in reported:
                reported.add(drop_field)
                low_conf.append((drop_field, 0.0,
                                 "左右高度不一致（差 %.3f 身高），已弃用" % delta))
        changed += 1
    return changed


def _enforce_height_order(assignments, features, ctx, low_conf, reported):
    """成对比较高度顺序：低处字段的骨高于上方字段的骨 → 弃掉分低的一方。"""
    up_axis = ctx.get("up_axis", 2)
    changed = 0
    for lower_field, higher_field in HEIGHT_ORDER_PAIRS:
        lower = assignments.get(lower_field)
        higher = assignments.get(higher_field)
        if not lower or not higher:
            continue
        lower_bone = features.get(lower["bone"])
        higher_bone = features.get(higher["bone"])
        if lower_bone is None or higher_bone is None:
            continue
        if (lower_bone.head[up_axis] <= higher_bone.head[up_axis]
                + HEIGHT_ORDER_TOLERANCE):
            continue
        drop_field = (lower_field if lower.get("score", 0.0) <= higher.get("score", 0.0)
                      else higher_field)
        assignments.pop(drop_field, None)
        if drop_field not in reported:
            reported.add(drop_field)
            low_conf.append((drop_field, 0.0,
                             "高度顺序冲突：%s 的骨比 %s 还高，已弃用"
                             % (lower_field, higher_field)))
        changed += 1
    return changed


def solve(field_order, features, span, diagonal, z_min, up_axis, side_axis,
          stats=None, preset_dir=None):
    """完整求解，返回 (assignments, low_conf, stats)。

    assignments 的每项含 score / parts / reason / derived 字段。
    """
    if not features:
        return {}, [], {}
    _trim_caches()
    if stats is None:
        stats = load_preset_stats(preset_dir) if preset_dir else load_preset_stats()
    ctx = _build_context(field_order, features, span, diagonal, z_min,
                         up_axis, side_axis, stats)
    candidates, best_scores, spare_candidates = _build_candidates(
        field_order, features, ctx)
    prefilled = _prefill_fingers(field_order, features, candidates, ctx)
    # 上半身2~5 不参与回溯（只走拓扑推导），避免抢走真实骨
    match_fields = [f for f in field_order if f not in NO_AUTO_MATCH_FIELDS]
    assignments, nodes = _solve_backtrack(candidates, match_fields, features,
                                          ctx)
    assignments = dict(assignments)
    # 预填的手指覆盖回溯结果（回溯可能给同一字段选了别的骨）
    for field, candidate in prefilled.items():
        bone = candidate["bone"]
        # 若回溯把这根骨分给了别的字段，把那个字段腾出来
        for other_field, other in list(assignments.items()):
            if other_field != field and other["bone"] == bone:
                assignments.pop(other_field)
        assignments[field] = candidate
    # センター 与 下半身/上半身 的从属关系（骨盆骨优先给下半身）
    demoted_center = _demote_center(assignments, features, ctx)
    _post_complete(assignments, candidates, field_order, features, ctx)

    low_conf = []
    reported = set()
    if demoted_center is not None:
        field, reason = demoted_center
        reported.add(field)
        low_conf.append((field, 0.0, reason))
    if ctx.get("symmetric", True):
        _enforce_mirror(field_order, assignments, features, ctx,
                        low_conf, reported)
    # 肩骨吞掉上臂的骨架（XPS shoulder2→elbow→wrist）在这里把上臂还回去，
    # 否则上臂字段留空，重建阶段会因缺左腕/右腕直接拒绝。
    try:
        _repair_upper_arm_chain(assignments, features, ctx)
    except Exception:
        pass
    # 成对高度顺序（比较法）：下半身不得高于上半身、首不得高于頭、大腿不得
    # 高于小腿……违反时弃掉分低的一条，而不是用绝对高度带卡候选。
    try:
        _enforce_height_order(assignments, features, ctx, low_conf, reported)
    except Exception:
        pass
    # 左右同名字段高度一致：比较左右两侧，弃掉明显更高/更低的那一侧
    try:
        _enforce_side_height(assignments, features, ctx, low_conf, reported)
    except Exception:
        pass

    # 低置信度的赋值照常保留（用户要求「填上 + 标红警告」），只是标记出来
    # 供面板高亮。原先这里是直接丢弃，字段留空交给用户手填。
    filled = _mark_low_confidence(assignments, low_conf)
    _fill_remaining(field_order, filled, low_conf, reported, candidates,
                    spare_candidates, features, ctx)
    result_stats = _build_stats(features, filled, low_conf, nodes, ctx)
    return filled, low_conf, result_stats


def _build_context(field_order, features, span, diagonal, z_min, up_axis,
                   side_axis, stats):
    """构建求解上下文：五线结构、对称性、中轴、体型、姿态与域划分。"""
    ctx = {
        "span": span, "diagonal": diagonal, "z_min": z_min,
        "up_axis": up_axis, "side_axis": side_axis, "stats": stats,
    }
    # 整套骨架是否有蒙皮数据：没有（纯 rig / 单元测试）时权重门槛失效
    ctx["has_skin_weights"] = any(f.weight_sum > 0 for f in features.values())

    # 五线结构：脊柱 + 两臂 + 两腿。中轴、左右、对称性和左右配对
    # 都从这份解析结果来，命名只在解析不出五线时兜底。
    try:
        five_lines = detect_five_lines(features, up_axis, side_axis)
    except Exception:
        five_lines = {"spine": [], "pairs": [], "score": 0, "midline": 0.0,
                      "error": 0.0, "symmetric": False}
    ctx["five_lines"] = five_lines

    # 骨架左右对称性：非对称骨架不能套用镜像约束，否则会错杀正确的
    # 左右配对（举单手、侧身等姿态下左右对应骨本就不该对称）。
    try:
        symmetric, symmetry_error = detect_symmetry(
            features, span, side_axis, up_axis)
    except Exception:
        symmetric, symmetry_error = True, 0.0
    ctx["symmetric"] = symmetric
    ctx["symmetry_error"] = symmetry_error
    # 骨架是否用了肢体语义命名：决定兜底候选是否必须带名称证据
    try:
        ctx["limb_semantics"] = _has_limb_semantics(features, stats)
    except Exception:
        ctx["limb_semantics"] = True
    # 身体中轴与脊柱主链：中心骨必须在脊柱上且贴近中轴
    try:
        ctx["midline"] = (five_lines["midline"]
                          if five_lines["spine"] and five_lines["score"] >= 2
                          else detect_midline(features, side_axis, up_axis))
        ctx["spine_chain"] = detect_spine_chain(features, up_axis)
    except Exception:
        ctx["midline"] = 0.0
        ctx["spine_chain"] = set()
    # 脊柱链同样要问一句「这份链里有带形变权的骨吗」。蒂法合并三套骨架后，
    # 链整条落在 Rigify 控制骨上（MCH-Spine_*/torso/Hair_*，权重全 0），真正
    # 的形变链 DEF-Hip→DEF-Spine_0x→DEF-Neck_01→DEF-Head 不在链里，于是
    # 唯一有权的頭骨 DEF-Head 被「不在脊柱链」挡下，頭字段整列空掉。
    ctx["spine_chain_trusted"] = any(
        features[name].weight_sum > 0
        for name in (ctx.get("spine_chain") or set()) if name in features)
    # 骨架体型：非人形骨架（尾巴/道具/毛发/单件服装）没有对应的解剖链，
    # 强行按 64 字段兜底填充只会得到「高分错配」，并把批量统计拉低到
    # 看不出真实变化（184 处链断裂里大部分落在这一类）。分类结果只用于
    # 决定「要不要硬填」，不影响人形骨架的任何判据。
    try:
        ctx["skeleton_kind"], ctx["skeleton_detail"] = classify_skeleton(
            features, span, side_axis, up_axis, ctx["spine_chain"])
    except Exception:
        ctx["skeleton_kind"], ctx["skeleton_detail"] = SKELETON_HUMANOID, ""
    # 姿态：骨架是否站立的 A/T-pose。只用于报告——坐姿/蹲姿下高度带与
    # 左右对称同时失效，此时填出来的结果没有任何可信度，应提示用户
    # 先摆正再转换，而不是让算法硬猜。
    try:
        ctx["posture"], ctx["posture_detail"] = detect_posture(
            features, span, up_axis, side_axis)
    except Exception:
        ctx["posture"], ctx["posture_detail"] = POSTURE_UNKNOWN, ""
    # 左侧落在侧轴的哪一侧：五线结构下固定为「正半轴 = 左」（X 符号），
    # 不再看命名（见 detect_left_positive）。
    try:
        ctx["left_positive"] = detect_left_positive(features, side_axis)
    except Exception:
        ctx["left_positive"] = True
    # 左右配对表：兜底填充时优先用「对侧已填骨的同名配对骨」——
    # 左右对称的骨在位置上互为镜像，这是比分数更硬的物理证据。
    # 配对来自五线结构的两臂/两腿；解析不出五线时才退回命名配对。
    try:
        pair_of = {}
        if five_lines["score"] >= 2 and five_lines["pairs"]:
            for left_name, right_name in five_lines["pairs"]:
                pair_of[left_name] = right_name
                pair_of[right_name] = left_name
        else:
            for left_name, right_name in _named_side_pairs(features):
                pair_of[left_name] = right_name
                pair_of[right_name] = left_name
        ctx["side_pair_of"] = pair_of
    except Exception:
        ctx["side_pair_of"] = {}

    # 手指身份的几何推断：一次性算出手指骨 → (类型, 节序) 的映射，
    # 供后续打分作为独立于名称的位置证据。
    try:
        roles, finger_sides, finger_domains = infer_finger_roles(
            features, span, side_axis, up_axis)
        ctx["finger_roles"] = roles
        ctx["finger_sides"] = finger_sides
        ctx["finger_domains"] = finger_domains
    except Exception:
        ctx["finger_roles"] = {}
        ctx["finger_sides"] = {}
        ctx["finger_domains"] = {}

    # 域划分：只有一套读法——从最低处成对的双脚出发，汇合点即髋，沿中轴
    # 往上走，再从躯干上取全身朝两侧伸得最远的一对当双臂，剩下的全是躯干。
    # 完全不看骨名，也不做候选枚举 / 逐项打分。域一旦成立，四肢字段就只在
    # 本侧区域内选：双马尾这类细长旁支根不在臂域里，自然进不了手臂。
    # 读不出来（缺腿的半身骨架、裙装单元等）时 regions 为 None，走下面
    # 「没有域」的宽松分支，只保留手掌父链那一套结构约束。
    try:
        regions = fit_regions_unified(features, up_axis, side_axis)
    except Exception:
        regions = None
    try:
        if regions:
            ctx["arm_domains"] = {
                "left": set(regions["arm"]["left"]),
                "right": set(regions["arm"]["right"]),
            }
            ctx["leg_domains"] = {
                "left": set(regions["leg"]["left"]),
                "right": set(regions["leg"]["right"]),
            }
            ctx["torso_domain"] = set(regions["torso"])
            ctx["region_detail"] = regions["detail"]
        else:
            ctx["leg_domains"] = {}
            ctx["region_detail"] = "区域拟合失败，退回手掌父链域"
            # 躯干域单独算：不能被手指推断的失败牵连（域失效时约束形同虚设）
            palm_names = list(_find_palm_bones(features, span))
            _limb, torso = _compute_limb_domains(features, palm_names)
            ctx["torso_domain"] = torso
            ctx["arm_domains"] = _compute_arm_domains(
                features, palm_names, span, side_axis)
    except Exception:
        ctx["torso_domain"] = set()
        ctx["arm_domains"] = {}
        ctx["leg_domains"] = {}

    # 几何身体划分（不看骨名）：产出臂域 / 腿域 / 躯干域，只用于跨域否决。
    # 低置信时不挂进 ctx——克拉拉那种「上半身挂十几根辅助骨、头发被挑成
    # 胳膊」的骨架就停在这一档，宁可不用也不误杀。
    try:
        plan = parse_body_plan(features)
    except Exception:
        plan = None
    ctx["body_plan"] = plan if (plan and plan["confident"]) else None
    return ctx


def _build_candidates(field_order, features, ctx):
    """按字段生成正式候选与兜底候选池。"""
    candidates = {}
    best_scores = {}
    # 兜底候选池：分数较低但仍可用的候选，专供「回溯未选中时照填」
    # 使用，不参与回溯搜索，避免低分候选挤占主链骨。
    spare_candidates = {}
    for field in field_order:
        field_candidates = []
        field_spares = []
        for feature in features.values():
            candidate = score_candidate(field, feature, features, ctx)
            if not candidate:
                continue
            # 候选必须有「名称」或「满档拓扑」支持（语义骨架才卡，见
            # _semantic_coverage）。名称分为 0 时剩下的只有左右 / 高度 /
            # 方向这类位置证据，总分天花板约 0.46——足够跨过正式候选线，
            # 却完全无法区分上臂与头发。蒂法实测上臂被填成头发骨
            # DEF-Hair_E_05.L（0.385，名称 0），整条手臂链反向断裂；
            # 镜的腿和手被十几根头发物理骨占满。
            strict = ctx.get("limb_semantics", True)
            parts = candidate["parts"]
            has_evidence = (not strict
                            or parts.get("name", 0.0) > 0.0
                            or parts.get("topology", 0.0) >= TOPO_MAX - 1e-9)
            if candidate["score"] >= MIN_CANDIDATE_SCORE:
                if has_evidence:
                    field_candidates.append(candidate)
            elif candidate["score"] >= SPARE_CANDIDATE_SCORE:
                if has_evidence:
                    field_spares.append(candidate)
        field_candidates.sort(key=lambda c: c["score"], reverse=True)
        field_spares.sort(key=lambda c: c["score"], reverse=True)
        if field_candidates:
            best_scores[field] = field_candidates[0]["score"]
        candidates[field] = field_candidates[:MAX_CANDIDATES]
        # 正式候选 + 兜底候选合并，兜底在后
        spare_candidates[field] = (field_candidates[:MAX_CANDIDATES]
                                   + field_spares[:MAX_CANDIDATES])
    return candidates, best_scores, spare_candidates


def _prefill_fingers(field_order, features, candidates, ctx):
    """用几何推断出的手指身份预填，不走回溯（避免半截手指）。"""
    # 几何推断出的手指身份是**强证据**，直接预填，不走回溯。
    # 走回溯的话，低分匹配可能顶掉正确的手指骨，造成半截手指
    # （拇指第 1 节拿到小指骨、拇指第 3 节空着）。
    # 预填后回溯会把这些骨视为已占用，不会再抢。
    prefilled = {}
    finger_roles = ctx.get("finger_roles") or {}
    finger_sides = ctx.get("finger_sides") or {}
    if finger_roles and finger_sides:
        for field in field_order:
            segment = finger_segment(field)
            if segment is None:
                continue
            side = "left" if field.startswith("left_") else "right"
            wanted_finger = field.split("_")[1]
            # 推断结果的节序号已按字段口径给出（拇指从 0 起、其余从 1 起），
            # 直接与字段节号比对，不再做偏移。
            for bone_name, (finger, bone_segment) in finger_roles.items():
                if (finger_sides.get(bone_name) == side
                        and finger == wanted_finger
                        and bone_segment == segment):
                    candidate = next((c for c in candidates.get(field, [])
                                      if c["bone"] == bone_name), None)
                    if candidate is None:
                        candidate = score_candidate(field, features[bone_name],
                                                   features, ctx)
                    if candidate is not None:
                        prefilled[field] = candidate
                    break
    return prefilled


def _enforce_mirror(field_order, assignments, features, ctx, low_conf,
                   reported):
    """镜像误差过大时先试交换左右，再决定丢弃较不可信的一侧。"""
    # 镜像误差过大时丢弃较不可信的一侧——仅对左右对称的骨架成立。
    # 非对称骨架（举单手、侧身等）的左右骨本就不该对称，不能据此丢弃。
    if ctx.get("symmetric", True):
        for left_field in (f for f in field_order if f.startswith("left_")):
            right_field = "right_" + left_field[len("left_"):]
            if left_field not in assignments or right_field not in assignments:
                continue
            error = mirror_error(left_field, assignments[left_field]["bone"],
                                 assignments, features, ctx)
            if error <= MIRROR_TOLERANCE:
                continue
            # 先试**交换左右**再决定丢弃：镜像误差大有两种原因——
            # 一侧选错了骨（该丢），或左右整体判定反了（该交换）。
            # 交换后误差明显更小，说明是左右交叉，交换即可纠正；
            # 直接丢弃会把本可救回的一侧白白空出来。
            left_entry = dict(assignments[left_field])
            right_entry = dict(assignments[right_field])
            left_entry["field"], right_entry["field"] = left_field, right_field
            swapped = dict(assignments)
            swapped[left_field], swapped[right_field] = right_entry, left_entry
            swapped_error = mirror_error(left_field,
                                         swapped[left_field]["bone"],
                                         swapped, features, ctx)
            if swapped_error < error:
                assignments[left_field] = left_entry
                assignments[right_field] = right_entry
                error = swapped_error
                for entry in (left_entry, right_entry):
                    entry["low_confidence"] = True
                if error <= MIRROR_TOLERANCE:
                    continue
            drop = (assignments[left_field]
                    if assignments[left_field]["score"]
                    <= assignments[right_field]["score"]
                    else assignments[right_field])
            assignments.pop(drop["field"], None)
            low_conf.append((drop["field"], drop["score"],
                             "左右镜像误差过大"))
            reported.add(drop["field"])


def _mark_low_confidence(assignments, low_conf):
    """标记低置信度赋值（保留且标红），返回填充结果字典。"""
    filled = {}
    for field, candidate in assignments.items():
        score = candidate["score"]
        derived_ok = candidate.get("derived") and score >= DERIVED_THRESHOLD
        if score < CONFIDENCE_THRESHOLD and not derived_ok:
            candidate["low_confidence"] = True
            low_conf.append((field, score, "置信度低于阈值"))
        filled[field] = candidate
    return filled


def _fill_remaining(field_order, filled, low_conf, reported, candidates,
                   spare_candidates, features, ctx):
    """回溯未选中的字段按手指成组优先、再按候选兜底填写。"""
    # 回溯未选中的字段也照填（用户要求「全部填上 + 标红」）：
    # 从候选里挑一根骨填入，避免面板上留下空白行。
    # 只挑尚未被占用的候选骨——同一根骨不能映射到多个字段
    # （MMD 要求字段与骨骼一一对应）。若候选全被占用，
    # 说明该部位确实缺少独立骨骼（如三指模型凑不出 5 指 30 节），
    # 此时保持留空并在低置信度列表中说明，由用户手动指定。
    used_bones = {c["bone"] for c in filled.values()}

    # 先按几何推断出的手指角色**成组**填充：一条手指链的各节骨要
    # 一起分配给同一根手指的对应字段，不能拆散——否则会出现
    # 「食指第 3 节有值、第 1 节空着」这种半截手指。
    finger_roles = ctx.get("finger_roles") or {}
    if finger_roles:
        # 按 (左右, 手指类型) 把骨节分组
        groups = {}
        finger_sides = ctx.get("finger_sides") or {}
        for bone_name, (finger, segment) in finger_roles.items():
            side = finger_sides.get(bone_name)
            if side is None:
                continue
            groups.setdefault((side, finger), []).append((segment, bone_name))
        for (side, finger), items in groups.items():
            items.sort()
            # 该手指对应的字段（拇指从 0 起编号，其余从 1 起）
            base = 0 if finger == "thumb" else 1
            pending = []
            for segment, bone_name in items:
                field = f"{side}_{finger}_{segment - base}"
                if field not in field_order:
                    continue
                if field in filled or field in reported:
                    continue
                if bone_name in used_bones:
                    continue
                pending.append((field, bone_name, segment))
            # 只有整条链都能分配时才填，避免半截手指
            if len(pending) != len(items):
                for field, _bone, _seg in pending:
                    if field not in filled:
                        low_conf.append((field, 0.0,
                                         "该手指骨节不完整，未成组填入"))
                continue
            for field, bone_name, _segment in pending:
                candidate = next((c for c in (spare_candidates.get(field) or [])
                                  if c["bone"] == bone_name), None)
                if candidate is None:
                    candidate = {
                        "field": field, "bone": bone_name, "score": 0.0,
                        "raw": 0.0, "parts": {},
                        "reason": "几何推断：按手指位置填入",
                    }
                chosen = dict(candidate)
                chosen["low_confidence"] = True
                filled[field] = chosen
                used_bones.add(bone_name)
                low_conf.append((field, chosen["score"], "按手指位置填入，请核对"))

    for field in field_order:
        if field in filled or field in reported:
            continue
        # 非人形骨架（尾巴 / 道具 / 毛发 / 单件服装）没有对应的解剖链，
        # 按分数凑出来的每一根都是错配（尾巴拿到「大腿」、道具拿到
        # 「手首」）。留空并说明，比填满四十个错字段有用。
        if ctx.get("skeleton_kind") == SKELETON_NON_HUMANOID:
            low_conf.append((field, 0.0, "骨架判定为非人形，未自动填充"))
            continue
        if field in NO_AUTO_MATCH_FIELDS:
            # 不参与自动匹配的字段只走拓扑推导（上半身2~5），
            # 推导不出就留空，不用候选池硬填——否则会填进马尾、
            # 牙齿这类中间的辅助骨。胸親父级与左右胸没有推导，
            # 提示手动指定。
            reason = ("未参与自动匹配（由主链推导）"
                      if field.startswith("upper_body")
                      else "未参与自动匹配（请手动指定）")
            low_conf.append((field, 0.0, reason))
            continue
        field_candidates = spare_candidates.get(field) or []
        if not field_candidates:
            # 连候选都没有（如眼/胸这类需要名称证据的字段）：
            # 仍要提示，让用户知道这里没找到，而不是静默留空。
            low_conf.append((field, 0.0, "未找到可用候选"))
            continue
        free_list = [c for c in field_candidates if c["bone"] not in used_bones]
        if not free_list:
            reason = explain_missing(field, candidates, filled, features, ctx)
            low_conf.append((field, field_candidates[0]["score"], reason))
            continue
        # 兜底也要尊重父子层级：回溯阶段 chain_ok 把这些骨否决掉才留空，
        # 若兜底再按分数硬填回去，等于把约束绕过（实测 Gley/DNF 的链断裂
        # 全出自这条路径）。故优先挑通过 chain_ok 的候选，
        # 都不符时才退而求其次，并在理由里明确标出拓扑不符。
        free = next((c for c in free_list
                     if chain_ok(field, c["bone"], filled, features, ctx)), None)
        topological_ok = free is not None
        # 镜像优先：对侧字段已填的骨若有同名配对骨，那根骨的位置就是
        # 对侧骨的镜像，比按分数挑更可靠（左右对称是物理事实）。
        if free is not None and field.startswith(("left_", "right_")):
            other_field = ("right_" + field[len("left_"):]
                           if field.startswith("left_")
                           else "left_" + field[len("right_"):])
            other = filled.get(other_field)
            if other is not None:
                mirror_name = ctx.get("side_pair_of", {}).get(other["bone"])
                if mirror_name is not None:
                    mirror = next((c for c in free_list
                                   if c["bone"] == mirror_name), None)
                    if (mirror is not None
                            and chain_ok(field, mirror["bone"], filled,
                                         features, ctx)):
                        free = mirror
        if free is None:
            # 手指节例外：同指各节必须是一条连续链，填一条别的链上的
            # 指骨只会让 MMD 变形错乱（实测畸形骨架里拇指第 3 节被填到
            # 另一根手指的根骨上），比留空更糟。其余字段仍按「照填 + 标红」
            # 处理，让用户看到候选而不是空着。
            if field in _FINGER_FIELD_SET:
                low_conf.append((field, free_list[0]["score"],
                                 "与同指其它节不同链，未填入"))
                continue
            free = free_list[0]
        chosen = dict(free)
        chosen["low_confidence"] = True
        reason = explain_missing(field, candidates, filled, features, ctx)
        if not topological_ok:
            reason = f"拓扑关系不符（{reason}）"
        filled[field] = chosen
        used_bones.add(chosen["bone"])
        low_conf.append((field, chosen["score"], reason))


def _build_stats(features, filled, low_conf, nodes, ctx):
    """汇总统计：计数、平均置信度、搜索节点与骨架分类信息。"""
    # 平均置信度只统计稳妥填写（不含低置信度项），避免拉低整体评价
    solid = [c for c in filled.values() if not c.get("low_confidence")]
    result_stats = {
        "bone_count": len(features),
        "filled": len(filled),
        "solid": len(solid),
        "low_conf": len(low_conf),
        "average": (sum(c["score"] for c in solid) / len(solid)
                    if solid else 0.0),
        "search_nodes": nodes,
        "skeleton_kind": ctx.get("skeleton_kind", SKELETON_HUMANOID),
        "skeleton_detail": ctx.get("skeleton_detail", ""),
        "posture": ctx.get("posture", POSTURE_UNKNOWN),
        "posture_detail": ctx.get("posture_detail", ""),
        "body_plan": (ctx["body_plan"]["detail"]
                      if ctx.get("body_plan") else ""),
    }
    return result_stats

