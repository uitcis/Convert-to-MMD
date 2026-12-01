"""第 3 步验证：从躯干长出的左右臂根，是不是真的手臂。"""
import importlib.util
import os
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)
_pkg.register()

from convert_to_mmd.tools.auto_bone_mapping import build_features  # noqa: E402
from convert_to_mmd.tools import mapping_detect as md  # noqa: E402

for path in sys.argv[sys.argv.index("--") + 1:]:
    bpy.ops.wm.open_mainfile(filepath=path)
    print("\nFILE", os.path.basename(path))
    for armature in [o for o in bpy.data.objects
                     if o.type == "ARMATURE" and o.data.bones]:
        features, span, diagonal, z_min, up_axis = build_features(armature)
        if not features:
            continue
        side_axis = md.detect_side_axis(features, up_axis)
        values = [f.head[up_axis] for f in features.values()]
        low, high = min(values), max(values)
        height = high - low
        plan = md.parse_bottom_up(features, up_axis, side_axis)
        print(" 骨架 %s（%d 骨）" % (armature.name, len(features)))
        if plan is None:
            print("   → 无（脚/髋那步就没过）")
            continue
        if not plan["arms"]:
            print("   → 臂：没找到左右一对肩")
            continue
        for sign, root in plan["arms"]:
            members = md._subtree_bones(features, root)
            reach = max((features[n].head[up_axis] - low) for n in members)
            far = max(abs(features[n].head[side_axis]) for n in members)
            print("   %s %-26s 含%3d 骨 末梢最低%.0f%% 最外%.2fH" % (
                "左" if sign < 0 else "右", root, len(members),
                (min(features[n].head[up_axis] for n in members) - low)
                / height * 100, far / height))
print("DONE")
