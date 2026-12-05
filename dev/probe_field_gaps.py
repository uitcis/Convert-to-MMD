"""全字段填充率探针：统计 64 个 MMD 字段在全量骨架上的填充/稳妥率。

用法：
    blender --background --python dev/probe_field_gaps.py -- <a.blend> [...]

每个骨架输出一行：G <骨架>\t<字段>=<状态> ...
状态：OK=稳妥 / LOW=低置信 / EMPTY=未填充
用途：找出「现有功能」最常填不上的字段，作为优化靶子。
"""
import os
import sys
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

from convert_to_mmd.tools import mapping_core as core  # noqa: E402
from convert_to_mmd.tools.auto_bone_mapping import (  # noqa: E402
    build_features, detect_side_axis)


def probe_one(path, armature):
    features, span, diagonal, z_min, up_axis = build_features(armature)
    side_axis = detect_side_axis(features, up_axis)
    stats = core.load_preset_stats()
    filled, _low, result = core.solve(
        core.FIELD_ORDER, features, span, diagonal, z_min, up_axis,
        side_axis, stats=stats)

    # 一个字段的状态：EMPTY / LOW / OK
    states = []
    for field in core.FIELD_ORDER:
        e = filled.get(field)
        if not e:
            states.append("EMPTY")
        elif e.get("low_confidence"):
            states.append("LOW")
        else:
            states.append("OK")
    print("G\t%s\t%s" % (
        os.path.basename(path) + ":" + armature.name,
        ",".join("%s=%s" % (f, s) for f, s in zip(core.FIELD_ORDER, states))))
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
        except Exception:
            continue
        for armature in [o for o in bpy.data.objects if o.type == "ARMATURE"]:
            if not armature.data.bones:
                continue
            try:
                probe_one(path, armature)
            except Exception as exc:
                print("G\t%s\tFAIL:%s" % (armature.name, str(exc)[:60]))
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
