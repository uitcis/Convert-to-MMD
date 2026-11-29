"""方案 C 的打分与约束求解核心：不依赖 bpy / mathutils，可独立单元测试。

原始贡献分（合计 1.20，最终除以 RAW_TOTAL 归一到 0~1）：

    名称  0.40（精确同义）/ 0.25（包含）/ 0.00~0.15（编辑距离）
    拓扑  0.25（层级深度、链位置、父子关系）
    几何  0.15（左右符号）+ 0.10（高度分位）+ 0.10（方向/长度比例）
    权重  0.05~0.20（影响区域落在预期部位；手指/脚趾取高值）

向量按 duck typing 处理：任何支持 v[0] / v[1] / v[2] 下标的对象均可，
因此 mathutils.Vector 和普通测试用三元组都可直接传入。
"""

import json
import math
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher

try:  # 作为插件包的一部分导入
    from ..bone_map_and_group import mmd_bone_map
except (ImportError, ValueError):  # 作为独立模块导入（单元测试）
    try:
        from bone_map_and_group import mmd_bone_map
    except ImportError:
        # 独立导入时本模块位于 tools/，bone_map_and_group 在项目根，
        # 需要把项目根加入 sys.path 才能找到。否则 mmd_bone_map 为空，
        # FIELD_ORDER 会静默退化成只剩 breast_parent_bone。
        import sys as _sys
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        try:
            from bone_map_and_group import mmd_bone_map
        except ImportError:
            mmd_bone_map = {}

FIELD_ORDER = list(mmd_bone_map.keys()) + ["breast_parent_bone"]

# 面板/提示展示用名：内部字段名 -> MMD 日文骨骼名
FIELD_LABELS = dict(mmd_bone_map)
FIELD_LABELS["breast_parent_bone"] = "胸親父级"


def field_label(field):
    """把内部字段名转成对应的 MMD 日文骨骼名，未收录时原样返回。"""
    return FIELD_LABELS.get(field, field)

# 原始分上限
NAME_EXACT = 0.40
NAME_CONTAINS = 0.25
NAME_EDIT_MAX = 0.15
TOPO_MAX = 0.25
# 侧向分的「符号正确」基础档：符号不符仍是 0，只是不再因贴近中轴
# 而额外受罚（锁骨根、内踝这类骨本来就靠中轴）。
SIDE_BASE = 0.7

SIDE_MAX = 0.15
HEIGHT_MAX = 0.10
DIRECTION_MAX = 0.10
# 权重不再贡献分数，只作否决条件（见 weight_gate_violated），原始分
# 上限从 1.20 收回 1.00。阈值按「同样的原始分门槛」换算：新阈值 =
# 旧阈值 × 1.20，判定严格程度不变（例如 0.55×1.20 = 0.66 原始分）。
RAW_TOTAL = (NAME_EXACT + TOPO_MAX + SIDE_MAX + HEIGHT_MAX
             + DIRECTION_MAX)  # 1.00

EDIT_MIN_RATIO = 0.60      # 编辑距离低于此值不给分
CONFIDENCE_THRESHOLD = 0.66    # 原 0.55（原口径下 0.66 原始分）
MIN_CANDIDATE_SCORE = 0.42     # 原 0.35
SPARE_CANDIDATE_SCORE = 0.18   # 兜底候选下限（原 0.15）
MIRROR_TOLERANCE = 0.08    # 左右镜像误差（相对身高）
LOW_CONF_REPORT_SCORE = 0.54   # 原 0.45
DERIVED_THRESHOLD = 0.60   # 拓扑派生骨（如上半身链）的放宽阈值（原 0.50）
MAX_CANDIDATES = 6
MAX_SEARCH_NODES = 200000
FILL_BONUS = 0.18          # 回溯目标：鼓励填满字段（原 0.15）

PRESET_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "presets"
)

# 父 -> 子，只有两侧都分配时才校验
# 中心骨的高度序约束（下侧字段的骨必须低于上侧字段的骨）。
#
# 只约束**确实是链式关系**的字段：上半身 → 上半身2 → 首 → 頭。
#
# 注意：下半身与上半身在 MMD 里是**兄弟**（都挂在腰下），
# 不是父子，缩放骨的位置可能让「下半身」比「上半身」还低
# （实测 DNF 的 GDP Pelvis Scl 就低于 G TorsoBase），
# 故不能拿来做高度序约束，否则会误杀正确候选。
CENTER_HEIGHT_CHAINS = (
    ("upper_body_bone", "upper_body2_bone"),
    ("upper_body2_bone", "neck_bone"),
    ("neck_bone", "head_bone"),
)

CHAIN_PAIRS = [
    ("lower_body_bone", "left_thigh_bone"),
    ("lower_body_bone", "right_thigh_bone"),
    ("left_thigh_bone", "left_calf_bone"),
    ("right_thigh_bone", "right_calf_bone"),
    ("left_calf_bone", "left_foot_bone"),
    ("right_calf_bone", "right_foot_bone"),
    ("left_foot_bone", "left_toe_bone"),
    ("right_foot_bone", "right_toe_bone"),
    ("left_shoulder_bone", "left_upper_arm_bone"),
    ("right_shoulder_bone", "right_upper_arm_bone"),
    ("left_upper_arm_bone", "left_lower_arm_bone"),
    ("right_upper_arm_bone", "right_lower_arm_bone"),
    ("left_lower_arm_bone", "left_hand_bone"),
    ("right_lower_arm_bone", "right_hand_bone"),
    ("upper_body_bone", "upper_body2_bone"),
    ("upper_body2_bone", "upper_body3_bone"),
    ("upper_body3_bone", "upper_body4_bone"),
    ("upper_body4_bone", "upper_body5_bone"),
    ("neck_bone", "head_bone"),
]

FINGER_FIELDS = [f for f in FIELD_ORDER
                 if re.match(r"^(left|right)_(thumb|index|middle|ring|pinky)_", f)]


def _finger_joint_pairs():
    """同一根手指内任意两节的父子对：近端节必须是远端节的祖先。

    这是**所有**人形手都成立的解剖约束，与命名、骨架风格无关：
    一根手指的骨架必然是 hand → 指根 → 中节 → 末节的单链。
    没有这条约束时，名称兜底会把同一字段的三节填到三条不同链上
    （实测：几何形态不规范的 4 指骨架里，拇指 0/1/2 节分别落在
    Finger0/Finger2/Finger3 三条链上，成了「拼凑手指」）。

    取**所有**配对而非仅相邻配对：祖先关系可传递，约束等价；而当中间
    某节没填上时（如 pinky 只有 1、3 节），相邻配对会失效，全配对仍能
    拦住「1 节在 A 链、3 节在 B 链」的跨链错配。

    按字段名的节号自动分组，不假定指头数量，也不假定每指节数。
    """
    groups = {}
    for field in FINGER_FIELDS:
        side, finger, joint = field.split("_")
        groups.setdefault((side, finger), []).append(int(joint))
    pairs = []
    for (side, finger), joints in groups.items():
        joints.sort()
        for i, lo in enumerate(joints):
            for hi in joints[i + 1:]:
                pairs.append((f"{side}_{finger}_{lo}", f"{side}_{finger}_{hi}"))
    return pairs


CHAIN_PAIRS.extend(_finger_joint_pairs())
_FINGER_FIELD_SET = frozenset(FINGER_FIELDS)


def _build_chain_index():
    """字段 -> ((作为哪一侧, 对端字段), ...)，供 chain_ok 快速查询。"""
    index = {}
    for parent_field, child_field in CHAIN_PAIRS:
        index.setdefault(parent_field, []).append((True, child_field))
        index.setdefault(child_field, []).append((False, parent_field))
    return index


_CHAIN_INDEX = _build_chain_index()

# 字段优先级：能靠 _post_complete 拓扑推导的辅助骨是低优先级，冲突时
# 让位给必须独立匹配的真实骨。低优先级仅限 MMD 特有的推导骨——上半身
# 2~5 与胸親父级；四肢/頭/腰虽然在链里有父子关系，但都有独立骨骼，
# 仍需独立匹配。只影响回溯目标函数，不改变候选打分与阈值；排序仍按
# 分数优先，避免低分控制骨抢占主链骨（见 testmiku 修复）。
AUTO_COMPLETE_FIELDS = frozenset(
    f"upper_body{i}_bone" for i in (2, 3, 4, 5)
) | {"breast_parent_bone"}

# 不参与自动匹配的字段：完全由主链拓扑推导得出，不进回溯、不占候选骨。
#
# 上半身2~5 是 MMD 在「上半身」与「首」之间插入的过渡骨，多数骨架
# 没有对应骨骼；少数有（如 Gley 的 Spine3）但命名千差万别。让它们
# 参与回溯会抢走真实骨——实测 upper_body4 曾抢走「左肩」，
# 导致整条手臂链崩掉。改为只走推导：从 neck 沿父链回溯到 upper_body
# 之间的中间骨依次填入。
#
# 胸親父级与左右胸同理：它们都是可选辅助骨，名字里的 chest 会与
# 上半身2 争同一根脊柱骨（Spine1 / Chest），把推导卡死——
# 实测 upper_body2 因此一直推不出来。改为不参与匹配、不占骨，
# 胸親父级仍按主链推导（允许复用上半身链的骨），左右胸留空待手填。
NO_AUTO_MATCH_FIELDS = frozenset(
    [f"upper_body{i}_bone" for i in (2, 3, 4, 5)]
    + ["breast_parent_bone", "left_chest_bone", "right_chest_bone"]
)
PRIORITY_BONUS_MUST_MATCH = 0.18   # 无法补全的字段：保留价值奖励（原 0.15）


def field_priority(field):
    """字段优先级：2=必须独立匹配（高），1=可拓扑补全（低）。"""
    return 1 if field in AUTO_COMPLETE_FIELDS else 2


# 核心骨（MMD 变形必需的面板标签带 * 号）：上半身、首、頭、肩、腕、
# ひじ、手首、足、ひざ、足首。
#
# 这些骨在 MMD 里是标准骨骼，缺了会影响变形；同层竞争时它们应优先
# 拿到候选骨。反之「操作中心 / 全ての親 / センター / グルーブ / 腰 /
# 下半身 / 目 / 足先EX」是扩展骨骼，可让位。
CORE_BONE_FIELDS = frozenset((
    "upper_body_bone", "neck_bone", "head_bone",
    "left_shoulder_bone", "right_shoulder_bone",
    "left_upper_arm_bone", "right_upper_arm_bone",
    "left_lower_arm_bone", "right_lower_arm_bone",
    "left_hand_bone", "right_hand_bone",
    "left_thigh_bone", "right_thigh_bone",
    "left_calf_bone", "right_calf_bone",
    "left_foot_bone", "right_foot_bone",
))


def is_core_bone(field):
    """是否 MMD 必需的核心骨（面板标签带 *）。"""
    return field in CORE_BONE_FIELDS


# 优先级分档（数值小的先处理、先占候选骨）：
#   0 核心骨     —— 面板带 * 的 MMD 必需骨，缺了影响变形
#   1 第二档     —— 下半身：躯干主体，比其它扩展骨重要
#   2 扩展骨     —— 操作中心 / 全ての親 / センター / グルーブ / 腰 /
#                    目 / 足先EX：能填就填，可让位
PRIORITY_TIER_CORE = 0
PRIORITY_TIER_SECOND = 1
PRIORITY_TIER_EXTEND = 2

# 第二档字段：下半身
SECOND_TIER_FIELDS = frozenset(("lower_body_bone",))


def priority_tier(field):
    """字段的优先级档位。"""
    if is_core_bone(field):
        return PRIORITY_TIER_CORE
    if field in SECOND_TIER_FIELDS:
        return PRIORITY_TIER_SECOND
    return PRIORITY_TIER_EXTEND


# 求解顺序：按解剖层级「从中心到末端」推进。
# 用户 2026-11-27 提出的顺序——先中心骨骼，再上肢，然后手掌、手指，
# 再下肢，最后脚。
#
# 为什么按这个顺序而不是「候选分最高优先」：
#   骨骼归属有明确的解剖层级，末端骨（手指、脚趾）数量多、长得像，
#   若让它们先挑骨，会抢走本该属于上肢/下肢的骨头。改成从中心向外
#   推进后：中心骨先定 → 上肢拿走臂骨 → 手掌手指只剩手指骨可用 →
#   下肢 → 脚趾，天然避免跨层级抢骨。
SOLVE_STAGE_ORDER = (
    "center",   # 中心骨骼：操作中心、全ての親、センター、グルーブ、腰
    "torso",    # 躯干：下半身、上半身、首、頭、左右胸
    "arm",      # 上肢：肩 → 腕 → 肘
    "hand",     # 手：手首 → 手指根部
    "fingertip",  # 手指：由根部向末端逐节推算
    "leg",      # 下肢：大腿 → 小腿
    "foot",     # 脚：足首 → 足趾
    "derived",  # 可拓扑推导的辅助骨：上半身2~5、胸親父级
)

# 各层级的字段归类
_SOLVE_STAGE_FIELDS = {
    "center": ("all_parents_bone", "center_bone", "groove_bone",
               "control_center_bone", "hip_bone"),
    "torso": ("lower_body_bone", "neck_bone", "head_bone",
              "breast_parent_bone",
              "left_chest_bone", "right_chest_bone"),
    "arm": ("left_shoulder_bone", "right_shoulder_bone",
            "left_upper_arm_bone", "right_upper_arm_bone",
            "left_lower_arm_bone", "right_lower_arm_bone"),
    "hand": ("left_hand_bone", "right_hand_bone"),
    "leg": ("left_thigh_bone", "right_thigh_bone",
            "left_calf_bone", "right_calf_bone"),
    "foot": ("left_foot_bone", "right_foot_bone",
             "left_toe_bone", "right_toe_bone"),
}


def finger_segment(field):
    """手指字段的节序号；拇指从 0 起，其余手指从 1 起。非手指返回 None。"""
    match = re.match(r"^(left|right)_(thumb|index|middle|ring|pinky)_(\d)$", field)
    if not match:
        return None
    return int(match.group(3))


# 中心骨内部的解剖顺序：自下而上一条链，父字段先于子字段处理，
# 这样高度序约束（chain_ok）在子字段判定时父字段已赋值。
CENTER_BONE_ORDER = (
    "all_parents_bone", "center_bone", "groove_bone", "hip_bone",
    "lower_body_bone", "upper_body_bone", "upper_body2_bone",
    "upper_body3_bone", "upper_body4_bone", "upper_body5_bone",
    "neck_bone", "head_bone",
    "left_chest_bone", "right_chest_bone",
)


def center_bone_rank(field):
    """中心骨链内的序号，数值小的先处理；不在链上的返回大值。"""
    try:
        return CENTER_BONE_ORDER.index(field)
    except ValueError:
        return len(CENTER_BONE_ORDER)


def solve_stage(field):
    """字段所属的求解层级；不在表中的按就近归类。"""
    if field in FINGER_FIELDS:
        # 手指统一归到 fingertip 层，层内再按节号从根部向末端推算
        return "fingertip"
    for stage, fields in _SOLVE_STAGE_FIELDS.items():
        if field in fields:
            return stage
    # 上半身2~5 与胸親父级是可拓扑推导的辅助骨：它们在标准骨架里
    # 没有独立骨骼，靠主链推导。放最后处理，避免抢走真实骨
    # （早期版本里 upper_body4 抢走了「左肩」，导致整条手臂链崩掉）。
    if field in AUTO_COMPLETE_FIELDS:
        return "derived"
    if field.startswith("upper_body"):
        return "torso"
    return "torso"


def solve_stage_rank(field):
    """求解层级序号，数值小的先处理。"""
    try:
        return SOLVE_STAGE_ORDER.index(solve_stage(field))
    except ValueError:
        return len(SOLVE_STAGE_ORDER)


CORE_BONE_BONUS = 0.144       # 核心骨（MMD 必需，面板带 *）的目标加成（原 0.12）
SECOND_TIER_BONUS = 0.06      # 第二档（下半身）的目标加成（原 0.05）
# 中心骨偏离身体中轴的容差（相对身高）。
#
# 实测三个模型的真实脊柱骨偏移只有 0.01~0.04%（170cm 身高约 0.2~0.7mm），
# 而最近的左右侧骨是肩骨 3.27%、髋骨 4.85%。原先取 3% 等于把阈值压在
# 肩骨边上（只差 0.27 个百分点），换个肩窄些的模型就会放过肩骨。
# 收到 1%：仍比真实脊柱骨宽 25 倍（容得下姿态化/不对称骨架的偏移），
# 又离肩骨有 3 倍余量。
MIDLINE_TOLERANCE = 0.01


def field_bonus(field):
    """回溯目标函数里的字段奖励。

    两层含义：
      - 可推导字段（upper_body2~5、胸親）不给奖励，让位给真实骨；
      - 核心骨（面板带 * 的 MMD 必需骨）额外加成——缺了会影响变形，
        扩展骨骼（センター/グルーブ/腰 等）可以让位。
    """
    bonus = PRIORITY_BONUS_MUST_MATCH if field_priority(field) == 2 else 0.0
    tier = priority_tier(field)
    if tier == PRIORITY_TIER_CORE:
        bonus += CORE_BONE_BONUS
    elif tier == PRIORITY_TIER_SECOND:
        bonus += SECOND_TIER_BONUS
    return bonus

# 各字段期望的高度区间（0=最低，1=最高）
Z_BANDS = {
    "head_bone": (0.80, 1.00),
    "neck_bone": (0.66, 0.92),
    "upper_body_bone": (0.40, 0.72),
    "upper_body2_bone": (0.48, 0.80),
    "upper_body3_bone": (0.52, 0.85),
    "upper_body4_bone": (0.55, 0.88),
    "upper_body5_bone": (0.58, 0.90),
    "hip_bone": (0.26, 0.56),
    # 骨盆骨的高度上限不能卡在 0.56：VRM/VRoid 系骨架（TestMiku）的 Hips
    # 在 59.2% 身高处，卡 0.56 会把下半身的候选全部清空，骨盆骨反而被
    # センター 捡走，两个模型的「下半身/センター」结果恰好相反。
    "lower_body_bone": (0.24, 0.65),
    "control_center_bone": (0.20, 0.80),
    "all_parents_bone": (0.00, 1.00),
    "center_bone": (0.20, 0.80),
    "groove_bone": (0.20, 0.80),
    "breast_parent_bone": (0.50, 0.90),
}
for _side in ("left", "right"):
    Z_BANDS.update({
        f"{_side}_shoulder_bone": (0.55, 0.92),
        f"{_side}_upper_arm_bone": (0.30, 0.92),
        f"{_side}_lower_arm_bone": (0.20, 0.90),
        f"{_side}_hand_bone": (0.15, 0.90),
        f"{_side}_thigh_bone": (0.15, 0.60),
        f"{_side}_calf_bone": (0.04, 0.40),
        f"{_side}_foot_bone": (0.00, 0.20),
        f"{_side}_toe_bone": (0.00, 0.16),
        f"{_side}_eye_bone": (0.75, 1.00),
        f"{_side}_chest_bone": (0.45, 0.85),
    })
    for _finger in ("thumb", "index", "middle", "ring", "pinky"):
        for _i in ("0", "1", "2", "3"):
            Z_BANDS[f"{_side}_{_finger}_{_i}"] = (0.10, 0.95)

# 相对身高的期望骨长区间，用于方向/长度比例分
LENGTH_RATIOS = {
    "finger": (0.008, 0.060),
    "toe": (0.008, 0.060),
    "eye": (0.000, 0.035),
    "hand": (0.015, 0.100),
    "foot": (0.020, 0.140),
    "head": (0.050, 0.300),
    "chest": (0.010, 0.120),
    "neck": (0.020, 0.150),
}
DEFAULT_LENGTH_RATIO = (0.010, 0.350)

FINGER_ALIASES = {
    "thumb": [("thumb",), ("pollex",), ("finger", "0")],
    "index": [("index",), ("indexfinger",), ("finger", "1")],
    "middle": [("middle",), ("middlefinger",), ("finger", "2")],
    "ring": [("ring",), ("ringfinger",), ("finger", "3")],
    "pinky": [("pinky",), ("little",), ("pinkie",), ("finger", "4")],
}

ALIAS_TOKENS = {
    "head_bone": [("head",)],
    "neck_bone": [("neck",)],
    "upper_body_bone": [("spine",), ("torso",), ("abdomen",), ("upperbody",)],
    "upper_body2_bone": [("chest",), ("spine1",), ("upperchest",)],
    "upper_body3_bone": [("upperchest",), ("spine2",)],
    "upper_body4_bone": [("spine3",)],
    "upper_body5_bone": [("spine4",)],
    "hip_bone": [("hips",), ("pelvis",), ("hip",)],
    "lower_body_bone": [("hips",), ("pelvis",), ("lowerbody",)],
    "left_shoulder_bone": [("clavicle",), ("shoulder",)],
    "right_shoulder_bone": [("clavicle",), ("shoulder",)],
    "left_upper_arm_bone": [("upperarm",), ("arm",)],
    "right_upper_arm_bone": [("upperarm",), ("arm",)],
    "left_lower_arm_bone": [("forearm",), ("lowerarm",), ("elbow",)],
    "right_lower_arm_bone": [("forearm",), ("lowerarm",), ("elbow",)],
    "left_hand_bone": [("hand",), ("wrist",)],
    "right_hand_bone": [("hand",), ("wrist",)],
    "left_thigh_bone": [("thigh",), ("upleg",), ("upperleg",)],
    "right_thigh_bone": [("thigh",), ("upleg",), ("upperleg",)],
    "left_calf_bone": [("calf",), ("shin",), ("lowerleg",), ("knee",)],
    "right_calf_bone": [("calf",), ("shin",), ("lowerleg",), ("knee",)],
    "left_foot_bone": [("foot",), ("ankle",)],
    "right_foot_bone": [("foot",), ("ankle",)],
    "left_toe_bone": [("toe",), ("ball",)],
    "right_toe_bone": [("toe",), ("ball",)],
    "left_eye_bone": [("eye",)],
    "right_eye_bone": [("eye",)],
    "left_chest_bone": [("breast",), ("chest",), ("bust",)],
    "right_chest_bone": [("breast",), ("chest",), ("bust",)],
    "control_center_bone": [("root",), ("control",), ("center",)],
    "all_parents_bone": [("root",), ("master",), ("parent",)],
    "center_bone": [("center",), ("ctrl",)],
    "groove_bone": [("groove",), ("waist",)],
    "breast_parent_bone": [("chest",), ("spine",)],
}

# 强语义别名：命中它基本就确定是该字段，给精确档（0.40）。
#
# 区别于普通别名：普通别名是「包含即算」的泛化词（如 "arm"——小臂
# forearm 也含 arm），只能给包含档 0.25；强语义别名带限定词
# （upperarm / forearm），命中即确定。
#
# 不做这个区分时，DNF 的 "G UpperArm L"（规范化后 gupperarml，
# 与别名 upperarm 不全等）只能拿 0.25，输给拓扑分更高的缩放骨，
# 结果腕* 拿到 ForeArm（偏成小臂）、ひじ* 拿到 Elbow。
STRONG_ALIAS_TOKENS = {
    "head_bone": ("head",),
    "neck_bone": ("neck",),
    "upper_body_bone": ("spine", "torso", "upperbody"),
    "upper_body2_bone": ("chest",),   # upperchest 归 upper_body3（见 AMBIGUOUS_PRIMARY）
    "hip_bone": ("hips", "pelvis"),
    "lower_body_bone": ("lowerbody",),
    "left_shoulder_bone": ("shoulder",),
    "right_shoulder_bone": ("shoulder",),
    "left_upper_arm_bone": ("upperarm",),
    "right_upper_arm_bone": ("upperarm",),
    "left_lower_arm_bone": ("forearm", "lowerarm"),
    "right_lower_arm_bone": ("forearm", "lowerarm"),
    "left_hand_bone": ("hand", "wrist"),
    "right_hand_bone": ("hand", "wrist"),
    "left_thigh_bone": ("thigh", "upleg", "upperleg"),
    "right_thigh_bone": ("thigh", "upleg", "upperleg"),
    "left_calf_bone": ("calf", "shin", "lowerleg"),
    "right_calf_bone": ("calf", "shin", "lowerleg"),
    "left_foot_bone": ("foot", "ankle"),
    "right_foot_bone": ("foot", "ankle"),
    "left_toe_bone": ("toe",),
    "right_toe_bone": ("toe",),
    "left_eye_bone": ("eye",),
    "right_eye_bone": ("eye",),
    "left_chest_bone": ("breast", "bust"),
    "right_chest_bone": ("breast", "bust"),
    "groove_bone": ("groove",),
}

# 链式邻居：每个环节的「上一节」与「下一节」。
# 用于父子关系判定——关系反了（把子骨当父骨）直接否决候选。
# 链上所有环节（用于「候选骨自身属于别的环节」的判定）
_CHAIN_CATEGORIES = ("shoulder", "upper_arm", "lower_arm", "hand",
                     "finger", "thigh", "calf", "foot", "toe", "torso",
                     "neck", "head")

# 躯干环节的语义别名（脊柱/胸腔一系）。上半身~上半身5、首、頭 都算
# 躯干链上的环节，用宽松的集合才能覆盖各种 rig 的命名
# （mixamorig 的 Spine1/Spine2、Gley 的 Spine3、DNF 的 G Chest）。
_TORSO_WORDS = ("spine", "torso", "upperbody", "chest")

# 各字段的链式邻居：(上一节类别, 下一节类别)。
# 覆盖上肢（肩→上臂→小臂→手→指）、下肢（大腿→小腿→脚→趾）、
# 躯干（上半身→首→頭）。
FIELD_CHAIN_NEIGHBORS = {
    "shoulder_bone": (None, "upper_arm"),
    "upper_arm_bone": ("shoulder", "lower_arm"),
    "lower_arm_bone": ("upper_arm", "hand"),
    "hand_bone": ("lower_arm", "finger"),
    "thigh_bone": (None, "calf"),
    "calf_bone": ("thigh", "foot"),
    "foot_bone": ("calf", "toe"),
    "upper_body_bone": (None, "torso"),
    "lower_body_bone": (None, "thigh"),
    "neck_bone": ("torso", "head"),
    "head_bone": ("neck", None),
}

# 多个「非左右」字段共用的英文词：只给这里指定的主字段精确档，其余走 0.25。
# 目的：避免 hips 同时给腰/下半身、chest 同时给上半身2/左右胸/胸親 而争同一根骨。
AMBIGUOUS_PRIMARY = {
    "center": "center_bone",
    "chest": "upper_body2_bone",
    "hips": "lower_body_bone",     # 下半身是腿链父级，断了损失更大
    "pelvis": "lower_body_bone",
    "root": "all_parents_bone",
    "spine": "upper_body_bone",
    "upperchest": "upper_body3_bone",
}

_PRESET_STATS = None
_NAME_SCORE_CACHE = {}
# 纯函数结果缓存。候选生成阶段这几个函数被调用数十万次，而输入
# （骨名）的取值空间只有骨数那么多——同一根骨名会被 64 个字段各问
# 一遍，每次都重跑正则拆分/归一化。实测 Tifa_rig（1792 骨）：
# _tokens 87 万次、re.sub 296 万次，占 solve 总耗时约 20%。
_NORM_CACHE = {}
_TOKENS_CACHE = {}
_SUPPORT_BONE_CACHE = {}
_CATEGORY_MATCH_CACHE = {}
_RATIO_CACHE = {}
# 缓存的输入是骨名，跨模型会累加；超限整体清空即可，不清也不会算错。
_CACHE_LIMIT = 40000


def _trim_caches():
    """缓存规模过大时清空，避免长会话里跨模型无限增长。"""
    if len(_NORM_CACHE) <= _CACHE_LIMIT:
        return
    for cache in (_NORM_CACHE, _TOKENS_CACHE, _SUPPORT_BONE_CACHE,
                  _CATEGORY_MATCH_CACHE, _RATIO_CACHE,
                  _NAME_SCORE_CACHE):
        cache.clear()


# ---------------------------------------------------------------- 基础工具

def _vsub(a, b):
    return tuple(a[i] - b[i] for i in range(3))


def _vlen(v):
    return math.sqrt(sum(x * x for x in v))


def _vdot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _vunit(v):
    length = _vlen(v)
    if length <= 1e-9:
        return None
    return tuple(x / length for x in v)


def _category(field):
    if field == "all_parents_bone":
        return "root"
    if field in ("center_bone", "groove_bone", "control_center_bone",
                 "breast_parent_bone"):
        return "control"
    if field == "hip_bone":
        return "hip"
    if field.startswith("upper_body") or field == "lower_body_bone":
        return "torso"
    if field == "neck_bone":
        return "neck"
    if field == "head_bone":
        return "head"
    if "eye_bone" in field:
        return "eye"
    if "chest_bone" in field:
        return "chest"
    if field in FINGER_FIELDS:
        return "finger"
    for token in ("shoulder", "upper_arm", "lower_arm", "hand",
                  "thigh", "calf", "foot", "toe"):
        if token in field:
            return token
    return "other"


def _field_side(field):
    if field.startswith("left_"):
        return "L"
    if field.startswith("right_"):
        return "R"
    return None


def _normalize(name):
    """归一化骨骼名：全角数字转半角、去常见前缀、去分隔符、小写。"""
    cached = _NORM_CACHE.get(name)
    if cached is not None:
        return cached
    n = name.lower()
    n = n.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    n = re.sub(r"^(mixamorig|bip0?0?1|vrm|armature)[:._ -]*", "", n)
    n = re.sub(r"[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]+", "", n)
    _NORM_CACHE[name] = n
    return n


def _build_common_names():
    """内置常用名表：字段 -> 归一化后的规范名集合（日文 + 英文）。

    骨架绝大多数是英文命名（Spine/Chest/UpperLeg_L），所以英文常用名
    必须和日文规范名一样拿精确匹配 0.40，否则等于只照顾日文骨架。

    来源：
      - 日文规范名取 FIELD_LABELS（上半身3-5/左右胸/胸親 等预设表为空
        的字段由此受益），另加「胸親」标准写法。
      - 英文常用名取 ALIAS_TOKENS 的单 token 组，覆盖三种常见写法：
        裸词(thigh) / 侧别后缀(Thigh_L) / 侧别前缀(LeftThigh)。

    冲突处理：同一个英文词被多个「非左右」字段共用时（hips/chest/root
    等），若全部升到 0.40 会让它们争抢同一根骨（hip_bone 与 lower_body
    对 Hips 并列 → 下半身被挤空）。这类词只给 AMBIGUOUS_PRIMARY 指定的
    主字段精确档，其余字段仍走 0.25 包含匹配。左右成对字段不算冲突——
    左右靠坐标符号区分，不会争同一根骨。
    """
    table = {field: set() for field in FIELD_ORDER}
    for field, label in FIELD_LABELS.items():
        norm = _normalize(label)
        if norm:
            table.setdefault(field, set()).add(norm)
    norm = _normalize("胸親")
    if norm:
        table.setdefault("breast_parent_bone", set()).add(norm)

    uses = defaultdict(list)
    for field, groups in ALIAS_TOKENS.items():
        for group in groups:
            if len(group) == 1:
                uses[_normalize(group[0])].append(field)

    for token, fields in uses.items():
        if token in AMBIGUOUS_PRIMARY:
            table.setdefault(AMBIGUOUS_PRIMARY[token], set()).add(token)
            # 冲突词若同时被左右成对字段使用，裸词只给主字段（避免中轴
            # Chest 被左右胸抢），但带侧别的 Chest_L/Chest_R 仍归左右胸。
            for field in fields:
                names = table.setdefault(field, set())
                if field.startswith("left_"):
                    names.update((token + "l", "l" + token, "left" + token))
                elif field.startswith("right_"):
                    names.update((token + "r", "r" + token, "right" + token))
            continue
        pair_only = all(f.startswith(("left_", "right_")) for f in fields)
        if len(fields) == 1 or pair_only:
            for field in fields:
                names = table.setdefault(field, set())
                names.add(token)
                if field.startswith("left_"):
                    names.update((token + "l", "l" + token, "left" + token))
                elif field.startswith("right_"):
                    names.update((token + "r", "r" + token, "right" + token))
    return table


COMMON_NAMES = _build_common_names()


def _tokens(name):
    """拆词结果。返回 tuple——可缓存，调用方只读不改性。

    切分规则与列表版完全一致（驼峰 / 字母数字 / 分隔符），
    仅返回类型从 list 换成 tuple 以便进缓存。
    """
    cached = _TOKENS_CACHE.get(name)
    if cached is not None:
        return cached
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    s = re.sub(r"([A-Za-z])(\d)", r"\1 \2", s)
    s = re.sub(r"([_.:\- ])+", " ", s)
    result = tuple(t.lower() for t in s.split() if t)
    _TOKENS_CACHE[name] = result
    return result


def _band_score(band, value):
    if not band:
        return 0.8
    low, high = band
    if low <= value <= high:
        return 1.0
    distance = low - value if value < low else value - high
    return math.exp(-((distance / 0.12) ** 2))


def _median(values):
    """中位数（取中间值，偶数长度取两中值平均）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) * 0.5


# 镜像配对容差：相对身高。左右对称骨本来就会精确重合，取 5% 足以
# 容纳轻微姿态不对称，又不会把相邻骨（指节间距 ~1%）配错。
MIRROR_PAIR_RATIO = 0.05


# 五线结构：一条脊柱 + 两条手臂 + 两条腿。左右由侧轴 X 符号决定
# （正半轴 = 左），不再依赖命名；命名只在同一条线内部区分腕/上臂、
# 食指/中指这类具体字段。
FIVE_LINE_MIN_BRANCH = 0.02   # 分叉骨相对中轴的侧向偏移下限（占身高）
FIVE_LINE_MIN_SIZE = 2        # 一条肢体链至少几根骨
FIVE_LINE_MIN_LENGTH = 0.05   # 肢体链最短长度（占身高），过滤碎发/装饰


def _subtree_nodes(features, root):
    """子树内全部骨名（含根），按广度优先。"""
    nodes = [root]
    seen = {root}
    index = 0
    while index < len(nodes):
        current = nodes[index]
        index += 1
        for child in features[current].children:
            if child in features and child not in seen:
                seen.add(child)
                nodes.append(child)
    return nodes


def _subtree_size(features, root):
    return len(_subtree_nodes(features, root))


def _trace_limb_line(features, root):
    """从肢体根骨沿唯一子骨向下走，遇分叉（手/脚的多指）即停。"""
    line = [root]
    current = root
    while True:
        children = [child for child in features[current].children
                    if child in features and child not in line]
        if len(children) != 1:
            break
        current = children[0]
        line.append(current)
    return line


def _line_length(features, line):
    return sum(max(features[name].length, 0.0) for name in line)


def _joint_index(features, line):
    """肘/膝：取方向转折最大的关节；全直时取相邻长度比最大处。"""
    if len(line) < 3:
        return None
    best_turn = -1.0
    best_ratio = -1.0
    turn_index = 1
    ratio_index = 1
    for index in range(1, len(line) - 1):
        prev = features[line[index - 1]].head
        current = features[line[index]].head
        nxt = features[line[index + 1]].head
        first = tuple(current[axis] - prev[axis] for axis in range(3))
        second = tuple(nxt[axis] - current[axis] for axis in range(3))
        first_len = sum(value * value for value in first) ** 0.5
        second_len = sum(value * value for value in second) ** 0.5
        if first_len <= 1e-9 or second_len <= 1e-9:
            continue
        cos = sum(first[axis] * second[axis] for axis in range(3))
        cos /= first_len * second_len
        turn = 1.0 - max(-1.0, min(1.0, cos))
        if turn > best_turn:
            best_turn = turn
            turn_index = index
        ratio = max(first_len, second_len) / max(1e-9, min(first_len, second_len))
        if ratio > best_ratio:
            best_ratio = ratio
            ratio_index = index
    # 转折不明显（直臂/直腿）时退回长度比分界
    return turn_index if best_turn > 0.02 else ratio_index


def _mirror_pairs_in_subtrees(features, left_root, right_root,
                              side_axis, midline, tolerance):
    """左右肢体子树内按镜像最近邻一对一配对（覆盖手指/脚趾）。"""
    left_nodes = _subtree_nodes(features, left_root)
    right_nodes = _subtree_nodes(features, right_root)
    pairs = []
    used = set()
    tolerance_sq = tolerance * tolerance
    for left_name in left_nodes:
        point = features[left_name].head
        mirrored = tuple(2.0 * midline - point[side_axis]
                         if axis == side_axis else point[axis]
                         for axis in range(3))
        best_name = None
        best_distance = None
        for right_name in right_nodes:
            if right_name in used:
                continue
            other = features[right_name].head
            distance = sum((other[axis] - mirrored[axis]) ** 2
                           for axis in range(3))
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_name = right_name
        if best_name is not None and best_distance <= tolerance_sq:
            pairs.append((left_name, best_name))
            used.add(best_name)
    return pairs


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
    up_values = [feature.head[up_axis] for feature in features.values()]
    z_low, z_high = min(up_values), max(up_values)
    span = max(z_high - z_low, 1e-9)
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


def detect_side_axis(features, up_axis=None):
    """用五线结构（脊柱分出两臂/两腿）推断左右轴。

    配对优先来自结构解析：哪个轴能把骨架分成「脊柱 + 两臂 + 两腿」，
    且左右链一一配对最多，哪个就是侧轴——不依赖命名。解析不出四肢
    （骨数很少、纯单侧道具）时才回退到命名配对的实际坐标差。

    回退分支保留两条老约束：
    ① 侧轴不与高度轴争：配对证据足够时不排除任何轴——左右骨一定在
       侧轴上分开得最远，比「先判高度轴再排除它」更硬；
    ② 配对太少（低于骨骼数 2%）时不足为证，改用分布跨度更大的轴。

    up_axis 只在回退分支用于排除同轴；优先判 side 的调用方可不传。
    """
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

    # 从「子树最深」的根骨出发：多根骨架里，真正的身体根能一直延伸到
    # 末梢，占位空骨下面什么都没有。平手时取最低的（身体根通常贴地）。
    current = max(roots, key=lambda n: (subtree_info(n)[1],
                                        -features[n].head[up_axis]))
    chain = set()
    seen = set()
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


def _find_hip(features, up_axis, low, height, side_axis):
    """在整副骨架里找髋，返回 (髋名, [两条腿的根])；找不到返回 (None, [])。

    髋 = 分叉出两条**对称**长分支的骨，取高度最靠下的一个。

    为什么不沿脊柱链找：脊柱链常被马尾/后发带偏（实测 Gley 完整绑定
    429 骨：上半身 > 上半身2 > Bn_Sec_BHair104 > … > Bn_Socket_Hair），
    「链上第一个长分支」于是变成了左右肩，把手臂当腿，直立度算成 0.63。

    两条护栏：
      - 高度 25%~70%：根骨（0%）下面是整副骨架，任何分支都够长；
        头顶（>70%）分出的是头发/花瓣，都不是腿。
      - 两条分支末端在侧轴上分开 ≥15% 跨度：大腿下的「膝 + 膝扭转骨」
        同样够长，只有分居两侧这一点能把真腿对上。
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
        branches = _limb_branches(features, name, up_axis, low, height)
        if len(branches) < 2:
            continue
        first, second = branches[0], branches[1]
        if side_axis is not None and span_side > 0:
            separation = abs(first["far"].head[side_axis]
                             - second["far"].head[side_axis])
            if separation < span_side * 0.15:
                continue
        return name, [first["root"], second["root"]]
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
    cut = low + height * 0.05
    feet = [name for name, feature in features.items()
            if feature.head[up_axis] <= cut]
    if len(feet) < 2:
        return None, []
    left = min(feet, key=lambda name: features[name].head[side_axis])
    right = max(feet, key=lambda name: features[name].head[side_axis])
    if (features[left].head[side_axis]
            - features[right].head[side_axis]) < span_side * 0.15:
        return None, []
    ancestors = set()
    name = left
    while name is not None:
        ancestors.add(name)
        node = features.get(name)
        name = node.parent if node is not None else None
    name = right
    while name is not None and name not in ancestors:
        node = features.get(name)
        name = node.parent if node is not None else None
    if name is None:
        return None, []
    hip = name
    pct = (features[hip].head[up_axis] - low) / height
    if pct < POSTURE_HIP_MIN_PCT or pct > POSTURE_HIP_MAX_PCT:
        return None, []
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
    values = [feature.head[up_axis] for feature in features.values()]
    low, high = min(values), max(values)
    height = high - low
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
                    "limb": min(_geo_chain_len(features, a, memo),
                                _geo_chain_len(features, b, memo)),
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
FINGER_PARALLEL_DEG = 40.0   # 判定「彼此平行」的夹角容差

# MMD 的手指类别：拇指 + 食指/中指/无名指/小指，共 5 类。
# 这是**映射目标**，不是对骨架的假定：
#   - 骨架手指数 ≤ 5：全部映射，从拇指侧起依次对应
#     index → middle → ring → pinky，不足的自然留空；
#   - 骨架手指数 > 5：取离拇指最近的 5 类，多余的舍去（异常骨架）。
FINGER_ORDER = ("index", "middle", "ring", "pinky")
MMD_FINGER_COUNT = len(FINGER_ORDER) + 1   # 含拇指，共 5 类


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


def _find_palm_bones(features, span):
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
    # 前方轴：除高度轴与左右轴之外的第三个轴
    front_axis = next((i for i in range(3)
                       if i not in (up_axis, side_axis)), None)

    # 按手掌骨分组收集手指链
    palms = _find_palm_bones(features, span)
    if not palms:
        return {}, {}, {}
    max_len = FINGER_LEN_RATIO * span
    by_palm = {}
    for palm_name in palms:
        palm = features.get(palm_name)
        if palm is None:
            continue
        chains = _collect_finger_chains(features, palm, max_len)
        if chains:
            by_palm[palm_name] = chains

    result = {}
    sides = {}
    domains = {}
    # 按键名排序遍历：_find_palm_bones 返回的是 set，而 Blender 内嵌
    # Python 的字符串哈希每进程随机（PYTHONHASHSEED 不生效），直接遍历
    # 会让同侧多根候选手掌骨的覆盖顺序随机，进而使结果不可复现
    # （实测 DNF 同一模型在不同进程给出 54/58 两种解）。
    for palm_name in sorted(by_palm):
        chains = by_palm[palm_name]
        # 不限指头数量：由 _infer_one_hand 按几何自动判定能填几根，
        # 这里只挡掉明显过少（连三根都不到，不可能是手）。
        if len(chains) < 3:
            continue
        assigned = _infer_one_hand(features, chains, side_axis, front_axis)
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
        for bone_name in assigned:
            result[bone_name] = assigned[bone_name]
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


def _infer_one_hand(features, chains, side_axis, front_axis=None):
    """对单只手的 5 根手指链做身份推断。"""
    # 1) 计算每根链的方向
    infos = []
    for chain in chains:
        direction = _chain_head_dir(features, chain)
        root = features.get(chain[0])
        if direction is None or root is None:
            continue
        infos.append({"chain": chain, "dir": direction, "head": root.head})
    if len(infos) < 3:
        return {}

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

    # 3) 拇指 = 唯一偏离主方向的链。
    #    偏离者可能不止一根（如握拳时多指内收），此时取偏离程度最大者；
    #    若一根都不偏离（手指完全并拢），退用「偏离前方轴最大」来定——
    #    其余手指沿掌心法线伸展，拇指则明显偏向侧方
    #    （用户观察：-Y 方向的那根是大拇指）。
    def deviation(info):
        """与主方向的夹角（度）。"""
        cosine = max(-1.0, min(1.0, _vdot(info["dir"], best_dir)))
        return math.degrees(math.acos(cosine))

    thumbs = [info for info in infos
              if deviation(info) > THUMB_ANGLE_DEG]
    if not thumbs:
        if front_axis is None:
            return {}
        def front_offset(info):
            return abs(info["dir"][front_axis])
        ranked = sorted(infos, key=front_offset, reverse=True)
        if front_offset(ranked[0]) - front_offset(ranked[-1]) < 0.15:
            return {}   # 各指偏离程度接近，无法判定
        thumbs = [ranked[0]]
    # 偏离者多于一根时取偏离最大的（最可能是拇指）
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

    roles = {}
    for index, info in enumerate(ordered):
        finger = FINGER_ORDER[index]
        # 四指字段从 1 起编号（index_1 是掌骨节），故链条索引 0 → 节号 1
        for chain_index, bone_name in enumerate(info["chain"]):
            roles[bone_name] = (finger, chain_index + 1)
    # 拇指字段从 0 起编号（thumb_0 是掌骨节），链条索引 0 → 节号 0
    for chain_index, bone_name in enumerate(thumb["chain"]):
        roles[bone_name] = ("thumb", chain_index)
    return roles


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


# ---------------------------------------------------------------- 预设名称库

def load_preset_stats(preset_dir=None):
    """统计 presets 目录中每个字段出现过的骨骼名。"""
    global _PRESET_STATS
    if _PRESET_STATS is not None and preset_dir is None:
        return _PRESET_STATS
    directory = preset_dir if preset_dir is not None else PRESET_DIR
    stats = {f: {} for f in FIELD_ORDER}
    try:
        filenames = sorted(os.listdir(directory))
    except OSError:
        filenames = []
    for filename in filenames:
        if not filename.endswith(".json"):
            continue
        try:
            with open(os.path.join(directory, filename), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for field, value in data.items():
            if field not in stats or not isinstance(value, str):
                continue
            norm = _normalize(value)
            if norm:
                stats[field][norm] = stats[field].get(norm, 0) + 1
    if preset_dir is None:
        _PRESET_STATS = stats
    return stats


def invalidate_preset_cache():
    """预设导入/变更后调用，避免沿用旧的名称统计。"""
    global _PRESET_STATS
    _PRESET_STATS = None
    _NAME_SCORE_CACHE.clear()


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


def weight_gate_violated(field, feature, ctx):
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
        if spine_chain and feature.name not in spine_chain:
            return None
        span = ctx.get("span") or 0.0
        axis = ctx.get("midline")
        if span > 0 and axis is not None:
            offset = abs(feature.head[ctx["side_axis"]] - axis)
            if offset > span * MIDLINE_TOLERANCE:
                return None
        # 高度带硬约束：脊柱上但位置不对的骨（如头顶末端骨填进
        # 「下半身」）也要排除——高度带本来就是这些字段的解剖依据。
        band = Z_BANDS.get(field)
        if band:
            low, high = band
            if not (low <= feature.z_pct <= high):
                return None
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
    if weight_gate_violated(field, feature, ctx):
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

    # 躯干域单独算：不能被手指推断的失败牵连（域失效时约束形同虚设）
    try:
        palm_names = list(_find_palm_bones(features, span))
        _limb, torso = _compute_limb_domains(features, palm_names)
        ctx["torso_domain"] = torso
        ctx["arm_domains"] = _compute_arm_domains(
            features, palm_names, span, side_axis)
    except Exception:
        ctx["torso_domain"] = set()
        ctx["arm_domains"] = {}

    # 几何身体划分（不看骨名）：产出臂域 / 腿域 / 躯干域，只用于跨域否决。
    # 低置信时不挂进 ctx——克拉拉那种「上半身挂十几根辅助骨、头发被挑成
    # 胳膊」的骨架就停在这一档，宁可不用也不误杀。
    try:
        plan = parse_body_plan(features)
    except Exception:
        plan = None
    ctx["body_plan"] = plan if (plan and plan["confident"]) else None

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

    # 肩骨吞掉上臂的骨架（XPS shoulder2→elbow→wrist）在这里把上臂还回去，
    # 否则上臂字段留空，重建阶段会因缺左腕/右腕直接拒绝。
    try:
        _repair_upper_arm_chain(assignments, features, ctx)
    except Exception:
        pass

    # 低置信度的赋值照常保留（用户要求「填上 + 标红警告」），只是标记出来
    # 供面板高亮。原先这里是直接丢弃，字段留空交给用户手填。
    filled = {}
    for field, candidate in assignments.items():
        score = candidate["score"]
        derived_ok = candidate.get("derived") and score >= DERIVED_THRESHOLD
        if score < CONFIDENCE_THRESHOLD and not derived_ok:
            candidate["low_confidence"] = True
            low_conf.append((field, score, "置信度低于阈值"))
        filled[field] = candidate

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
    return filled, low_conf, result_stats
