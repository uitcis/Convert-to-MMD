"""畸形骨架 fuzz：对人形骨架做各种破坏，确认 solve 不抛异常、不产生非法状态。

不用 Blender：直接构造 SimpleNamespace 骨架，与 generality_probe 同法。
运行：python dev/fuzz_solver.py
"""
import copy
import math
import os
import random
import sys
import traceback
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import mapping_core as core  # noqa: E402
import generality_probe as gp  # noqa: E402


def make_features(defs):
    return gp.build(defs)


def solve(features, span=2.0):
    return core.solve(
        tuple(core.FIELD_ORDER), features, span, span * 1.5, 0.0, 2, 0,
        stats={f: {} for f in core.FIELD_ORDER})


def check_invariants(assignments, features, label):
    """检查求解结果的基本不变量，返回问题列表。"""
    problems = []
    if not isinstance(assignments, dict):
        return ["assignments 不是 dict: %r" % type(assignments)]
    used = {}
    for field, entry in assignments.items():
        if not isinstance(entry, dict):
            problems.append("%s[%s] 不是 dict" % (label, field))
            continue
        bone = entry.get("bone")
        score = entry.get("score")
        if bone is not None and bone not in features:
            problems.append("%s[%s] 引用了不存在的骨 %r" % (label, field, bone))
        if score is None or (isinstance(score, float) and math.isnan(score)):
            problems.append("%s[%s] score 非法 %r" % (label, field, score))
        if bone in used:
            problems.append("%s 字段 %s/%s 重复占骨 %s" % (label, used[bone], field, bone))
        used[bone] = field
    return problems


MUTATORS = {
    "empty": lambda f: {},
    "single": lambda f: {k: v for k, v in list(f.items())[:1]},
    "drop_random": lambda f: _drop_n(f, 5),
    "drop_half": lambda f: _drop_n(f, len(f) // 2),
    "zero_length": lambda f: _zero_len(f),
    "nan_head": lambda f: _nan_head(f),
    "parent_self": lambda f: _parent_self(f),
    "orphan_all": lambda f: _orphan_all(f),
    "huge_coord": lambda f: _huge_coord(f),
    "empty_names": lambda f: _rename(f, ""),
    "dup_names": lambda f: _rename(f, "SAME"),
    "zero_span": "ZERO_SPAN",
}


def _drop_n(features, n):
    out = dict(features)
    for k in list(out)[:n]:
        del out[k]
    # 清掉指向已删骨的 parent / children
    for f in out.values():
        if f.parent not in out:
            f.parent = None
        f.children = [c for c in f.children if c in out]
        f.child_count = len(f.children)
    return out


def _zero_len(features):
    out = copy.deepcopy(features)
    for f in out.values():
        f.tail = f.head
        f.length = 0.0
    return out


def _nan_head(features):
    out = copy.deepcopy(features)
    k = list(out)[len(out) // 2]
    out[k].head = (float("nan"), 0.0, 0.0)
    return out


def _parent_self(features):
    out = copy.deepcopy(features)
    k = list(out)[0]
    out[k].parent = k
    return out


def _orphan_all(features):
    out = copy.deepcopy(features)
    for f in out.values():
        f.parent = None
        f.children = []
        f.child_count = 0
    return out


def _huge_coord(features):
    out = copy.deepcopy(features)
    k = list(out)[len(out) // 2]
    out[k].head = (1e9, 1e9, 1e9)
    return out


def _rename(features, name):
    out = {}
    for i, (k, f) in enumerate(features.items()):
        f = copy.deepcopy(f)
        new = name if name != "SAME" else "SAME%d" % (i % 3)
        f.name = new
        out[new] = f
    # 修正 parent/children 引用
    for f in out.values():
        if f.parent in features:
            idx = list(features).index(f.parent)
            f.parent = "SAME%d" % (idx % 3) if name == "SAME" else name
        f.children = []
        f.child_count = 0
    return out


def main():
    def arm_u(s): return "ArmUpper" + s
    def arm_l(s): return "ArmLower" + s
    def arm_h(s): return "Hand" + s
    def leg_t(s): return "LegThigh" + s
    def leg_c(s): return "LegCalf" + s
    def leg_f(s): return "LegFoot" + s
    def leg_toe(s): return "Toe" + s
    defs = gp.humanoid(
        spine=["SpineA", "SpineB"],
        arm=(arm_u, arm_l, arm_h),
        leg=(leg_t, leg_c, leg_f, leg_toe),
        head=("Neck", "Head"),
        clav=lambda s: "Clav" + s,
        hips="Pelvis", root="Root", fingers=5)
    base = make_features(defs)
    print("基准骨架骨数：", len(base))

    failures = []
    for label, mut in MUTATORS.items():
        try:
            features = make_features(defs) if mut != "empty" else {}
            features = mut(features) if callable(mut) else features
            span = 0.0 if mut == "ZERO_SPAN" else 2.0
            assignments, low, stats = solve(features, span=span)
            probs = check_invariants(assignments, features, label)
            if probs:
                failures.append((label, "不变量破坏: " + "; ".join(probs)))
                print("FAIL %-14s %s" % (label, probs[0]))
            else:
                print("ok   %-14s 填入 %d" % (label, len(assignments)))
        except Exception as exc:
            failures.append((label, "%s: %s" % (type(exc).__name__, exc)))
            print("FAIL %-14s 抛异常 %s: %s" % (label, type(exc).__name__, exc))
            traceback.print_exc()

    # 随机 fuzz：随机删骨 + 随机扰动坐标
    rng = random.Random(20261205)
    for i in range(12):
        try:
            features = copy.deepcopy(base)
            for f in features.values():
                f.head = tuple(
                    f.head[j] + rng.uniform(-0.3, 0.3) for j in range(3))
                f.tail = tuple(
                    f.tail[j] + rng.uniform(-0.3, 0.3) for j in range(3))
            for k in list(features)[:rng.randint(0, 4)]:
                del features[k]
            for f in features.values():
                if f.parent not in features:
                    f.parent = None
                f.children = [c for c in f.children if c in features]
                f.child_count = len(f.children)
            assignments, low, stats = solve(features)
            probs = check_invariants(assignments, features, "rand%02d" % i)
            if probs:
                failures.append(("rand%02d" % i, "; ".join(probs)))
        except Exception as exc:
            failures.append(("rand%02d" % i, "%s: %s" % (type(exc).__name__, exc)))

    print("\nFUZZ 结果：%d 项失败" % len(failures))
    for label, msg in failures:
        print("  %-14s %s" % (label, msg))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
