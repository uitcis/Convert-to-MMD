"""打分：名称 / 拓扑 / 几何 / 权重四类证据与别名机制。

从 mapping_core.py 拆出（2026-11-29）。依赖 mapping_common 与 mapping_detect。
"""
import json
import math
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher
try:
    from .mapping_common import (
    ALIAS_TOKENS,
    AMBIGUOUS_PRIMARY,
    COMMON_NAMES,
    DEFAULT_LENGTH_RATIO,
    DIRECTION_MAX,
    EDIT_MIN_RATIO,
    FIELD_CHAIN_NEIGHBORS,
    FINGER_ALIASES,
    HEIGHT_MAX,
    LENGTH_RATIOS,
    MIDLINE_TOLERANCE,
    NAME_CONTAINS,
    NAME_EDIT_MAX,
    NAME_EXACT,
    NO_AUTO_MATCH_FIELDS,
    RAW_TOTAL,
    SIDE_BASE,
    SIDE_MAX,
    STRONG_ALIAS_TOKENS,
    TOPO_MAX,
    Z_BANDS,
    _CATEGORY_MATCH_CACHE,
    _CHAIN_CATEGORIES,
    _NAME_SCORE_CACHE,
    _RATIO_CACHE,
    _SUPPORT_BONE_CACHE,
    _TORSO_WORDS,
    _band_score,
    _category,
    _field_side,
    _normalize,
    _tokens,
    _vdot,
    _vsub,
    _vunit,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_common import (
    ALIAS_TOKENS,
    AMBIGUOUS_PRIMARY,
    COMMON_NAMES,
    DEFAULT_LENGTH_RATIO,
    DIRECTION_MAX,
    EDIT_MIN_RATIO,
    FIELD_CHAIN_NEIGHBORS,
    FINGER_ALIASES,
    HEIGHT_MAX,
    LENGTH_RATIOS,
    MIDLINE_TOLERANCE,
    NAME_CONTAINS,
    NAME_EDIT_MAX,
    NAME_EXACT,
    NO_AUTO_MATCH_FIELDS,
    RAW_TOTAL,
    SIDE_BASE,
    SIDE_MAX,
    STRONG_ALIAS_TOKENS,
    TOPO_MAX,
    Z_BANDS,
    _CATEGORY_MATCH_CACHE,
    _CHAIN_CATEGORIES,
    _NAME_SCORE_CACHE,
    _RATIO_CACHE,
    _SUPPORT_BONE_CACHE,
    _TORSO_WORDS,
    _band_score,
    _category,
    _field_side,
    _normalize,
    _tokens,
    _vdot,
    _vsub,
    _vunit,
)

try:
    from .mapping_detect import (
    SPINE_BONE_FIELDS,
    body_plan_rejects,
    finger_geo_contribution,
)
except ImportError:  # 独立导入（sys.path 含 tools/）
    from mapping_detect import (
    SPINE_BONE_FIELDS,
    body_plan_rejects,
    finger_geo_contribution,
)



def name_contribution(field, bone_name, stats):
    """名称证据：精确同义 0.40 / 包含 0.25 / 编辑距离 0~0.15。"""
    norm = _normalize(bone_name)
    if not norm:
        return 0.0, ""
    key = (field, norm)
    cached = _NAME_SCORE_CACHE.get(key)
    if cached is not None:
        return cached

    table = stats.get(field, {})
    if norm in table:
        result = (NAME_EXACT, "名称精确匹配")
        _NAME_SCORE_CACHE[key] = result
        return result

    # 内置常用名：日文规范名 + 英文单词别名。不依赖预设是否收录该字段，
    # 解决上半身3-5/左右胸/胸親等预设表为空的字段日文名拿不到分的问题。
    if norm in COMMON_NAMES.get(field, ()):
        result = (NAME_EXACT, "常用名精确匹配")
        _NAME_SCORE_CACHE[key] = result
        return result

    tokens = _tokens(bone_name)
    if _alias_hit(field, tokens):
        # 强语义别名命中 → 精确档（带限定词，基本可确定是该字段）。
        # 但辅助骨（Scl/Twist/Socket…）只给包含档：它们是同一部位的
        # 缩放/扭曲骨，不是链上的主骨，给同分会让它们靠其他项的噪声
        # 险胜主骨，进而使下一节变成兄弟骨、整条链断裂。
        if _strong_alias_hit(field, tokens) and not _is_support_bone_name(bone_name):
            result = (NAME_EXACT, "名称语义匹配")
            _NAME_SCORE_CACHE[key] = result
            return result
        result = (NAME_CONTAINS, "名称包含匹配")
        _NAME_SCORE_CACHE[key] = result
        return result

    best = 0.0
    for known in table:
        if abs(len(known) - len(norm)) > 6:
            continue
        # ratio 按 (骨名, 已知名) 缓存：同一个已知名会出现在多个字段的
        # 预设表里（spine/hips/chest 这类），同一根骨名被各字段分别
        # 问一遍时会重复算同一个 (norm, known)。比值是纯函数，缓存安全。
        key_ratio = (norm, known)
        ratio = _RATIO_CACHE.get(key_ratio)
        if ratio is None:
            ratio = SequenceMatcher(None, norm, known).ratio()
            _RATIO_CACHE[key_ratio] = ratio
        if ratio > best:
            best = ratio
    if best >= EDIT_MIN_RATIO:
        raw = NAME_EDIT_MAX * (best - EDIT_MIN_RATIO) / (1.0 - EDIT_MIN_RATIO)
        result = (raw, f"名称相似 {best:.2f}")
    else:
        result = (0.0, "")
    _NAME_SCORE_CACHE[key] = result
    return result



def _alias_hit(field, tokens):
    """别名命中判定。

    tokens 是按驼峰/数字拆开的词，如 "G UpperArm L" → ['g','upper','arm','l']。
    但别名表里写的是 "upperarm"、"forearm" 这类**连写**形式，
    单个 token 匹配不上——于是 "G UpperArm L" 只能靠 "arm" 拿包含分，
    输给了拓扑分更高的缩放骨（实测 DNF 的腕* 拿到 ForeArm、偏成小臂）。

    故除了 token 集合，还要用**相邻 token 的拼接**再判一次。
    """
    token_set = set(tokens)
    # 相邻 token 两两拼接，覆盖驼峰连写形式
    joined = set(tokens)
    for index in range(len(tokens) - 1):
        joined.add(tokens[index] + tokens[index + 1])
    groups = list(ALIAS_TOKENS.get(field, []))
    match = re.match(r"^(left|right)_(thumb|index|middle|ring|pinky)_(\d)$", field)
    if match:
        finger, digit = match.group(2), match.group(3)
        groups.extend(FINGER_ALIASES.get(finger, []))
        if finger == "thumb":
            wanted = {"0": ("1",), "1": ("2",), "2": ("3",)}.get(digit, ())
        else:
            wanted = (digit,)
        for group in groups:
            if (set(group).issubset(joined)
                    and any(w in joined for w in wanted)):
                return True
        return False
    return any(set(group).issubset(joined) for group in groups)



def _category_alias_words(category):
    """某类别的强语义别名集合（含左右两侧）。"""
    if category == "torso":
        return set(_TORSO_WORDS)
    words = set()
    for key in (f"left_{category}_bone", f"right_{category}_bone"):
        words.update(STRONG_ALIAS_TOKENS.get(key, ()))
    return words



def _bone_matches_category(bone_name, category):
    """骨名是否明确属于某一节（肩/上臂/小臂/手/指…）。

    只认强语义别名——命名不规范的骨匹配不上时返回 False，
    此时不触发否决（宁可放过，不可错杀）。

    辅助骨（Scl/Twist/Shape/Socket…）一律不算：它们是挂在肢体上的
    控制器/缩放骨，位置和命名都不代表链结构。实测 Gley 的正确上臂骨
    `Bip001-L-UpperArm` 下挂着肩部控制器 `Bn_Shape_Shoulder_L`，
    若把辅助骨当证据，会误判成「子骨是肩骨」而否掉整根主骨。
    """
    if _is_support_bone_name(bone_name):
        return False
    key = (bone_name, category)
    cached = _CATEGORY_MATCH_CACHE.get(key)
    if cached is not None:
        return cached
    if category == "finger":
        tokens = _tokens(bone_name)
        joined = set(tokens)
        for index in range(len(tokens) - 1):
            joined.add(tokens[index] + tokens[index + 1])
        for groups in FINGER_ALIASES.values():
            for group in groups:
                if set(group).issubset(joined):
                    _CATEGORY_MATCH_CACHE[key] = True
                    return True
        _CATEGORY_MATCH_CACHE[key] = False
        return False
    wanted = _category_alias_words(category)
    if not wanted:
        _CATEGORY_MATCH_CACHE[key] = False
        return False
    tokens = _tokens(bone_name)
    joined = set(tokens)
    for index in range(len(tokens) - 1):
        joined.add(tokens[index] + tokens[index + 1])
    result = any(word in joined for word in wanted)
    _CATEGORY_MATCH_CACHE[key] = result
    return result



def _shadowed_by_main_bone(field, feature, features):
    """辅助骨在同一父骨下有正牌主骨时，应让位给主骨。

    实测 DNF 的趾：`G Toe L`（名称 0.40）与 `GD Toe Scl L`（名称 0.25）
    是**兄弟骨**，都挂在 `GD Foot Scl L` 下。缩放骨靠蒙皮权重分（0.20）
    补回 0.15 的名称差，抢走了趾字段。

    判据只看父子层级：同一父骨下既然已有「同名非辅助骨」，那就是该环节
    的主骨，辅助骨只是它的跟随骨（缩放/扭曲），不该被填。
    """
    if not _is_support_bone_name(feature.name):
        return False
    parent = features.get(feature.parent) if feature.parent else None
    if parent is None:
        return False
    category = _category(field)
    for sibling_name in parent.children:
        if sibling_name == feature.name:
            continue
        if _is_support_bone_name(sibling_name):
            continue
        if _bone_matches_category(sibling_name, category):
            return True
    return False



def chain_relation_violated(field, feature, features):
    """父子关系是否明确反了——反了就该否决候选。

    判据（用名称语义，只在能明确识别时判定）：
      - 本环节的候选骨，其父骨若明确属于「下一节」（如上臂骨的父骨
        是小臂），说明父子颠倒；
      - 其子骨若明确属于「上一节」（如小臂骨的孩子是上臂），同样颠倒。

    实测 DNF：GD ForeArmLow Scl L 被填给上臂字段，正是因为它的父骨
    是小臂——父子反了。
    """
    category = _category(field)
    # 邻居表按字段基础名查（如 left_upper_arm_bone → upper_arm_bone）
    base = re.sub(r"^(left|right)_", "", field)
    neighbors = FIELD_CHAIN_NEIGHBORS.get(base)
    if not neighbors:
        return False
    # 1) 候选骨自身明确属于**别的环节** → 否决。
    #    如上臂字段拿到小臂骨（ForeArm L）——名称已说明它是小臂。
    for other in _CHAIN_CATEGORIES:
        if other == category:
            continue
        if _bone_matches_category(feature.name, other):
            return True
    parent_category, child_category = neighbors
    # 名称已强命中的骨，不再用父子骨语义推翻它。
    #
    # 有些 rig 把肩部形变骨挂在上臂**之下**（实测 Vipe：正确的上臂骨
    # Bip001-L-UpperArm001 的子骨叫 Bip001-L-Shoulder001），按「子骨
    # 属于上一节」判定会把正确的上臂骨整根否决，上臂只能退而求其次
    # 拿到大腿的扭转骨，整条手臂链断裂。这类骨架里父子关系是设计
    # 差异而非错配，名称强证据优先；真错配（上臂字段拿到 ForeArm）
    # 由上面第 1 条自身类别判定兜住，不依赖父子语义。
    if _strong_alias_hit(field, _tokens(feature.name)):
        return False
    if parent_category:
        parent_name = feature.parent
        parent = features.get(parent_name) if parent_name else None
        if parent is not None and _bone_matches_category(parent.name,
                                                          child_category):
            return True
    if child_category:
        for child_name in feature.children:
            child = features.get(child_name)
            if child is None:
                continue
            if _bone_matches_category(child.name, parent_category):
                return True
    return False



# 辅助骨的名称限定词：带这些词的骨是缩放/扭曲/挂点骨，不是链上的主骨。
#
# 实测 DNF：小臂字段选中 `GD ForeArmLow Scl L`（0.815）而非主骨
# `G ForeArm L`（0.813），差距只有 0.002——缩放骨的拓扑分低 0.11，
# 却被高度/方向分的微小差异补回来。小臂一旦拿到缩放骨，手骨
# （挂在同一父骨下）就成了它的**兄弟**而非子骨，整条链断裂。
#
# 只收「明确表示辅助」的词。不能收 up/low/end 这类：`LeftUpLeg`
# 的 token 里就有 up，收进来会把大腿主骨误降权。
# 辅助骨名称限定词。`shape` 单独列出：Gley 的 Bn_Shape_* 是控制骨族，
# 不参与变形，却常与主骨同名（Bn_Shape_Bip001_Calf_L 抢走「ひざ」）。
# 不能收 up/low/end —— `LeftUpLeg` 的 token 里就有 up，会误伤大腿主骨。
SUPPORT_BONE_TOKENS = frozenset((
    "scl", "scale", "twist", "socket", "dummy", "helper", "offset",
    "shape",
))



# 语义命名：兜底候选要不要卡「名称证据」的前提。
#
# 名称分为 0 的候选只剩左右/高度/方向这类位置证据，无法区分上臂与
# 头发（蒂法实测），所以语义骨架必须卡。但「左大臂 / 左小臂」这种
# 全中文骨架压根没有可用的肢体别名——它的拓扑满分档同样靠名称判定
# （_has_child_of 查子骨别名），一起卡会把整条腿臂链卡空、字段整体
# 错位一级。
#
# 判据只看**肢体字段**：躯干别名（上半身/首/頭）在中文骨架里常有，
# 但它们不参与链式判断，不能作为「这是语义骨架」的证据。
_LIMB_PROBE_FIELDS = (
    "left_upper_arm_bone", "left_lower_arm_bone", "left_hand_bone",
    "left_thigh_bone", "left_calf_bone", "left_foot_bone",
)



def _has_limb_semantics(features, stats):
    """骨架里是否有任何一根骨带**有效**的肢体别名证据。

    阈值取包含档：编辑距离给的零头分（「左手」对 hand 得 0.075）不算
    证据，否则部分命名的骨架会被误判成语义骨架，回头把几何候选全卡死。
    """
    for feature in features.values():
        for field in _LIMB_PROBE_FIELDS:
            if name_contribution(field, feature.name, stats)[0] >= NAME_CONTAINS:
                return True
    return False



def _is_support_bone_name(bone_name):
    """骨名是否带辅助骨限定词（缩放/扭曲/挂点）。"""
    cached = _SUPPORT_BONE_CACHE.get(bone_name)
    if cached is not None:
        return cached
    tokens = _tokens(bone_name)
    joined = set(tokens)
    for index in range(len(tokens) - 1):
        joined.add(tokens[index] + tokens[index + 1])
    result = any(word in joined for word in SUPPORT_BONE_TOKENS)
    _SUPPORT_BONE_CACHE[bone_name] = result
    return result



def _strong_alias_hit(field, tokens):
    """是否命中强语义别名（带限定词、命中即可确定字段）。

    多字段共用的词（spine/hips/chest 等）只给 AMBIGUOUS_PRIMARY 指定的
    主字段精确档，其余仍走包含档——否则同一根骨会同时抢多个字段。
    """
    strong = STRONG_ALIAS_TOKENS.get(field)
    if not strong:
        return False
    joined = set(tokens)
    for index in range(len(tokens) - 1):
        joined.add(tokens[index] + tokens[index + 1])
    # 骨名若命中「指向别的字段的降级词」，说明它明确属于那个字段，
    # 不能因为同时含本字段的泛化词（如 UpperChest 含 chest）就拿精确档。
    for word in joined:
        primary = AMBIGUOUS_PRIMARY.get(word)
        if primary is not None and primary != field:
            return False
    for word in strong:
        if word in joined:
            return True
    return False



# ---------------------------------------------------------------- 四类证据

# 肢体链上「下一节」的类别：上臂 → 小臂 → 手；大腿 → 小腿 → 脚
_NEXT_CATEGORY = {
    "shoulder": "upper_arm",
    "upper_arm": "lower_arm",
    "lower_arm": "hand",
    "hand": "finger",
    "thigh": "calf",
    "calf": "foot",
    "foot": "toe",
}



def _has_child_of(feature, features, category):
    """子骨里是否有「下一节」类别的骨。

    用名称语义判断（名称含下一节的强语义别名），不依赖具体 rig 的
    命名风格。
    """
    nxt = _NEXT_CATEGORY.get(category)
    if nxt is None:
        return feature.child_count >= 1
    if nxt == "finger":
        # 下一节是手指：STRONG_ALIAS_TOKENS 里没有 finger 这个键
        # （手指按 thumb/index/… 分字段），查它会永远落空，手掌因此
        # 拿不到满档拓扑分。改走类别判定，认「finger/thumb/index…」。
        return any(_bone_matches_category(child_name, "finger")
                   for child_name in feature.children)
    wanted = STRONG_ALIAS_TOKENS.get(f"left_{nxt}_bone", ())
    for child_name in feature.children:
        child = features.get(child_name)
        if child is None:
            continue
        tokens = _tokens(child.name)
        joined = set(tokens)
        for index in range(len(tokens) - 1):
            joined.add(tokens[index] + tokens[index + 1])
        if any(word in joined for word in wanted):
            return True
    return False



def topology_contribution(field, feature, features=None):
    """拓扑证据：层级深度、链位置、父子关系。"""
    if features is None:
        features = {}
    category = _category(field)
    score = 0.5
    if category == "root":
        score = 1.0 if feature.depth == 0 else 0.2
    elif category == "control":
        score = 1.0 if feature.depth <= 3 else 0.5
        # 控制骨通常不蒙皮，带权重的形变骨应让位给身体链字段
        if feature.weight_sum > 0:
            score *= 0.6
    elif category == "hip":
        score = 1.0 if feature.depth <= 3 and feature.child_count >= 2 else 0.6
    elif category == "torso":
        score = 1.0 if feature.child_count >= 1 else (0.5 if field == "upper_body_bone" else 0.6)
    elif category == "neck":
        score = 1.0 if 1 <= feature.child_count <= 3 else 0.55
    elif category == "head":
        score = 1.0
    elif category == "eye":
        score = 1.0 if feature.child_count == 0 and feature.length > 0 else 0.6
    elif category == "chest":
        score = 1.0 if feature.weight_sum > 0 else 0.4
    elif category == "finger":
        score = 1.0 if (feature.child_count <= 1 if field.endswith("_3")
                        else feature.child_count == 1) else 0.7
    elif category == "shoulder":
        # 同 upper_arm：判「子骨里有没有上臂」而不是子骨数量。
        # Gley 的肩主骨 Bip001-L-Clavicle 挂着上臂 + 若干辅助骨，
        # 按数量只拿 0.6，被叶子状的控制骨 Bn_Shape_Shoulder_L 反超。
        score = 1.0 if _has_child_of(feature, features, category) else 0.6
    elif category in ("upper_arm", "lower_arm"):
        # 判据是「子骨里有下一节类型的骨」，而不是子骨数量：
        # 上臂挂着若干缩放骨时子骨数 > 1，但其中就含小臂；
        # 只看数量会让叶子状的缩放骨反超真实骨
        # （实测 DNF 的腕* 因此拿到 UpperArmMid 这类缩放骨）。
        score = 1.0 if _has_child_of(feature, features, category) else 0.55
    elif category == "hand":
        # 手掌的子骨里应有手指；只有缩放骨不算
        score = 1.0 if _has_child_of(feature, features, category) else 0.65
    elif category in ("thigh", "calf"):
        score = 1.0 if feature.child_count >= 1 else 0.55
    elif category == "foot":
        # 脚的子骨里应有脚趾；只有缩放骨不算
        score = 1.0 if _has_child_of(feature, features, category) else 0.65
    elif category == "toe":
        score = 1.0 if feature.child_count <= 1 else 0.75
    return TOPO_MAX * score, f"拓扑 {score:.2f}"



def geometry_contributions(field, feature, features, ctx):
    """几何证据：左右符号 0.15 + 高度分位 0.10 + 方向/长度比例 0.10。"""
    span = ctx["span"]
    side_axis = ctx["side_axis"]
    up_axis = ctx["up_axis"]

    side = _field_side(field)
    if side is None:
        side_raw, side_reason = 0.5, "中心骨"
    else:
        # 用「相对中轴」而不是「相对原点」判符号：模型整体不在世界原点时
        # （leviathan 左右骨都在负半轴），按原点判会把两侧都判成符号不符。
        # 左在哪一侧同样由数据决定（ctx["left_positive"]），不硬编码正半轴。
        mid = ctx.get("midline") or 0.0
        coord = feature.head[side_axis] - mid
        want_positive = (side == "L") == bool(ctx.get("left_positive", True))
        if abs(coord) > 1e-6 and (coord > 0) == want_positive:
            # 符号正确就该拿大部分分：侧向证据的核心作用是**区分左右**
            # （防止左右交叉），而不是「离中轴越远越好」。
            # 按纯距离算时，锁骨根这类本来就贴中轴的骨只拿 0.07，
            # 把本该正确的肩骨压到 0.69（实测 Gley），只能靠名称硬撑。
            reference = 0.05 * span if span > 0 else 1e-6
            side_raw = (SIDE_BASE
                        + (1.0 - SIDE_BASE) * min(1.0, abs(coord) / reference))
            side_reason = "左右符号正确"
        else:
            side_raw, side_reason = 0.0, "左右符号不符"

    height_raw = _band_score(Z_BANDS.get(field), feature.z_pct)
    height_reason = "高度吻合" if height_raw >= 0.99 else f"高度偏差 {height_raw:.2f}"

    category = _category(field)
    low, high = LENGTH_RATIOS.get(category, DEFAULT_LENGTH_RATIO)
    if span > 0:
        ratio = feature.length / span
        if low <= ratio <= high:
            length_raw = 1.0
        elif ratio < low:
            length_raw = max(0.0, ratio / low) if low > 0 else 1.0
        else:
            length_raw = max(0.0, 1.0 - (ratio - high) / (high * 2))
    else:
        length_raw = 0.5

    if category in ("finger", "toe") and feature.parent in features:
        own = _vunit(_vsub(feature.tail, feature.head))
        parent = features[feature.parent]
        parent_dir = _vunit(_vsub(parent.tail, parent.head))
        direction_raw = max(0.0, _vdot(own, parent_dir)) if own and parent_dir else 0.5
    else:
        direction_raw = 0.5  # 中性，不偏袒任何模型
    direction_raw = 0.5 * length_raw + 0.5 * direction_raw

    # 手指身份的几何推断：若能从物理位置推出这根骨是哪根手指，
    # 则用它覆盖方向项——这比父子方向一致性更能定住手指归属。
    # 注意：推断只影响打分，不排除候选。特殊骨架（握拳、多指畸形）
    # 可能让推断失准，此时退化为「不给几何分」，仍由名称证据决定，
    # 不会因为推断错误而把正确的候选排除掉。
    finger_note = ""
    geo_ratio, geo_reason = finger_geo_contribution(
        field, feature, ctx.get("finger_roles") or {})
    if geo_ratio is not None:
        if geo_ratio == 0.0:
            direction_raw = 0.0
        else:
            direction_raw = geo_ratio
        finger_note = geo_reason

    parts = {
        "side": SIDE_MAX * side_raw,
        "height": HEIGHT_MAX * height_raw,
        "direction": DIRECTION_MAX * direction_raw,
    }
    reasons = [side_reason, height_reason, f"方向长度 {direction_raw:.2f}"]
    if finger_note:
        reasons.append(finger_note)
    return parts, "、".join(reasons)



# 权重证据：只作否决条件，不贡献分数。
#
# 口径是「该骨影响的顶点高度区间」与「字段高度带」的重叠：
#   · 区间用 5% / 95% 加权分位数，避免个别离群顶点决定边界；
#   · 覆盖率 = 重叠长度 / 影响区间长度，低于 30% 视为「明显不重叠」而否决；
#   · 影响高度大多越出骨架自身范围（超过一半权重落在 0~1 之外）时，
#     说明权重数据不可信（离群顶点、网格与骨架单位不一致），不作否决。
WEIGHT_QUANTILE_LOW = 0.05

WEIGHT_QUANTILE_HIGH = 0.95

WEIGHT_OVERLAP_MIN = 0.30


# 控制器字段不受权重门槛约束：MMD 里这些是不带蒙皮的控制骨。
WEIGHT_GATE_EXEMPT_FIELDS = frozenset((
    "all_parents_bone", "center_bone", "groove_bone", "control_center_bone",
))



def weight_height_interval(feature):
    """该骨影响顶点的高度区间（加权 5%~95% 分位数），取不到返回 None。"""
    hist = getattr(feature, "weight_hist", None)
    if not hist:
        return None
    total = sum(hist)
    far = getattr(feature, "weight_far", 0.0)
    if total <= 0 or far > total:
        return None
    bins = len(hist)
    low_target = total * WEIGHT_QUANTILE_LOW
    high_target = total * WEIGHT_QUANTILE_HIGH
    acc = 0.0
    low_bin = 0
    high_bin = bins - 1
    low_done = False
    for index, weight in enumerate(hist):
        acc += weight
        if not low_done and acc >= low_target:
            low_bin = index
            low_done = True
        if acc >= high_target:
            high_bin = index
            break
    return (low_bin / bins, (high_bin + 1) / bins)



# 零权重仍可竞争主骨字段的类别：只收四肢长骨段。这类骨的蒙皮权重常被
# 挂到同段的 twist / 形变子骨上（UE、王者荣耀系），主骨自身权重为 0。
# 手指**不在此列**：手指骨本身就是形变骨，没有权重说明这一节真的不驱动
# 网格（实测 PMX 骨架左小指四节全为 0，右手有 334 个顶点）。这类骨保持
# 留空由用户手填，不放行——否则会把不形变的骨填进手指字段，看起来填满
# 了却是废的。
_WEIGHTLESS_EXEMPT_CATEGORIES = ("upper_arm", "lower_arm", "thigh", "calf")


def _is_parent_of_weighted_bone(feature, features):
    """零权重骨是否为有权重骨（twist / 形变子骨）的直接父级。

    UE、王者荣耀系把蒙皮权重挂在上臂/小臂/大腿/小腿的 twist 子骨上，
    解剖主骨本身权重为 0。只有「父级 + 名称强命中」两条同时成立，
    才能确认这根零权重骨是那段肢体的本体，而不是空控制骨或别人的挂点。
    """
    if not features:
        return False
    for child_name in getattr(feature, "children", ()) or ():
        child = features.get(child_name)
        if child is not None and child.weight_sum > 0:
            return True
    return False


def weight_gate_violated(field, feature, ctx, features=None):
    """权重门槛是否否决该候选（权重只作判断条件，不贡献分数）。

    ① 没有蒙皮权重的骨不能竞争主骨字段。控制器字段除外——MMD 的
       全ての親 / センター / グルーブ / 操作中心本来就是不带蒙皮的控制骨。
       整套骨架都没有任何蒙皮（纯 rig、单元测试）时这条无从判断，不作否决。
    ② 该骨影响顶点的高度区间与字段高度带明显不重叠时否决：区间取
       加权 5%/95% 分位数，覆盖率低于 WEIGHT_OVERLAP_MIN 即否决。
    """
    if field in NO_AUTO_MATCH_FIELDS or field in WEIGHT_GATE_EXEMPT_FIELDS:
        return False
    if not ctx.get("has_skin_weights"):
        return False
    if feature.weight_sum <= 0:
        # 权重为 0 并不等于「无关辅助骨」：UE / 王者荣耀系（镜实测）把蒙皮
        # 权重挂在上臂、小臂的 twist / 形变子骨上，解剖主骨本身权重为 0
        # ——upperarm_l 权重 0，upperarm_twist_01_l 1308，导致整条手臂链
        # 被这条门槛全部否决、重建阶段因缺左腕/右腕直接拒绝。
        # 只对四肢长骨段放行，且要求它是有权重骨的直接父级（见上）。
        # 躯干零权重骨（Spine 这类控制骨）仍按原规则否决，否则会让控制骨
        # 顶替上半身。
        if (_category(field) in _WEIGHTLESS_EXEMPT_CATEGORIES
                and _strong_alias_hit(field, _tokens(feature.name))
                and _is_parent_of_weighted_bone(feature, features)):
            return False
        return True
    band = Z_BANDS.get(field)
    interval = weight_height_interval(feature)
    if not band or interval is None:
        return False
    low, high = band
    interval_low, interval_high = interval
    width = interval_high - interval_low
    if width <= 0:
        return False
    overlap = min(high, interval_high) - max(low, interval_low)
    coverage = max(0.0, overlap) / width
    return coverage < WEIGHT_OVERLAP_MIN



def weightless_with_children(feature, features):
    """骨自身无蒙皮权重、且整棵子树都没有权重 → 对形变没有任何作用。

    只看直接子骨会误杀「自身空壳、孙骨带权重」的中继骨（那根骨仍是形变链
    上的一环），所以必须看整棵子树。
    """
    if feature.weight_sum > 0:
        return False
    stack = list(feature.children)
    seen = {feature.name}
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        child = features.get(name)
        if child is None:
            continue
        if child.weight_sum > 0:
            return False
        stack.extend(child.children)
    return True


def score_candidate(field, feature, features, ctx):
    # 执行顺序约定：**所有与名称无关的硬否决先做完，最后才算名称证据**。
    # name_contribution 要跑编辑距离，是整条流水线最贵的一步（实测占
    # solve 总耗时 40% 以上）；而脊柱链 / 中轴距离 / 手指域 / 手臂域这些
    # 否决只是集合成员测试和坐标比较。否决之间是 AND 关系，谁先谁后
    # 不影响结果，但先判便宜的能把绝大多数「明显不相关」的骨挡在
    # 名称计算之外（大骨架里 70% 以上的骨是被域过滤掉的）。
    #
    # 左右符号按 0.15 权重参与几何分，而非硬过滤：即使左右轴判定有偏差，
    # 名称证据仍有机会入选，由镜像约束在成对字段间兜底。
    # 例外：左右胸是成对侧别骨，中轴胸腔骨（Chest/Spine）名字含 chest 会误命中
    # 别名，须硬过滤掉，否则与上半身2抢同一根骨并导致左右胸留空。
    category = _category(field)
    side = _field_side(field)
    # 骨自身没有蒙皮权重、直接子骨也全没有权重 → 这根骨及其下一层都不参与
    # 形变，不可能是任何一个字段的真身（合并进来的空壳骨架、绑定用占位骨
    # 都属于这一类）。纯 rig / 没有蒙皮数据的骨架不受此限。
    if ctx.get("has_skin_weights") and weightless_with_children(feature, features):
        return None
    if side is not None and category == "chest":
        coord = feature.head[ctx["side_axis"]]
        if abs(coord) <= 1e-6 or (coord > 0) != (side == "L"):
            return None
    # 几何推断出的手指骨只归手指字段：非手指字段（手臂、腿、躯干等）
    # 若拿手指骨当候选，回溯会把手臂字段抢到手指骨上，导致
    # 手指字段无骨可用、出现半截手指。
    finger_roles = ctx.get("finger_roles") or {}
    if category != "finger" and feature.name in finger_roles:
        return None
    # 反向约束（手指字段）：
    #   ① 骨必须长在同侧的上肢分支上——手指骨必然是手掌骨的后代，
    #      域外的骨（躯干、腿、头发、眼球、武器挂点）一律排除；
    #   ② 还需有明确依据：名称命中手指别名，或被几何推断确认为手指。
    # 躯干类字段的候选不能在四肢域内：躯干骨与四肢骨虽同属一棵子树，
    # 但「下半身」拿到手掌骨是明显错误（实测 DNF 会这样）。
    # 域的划分见 _compute_limb_domains：四肢域 = 手掌及其子树 +
    # 沿父链到分叉点（锁骨/肩）之间的骨。
    if field in SPINE_BONE_FIELDS:
        # 脊柱链约束：中心骨必须是脊柱上的骨，偏离的左右肢体骨
        # （大腿、手臂）不该被填进来。用拓扑而非距离判定——髋关节
        # 距中轴约身高的 5%，纯距离阈值很难卡准。
        spine_chain = ctx.get("spine_chain")
        if (spine_chain and ctx.get("spine_chain_trusted", True)
                and feature.name not in spine_chain):
            # 下半身在 MMD 里与上半身是**兄弟**（都挂在腰下），不在
            # 「自下而上」的脊柱链上。只认链内骨会把下半身整列误杀
            # （实测 PMX 骨架 lower_body 空），故它的父级在链上即可。
            if not (field == "lower_body_bone"
                    and feature.parent in spine_chain):
                return None
        span = ctx.get("span") or 0.0
        axis = ctx.get("midline")
        if span > 0 and axis is not None:
            offset = abs(feature.head[ctx["side_axis"]] - axis)
            if offset > span * MIDLINE_TOLERANCE:
                return None
        # 高度不设硬否决：_band_score 已按高斯衰减给高度打分（带内 1.0，
        # 带外随距离平滑衰减），再叠一道「出带即否」等于用两个阈值判同一
        # 件事——镜的 pelvis 只超出下半身带上界 0.002 就被整列否决。
        # 位置明显不对的骨（头顶末端骨填「下半身」这类）由脊柱链、中轴、
        # 权重三条结构约束挡住，不靠高度带。    
        # 上半身必须落在脊柱链的「底部一截」：父链上已经有脊柱/胸腔骨
        # 的候选其实是 上半身2~5 的位置，不能顶替上半身。
        if field == "upper_body_bone" and _spine_ancestor_conflict(
                feature, features, spine_chain):
            return None
    if category in ("torso", "center", "hip"):
        torso_domain = ctx.get("torso_domain")
        if torso_domain and feature.name not in torso_domain:
            return None

    # 上肢字段的候选必须在同侧上肢域内。域 = 手掌骨子树 + 沿父链向上的
    # 手臂骨（到贴近中轴处停），见 _compute_arm_domains。没有这条约束时，
    # 上臂/小臂/手的候选会退化成「同侧、同高度的任意骨」——蒂法实测把
    # 头发骨填进上臂，镜把头发物理骨填进小腿和手。
    if category in ("shoulder", "upper_arm", "lower_arm", "hand"):
        arm_domains = ctx.get("arm_domains") or {}
        arm_side = "left" if side == "L" else "right"
        domain = arm_domains.get(arm_side)
        if domain and feature.name not in domain:
            return None

    # 下肢字段同理：区域拟合成功时只在本侧腿区域里选，头发 / 裙摆这类
    # 一路垂到脚踝的旁支不会被填成小腿。
    if category in ("thigh", "calf", "foot", "toe"):
        leg_domains = ctx.get("leg_domains") or {}
        leg_side = "left" if side == "L" else "right"
        domain = leg_domains.get(leg_side)
        if domain and feature.name not in domain:
            return None

    if category == "finger":
        domain = (ctx.get("finger_domains") or {}).get(
            "left" if field.startswith("left_") else "right")
        if domain is not None and feature.name not in domain:
            return None

    # 几何身体划分的跨域否决：只挡「腿里的骨当上臂」这类结构错误，
    # 域内选哪根骨仍由名称/权重决定。plan 为空（解析失败或低置信）时
    # 整段不生效，几何判错也不会误杀。
    if body_plan_rejects(field, feature, ctx.get("body_plan")):
        return None

    # 父子关系反了 → 否决：把子骨当父骨（如上臂字段拿到小臂骨）
    # 是结构性错误，不是分数高低问题，直接排除。
    if chain_relation_violated(field, feature, features):
        return None
    # 同父下有正牌主骨时，辅助骨让位
    if _shadowed_by_main_bone(field, feature, features):
        return None
    # 权重只作门槛：无蒙皮不能竞争主骨字段，质心明显越界则否决
    if weight_gate_violated(field, feature, ctx, features):
        return None

    name_raw, name_reason = name_contribution(field, feature.name, ctx["stats"])
    # 语义字段缺少命名证据时，单靠高度带会命中头发、脚趾等无关骨骼。
    # 阈值用 NAME_CONTAINS(0.25) 而不是 >0——编辑距离给的零头分
    # （如「LeftToe_End」对 eye 得 0.01）不算有效证据。
    if name_raw < NAME_CONTAINS and category in ("eye", "chest"):
        return None
    if category == "finger" and not (name_raw > 0.0
                                     or feature.name in finger_roles):
        return None

    topo_raw, topo_reason = topology_contribution(field, feature, features)
    geo_parts, geo_reason = geometry_contributions(field, feature, features, ctx)
    if geo_parts is None:
        # 几何推断判定该骨的手指身份与字段冲突，排除此候选
        return None

    parts = {"name": name_raw, "topology": topo_raw, **geo_parts}
    raw = sum(parts.values())
    score = raw / RAW_TOTAL
    reason = "；".join(r for r in (name_reason, topo_reason, geo_reason) if r)
    return {
        "field": field,
        "bone": feature.name,
        "score": score,
        "raw": raw,
        "parts": parts,
        "reason": reason,
    }



# 判「上半身的父链上还有没有脊柱/胸腔骨」时用的词表。
# 刻意不收 "body"：XPS 系骨架常有一根叫 Body 的根骨，收进来会把
# 任何候选都误杀，上半身整列空掉。
_SPINE_ANCESTOR_TOKENS = ("spine", "chest", "torso", "ribcage", "sternum",
                          "上半身", "胸", "背")



def _spine_ancestor_conflict(feature, features, spine_chain=None):
    """上半身候选的父链上是否已有脊柱/胸腔骨。

    MMD 的「上半身」是脊柱链最下面一节，父链上只能是骨盆/腰这类
    非胸腔骨。Mixamo 的 Spine1 头上还有 Spine，说明它已经是 上半身2
    的位置——bac4365 里两者只差权重证据 0.005（Spine1 0.755 /
    Spine 0.750），没有这条约束时上半身会被顶上去一节。
    """
    parent = feature.parent
    while parent:
        ancestor = features.get(parent)
        if ancestor is None:
            break
        if spine_chain and ancestor.name not in spine_chain:
            parent = ancestor.parent
            continue
        if any(token in ancestor.name.lower()
               for token in _SPINE_ANCESTOR_TOKENS):
            return True
        parent = ancestor.parent
    return False

