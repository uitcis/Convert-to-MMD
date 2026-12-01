"""第 2 步验证：从脚往上看——脚→髋→走到头。"""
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
            print("   → 找不到成对脚 / 汇合点不在下半身")
            continue
        hip = plan["hip"]
        pct = (features[hip].head[up_axis] - low) / height
        print("   → 髋 = %s（%.0f%% 身高），腿根 %s" % (
            hip, pct * 100, " / ".join(plan["legs"])))
        for root in plan["legs"]:
            members = md._subtree_bones(features, root)
            bottom = min(features[n].head[up_axis] for n in members)
            print("      腿 %-22s 含 %2d 骨，最低 %.0f%%" % (
                root, len(members), (bottom - low) / height * 100))
        torso = plan["torso"]
        top = (features[torso[-1]].head[up_axis] - low) / height
        print("      躯干 %d 骨，顶到 %.0f%%：%s" % (
            len(torso), top * 100, " → ".join(torso)))
print("DONE")
