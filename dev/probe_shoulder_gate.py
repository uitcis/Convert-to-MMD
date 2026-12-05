"""诊断零权重正牌肩骨被 weight_gate 否决的具体条件。

用法：blender -b --factory-startup --python dev/probe_shoulder_gate.py -- <model.blend> [armature]
只读取 rest 数据，不改动工程。输出 SH_ 行。
"""
import os
import sys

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
from convert_to_mmd.tools import mapping_score as score  # noqa: E402
from convert_to_mmd.tools.auto_bone_mapping import build_features  # noqa: E402

FIELD = os.environ.get("GATE_FIELD", "left_shoulder_bone")
WORDS = os.environ.get("GATE_WORDS", "clavicle,shoulder").split(",")


def describe(name, features, field=FIELD):
    f = features.get(name)
    if f is None:
        print("SH_\t%s\tMISSING" % name)
        return
    tokens = core._tokens(name)
    kids = [(c, round(features[c].weight_sum, 3), features[c].parent)
            for c in sorted(getattr(f, "children", ()) or ()) if c in features]
    parent = features.get(f.parent) if f.parent else None
    sibs = []
    if parent is not None:
        sibs = [(s, round(features[s].weight_sum, 3))
                for s in sorted(parent.children) if s in features and s != name]
    print("SH_\t%s\twt=%.3f\tparent=%s\ttokens=%s" %
          (name, f.weight_sum, f.parent, ",".join(tokens)))
    print("SH_\t  strong=%s\tparent_weighted=%s\tsubtree_weighted=%s\t"
          "support_sibling=%s" % (
              score._strong_alias_hit(field, tokens),
              score._is_parent_of_weighted_bone(f, features),
              score._subtree_has_weight(f, features),
              score._support_sibling_with_alias(field, f, features)))
    print("SH_\t  children=%s" % (kids[:8],))
    print("SH_\t  siblings=%s" % (sibs[:8],))
    interval = score.weight_height_interval(f)
    band = core.Z_BANDS.get(field)
    if interval and band:
        overlap = max(0.0, min(band[1], interval[1]) - max(band[0], interval[0]))
        cov = overlap / (interval[1] - interval[0])
        print("SH_\t  band=%s interval=(%.3f,%.3f) coverage=%.3f" %
              (band, interval[0], interval[1], cov))


def main():
    args = sys.argv[sys.argv.index("--") + 1:]
    bpy.ops.wm.open_mainfile(filepath=args[0])
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE" and o.data.bones]
    want = args[1] if len(args) > 1 else None
    for arm in arms:
        if want and want not in arm.name:
            continue
        features, span, diag, zmin, up = build_features(arm)
        print("SH_ARMATURE %s bones=%d" % (arm.name, len(features)))
        hits = [n for n in features
                if any(w in n.lower() for w in WORDS)]
        for name in sorted(hits)[:6]:
            describe(name, features)
        sys.stdout.flush()


if __name__ == "__main__":
    main()
