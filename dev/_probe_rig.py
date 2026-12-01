"""看 Tifa_rig 的底部读法卡在哪一步。"""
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
    for armature in [o for o in bpy.data.objects
                     if o.type == "ARMATURE" and "rig" in o.name.lower()]:
        features, span, diagonal, z_min, up_axis = build_features(armature)
        side_axis = md.detect_side_axis(features, up_axis)
        values = [f.head[up_axis] for f in features.values()]
        low, high = min(values), max(values)
        height = high - low
        plan = md.parse_bottom_up(features, up_axis, side_axis)
        print("骨架", armature.name, "轴", up_axis, "侧", side_axis)
        if plan is None:
            print("  无 plan")
            continue
        torso = plan["torso"]
        print("  髋", plan["hip"], " 腿", plan["legs"])
        print("  躯干 %d 根，到 %.0f%%：%s" % (
            len(torso),
            (features[torso[-1]].head[up_axis] - low) / height * 100,
            " → ".join(torso)))
        print("  臂", plan["arms"])
        for sign, root in plan["arms"]:
            members = md._subtree_bones(features, root)
            reach = max(abs(features[b].head[side_axis]) for b in members)
            print("    %s %s 含%d 骨 最外%.2fH" % (
                "左" if sign < 0 else "右", root, len(members), reach / height))
print("DONE")
