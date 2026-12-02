# -*- coding: utf-8 -*-
"""只读模拟 v2：用「蒙皮接缝」判手掌，用「横向缺口」判拇指。

与 v1 的差别：不再用包围盒 / 越过指根 / 祖先约束 / 链数上下限，
改成「同一顶点同时受两根骨影响」的接缝邻接。不改插件代码。

用法：
    blender -b <model> --factory-startup --python 本脚本 -- <model.blend> [骨架名]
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
    build_features, detect_side_axis, _bound_meshes)

SEAM_W = 0.01          # 顶点上两骨权重都超过这个值才算「同时受影响」
THUMB_GAP_RATIO = 1.8  # 最大缺口要比次大缺口大这么多倍才认拇指


def skin(armature, features):
    """返回 (顶点数, 接缝计数) —— 同时受两骨影响的顶点数。"""
    try:
        inv = armature.matrix_world.inverted()
    except (ValueError, RuntimeError):
        inv = None
    meshes = _bound_meshes(armature)
    if not meshes:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"
                  and any(g.name in features for g in o.vertex_groups)]
    vcount = {}
    adj = {}
    for mesh in meshes:
        g2b = {g.index: g.name for g in mesh.vertex_groups
               if g.name in features}
        if not g2b:
            continue
        for v in mesh.data.vertices:
            names = [g2b[g.group] for g in v.groups
                     if g.group in g2b and g.weight > SEAM_W]
            for n in names:
                vcount[n] = vcount.get(n, 0) + 1
            for i in range(len(names)):
                for j in range(i + 1, len(names)):
                    key = tuple(sorted((names[i], names[j])))
                    adj[key] = adj.get(key, 0) + 1
    return vcount, adj


def seam(adj, a, b):
    return adj.get(tuple(sorted((a, b))), 0)


def enum_chains(features, max_len):
    leaves = [n for n, f in features.items() if not f.children]
    out = set()
    for leaf in leaves:
        path = [leaf]
        cur = leaf
        for _ in range(3):
            parent = features.get(features[cur].parent)
            if parent is None or parent.length > max_len:
                break
            if len(parent.children) > 1:
                break
            path.insert(0, parent.name)
            cur = parent.name
        if len(path) >= 2:
            out.add(tuple(path))
    return sorted(out)


def drop_suffix(chains):
    out = []
    for c in sorted(chains, key=len, reverse=True):
        if any(c == other[len(other) - len(c):] for other in out):
            continue
        out.append(c)
    return out


def palm_scores(features, vcount, adj, chains, side_axis, span, sign):
    """按接缝覆盖给候选骨打分；保留既有的三道几何否决。"""
    max_depth = max((f.depth for f in features.values()), default=0)
    spine = md.detect_spine_chain(features)
    if max((features[n].z_pct for n in spine), default=0.0) < 0.8:
        spine = set()
    heads = [c[0] for c in chains]
    rows = []
    for name, f in features.items():
        if vcount.get(name, 0) < 50 or name not in features:
            continue
        if f.head[side_axis] * sign <= 0:
            continue
        # —— 既有三道否决，原样保留 ——
        if max_depth > 0 and f.depth < max_depth * 0.30:
            continue
        if abs(f.head[side_axis]) < md.FIVE_LINE_MIN_BRANCH * span:
            continue
        if f.parent in spine:
            continue
        hit = [(h, seam(adj, name, h)) for h in heads]
        hit = [p for p in hit if p[1] > 0]
        if not hit:
            continue
        rows.append((len(hit), sum(p[1] for p in hit), name, hit))
    rows.sort(key=lambda r: (-r[0], -r[1]))
    return rows


def norm(v):
    n = (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5
    return None if n < 1e-12 else (v[0] / n, v[1] / n, v[2] / n)


def order_fingers(features, chains):
    """拇指：方向离群者（拇指的掌骨不在其它四指的排里，指向必然分叉）。
    其余四指：先把指长方向投影掉，只在垂直平面里按指根排序，
    再按「拇指靠哪一端」决定 index→pinky 的方向。"""
    roots = [features[c[0]].head for c in chains]
    tips = [features[c[-1]].head for c in chains]
    dirs = []
    for r, t in zip(roots, tips):
        d = md._vsub(t, r)
        u = norm(d)
        if u is None:
            return None
        dirs.append(u)
    acc = [0.0, 0.0, 0.0]
    for d in dirs:
        acc = [acc[0] + d[0], acc[1] + d[1], acc[2] + d[2]]
    main = norm(tuple(acc))
    if main is None:
        return None
    dev = [1.0 - md._vdot(d, main) for d in dirs]
    order = sorted(range(len(chains)), key=lambda i: -dev[i])
    if len(order) < 3:
        return None
    sec = dev[order[1]]
    thumb = order[0]
    if dev[thumb] < 0.05 or (sec > 1e-6 and dev[thumb] < 1.8 * sec):
        return dev, order, thumb, None, None

    rest = [i for i in range(len(chains)) if i != thumb]
    flat = {}
    for i in rest:
        proj = md._vdot(roots[i], main)
        flat[i] = tuple(roots[i][k] - proj * main[k] for k in (0, 1, 2))
    best = None
    for a in range(len(rest)):
        for b in range(a + 1, len(rest)):
            d = md._vlen(md._vsub(flat[rest[a]], flat[rest[b]]))
            if best is None or d > best[0]:
                best = (d, rest[a], rest[b])
    if best is None or best[0] < 1e-9:
        return dev, order, thumb, None, None
    axis = norm(md._vsub(flat[best[2]], flat[best[1]]))
    if axis is None:
        return dev, order, thumb, None, None
    center = tuple(sum(flat[i][k] for i in rest) / len(rest)
                   for k in (0, 1, 2))
    lat = {i: md._vdot(md._vsub(flat[i], center), axis) for i in rest}
    seq = sorted(rest, key=lambda i: lat[i])
    t_proj = md._vdot(roots[thumb], main)
    tq = tuple(roots[thumb][k] - t_proj * main[k] for k in (0, 1, 2))
    t_lat = md._vdot(md._vsub(tq, center), axis)
    if abs(t_lat - lat[seq[-1]]) < abs(t_lat - lat[seq[0]]):
        seq.reverse()
    return dev, order, thumb, seq, lat


def report(features, vcount, adj, span, side_axis, side, max_len):
    sign = 1.0 if side == "left" else -1.0
    print("  --- %s ---" % side)
    raw = [c for c in enum_chains(features, max_len)
           if features[c[0]].head[side_axis] * sign > 0]
    alive = drop_suffix([c for c in raw
                         if sum(1 for b in c if vcount.get(b, 0) > 0) >= 2])
    need = min(4, len(alive))
    print("    本侧链 %d 条（要求覆盖 >= %d）" % (len(alive), need))
    if not alive:
        print("    结论：无链 → 空")
        return
    rows = palm_scores(features, vcount, adj, alive, side_axis, span, sign)
    if not rows:
        print("    结论：无骨过三道几何否决 → 空")
        return
    for cov, tot, name, hit in rows[:4]:
        print("      %-28s 覆盖 %d/%d 合计 %d  %s"
              % (name, cov, len(alive), tot,
                 " ".join("%s:%d" % p for p in hit)))
    cov, tot, palm, hit = rows[0]
    if cov < need:
        print("    结论：最优仅 %d/%d < %d → 空（判不出就留空）"
              % (cov, len(alive), need))
        return
    owned = [c for c in alive if c[0] in {h for h, _ in hit}]
    # 接缝只负责「认出手掌」；链的归属按拓扑补齐——护手/拳套承重的
    # 手指和手掌没有接缝，但确实挂在手掌下，漏掉会让指序整体错位。
    topo = [tuple(c) for c in md._collect_finger_chains(
        features, features[palm], max_len)
        if sum(1 for b in c if vcount.get(b, 0) > 0) >= 2]
    owned = drop_suffix(owned + [c for c in topo if c not in owned])
    print("    手掌 %s  覆盖 %d/%d  合计 %d  归属链 %d（接缝 %d + 拓扑补 %d）"
          % (palm, cov, len(alive), tot, len(owned), len(hit),
             len(owned) - len(hit)))
    res = order_fingers(features, owned)
    if res is None:
        print("    指序：无主轴 → 只给手掌")
        return
    dev, order, thumb, seq, lat = res
    print("    方向离群 %s"
          % " ".join("%s:%.3f" % (c[0].split()[0] if " " in c[0] else c[0],
                                  dev[i])
                     for i, c in sorted(((i, owned[i]) for i in order),
                                        key=lambda x: x[0])))
    if thumb is None:
        print("    拇指：方向不离群 → 留空")
        return
    names = ("thumb", "index", "middle", "ring", "pinky")
    print("    拇指 %s（离群 %.3f）" % (owned[thumb][0], dev[thumb]))
    if seq is None:
        print("    其余指：无横向主轴，只给拇指")
        return
    if lat:
        print("    横向 %s" % " ".join("%s:%.4f" % (owned[i][0], lat[i])
                                    for i in seq))
    for k, idx in enumerate(seq[:5]):
        print("       %-6s %s" % (names[k + 1], "/".join(owned[idx])))


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    model = args[0]
    want = args[1] if len(args) > 1 else None
    bpy.ops.wm.open_mainfile(filepath=model)
    arma = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    targets = [a for a in arma if a.name == want] if want else arma
    for armature in targets:
        if len(armature.data.bones) < 30:
            continue
        print("\n===== %s | %s 骨数=%d"
              % (os.path.basename(model), armature.name,
                 len(armature.data.bones)))
        features, span, _d, _z, _u = build_features(armature)
        side_axis = detect_side_axis(features, _u)
        vcount, adj = skin(armature, features)
        max_len = md.FINGER_LEN_RATIO * span
        for side in ("left", "right"):
            report(features, vcount, adj, span, side_axis, side, max_len)
    print("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
