"""实测 build_features 的顶点遍历耗时与顶点数。

用法：
    blender --background --factory-startup --python dev/probe_collect_timing.py -- <model.blend>

权重统计 / 蒙皮接缝 / 包络半径已合成一趟（_collect_skin_data），所以这里
只有一个计时项；改动前后可用它对比。
"""
import os
import sys
import time
import importlib.util

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)

from convert_to_mmd.tools import auto_bone_mapping as abm  # noqa: E402

timings = {}


def wrap(name):
    original = getattr(abm, name)

    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            timings[name] = timings.get(name, 0.0) + time.perf_counter() - start
    setattr(abm, name, wrapper)


for name in ("_collect_skin_data",):
    wrap(name)

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
for blend in argv:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.open_mainfile(filepath=blend)
    print("MODEL", os.path.basename(blend))
    for obj in bpy.data.objects:
        if obj.type != "ARMATURE":
            continue
        meshes = abm._bound_meshes(obj)
        vcount = sum(len(m.data.vertices) for m in meshes)
        gcount = sum(len(m.vertex_groups) for m in meshes)
        timings.clear()
        start = time.perf_counter()
        features, span, diag, z_min, up = abm.build_features(obj)
        total = time.perf_counter() - start
        print(f"  {obj.name}: 骨 {len(obj.data.bones)} 网格 {len(meshes)} "
              f"顶点 {vcount} 顶点组 {gcount}")
        print(f"    build_features 总计 {total:.3f}s")
        for name, sec in sorted(timings.items(), key=lambda kv: -kv[1]):
            print(f"      {name:<24} {sec:.3f}s")
        start = time.perf_counter()
        abm.solve_mapping(obj)
        print(f"    solve_mapping 总计 {time.perf_counter() - start:.3f}s")
