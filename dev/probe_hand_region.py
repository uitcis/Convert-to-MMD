# -*- coding: utf-8 -*-
"""核对两只手：网格圈出的手部范围、范围内骨骼、以及指序结论。

用法：
    blender -b <model> --factory-startup --python dev\\probe_hand_region.py -- <model.blend> [骨架名]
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
        max_len = md.FINGER_LEN_RATIO * span
        for side, sign in (("left", 1.0), ("right", -1.0)):
            alive = md._side_chains(features, max_len, vcount, side_axis, sign)
            if not alive:
                print("  --- %s 无链" % side)
                continue
            palm, hit, owned = md._palm_by_seam(
                features, span, side_axis, sign, alive, vcount, adj)
            if palm is None:
                print("  --- %s 无手掌（链 %d）" % (side, len(alive)))
                continue
            box = md._hand_bounds(features, palm, adj, max_len)
            if box is None:
                print("  --- %s 手掌=%s 范围=无" % (side, palm))
                continue
            size = [box[i + 3] - box[i] for i in range(3)]
            inside = sum(1 for chain in owned
                         if md._in_bounds(features[chain[0]].head, box, 0.0))
            print("  --- %s 手掌=%s 范围尺寸 %.3f/%.3f/%.3f 归属链 %d 其中链首在范围内 %d"
                  % (side, palm, size[0], size[1], size[2], len(owned), inside))
            for chain in owned:
                head = features[chain[0]].head
                flag = "in " if md._in_bounds(head, box, 0.0) else "OUT"
                print("      %s %-24s head=(%.3f,%.3f,%.3f)"
                      % (flag, chain[0], head[0], head[1], head[2]))
    print("DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
