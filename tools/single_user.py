"""transform_apply 前的单用户准备。

判据与拆分动作分开：判据是纯函数，可在没有 Blender 的环境里单测。

Blender 的 ``object.transform_apply`` 不接受「只选中共享数据块的一部分对象」：

    Error: Cannot apply to a multi user: Object "X", Mesh "Y", aborting

注意不能按 ``data.users > 1`` 判断——fake user 也会把 users 撑到 2，
但实测此时 transform_apply 正常。真正的判据是：数据块还被**本次不参加
transform_apply 的对象**引用。
"""


def objects_needing_single_user(objects, all_objects):
    """返回 objects 中必须先拆成单用户的对象名（按名字排序，确定性）。

    Args:
        objects: 本次会被 transform_apply 作用的对象（骨架 + 选中层级）。
        all_objects: 场景里所有对象，用来找数据块的其他引用者。

    Returns:
        需要拆分的对象的名字列表。
    """
    selected = {id(obj) for obj in objects}
    result = []
    for obj in sorted(objects, key=lambda o: o.name):
        data = getattr(obj, "data", None)
        if data is None or getattr(obj, "type", None) not in ("MESH", "ARMATURE"):
            continue
        if any(id(other) not in selected and getattr(other, "data", None) == data
               for other in all_objects):
            result.append(obj.name)
    return result


def split_shared_data(objects, all_objects):
    """把需要拆分的对象数据复制成单用户。

    Returns:
        (copied, failed)：已拆分的名字列表，以及 (名字, 原因) 列表。
    """
    by_name = {}
    for obj in objects:
        by_name.setdefault(obj.name, obj)
    copied, failed = [], []
    for name in objects_needing_single_user(objects, all_objects):
        obj = by_name.get(name)
        if obj is None:
            continue
        try:
            obj.data = obj.data.copy()
        except Exception as exc:  # 库链接数据等不可复制情形
            failed.append((name, str(exc)))
        else:
            copied.append(name)
    return copied, failed
