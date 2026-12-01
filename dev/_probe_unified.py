"""确认每套骨架实际走的是哪条路（bottom_up / legacy）。"""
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
        regions = md.fit_regions_unified(features, up_axis, side_axis)
        if regions is None:
            print(" %s → 无域（脚/髋/臂有一条读不出来）" % armature.name)
            continue
        print(" %s → %s | %s" % (armature.name, regions.get("source"),
                                 regions.get("detail")))
print("DONE")
