"""映射基础设施：常量、缓存、向量工具、名称规范化与字段元数据。

从 mapping_core.py 拆出（2026-11-29）。不依赖 bpy / 其他映射子模块。
"""
import json
import math
import os
import re
from collections import defaultdict
from difflib import SequenceMatcher

try:  # 作为插件包的一部分导入
    from ..bone_map_and_group import mmd_bone_map
except (ImportError, ValueError):  # 独立导入（sys.path 含项目根）
    try:
        from bone_map_and_group import mmd_bone_map
    except ImportError:
        mmd_bone_map = {}

FIELD_ORDER = list(mmd_bone_map.keys()) + ["breast_parent_bone"]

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

# 回溯的墙钟时间预算（秒）。节点上限挡不住「每个节点都很贵」的畸形骨架：
# 大量同分候选 + 大量镜像约束时，20 万节点能跑满几十秒，UI 全程冻结且没有
# 进度。超预算时返回当前最优，并在 ctx["search_timeout"] 记一笔。
MAX_SEARCH_SECONDS = 8.0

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
    # 「上半身2 必须在 上半身 之上」这条不变量本身是对的（height_order_ok
    # 用它否决候选，dev 单测覆盖）。出问题的是「校正步骤」拿 span×1%
    # 的容差去改已经推导好的骨——Gley 的 Spine→Spine1 只差 2.3mm 就被
    # 判成违规、把上半身2 改指到 Spine2。所以修的是
    # _refine_center_by_height（跳过 derived 字段 + 查重），不是删这条约束。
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


# 字段优先级梯队（用户定义，2026-12-01）。
#
# 含义是「分配顺序 + 冲突裁决」，不是打分权重：每个字段自己的候选打分
# 口径完全不变，只是高梯队先挑骨，低梯队不得抢走高梯队的最优骨。
# 具体实现见 mapping_solve._solve_backtrack 的两处：
#   ① sort_key 把 field_tier 放在最前 → 高梯队字段先进入搜索/贪心；
#   ② 目标函数按 (梯队1, 梯队2, 梯队3, 梯队4) 字典序比较 → 高梯队
#      多 0.01 分胜过低梯队多 10 分，所以「牺牲高梯队换低梯队总收益」
#      的分配一定更差，不会被搜索选中。
_FINGER_FIELD_PREFIXES = tuple(
    f"{side}_{finger}" for side in ("left", "right")
    for finger in ("thumb", "index", "middle", "ring", "pinky")
)


def field_tier(field):
    """字段梯队：1 核心肢体 / 2 肩手手首手指 / 3 足先EX与下半身 / 4 其余。"""
    name = field
    if name in _TIER_ONE:
        return 1
    if name in _TIER_TWO or name.startswith(_FINGER_FIELD_PREFIXES):
        return 2
    if name in _TIER_THREE:
        return 3
    return 4


# 第一梯队：上半身、首、頭、腕/ひじ、足/ひざ/足首
_TIER_ONE = frozenset(
    ["upper_body_bone", "neck_bone", "head_bone"]
    + [f"{side}_{bone}_bone" for side in ("left", "right")
       for bone in ("upper_arm", "lower_arm", "thigh", "calf", "foot")]
)

# 第二梯队：肩、手首（手指按前缀识别，见 field_tier）
_TIER_TWO = frozenset(
    [f"{side}_{bone}_bone" for side in ("left", "right")
     for bone in ("shoulder", "hand")]
)

# 第三梯队：足先EX、下半身
_TIER_THREE = frozenset(
    ["lower_body_bone"]
    + [f"{side}_toe_bone" for side in ("left", "right")]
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
    # 首的上界必须覆盖到头骨底面：脖颈骨（neck_01 这类）的蒙皮权重常落在
    # 头颈交界 0.92~0.98，上界卡 0.92 会让权重区间与带子零重叠而被否决
    # （镜实测：首整列空）。「首」不会越过「頭」——链约束要求它是頭的直接
    # 父级，越界候选进不来。
    "neck_bone": (0.66, 1.00),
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
    # 2026-12-01 上半身 = 脊柱链最下面一节（腰/盆上），不是胸。
    # chest 从上层别名里拿掉（它属于 上半身2）；waist 只给包含档，
    # 不能进强别名——否则 Waist → Spine 这类骨架会把腰当上半身、
    # 把真正的 Spine 挤掉（dev 单测 test_upper_body_chain_derived_from_neck_chain
    # 覆盖了这个形态）。DNF 没有 spine 字样的骨，靠 waist 的包含档
    # 加权重门槛（子树有权重）仍能选到 G Waist。
    "upper_body_bone": [("spine",), ("torso",), ("abdomen",), ("upperbody",),
                        ("waist",)],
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
    # hip 同时是大腿骨的常见写法（Riot/League 系 L_Hip/R_Hip 即腿根，
    # 预设表里本来就有 LeftHip / Bip01 L Hip 的正牌大腿写法）。
    # 放进 AMBIGUOUS_PRIMARY 归 hip_bone 后，裸词 Hip 仍给腰 0.40，
    # 腿字段只拿带侧别形式（L_Hip / Hip_L / LeftHip）的精确档。
    "left_thigh_bone": [("thigh",), ("upleg",), ("upperleg",), ("hip",)],
    "right_thigh_bone": [("thigh",), ("upleg",), ("upperleg",), ("hip",)],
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
    # 2026-12-01 移除 chest：上半身是脊柱链最下面一节（腰），chest 属于
    # 上半身2。上半身为空时不能拿胸顶替，要靠 waist 的包含档 + 权重门槛
    # 选到躯干根（waist 不进强别名，避免抢掉 Waist → Spine 骨架里的 Spine）。
    "upper_body_bone": ("spine", "torso", "upperbody"),
    "upper_body2_bone": ("chest",),   # upperchest 归 upper_body3（见 AMBIGUOUS_PRIMARY）
    "hip_bone": ("hips", "pelvis"),
    # 2026-12-01 加 pelvis/hips：下半身就是骨盆，正牌骨（G Pelvis）必须
    # 拿得到精确档，否则会被骨盆的缩放子骨 GD Pelvis Scl 抢走。
    "lower_body_bone": ("lowerbody", "pelvis", "hips"),
    # clavicle 是锁骨的标准解剖名，与 shoulder 是同一个字段的两种写法。
    # 原先只认 shoulder：DNF 的 G Clavicle L（零权重）拿不到强别名，
    # 零权重豁免随之失效，被同父的 GD Clavicle Scl L（有权重）顶替，
    # 进而使肩→上臂的父子链断裂。ALIAS_TOKENS 里早就有 clavicle，
    # 这里补上强别名档，与 lower_body/hip 补 pelvis 是同一类修正。
    "left_shoulder_bone": ("shoulder", "clavicle"),
    "right_shoulder_bone": ("shoulder", "clavicle"),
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


# 下肢字段（腿 + 脚 + 脚趾）。它们的骨在解剖上挂在骨盆/下半身一侧，
# 绝不可能出现在头颈链或上肢链之下。用于 chain_ok 的腿脚否决。
LEG_FIELDS = frozenset(
    f"{side}_{stem}_bone"
    for side in ("left", "right")
    for stem in ("thigh", "calf", "foot", "toe")
)

# 腿脚骨的禁区锚点：这些字段的骨（及其全部后代）里不可能有腿或脚。
# 头颈（首/頭）与上肢（肩/上臂/小臂/手）之下只可能有头、头发、手臂、
# 袖子、挂件。手指字段不必单列——手指必然挂在手之下，已被手覆盖。
UPPER_ANCHOR_FIELDS = (
    "neck_bone", "head_bone",
    "left_shoulder_bone", "right_shoulder_bone",
    "left_upper_arm_bone", "right_upper_arm_bone",
    "left_lower_arm_bone", "right_lower_arm_bone",
    "left_hand_bone", "right_hand_bone",
)


# 多个「非左右」字段共用的英文词：只给这里指定的主字段精确档，其余走 0.25。
# 目的：避免 hips 同时给腰/下半身、chest 同时给上半身2/左右胸/胸親 而争同一根骨。
#
# chest 必须留在这里：_build_common_names() 依赖它给带侧别的胸骨
# （Chest_L / Chest_R / LeftChest）生成精确档；删掉会让左右胸从 0.40
# 掉到 0.25（dev 单测 test_english_common_names_exact_for_en_skeletons）。
# 上半身不再收 chest 是靠 ALIAS/STRONG 里删词实现的，与本表无关。
AMBIGUOUS_PRIMARY = {
    "center": "center_bone",
    "chest": "upper_body2_bone",
    "hips": "lower_body_bone",     # 下半身是腿链父级，断了损失更大
    "pelvis": "lower_body_bone",
    # hip 裸词归腰（hip_bone 原有精确档不变），大腿字段靠带侧别形式
    # （L_Hip/Hip_L/LeftHip）拿精确档——见 ALIAS_TOKENS 里 thigh 的说明。
    "hip": "hip_bone",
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

# 2026-12-01 结构相关缓存（子树权重 / 同父辅助骨 / 正牌骨让位）。
# 与上面几个纯名称缓存不同，这几项的结果取决于「权重与父子结构」，
# 同名骨在不同模型里可能结论不同，所以必须在换模型时清空——
# 由 invalidate_preset_cache() 统一处理。
_SUBTREE_WEIGHT_CACHE = {}

_SUPPORT_SIBLING_CACHE = {}

_MAIN_BONE_PRECEDENCE_CACHE = {}

# 缓存的输入是骨名，跨模型会累加；超限整体清空即可，不清也不会算错。
_CACHE_LIMIT = 40000



def _trim_caches():
    """缓存规模过大时清空，避免长会话里跨模型无限增长。"""
    if len(_NORM_CACHE) <= _CACHE_LIMIT:
        return
    for cache in (_NORM_CACHE, _TOKENS_CACHE, _SUPPORT_BONE_CACHE,
                  _CATEGORY_MATCH_CACHE, _RATIO_CACHE,
                  _NAME_SCORE_CACHE, _SUBTREE_WEIGHT_CACHE,
                  _SUPPORT_SIBLING_CACHE, _MAIN_BONE_PRECEDENCE_CACHE):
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
    # 结构相关缓存依赖权重与父子关系，换模型必须清空，否则同名骨会沿用
    # 上一个模型的结论（实测：同一会话连续映射两个模型时会串味）。
    _SUBTREE_WEIGHT_CACHE.clear()
    _SUPPORT_SIBLING_CACHE.clear()
    _MAIN_BONE_PRECEDENCE_CACHE.clear()

