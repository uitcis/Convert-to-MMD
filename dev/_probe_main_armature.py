# -*- coding: utf-8 -*-
"""打印多骨架工程里每套骨架的尺寸吻合度与最终选中项。

用法：
    blender -b --factory-startup --python dev/_probe_main_armature.py -- a.blend b.blend
"""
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

from convert_to_mmd import bone_utils  # noqa: E402

models = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
for path in models:
    if not os.path.exists(path):
        print("MISSING", path)
        continue
    bpy.ops.wm.open_mainfile(filepath=path)
    print("FILE", os.path.basename(path))
    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    mesh_box = bone_utils._mesh_bounds(meshes)
    if mesh_box:
        size = tuple(round(mesh_box[1][a] - mesh_box[0][a], 3) for a in range(3))
        print("  MESH 盒", size, "网格数", len(meshes))
    arms = [o for o in bpy.data.objects if o.type == 'ARMATURE']
    for arm in arms:
        box = bone_utils._armature_bounds(arm)
        score = 0.0
        ratios = []
        if box and mesh_box:
            ratios = sorted(
                (bone_utils._axis_ratio(box[0], box[1], mesh_box[0], mesh_box[1], a)
                 for a in range(3)), reverse=True)
            score = (ratios[0] + ratios[1]) / 2.0
            size = tuple(round(box[1][a] - box[0][a], 3) for a in range(3))
        else:
            size = ("-", "-", "-")
        print("  ARM %-28s 骨%4d 盒%s 轴比%s 分数%.3f"
              % (arm.name, len(arm.data.bones), size,
                 [round(r, 2) for r in ratios], score))
    picked = bone_utils.pick_main_armature(arms)
    print("  PICK", picked.name if picked else "None")
    import timeit
    cost = timeit.timeit(
        lambda: bone_utils.pick_main_armature(arms), number=5) / 5.0
    print("  COST %.1f ms" % (cost * 1000.0))
