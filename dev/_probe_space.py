"""查坐标系：骨架对象矩阵、骨骼跨度、网格矩阵与顶点坐标是否同一空间。"""
import os
import sys

import bpy

for path in sys.argv[sys.argv.index("--") + 1:]:
    bpy.ops.wm.open_mainfile(filepath=path)
    print("\nFILE", os.path.basename(path))
    for armature in [o for o in bpy.data.objects
                     if o.type == "ARMATURE" and o.data.bones]:
        bones = armature.data.bones
        heads = [b.head_local for b in bones]
        lo = min(h.z for h in heads)
        hi = max(h.z for h in heads)
        print(" 骨架 %s  对象缩放=%s  骨local高度=%.3f" % (
            armature.name, tuple(round(v, 4) for v in armature.matrix_world.to_scale()),
            hi - lo))
        for mesh in [o for o in bpy.data.objects
                     if o.type == "MESH" and (o.parent == armature or any(
                         m.type == "ARMATURE" and m.object == armature
                         for m in o.modifiers))]:
            verts = mesh.data.vertices
            if not verts:
                continue
            sample = [verts[i].co for i in range(0, len(verts),
                                                 max(1, len(verts) // 5))][:5]
            world = [mesh.matrix_world @ co for co in sample]
            zs = [w.z for w in world]
            print("   网格 %-28s 顶点%6d 缩放=%s 世界Z %.2f~%.2f" % (
                mesh.name, len(verts),
                tuple(round(v, 4) for v in mesh.matrix_world.to_scale()),
                min(zs), max(zs)))
print("DONE")
