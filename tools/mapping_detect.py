"""几何检测：五线结构、中轴、姿态、身体划分、手指角色推断。

从 mapping_core.py 拆出（2026-11-29）。只依赖 mapping_common。
"""
import json
import math
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher
try:
    from .mapping_common import (
    MIDLINE_TOLERANCE,
    MIRROR_TOLERANCE,
    _category,
    _joint_index,
    _line_length,
    _median,
    _mirror_pairs_in_subtrees,
    _subtree_size,
    _trace_limb_line,
    _vdot,
    _vlen,
    _vsub,
    _vunit,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_common import (
    MIDLINE_TOLERANCE,
    MIRROR_TOLERANCE,
    _category,
    _joint_index,
    _line_length,
    _median,
    _mirror_pairs_in_subtrees,
    _subtree_size,
    _trace_limb_line,
    _vdot,
    _vlen,
    _vsub,
    _vunit,
)


# 镜像配对容差：相对身高。左右对称骨本来就会精确重合，取 5% 足以
# 容纳轻微姿态不对称，又不会把相邻骨（指节间距 ~1%）配错。
MIRROR_PAIR_RATIO = 0.05


# 五线结构：一条脊柱 + 两条手臂 + 两条腿。左右由侧轴 X 符号决定
# （正半轴 = 左），不再依赖命名；命名只在同一条线内部区分腕/上臂、
# 食指/中指这类具体字段。
FIVE_LINE_MIN_BRANCH = 0.02   # 分叉骨相对中轴的侧向偏移下限（占身高）

FIVE_LINE_MIN_SIZE = 2        # 一条肢体链至少几根骨

FIVE_LINE_MIN_LENGTH = 0.05   # 肢体链最短长度（占身高），过滤碎发/装饰


def height_basis(features, up_axis=2):
    """骨架高度基准 (low, high, span)：排除身体范围外的零权重装饰骨。

    与 build_features 的身高标定同一口径（带权重骨界定身体范围、身体顶
    上方 5% 之外的零权重骨不参与），否则检测函数各自用全骨 min/max 会被
    挂点/花枝类装饰骨撑大基准：踏雪寻梅的 Recall_* 零权重花枝把原始高度
    从 2.24 撑到 3.63，手臂/姿态的阈值（按身高百分比）全部失准，域划分
    退回宽松分支、腿域消失，脚趾字段被裙摆骨顶替。
    无蒙皮数据（纯 rig / 单元测试）时退回全骨范围，与原行为一致。
    """
    heads = [(feature.head[up_axis],
              float(getattr(feature, "weight_sum", 0.0) or 0.0))
             for feature in features.values()]
    if not heads:
        return 0.0, 0.0, 0.0
    low, high = min(h[0] for h in heads), max(h[0] for h in heads)
    weighted = [value for value, weight in heads if weight > 0]
    if weighted:
        body_lo, body_hi = min(weighted), max(weighted)
        margin = (body_hi - body_lo) * 0.05
        if margin > 0:
            threshold = body_hi + margin
            kept = [value for value, weight in heads
                    if weight > 0 or value <= threshold]
            if kept:
                low, high = min(kept), max(kept)
    return low, high, max(high - low, 1e-9)


def detect_five_lines(features, up_axis=2, side_axis=0):
    """把骨架解析成「脊柱 + 双臂 + 双腿」五条线。

    步骤：
    1. 沿上轴找最长主链当脊柱（从低到高），中线取脊柱骨头部侧轴中位数；
    2. 在脊柱上找分叉：上部分出的一对侧向链是手臂，下部向下张开的一对
       是腿；同一分叉上多于两对、或太短、或子树太小的链按裙摆/头发/
       披风过滤，只保留子树最大的那一对；
    3. 线内按距分叉点远近排序，肘/膝取方向转折最大（全直时取长度比
       最大）的关节；
    4. 左右按相对中线的 X 符号确定（正半轴 = 左），不看命名。

    Returns:
        dict: spine / midline / arms / legs / shoulder_node / pelvis_node /
              elbows / knees / pairs / ignored / error / symmetric / score
    """
    result = {
        "spine": [], "midline": 0.0, "arms": {}, "legs": {},
        "shoulder_node": None, "pelvis_node": None,
        "elbows": {}, "knees": {}, "pairs": [], "ignored": [],
        "span": 0.0, "error": 0.0, "symmetric": False, "score": 0.0,
        "arm_roots": None, "leg_roots": None,
    }
    if not features:
        return result
    spine = _ordered_spine(features, up_axis, side_axis)
    if not spine:
        return result
    spine_set = set(spine)
    z_low, z_high, span = height_basis(features, up_axis)
    midline = _median([features[name].head[side_axis] for name in spine])
    result.update(spine=spine, midline=midline, span=span)

    arm_candidates = []
    leg_candidates = []
    for node in spine:
        height = (features[node].head[up_axis] - z_low) / span
        branches = []
        for child in features[node].children:
            if child not in features or child in spine_set:
                continue
            offset = features[child].head[side_axis] - midline
            rise = (features[child].head[up_axis]
                    - features[node].head[up_axis]) / span
            if abs(offset) < FIVE_LINE_MIN_BRANCH * span:
                continue
            if _subtree_size(features, child) < FIVE_LINE_MIN_SIZE:
                continue
            line = _trace_limb_line(features, child)
            if _line_length(features, line) < FIVE_LINE_MIN_LENGTH * span:
                continue
            branches.append({"name": child, "offset": offset, "rise": rise,
                             "size": _subtree_size(features, child),
                             "length": _line_length(features, line)})
        positive = [branch for branch in branches if branch["offset"] > 0]
        negative = [branch for branch in branches if branch["offset"] < 0]
        if not positive or not negative:
            continue

        def best_pair(left_items, right_items):
            return max(((left, right) for left in left_items
                        for right in right_items),
                       key=lambda pair: (pair[0]["size"] + pair[1]["size"],
                                         pair[0]["length"] + pair[1]["length"]))

        if height >= 0.55:
            arm_candidates.append((best_pair(positive, negative), node))
        if (height <= 0.60
                and any(branch["rise"] < 0 for branch in positive)
                and any(branch["rise"] < 0 for branch in negative)):
            leg_candidates.append((best_pair(positive, negative), node))

    selected = []
    if arm_candidates:
        pair, node = max(arm_candidates,
                         key=lambda item: (item[0][0]["size"] + item[0][1]["size"],
                                           item[0][0]["length"] + item[0][1]["length"]))
        result["shoulder_node"] = node
        result["arm_roots"] = (pair[0]["name"], pair[1]["name"])
        result["arms"] = {
            "left": _trace_limb_line(features, pair[0]["name"]),
            "right": _trace_limb_line(features, pair[1]["name"]),
        }
        selected.extend(result["arm_roots"])
    if leg_candidates:
        leg_candidates = [(pair, node) for pair, node in leg_candidates
                          if pair[0]["name"] not in selected
                          and pair[1]["name"] not in selected]
        if leg_candidates:
            pair, node = max(leg_candidates,
                             key=lambda item: (item[0][0]["size"] + item[0][1]["size"],
                                               item[0][0]["length"] + item[0][1]["length"]))
            result["pelvis_node"] = node
            result["leg_roots"] = (pair[0]["name"], pair[1]["name"])
            result["legs"] = {
                "left": _trace_limb_line(features, pair[0]["name"]),
                "right": _trace_limb_line(features, pair[1]["name"]),
            }
            selected.extend(result["leg_roots"])

    # 未选中的分叉全部记为附加链（裙摆/头发/披风/饰品），不参与左右判定
    all_roots = set()
    for node in spine:
        for child in features[node].children:
            if child in features and child not in spine_set:
                all_roots.add(child)
    result["ignored"] = sorted(all_roots - set(selected))

    tolerance = MIRROR_PAIR_RATIO * span
    for side in ("left", "right"):
        line = result["arms"].get(side)
        if line:
            index = _joint_index(features, line)
            if index is not None:
                result["elbows"][side] = line[index]
        line = result["legs"].get(side)
        if line:
            index = _joint_index(features, line)
            if index is not None:
                result["knees"][side] = line[index]

    pairs = []
    if result["arm_roots"]:
        pairs.extend(_mirror_pairs_in_subtrees(
            features, result["arm_roots"][0], result["arm_roots"][1],
            side_axis, midline, tolerance))
    if result["leg_roots"]:
        pairs.extend(_mirror_pairs_in_subtrees(
            features, result["leg_roots"][0], result["leg_roots"][1],
            side_axis, midline, tolerance))
    # 线内对应节（肩/上臂/腕、大腿/小腿/脚）按顺序配对：姿态不对称
    # （举单手）时位置差很大，这里仍有配对，才能量出真实镜像误差。
    line_pairs = []
    for group in (result["arms"], result["legs"]):
        if not group:
            continue
        left_line = group.get("left") or []
        right_line = group.get("right") or []
        for index in range(min(len(left_line), len(right_line))):
            line_pairs.append((left_line[index], right_line[index]))
    pair_names = {name for pair in pairs for name in pair}
    for pair in line_pairs:
        if pair[0] not in pair_names and pair[1] not in pair_names:
            pairs.append(pair)
            pair_names.update(pair)

    worst = 0.0
    for left_name, right_name in pairs:
        a = features[left_name].head
        b = features[right_name].head
        error = abs((a[side_axis] - midline) + (b[side_axis] - midline))
        for axis in range(3):
            if axis != side_axis:
                error += 0.5 * abs(a[axis] - b[axis])
        worst = max(worst, error / span)
    arms_ok = len(result["arms"]) == 2
    legs_ok = len(result["legs"]) == 2
    result.update({
        "pairs": pairs,
        "error": worst,
        "score": (2 if arms_ok else 0) + (2 if legs_ok else 0),
        "symmetric": (arms_ok and legs_ok and len(pairs) >= 3
                      and worst <= MIRROR_TOLERANCE),
    })
    return result


def _ordered_spine(features, up_axis, side_axis=0):
    """沿上轴从低到高最长的根到叶主链（脊柱）。

    评分 = 上轴净升高 − 0.5×侧向漂移 + 微小长度奖励。只看「最高子骨」
    会被举起的单臂劫持（举起的手比头还高），加入侧向漂移惩罚后，脊柱
    因为贴着中轴、升高最多而胜出；裙摆/尾巴向下（净升高为负）或横向
    甩开的链自动落选。
    """
    roots = [name for name, feature in features.items()
             if not feature.parent or feature.parent not in features]
    if not roots:
        return []
    best_path = []
    best_score = None
    stack = [(root, [root]) for root in roots]
    while stack:
        node, path = stack.pop()
        children = [child for child in features[node].children if child in features]
        if children:
            for child in children:
                stack.append((child, path + [child]))
            continue
        start = features[path[0]].head
        end = features[path[-1]].head
        rise = end[up_axis] - start[up_axis]
        lateral = abs(end[side_axis] - start[side_axis])
        score = rise - 0.5 * lateral + 0.01 * len(path)
        if best_score is None or score > best_score:
            best_score = score
            best_path = path
    return best_path


def detect_side_axis(features, up_axis=None, span=None):
    """用网格接缝双手掌 → 五线结构 → 命名配对 推断左右轴。

    第一优先级是网格接缝认出的两只手掌连线（不预设左右、不依赖命名或
    拓扑猜测）。MMD 模型实测：五线结构会把头发/装饰链当成手臂，在 X
    与 Y 上打出同样的 2 分，再按配对数量决胜时误判成 Y；而两掌坐标差
    在正确轴上 0.78~0.99、其余轴恒为 0，判据干净得多。

    接缝认不出两只手（无蒙皮 / 缺手 / 单手）才退回五线结构；再不行用
    命名配对坐标差；最后用骨骼分布跨度。

    回退分支保留两条老约束：
    ① 侧轴不与高度轴争：配对证据足够时不排除任何轴——左右骨一定在
       侧轴上分开得最远，比「先判高度轴再排除它」更硬；
    ② 配对太少（低于骨骼数 2%）时不足为证，改用分布跨度更大的轴。

    up_axis 只在回退分支用于排除同轴；优先判 side 的调用方可不传。
    """
    # 第一优先级：网格接缝双手掌。span 没传时按骨 head 分布粗算。
    if features and up_axis is not None:
        if span is None:
            span = height_basis(features, up_axis)[2]
        if span > 0:
            palm_axis, _palms = detect_side_axis_by_palms(
                features, span, up_axis)
            if palm_axis is not None:
                return palm_axis

    # 五线结构优先：能把骨架解析成「脊柱 + 两臂 + 两腿」、且左右链
    # 配对最多的轴就是侧轴。命名配对只在结构退化（骨数太少、没有四肢）
    # 时兜底。
    if features and up_axis is not None:
        candidates = []
        for axis in range(3):
            if axis == up_axis:
                continue
            lines = detect_five_lines(features, up_axis, axis)
            candidates.append((lines["score"], len(lines["pairs"]),
                               len(lines["spine"]), -lines["error"], axis))
        if candidates:
            score, _pairs, _spine, _neg_error, axis = max(candidates)
            if score >= 2:
                return axis
    others = [axis for axis in range(3) if axis != up_axis]
    pairs = [(features[left_name].head, features[right_name].head)
             for left_name, right_name in _named_side_pairs(
                 features, include_middle=True)
             if left_name in features and right_name in features]
    if len(pairs) >= max(4, int(len(features) * 0.02)):
        differences = [sum(abs(l[i] - r[i]) for l, r in pairs) / len(pairs)
                       for i in range(3)]
        return max(range(3), key=lambda i: differences[i])
    if features:
        if not others:
            others = [0, 1, 2]
        return max(others, key=lambda i: _axis_spread(features, i))
    return 0 if up_axis != 0 else 2


def _axis_spread(features, axis):
    """骨骼在某个轴上的稳健跨度（5%~95% 分位，避免单片头发/武器拉偏）。"""
    values = sorted(feature.head[axis] for feature in features.values())
    if not values:
        return 0.0
    if len(values) < 7:
        return values[-1] - values[0]
    low = values[int(len(values) * 0.05)]
    high = values[int(len(values) * 0.95)]
    return high - low


# 左右侧别前缀规则：(正则, 左侧标记, 右侧标记, 是否大小写敏感)
# 支持前缀式（左腕 / left_arm / l_forearm / LeftArm）与后缀式（arm.L）。
_SIDE_PREFIX_PATTERNS = (
    (re.compile(r"^(left|right)[._ -]"), "left", "right", False),
    (re.compile(r"^([lr])[._ -]"), "l", "r", False),
    (re.compile(r"^([左右])"), "左", "右", False),
    # 驼峰无分隔符：LeftArm / RightArm（大小写不敏感匹配，
    # 但用原始名切出 key 以保留驼峰边界）
    (re.compile(r"^(left|right)(?=[A-Z])", re.I), "left", "right", True),
    # 单字母驼峰：lFoot / rThighBend（DAZ / Genesis 系常态）。
    # 必须限定后一位是大写，否则 "lower"/"leg" 这类普通单词会被误判。
    (re.compile(r"^([lr])(?=[A-Z])"), "l", "r", True),
)


def _named_side_pairs(features, include_middle=False):
    """找出命名成对的左右骨，返回 [(左骨名, 右骨名), ...]。

    识别 left_/right_、l_/r_、.L/.R、左/右、LeftArm 等常见命名。

    include_middle=True 时额外认中间式（Bip001-L-Finger0）。只有轴判定
    用它：Biped 系骨架全篇是中间式，不认就配不出对；而镜像兜底不用它，
    是因为中间式的键要重组前缀与后缀，与后缀式的键可能撞车，改变兜底
    选骨（实测 TP 骨架填充从 58 掉到 43）。
    """
    left = {}
    right = {}
    for name in features:
        lower = name.lower()
        matched = False
        for pattern, left_token, right_token, case_sensitive in _SIDE_PREFIX_PATTERNS:
            match = pattern.match(name if case_sensitive else lower)
            if not match:
                continue
            token = match.group(1)
            key = name[match.end():] if case_sensitive else lower[match.end():]
            key = key.lower()
            if token.lower() == left_token:
                left[key] = name
            else:
                right[key] = name
            matched = True
            break
        if matched:
            continue
        if include_middle:
            # 中间式：Bip001-L-Finger0 / arm_L_01 / arm.L.001
            match = re.match(r"^(.+?)[._: -]([lr])[._: -](.+)$", lower)
            if match:
                key = f"{match.group(1)}~{match.group(3)}"
                (left if match.group(2) == "l" else right)[key] = name
                continue
            # 词序式：arm left elbow / wrist right / ankle left。
            # 左右是完整单词而非单字母，且位置不固定（后缀、中间都有）。
            # 不认它时这类骨架 239 根骨只配出 2 对（见 detect_side_axis）。
            words = [w for w in re.split(r"[._: -]+", lower) if w]
            if "left" in words or "right" in words:
                side_word = "left" if "left" in words else "right"
                key = "~" + "".join(w for w in words if w != side_word)
                (left if side_word == "left" else right)[key] = name
                continue
        # 后缀式：arm.L / arm_L / G Clavicle L。用独立前缀标记，避免与
        # 前缀式的同名键（如 LeftArm 与 arm.L 的键都是 "arm"）互相覆盖。
        # 空格分隔是 3ds Max 系骨架的常态（DNF 全篇 G Thigh L / G
        # Clavicle R），不认它整副骨架配不出一对：中轴会回退到「侧向
        # 跨度中点」，被单侧武器/披风拉偏——暗刃实测偏 0.109（5.5%
        # 身高），head / neck / upper_body 三个核心骨全被挤出中轴容差。
        tail = re.search(r"[ ._\-]([lr])$", lower)
        if tail:
            key = "~" + lower[:tail.start()]
            (left if tail.group(1) == "l" else right)[key] = name
    return [(left[key], right[key]) for key in left if key in right]


# 中心骨字段：必须落在脊柱主链上
SPINE_BONE_FIELDS = frozenset((
    "all_parents_bone", "center_bone", "groove_bone", "hip_bone",
    "lower_body_bone", "upper_body_bone", "upper_body2_bone",
    "upper_body3_bone", "upper_body4_bone", "upper_body5_bone",
    "neck_bone", "head_bone",
))


def detect_spine_chain(features, up_axis=2):
    """找出脊柱主链：从骨架根骨出发，沿「最高的子骨」连续向下。

    每层有多个子骨时（躯干分出四肢），脊柱是那个继续向上的——
    子树顶端最高的那个。这样得到的是脊柱而非四肢分支。

    比「离中轴多远」可靠：髋关节距中轴约身高的 5%，纯距离阈值
    很难卡准；而脊柱链是拓扑事实。

    两条补充判据（都是真实模型踩出来的）：
      - **多根骨架**（xps 转出的常见形态：一根空的 Body 占位骨 + 一根
        真正的 G Root）只从第一个根走会走进空占位骨，整条链只剩它
        自己，中心骨字段因此全空。改为遍历全部根，取子树最深的那条。
      - **悬空道具骨**（HIT2 手里飘在头顶上方的 Orb_BONE，up=178 而
        躯干顶只有 154）自身最高，但它下面没有任何延伸，选它链就断。
        所以先排除**不能继续延伸**的叶子，必要时按 1% 身高内的高度差
        用子树深度决胜——骨盆层选「脊柱」而不是「裙摆」，差的正是
        这 0.09。
    """
    if not features:
        return set()
    children = {}
    roots = []
    for name, feature in features.items():
        if feature.parent:
            children.setdefault(feature.parent, []).append(name)
        else:
            roots.append(name)
    if not roots:
        return set()

    _cache = {}

    def subtree_info(name):
        """(子树最高处的归一化高度, 子树最深深度)。"""
        if name in _cache:
            return _cache[name]
        node = features[name]
        top = node.z_pct
        deepest = node.depth
        stack = list(children.get(name, []))
        seen = {name}
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            child = features.get(current)
            if child is None:
                continue
            top = max(top, child.z_pct)
            deepest = max(deepest, child.depth)
            stack.extend(children.get(current, []))
        _cache[name] = (top, deepest)
        return _cache[name]

    weight_cache = {}

    def subtree_weight(name):
        """子树蒙皮权重总和。

        合并多套骨架后，同一角色会有几套重合的躯干/脊柱链：只有绑网格
        的那套带权重，其余只是把网格挂到主骨架用的空壳。分支选择必须先
        排除「子树完全没有蒙皮权重」的分支——否则次骨架的头发链比真脊
        柱升得更高，会把整条脊柱链抢走。
        """
        if name in weight_cache:
            return weight_cache[name]
        total = features[name].weight_sum
        stack = list(children.get(name, []))
        seen = {name}
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            node = features.get(current)
            if node is None:
                continue
            total += node.weight_sum
            stack.extend(children.get(current, []))
        weight_cache[name] = total
        return total

    # 从「子树最深」的根骨出发：多根骨架里，真正的身体根能一直延伸到
    # 末梢，占位空骨下面什么都没有。平手时取最低的（身体根通常贴地）。
    # 先看子树里有没有蒙皮权重：装饰/挂点根的零权重子树也可以很深
    # （踏雪寻梅的 Recall_* 花枝 11 节、比身体链还深一层），只按深度会
    # 把整条脊柱链判到花枝上，首/頭/上半身因「不在脊柱链」全部落空。
    current = max(roots, key=lambda n: (subtree_weight(n) > 0,
                                        subtree_info(n)[1],
                                        -features[n].head[up_axis]))
    chain = set()
    seen = set()
    start = current
    while current and current not in seen:
        seen.add(current)
        chain.add(current)
        kids = children.get(current, [])
        if not kids:
            break
        # 先排除叶子：悬空的法球/武器挂点自身可能最高，但一走就断。
        extendable = [k for k in kids
                      if features[k].child_count > 0]
        pool = extendable or kids
        if current == start:
            # 从根骨往下第一步：真躯干分支的骨在躯干高度上，另一套骨架的
            # 根骨站在原点（合并多套骨架后常见）。只排除「贴地且带蒙皮
            # 权重」的分支——那才是另一套真的身体骨架；贴在原点的控制骨
            # （rig 控制器，权重为 0）不能因此被排除。
            grounded = [k for k in pool
                        if features[k].z_pct <= 0.05 and subtree_weight(k) > 0]
            if grounded and len(grounded) < len(pool):
                pool = [k for k in pool if k not in grounded]
        # 1% 身高内的高度差视为并列，用子树深度决胜（脊柱比裙摆长）。
        # 仍平手时按骨名排序取第一个——Blender 内嵌 Python 的集合遍历
        # 顺序每进程随机，排序键必须完全确定。
        best = max(subtree_info(k)[0] for k in pool)
        near = [k for k in pool if best - subtree_info(k)[0] <= 0.01]
        near.sort(key=lambda k: (-subtree_info(k)[1], k))
        current = near[0]
    return chain


# 骨架体型分类：决定「这套骨架该不该按人形 64 字段来评价」
SKELETON_HUMANOID = "humanoid"

SKELETON_PARTIAL = "partial"

SKELETON_NON_HUMANOID = "non_humanoid"


# 姿态：MMD 转换要求源骨架处于站立的 A/T-pose。这是行业惯例而非算法
# 能绕过的约束——坐姿/蹲姿会让高度带、左右对称、四肢方向三类判据同时
# 失效（实测一个后仰坐姿模型：脚比头高、两肩投影重合，任何基于绝对
# 位置的判据都会误判）。这里只做检测并如实报告，不改变匹配行为。
POSTURE_STANDING = "standing"

POSTURE_NOT_STANDING = "not_standing"

POSTURE_UNKNOWN = "unknown"


# 腿向量朝下的程度：-leg[up] / |leg|。站立 A/T-pose 实测 0.98~0.99，
# 格斗站架（DNF 一腿前一腿后）仍有 0.99；后仰坐姿只有 0.30。
POSTURE_UPRIGHT_MIN = 0.85

# 髋→脚 的路径长 / 直线长。站立 1.05~1.55（踝关节有折角），坐姿 2.65。
POSTURE_KNEE_MAX = 1.8

# 髋在骨架高度上的位置区间。真人形骨骼（Blender/XPS）在 45%~55%，
# 但 MMD 系骨架的腿根是「下半身」，位置比「腰」还高——Gley 实测 73%，
# 上限定 0.70 会把整条腿排除掉、判定退化成 UNKNOWN。头发/花瓣的分叉点
# 靠「对称 + 末端在下半段」挡住，不靠这条。
POSTURE_HIP_MAX_PCT = 0.85

# 髋的位置下限。根骨在 0%，它下面是整副骨架、任何分支都够长——不挡住
# 就会把根当成髋（Vipe TP / Tifa_metarig 实测 upright 变成 -0.99）。
POSTURE_HIP_MIN_PCT = 0.25

# 腿分支的末端必须接近骨架最低处。这是「腿 vs 脊柱/手臂」的结构区别：
# 站立 A/T-pose 下脚在 0~5%，手在 55%~75%，头顶接近 100%。
# 定得宽（如 0.45）会让「上半身2 → 左右肩 → 手指」也混进来：Gley 完整
# 绑定（429 骨）实测把左右肩当腿、直立度算成 0.63。
POSTURE_LIMB_LOW_PCT = 0.25


def _limb_branches(features, node_name, up_axis, low, height):
    """某骨的子分支里，够长且末端落在下半段的那些（按长度降序）。

    这是「腿」的候选。不看方向（坐姿的腿朝前伸，按「朝下」筛会整条
    漏掉），但必须看末端高度：脊柱与手臂的分支同样够长，只有末端
    高度能把它们与腿分开——头顶接近 100%、手在 55%~75%。
    """
    node = features.get(node_name)
    if node is None:
        return []
    found = []
    for child in node.children:
        if child not in features:
            continue
        reach, far, lowest = 0.0, None, None
        for member in _subtree_bones(features, child):
            target = features.get(member)
            if target is None:
                continue
            distance = math.dist(target.head, node.head)
            if distance > reach:
                reach, far = distance, target
            pct = (target.head[up_axis] - low) / height
            if lowest is None or pct < lowest:
                lowest = pct
        if far is None or lowest is None:
            continue
        if reach > height * 0.25 and lowest < POSTURE_LIMB_LOW_PCT:
            found.append({"root": child, "reach": reach, "far": far})
    found.sort(key=lambda item: -item["reach"])
    return found


def _branch_leg_shape(features, branch, up_axis, low, height):
    """一条子分支像不像腿：挂点、末端距离、最低点三条都按身高量。

    只用于在 _find_hip 里过滤候选分支。裙摆/头发这类一路垂到地面的旁支
    末端距离远超身高（镜 94 头发 0.89H），挂点也不在腿的高度段里。
    """
    root = branch["root"]
    feature = features.get(root)
    if feature is None:
        return False
    attach = (feature.head[up_axis] - low) / height
    if not (REGION_LEG_ATTACH[0] <= attach <= REGION_LEG_ATTACH[1]):
        return False
    reach = branch["reach"] / height
    if not (REGION_LEG_REACH[0] <= reach <= REGION_LEG_REACH[1]):
        return False
    lowest = min((features[m].head[up_axis] - low) / height
                 for m in _subtree_bones(features, root) if m in features)
    return lowest <= REGION_LEG_LOW


def _find_hip(features, up_axis, low, height, side_axis):
    """在整副骨架里找髋，返回 (髋名, [两条腿的根])；找不到返回 (None, [])。

    髋 = 分叉出两条**对称**长分支的骨，取高度最靠下的一个。

    为什么不沿脊柱链找：脊柱链常被马尾/后发带偏（实测 Gley 完整绑定
    429 骨：上半身 > 上半身2 > Bn_Sec_BHair104 > … > Bn_Socket_Hair），
    「链上第一个长分支」于是变成了左右肩，把手臂当腿，直立度算成 0.63。

    三条护栏：
      - 高度 25%~85%：根骨（0%）下面是整副骨架，任何分支都够长；
        头顶（>70%）分出的是头发/花瓣，都不是腿。
      - 分支先过腿形状（挂点 0.20~0.68H、末端距离 0.20~0.70H、
        最低点 ≤0.30H），头发/裙摆在这一步就被筛掉。
      - 两根脚在侧轴上分开 ≥5% 身高：膝盖 + 膝扭转骨同样够长，
        只有分居两侧这一点能把真腿对上。分母必须是身高——
        以前用「全骨侧向展宽（≈臂展）」，臂展是腿间距两倍，
        真人形也会被压到 0.07、全部判成「两腿没分开」。
    """
    span_side = 0.0
    if side_axis is not None:
        values = [feature.head[side_axis] for feature in features.values()]
        span_side = max(values) - min(values)
    candidates = []
    for name, node in features.items():
        if len(node.children) < 2:
            continue
        pct = (node.head[up_axis] - low) / height
        if pct < POSTURE_HIP_MIN_PCT or pct > POSTURE_HIP_MAX_PCT:
            continue
        candidates.append((pct, name))
    candidates.sort()
    for _pct, name in candidates:
        branches = [b for b in _limb_branches(features, name, up_axis, low, height)
                    if _branch_leg_shape(features, b, up_axis, low, height)]
        if len(branches) < 2:
            continue
        best = None
        for i in range(len(branches)):
            for j in range(i + 1, len(branches)):
                if side_axis is None:
                    separation = 0.0
                else:
                    separation = abs(branches[i]["far"].head[side_axis]
                                     - branches[j]["far"].head[side_axis])
                if best is None or separation > best[0]:
                    best = (separation, branches[i], branches[j])
        if side_axis is not None and best[0] < height * 0.05:
            continue
        return name, [best[1]["root"], best[2]["root"]]
    return None, []


def _find_hip_by_feet(features, up_axis, low, height, side_axis):
    """回退：取最低处的一对左右脚，髋 = 它们的最近公共祖先。

    真实模型里两条腿不一定挂在同一个骨下：Gley 完整绑定（429 骨）的
    MMD 骨架被 Bip001 重绑过，左足/右足 各自只挂一条腿链，没有任何骨
    「分叉出两条腿」。但脚一定在最低处、左右一定分开，沿父链回溯到
    汇合点就是髋。
    """
    if side_axis is None:
        return None, []
    values = [feature.head[side_axis] for feature in features.values()]
    span_side = max(values) - min(values)
    if span_side <= 0:
        return None, []
    cut = low + height * 0.10
    roots_of = {}
    for name in features:
        chain = name
        guard = 0
        while guard < 4096:
            node = features.get(chain)
            parent = node.parent if node is not None else None
            if parent is None or parent not in features:
                break
            chain = parent
            guard += 1
        roots_of[name] = chain
    tally = {}
    for root in roots_of.values():
        tally[root] = tally.get(root, 0) + 1
    main_root = max(tally, key=tally.get)
    feet = [name for name, feature in features.items()
            if feature.head[up_axis] <= cut and roots_of[name] == main_root
            and not feature.children]
    if len(feet) < 2:
        return None, []

    def _lca(a, b):
        ancestors = set()
        name = a
        # 防环：损坏的 FBX/GLTF 导入可能产生 parent 指向自身的骨，
        # Blender 自身允许这种结构。没有 seen 保护时这里会死循环，
        # 让整个映射界面无响应。
        while name is not None and name not in ancestors:
            ancestors.add(name)
            node = features.get(name)
            name = node.parent if node is not None else None
        name = b
        while name is not None and name not in ancestors:
            node = features.get(name)
            name = node.parent if node is not None else None
        return name

    # 两只脚必须真的是「一对」：04 TP 的最低带里同时躺着 IK 足控制器和另一
    # 套骨架的真脚趾，按「侧向最小/最大」硬挑会把它们配成一对，汇合点落到
    # 最外层 dummy（0.00H）。改成枚举所有脚对，取「汇合点在髋高度段内、且
    # 侧向分得最开」的那一对。
    #
    # 「侧向分得最开」单独用会选错：长发/马尾垂到脚底高度时也落进最低带，
    # 而发梢离中轴比真脚更远——实测 Bip001 骨架的 `Bone_hairBack2_C_05`
    # 与左脚趾的间距（0.237 身高）大于真左右脚趾（0.072），于是发梢被当成
    # 「右脚」。汇合点恰好也是骨盆（头发挂在脊柱下、脊柱挂骨盆），髋没判错，
    # 但「右腿根」取成了脊柱：191 根上半身骨全进腿域，躯干域只剩 23 根，
    # 三根真脊柱骨被挤出躯干域 → 上半身候选池只剩骨盆一根 → 核心骨净空。
    #
    # 故再加一条**左右腿必须分居中轴两侧**的解剖约束：两条腿从髋向左右
    # 分开是所有人的骨架事实，与命名、风格无关。腿根在中轴上（脊柱、头发
    # 这类中线分支）或两腿根同侧（都是左/都是右）都不可能是「一对腿」。
    midline = detect_midline(features, side_axis, up_axis)

    def _branch_root(foot, hip_name):
        name = foot
        while name is not None:
            node = features.get(name)
            parent = node.parent if node is not None else None
            if parent == hip_name:
                return name
            name = parent
        return None

    best = None
    fallback = None
    for i in range(len(feet)):
        for j in range(i + 1, len(feet)):
            left, right = feet[i], feet[j]
            separation = abs(features[right].head[side_axis]
                             - features[left].head[side_axis])
            if separation < height * 0.02:
                continue
            hip = _lca(left, right)
            if hip is None:
                continue
            pct = (features[hip].head[up_axis] - low) / height
            if pct < POSTURE_HIP_MIN_PCT or pct > POSTURE_HIP_MAX_PCT:
                continue
            pair = (separation, hip, left, right)
            # 两腿根必须不同且分居中轴两侧；离中轴的余量取 0.5% 身高，
            # 避免把贴在中轴上的中线骨（脊柱、头发根）算成某一侧。
            root_l, root_r = _branch_root(left, hip), _branch_root(right, hip)
            straddle = False
            if (root_l is not None and root_r is not None
                    and root_l != root_r):
                off_l = features[root_l].head[side_axis] - midline
                off_r = features[root_r].head[side_axis] - midline
                straddle = ((off_l > 0) != (off_r > 0)
                            and abs(off_l) > height * 0.005
                            and abs(off_r) > height * 0.005)
            if straddle:
                if best is None or separation > best[0]:
                    best = pair
            elif fallback is None or separation > fallback[0]:
                # 没有任何脚对满足「分居两侧」时退回旧行为：宁可放过不可
                # 错杀，交给上层既有的宽松约束分支。
                fallback = pair
    if best is None:
        best = fallback
    if best is None:
        return None, []
    _, hip, left, right = best
    roots = []
    for foot in (left, right):
        name = foot
        while name is not None:
            node = features.get(name)
            parent = node.parent if node is not None else None
            if parent == hip:
                roots.append(name)
                break
            name = parent
    if len(roots) < 2:
        return None, []
    return hip, roots


def _chain_length_to(features, foot, root, origin):
    """从 origin 经 root 沿父链走到 foot 的路径长度。

    腿分支里常常挂着裙摆、披风、尾巴，它们比脚离髋更远——用「走到最远
    叶子的路径」会把 knee 算成 2 倍以上（Gley 429 骨的完整绑定实测
    0.63 ≈ 误报非站立）。所以末端与路径都用同一个「最低点」，
    knee 才有意义。
    """
    chain = []
    name = foot
    while name is not None and name != root:
        chain.append(name)
        node = features.get(name)
        name = node.parent if node is not None else None
    chain.append(root)
    chain.reverse()
    total = 0.0
    previous = origin
    for member in chain:
        node = features.get(member)
        if node is None:
            continue
        total += math.dist(node.head, previous)
        previous = node.head
    return total


def _leg_shape(features, root, hip_head, up_axis):
    """单条腿的直立度与膝弯曲度；无有效延伸时返回 None。

    末端取分支内 up 轴**最低**的骨，而不是离髋最远的：裙摆/披风/尾巴
    常比脚离髋更远，会把直立度拉偏（Gley 完整绑定 429 骨实测 0.63）。
    """
    subtree = _subtree_bones(features, root)
    foot, lowest = None, None
    for name in subtree:
        node = features.get(name)
        if node is None:
            continue
        if lowest is None or node.head[up_axis] < lowest:
            foot, lowest = name, node.head[up_axis]
    if foot is None:
        return None
    node = features[foot]
    length = math.dist(node.head, hip_head)
    if length <= 1e-9:
        return None
    path = _chain_length_to(features, foot, root, hip_head)
    return {
        "foot": foot,
        "upright": -(node.head[up_axis] - hip_head[up_axis]) / length,
        "knee": (path / length) if path > 1e-9 else None,
    }


def detect_posture(features, span, up_axis=2, side_axis=None):
    """判断 rest 姿态是否站立的 A/T-pose，返回 (state, detail)。

    判据只用拓扑 + 方向，不认骨名，也不看绝对坐标：

        髋     = 分叉出两条对称长分支的骨（高度 25%~70% 内最靠下者）
        直立度 = -leg[up] / |leg|        站立 0.99，坐姿 0.30
        膝弯   = 髋→脚 路径长 / 直线长    站立 ≤1.55，坐姿 2.65

    找不到腿（头部/头发/单件服装骨架）时返回 UNKNOWN，不报错、
    也不影响匹配——这类骨架本来就没有「站姿」可言。
    """
    if not features or span <= 0:
        return POSTURE_UNKNOWN, "无骨骼"
    low, high, height = height_basis(features, up_axis)
    if height <= 1e-9:
        return POSTURE_UNKNOWN, "高度为零"
    hip, roots = _find_hip(features, up_axis, low, height, side_axis)
    if hip is None:
        hip, roots = _find_hip_by_feet(features, up_axis, low, height, side_axis)
    if hip is None:
        return POSTURE_UNKNOWN, "未找到成对腿分支"
    hip_pct = (features[hip].head[up_axis] - low) / height
    hip_head = features[hip].head
    shapes = [shape for shape in
              (_leg_shape(features, root, hip_head, up_axis) for root in roots)
              if shape is not None]
    if not shapes:
        return POSTURE_UNKNOWN, "腿分支无延伸"
    upright = min(shape["upright"] for shape in shapes)
    knee = max((shape["knee"] or 0.0) for shape in shapes)
    detail = f"upright={upright:.2f} knee={knee:.2f} hip={hip_pct:.0%}"
    if upright >= POSTURE_UPRIGHT_MIN and knee <= POSTURE_KNEE_MAX:
        return POSTURE_STANDING, detail
    return POSTURE_NOT_STANDING, detail


# ---------------------------------------------------------------- 几何身体划分
#
# 「只看骨点头的位置，人眼也能分出胳膊腿」的可计算版本。判据全部是局部
# 结构，不拟合整体形状、也不假设哪个轴朝上：
#
#   ① 成对分叉：同一父骨下两根尺寸相近的分支。成对有**两种**表现——
#      挂点分开且分离轴与「挂点中点→分叉点」垂直（腿、多数锁骨），或首骨
#      反向（锁骨从脊柱中线向两侧长出，挂点几乎重合，DNF 这种）。
#      **不能只用「方向相反」**：两条腿是平行的，都朝下，实测 cos≈0.97。
#   ② 腿 = 两根分支互相平行（cos>0.5）且垂得最远的那组；
#      上方向 = 腿的平均方向取反。腿就是人形自带的铅垂线——这一条同时
#      解决了「哪个轴朝上」，Y-up 骨架不需要额外配置。
#   ③ 胳膊 = 横向展幅远超胯宽、顶端高于腿根、链够长的那组。头发/马尾/
#      裙骨也成对，但横向展不开、链也短。
#
# 几何只能定「域」：域内选哪根骨（主骨 vs 扭转骨/辅助骨）仍要看名称和
# 权重——实测 lThighTwist 会抢 lThigh 的位置，Rigify 的 ORG/DEF 双份链
# 只覆盖其中一份。所以这里产出的域只用来做**跨域否决**，不参与选骨。
GEO_LEG_MAX_COS = 0.5          # 两条腿的质心方向必须近乎平行

GEO_LEG_MIN_REACH = 0.18       # 腿要垂到点云对角线的这个比例以外

GEO_LEG_MIN_LIMB = 0.30        # 腿分支自身长度 / 身高

GEO_LEG_MIN_BELOW = 0.30       # 髋到最低点 / 身高

GEO_ARM_MIN_LIMB = 0.15        # 胳膊分支自身长度 / 身高

GEO_ARM_MIN_ABOVE = 0.03       # 肩膀之上还要有脖子/头

GEO_ARM_MIN_RISE = 0.12        # 胳膊顶端要比腿根高出这个比例

GEO_ARM_MIN_LATERAL = 1.30     # 臂展 / 胯宽

# 高置信档：只有达到这一档才允许拿几何域去否决候选。达不到就静默退回，
# 几何判错时也不会误杀——克拉拉那种「上半身挂 16 根 wt_* 辅助骨、头发
# 被挑成胳膊」的骨架就停在这一档之外。
GEO_CONF_LEG_LIMB = 0.35

GEO_CONF_ARM_LIMB = 0.22

GEO_CONF_LATERAL = 2.0

GEO_CONF_MIN_BONES = 3


def _geo_subtrees(features):
    """每根骨的子树骨名集合 + 子树 head 坐标和（一次算完，配对时 O(1)）。"""
    subs, sums = {}, {}
    for name in sorted(features, key=lambda n: (-features[n].depth, n)):
        members = {name}
        total = tuple(features[name].head)
        for child in sorted(features[name].children):
            if child not in subs:
                continue
            members |= subs[child]
            child_sum = sums[child]
            total = tuple(total[i] + child_sum[i] for i in range(3))
        subs[name] = members
        sums[name] = total
    return subs, sums


def _geo_reach(features, origin, names):
    """一组骨相对某点的最大几何跨度（不看骨长）。

    不能再用「骨长链」当长度：3ds Max / 镜 这类导出的骨骼 head 是真的、
    tail 却塌缩在 head 附近（镜 thigh 自身骨长 0.026H，而整条腿几何跨度
    0.60H），用骨长之和会把正常双腿算成 0.11H，被 0.30H 门槛判成「不是腿」。
    """
    best = 0.0
    for name in names:
        feature = features.get(name)
        if feature is None:
            continue
        best = max(best, _vlen(_vsub(feature.head, origin)))
    return best


def _geo_chain_len(features, name, memo):
    """沿子骨往下最长一条链的骨长之和——量「这条分支到底有多长」。"""
    if name in memo:
        return memo[name]
    best = 0.0
    for child in sorted(features[name].children):
        if child in features:
            best = max(best, _geo_chain_len(features, child, memo))
    memo[name] = features[name].length + best
    return memo[name]


def _geo_pairs(features, subs, sums, scale):
    """找出所有「镜像分叉」：同一父骨下两根成对的分支。"""
    if scale <= 1e-9:
        return []
    memo = {}
    pairs = []
    for node in sorted(features):
        kids = sorted(c for c in features[node].children if c in features)
        if len(kids) < 2:
            continue
        origin = features[node].head
        for i, a in enumerate(kids):
            for b in kids[i + 1:]:
                sa, sb = subs[a], subs[b]
                if min(len(sa), len(sb)) < 2:
                    continue
                if min(len(sa), len(sb)) / len(sa if len(sa) > len(sb) else sb) < 0.55:
                    continue
                la, lb = features[a].length, features[b].length
                if max(la, lb) > 1e-9 and min(la, lb) / max(la, lb) < 0.4:
                    continue
                da = _vlen(_vsub(features[a].head, origin))
                db = _vlen(_vsub(features[b].head, origin))
                if max(da, db) > 1e-9 and min(da, db) / max(da, db) < 0.5:
                    continue
                ca = tuple(x / len(sa) for x in sums[a])
                cb = tuple(x / len(sb) for x in sums[b])
                va = _vsub(ca, origin)
                vb = _vsub(cb, origin)
                if min(_vlen(va), _vlen(vb)) < 1e-9:
                    continue
                if max(_vlen(va), _vlen(vb)) / min(_vlen(va), _vlen(vb)) > 1.8:
                    continue
                attach_a = _vsub(features[a].head, origin)
                attach_b = _vsub(features[b].head, origin)
                sep = _vsub(attach_b, attach_a)
                mid = tuple(attach_a[i] + attach_b[i] for i in range(3))
                sep_len, mid_len = _vlen(sep), _vlen(mid)
                perp = (abs(_vdot(sep, mid)) / (sep_len * mid_len)
                        if sep_len > 1e-9 and mid_len > 1e-9 else 0.0)
                dir_a = _vunit(_vsub(features[a].tail, features[a].head))
                dir_b = _vunit(_vsub(features[b].tail, features[b].head))
                anti = (dir_a is not None and dir_b is not None
                        and _vdot(dir_a, dir_b) < -0.3)
                symmetric = sep_len >= 0.03 * scale and perp <= 0.35
                if not (anti or symmetric):
                    continue
                pairs.append({
                    "node": node, "a": a, "b": b,
                    "weight": min(len(sa), len(sb)),
                    "limb": min(_geo_reach(features, origin, sa),
                                _geo_reach(features, origin, sb)),
                    "va": va, "vb": vb,
                    "sub": sa | sb,
                    "mid": tuple((features[a].head[i] + features[b].head[i]) * 0.5
                                 for i in range(3)),
                })
    pairs.sort(key=lambda p: (-p["weight"], p["node"], p["a"], p["b"]))
    return pairs


def _geo_lateral(features, names, origin, axis):
    """一组骨相对躯干轴的最大横向伸展（垂直距离）。"""
    best = 0.0
    for name in sorted(names):
        rel = _vsub(features[name].head, origin)
        perp = tuple(rel[i] - axis[i] * _vdot(rel, axis) for i in range(3))
        best = max(best, _vlen(perp))
    return best


def parse_body_plan(features):
    """从骨点位置解析人形身体划分，返回 dict 或 None。

    返回 {"up", "side", "arm", "leg", "torso", "arm_roots", "leg_roots",
          "confident", "detail"}；解析不出人形（头部/道具/毛发骨架）返回 None。
    """
    if not features or len(features) < 8:
        return None
    subs, sums = _geo_subtrees(features)
    heads = [tuple(f.head) for f in features.values()]
    scale = sum(
        (max(p[i] for p in heads) - min(p[i] for p in heads)) ** 2
        for i in range(3)) ** 0.5
    if scale <= 1e-9:
        return None
    pairs = _geo_pairs(features, subs, sums, scale)
    if not pairs:
        return None

    # ① 定腿：两根分支互相平行且垂得最远的那组
    leg = None
    for pair in pairs:
        ua, ub = _vunit(pair["va"]), _vunit(pair["vb"])
        if ua is None or ub is None:
            continue
        if _vdot(ua, ub) < GEO_LEG_MAX_COS:
            continue
        down = _vunit(tuple(ua[i] + ub[i] for i in range(3)))
        if down is None:
            continue
        reach = max(_vdot(_vsub(features[n].head, pair["mid"]), down)
                    for n in sorted(pair["sub"]))
        if reach < GEO_LEG_MIN_REACH * scale:
            continue
        if leg is None or reach > leg[0]:
            leg = (reach, pair, down)
    if leg is None:
        return None
    _, leg_pair, down = leg
    up = tuple(-x for x in down)

    values = [_vdot(tuple(f.head), up) for f in features.values()]
    low, high = min(values), max(values)
    H = high - low
    if H <= 1e-9:
        return None
    leg_mid = leg_pair["mid"]
    below = _vdot(leg_mid, up) - low
    leg_lateral = _geo_lateral(features, leg_pair["sub"], leg_mid, up)
    if below < GEO_LEG_MIN_BELOW * H or leg_pair["limb"] < GEO_LEG_MIN_LIMB * H:
        return None

    # ② 定胳膊：横向展幅远超胯宽、顶端高于腿根、链够长
    arm = None
    for pair in pairs:
        if pair is leg_pair or pair["sub"] & leg_pair["sub"]:
            continue
        if pair["limb"] < GEO_ARM_MIN_LIMB * H:
            continue
        top = max(_vdot(tuple(features[n].head), up) for n in sorted(pair["sub"]))
        if high - top < GEO_ARM_MIN_ABOVE * H:
            continue
        if top - _vdot(leg_mid, up) < GEO_ARM_MIN_RISE * H:
            continue
        lateral = _geo_lateral(features, pair["sub"], leg_mid, up)
        if lateral < GEO_ARM_MIN_LATERAL * leg_lateral:
            continue
        score = lateral * pair["limb"]
        if arm is None or score > arm[0]:
            arm = (score, pair, lateral)
    if arm is None:
        return None
    _, arm_pair, arm_lateral = arm

    # ③ 侧轴 = 两根同源分支的分离方向（去掉沿躯干轴的分量）
    lat = _vsub(arm_pair["va"], arm_pair["vb"])
    lat = tuple(lat[i] - up[i] * _vdot(lat, up) for i in range(3))
    side = _vunit(lat)
    if side is None:
        return None

    arms, legs = set(arm_pair["sub"]), set(leg_pair["sub"])
    torso = set(features) - arms - legs
    confident = (leg_pair["limb"] >= GEO_CONF_LEG_LIMB * H
                 and arm_pair["limb"] >= GEO_CONF_ARM_LIMB * H
                 and arm_lateral >= GEO_CONF_LATERAL * leg_lateral
                 and arm_pair["weight"] >= GEO_CONF_MIN_BONES
                 and leg_pair["weight"] >= GEO_CONF_MIN_BONES
                 and len(arms) >= GEO_CONF_MIN_BONES
                 and len(legs) >= GEO_CONF_MIN_BONES)
    detail = "臂%s/%s 腿%s/%s 臂展%.2f 置信%s" % (
        arm_pair["node"], arm_pair["a"], leg_pair["node"], leg_pair["a"],
        arm_lateral / leg_lateral if leg_lateral > 1e-9 else 0.0,
        "高" if confident else "低")
    return {
        "up": up, "side": side,
        "arm": arms, "leg": legs, "torso": torso,
        "arm_roots": (arm_pair["a"], arm_pair["b"]),
        "leg_roots": (leg_pair["a"], leg_pair["b"]),
        "confident": confident, "detail": detail,
    }


REGION_SNAP_RATIO = 0.025

# 髋检测（_branch_leg_shape）里「一条子分支像不像腿」的区间，按身高归一。
# 只服务姿势判定，域划分本身不再用它。
REGION_LEG_ATTACH = (0.20, 0.68)
REGION_LEG_REACH = (0.20, 0.70)
REGION_LEG_LOW = 0.30

# ── 域划分：从脚往上看 ────────────────────────────────────────────────
# 一条读法走完：最低处成对的双脚 → 两条腿的交汇点 = 髋 → 沿中轴向上 →
# 全身朝两侧伸得最远的一对 = 双臂 → 剩下的全部是躯干。
# 下面三个数是这条读法里仅有的三个「多长算伸出去」「左右算不算一对」的
# 尺度，全部相对身高，不看骨名。
ARM_MIN_REACH = 0.10       # 一根肢体至少伸到离中线 10% 身高，才算「朝两侧伸出去」
ARM_PAIR_RATIO = 0.7       # 左右两条的伸展量相差不超过 30% 才算一对
ARM_MIN_ATTACH = 0.60      # 肩必须挂在 60% 身高以上；手指也成对，但它们在 0.55H 一带


def _subtree_stats(features, up_axis, side_axis, midline):
    """一次后序扫描：每根骨的「子树最外侧距离」和「子树最高点」。

    旧写法对每根骨都调一次 _subtree_bones，蒂法 2907 骨那套直接退化成
    O(N²)，实测把 Blender 跑崩（0xC0000005）。这里按深度从深到浅累加，
    全程 O(N)，也是后面所有「往外伸多远 / 能到多高」的唯一数据源。
    """
    order = sorted(features, key=lambda name: -features[name].depth)
    lateral, top = {}, {}
    for name in order:
        feature = features[name]
        best_l = abs(feature.head[side_axis] - midline)
        best_t = feature.head[up_axis]
        for child in feature.children:
            if child in features:
                if lateral[child] > best_l:
                    best_l = lateral[child]
                if top[child] > best_t:
                    best_t = top[child]
        lateral[name] = best_l
        top[name] = best_t
    return lateral, top


def _arms_of_body(features, blocked, up_axis, side_axis, midline, height, low,
                  lateral):
    """全身伸得最远的一对 = 左右臂（不要求它挂在躯干链上）。

    人的读法：手臂是身体朝两边伸得最远的两个东西。实测臂 0.30~0.35H，
    裙摆 0.11~0.18H，马尾 0.05~0.09H，差一个量级。

    这一步故意不依赖「躯干链」：蒂法那套 1820 骨的 rig 脊柱父链是断的
    （真实脊柱不挂在髋的子树里），顺着父链永远走不到肩，但肩本身摆在
    那里、照样是全身最外的一对。所以把搜索范围放到整具骨架，只排除已经
    认掉的腿。
    """
    if height <= 1e-9:
        return []
    best = None
    for name, feature in features.items():
        sides = {-1: [], 1: []}
        for child in feature.children:
            if child not in features or child in blocked:
                continue
            reach = lateral[child]
            if reach < ARM_MIN_REACH * height:
                continue
            offset = features[child].head[side_axis] - midline
            sides[1 if offset >= 0 else -1].append((reach, child))
        if not sides[-1] or not sides[1]:
            continue
        reach_l = max(sides[-1])[0]
        reach_r = max(sides[1])[0]
        if min(reach_l, reach_r) < ARM_PAIR_RATIO * max(reach_l, reach_r):
            continue
        # 肩必须在上半身；手指也成对且伸得远，但它们在 0.55H 一带，用这条排除
        attach = min((features[max(sides[s])[1]].head[up_axis] - low) / height
                     for s in (-1, 1))
        if attach < ARM_MIN_ATTACH:
            continue
        score = (min(reach_l, reach_r), attach)
        if best is None or score > best[0]:
            best = (score, (-1, max(sides[-1])[1]), (1, max(sides[1])[1]))
    if best is None:
        return []
    return [best[1], best[2]]


def _torso_axis_from_hip(features, hip, legs, up_axis, side_axis, midline):
    """从髋往上走到头：在「能走到的上限」里选能走到最高的那条路。

    人的读法：从脚看到髋，再顺着最中间那根往上走；某条支走两步就断了
    （绑定骨架里的 Helper 辅助骨就是这样），人会回头换旁边那条继续往上，
    而不是停在半腰。所以不是每步贪一个子骨，而是看「顺着它最终能到多
    高」——走到顶的那条路就是躯干。用一次后序扫描算完，O(N)。

    头发、耳环、眼控为什么还是会带进一两根：它们的发根确实比头顶高一丁
    点，而且从中线长出来，几何上和颈、头没有区别。实测多带 1~2 根不影响
    任何字段，所以不再为它加判据。
    """
    blocked = set()
    for root in legs:
        blocked.update(_subtree_bones(features, root))
    order = sorted(features, key=lambda name: -features[name].depth)
    top, dev, step = {}, {}, {}
    for name in order:
        feature = features[name]
        best = (feature.head[up_axis], 0.0, None)
        for child in feature.children:
            if child not in features or child in blocked:
                continue
            candidate = (max(top[child], feature.head[up_axis]),
                         dev[child] + abs(features[child].head[side_axis]
                                          - midline),
                         child)
            if (candidate[0], -candidate[1]) > (best[0], -best[1]):
                best = candidate
        top[name] = best[0]
        dev[name] = best[1]
        step[name] = best[2]
    chain = [hip]
    guard = 0
    while step.get(chain[-1]) is not None and guard < 4096:
        chain.append(step[chain[-1]])
        guard += 1
    return chain


def regions_from_bottom_up(features, up_axis=2, side_axis=0, midline=None):
    """把「脚→髋→向上→肩」这一遍读法直接变成域划分。

    产物结构固定为 arm / leg / torso / source / detail 五项：腿域一定是
    「脚往上到髋」的那两条，臂域一定是全身伸得最远的一对，其余全归躯干。
    """
    if not features:
        return None
    low, high, height = height_basis(features, up_axis)
    if height <= 1e-9:
        return None
    if midline is None:
        midline = detect_midline(features, side_axis, up_axis)
    plan = parse_bottom_up(features, up_axis, side_axis, midline)
    if plan is None:
        return None
    if not plan["arms"] or len(plan["legs"]) != 2:
        return None
    arms = _paired_regions(features, [root for _s, root in plan["arms"]],
                           side_axis, midline, height)
    legs = _paired_regions(features, list(plan["legs"]),
                           side_axis, midline, height)
    if not arms or not legs:
        return None
    regions = {"arm": arms, "leg": legs}
    limb_all = _snap_region_points(
        features, regions, height, up_axis, side_axis, midline)
    regions["torso"] = set(features) - limb_all
    regions["source"] = "bottom_up"
    regions["detail"] = "脚→髋(%s)→向上：臂%d/%d 腿%d/%d 躯干%d" % (
        plan["hip"], len(arms["left"]), len(arms["right"]),
        len(legs["left"]), len(legs["right"]), len(regions["torso"]))
    return regions


def fit_regions_unified(features, up_axis=2, side_axis=0, midline=None):
    """唯一的入口：只有一套读法，从脚往上看到肩。

    整套域划分就是一件事：脚 → 髋 → 沿中轴往上 → 从中轴长出双臂，
    剩下的全部是躯干。没有候选枚举、没有逐项打分、没有第二套算法兜底，
    读不出来就返回 None，交给上层既有的「没有域就用宽松约束」分支，
    而不是换一种读法再算一遍。
    """
    try:
        return regions_from_bottom_up(features, up_axis, side_axis, midline)
    except Exception:                                   # noqa: BLE001
        return None


def parse_bottom_up(features, up_axis=2, side_axis=0, midline=None):
    """从脚往上看：脚 → 汇合点（髋）→ 沿中线向上到头顶。

    这是人的第二种读法，也是自下而上唯一可靠的一条路：脚一定在最底下、
    左右一定分开，两条腿各自往上走，第一次汇合的地方就是髋——不需要任何
    「谁叫 hip」的知识。拿到髋以后，往上只要跟着最贴中线的那根骨走，
    甩到两边的（手臂）自然不在链上。

    返回 {"hip", "legs": (左根, 右根), "torso": [hip..头]}；找不到成对脚
    或汇合点不在下半身时返回 None。
    """
    if not features:
        return None
    low, high, height = height_basis(features, up_axis)
    if height <= 1e-9:
        return None
    if side_axis is None:
        side_axis = 0
    if midline is None:
        midline = detect_midline(features, side_axis, up_axis)
    hip, legs = _find_hip_by_feet(features, up_axis, low, height, side_axis)
    if hip is None or len(legs) < 2:
        return None
    torso = _torso_axis_from_hip(
        features, hip, legs, up_axis, side_axis, midline)
    blocked = set(torso)
    for root in legs:
        blocked.update(_subtree_bones(features, root))
    lateral, _top = _subtree_stats(features, up_axis, side_axis, midline)
    arms = _arms_of_body(features, blocked, up_axis, side_axis, midline,
                         height, low, lateral)
    return {"hip": hip, "legs": tuple(legs), "torso": torso,
            "arms": tuple(arms)}


def _paired_regions(features, roots, side_axis, midline, height):
    """把一对左右分叉展开成子树区域，并按 head 点集的实际侧向位置分左右。"""
    if not roots or len(roots) != 2:
        return None
    regions = []
    for root in roots:
        members = _subtree_bones(features, root)
        if not members:
            return None
        lateral = sum(features[name].head[side_axis]
                      for name in members) / len(members)
        regions.append((lateral, members))
    regions.sort(key=lambda item: item[0], reverse=True)
    if regions[0][0] - regions[1][0] < height * 0.02:
        return None
    return {"left": regions[0][1], "right": regions[1][1]}


def _snap_region_points(features, regions, height, up_axis, side_axis, midline):
    """把父链外的骨按 head 位置吸附到拟合区域。

    Rigify 的 ORG/DEF/IK 链不一定是同一棵子树，但同名关节的 head 基本
    重合。区域先由人形分叉的连续子树确定，再吸收离种子点足够近、且位于
    同侧的游离骨；中轴附近的骨永远留给躯干，避免把颈/胸吸进肩域。
    """
    all_limb = set().union(*(members for group in ("arm", "leg")
                             for members in regions[group].values()))
    seeds = {}
    for group in ("arm", "leg"):
        for side in ("left", "right"):
            key = group + "_" + side
            seeds[key] = [features[name].head
                          for name in sorted(regions[group][side])]
    tolerance = height * REGION_SNAP_RATIO
    for name in sorted(features):
        if name in all_limb:
            continue
        feature = features[name]
        offset = feature.head[side_axis] - midline
        # 中轴附近的骨默认留给躯干（避免颈/胸被吸进肩域）。但锁骨内端
        # 本来就贴着中轴：它与臂域种子的 head 完全重合（Rigify 的
        # DEF/ORG/bn 三套肩骨 head 相同），只是因为 x 小于 1.5% 身高
        # 被这条挡住，导致肩字段整列空。若该骨离某个臂域种子极近
        # （远小于常规吸附容差），说明它就是同一关节的另一套骨，
        # 允许吸附；颈/胸离肩种子远，不会被误收。
        on_midline = abs(offset) < height * 0.015
        if on_midline:
            # 中轴骨不能用 offset 符号定左右：左右肩内端都在中轴附近，
            # 符号会把右肩吸进左臂域（实测 right_upper_arm 拿到
            # bn_upperarm01.L，整条右臂串到左侧）。改按「离哪侧种子更近」。
            candidates = []
            for group in ("arm", "leg"):
                for side in ("left", "right"):
                    key = group + "_" + side
                    distance = min((math.dist(feature.head, point)
                                    for point in seeds[key]), default=None)
                    if distance is not None:
                        candidates.append((distance, key))
            if not candidates:
                continue
            best_distance, best_key = min(candidates)
            # 只有几乎与某个域重合才豁免中轴保护，颈/胸不会被误收
            # （它们离肩种子远，实测 0.88 身高 vs 容差 0.16）。
            if best_distance > tolerance * 0.1:
                continue
        else:
            expected = "left" if offset > 0 else "right"
            best_key, best_distance = None, None
            for group in ("arm", "leg"):
                key = group + "_" + expected
                distance = min((math.dist(feature.head, point)
                                for point in seeds[key]), default=None)
                if distance is not None and (best_distance is None
                                             or distance < best_distance):
                    best_key, best_distance = key, distance
            if best_key is None or best_distance > tolerance:
                continue
        group, side = best_key.split("_", 1)
        regions[group][side].add(name)
        all_limb.add(name)
    return all_limb


def body_plan_rejects(field, feature, plan):
    """几何身体划分的跨域否决。

    只挡**结构性错误**——「腿里的骨当上臂」。注意方向：只否决「另一侧肢体
    域里的骨」，**不要求**候选必须在臂域/腿域内。实测全量 193 套里，后者
    会把一对 IK/控制骨（足IK、foot.roll 之类长在腿外、名字却叫「足」的骨）
    一起挡掉，filled 净减 81；而前者才是真正想挡的错误搭配。
    plan 为 None（解析失败或低置信）时一律放行。
    """
    if not plan:
        return False
    category = _category(field)
    if category in ("shoulder", "upper_arm", "lower_arm", "hand"):
        return feature.name in plan["leg"]
    if category in ("thigh", "calf", "foot", "toe"):
        return feature.name in plan["arm"]
    # 躯干类不在这里挡：躯干候选已经有 torso_domain / 脊柱链两道约束，
    # 再加一道「四肢域内的骨不能当躯干」实测会误伤服装子骨架（一件内衣的
    # 下半身骨落在腿域里），全量 193 套里换来 1 个核心骨变空、没有收益。
    return False


def classify_skeleton(features, span, side_axis=None, up_axis=2, spine=None):
    """判断骨架属于哪种体型，返回 (kind, detail)。

    非人形骨架（尾巴、道具、单件服装、毛发、睫毛）没有对应的解剖链，
    用 64 个 MMD 字段硬套只会得到「高分错配」——实测 184 处链断裂里
    大部分落在这一类骨架上；它们还会污染批量统计（把平均填充率拉低，
    让调参看不出真实变化）。所以先分类，再说准确率。

    判据全部是结构性的，不认具体命名：
      ① 躯干：脊柱主链 ≥3 节，且纵向跨度 ≥ 骨架高度的 20%；
      ② 对称：命名成对的左右骨 ≥2 对；
      ③ 四肢：脊柱链**之外**分出 ≥4 条含 3 根以上骨的分支
         （两臂两腿；不按"分支高度"分区——脊柱链的起止点本身
         就可能判歪，位置判据会把真人形算成单腿）。
    ①+②+③ → humanoid；①或② 但四肢不全 → partial（半身 / 单件服装）；
    既无对称又无分支 → non_humanoid（尾巴 / 道具 / 毛发）。

    注意两点：
    - pair_count 必须用 include_middle 口径。tsukushi 主骨架的左右是
      "arm left elbow" 词序式，旧口径只数出 2 对，直接把真人形判成 partial。
    - limbs 只数**脊柱链之外**的分支：沿链自身的连续子骨不算分支
      （尾巴骨架曾因此算出 20 条"四肢"，被判成人形）。
    """
    if not features or span <= 0:
        return SKELETON_NON_HUMANOID, "无骨骼"
    spine = spine if spine is not None else (detect_spine_chain(features, up_axis)
                                             or set())
    spine_names = [name for name in spine if name in features]
    spine_height = 0.0
    if spine_names:
        values = [features[name].head[up_axis] for name in spine_names]
        spine_height = max(values) - min(values)
    has_torso = len(spine_names) >= 3 and spine_height >= span * 0.20

    pair_count = len(_named_side_pairs(features, include_middle=True))

    branches = 0
    for name in spine_names:
        for child in features[name].children:
            if child not in features or child in spine:
                continue
            if len(_subtree_bones(features, child)) >= 3:
                branches += 1

    detail = (f"spine={len(spine_names)} "
              f"h={(spine_height / span if span else 0.0):.2f} "
              f"pairs={pair_count} limbs={branches}")
    if pair_count < 2 and branches < 2:
        return SKELETON_NON_HUMANOID, detail
    if has_torso and pair_count >= 2 and branches >= 4:
        return SKELETON_HUMANOID, detail
    return SKELETON_PARTIAL, detail


def detect_left_positive(features, side_axis):
    """左 = 侧轴正半轴（X 符号），五线结构下不再看命名。

    五线解析把两条手臂/腿按相对中线的 X 符号分成左右：正半轴一律
    记作左侧，这是 Blender / MMD 的通行朝向约定（角色面向 -Y）。
    单侧、无脊柱等退化骨架也照此约定，避免「按名字判左右」在命名
    混乱时把整副骨架判反。
    """
    return True


def detect_midline(features, side_axis=None, up_axis=2):
    """身体中轴：五线解析里脊柱骨头部侧坐标的中位数。

    脊柱是「脊柱 + 双臂 + 双腿」的主干，取它的分叉以上部分不会被
    单侧头发/裙摆/武器拉偏，也不需要左右命名。解析不出完整五线时
    依次回退命名配对中点、侧向跨度中点（兼容骨数很少的测试/碎片）。
    """
    if not features:
        return 0.0
    if side_axis is None:
        side_axis = 0
    lines = detect_five_lines(features, up_axis, side_axis)
    if lines["spine"] and lines["score"] >= 2:
        return lines["midline"]
    pairs = _named_side_pairs(features, include_middle=True)
    if pairs:
        midpoints = []
        for left_name, right_name in pairs:
            a = features[left_name].head[side_axis]
            b = features[right_name].head[side_axis]
            midpoints.append((a + b) * 0.5)
        if midpoints:
            return _median(midpoints)
    values = sorted(feature.head[side_axis] for feature in features.values())
    return (values[0] + values[-1]) * 0.5 if values else 0.0


def detect_symmetry(features, span, side_axis=None, up_axis=2):
    """判断骨架左右是否对称，返回 (是否对称, 最大配对误差)。

    五线解析给出两臂/两腿后，左右线内按顺序一一配对：姿态不对称
    （举单手）时对应骨位置差很大，误差自然超过容差，不依赖命名。
    解析不出完整五线时回退命名配对（老行为），配对太少则保守禁用。
    """
    if not features or span <= 0:
        return True, 0.0
    if side_axis is None:
        side_axis = 0
    lines = detect_five_lines(features, up_axis, side_axis)
    if lines["score"] >= 2 and lines["pairs"]:
        return lines["symmetric"], lines["error"]
    pairs = _named_side_pairs(features)
    if len(pairs) < 3:
        return False, 0.0
    midline = detect_midline(features, side_axis, up_axis)
    worst = 0.0
    for left_name, right_name in pairs:
        a = features[left_name].head
        b = features[right_name].head
        error = abs((a[side_axis] - midline) + (b[side_axis] - midline))
        for axis in range(3):
            if axis != side_axis:
                error += 0.5 * abs(a[axis] - b[axis])
        worst = max(worst, error / span)
    return worst <= MIRROR_TOLERANCE, worst


# ------------------------------------------------------- 手指几何身份推断

# 手指推断的几何参数
FINGER_CHAIN_MIN = 2         # 一根手指至少 2 节骨才成链

# 「该骨下挂的指链数」上限。用途只有一个：排除明显不是手的部位
# （眼球挂十几条、马尾挂几十条小骨链）。它**不是**指头数量的上限，
# 也不是 MMD 类别数的上限——骨架上挂几条链由几何决定。
# 取值宽松（人手最多 5 指，留出分叉展开的余量），少指/多指模型都不受影响。
MAX_PALM_CHAINS = 8

FINGER_LEN_RATIO = 0.060     # 单节指骨长度 / 身高 的上限

THUMB_ANGLE_DEG = 25.0       # 拇指与四指平均方向的最小夹角

# 阈值边上那类手势（手掌张开、拇指夹角偏小）的补判门槛：候选拇指的
# 偏离角至少要这么多，且要达到次高偏离链的这么多倍，才算判得出。
THUMB_FALLBACK_DEG = 15.0
THUMB_FALLBACK_RATIO = 1.25

FINGER_PARALLEL_DEG = 40.0   # 判定「彼此平行」的夹角容差


# MMD 的手指类别：拇指 + 食指/中指/无名指/小指，共 5 类。
# 这是**映射目标**，不是对骨架的假定：
#   - 骨架手指数 ≤ 5：全部映射，从拇指侧起依次对应
#     index → middle → ring → pinky，不足的自然留空；
#   - 骨架手指数 > 5：取离拇指最近的 5 类，多余的舍去（异常骨架）。
FINGER_ORDER = ("index", "middle", "ring", "pinky")

MMD_FINGER_COUNT = len(FINGER_ORDER) + 1   # 含拇指，共 5 类


def _chain_from_root(features, root_name, max_len):
    """从指定骨出发向下取一条细长链（含根骨本身），遇分叉或超长即止。"""
    root = features.get(root_name)
    if root is None:
        return None
    chain = [root_name]
    node = root
    for _ in range(32):
        children = [c for c in node.children
                    if c in features and features[c].length <= max_len]
        if len(children) != 1:      # 末端或分叉：到此为止
            break
        node = features[children[0]]
        chain.append(children[0])
    return chain if len(chain) >= FINGER_CHAIN_MIN else None


def _borrow_thumb_chain(features, palm, max_len, chains):
    """掌骨下只收到四指时，向上一级（腕）借拇指链。

    MMD/PMX 的标准结构里 親指０ 挂在 手首（腕）下、与 手先（掌）平级，
    掌骨子树永远只收得到另外四指。缺了拇指，「偏离主方向最大者即拇指」
    只能在四指里硬挑——手指微张时最外侧的小指偏离最大，于是小指被当成
    拇指，其余四指整体错位（实测 右親指０ 被 右小指０ 顶掉）。

    只借一根，且要求它和已有指链长度可比，避免把挂点、辅助骨当拇指。
    """
    parent_name = getattr(palm, "parent", None)
    parent = features.get(parent_name) if parent_name else None
    if parent is None or not chains:
        return None
    longest = max((features[c[0]].length for c in chains if c[0] in features),
                  default=0.0)
    if longest <= 1e-9:
        return None
    best = None
    for child_name in parent.children:
        if child_name == palm.name or child_name not in features:
            continue
        child = features[child_name]
        if child.length > max_len:
            continue
        # 与同手掌最长指链的根骨长度可比（拇指天然偏短，阈值同 _collect）
        if child.length < longest * 0.35:
            continue
        chain = _chain_from_root(features, child_name, max_len)
        if chain is None:
            continue
        if best is None or len(chain) > len(best):
            best = chain
    return best


def _collect_finger_chains(features, palm, max_len):
    """收集挂在这根手掌骨下的细长骨链（每条链从第 1 节到末端）。

    必须支持**分叉**：有些骨架的手掌不是直接挂五根手指，而是先经过
    一块「掌骨」（如握拳时的 Fist），由它再分出两根手指
    （D 指、E 指都挂在 Fist 下）。若只沿单一子链走，会丢掉其中一根。

    做法：从手掌的直接子骨出发，若该子骨自身还挂着多根细长骨，
    则它下面是分叉点，每个分支各成一条链。
    """
    chains = []

    def walk(node_name, chain):
        """沿当前骨向下走，收集所有末端路径。

        分叉点（挂着多根细长骨的骨，如握拳掌骨 Fist）本身不是手指节，
        它下面的每个分支各成一条链，故不把分叉点加进链里。
        """
        node = features.get(node_name)
        if node is None:
            return
        children = [c for c in node.children
                    if c in features and features[c].length <= max_len]
        if not children:
            if len(chain) >= FINGER_CHAIN_MIN:
                chains.append(chain)
            return
        if len(children) > 1:
            # 分叉点：不进链，从各分支继续
            for child in children:
                walk(child, [child])
            return
        walk(children[0], chain + [children[0]])

    for child_name in palm.children:
        child = features.get(child_name)
        if child is None or child.length > max_len:
            continue
        walk(child_name, [child_name])

    # 根骨长度过滤：与同手掌最长链的根骨长度可比才算指骨。
    # 小指天然比拇指短（Gley 实测 0.47），故阈值取 0.35；
    # 烘焙辅助链、挂点这类极短小骨（Gley 的 Bake 链 0.14）会被排除。
    if len(chains) >= 2:
        longest = max(features[chain[0]].length for chain in chains)
        if longest > 1e-9:
            chains = [chain for chain in chains
                      if features[chain[0]].length >= longest * 0.35]
    return chains


def _find_palm_bones(features, span, side_axis=0):
    """找出手掌骨：拥有多条「指状」细长骨子链的骨。

    判据（不依赖命名）：
      - 直接挂着 >= 3 条细长骨链（子骨自身不长、且往下还有细长骨节）；
      - 这些子链的根骨彼此靠近（聚在手掌末端的一小片区域），
        以排除头发/布料/武器挂点这类同样挂着多条细链但根部分散的辅助骨；
      - 手掌位于身体末端：其自身在骨架中的深度很深（手臂/腿的末端），
        以排除胸腔、头部、骨盆这些位于身体中段的挂点。

    这样手指链天然以手掌的子骨为起点，手掌本身不会被算进手指链，
    节序号也不会错位。
    """
    if span <= 0:
        return set()
    # 有蒙皮时手掌由接缝认定（与手指推断同一套证据）。
    tables = _seam_tables(features)
    if tables is not None:
        return _palms_by_seam(features, span, side_axis, tables)
    max_len = FINGER_LEN_RATIO * span
    max_depth = max((f.depth for f in features.values()), default=0)
    if max_depth <= 0:
        return set()
    # 脊柱链只有在真的走到头顶时才可信——半身/单手骨架（测试用的合成
    # 骨架、只有上半身的扫描件）里它会被臂骨带偏，此时不启用下面的
    # 「挂在脊柱上的不是手」过滤。
    spine = detect_spine_chain(features)
    if max((features[n].z_pct for n in spine), default=0.0) < 0.8:
        spine = set()
    palms = set()
    for name, feature in features.items():
        chains = _collect_finger_chains(features, feature, max_len)
        # 链数下限：至少要有 3 条才谈得上手指。
        # 上限只用于排除「明显不是手」（眼球、马尾挂几十条链），
        # 不作为指头数量的假定。
        if len(chains) < 3 or len(chains) > MAX_PALM_CHAINS:
            continue
        # 手掌在骨架末端：自身深度够大。比例取 0.30——xps 转出的骨架
        # 常多一根占位根骨（DNF 本体里 02A Body 与 G Root 并列为根），
        # 全身深度各 +1，手掌的比例就从 0.36 掉到 0.33，原来的 0.35
        # 会把手掌整个刷掉，连带躯干字段全空。
        if feature.depth < max_depth * 0.30:
            continue
        # 手掌必须在身体侧面。下巴/嘴唇也会挂着多条短、密集、近乎平行的
        # 子链（蒂法 MCH-Jaw_top 有 6 条、MCH-Jaw_bottom 有 5 条），仅靠
        # 「像五指」会把它们误判成手；但它们自身贴在中轴上，而任何姿态的
        # 手掌都明显偏离中轴。这条几何约束在划域之前就把面部假手掌挡住。
        if abs(feature.head[side_axis]) < FIVE_LINE_MIN_BRANCH * span:
            continue
        # 分叉必须发生在**手掌这一层**：手直接挂着 3 根以上细长骨，
        # 而前臂只挂手掌一根（它的 6 条链是穿过手掌数出来的），两者
        # 深度只差一层、方向完全一致，只有这条能分开。DNF 的拇指/无名
        # 指另挂在 Fist 下，手掌仍直挂 A/B/C 三根，故门槛取 3 不取 5。
        direct = [c for c in feature.children
                  if c in features and features[c].length <= max_len]
        if len(direct) < 3:
            continue
        roots = [features[chain[0]] for chain in chains]
        # 根部聚集度：各链根都应靠近手掌骨（手掌末端的同一小片区域），
        # 以排除头发/布料/武器挂点这类根部分散的辅助骨。
        # 手指张开时根距可达手掌长的数倍，故容差放宽到 4 倍手掌长。
        reach = max(feature.length, max_len * 0.5) * 4.0
        spread = 0.0
        for i in range(len(roots)):
            for j in range(i + 1, len(roots)):
                distance = _vlen(_vsub(roots[i].head, roots[j].head))
                spread = max(spread, distance)
        if spread > reach:
            continue
        # 方向一致性：真手指里除拇指外其余近乎平行，且存在唯一偏离者
        # （拇指）。头发、眼球这类挂点的子链方向杂乱，据此排除。
        # 这里用「能带出最多平行链的方向 + 偏离者数量」来判，
        # 不依赖链的数量。
        directions = []
        for chain in chains:
            direction = _chain_head_dir(features, chain)
            if direction is not None:
                directions.append(direction)
        if len(directions) < 3:
            continue
        best_parallel = 0
        for reference in directions:
            aligned = sum(1 for d in directions
                          if _vdot(d, reference) >= math.cos(
                              math.radians(FINGER_PARALLEL_DEG)))
            best_parallel = max(best_parallel, aligned)
        if best_parallel < 2:
            continue  # 连两条都平行不了，方向杂乱，不是手
        # 手掌的父骨是前臂，不在脊柱上。帽子、胸腔装饰、裙摆这些
        # 「挂几条细链又聚在一小片」的部位全挂在脊柱链的骨（头、胸、
        # 骨盆）下面——漫游实测 GU Hat 8 条帽穗挂 Head 下、GDP Chest
        # Scl 15 条胸饰挂 Chest 下，它们通过前面所有几何判据，会把
        # 手指推断带偏到衣领骨上。
        if feature.parent in spine:
            continue
        palms.add(name)
    return palms


def _chain_head_dir(features, chain):
    """链条从根到梢的方向（用根骨与末骨 head 之差）。"""
    root = features.get(chain[0])
    tip = features.get(chain[-1])
    if root is None or tip is None:
        return None
    direction = _vsub(tip.head, root.head)
    if _vlen(direction) < 1e-9:
        return None
    return _vunit(direction)


# ------------------------------------------------------------------ 蒙皮接缝
# 同一顶点同时受两根骨影响，说明这两根骨在同一块皮肤上相邻。手掌是一整
# 块由掌骨承重的皮肤，五根手指的第 1 节都长在它上面，于是在蒙皮上留下
# 「一根骨对多条指链」的连续接缝；前臂、腕、头发挂点、胸饰都没有这种
# 接缝。这条证据与骨长、链数、包围盒无关，是「模型已经绑好」这件事本身
# 的产物，所以只在真有蒙皮数据时启用。
SEAM_WEIGHT = 0.01        # 同一顶点上两骨权重都超过它才算接缝
SEAM_MIN_VERTS = 50       # 候选手掌至少要有这么多受影响顶点（指骨量级）
SEAM_COVER_MIN = 4        # 手掌至少要接上这么多条指链（本侧不足时按链数降）
# 手掌的高度约束（`_palm_by_seam` 与 `detect_side_axis_by_palms` 共用）：
# 足部骨（趾 0.01~0.02、跖骨 0.02~0.05、踝 0.04~0.06）同样挂着多条细链，
# 接缝覆盖数与手掌打平，蒙皮顶点更多时还会靠接缝总数反超
# （DAZ Genesis 8 实测 lToe 2827 > lHand 1166）。
# 0.10 = 脚踝以上：排除全部足部骨，同时保住长臂垂爪角色
# （大龙手爪 0.135、Leviathan 右手 0.122）。取 0.30 会误杀这两类真手掌。
# z_pct 是骨架自身身高比例，与模型尺寸无关。
PALM_Z_MIN = 0.10
PALM_Z_MAX = 0.90
PALM_Z_PAIR_TOL = 0.15
THUMB_OUTLIER_MIN = 0.05  # 拇指方向离群度下限
THUMB_OUTLIER_RATIO = 1.8 # 拇指离群度至少是次大者的这么多倍
# 零权重指链认领（`_adopt_zero_chains`）：拿同手已确认的带权指链当尺子。
ZERO_CHAIN_LEN_MIN = 0.5    # 链长下限 / 已确认指链最短
ZERO_CHAIN_LEN_MAX = 1.5    # 链长上限 / 已确认指链最长
ZERO_CHAIN_GAP_RATIO = 4.5  # 指根距上限 / 已确认指根相邻间距中位数
ZERO_CHAIN_THUMB_GAP_MIN = 1.25  # 拇指型候选的指根距下限（同中位数的倍数）

_SEAM_OWNER = None
_SEAM_VERTS = {}
_SEAM_ADJ = {}
_SEAM_ANCHOR = {}
_SEAM_BOUNDS = {}


def set_skin_seams(features, vcount, adj, anchor=None, bounds=None):
    """登记一次蒙皮接缝统计，特征字典必须与后续推断用的同一份。

    anchor 是 {骨名: 顶点坐标}：该骨影响范围内离骨 head 最近的那个网格
    顶点。它把骨 head 落到皮肤上的真实位置，用于给四指排序。
    """
    global _SEAM_OWNER, _SEAM_VERTS, _SEAM_ADJ, _SEAM_ANCHOR, _SEAM_BOUNDS
    _SEAM_OWNER = features
    _SEAM_VERTS = vcount or {}
    _SEAM_ADJ = adj or {}
    _SEAM_ANCHOR = anchor or {}
    _SEAM_BOUNDS = bounds or {}


def clear_skin_seams():
    """丢掉接缝数据，避免下一份特征字典误用上一次的统计。"""
    global _SEAM_OWNER, _SEAM_VERTS, _SEAM_ADJ, _SEAM_ANCHOR, _SEAM_BOUNDS
    _SEAM_OWNER = None
    _SEAM_BOUNDS = {}
    _SEAM_VERTS = {}
    _SEAM_ADJ = {}
    _SEAM_ANCHOR = {}


def _seam_tables(features):
    """取与本份特征配套的 (顶点数, 接缝计数)；没有蒙皮时返回 None。"""
    if _SEAM_OWNER is not None and _SEAM_OWNER is features:
        return _SEAM_VERTS, _SEAM_ADJ
    return None


def _seam_count(adj, first, second):
    key = (first, second) if first <= second else (second, first)
    return adj.get(key, 0)


def _hand_bounds(features, palm, adj, max_len):
    """整只手在网格上占的范围：手掌与各指骨皮肤包围盒的并集。

    参照系是网格：先看这块皮肤铺到哪，范围就画到哪。范围只往手掌的
    子树里收——手指全长在那上面——外加与手掌直接有接缝的骨（拇指常
    挂在腕下）。不向外扩，袖口、护臂这类挂在腕以上的东西进不来。
    """
    if _SEAM_OWNER is None or _SEAM_OWNER is not features:
        return None
    boxes = _SEAM_BOUNDS
    box = boxes.get(palm)
    if box is None:
        return None
    neighbors = {}
    for first, second in adj:
        neighbors.setdefault(first, []).append(second)
        neighbors.setdefault(second, []).append(first)
    region = {palm}
    stack = [(palm, 0)]
    while stack:
        name, depth = stack.pop()
        if depth >= 4 or name not in features:
            continue
        for child in features[name].children:
            if child in region or child not in features:
                continue
            if features[child].length > max_len:
                continue
            region.add(child)
            stack.append((child, depth + 1))
    for other in neighbors.get(palm, ()):
        if (other in features and other not in region
                and features[other].length <= max_len):
            region.add(other)
    lo = [box[0], box[1], box[2]]
    hi = [box[3], box[4], box[5]]
    for name in region:
        other_box = boxes.get(name)
        if other_box is None:
            continue
        for axis in range(3):
            if other_box[axis] < lo[axis]:
                lo[axis] = other_box[axis]
            if other_box[axis + 3] > hi[axis]:
                hi[axis] = other_box[axis + 3]
    return lo + hi


def _in_bounds(point, box, margin=0.0):
    """点是否落在范围里；margin 是各轴按范围尺寸放宽的比例。"""
    if box is None:
        return True
    for axis in range(3):
        slack = (box[axis + 3] - box[axis]) * margin
        if point[axis] < box[axis] - slack:
            return False
        if point[axis] > box[axis + 3] + slack:
            return False
    return True

def _enumerate_chains(features, max_len):
    """从末端向上枚举指链：一段每节都细长、中途不分叉的路。

    手掌挂着多个子骨，往上走一步就分叉，所以链首天然停在第 1 节指骨；
    拇指挂在腕下时也能从它自己的末端一路收进来，不必再向腕借链。
    """
    out = set()
    for leaf, feature in features.items():
        if feature.children:
            continue
        path = [leaf]
        node = leaf
        for _ in range(3):
            parent = features.get(features[node].parent)
            if parent is None or parent.length > max_len:
                break
            if len(parent.children) > 1:
                break
            path.insert(0, parent.name)
            node = parent.name
        if len(path) >= FINGER_CHAIN_MIN:
            out.add(tuple(path))
    return sorted(out)


def _drop_suffix(chains):
    """去掉被更长链包含的尾部链：同一根手指被不同末端各数了一遍。"""
    kept = []
    for chain in sorted(chains, key=len, reverse=True):
        if any(chain == other[len(other) - len(chain):] for other in kept):
            continue
        kept.append(chain)
    return kept


def _side_chains(features, max_len, vcount, side_axis, sign):
    """本侧所有带蒙皮的指链。"""
    raw = [chain for chain in _enumerate_chains(features, max_len)
           if features[chain[0]].head[side_axis] * sign > 0]
    return _drop_suffix([chain for chain in raw
                         if sum(1 for b in chain if vcount.get(b, 0) > 0) >= 2])


def _adopt_zero_chains(features, palm, adj, owned, zero, max_len):
    """从零权重候选链里认领真正漏绑权重的手指（形态一致性认领）。

    判据全部用同手已确认的带权指链自校准，不设绝对尺寸——模型比例差得
    远，同一只手内部却自洽：
      - 链长落在已确认指链的 [0.5×最短, 1.5×最长] 量级内；
      - 指根离最近已确认指根不超过「相邻指根间距中位数」的 4.5 倍
        （实测拇指最大 3.44 倍；道具/辅助链如阿卡丽 Tag1 是 88 倍）；
      - 方向与已确认主方向夹角不超过 FINGER_PARALLEL_DEG，或像拇指那样
        离群（与 _order_by_seam 同款判据：离群度 >= THUMB_OUTLIER_MIN 且
        >= THUMB_OUTLIER_RATIO×次大离群度，且指根距达到拇指量级）——
        零权重的是拇指时单靠平行判据会误拒（对四指主方向可达 48°）；
      - 指根落在 _hand_bounds 手部总盒里（与 _infer_hands_by_seam 的
        后置过滤同一判据，提前到认领前，避免占位后被滤掉）；
      - 有蒙皮包围盒数据时，指根与末节都要落在某个带权骨的皮肤盒内
        （皮肤铺在那里、只是权重漏绑；不查 _hand_bounds 自己——卡莎
        L_Thumb1 的末节就略在手部总盒外）。
    多候选取贴合度最高（链长最接近中位数、根距最近）的前 room 条，
    不按遍历顺序硬凑。
    """
    room = MMD_FINGER_COUNT - len(owned)
    if room <= 0 or not zero:
        return []
    lens, roots, dirs = [], [], []
    for chain in owned:
        direction = _chain_head_dir(features, chain)
        if direction is None:
            return []
        lens.append(sum(features[b].length for b in chain))
        roots.append(features[chain[0]].head)
        dirs.append(direction)
    if len(roots) < 2 or max(lens) <= 1e-9:
        return []
    gaps = []
    for i, root in enumerate(roots):
        gaps.append(min(_vlen(_vsub(root, other))
                        for j, other in enumerate(roots) if j != i))
    gaps.sort()
    med_gap = gaps[len(gaps) // 2]
    if med_gap <= 1e-9:
        return []
    lens.sort()
    med_len = lens[len(lens) // 2]
    acc = [0.0, 0.0, 0.0]
    for direction in dirs:
        for axis in range(3):
            acc[axis] += direction[axis]
    main = _vunit(tuple(acc))
    if main is None:
        return []
    devs = sorted((1.0 - _vdot(direction, main) for direction in dirs),
                  reverse=True)
    second_dev = devs[1]
    hand_box = _hand_bounds(features, palm, adj, max_len)
    boxes = _SEAM_BOUNDS if _SEAM_OWNER is features and _SEAM_BOUNDS else None
    cos_parallel = math.cos(math.radians(FINGER_PARALLEL_DEG))
    scored = []
    for chain in zero:
        root = features.get(chain[0])
        tip = features.get(chain[-1])
        if root is None or tip is None:
            continue
        direction = _chain_head_dir(features, chain)
        if direction is None:
            continue
        length = sum(features[b].length for b in chain)
        if not (lens[0] * ZERO_CHAIN_LEN_MIN
                <= length <= lens[-1] * ZERO_CHAIN_LEN_MAX):
            continue
        gap = min(_vlen(_vsub(root.head, point)) for point in roots)
        if gap > med_gap * ZERO_CHAIN_GAP_RATIO:
            continue
        dot = _vdot(direction, main)
        dev = 1.0 - dot
        thumb_like = (dev >= THUMB_OUTLIER_MIN
                      and gap >= med_gap * ZERO_CHAIN_THUMB_GAP_MIN
                      and (second_dev <= 1e-6
                           or dev >= THUMB_OUTLIER_RATIO * second_dev))
        if dot < cos_parallel and not thumb_like:
            continue
        if hand_box is not None and not _in_bounds(root.head, hand_box, 0.15):
            continue
        if boxes is not None and not any(
                name not in chain
                and _in_bounds(root.head, box, 0.15)
                and _in_bounds(tip.tail, box, 0.15)
                for name, box in boxes.items()):
            continue
        cost = (abs(length / med_len - 1.0)
                + gap / (med_gap * ZERO_CHAIN_GAP_RATIO))
        scored.append((cost, chain))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [chain for _cost, chain in scored[:room]]


def _palm_by_seam(features, span, side_axis, sign, chains, vcount, adj):
    """用接缝覆盖挑手掌骨，返回 (手掌名, 接缝命中的链首, 归属链)。

    候选骨还要满足「位于骨架末端、离中轴、不挂在脊柱下」这三条位置
    约束——下巴、头饰、胸饰同样挂着多条短链，但它们贴在中轴或挂在
    脊柱链的骨下面。链数上下限、根距、方向平行、包围盒一概不用：
    手掌由接缝认定，指头由方向离群认定。
    """
    need = min(SEAM_COVER_MIN, len(chains))
    if need <= 0:
        return None, [], []
    max_depth = max((f.depth for f in features.values()), default=0)
    spine = detect_spine_chain(features)
    if max((features[n].z_pct for n in spine), default=0.0) < 0.8:
        spine = set()
    heads = {chain[0] for chain in chains}
    rows = []
    for name, feature in features.items():
        if vcount.get(name, 0) < SEAM_MIN_VERTS:
            continue
        if feature.head[side_axis] * sign <= 0:
            continue
        if max_depth > 0 and feature.depth < max_depth * 0.30:
            continue
        if abs(feature.head[side_axis]) < FIVE_LINE_MIN_BRANCH * span:
            continue
        # 手在躯干中部：脚趾、跖骨同样挂着五条细链，接缝覆盖数与手掌打平，
        # 蒙皮顶点更多时还会靠接缝总数反超（DAZ Genesis 8 实测 lToe 2827
        # > lHand 1166）。单靠高度就能把脚部候选全部排除。
        if feature.z_pct < PALM_Z_MIN:
            continue
        if feature.parent in spine:
            continue
        hit = [head for head in heads if _seam_count(adj, name, head) > 0]
        if not hit:
            continue
        total = sum(_seam_count(adj, name, head) for head in hit)
        rows.append((len(hit), total, name, sorted(hit)))
    if not rows:
        return None, [], []
    rows.sort(key=lambda row: (-row[0], -row[1], row[2]))
    cover, _total, palm, hit = rows[0]
    if cover < need:
        return None, [], []
    owned = [chain for chain in chains if chain[0] in set(hit)]
    # 接缝只负责认手掌；链的归属按拓扑补齐——护手、拳套下面承重的手指
    # 与掌骨没有接缝，但确实挂在手掌下，漏掉会让指序整体错位。
    topo_all = [tuple(chain) for chain in _collect_finger_chains(
        features, features[palm], FINGER_LEN_RATIO * span)]
    topo = [chain for chain in topo_all
            if sum(1 for b in chain if vcount.get(b, 0) > 0) >= 2]
    owned = _drop_suffix(owned + [chain for chain in topo if chain not in owned])
    # 整条链零权重的指骨：官方模型偶尔漏绑一根手指的蒙皮权重（实测泳池
    # 派对_菲奥娜的 R_Pinky1/2，皮肤顶点全并进了 R_Ring1）。手掌已经由接缝 +
    # 带权指链确认；挂在掌下的零权重链是不是那条缺了权重的手指，不能按
    # 「缺几条补几条」硬凑（辅助/道具链同样挂在掌下且长度合格：阿卡丽
    # Tag1→Tag3 就是），要拿同手已确认的带权指链当尺子做形态一致性认领。
    # 认领后 _roles_by_seam 照常定指序（全零权重时以链末节为末端）。
    # 带权指链不足 3 条（没有锚点）或已满五指时不认领。
    if 3 <= len(owned) < MMD_FINGER_COUNT:
        zero = [chain for chain in topo_all
                if chain not in owned
                and not any(vcount.get(b, 0) > 0 for b in chain)]
        owned = _drop_suffix(owned + _adopt_zero_chains(
            features, palm, adj, owned, zero, FINGER_LEN_RATIO * span))
    return palm, hit, owned


def _mesh_anchor(feature, anchors=None):
    """这根骨在网格上的位置：受它独占的皮肤（顶点最大权重归它）的中心。

    参照系是网格而不是骨架：先看皮肤上这块肉长在哪，再让骨骼去对号。
    骨 head 只是关节位置，手指张开时会和皮肤错开；独占顶点不会被邻指
    拉扯，比加权质心干净。没有蒙皮时退回骨 head。
    """
    if anchors:
        point = anchors.get(feature.name)
        if point is not None:
            return tuple(point)
    if feature.weight_centroid is not None:
        return tuple(feature.weight_centroid)
    return tuple(feature.head)


def _order_by_seam(features, chains):
    """定拇指与四指顺序。返回 (拇指下标, 其余下标序列)。

    拇指：四指近乎平行，拇指的掌骨不在这排里、指向必然分叉，所以取
    「偏离平均指向最大」的一条，并要求它明显大于次大者，否则整手留空。
    四指：把指长方向从「网格落点」里投影掉，只在垂直平面内按横向位置
    排，再看拇指的落点落在哪一端，决定 index → pinky 的方向。
    没有可用主轴时返回 None，排不出横轴时返回 (拇指下标, None)。
    """
    if len(chains) < 3:
        return None
    anchors = _SEAM_ANCHOR if _SEAM_OWNER is features else None
    roots = []
    dirs = []
    for chain in chains:
        root = features.get(chain[0])
        tip = features.get(chain[-1])
        if root is None or tip is None:
            return None
        direction = _vunit(_vsub(tip.head, root.head))
        if direction is None:
            return None
        roots.append(_mesh_anchor(root, anchors))
        dirs.append(direction)
    acc = [0.0, 0.0, 0.0]
    for direction in dirs:
        acc = [acc[i] + direction[i] for i in range(3)]
    main = _vunit(tuple(acc))
    if main is None:
        return None
    dev = [1.0 - _vdot(direction, main) for direction in dirs]
    order = sorted(range(len(chains)), key=lambda i: -dev[i])
    thumb = order[0]
    second = dev[order[1]]
    if dev[thumb] < THUMB_OUTLIER_MIN:
        return None
    if second > 1e-6 and dev[thumb] < THUMB_OUTLIER_RATIO * second:
        return None

    rest = [i for i in range(len(chains)) if i != thumb]
    flat = {}
    for i in rest:
        proj = _vdot(roots[i], main)
        flat[i] = tuple(roots[i][k] - proj * main[k] for k in (0, 1, 2))
    best = None
    for a in range(len(rest)):
        for b in range(a + 1, len(rest)):
            gap = _vlen(_vsub(flat[rest[a]], flat[rest[b]]))
            if best is None or gap > best[0]:
                best = (gap, rest[a], rest[b])
    if best is None or best[0] < 1e-9:
        return thumb, None
    axis = _vunit(_vsub(flat[best[2]], flat[best[1]]))
    if axis is None:
        return thumb, None
    center = tuple(sum(flat[i][k] for i in rest) / len(rest) for k in (0, 1, 2))
    lat = {i: _vdot(_vsub(flat[i], center), axis) for i in rest}
    seq = sorted(rest, key=lambda i: lat[i])
    thumb_proj = _vdot(roots[thumb], main)
    thumb_flat = tuple(roots[thumb][k] - thumb_proj * main[k]
                       for k in (0, 1, 2))
    thumb_lat = _vdot(_vsub(thumb_flat, center), axis)
    if abs(thumb_lat - lat[seq[-1]]) < abs(thumb_lat - lat[seq[0]]):
        seq.reverse()
    return thumb, seq


def _roles_by_seam(features, chains):
    """把接缝法排好的链翻译成 {骨名: (手指类型, 节序号)}。"""
    ordered = _order_by_seam(features, chains)
    if ordered is None:
        return {}
    thumb_index, seq = ordered
    infos = [{"chain": list(chain),
              "seg_weights": _chain_seg_weights(features, chain)}
             for chain in chains]
    if seq is None:
        start, end = _weighted_tail_span(infos[thumb_index], 3)
        chain = infos[thumb_index]["chain"]
        return {chain[i]: ("thumb", i - start) for i in range(start, end + 1)}
    others = [infos[i] for i in seq[:len(FINGER_ORDER)]]
    return _roles_from_sequence(infos[thumb_index], others)


def _infer_hands_by_seam(features, span, side_axis):
    """接缝法全流程：左右各自枚举链 → 接缝认手掌 → 拓扑补归属 → 定指序。

    没有蒙皮数据时返回 None，由调用方退回纯几何判据。
    """
    tables = _seam_tables(features)
    if tables is None:
        return None
    vcount, adj = tables
    max_len = FINGER_LEN_RATIO * span
    result, sides, domains = {}, {}, {}
    for side, sign in (("left", 1.0), ("right", -1.0)):
        chains = _side_chains(features, max_len, vcount, side_axis, sign)
        if not chains:
            continue
        palm, _hit, owned = _palm_by_seam(
            features, span, side_axis, sign, chains, vcount, adj)
        if palm is None:
            continue
        # 网格圈范围：链首要落在这只手的皮肤范围里，才算它的手指。
        # 范围由手掌与各指骨的皮肤包围盒拼成，袖口、护臂在范围外。
        box = _hand_bounds(features, palm, adj, max_len)
        if box is not None:
            owned = [chain for chain in owned
                     if _in_bounds(features[chain[0]].head, box, 0.15)]
            if not owned:
                continue
        # 上肢域同时收手掌子树与归属链：Rigify 这类骨架的指骨与手掌是
        # 兄弟节点（都挂在 MCH-Hand 下），只看子树会把手掌判空。
        domain = _subtree_bones(features, palm)
        for chain in owned:
            domain.update(chain)
        domains.setdefault(side, set()).update(domain)
        for bone_name, role in _roles_by_seam(features, owned).items():
            result[bone_name] = role
            sides[bone_name] = side
    return result, sides, domains


def detect_side_axis_by_palms(features, span, up_axis=None):
    """不预设左右，用网格接缝认出的两只手掌定横轴。

    接缝认手掌的核心是「接缝覆盖数」（哪根骨与多条指链的首节在网格上
    相邻），这一步与左右无关。原实现里 side_axis 只用于半轴过滤和离
    中轴距离——那是「分左右」才需要的。这里把那些约束去掉，一次枚举
    全骨架的带蒙皮指链，贪心挑覆盖最高的两处、且链首不重叠（保证是
    两只手而不是同一只手的两遍），两掌 head 差即横轴。

    这样 side_axis 不再依赖自身：调用方拿到横轴后再走正常的接缝手指
    推断，解开「手指定轴需要 side_axis、side_axis 又想用手掌」的循环。

    认不出两只手（缺手骨架 / 无蒙皮 / 只有一只手）时返回 None，调用方
    退回原有的五线结构判据，不会更差。
    """
    tables = _seam_tables(features)
    if tables is None or span <= 0:
        return None, None
    vcount, adj = tables
    max_len = FINGER_LEN_RATIO * span
    raw = [chain for chain in _enumerate_chains(features, max_len)
           if sum(1 for b in chain if vcount.get(b, 0) > 0) >= 2]
    chains = _drop_suffix(raw)
    if len(chains) < 2:
        return None, None

    heads = {chain[0] for chain in chains}
    max_depth = max((f.depth for f in features.values()), default=0)
    spine = detect_spine_chain(features)
    if max((features[n].z_pct for n in spine), default=0.0) < 0.8:
        spine = set()
    rows = []
    for name, feature in features.items():
        if vcount.get(name, 0) < SEAM_MIN_VERTS:
            continue
        if max_depth > 0 and feature.depth < max_depth * 0.30:
            continue
        if feature.parent in spine:
            continue
        hit = [head for head in heads if _seam_count(adj, name, head) > 0]
        if not hit:
            continue
        total = sum(_seam_count(adj, name, head) for head in hit)
        rows.append((len(hit), total, name, sorted(hit)))
    rows.sort(key=lambda row: (-row[0], -row[1], row[2]))
    need = min(SEAM_COVER_MIN, len(chains))

    # 取两掌：链首不重叠（避免同一只手的两遍覆盖被当成左右两手），
    # 且两掌高度要相容。手在躯干中部、左右基本等高；脚趾贴地、头顶
    # 装饰在顶部，这些也会被接缝认成「多条细链汇入的骨」，必须用高度
    # 排除。实测：真手掌配对 z_pct 差 <0.05，误认的 头/手 差 0.18、
    # 脚趾对 z_pct=0.02——两条约束分别挡住这两类误认。
    rows = [row for row in rows if row[0] >= need]
    chosen = None
    for i, first in enumerate(rows):
        z1 = features[first[2]].z_pct
        if z1 < PALM_Z_MIN or z1 > PALM_Z_MAX:
            continue
        for second in rows[i + 1:]:
            z2 = features[second[2]].z_pct
            if z2 < PALM_Z_MIN or z2 > PALM_Z_MAX:
                continue
            if abs(z1 - z2) > PALM_Z_PAIR_TOL:
                continue
            if not (set(first[3]) & set(second[3])):
                # 两掌不该共用同一条指链
                chosen = (first, second)
                break
        if chosen:
            break
    if chosen is None:
        return None, None
    a = features[chosen[0][2]].head
    b = features[chosen[1][2]].head
    candidates = [i for i in range(3) if i != up_axis]
    if not candidates:
        return None, None
    diff = [abs(a[i] - b[i]) for i in range(3)]
    axis = max(candidates, key=lambda i: diff[i])
    # 两掌必须在该轴明显分开，否则不是可靠证据（例如双手交叠的模型）。
    if diff[axis] < 0.05 * span:
        return None, None
    return axis, (chosen[0][2], chosen[1][2])


def _palms_by_seam(features, span, side_axis, tables):
    """两侧手掌骨名集合（供域划分兜底用）。"""
    vcount, adj = tables
    max_len = FINGER_LEN_RATIO * span
    palms = set()
    for sign in (1.0, -1.0):
        chains = _side_chains(features, max_len, vcount, side_axis, sign)
        if not chains:
            continue
        palm, _hit, _owned = _palm_by_seam(
            features, span, side_axis, sign, chains, vcount, adj)
        if palm is not None:
            palms.add(palm)
    return palms


def infer_finger_roles(features, span, side_axis=None, up_axis=2):
    """按物理位置推断手指身份，返回 {骨名: (手指类型, 节序号)}。

    解剖学依据（不依赖名称）：
      - 拇指独立向掌侧偏出，与其余四指方向成明显夹角；
      - 拇指指向偏离「模型前方轴」，而四指沿手掌法线伸展；
      - 四指（食指→小指）沿手掌横向依次排列，彼此近乎平行；
      - 食指紧邻拇指，其余三指依次远离。

    分组方式：按手掌骨聚合——同一根手掌骨挂着的细长骨链就是一只手。
    这样头发、眼球、武器挂点等杂链不会混进手指判定。

    返回的节序号：拇指从 0 起（thumb_0 掌骨节），其余手指从 1 起。
    """
    if not features or span <= 0:
        return {}

    if side_axis is None:
        side_axis = 0

    # 有蒙皮时走接缝法：手掌由接缝认定，指头由方向离群认定。
    by_seam = _infer_hands_by_seam(features, span, side_axis)
    if by_seam is not None:
        return by_seam

    # 按手掌骨分组收集手指链
    palms = _find_palm_bones(features, span, side_axis)
    if not palms:
        return {}, {}, {}
    max_len = FINGER_LEN_RATIO * span
    by_palm = {}
    for palm_name in palms:
        palm = features.get(palm_name)
        if palm is None:
            continue
        chains = _collect_finger_chains(features, palm, max_len)
        if not chains:
            continue
        # 拇指常常不挂在掌骨下（MMD 标准里挂腕骨），此时掌骨只收得到四指。
        # 只在「正好差一根」时向上一级借拇指：补齐后「偏离主方向最大者
        # 即拇指」才判得准，否则最外侧的小指会被误判成拇指。
        # 三指这类本就少于五指的骨架保持原行为，不被这条门槛挡掉。
        if len(chains) == MMD_FINGER_COUNT - 1:
            thumb = _borrow_thumb_chain(features, palm, max_len, chains)
            if thumb is not None:
                chains = chains + [thumb]
        by_palm[palm_name] = chains

    result = {}
    sides = {}
    domains = {}
    # 同一根骨可能被多次判定（手掌骨之外，肘这类"挂着多条细链"的骨也会
    # 被当成手掌跑一遍）。保留覆盖更完整的那一遍：链多、骨多者优先，
    # 否则「拇指是谁」这种冲突就看字典顺序，左手对、右手错。
    ranked = {}
    # 按键名排序遍历：_find_palm_bones 返回的是 set，而 Blender 内嵌
    # Python 的字符串哈希每进程随机（PYTHONHASHSEED 不生效），直接遍历
    # 会让同侧多根候选手掌骨的覆盖顺序随机，进而使结果不可复现
    # （实测 DNF 同一模型在不同进程给出 54/58 两种解）。
    for palm_name in sorted(by_palm):
        chains = by_palm[palm_name]
        assigned = _infer_one_hand(features, chains, side_axis)
        if not assigned:
            continue
        # 左右侧别由手掌骨的位置决定（side_axis 正坐标为左，与字段约定
        # 一致），不能从骨名猜——骨名的侧别可能在前缀、中间或后缀，
        # 各家 rig 写法不一（DNF 是 `GD Fng A1 L`、Gley 是
        # `Bip001-L-Finger0`、还有 `LeftArm` / `腕.L` 等）。
        palm = features.get(palm_name)
        side = None
        if palm is not None:
            side = "left" if palm.head[side_axis] >= 0 else "right"
        # 排序优先级：链数正好五指的优先。多出来的那一条往往是腕部/前臂
        # 辅助骨被当成手指收进来的（从更上一级的骨起算时就会多收一节），
        # 链数变六会让「正中」偏一位、整手错位；正好五指的那遍才可信。
        # 同链数时仍按骨数取覆盖更全的一遍。
        rank = (len(chains) == MMD_FINGER_COUNT, len(chains), len(assigned))
        for bone_name, role in assigned.items():
            current = ranked.get(bone_name)
            if current is None or rank > current[0]:
                ranked[bone_name] = (rank, role)
                result[bone_name] = role
            if side:
                sides[bone_name] = side
        if side:
            # 上肢域：手掌骨及其全部子孙骨。手指骨必然长在这条分支上，
            # 域外的骨（躯干、腿、头发、眼球）一律不能当手指候选。
            # 同侧可能识别出多根「手掌状」骨（如 DNF 的 GD Hand Scl L
            # 与 GD Fist L），域取并集而非后写覆盖，否则填哪一根会
            # 取决于遍历顺序。
            domains.setdefault(side, set()).update(
                _subtree_bones(features, palm_name))
    return result, sides, domains


def _compute_limb_domains(features, palm_names):
    """算出四肢域与躯干域。

    四肢域 = 手掌骨、���首骨及其全部子孙（含手指、脚趾）。
    躯干域 = 骨架里不属于四肢域的骨——躯干字段的候选不能是四肢骨，
    否则「下半身」会拿到手臂骨这种明显错误的结果。
    """
    limb = set()
    for palm_name in palm_names:
        limb |= _subtree_bones(features, palm_name)
    torso = set(features.keys()) - limb
    return limb, torso


def _terminal_hand_bones(features, span, side_axis):
    """补出没有手指子树的真实手骨。

    有些绑定把五指放在另一套控制骨架里，形变手骨本身是叶子。蒂法的
    DEF-Hand.L 权重 911、children=[]，按「挂三条指链」永远认不出手掌，
    由它到肩的父链也就完全不会进入手臂域。这里仅补**带蒙皮权重、名称
    明确为手/腕、明显离轴且不在头脚高度**的末端骨，作为划域的起点；
    不参与手指角色推断，也不会把 IK/helper 当手。
    """
    if span <= 0:
        return set()
    result = set()
    excluded = ("helper", "ik", "guard", "band", "tweak", "pivot",
                "sub", "mch-", "org-", "weapon")
    tokens = ("hand", "wrist", "palm", "腕", "手掌")
    for name, feature in features.items():
        if feature.children or feature.weight_sum <= 0:
            continue
        lowered = name.lower()
        if not any(token in lowered for token in tokens):
            continue
        if any(token in lowered for token in excluded):
            continue
        if abs(feature.head[side_axis]) < FIVE_LINE_MIN_BRANCH * span:
            continue
        if not 0.30 <= feature.z_pct <= 0.90:
            continue
        result.add(name)
    return result


def _compute_arm_domains(features, palm_names, span, side_axis):
    """上肢域：手掌骨自身，加上沿父链往上的手臂骨（手指链不含）。

    手指域只含手掌子树——上臂、小臂、锁骨都是手掌的**祖先**，不在其中，
    所以手臂字段没有域可依。不设域时上臂会退而求其次拿到任意「同侧、
    同高度」的骨：实测蒂法把头发骨 DEF-Hair_E_05.L 填进上臂（0.385，
    名称证据为零），镜把头发物理骨填进小腿和手。

    也不能一路走到根：那样躯干、头发、头饰全都成了合法候选。截断条件
    取「骨根贴近身体中轴」——锁骨的根就在中轴附近，那里正是上肢与
    躯干的交界，对任意命名体系都成立。

    Returns:
        dict: {"left"/"right": 骨名集合}；识别不出手掌时为空 dict
    """
    domains = {}
    tolerance = max(span * MIDLINE_TOLERANCE, 1e-6)
    palm_names = set(palm_names) | _terminal_hand_bones(
        features, span, side_axis)
    for palm_name in sorted(palm_names):
        palm = features.get(palm_name)
        if palm is None:
            continue
        side = "left" if palm.head[side_axis] >= 0 else "right"
        domain = domains.setdefault(side, set())
        # 只收手掌骨自身与它的祖先链，**不收**手掌子树：子树是手指与
        # 掌骨附属骨（DNF 的 GDU Bake L 5、蒂法的 DEF-Knuckle_Root.L），
        # 收进来会让「肩」「上臂」拿到手掌骨，整条链反向断裂。
        domain.add(palm_name)
        node = palm_name
        while True:
            current = features.get(node)
            if current is None:
                break
            parent = features.get(current.parent) if current.parent else None
            if parent is None:
                break
            if abs(parent.head[side_axis]) <= tolerance:
                # 交界骨本身（锁骨/胸骨）可能就贴在中轴附近，它仍是
                # 合法的「肩」候选（DNF 的 G Clavicle L 就是这样，漏了
                # 它会让肩字段整根空掉）。收下它，但不再继续往上走，
                # 否则脊柱、胸、头都会进上肢域。
                domain.add(parent.name)
                break
            domain.add(parent.name)
            # 直链之外还有同关节的形变旁支：Rigify 的 DEF-Shoulder.L 与
            # DEF-Upperarm.L 同在 ORG-Shoulder.L 下，只沿手的父链向上走会
            # 漏掉真正的肩骨。把直链节点的同侧、带权重直接子骨也收进手臂域；
            # 只收一层，不收整棵子树，手指和末端装饰不会因此进入域。
            for sibling_name in parent.children:
                sibling = features.get(sibling_name)
                if sibling is None or sibling.weight_sum <= 0:
                    continue
                if (sibling.head[side_axis] * palm.head[side_axis] < 0):
                    continue
                domain.add(sibling_name)
            node = parent.name
    return domains


def _subtree_bones(features, root_name):
    """收集某根骨及其全部子孙骨的名称集合。"""
    result = set()
    stack = [root_name]
    while stack:
        name = stack.pop()
        if name in result:
            continue
        result.add(name)
        node = features.get(name)
        if node is None:
            continue
        stack.extend(node.children)
    return result


def _infer_hand_by_steps(features, infos):
    """五指齐全时按三步定身份：①中指 ②拇指 ③其余。

    ① 中指 = 沿手掌横向排开后的正中一条，不加任何附加条件。
    ② 拇指 = 两端里与中指夹角更大的那一头，且要拉开差距：
       角度 ≥ THUMB_FALLBACK_DEG、且 ≥ 另一端的 THUMB_FALLBACK_RATIO 倍。
       小指也在平面内侧偏，但它偏得比拇指小得多，相对比较比固定阈值稳。
    ③ 其余：从拇指那一端沿横向依次为 食指 → 中指 → 无名指 → 小指。
    """
    heads = [info["head"] for info in infos]
    axis = _principal_axis(heads)          # 只用位置，不涉及任何夹角
    if axis is None:
        return {}
    center = [sum(head[i] for head in heads) / len(heads) for i in range(3)]
    for info in infos:
        info["lateral"] = _vdot(_vsub(info["head"], center), axis)
    ordered = sorted(infos, key=lambda info: info["lateral"])

    # ① 中指：横向排开后正中那一条，不加任何附加条件
    middle = ordered[len(ordered) // 2]

    # ② 拇指：两端相对中指比夹角
    def angle_to_info(info, reference):
        cosine = max(-1.0, min(1.0, _vdot(info["dir"], reference["dir"])))
        return math.degrees(math.acos(cosine))

    low, high = ordered[0], ordered[-1]
    low_angle = angle_to_info(low, middle)
    high_angle = angle_to_info(high, middle)
    if low_angle >= high_angle:
        thumb, rival, thumb_angle, rival_angle = low, high, low_angle, high_angle
    else:
        thumb, rival, thumb_angle, rival_angle = high, low, high_angle, low_angle
    if (thumb is middle
            or thumb_angle < THUMB_FALLBACK_DEG
            or thumb_angle < THUMB_FALLBACK_RATIO * rival_angle):
        return {}

    # ③ 其余：从拇指端依次排
    seq = list(ordered) if thumb is ordered[0] else list(reversed(ordered))
    seq = [info for info in seq if info is not thumb][:len(FINGER_ORDER)]
    return _roles_from_sequence(thumb, seq)


def _chain_seg_weights(features, chain):
    """链上每节的蒙皮权重，供「从末端有权重的一节往回推」定位节号。"""
    return [features[bone].weight_sum if bone in features else 0.0
            for bone in chain]


def _weighted_tail_span(info, count):
    """从链末端往前推，取字段占用的 count 节，返回链索引区间。

    末端若没有权重（末节常常只是止点、没有顶点绑定），先向内退到第一个
    有权重的节为止；整条链都没权重时不另开分支，仍以链末节为末端。这样
    掌骨那一节不会占字段，且所有骨架走同一段代码。
    """
    weights = info.get("seg_weights") or []
    weighted = [index for index, weight in enumerate(weights) if weight > 0.0]
    last = weighted[-1] if weighted else len(weights) - 1
    return max(0, last - count + 1), last


def _roles_from_sequence(thumb, others):
    """把「拇指 + 从拇指侧排起的其余指链」翻译成 {骨名: (类型, 节号)}。

    节号一律从末端推：链末节（或末端最后一个有权重的节）是最后一节，
    向前数到字段占用的节数。掌骨那节自然被排除在字段之外。
    """
    roles = {}
    for index, info in enumerate(others):
        finger = FINGER_ORDER[index]
        start, end = _weighted_tail_span(info, 3)
        for chain_index in range(start, end + 1):
            roles[info["chain"][chain_index]] = (finger,
                                                 chain_index - start + 1)
    # 拇指同样从末端往前取 3 节，字段号 0/1/2
    start, end = _weighted_tail_span(thumb, 3)
    for chain_index in range(start, end + 1):
        roles[thumb["chain"][chain_index]] = ("thumb", chain_index - start)
    return roles


def _infer_one_hand(features, chains, side_axis):
    """对单只手的若干手指链做身份推断。

    五指齐全时走三步法（见 _infer_hand_by_steps）：先定中指，再比两端
    定拇指，其余按横向顺序排。

    不足五指时（三指、四指这类骨架，或掌下已经含拇指但没凑满五条）
    没有「正中」可言，退回按主方向判：偏离四指平均方向 > THUMB_ANGLE_DEG
    的那条是拇指；判不出就整只手放弃，留空交给用户手填。
    """
    # 1) 计算每根链的方向
    infos = []
    for chain in chains:
        direction = _chain_head_dir(features, chain)
        root = features.get(chain[0])
        if direction is None or root is None:
            continue
        infos.append({"chain": chain, "dir": direction, "head": root.head,
                      "seg_weights": _chain_seg_weights(features, chain)})
    if len(infos) < 3:
        return {}

    if len(infos) >= MMD_FINGER_COUNT:
        return _infer_hand_by_steps(features, infos)

    # 2) 找其余手指的主方向：取「最大平行子集」的方向。
    #    做法：逐条链尝试当参考，收集与它近乎平行的链，取这批链方向的
    #    均值作主方向。用均值而非单条链的方向——单条链的方向会因
    #    个体差异让主方向偏移，进而把偏离者判错。
    best_dir = None
    best_parallel = -1
    for info in infos:
        group = [other for other in infos
                 if _vdot(info["dir"], other["dir"])
                 >= math.cos(math.radians(FINGER_PARALLEL_DEG))]
        if len(group) > best_parallel:
            best_parallel = len(group)
            # 均值方向（单位化）
            mean = tuple(sum(g["dir"][i] for g in group) / len(group)
                         for i in range(3))
            length = math.sqrt(sum(x * x for x in mean))
            best_dir = (mean[0] / length, mean[1] / length, mean[2] / length) \
                if length > 1e-9 else info["dir"]
    # 判据（不假定指头数量）：主方向要能带出至少 2 条平行链，
    # 否则无法区分「拇指 + 其余」的结构，直接放弃。
    if best_dir is None or best_parallel < 2:
        return {}

    # 3) 不足五指：此后没有「正中」可言，按主方向判拇指——
    #    偏离主方向 > THUMB_ANGLE_DEG 的那条是拇指，偏离者多于一根时
    #    取偏离最大的。一条都不偏离就整手放弃：几根平行链硬猜会把
    #    整手排错（把小指当拇指，整手镜像），宁可留空交给手填。
    def deviation(info):
        """与主方向的夹角（度）。"""
        cosine = max(-1.0, min(1.0, _vdot(info["dir"], best_dir)))
        return math.degrees(math.acos(cosine))

    thumbs = [info for info in infos
              if deviation(info) > THUMB_ANGLE_DEG]
    if not thumbs:
        return {}
    thumb = max(thumbs, key=deviation)
    others = [info for info in infos if info is not thumb]
    if not others:
        return {}

    # 4) 排其余手指：沿「垂直于主方向、且在手掌平面内」的横向轴排序。
    #    解剖学上食指紧邻拇指，拇指与小指分居手的两端。故：
    #    先用三维距离找出紧邻拇指的那根作为食指，再沿「远离拇指」的
    #    方向依次排出 中指 → 无名指 → 小指。
    spread_axis = _spread_axis([info["head"] for info in others], best_dir)
    if spread_axis is None:
        return {}

    def lateral(info):
        """在横向轴上的投影值（相对拇指）。"""
        return _vdot(_vsub(info["head"], thumb["head"]), spread_axis)

    def distance_to_thumb(info):
        return _vlen(_vsub(info["head"], thumb["head"]))

    # 紧邻拇指的一根 = 三维距离最小者，即食指
    index_info = min(others, key=distance_to_thumb)
    rest = [info for info in others if info is not index_info]
    # 其余三根沿横向轴排：与食指同侧的一侧为「远离拇指」
    index_side = 1.0 if lateral(index_info) >= 0 else -1.0
    same_side = [info for info in rest if lateral(info) * index_side >= 0]
    opposite = [info for info in rest if lateral(info) * index_side < 0]
    same_side.sort(key=lambda info: abs(lateral(info)))
    opposite.sort(key=lambda info: abs(lateral(info)))
    ordered = [index_info] + same_side + opposite
    # 骨架指头数可能多于 MMD 的四指类（异常骨架），只取离拇指最近的
    # 前 len(FINGER_ORDER) 根，多余的舍去——MMD 本身也只有这四类。
    ordered = ordered[:len(FINGER_ORDER)]
    return _roles_from_sequence(thumb, ordered)


def _principal_axis(points):
    """求点集分布的主方向（第一主成分），返回单位向量。

    用协方差矩阵 + 幂迭代法求最大特征值对应的特征向量，无需 numpy。
    主方向即点分布方差最大的方向——四指沿此轴依次排开。
    """
    if len(points) < 2:
        return None
    center = tuple(sum(p[i] for p in points) / len(points) for i in range(3))
    cov = [[0.0] * 3 for _ in range(3)]
    for point in points:
        d = (point[0] - center[0], point[1] - center[1], point[2] - center[2])
        for i in range(3):
            for j in range(3):
                cov[i][j] += d[i] * d[j]
    # 幂迭代：取任意非零向量反复乘协方差矩阵并归一化
    vector = (1.0, 0.37, 0.11)
    for _ in range(64):
        nxt = tuple(sum(cov[i][j] * vector[j] for j in range(3))
                    for i in range(3))
        length = math.sqrt(sum(x * x for x in nxt))
        if length < 1e-12:
            return None
        nxt = (nxt[0] / length, nxt[1] / length, nxt[2] / length)
        if (abs(nxt[0] - vector[0]) < 1e-9 and abs(nxt[1] - vector[1]) < 1e-9
                and abs(nxt[2] - vector[2]) < 1e-9):
            vector = nxt
            break
        vector = nxt
    return vector


def _spread_axis(points, exclude_dir):
    """求一组点分布最宽的横向轴（尽量垂直于 exclude_dir）。

    以点集主方向为基准；若主方向与 exclude_dir 夹角过小（说明点沿
    指骨方向排布而非横向），则退回到正交基中跨度最大者。
    """
    if len(points) < 2:
        return None
    axis = _principal_axis(points)
    if axis is None:
        return None
    # 主方向需与指骨主方向基本正交，否则说明排布方向就是指骨方向
    if abs(_vdot(axis, exclude_dir)) < 0.85:
        return axis
    # 构造两个正交基
    ref = (0.0, 0.0, 1.0)
    if abs(_vdot(exclude_dir, ref)) > 0.9:
        ref = (0.0, 1.0, 0.0)
    u = _vunit(_vsub(ref, tuple(exclude_dir[i] * _vdot(ref, exclude_dir)
                                for i in range(3))))
    v = _vunit(_vsub(exclude_dir, tuple(u[i] * _vdot(exclude_dir, u)
                                       for i in range(3))))
    span_u = 0.0
    span_v = 0.0
    for point in points:
        span_u = max(span_u, abs(_vdot(point, u)))
        span_v = max(span_v, abs(_vdot(point, v)))
    return u if span_u >= span_v else v


def finger_geo_contribution(field, feature, finger_roles):
    """手指几何证据：依据物理位置推断出的手指身份与字段要求比对。

    返回 (ratio, reason)：
      ratio = 1.0  身份与节序都吻合；
             = 0.5  手指类型对但节序不符，或类型推断与字段要求冲突
                     （冲突时给中性分而非 0，避免几何推断在特殊骨架
                       （三指模型、握拳）失准时反而比纯名称匹配更差）；
             = None 没有几何推断结果（不作为证据）。
    """
    if _category(field) != "finger":
        return None, ""
    role = finger_roles.get(feature.name)
    if role is None:
        return None, ""
    finger, segment = role
    match = re.match(r"^(left|right)_(thumb|index|middle|ring|pinky)_(\d)$", field)
    if not match:
        return None, ""
    want_finger = match.group(2)
    want_segment = int(match.group(3))
    # 节号口径：拇指字段从 0 起（thumb_0 掌骨节），其余手指从 1 起
    # （index_1 掌骨节）。推断结果已按同一口径给出，直接比对。
    if finger != want_finger:
        return 0.5, f"几何推断为 {finger}，与字段要求 {want_finger} 不符"
    if segment == want_segment:
        return 1.0, f"几何推断 {finger} 第 {segment} 节"
    return 0.5, f"几何推断 {finger} 第 {segment} 节（节序不符）"

