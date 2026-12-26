"""约束求解：链校验、镜像误差、回溯搜索与求解主流程。

从 mapping_core.py 拆出（2026-11-29）。依赖其余三个映射子模块。
"""
import json
import math
import os
import re
import time
import traceback
from collections import defaultdict
from difflib import SequenceMatcher
try:
    from .mapping_common import (
    CENTER_HEIGHT_CHAINS,
    CHAIN_PAIRS,
    CONFIDENCE_THRESHOLD,
    DERIVED_THRESHOLD,
    FILL_BONUS,
    LEG_FIELDS,
    UPPER_ANCHOR_FIELDS,
    MAX_CANDIDATES,
    MAX_SEARCH_NODES,
    MAX_SEARCH_SECONDS,
    MIN_CANDIDATE_SCORE,
    MIRROR_TOLERANCE,
    NO_AUTO_MATCH_FIELDS,
    SPARE_CANDIDATE_SCORE,
    TOPO_MAX,
    _CHAIN_INDEX,
    _CATEGORY_MATCH_CACHE,
    _category,
    _FINGER_FIELD_SET,
    _MAIN_BONE_PRECEDENCE_CACHE,
    _SUBTREE_WEIGHT_CACHE,
    _SUPPORT_SIBLING_CACHE,
    _trim_caches,
    center_bone_rank,
    field_bonus,
    field_label,
    field_tier,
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
    LEG_FIELDS,
    UPPER_ANCHOR_FIELDS,
    MAX_CANDIDATES,
    MAX_SEARCH_NODES,
    MAX_SEARCH_SECONDS,
    MIN_CANDIDATE_SCORE,
    MIRROR_TOLERANCE,
    NO_AUTO_MATCH_FIELDS,
    SPARE_CANDIDATE_SCORE,
    TOPO_MAX,
    _CHAIN_INDEX,
    _CATEGORY_MATCH_CACHE,
    _category,
    _FINGER_FIELD_SET,
    _MAIN_BONE_PRECEDENCE_CACHE,
    _SUBTREE_WEIGHT_CACHE,
    _SUPPORT_SIBLING_CACHE,
    _trim_caches,
    center_bone_rank,
    field_bonus,
    field_label,
    field_tier,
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

# 头颈 + 上肢锚点字段集合，供 chain_ok 的腿脚否决 O(1) 判断。
_UPPER_ANCHOR_FIELD_SET = frozenset(UPPER_ANCHOR_FIELDS)

def _is_ancestor(features, ancestor_name, descendant_name):
    if ancestor_name == descendant_name:
        return True
    current = features[descendant_name].parent
    seen = set()  # 防 parent 自环，避免回溯阶段死循环
    while current and current not in seen:
        if current == ancestor_name:
            return True
        seen.add(current)
        current = features[current].parent if current in features else None
    return False



# 每套骨架的「祖先集合」缓存：id(features) -> (features, {骨名: 祖先 frozenset})。
# 留着 features 本身的引用，骨架字典被回收后 id 不会被复用，缓存不会串。
# 一次求解里 chain_ok 要问几十万次「这根骨的祖先里有没有某根骨」，
# 每次现走父链是 O(深度)；缓存后是 O(1) 查表。
_ANCESTOR_CACHE = {}


def _ancestor_set(features, name):
    key = id(features)
    entry = _ANCESTOR_CACHE.get(key)
    if entry is None or entry[0] is not features:
        _ANCESTOR_CACHE.clear()
        entry = (features, {})
        _ANCESTOR_CACHE[key] = entry
    cache = entry[1]
    hit = cache.get(name)
    if hit is None:
        result = set()
        seen = set()
        current = features[name].parent if name in features else None
        while current and current not in seen:
            result.add(current)
            seen.add(current)
            current = features[current].parent if current in features else None
        hit = cache[name] = frozenset(result)
    return hit



def _descendant_set(features, name):
    """骨的全部后代（含子、孙…），带缓存。

    与 `_ancestor_set` 对称：链_ok 的双向校验需要「这根骨下面挂着谁」，
    逐次现走子树在大骨架（DNF 715 骨）上太慢，故同样按 features 缓存。
    """
    key = id(features)
    entry = _ANCESTOR_CACHE.get(key)
    if entry is None or entry[0] is not features:
        _ANCESTOR_CACHE.clear()
        entry = (features, {})
        _ANCESTOR_CACHE[key] = entry
    cache = entry[1]
    hit = cache.get(("desc", name))
    if hit is None:
        result = set()
        stack = list(features[name].children) if name in features else []
        while stack:
            current = stack.pop()
            if current in result or current not in features:
                continue
            result.add(current)
            stack.extend(features[current].children)
        hit = cache[("desc", name)] = frozenset(result)
    return hit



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
    # センター 不能是 上半身 及其后代的子级。原先只在 _demote_center 里
    # 后处理否决，求解器不知道这条约束——实测 RE2_Claire 为了给
    # groove 腾出 hip（0.49+0.5=0.99 > 0.9）而把 center 让给头发骨
    # `Center hair1`，随后被后处理否决 → center 空；groove 的 0.5 又低于
    # 置信度阈值 → 也空，两头落空。前置到搜索阶段后求解器直接选 hip。
    # 约束是相对的（依赖 上半身 选了哪根骨），故两个方向都要查：
    # 谁先赋值谁负责检查对方。
    if field == "center_bone":
        upper = assignments.get("upper_body_bone")
        if upper is not None and _is_ancestor(features, upper["bone"], bone):
            return False
    elif field == "upper_body_bone":
        center = assignments.get("center_bone")
        if center is not None and _is_ancestor(features, bone, center["bone"]):
            return False
    # 腿/脚骨不能挂在头颈链或上肢链之下：首/頭/肩/上臂/小臂/手 的后代里
    # 只可能有头、头发、手臂、袖子、挂件——绝不可能是腿或脚。这是纯解剖
    # 事实（与命名、骨架风格、姿态都无关），任意深度都拦得住。
    #
    # 为什么锚点是「头颈 + 上肢」而不是「上半身」本身：3ds Max Biped
    # （实测 WhiteSnow / Sera）把大腿直接挂在 `Bip001-Spine` 上，Rigify
    # metarig（实测 Sena）把大腿直接挂在根骨 `spine` 上——这两种主流骨架里
    # 「上半身」映射到的正是那根同时也是腿根的骨，拿它当锚点会把真腿全部
    # 否决。而 mixamorig 的 `Hips` 在拓扑上与它们完全同构（既挂腿又挂脊柱），
    # 纯拓扑无法区分「骨盆被误当上半身」与「腿根本来就挂在脊柱骨上」，
    # 故这条只锚定不可能有歧义的头颈与上肢。
    #
    # 关键：判据只认「锚点骨自身的祖先链」，不认「对方字段此刻填了什么」。
    # 若反过来依赖对方的赋值（腿自查看锚点字段、锚点自查看腿字段），
    # 判定结果就取决于赋值顺序，求解器能靠「把锚点字段留空」绕开禁区：
    # 锚点一空，禁区消失，头发骨立刻能填进腿字段。实测 HOK_Jing
    # （SK_010250100029.ao）就是这样：hair_F_physics_* 被当成小腿，
    # 而正确的 neck_01 因为「是那根头发骨的祖先」被反向否决 → 颈骨空 →
    # 上半身主链推导整段跳过 → 上半身2/3/4 全空（filled 11→8）。
    #
    # 故这里用「锚点候选骨」预先算好的后代集合：一旦某根骨被确认为
    # 颈/頭/肩/上臂/小臂/手，它的整棵子树就是禁区，与字段是否已赋值无关。
    # 禁区集合在 _build_candidates 之后构建（需要各字段的候选池）。
    #
    # 反向校验（锚点自查）同样只看预计算的集合，不看 assignments：
    # 「这根锚点候选骨是某根**可信腿候选**的祖先」——说明它其实是
    # 骨盆/躯干骨（腿挂在它之下），不该当颈/頭/肩/臂/手用。
    # 两个方向用的是同一份候选池，判据完全对称，且都与赋值顺序无关。
    if field in LEG_FIELDS:
        ancestors = _ancestor_set(features, bone)
        forbidden = (ctx or {}).get("leg_forbidden_bones") or ()
        for fb in forbidden:
            if fb in ancestors:
                return False
    elif field in _UPPER_ANCHOR_FIELD_SET:
        # 锚点字段自查：这根候选骨不能是可信腿候选的祖先。
        # 「可信」= 腿字段候选分达到 CONFIDENCE_THRESHOLD（低分候选只是
        # 位置凑数，不能拿它否定一根正确的颈骨——宁可放过不可错杀）。
        #
        # 早期版本查的是「已赋值的腿字段的骨」，那有两个问题：
        # ① 依赖赋值顺序（腿字段先填就查得到，锚点字段先填就查不到）；
        # ② 错的腿骨会污染正确锚点——HOK_Jing 实测腿字段拿到
        #    `hair_F_physics_01`，反向把正确的 `spine_00` 一起毙掉。
        # 改成查预计算的「可信腿候选祖先集」后，两个问题同时消失。
        leg_ancestors = (ctx or {}).get("leg_ancestor_bones") or ()
        if bone in leg_ancestors:
            return False
    if ctx is not None and not height_order_ok(field, bone, assignments,
                                              features, ctx):
        return False
    # 左右成对字段的高度必须基本一致：同一解剖部位左右两侧的骨 head 高度
    # 差超过 SIDE_HEIGHT_TOLERANCE（5% 身高）说明有一侧拿到了别的骨
    # （ElfGirl 实测右眼比左眼低 0.277 身高）。原先只在 `_enforce_side_height`
    # 里后处理弃掉分低的一侧，求解器不知道这条约束——于是先选错、再被弃，
    # 字段永久留空（被弃字段进 reported，`_fill_remaining` 跳过它）。
    # 全量实测人形骨架 45 条触发、**被补回 0 条**；而同样性质、已前置的
    # `mirror_error` 触发数是 0，证明前置能根治这类反复。
    #
    # 与后处理的差别：后处理是「两侧都填了才比较、弃掉分低的一侧」，
    # 前置是「否决当前这一侧的候选」——求解器会改选满足对称的骨，
    # 而不是先选错再被清掉。
    if (ctx is not None and field in _SIDE_PAIR_INDEX):
        other_field = _SIDE_PAIR_INDEX[field]
        entry = assignments.get(other_field)
        if entry is not None:
            here = features.get(bone)
            other = features.get(entry["bone"])
            if here is not None and other is not None:
                if (abs(here.head[ctx["up_axis"]] - other.head[ctx["up_axis"]])
                        > SIDE_HEIGHT_TOLERANCE):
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

def _solve_backtrack(candidates, field_order, features, ctx, prefilled=None):
    """DFS，目标 = 总分 + 字段奖励 + 优先级奖励（可补全字段为低优先级）。

    prefilled：已经确定归属的字段（几何推断出的手指骨）。这些字段直接
    作为初始赋值进入搜索，不再进 order 分支——它们的骨视为已占用。
    原先是「先照常搜、算完再覆盖」，导致预填字段在 DFS 里仍各有 6 个
    候选、连同未预填的手指末节字段指数爆炸（实测 Riot 系 GLB：54 个
    字段里 20 个预填手指 + 10 个末节字段在 index 27 后 6^n 展开，20 万
    节点预算在 index 43 耗尽，后面的最优解根本搜不到）。
    """
    base = dict(prefilled or {})
    base_used = frozenset(c["bone"] for c in base.values())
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
            # 2026-12-01 用户定义的字段梯队（硬优先级）：
            #   1 上半身/首/頭/腕/ひじ/足/ひざ/足首
            #   2 肩/手首/手指
            #   3 足先EX/下半身
            #   4 其余（センター/グルーブ/腰/目/胸/上半身2~5…）
            # 放在最前面：高梯队先挑骨，低梯队只能拿剩下的。
            field_tier(field),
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
    order = [f for f in order if candidates.get(f) and f not in base]
    count = len(order)
    gains = []
    for field in order:
        best = max(c["score"] for c in candidates[field])
        gains.append(best + FILL_BONUS + field_bonus(field))
    # 每个字段的收益记到它所属梯队上，目标函数按 (梯队1, 梯队2, 梯队3, 梯队4)
    # 的字典序比较——高梯队多拿 0.01 分，胜过低梯队多拿 10 分。
    tier_of = [field_tier(field) for field in order]

    # 上界不能逐字段求和：同一根骨只能分给一个字段。若剩余 L 个字段
    # 的候选骨并集只有 U 根（L > U），实际最多填 U 个字段。
    # 服装/头发这类骨架常是十几个字段抢三五根骨（Flex_Bra 16 骨、
    # Nyao Tail 23 骨），简单求和得上界 15 分而最优解只有 4 分，
    # 虚高 4 倍 → 剪枝永不触发，200k 节点跑满。
    #
    # 2026-12-01 改为按梯队分别求上界（仍是同一个骨架容量思路，只是
    # 每梯队单独算一次），这样字典序剪枝依旧成立：每个梯队各自的可达
    # 上限都被高估，逐项求和得到的分量上界一定支配真实完成情况。
    remaining = [(0.0, 0.0, 0.0, 0.0)] * (count + 1)
    suffix_bones = [frozenset()] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix_bones[index] = (
            suffix_bones[index + 1]
            | frozenset(c["bone"] for c in candidates[order[index]]))
        sums = [0.0, 0.0, 0.0, 0.0]
        for tier in (1, 2, 3, 4):
            pool = sorted((gains[i] for i in range(index, count)
                           if tier_of[i] == tier), reverse=True)
            capacity = min(len(pool), len(suffix_bones[index]))
            sums[tier - 1] = sum(pool[:capacity])
        remaining[index] = (sums[0], sums[1], sums[2], sums[3])

    # 先按同一顺序求一个贪心解当保底下界：搜索被节点上限截断时也有结果，
    # 且强下界能让后续剪枝提前生效。
    greedy = dict(base)
    greedy_used = set(base_used)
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

    def tier_vector(items):
        """把 {field: candidate} 折算成 (梯队1..4 得分和) 的字典序键。"""
        sums = [0.0, 0.0, 0.0, 0.0]
        for field, cand in items.items():
            sums[field_tier(field) - 1] += cand["score"] + FILL_BONUS + \
                field_bonus(field)
        return (sums[0], sums[1], sums[2], sums[3])

    best_value = tier_vector(greedy)
    best_assignment = dict(greedy)
    nodes = [0]
    deadline = time.perf_counter() + MAX_SEARCH_SECONDS
    stopped = [False]

    def dfs(index, assignments, used, total):
        nonlocal best_value, best_assignment
        if stopped[0]:
            return
        nodes[0] += 1
        if nodes[0] > MAX_SEARCH_NODES:
            stopped[0] = True
            return
        # 时间预算：每 1024 个节点看一眼表，超时就带着当前最优收手。
        if not nodes[0] & 1023 and time.perf_counter() > deadline:
            stopped[0] = True
            if isinstance(ctx, dict):
                ctx["search_timeout"] = True
            return
        # 字典序上界剪枝：先逐项相加（每项都是该梯队可达上界），
        # 再按 (梯队1, 梯队2, 梯队3, 梯队4) 比较。任何完成情况都逐项
        # 不超过这个上界，所以上界字典序 ≤ 当前最优时可以整体剪掉。
        bound = remaining[index]
        if ((total[0] + bound[0], total[1] + bound[1],
             total[2] + bound[2], total[3] + bound[3]) <= best_value):
            return
        if index == len(order):
            if total > best_value:
                best_value = total
                best_assignment.clear()
                best_assignment.update(assignments)
            return

        field = order[index]
        gain = FILL_BONUS + field_bonus(field)
        slot = tier_of[index] - 1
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
            stepped = list(total)
            stepped[slot] += candidate["score"] + gain
            dfs(index + 1, assignments, used,
                (stepped[0], stepped[1], stepped[2], stepped[3]))
            del assignments[field]
            used.remove(bone)
        dfs(index + 1, assignments, used, total)  # 允许留空

    dfs(0, dict(base), set(base_used), tier_vector(base))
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
                # 由主链推导来的字段（上半身2~5 等）已经按链顺序排好，
                # 这里再改会把它推到别的节上，并可能与同链字段撞车。
                existing = assignments.get(field) or {}
                if existing.get("derived"):
                    continue
                pool = candidates.get(field) or []
                used = {c.get("bone") for f, c in assignments.items()
                        if f != field}
                best = None
                for candidate in pool:
                    if candidate.get("bone") in used:
                        continue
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
                           "body", "上半身", "胸", "背",
                           # 2026-12-01 补过渡骨：DNF 的 G Stomach、
                           # GuYu 的 abdomenUpper 都属于「上半身→首」之间的
                           # 真实节段，不收进来会被当成杂骨排到链尾。
                           "waist", "stomach", "abdomen", "belly")



def _is_torso_semantic(bone_name):
    """骨名是否带躯干语义（脊柱/胸腔类过渡骨）。"""
    lower = bone_name.lower()
    return any(token in lower for token in _TORSO_SEMANTIC_TOKENS)



def _derive_torso_by_geometry(assignments, features, ctx):
    """按骨的头/尾位置补 首 → 上半身 → 下半身（只填空缺，不覆盖已有）。

    判据就是「上一节的尾端连着下一节的头端」+ 高度合理 + 非辅助骨，
    与名字无关，所以对 c_* / 0Sh0d0 这类看不出语义的命名同样有效。
    """
    span = ctx.get("span") or 0.0
    up = ctx.get("up_axis")
    if span <= 0 or not features:
        return
    up = up if isinstance(up, int) else 2
    z_min = ctx.get("z_min") or 0.0
    used = {c.get("bone") for c in assignments.values() if c.get("bone")}

    def z_pct(feature):
        return (feature.head[up] - z_min) / span

    def assign(field, feature, reason):
        if feature is None or field in assignments:
            return
        assignments[field] = {
            "field": field, "bone": feature.name, "score": 0.60,
            "parts": {"name": 0.0, "topo": 0.0, "geo": 0.6},
            "reason": reason, "derived": "geometry_chain",
        }
        used.add(feature.name)

    # 相对位置：若 B 的**尾端**几乎落在 A 的**头端**上，就认为 B 接在 A 之下
    # （躯干是自下而上串起来的：下面那节的尾 = 上面那节的头）。
    # 这张表与父子层级无关，只看几何衔接，所以控制绑定把 頭 挂到轨迹骨上
    # 也能还原出「首 ← 胸 ← 腰」这条链。
    def links_map(toler=0.06):
        table = {}
        for a in features.values():
            head = getattr(a, "head", None)
            if head is None:
                continue
            best, best_dist = None, span * toler
            for b in features.values():
                if b.name == a.name:
                    continue
                tail = getattr(b, "tail", None)
                if tail is None:
                    continue
                # 只认在下面那节（尾端不高于当前头端）
                if tail[up] > head[up] + 1e-6:
                    continue
                dist = math.dist(tail, head)
                if dist < best_dist:
                    best, best_dist = b.name, dist
            table[a.name] = best
        return table

    def points_up(feature, min_ratio=0.35):
        """骨的方向要大致朝上（躯干是竖直的，横向的挂件不算）。"""
        length = math.dist(feature.head, feature.tail)
        if length <= 1e-9:
            return False
        return (feature.tail[up] - feature.head[up]) / length >= min_ratio

    table = links_map()
    head_name = assignments.get("head_bone", {}).get("bone")

    # 从頭往下沿「尾端接头端」走，得到一条竖直、落在躯干高度区间的骨链。
    chain = []
    visited = set()
    cursor = table.get(head_name) if head_name else None
    while cursor and cursor not in visited and len(chain) < 10:
        visited.add(cursor)
        feature = features.get(cursor)
        if feature is None:
            break
        # 辅助骨/方向不对/高度不合理的环节只跳过，不终止整条链——
        # 控制绑定里常夹着一个 head_scale_fix 这类修正骨。
        if (_is_support_bone_name(feature.name) or not points_up(feature)
                or not (0.25 <= z_pct(feature) <= 0.95)):
            cursor = table.get(cursor)
            continue
        chain.append(feature)
        cursor = table.get(cursor)

    if chain and "neck_bone" not in assignments:
        assign("neck_bone", chain[0], "相对位置推导：尾端接頭、方向朝上")
    neck_name = assignments.get("neck_bone", {}).get("bone")
    if "upper_body_bone" not in assignments:
        rest = [b for b in chain if b.name != neck_name]
        if rest:
            assign("upper_body_bone", rest[0],
                   "相对位置推导：尾端接首、方向朝上")

    if "lower_body_bone" not in assignments:
        # 下半身 = 大腿骨的共同父级；没有大腿时退化为「骨盆高度上最靠上的躯干骨」
        pelvis = None
        for side in ("left", "right"):
            name = assignments.get(f"{side}_thigh_bone", {}).get("bone")
            if name and name in features:
                parent = features[name].parent
                if parent and parent in features:
                    pelvis = features[parent]
                    break
        if pelvis is None or pelvis.name in used:
            pelvis = None
            for other in features.values():
                if other.name in used or _is_support_bone_name(other.name):
                    continue
                pct = z_pct(other)
                if 0.35 <= pct <= 0.62 and points_up(other):
                    if pelvis is None or z_pct(other) > z_pct(pelvis):
                        pelvis = other
        assign("lower_body_bone", pelvis, "相对位置推导：骨盆高度")


def _post_complete(assignments, candidates, field_order, features, ctx):
    """回溯后的确定性补全：主链、上半身链、胸部父骨。"""
    used = {c["bone"] for c in assignments.values()}

    # 2026-12-01 父链断开时的几何兜底（先做，后面的链推导就能接上）。
    # 控制绑定/动捕骨架常把 頭 直接挂在轨迹骨下（Female000 实测：
    # head.x → head_scale_fix.x → c_traj → c_pos，整条链没有躯干骨），
    # 纯父子关系推不出 首/上半身/下半身。这里改用骨位置：
    # 上一节的**尾端** ≈ 下一节的**头端**，逐节往上接。
    _derive_torso_by_geometry(assignments, features, ctx)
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
        # 向上没走到上半身 → 说明两者不在同一条祖先链上（几何兜底补出来的
        # 组合就是这种）。这时绝不能把「首的全部祖先」当成脊柱链去填
        # 上半身2~5，否则会把根骨、控制骨塞进去。
        seen, cursor = set(), features[neck_name].parent
        while cursor and cursor not in seen:
            seen.add(cursor)
            cursor = features[cursor].parent if cursor in features else None
        if upper_name not in seen:
            chain = []
        chain.reverse()
        # 中间链里挑出「躯干语义」的骨（Spine/Chest/上半身 等），
        # 排除马尾、牙齿、挂件这类挂在同一区间的辅助骨。
        # 2026-12-01 保序：只过滤、不重排。原来是 preferred + fallback，
        # 把语义词整体提前，DNF 的 [Stomach, Chest] 因此变成
        # 上半身2=Chest / 上半身3=Stomach（反序），GuYu 的 abdomenUpper
        # 被挤到上半身4。过滤后为空（整条链都是辅助骨）才退回原链。
        preferred = [b for b in chain if _is_torso_semantic(b)]
        ordered_chain = preferred if preferred else chain
        for index, field in enumerate(("upper_body2_bone", "upper_body3_bone",
                                       "upper_body4_bone", "upper_body5_bone")):
            if index >= len(ordered_chain):
                break
            bone_name = ordered_chain[index]
            if field in assignments:
                continue
            if bone_name in used:
                # 低置信控制骨（センター / グルーブ / 操作中心）占着主链骨时
                # 必须让位：它们随后会被 _blank_low_conf_controls 丢弃，骨空
                # 出来却没人补——推导只跑一次，错过就永久留空。
                # 实测 Tifa_metarig：groove 0.5 占 Spine_02 → 上半身2 空，
                # groove 自己也因置信度不足被丢弃，两头落空。
                # 主链推导的依据是「骨在颈→上半身的父链上」，比控制骨的
                # 分数证据更硬，故主链优先。
                owner = next(
                    (f for f in _CONTROL_BONE_FIELDS
                     if (assignments.get(f) or {}).get("bone") == bone_name),
                    None)
                if owner is None:
                    continue
                entry = assignments[owner]
                if entry.get("score", 0.0) >= CONFIDENCE_THRESHOLD:
                    continue
                assignments.pop(owner, None)
                used.discard(bone_name)
                # 记下让位，由 solve 末尾补进低置信列表，避免字段静默变空。
                ctx.setdefault("_yielded_controls", []).append(
                    (owner, entry.get("score", 0.0)))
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
    except Exception as exc:
        # 这一步只是「校正」，失败不该中断求解；但静默 pass 会让中心骨
        # 莫名停在旧位置且没有任何线索，所以留痕给 solve 汇总。
        traceback.print_exc()
        ctx.setdefault("post_errors", []).append(
            ("センター高度校正", f"{type(exc).__name__}: {exc}"))



def _note_step_failure(low_conf, step, exc):
    """后处理步骤抛异常：跳过该步，但把原因留在低置信列表里。

    这几步都是「修正/补强」性质，失败不该让整次识别失败；但静默 pass 会让
    字段莫名空着且没有任何线索。这里同时打印 traceback（Blender 控制台/
    系统终端可见）并往 low_conf 里写一条带步骤名的说明，面板与报告里
    能看到「哪一步没执行、为什么」。
    """
    traceback.print_exc()
    low_conf.append((f"（{step}未执行）", 0.0,
                     f"{type(exc).__name__}: {exc}"))


def _enforce_unique_bones(filled, low_conf):
    """终局断言：同一根骨只能归属一个字段。

    镜像交换、肩链修复、兜底填充、左右镜像推导这几条分支各自都会改动
    assignments，历史上没有统一校验；一旦两个字段指向同一根骨，重命名
    阶段的重复校验会把**整次重命名**取消掉，用户只会看到「映射被拒绝」。
    这里统一兜底：同骨多字段时保留分数最高的那个，其余置空并说明原因。
    返回被清理的字段数。
    """
    owners = defaultdict(list)
    for field, item in filled.items():
        bone = (item or {}).get("bone")
        if bone:
            owners[bone].append(field)
    removed = 0
    for bone, fields in owners.items():
        if len(fields) < 2:
            continue
        fields.sort(key=lambda f: filled[f].get("score", 0.0), reverse=True)
        keep = fields[0]
        for field in fields[1:]:
            score = filled[field].get("score", 0.0)
            filled.pop(field, None)
            low_conf.append((field, score,
                             "与 %s 重复指向同一根骨 %s，已留空"
                             % (field_label(keep), bone)))
            removed += 1
    return removed


# 控制骨：MMD 层级 全ての親 → センター → グルーブ 的中间那两根，
# 外加 PMX 的操作中心。它们不是几何意义上的骨，位置、名称、父子
# 关系必须同时成立，宁可留空也不能填错的骨。
_CONTROL_BONE_FIELDS = ("center_bone", "groove_bone", "control_center_bone")


def _blank_low_conf_controls(filled, low_conf):
    """控制骨置信度不足时留空，交给用户手填。

    其余字段的既定策略是「填上 + 标红警告」，控制骨不适用：分数不够通常
    只是同高度、名字带 root/center 的旁支骨顶上来（面部根骨、
    挂点骨都属于这一类），填进 センター 会把整条控制链的父子关系带歪，
    比空着更难改。留空并把原因写进低置信列表。
    """
    for field in _CONTROL_BONE_FIELDS:
        candidate = filled.get(field)
        if not candidate or not candidate.get("low_confidence"):
            continue
        score = candidate.get("score", 0.0)
        filled.pop(field, None)
        # _mark_low_confidence 已为它记过一条「置信度低于阈值」，这里换成
        # 更具体的说明，避免同一字段在报告里出现两次。
        low_conf[:] = [item for item in low_conf if item[0] != field]
        low_conf.append((field, score, "控制骨置信度不足，留空手填"))



def _demote_center(assignments, features, ctx):
    """センター 的落点修正：骨盆骨归下半身，且不能是上半身及其后代的子级。

    MMD 中心次级骨骼不能是上半身及其后代的子级——它位于骨骼链的起始处，
    解剖上在骨盆、是 上半身 的祖先。因此它可以是上半身的祖先
    （hip → … → chestLower 合法），但绝不能挂在 上半身 或 上半身 的任何后代
    之下，哪怕隔了很多层（DAZ 的 `Center hair1` 挂在
    head → neckUpper → neckLower → chestUpper → chestLower 之下，
    z_pct 0.965，是头顶头发骨）也不行。
    判定用 `_is_ancestor` 走完整条父链，任意深度都拦得住。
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
    # upper 是 center 的祖先 ⇔ center 挂在 upper 之下（任意深度）→ 不合格。
    if upper is not None and _is_ancestor(features, upper["bone"], bone):
        assignments.pop("center_bone", None)
        return ("center_bone",
                "MMD 中心次级骨骼不能是上半身及其后代的子级")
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
            # 父骨够不上「锁骨」时不能清空肩字段：兜底会把同侧辅助骨
            # （如 DEF-ShoulderSub_Helper.L）填进来，它恰好是上臂骨的
            # 子骨，结果肩→上臂父子关系整个反掉（Tifa 实测双侧链断）。
            # 宁可撤销这次上臂派生、保留原本正确的肩骨，让上臂留空：
            # 派生是「补缺」性质的修复，不该以破坏已有正确字段为代价。
            assignments.pop(upper_field, None)
            continue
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

# 字段 -> 对侧字段，供 `chain_ok` 前置校验左右高度一致性时 O(1) 查表。
# `chain_ok` 在模块顶部定义、这里后置定义常量没问题：模块级常量在函数
# **调用时**才解析，只要求解开始前赋值完成即可。
_SIDE_PAIR_INDEX = {}
for _left_field, _right_field in SIDE_PAIRS:
    _SIDE_PAIR_INDEX[_left_field] = _right_field
    _SIDE_PAIR_INDEX[_right_field] = _left_field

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


def _assigned_bones(assignments, exclude_field=None):
    """当前已被分配的骨名集合（可排除某个字段，用于换骨前查重）。"""
    return {entry.get("bone") for field, entry in assignments.items()
            if field != exclude_field and entry.get("bone")}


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
        # 换镜像骨前查重：如果这根镜像骨已经被第三个字段占用，换过去就会出现
        # 「两个字段指向同一根骨」，重命名阶段的重复校验会整次取消重命名。
        # 这里宁可不换，退回到「弃用该侧」的保守分支。
        if mirror is not None and mirror.name in _assigned_bones(assignments,
                                                                drop_field):
            mirror = None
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
    # 结构相关缓存按骨名索引，但结果取决于权重与父子结构：每次求解前
    # 无条件清空。否则同一会话里连续映射两个模型（或连续构造多个假骨架）
    # 会让同名骨沿用上一次的结论——原名 Waist→Spine 的单测就因此失败过。
    _SUBTREE_WEIGHT_CACHE.clear()
    _SUPPORT_SIBLING_CACHE.clear()
    _MAIN_BONE_PRECEDENCE_CACHE.clear()
    if stats is None:
        stats = load_preset_stats(preset_dir) if preset_dir else load_preset_stats()
    ctx = _build_context(field_order, features, span, diagonal, z_min,
                         up_axis, side_axis, stats)
    candidates, best_scores, spare_candidates = _build_candidates(
        field_order, features, ctx)
    # 腿/脚禁区：头颈链与上肢链锚点骨的全部后代 + 可信腿候选的祖先集。
    # 两者都只看候选池，与赋值顺序无关。必须在候选生成之后构建
    #（要用各字段的候选池），且早于回溯（约束要生效）。
    forbidden, leg_ancestors = _build_leg_forbidden(candidates, features, ctx)
    ctx["leg_forbidden_bones"] = forbidden
    ctx["leg_ancestor_bones"] = leg_ancestors
    prefilled = _prefill_fingers(field_order, features, candidates, ctx)
    # 上半身2~5 不参与回溯（只走拓扑推导），避免抢走真实骨
    match_fields = [f for f in field_order if f not in NO_AUTO_MATCH_FIELDS]
    assignments, nodes = _solve_backtrack(candidates, match_fields, features,
                                          ctx, prefilled=prefilled)
    assignments = dict(assignments)
    # 预填的手指兜底覆盖回溯结果（正常情况下已作为初始赋值传入，
    # 这里的覆盖只在异常路径生效）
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
    # _post_complete 内部的异常在求解早期就发生了（那时 low_conf 还没建），
    # 先暂存在 ctx 里，这里统一转成低置信说明，保证能看出来哪一步被跳过。
    for step, detail in ctx.get("post_errors", ()):
        low_conf.append((f"（{step}未执行）", 0.0, detail))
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
    except Exception as exc:
        _note_step_failure(low_conf, "上臂链修复", exc)
    # 成对高度顺序（比较法）：下半身不得高于上半身、首不得高于頭、大腿不得
    # 高于小腿……违反时弃掉分低的一条，而不是用绝对高度带卡候选。
    try:
        _enforce_height_order(assignments, features, ctx, low_conf, reported)
    except Exception as exc:
        _note_step_failure(low_conf, "高度序校验", exc)
    # 左右同名字段高度一致：比较左右两侧，弃掉明显更高/更低的那一侧
    try:
        _enforce_side_height(assignments, features, ctx, low_conf, reported)
    except Exception as exc:
        _note_step_failure(low_conf, "左右高度校验", exc)

    # 低置信度的赋值照常保留（用户要求「填上 + 标红警告」），只是标记出来
    # 供面板高亮。原先这里是直接丢弃，字段留空交给用户手填。
    filled = _mark_low_confidence(assignments, low_conf)
    _fill_remaining(field_order, filled, low_conf, reported, candidates,
                    spare_candidates, features, ctx)
    # 终局断言：上面的各条分支都可能引入「两个字段指向同一根骨」。
    # 这里统一清理，避免重命名阶段才发现并整次取消。
    _enforce_unique_bones(filled, low_conf)
    # 控制骨（センター / グルーブ / 操作中心）低置信留空，其余字段仍标红保留。
    _blank_low_conf_controls(filled, low_conf)
    # 主链推导时让位的控制骨：补记原因，避免字段静默变空。
    for owner, score in ctx.pop("_yielded_controls", ()):
        low_conf[:] = [item for item in low_conf if item[0] != owner]
        low_conf.append((owner, score,
                         "置信度不足，让位给上半身主链推导"))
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


_LIMB_PROXIMAL_CATEGORIES = ("upper_arm", "lower_arm", "shoulder", "hand",
                             "thigh", "calf", "foot", "toe")
try:
    from .mapping_score import _bone_matches_category, _is_support_bone_name
except ImportError:
    from mapping_score import _bone_matches_category, _is_support_bone_name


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
        # 2026-12-01 同一字段里链上相邻两节同时入选时，保留近端那节。
        # DAZ Genesis 的 lThighBend → lThighTwist 都是真实变形骨（不是辅助骨），
        # 大腿应当取 Bend（靠骨盆）、ひざ取 Twist；不剔除远端那节时，
        # 大腿会选到更靠中段的 Twist，整条腿错一节。
        # 只在父骨分数不明显更低时剔除，避免把「父骨是髋/肩、子骨才是正主」
        # 的情况误删。
        if _category(field) in _LIMB_PROXIMAL_CATEGORIES:
            kept = []
            names = {c["bone"] for c in field_candidates}
            category = _category(field)
            for candidate in field_candidates:
                feature = features.get(candidate["bone"])
                parent = feature.parent if feature is not None else None
                # 只处理「父子同类别」的相邻两节（如 lThighBend →
                # lThighTwist）。父子跨类别时（Shoulder → UpperArm）不动，
                # 否则会把大臂误删成肩。
                if (parent in names
                        and _bone_matches_category(parent, category)
                        and _bone_matches_category(candidate["bone"],
                                                   category)):
                    parent_entry = next(c for c in field_candidates
                                        if c["bone"] == parent)
                    if parent_entry["score"] >= candidate["score"] - 0.10:
                        continue
                kept.append(candidate)
            field_candidates = kept
        if field_candidates:
            best_scores[field] = field_candidates[0]["score"]
        candidates[field] = field_candidates[:MAX_CANDIDATES]
        # 正式候选 + 兜底候选合并，兜底在后
        spare_candidates[field] = (field_candidates[:MAX_CANDIDATES]
                                   + field_spares[:MAX_CANDIDATES])
    return candidates, best_scores, spare_candidates


def _build_leg_forbidden(candidates, features, ctx):
    """构建腿/脚相关的两个预计算集合（都与赋值顺序无关）。

    返回 (禁区骨集合, 可信腿骨祖先集合)：

    ① **禁区骨** = 头颈链与上肢链锚点骨的全部后代。腿字段的候选若
       落在禁区里，说明它挂在头/头发/手臂/袖子之下 → 否决。

    ② **可信腿骨祖先集合** = 各腿字段**高置信候选**的全部祖先。
       锚点字段的候选若落在这个集合里，说明这根「锚点骨」其实是
       骨盆/躯干骨（腿挂在它之下），不该当颈/頭/肩/臂/手用 → 否决。

    两个集合都只看**候选池**，不看当前赋值，故与求解顺序无关。

    为什么必须与赋值顺序无关：禁区若依赖「对方字段此刻填了什么」，
    求解器就能靠「把锚点字段留空」绕开它——锚点一空，禁区消失，
    头发骨立刻能填进腿字段。实测 HOK_Jing（SK_010250100029.ao）就是
    这样：hair_F_physics_* 填进 left_calf/right_calf/toe，而正确的
    neck_01 因为「是那根头发骨的祖先」被反向否决 → 颈骨空 →
    上半身主链推导整段跳过 → 上半身2/3/4 全空（filled 11→8）。

    锚点骨的选择：每个锚点字段取分数达到 CONFIDENCE_THRESHOLD 的候选。
    分数低说明该字段本身就没把握（纯几何推出来的），此时用它划禁区
    会误伤真腿——故只取达标的锚点候选，宁可放过不可错杀。
    同理，可信腿骨也只取达标的候选：低分腿候选只是位置凑数，
    不能拿它否定一根正确的颈骨。
    """
    forbidden = set()
    for field in UPPER_ANCHOR_FIELDS:
        field_candidates = candidates.get(field) or []
        for cand in field_candidates:
            if cand["score"] < CONFIDENCE_THRESHOLD:
                continue
            root = cand["bone"]
            if root not in features:
                continue
            forbidden.add(root)
            forbidden.update(_descendants(features, root))
    # 可信腿候选的祖先集合：这些骨是「腿挂在它之下」的躯干/骨盆骨。
    leg_ancestors = set()
    for field in LEG_FIELDS:
        field_candidates = candidates.get(field) or []
        for cand in field_candidates:
            if cand["score"] < CONFIDENCE_THRESHOLD:
                continue
            bone = cand["bone"]
            if bone not in features:
                continue
            leg_ancestors.update(_ancestor_set(features, bone))
    return frozenset(forbidden), frozenset(leg_ancestors)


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
        # 第一梯队宁可留空也不拿低分骨凑数：上半身/腕/足一旦错指，后续
        # 重命名会按错位置重建整条链（实测 Female000 的上半身被兜底填成
        # 头骨 head.x，反而比留空更误导人）。第一梯队是用户定义的硬优先，
        # 这里同样给硬下限。
        if ((field_tier(field) == 1 or field == "lower_body_bone")
                and free is not None):
            # 下半身是骨盆，不能出现在身体上半段：该 rig 没有骨盆骨时
            # 兜底会拿头部骨来凑（实测 Female000 的 下半身=head.x）。
            # 宁可留空，也不给一个位置明显错误的骨。
            too_high = False
            if field == "lower_body_bone":
                feature = features.get(free["bone"])
                head = getattr(feature, "head", None) if feature else None
                span = ctx.get("span") or 0.0
                up_index = ctx.get("up_axis")
                if not isinstance(up_index, int):
                    up_index = 2
                if head is not None and span > 0:
                    z_pct = (head[up_index] - (ctx.get("z_min") or 0.0)) / span
                    too_high = z_pct > 0.60
            if free["score"] < CONFIDENCE_THRESHOLD or too_high:
                low_conf.append((field, free["score"],
                                 "候选置信度不足，未自动填充"))
                continue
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
        "search_timeout": bool(ctx.get("search_timeout")),
        "skeleton_kind": ctx.get("skeleton_kind", SKELETON_HUMANOID),
        "skeleton_detail": ctx.get("skeleton_detail", ""),
        "posture": ctx.get("posture", POSTURE_UNKNOWN),
        "posture_detail": ctx.get("posture_detail", ""),
        "body_plan": (ctx["body_plan"]["detail"]
                      if ctx.get("body_plan") else ""),
    }
    return result_stats

