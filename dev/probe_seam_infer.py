# -*- coding: utf-8 -*-
"""核对插件里的接缝法推断与参考实现的结论是否逐骨一致。

参考实现见 dev/simulate_hand_rules2.py（同一套规则，独立跑过 12 只手）。
本探针在 Blender 里加载模型，走插件的 build_features → infer_finger_roles，
再用参考规则复算一遍 roles，逐骨比对。

用法：
    blender -b <model> --factory-startup --python dev\\probe_seam_infer.py -- <model.blend> [骨架名]
"""
import importlib.util
import os
import sys

import bpy

ROOT = r"D:\Users\ASUS\Documents\Code\addons\Convert-to-MMD"
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)

from convert_to_mmd.tools import mapping_detect as md            # noqa: E402
from convert_to_mmd.tools.auto_bone_mapping import (             # noqa: E402
    build_features, detect_side_axis)

THUMB_GAP_RATIO = 1.8


def _order_by_head(features, chains):
    """参考排序：只按骨 head 排（移植前的口径），用于验证换网格落点没改结论。"""
    roots = [features[c[0]].head for c in chains]
    tips = [features[c[-1]].head for c in chains]
    dirs = []
    for r, t in zip(roots, tips):
        u = md._vunit(md._vsub(t, r))
        if u is None:
            return None
        dirs.append(u)
    acc = [0.0, 0.0, 0.0]
    for d in dirs:
        acc = [acc[i] + d[i] for i in range(3)]
    main = md._vunit(tuple(acc))
    if main is None:
        return None
    dev = [1.0 - md._vdot(d, main) for d in dirs]
    order = sorted(range(len(chains)), key=lambda i: -dev[i])
    if len(order) < 3:
        return None
    thumb = order[0]
    sec = dev[order[1]]
    if dev[thumb] < 0.05 or (sec > 1e-6 and dev[thumb] < THUMB_GAP_RATIO * sec):
        return None
    rest = [i for i in range(len(chains)) if i != thumb]
    flat = {}
    for i in rest:
        proj = md._vdot(roots[i], main)
        flat[i] = tuple(roots[i][k] - proj * main[k] for k in (0, 1, 2))
    best = None
    for a in range(len(rest)):
        for b in range(a + 1, len(rest)):
            gap = md._vlen(md._vsub(flat[rest[a]], flat[rest[b]]))
            if best is None or gap > best[0]:
                best = (gap, rest[a], rest[b])
    if best is None or best[0] < 1e-9:
        return thumb, None
    axis = md._vunit(md._vsub(flat[best[2]], flat[best[1]]))
    if axis is None:
        return thumb, None
    center = tuple(sum(flat[i][k] for i in rest) / len(rest) for k in (0, 1, 2))
    lat = {i: md._vdot(md._vsub(flat[i], center), axis) for i in rest}
    seq = sorted(rest, key=lambda i: lat[i])
    t_proj = md._vdot(roots[thumb], main)
    tq = tuple(roots[thumb][k] - t_proj * main[k] for k in (0, 1, 2))
    t_lat = md._vdot(md._vsub(tq, center), axis)
    if abs(t_lat - lat[seq[-1]]) < abs(t_lat - lat[seq[0]]):
        seq.reverse()
    return thumb, seq


def reference_roles(features, vcount, adj, span, side_axis, sign):
    """参考结论：接缝认手掌（同插件），指序只用骨 head（旧口径）。"""
    max_len = md.FINGER_LEN_RATIO * span
    raw = [c for c in md._enumerate_chains(features, max_len)
           if features[c[0]].head[side_axis] * sign > 0]
    alive = md._drop_suffix([c for c in raw
                             if sum(1 for b in c if vcount.get(b, 0) > 0) >= 2])
    if not alive:
        return {}, None
    palm, hit, owned = md._palm_by_seam(
        features, span, side_axis, sign, alive, vcount, adj)
    if palm is None:
        return {}, None
    infos = [{"chain": list(c),
              "seg_weights": md._chain_seg_weights(features, c)}
             for c in owned]
    ordered = _order_by_head(features, owned)
    if ordered is None:
        return {}, palm
    thumb, seq = ordered
    if seq is None:
        start, end = md._weighted_tail_span(infos[thumb], 3)
        chain = infos[thumb]["chain"]
        return {chain[i]: ("thumb", i - start)
                for i in range(start, end + 1)}, palm
    return md._roles_from_sequence(
        infos[thumb], [infos[i] for i in seq[:len(md.FINGER_ORDER)]]), palm


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    model = args[0]
    want = args[1] if len(args) > 1 else None
    bpy.ops.wm.open_mainfile(filepath=model)
    armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    targets = [a for a in armatures if a.name == want] if want else armatures
    for armature in targets:
        if len(armature.data.bones) < 30:
            continue
        print("\n===== %s | %s 骨数=%d"
              % (os.path.basename(model), armature.name,
                 len(armature.data.bones)))
        features, span, _d, _z, up_axis = build_features(armature)
        side_axis = detect_side_axis(features, up_axis)
        vcount, adj = md._seam_tables(features)
        roles, sides, domains = md.infer_finger_roles(
            features, span, side_axis, up_axis)
        print("  接缝路径生效：%s  顶点骨 %d 根"
              % (md._seam_tables(features) is not None, len(vcount)))
        for side, sign in (("left", 1.0), ("right", -1.0)):
            ref, palm = reference_roles(features, vcount, adj, span,
                                        side_axis, sign)
            got = {b: r for b, r in roles.items() if sides.get(b) == side}
            same = ref == got
            print("  --- %s  手掌=%s  一致=%s  参考 %d 骨 / 插件 %d 骨"
                  % (side, palm, same, len(ref), len(got)))
            if not same:
                for bone in sorted(set(ref) | set(got)):
                    if ref.get(bone) != got.get(bone):
                        print("      DIFF %-24s 参考=%s 插件=%s"
                              % (bone, ref.get(bone), got.get(bone)))
            for bone in sorted(got):
                print("      %-24s %s" % (bone, got[bone]))
    print("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
