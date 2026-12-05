"""批量性能探针：逐个骨架测特征提取/求解耗时与搜索节点数。

用法：
    blender --background --python dev/probe_perf_batch.py -- <a.blend> [...]

每套骨架输出一行（TAB 分隔）：
    P  <模型>  <骨架>  <骨数>  <顶点数>  <build_s>  <solve_s>  <nodes>  <timeout>  <filled>

用途：回答「插件性能开销」——给出全量耗时分布、最坏情况、节点上限触顶比例。
"""
import os
import sys
import time

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "convert_to_mmd", os.path.join(ROOT, "__init__.py"),
    submodule_search_locations=[ROOT])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules["convert_to_mmd"] = _pkg
_spec.loader.exec_module(_pkg)

from convert_to_mmd.tools import mapping_core as core  # noqa: E402
from convert_to_mmd.tools.auto_bone_mapping import (  # noqa: E402
    build_features, detect_side_axis, _bound_meshes)


def probe_one(path, armature):
    meshes = _bound_meshes(armature)
    vcount = sum(len(m.data.vertices) for m in meshes)

    t0 = time.perf_counter()
    features, span, diagonal, z_min, up_axis = build_features(armature)
    build_s = time.perf_counter() - t0

    side_axis = detect_side_axis(features, up_axis)
    stats = core.load_preset_stats()

    t0 = time.perf_counter()
    filled, _low, result = core.solve(
        core.FIELD_ORDER, features, span, diagonal, z_min, up_axis,
        side_axis, stats=stats)
    solve_s = time.perf_counter() - t0

    print("P\t%s\t%s\t%d\t%d\t%.3f\t%.3f\t%d\t%d\t%d" % (
        os.path.basename(path), armature.name, len(features), vcount,
        build_s, solve_s, result["search_nodes"],
        1 if result.get("search_timeout") else 0, len(filled)))
    sys.stdout.flush()


def main():
    argv = sys.argv
    if "--" not in argv:
        print("用法：-- <a.blend> [b.blend ...]")
        return 1
    for path in argv[argv.index("--") + 1:]:
        try:
            bpy.ops.wm.read_factory_settings(use_empty=True)
            bpy.ops.wm.open_mainfile(filepath=path)
        except Exception as exc:
            print("P\t%s\t-\t0\t0\t0\t0\t0\t0\tOPENFAIL:%s" % (
                os.path.basename(path), str(exc)[:60]))
            sys.stdout.flush()
            continue
        for armature in [o for o in bpy.data.objects if o.type == "ARMATURE"]:
            if not armature.data.bones:
                continue
            try:
                probe_one(path, armature)
            except Exception as exc:
                print("P\t%s\t%s\t0\t0\t0\t0\t0\t0\tFAIL:%s" % (
                    os.path.basename(path), armature.name, str(exc)[:60]))
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
