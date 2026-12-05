import bpy, sys, os, traceback
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
import importlib.util
s=importlib.util.spec_from_file_location("convert_to_mmd",os.path.join(ROOT,"__init__.py"),submodule_search_locations=[ROOT])
p=importlib.util.module_from_spec(s); sys.modules["convert_to_mmd"]=p; s.loader.exec_module(p)
from convert_to_mmd.tools import mapping_core as core
from convert_to_mmd.tools import mapping_solve as solve
from convert_to_mmd.tools.auto_bone_mapping import build_features,detect_side_axis
bpy.ops.wm.open_mainfile(filepath=sys.argv[sys.argv.index("--")+1])
arm=[o for o in bpy.data.objects if o.type=="ARMATURE" and o.data.bones][0]
f,span,diag,zmin,up=build_features(arm); side=detect_side_axis(f,up); st=core.load_preset_stats()
ctx=solve._build_context(core.FIELD_ORDER,f,span,diag,zmin,up,side,st)
cands,best,spare=solve._build_candidates(core.FIELD_ORDER,f,ctx)

from convert_to_mmd.tools import mapping_score as sc
print("SPINE_CHAIN",list(ctx.get("spine_chain") or [])[:20])
print("SPINE_TRUSTED",ctx.get("spine_chain_trusted"))
print("PARENTS",[(bn, f[bn].parent) for bn in ["上半身","上半身2","腰","センター","首"]]); print("CONFLICT",sc._spine_ancestor_conflict(f["上半身"],f,ctx.get("spine_chain")))
print("WEIGHTLESS",[(bn, sc.weightless_with_children(f[bn],f)) for bn in ["上半身","上半身2","腰","センター"]])
print("HAS_SKIN",ctx.get("has_skin_weights"))
bn="上半身"; ft=f[bn]
print("WEIGHT_SUM",bn,f[bn].weight_sum,"interval",sc.weight_height_interval(f[bn]),"band",sc.Z_BANDS.get("upper_body_bone"))
print("VETO chain_rel", sc.chain_relation_violated("upper_body_bone",ft,f) if hasattr(sc,"chain_relation_violated") else "n/a")
print("VETO shadow", sc._shadowed_by_main_bone("upper_body_bone",ft,f) if hasattr(sc,"shadowed_by_main_bone") else "n/a")
print("VETO support", sc._support_outranked_by_main("upper_body_bone",ft,f,ctx) if hasattr(sc,"_support_outranked_by_main") else "n/a")
print("VETO weight", sc.weight_gate_violated("upper_body_bone",ft,ctx,f))
for bn in ["上半身","上半身2","腰","センター"]:
    c=sc.score_candidate("upper_body_bone",f[bn],f,ctx)
    print("SCORE",bn,c["score"] if c else None,round(c["parts"]["name"],3) if c else None,c["reason"] if c else None)
print("CANDS",[(c["bone"],round(c["score"],3)) for c in cands.get("upper_body_bone",[])][:8])
asg,nodes=solve._solve_backtrack(cands,[x for x in core.FIELD_ORDER if x not in core.NO_AUTO_MATCH_FIELDS],f,ctx)
print("ASSIGNED upper",asg.get("upper_body_bone"))
