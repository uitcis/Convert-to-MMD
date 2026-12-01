"""多骨架合并的纯命名/判重规则（不依赖 bpy，可独立单测）。

armature_merge.py 负责 Blender 侧的备份、建骨与改绑；这里只回答
「哪些骨架算同一角色」「重名骨改叫什么」。
"""

import re

_TOKEN_SPLIT = re.compile(r"[^0-9A-Za-z\u3040-\u30ff\u4e00-\u9fff]+")
_LEFT_TOKENS = {"l", "left", "左"}
_RIGHT_TOKENS = {"r", "right", "右"}

# 合并后写在主骨架上的属性：次骨架骨骼名（换行分隔）。
# 特征提取据此只拿主骨架骨骼标定身高/上轴，避免空间错开的次骨架
# 把高度带拉长（blue04 的第一人称骨架整体低 1.64m）。
SECONDARY_BONES_KEY = "mmd_merge_secondary_bones"


def tokenize(name):
    """把对象名切成词，忽略扩展名符号：PC_FP_Female.ao -> PC/FP/Female/ao。"""
    return [token for token in _TOKEN_SPLIT.split(name or "") if token]


def variant_pair(name_a, name_b):
    """两个名称是否「只差一个词」。

    Returns:
        tuple[int, str, str] | None: (差异词下标, A 的词, B 的词)
    """
    tokens_a = tokenize(name_a)
    tokens_b = tokenize(name_b)
    if len(tokens_a) != len(tokens_b) or len(tokens_a) < 2:
        return None
    diff = None
    for index, (left, right) in enumerate(zip(tokens_a, tokens_b)):
        if left.lower() == right.lower():
            continue
        if diff is not None:
            return None
        diff = (index, left, right)
    return diff


def plan_bone_names(old_names, existing_names):
    """规划次骨架骨骼的最终名称：**同名就是同一根骨，不加任何前缀**。

    MMD 骨架里「Bip001-L-UpperArm」这种名字本身就是语义 id：两套骨架都有
    它，说明它们说的是同一根上臂，并到一起即可，再加 `FP_` 前缀反而会
    造出两根互不相干的上臂骨，让识别在两根里二选一。

    Args:
        old_names: 次骨架的骨名列表。
        existing_names: 主骨架（及此前已并入的次骨架）的骨名集合，会就地扩充。

    Returns:
        tuple[dict, set]: (旧名 -> 最终名, 并入名单)。
            映射恒为同名；并入名单是「名字已存在、因此不再新建」的那些骨。
    """
    mapping = {}
    merged = set()
    for name in old_names:
        mapping[name] = name
        if name in existing_names:
            merged.add(name)
        else:
            existing_names.add(name)
    return mapping, merged


def has_both_sides(names):
    """是否同时含有左右两侧骨骼（排除左右半身拆件的误合并）。"""
    left = right = 0
    for name in names:
        tokens = {token.lower() for token in tokenize(name)}
        if tokens & _LEFT_TOKENS or "左" in name:
            left += 1
        if tokens & _RIGHT_TOKENS or "右" in name:
            right += 1
    return left >= 3 and right >= 3
