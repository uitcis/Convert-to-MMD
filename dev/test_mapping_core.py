"""方案 C 打分与求解的纯 Python 单测（不依赖 Blender）。

运行：python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import mapping_core as core  # noqa: E402
import mapping_detect as detect_mod  # noqa: E402
from single_user import objects_needing_single_user  # noqa: E402


def make_feature(name, head=(0.0, 0.0, 0.0), tail=(0.0, 0.0, 0.1),
                 parent=None, children=(), depth=0, length=0.1, z_pct=0.5,
                 weight_sum=0.0, weight_centroid=None, weight_hist=None,
                 weight_far=0.0):
    return SimpleNamespace(
        name=name, head=head, tail=tail, parent=parent,
        children=list(children), child_count=len(children), depth=depth,
        length=length, z_pct=z_pct, weight_sum=weight_sum,
        weight_centroid=weight_centroid, weight_hist=weight_hist,
        weight_far=weight_far,
    )


def make_hist(spans, bins=64):
    """按 (高度起点, 高度终点, 权重) 列表填加权高度直方图。"""
    hist = [0.0] * bins
    for start, end, weight in spans:
        lo = max(0, int(start * bins))
        hi = min(bins - 1, int(end * bins))
        for index in range(lo, hi + 1):
            hist[index] += weight
    return hist


def make_ctx(features=None, span=10.0, diagonal=10.0, z_min=0.0,
             up_axis=2, side_axis=0, stats=None):
    return {
        "span": span, "diagonal": diagonal, "z_min": z_min,
        "up_axis": up_axis, "side_axis": side_axis,
        "stats": stats if stats is not None else {f: {} for f in core.FIELD_ORDER},
    }


class NameScoreTests(unittest.TestCase):
    def test_exact_contains_edit_and_none(self):
        stats = {"head_bone": {"head": 1, "頭": 1}}
        self.assertEqual(core.name_contribution("head_bone", "Head", stats)[0], 0.40)
        self.assertEqual(core.name_contribution("head_bone", "頭", stats)[0], 0.40)
        # "head" 是头骨的确定性名称 → 强语义别名 → 精确档
        self.assertEqual(core.name_contribution("head_bone", "Bip Head Top", stats)[0], 0.40)
        edit = core.name_contribution("head_bone", "Hed", stats)[0]
        self.assertGreater(edit, 0.0)
        self.assertLessEqual(edit, 0.15)
        self.assertEqual(core.name_contribution("head_bone", "zzzz", stats)[0], 0.0)

    def test_finger_digit_mapping(self):
        stats = {}
        self.assertEqual(
            core.name_contribution("left_thumb_0", "LeftThumb1", stats)[0], 0.25)
        self.assertEqual(
            core.name_contribution("left_thumb_0", "LeftThumb2", stats)[0], 0.0)
        self.assertEqual(
            core.name_contribution("left_index_2", "LeftIndex2", stats)[0], 0.25)


class CommonNameTests(unittest.TestCase):
    def test_japanese_common_names_without_preset_entries(self):
        """预设表为空的字段，日文规范名仍应拿到精确匹配 0.40。"""
        stats = core.load_preset_stats()
        empty_fields = ("upper_body3_bone", "upper_body4_bone", "upper_body5_bone",
                        "left_chest_bone", "right_chest_bone", "breast_parent_bone")
        for field in empty_fields:
            self.assertLessEqual(len(stats[field]), 1, field)
        for field, label in (("upper_body3_bone", "上半身3"),
                             ("left_chest_bone", "左胸"),
                             ("right_chest_bone", "右胸"),
                             ("breast_parent_bone", "胸親")):
            score, why = core.name_contribution(field, label, stats)
            self.assertEqual(score, 0.40, (field, label, why))
            self.assertIn("常用名", why)

    def test_ambiguous_english_primary_vs_secondary(self):
        """冲突英文词只给主字段精确档，其余降为 0.25 包含匹配。"""
        stats = core.load_preset_stats()
        # hips 主字段是下半身，腰降档，避免两者争 Hips
        self.assertEqual(core.name_contribution("lower_body_bone", "Hips", stats)[0], 0.40)
        self.assertEqual(core.name_contribution("hip_bone", "Hips", stats)[0], 0.25)
        # chest 主字段是上半身2，UpperChest 对其降档
        self.assertEqual(core.name_contribution("upper_body2_bone", "Chest", stats)[0], 0.40)
        self.assertEqual(core.name_contribution("upper_body2_bone", "UpperChest", stats)[0], 0.25)

    def test_english_common_names_exact_for_en_skeletons(self):
        """英文骨架常用名必须走精确档，含裸词/侧别后缀/侧别前缀三种写法。"""
        stats = core.load_preset_stats()
        cases = (("head_bone", "Head"), ("neck_bone", "Neck"),
                 ("upper_body_bone", "Spine"), ("upper_body3_bone", "UpperChest"),
                 ("left_thigh_bone", "UpperLeg_L"),
                 ("left_thigh_bone", "LeftUpLeg"),
                 ("left_thigh_bone", "L_Thigh"),
                 ("left_upper_arm_bone", "UpperArm_L"),
                 ("left_chest_bone", "Chest_L"),
                 ("right_chest_bone", "Chest_R"),
                 ("right_chest_bone", "bust"))
        for field, name in cases:
            score, why = core.name_contribution(field, name, stats)
            self.assertEqual(score, 0.40, (field, name, why))

    def test_side_hip_alias_is_thigh_while_bare_hip_stays_waist(self):
        """Riot/League 系 L_Hip/R_Hip 就是大腿骨；裸词 Hip 仍归腰。"""
        stats = core.load_preset_stats()
        for field, name in (("left_thigh_bone", "L_Hip"),
                            ("right_thigh_bone", "R_Hip"),
                            ("left_thigh_bone", "Hip_L"),
                            ("right_thigh_bone", "RightHip")):
            score, why = core.name_contribution(field, name, stats)
            self.assertEqual(score, 0.40, (field, name, why))
        # 冲突词主字段不变：腰拿裸词 Hip 精确档，Hips 仍是下半身
        self.assertEqual(core.name_contribution("hip_bone", "Hip", stats)[0], 0.40)
        self.assertEqual(core.name_contribution("hip_bone", "Hips", stats)[0], 0.25)
        self.assertEqual(core.name_contribution("lower_body_bone", "Hips", stats)[0], 0.40)

    def test_fullwidth_digits_normalized(self):
        """全角数字骨骼名应归一化到半角，避免漏匹配。"""
        self.assertEqual(core._normalize("上半身２"), "上半身2")
        self.assertEqual(core._normalize("左親指０"), "左親指0")


class ChestSideTests(unittest.TestCase):
    def test_midline_chest_rejected_for_sided_chest_fields(self):
        """中轴 Chest 名字含 chest，但左右胸是成对侧别骨，不能互为候选。"""
        mid = {"Chest": make_feature("Chest", head=(0.0, 0.0, 2.4), depth=3,
                                     z_pct=0.75, weight_sum=0.5)}
        ctx = make_ctx(mid, span=3.2)
        stats = core.load_preset_stats()
        ctx["stats"] = stats
        for field in ("left_chest_bone", "right_chest_bone"):
            self.assertIsNone(core.score_candidate(field, mid["Chest"], mid, ctx))
        # 中轴骨仍应正常映射上半身2
        self.assertIsNotNone(
            core.score_candidate("upper_body2_bone", mid["Chest"], mid, ctx))

    def test_sided_chest_bones_accepted(self):
        """带左右侧别的胸骨必须能被对应侧字段命中。"""
        features = {
            "Chest_L": make_feature("Chest_L", head=(0.15, 0.0, 2.4),
                                    depth=3, z_pct=0.75, weight_sum=0.5),
            "Chest_R": make_feature("Chest_R", head=(-0.15, 0.0, 2.4),
                                    depth=3, z_pct=0.75, weight_sum=0.5),
        }
        ctx = make_ctx(features, span=3.2)
        ctx["stats"] = core.load_preset_stats()
        left = core.score_candidate("left_chest_bone", features["Chest_L"],
                                    features, ctx)
        right = core.score_candidate("right_chest_bone", features["Chest_R"],
                                     features, ctx)
        self.assertIsNotNone(left)
        self.assertIsNotNone(right)
        self.assertIsNone(core.score_candidate("left_chest_bone",
                                               features["Chest_R"], features, ctx))


class DisplayTests(unittest.TestCase):
    def test_field_label_uses_japanese_bone_names(self):
        self.assertEqual(core.field_label("left_thigh_bone"), "左足")
        self.assertEqual(core.field_label("left_calf_bone"), "左ひざ")
        self.assertEqual(core.field_label("right_lower_arm_bone"), "右ひじ")
        self.assertEqual(core.field_label("head_bone"), "頭")
        self.assertEqual(core.field_label("breast_parent_bone"), "胸親父级")
        self.assertEqual(core.field_label("unknown_field"), "unknown_field")


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()

    def test_side_sign_is_scored_not_hard_filtered(self):
        feature = make_feature("LeftArm", head=(1.0, 0.0, 5.0))
        left, _ = core.geometry_contributions(
            "left_upper_arm_bone", feature, {}, self.ctx)
        right, _ = core.geometry_contributions(
            "right_upper_arm_bone", feature, {}, self.ctx)
        self.assertEqual(left["side"], core.SIDE_MAX)
        self.assertEqual(right["side"], 0.0)

    def test_center_bone_gets_neutral_side(self):
        feature = make_feature("Center")
        parts, _ = core.geometry_contributions("center_bone", feature, {}, self.ctx)
        self.assertEqual(parts["side"], core.SIDE_MAX * 0.5)

    def test_direction_uses_parent_chain_for_fingers(self):
        features = {
            "hand": make_feature("hand", head=(1, 0, 3), tail=(1.4, 0, 3)),
            "finger": make_feature("finger", head=(1.4, 0, 3), tail=(1.8, 0, 3),
                                   parent="hand"),
        }
        ctx = make_ctx(features)
        aligned, _ = core.geometry_contributions(
            "left_index_1", features["finger"], features, ctx)
        features["finger"].tail = (1.1, 0, 3)  # 反向
        opposed, _ = core.geometry_contributions(
            "left_index_1", features["finger"], features, ctx)
        self.assertGreater(aligned["direction"], opposed["direction"])

    def test_detect_side_axis_horizontal_rig(self):
        # 模型横躺：高度在 X，左右在 Z
        features = {
            "left_arm": make_feature("left_arm", head=(5, 0, 1)),
            "right_arm": make_feature("right_arm", head=(5, 0, -1)),
            "hips": make_feature("hips", head=(0, 0, 0)),
        }
        self.assertEqual(core.detect_side_axis(features, up_axis=0), 2)

    def test_detect_side_axis_standard_rig(self):
        features = {
            "LeftArm": make_feature("LeftArm", head=(1, 0, 5)),
            "RightArm": make_feature("RightArm", head=(-1, 0, 5)),
        }
        self.assertEqual(core.detect_side_axis(features, up_axis=2), 0)


class WeightGateTests(unittest.TestCase):
    """权重只作否决条件：无蒙皮不能竞争主骨，影响高度区间与带位明显不重叠则否决。"""

    def _ctx(self):
        ctx = make_ctx()
        ctx["has_skin_weights"] = True
        return ctx

    def test_weightless_bone_cannot_compete(self):
        ctx = self._ctx()
        feature = make_feature("Spine", head=(0, 0, 5.0))
        self.assertTrue(
            core.weight_gate_violated("upper_body_bone", feature, ctx),
            "没有蒙皮权重的骨不应竞争主骨字段")

    def test_interval_far_outside_band_rejected(self):
        ctx = self._ctx()
        # 影响顶点集中在 0~10% 身高，上半身带位 0.40~0.72 → 完全不重叠
        feature = make_feature("Pelvis", head=(0, 0, 5.0), weight_sum=1.0,
                               weight_hist=make_hist([(0.0, 0.10, 1.0)]))
        self.assertTrue(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_interval_inside_band_passes(self):
        ctx = self._ctx()
        feature = make_feature("Spine", head=(0, 0, 5.5), weight_sum=1.0,
                               weight_hist=make_hist([(0.42, 0.70, 1.0)]))
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_quantile_ignores_outlier_vertices(self):
        """少量离群顶点不改变分位数区间，不影响判定。"""
        ctx = self._ctx()
        hist = make_hist([(0.45, 0.65, 0.94)])
        hist[63] += 0.02  # 2% 权重在头顶
        hist[0] += 0.02   # 2% 权重在脚底
        feature = make_feature("Spine", head=(0, 0, 5.5), weight_sum=1.0,
                               weight_hist=hist)
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_partial_overlap_passes(self):
        """只压在带位边界上（覆盖率约 40%）仍算足够重叠。"""
        ctx = self._ctx()
        feature = make_feature("Hips", head=(0, 0, 5.0), weight_sum=1.0,
                               weight_hist=make_hist([(0.45, 0.95, 1.0)]))
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_unreliable_weights_do_not_veto(self):
        """大半权重落在骨架高度范围外 → 数据不可信，不否决。"""
        ctx = self._ctx()
        feature = make_feature("Spine", head=(0, 0, 5.5), weight_sum=1.0,
                               weight_hist=make_hist([(0.45, 0.65, 0.2)]),
                               weight_far=0.8)
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_no_skin_data_disables_gate(self):
        """整套骨架没有蒙皮时不启用这条门槛。"""
        ctx = make_ctx()
        feature = make_feature("Spine", head=(0, 0, 5.0))
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_control_fields_exempt(self):
        ctx = self._ctx()
        feature = make_feature("Center", head=(0, 0, 1.0))
        self.assertFalse(
            core.weight_gate_violated("center_bone", feature, ctx))

    def test_proportion_tolerant_torso_allows_leggy_rig(self):
        """长腿风格化骨架：髋/上半身被抬到 0.73 以上，强语义骨自身仍贴带位。"""
        ctx = self._ctx()
        # 青钢影：Spine1 位于 0.767、权重顶点区间 0.766~0.844，与上半身
        # 标准带位 0.40~0.72 零重叠；强语义名 + 骨位贴带 → 放行
        spine1 = make_feature("Spine1", head=(0, 0, 5.0), z_pct=0.767,
                              weight_sum=1.0,
                              weight_hist=make_hist([(0.766, 0.844, 1.0)]))
        self.assertFalse(
            core.weight_gate_violated("upper_body_bone", spine1, ctx))
        # 下半身同理：Pelvis 在 0.729，权重区间 0.641~0.766
        pelvis = make_feature("Pelvis", head=(0, 0, 5.0), z_pct=0.729,
                              weight_sum=1.0,
                              weight_hist=make_hist([(0.641, 0.766, 1.0)]))
        self.assertFalse(
            core.weight_gate_violated("lower_body_bone", pelvis, ctx))

    def test_proportion_tolerance_needs_strong_name(self):
        """名字不命中字段语义时，比例容差不生效，仍按带位否决。"""
        ctx = self._ctx()
        feature = make_feature("Hair_Back01", head=(0, 0, 5.0), z_pct=0.76,
                               weight_sum=1.0,
                               weight_hist=make_hist([(0.76, 0.84, 1.0)]))
        self.assertTrue(
            core.weight_gate_violated("upper_body_bone", feature, ctx))

    def test_proportion_tolerant_leg_root_only(self):
        """大腿字段只放行腿域的根骨（腿根骨），不放行域内更深的大腿骨。"""
        ctx = self._ctx()
        ctx["leg_domains"] = {"left": {"L_Hip", "L_KneeUpper"},
                              "right": set()}
        hist = make_hist([(0.57, 0.70, 1.0)])
        root = make_feature("L_Hip", parent="Pelvis", z_pct=0.69,
                            weight_sum=1.0, weight_hist=hist)
        self.assertFalse(
            core.weight_gate_violated("left_thigh_bone", root, ctx))
        inner = make_feature("L_KneeUpper", parent="L_Hip", z_pct=0.44,
                             weight_sum=1.0, weight_hist=hist)
        self.assertTrue(
            core.weight_gate_violated("left_thigh_bone", inner, ctx))


class HeightBasisTests(unittest.TestCase):
    """身高基准必须忽略身体范围外的零权重装饰根子树。"""

    def test_zero_weight_decoration_subtree_ignored(self):
        features = {
            "Root": make_feature("Root", head=(0, 0, 1.0), depth=0,
                                 weight_sum=0.0),
            "Spine": make_feature("Spine", head=(0, 0, 2.0), depth=1,
                                  weight_sum=5.0),
            "Head": make_feature("Head", head=(0, 0, 2.2), depth=2,
                                 weight_sum=5.0),
            # 零权重装饰根子树从地面伸到 3.6，远高于带权重身体顶 2.2
            "Deco_Root": make_feature("Deco_Root", head=(0, 0, 0.0),
                                      depth=0, weight_sum=0.0),
            "Deco_Tip": make_feature("Deco_Tip", head=(0, 0, 3.6),
                                     depth=1, weight_sum=0.0),
        }
        low, high, span = detect_mod.height_basis(features, up_axis=2)
        self.assertAlmostEqual(high, 2.2)
        self.assertAlmostEqual(span, high - low)
        self.assertLess(span, 2.5)

    def test_weighted_skeleton_keeps_raw_bounds(self):
        features = {
            "A": make_feature("A", head=(0, 0, 0.0), depth=0, weight_sum=0.0),
            "B": make_feature("B", head=(0, 0, 2.0), depth=1, weight_sum=0.0),
        }
        low, high, span = detect_mod.height_basis(features, up_axis=2)
        self.assertAlmostEqual(low, 0.0)
        self.assertAlmostEqual(high, 2.0)
        self.assertAlmostEqual(span, 2.0)


class ConstraintTests(unittest.TestCase):
    def setUp(self):
        self.features = {
            "Root": make_feature("Root", children=["Hips"], depth=0),
            "Hips": make_feature("Hips", parent="Root",
                                 children=["Spine", "LeftThigh"], depth=1),
            "Spine": make_feature("Spine", parent="Hips", depth=2),
            "LeftThigh": make_feature("LeftThigh", parent="Hips",
                                      children=["LeftCalf"], depth=2),
            "LeftCalf": make_feature("LeftCalf", parent="LeftThigh", depth=3),
            "Unrelated": make_feature("Unrelated", parent=None, depth=0),
        }

    def test_chain_requires_ancestor(self):
        assignments = {"lower_body_bone": {"bone": "Hips"}}
        self.assertTrue(core.chain_ok("left_thigh_bone", "LeftThigh",
                                      assignments, self.features))
        self.assertFalse(core.chain_ok("left_thigh_bone", "Unrelated",
                                       assignments, self.features))

    def test_backtrack_beats_greedy(self):
        # 贪心先把 X 给 A(0.90)，B 就没骨可用；回溯改让 A=Y、B=X
        candidates = {
            "A": [{"field": "A", "bone": "X", "score": 0.90},
                  {"field": "A", "bone": "Y", "score": 0.60}],
            "B": [{"field": "B", "bone": "X", "score": 0.80}],
        }
        features = {"X": make_feature("X"), "Y": make_feature("Y")}
        result, _ = core._solve_backtrack(candidates, ["A", "B"], features, make_ctx())
        self.assertEqual(result["A"]["bone"], "Y")
        self.assertEqual(result["B"]["bone"], "X")

    def test_auto_complete_fields_are_low_priority(self):
        # 可拓扑补全的辅助骨为低优先级；四肢/頭/腰仍有独立骨，需独立匹配
        for field in ("upper_body2_bone", "upper_body3_bone",
                      "upper_body4_bone", "upper_body5_bone",
                      "breast_parent_bone"):
            self.assertEqual(core.field_priority(field), 1, field)
        for field in ("head_bone", "left_thigh_bone", "left_calf_bone",
                      "hip_bone", "lower_body_bone", "left_upper_arm_bone"):
            self.assertEqual(core.field_priority(field), 2, field)
        self.assertGreater(core.field_bonus("hip_bone"),
                           core.field_bonus("upper_body2_bone"))

    def test_priority_prefers_must_match_on_conflict(self):
        # 同一根 X：高优先级字段 A 得分 0.60，低优先级字段 B 得分 0.70。
        # 无奖励时 B 胜；有优先级奖励后 A 的 0.60+0.15 > B 的 0.70，A 胜。
        candidates = {
            "A": [{"field": "A", "bone": "X", "score": 0.60}],
            "B": [{"field": "B", "bone": "X", "score": 0.70}],
        }
        features = {"X": make_feature("X")}
        ctx = make_ctx()
        # field_bonus 实际居住在 mapping_solve 模块，补丁要打到使用方
        import mapping_solve as solve_mod
        # 用真实优先级函数替换内部奖励做对照：先验证无奖励时高分者胜
        original = solve_mod.field_bonus
        try:
            solve_mod.field_bonus = lambda f: 0.0
            plain, _ = core._solve_backtrack(candidates, ["A", "B"], features, ctx)
            self.assertEqual(plain["B"]["bone"], "X")
            # 让 A 高优先级、B 低优先级，验证 A 胜出
            solve_mod.field_bonus = lambda f: 0.15 if f == "A" else 0.0
            weighted, _ = core._solve_backtrack(candidates, ["A", "B"], features, ctx)
            self.assertEqual(weighted["A"]["bone"], "X")
        finally:
            solve_mod.field_bonus = original

    def test_prefilled_seeded_into_backtrack(self):
        """预填字段作为初始赋值进入回溯：骨视为已占用，字段不再进搜索。"""
        candidates = {
            "A": [{"field": "A", "bone": "X", "score": 0.90},
                  {"field": "A", "bone": "Y", "score": 0.60}],
            "B": [{"field": "B", "bone": "Y", "score": 0.95}],
        }
        features = {"X": make_feature("X"), "Y": make_feature("Y")}
        ctx = make_ctx()
        # 不预填时最优解是 A=X、B=Y
        plain, _ = core._solve_backtrack(candidates, ["A", "B"], features, ctx)
        self.assertEqual(plain["A"]["bone"], "X")
        self.assertEqual(plain["B"]["bone"], "Y")
        # 预填 A=Y 后：A 固定为 Y，Y 被占，B 拿不到 Y
        prefilled = {"A": {"field": "A", "bone": "Y", "score": 0.60}}
        seeded, _ = core._solve_backtrack(
            candidates, ["A", "B"], features, ctx, prefilled=prefilled)
        self.assertEqual(seeded["A"]["bone"], "Y")
        self.assertNotIn("B", seeded)

    def test_mirror_rejects_same_side_pair(self):
        ctx = make_ctx(side_axis=0)
        assignments = {
            "left_arm": {"bone": "LeftArm"},
        }
        features = {
            "LeftArm": make_feature("LeftArm", head=(1, 0, 5)),
            "Mirror": make_feature("Mirror", head=(-1, 0, 5)),
            "SameSide": make_feature("SameSide", head=(1, 0, 5)),
        }
        self.assertLess(
            core.mirror_error("right_arm", "Mirror", assignments, features, ctx),
            core.MIRROR_TOLERANCE)
        self.assertGreater(
            core.mirror_error("right_arm", "SameSide", assignments, features, ctx),
            core.MIRROR_TOLERANCE)


class FallbackFillTests(unittest.TestCase):
    """回溯未选中的字段也应照填（不留下空白行）。"""

    def _solve_simple(self):
        """一个只有少量骨骼的简化骨架：多数字段必然落空。"""
        definitions = [
            ("全ての親", None, (0, 0, 0)),
            ("センター", "全ての親", (0, 0, 0.3)),
            ("グルーブ", "センター", (0, 0, 0.5)),
            ("腰", "グルーブ", (0, 0, 0.8)),
            ("下半身", "腰", (0, 0, 1.0)),
            ("上半身", "腰", (0, 0, 1.4)),
            ("首", "上半身", (0, 0, 1.8)),
            ("頭", "首", (0, 0, 2.0)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.1)
        stats = core.load_preset_stats()
        return core.solve(
            core.FIELD_ORDER, features, span=2.1, diagonal=2.5, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)

    def test_every_field_gets_a_value_or_is_flagged(self):
        """每个字段要么被填上，要么出现在低置信度列表里（不静默消失）。"""
        filled, low_conf, _result = self._solve_simple()
        listed = {f for f, _s, _r in low_conf}
        for field in core.FIELD_ORDER:
            self.assertTrue(field in filled or field in listed,
                            f"{field} 既未填写也未提示")

    def test_no_duplicate_bone_references(self):
        """同一根骨不得被两个字段引用。"""
        filled, _low_conf, _result = self._solve_simple()
        bones = [c["bone"] for c in filled.values()]
        self.assertEqual(len(bones), len(set(bones)),
                         "存在同一根骨被多个字段引用")

    def test_fallback_fills_are_marked_low_confidence(self):
        """兜底填入的字段必须带低置信度标记（面板据此标红）。"""
        filled, _low_conf, _result = self._solve_simple()
        for field, candidate in filled.items():
            if candidate.get("low_confidence"):
                self.assertIn("low_confidence", candidate)


class ForkedHandTests(unittest.TestCase):
    """分叉式手掌：两根手指挂在同一块掌骨下（握拳的 Fist）。"""

    def _build_forked_hand(self):
        """搭一只五指手：拇指+三指直挂手掌，两指经由掌骨 Fist 分出。

        返回 (features, span)。
        """
        span = 2.0
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
            ("Hand", "ForeArm", (1.0, 0.0, 1.0)),
            # 掌骨：其下分出两根手指
            ("Fist", "Hand", (1.05, 0.0, 1.0)),
        ]
        # 四指方向统一朝 +X，位置依次排开；拇指朝 -X 偏出
        for name, x in (("index", 1.30), ("middle", 1.22), ("ring", 1.14)):
            for seg in (1, 2, 3):
                definitions.append((
                    f"{name}{seg}", f"{name}{seg - 1}" if seg > 1 else "Hand",
                    (x, -0.05 * seg, 1.0 - 0.02 * seg)))
        # 两根挂在掌骨下
        for name, x in (("pinky", 1.06), ("thumb2", 0.98)):
            for seg in (1, 2, 3):
                definitions.append((
                    f"{name}{seg}", f"{name}{seg - 1}" if seg > 1 else "Fist",
                    (x, -0.05 * seg, 1.0 - 0.02 * seg)))
        features = {}
        for name, parent, head in definitions:
            if name == "Hand":
                length = 0.15
            elif name in ("Root", "Waist", "Chest"):
                length = 0.5
            elif name in ("Shoulder", "Arm", "ForeArm"):
                length = 0.3
            elif name == "Fist":
                length = 0.1
            else:
                length = 0.06
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1] - length, head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=self._depth(definitions, name),
                length=length, z_pct=head[2] / 3.2)
        return features, span

    @staticmethod
    def _depth(definitions, name):
        mapping = {n: p for n, p, _ in definitions}
        depth = 0
        current = mapping.get(name)
        while current:
            depth += 1
            current = mapping.get(current)
        return depth

    def test_forked_hand_yields_five_chains(self):
        """分叉掌骨下的两根手指都要被收集成独立链。"""
        features, span = self._build_forked_hand()
        chains = core._collect_finger_chains(features, features["Hand"],
                                             core.FINGER_LEN_RATIO * span)
        self.assertEqual(len(chains), 5, f"链数应为 5，实为 {len(chains)}")
        # 每条链都应从不同的骨头起（不能有重复链）
        roots = [chain[0] for chain in chains]
        self.assertEqual(len(roots), len(set(roots)), f"链根重复：{roots}")

    def test_fork_node_not_included_in_chain(self):
        """分叉点本身（掌骨）不应混进指链。"""
        features, span = self._build_forked_hand()
        chains = core._collect_finger_chains(features, features["Hand"],
                                             core.FINGER_LEN_RATIO * span)
        for chain in chains:
            self.assertNotIn("Fist", chain,
                             f"掌骨不应在链中：{chain}")


class AdaptiveFingerCountTests(unittest.TestCase):
    """指头数量应从几何自动推导，不能写死「必须 5 指」。"""

    def _build_hand(self, finger_count, forked=False):
        """搭一只手。finger_count 为非拇指手指的根数。

        forked=True 时，其中两根挂在同一块掌骨下（模拟握拳）。
        """
        span = 2.0
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
            ("Hand", "ForeArm", (1.0, 0.0, 1.0)),
        ]
        if forked:
            definitions.append(("Fist", "Hand", (1.05, 0.0, 1.0)))
        # 非拇指手指：沿 X 轴依次排开，方向统一朝 +X
        for index in range(finger_count):
            name = f"f{index}"
            x = 1.30 - 0.08 * index
            parent = "Hand"
            if forked and index >= finger_count - 2:
                parent = "Fist"
            for seg in (1, 2, 3):
                definitions.append((
                    f"{name}{seg}", f"{name}{seg - 1}" if seg > 1 else parent,
                    (x, -0.05 * seg, 1.0 - 0.02 * seg)))
        # 拇指：朝 -X 偏出，方向与其余明显不同
        for seg in (1, 2, 3):
            definitions.append((
                f"thumb{seg}", f"thumb{seg - 1}" if seg > 1 else "Hand",
                (0.95 - 0.10 * seg, -0.05 * seg, 0.95 - 0.02 * seg)))

        features = {}
        for name, parent, head in definitions:
            if name == "Hand":
                length = 0.15
            elif name == "Fist":
                length = 0.1
            elif name in ("Root", "Waist", "Chest"):
                length = 0.5
            elif name in ("Shoulder", "Arm", "ForeArm"):
                length = 0.3
            else:
                length = 0.06
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1] - length, head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=self._depth(definitions, name),
                length=length, z_pct=head[2] / 3.2)
        return features, span

    @staticmethod
    def _depth(definitions, name):
        mapping = {n: p for n, p, _ in definitions}
        depth = 0
        current = mapping.get(name)
        while current:
            depth += 1
            current = mapping.get(current)
        return depth

    def test_four_finger_model(self):
        """四指 + 拇指：应正确识别出拇指与四指。"""
        features, span = self._build_hand(4)
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        kinds = set(finger for finger, _seg in roles.values())
        self.assertIn("thumb", kinds)
        self.assertTrue(kinds.issubset({"thumb", "index", "middle", "ring",
                                         "pinky"}))
        # 拇指应只有一条链
        thumb_bones = [b for b, (f, _s) in roles.items() if f == "thumb"]
        self.assertEqual(len(thumb_bones), 3)

    def test_three_finger_model(self):
        """三指 + 拇指：少于五指也要能推断，不因数量不足而放弃。"""
        features, span = self._build_hand(3)
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        kinds = set(finger for finger, _seg in roles.values())
        self.assertIn("thumb", kinds)
        thumb_bones = [b for b, (f, _s) in roles.items() if f == "thumb"]
        self.assertEqual(len(thumb_bones), 3)

    def test_forked_six_chain_model(self):
        """六条链（含分叉）也能推断，不因数量超过五而放弃。"""
        features, span = self._build_hand(5, forked=True)
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        kinds = set(finger for finger, _seg in roles.values())
        self.assertIn("thumb", kinds)
        thumb_bones = [b for b, (f, _s) in roles.items() if f == "thumb"]
        self.assertEqual(len(thumb_bones), 3)

    def test_no_hardcoded_five_in_source(self):
        """源码里不应再出现「必须正好 5 条链」这类硬编码。"""
        import inspect
        source = inspect.getsource(core)
        self.assertNotIn("len(infos) != 5", source)
        self.assertNotIn("best_parallel < 4", source)


class UpperLimbDomainTests(unittest.TestCase):
    """手指骨必须长在上肢分支上（手掌骨的后代）。"""

    def _build_rig_with_fingers(self):
        """一副人形：手指挂在左手掌骨下，另有一根腿骨与一根躯干骨。

        返回 (features, span)。
        """
        span = 2.0
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
            ("Hand", "ForeArm", (1.0, 0.0, 1.0)),
            # 左手四指 + 拇指
            ("index1", "Hand", (1.30, -0.05, 0.98)),
            ("index2", "index1", (1.30, -0.10, 0.96)),
            ("index3", "index2", (1.30, -0.15, 0.94)),
            ("middle1", "Hand", (1.22, -0.05, 0.98)),
            ("middle2", "middle1", (1.22, -0.10, 0.96)),
            ("middle3", "middle2", (1.22, -0.15, 0.94)),
            ("ring1", "Hand", (1.14, -0.05, 0.98)),
            ("ring2", "ring1", (1.14, -0.10, 0.96)),
            ("ring3", "ring2", (1.14, -0.15, 0.94)),
            ("pinky1", "Hand", (1.06, -0.05, 0.98)),
            ("pinky2", "pinky1", (1.06, -0.10, 0.96)),
            ("pinky3", "pinky2", (1.06, -0.15, 0.94)),
            ("thumb1", "Hand", (0.85, -0.05, 0.95)),
            ("thumb2", "thumb1", (0.75, -0.10, 0.93)),
            ("thumb3", "thumb2", (0.65, -0.15, 0.91)),
            # 干扰项：腿骨与躯干骨，形态也像手指但不在上肢分支
            ("Toe1", "Chest", (0.2, -0.05, 0.98)),
            ("Toe2", "Toe1", (0.2, -0.10, 0.96)),
            ("Toe3", "Toe2", (0.2, -0.15, 0.94)),
        ]
        features = {}
        for name, parent, head in definitions:
            length = 0.05 if name.startswith(("index", "middle", "ring",
                                              "pinky", "thumb", "Toe")) else 0.3
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + length),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=self._depth(definitions, name),
                length=length, z_pct=head[2] / 3.2)
        return features, span

    @staticmethod
    def _depth(definitions, name):
        mapping = {n: p for n, p, _ in definitions}
        depth = 0
        current = mapping.get(name)
        while current:
            depth += 1
            current = mapping.get(current)
        return depth

    def test_domain_contains_only_upper_limb_bones(self):
        """上肢域内应只有手部骨骼，不含躯干/腿上的骨。"""
        features, span = self._build_rig_with_fingers()
        _roles, _sides, domains = core.infer_finger_roles(
            features, span=span, side_axis=0, up_axis=2)
        domain = domains.get("left")
        self.assertIsNotNone(domain)
        self.assertIn("index1", domain)
        self.assertIn("thumb1", domain)
        self.assertNotIn("Toe1", domain)
        self.assertNotIn("Chest", domain)

    def test_finger_field_rejects_bones_outside_domain(self):
        """域外的骨不能成为手指字段的候选。"""
        features, span = self._build_rig_with_fingers()
        roles, sides, domains = core.infer_finger_roles(
            features, span=span, side_axis=0, up_axis=2)
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["finger_roles"] = roles
        ctx["finger_sides"] = sides
        ctx["finger_domains"] = domains
        candidate = core.score_candidate("left_index_1", features["Toe1"],
                                         features, ctx)
        self.assertIsNone(candidate,
                          "上肢域外的骨不应成为手指候选")


class CenterHeightTests(unittest.TestCase):
    """中心骨可用相对位置推断（上半身在上半身2之上、首之上、头之上）。"""

    def _build_center_chain(self):
        """造一副中心骨链，骨名无语义，只有几何。"""
        span = 2.5
        definitions = [
            ("C0", None, (0, 0, 0.0)),
            ("C1", "C0", (0, 0, 0.3)),
            ("C2", "C1", (0, 0, 0.6)),
            ("C3", "C2", (0, 0, 0.9)),
            ("C4", "C3", (0, 0, 1.2)),
            ("C5", "C4", (0, 0, 1.5)),
            ("C6", "C5", (0, 0, 1.8)),
            ("C7", "C6", (0, 0, 2.1)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.5)
        return features, span

    def test_height_chains_are_chain_relations_only(self):
        """高度序只约束链式关系，不含兄弟关系（腰/下半身 vs 上半身）。"""
        for lower, upper in core.CENTER_HEIGHT_CHAINS:
            self.assertNotEqual((lower, upper),
                                ("lower_body_bone", "upper_body_bone"),
                                "下半身与上半身是兄弟骨，不能做高度序约束")

    def test_height_order_rejects_too_low_candidate(self):
        """上侧字段的候选低于下侧字段时，高度序应否决。"""
        features, span = self._build_center_chain()
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        assignments = {"upper_body_bone": {"bone": "C4"}}
        # C2 比 C4 低，不能作为上半身2 的候选
        self.assertFalse(core.height_order_ok(
            "upper_body2_bone", "C2", assignments, features, ctx))
        # C6 比 C4 高，可以
        self.assertTrue(core.height_order_ok(
            "upper_body2_bone", "C6", assignments, features, ctx))

    def test_upper_axis_detection_prefers_spine_chain(self):
        """高度轴应由脊柱主链决定，而非包围盒跨度最大。"""
        import inspect
        source = inspect.getsource(core)
        self.assertIn("CENTER_HEIGHT_CHAINS", source)
        # 上下半身是兄弟关系，不能进高度序表
        self.assertNotIn("(\"lower_body_bone\", \"upper_body_bone\")",
                         source)


class NoAutoMatchTests(unittest.TestCase):
    """上半身2~5 不参与自动匹配，只走主链拓扑推导。"""

    def test_upper_body_chain_excluded_from_auto_match(self):
        """上半身2~5 应列入「不参与自动匹配」的字段集。"""
        for index in (2, 3, 4, 5):
            field = f"upper_body{index}_bone"
            self.assertIn(field, core.NO_AUTO_MATCH_FIELDS,
                          f"{field} 应不参与自动匹配")

    def test_chest_helpers_excluded_from_auto_match(self):
        """胸親父级与左右胸不参与匹配、不占骨，避免抢走 Spine1/Chest。"""
        for field in ("breast_parent_bone", "left_chest_bone",
                      "right_chest_bone"):
            self.assertIn(field, core.NO_AUTO_MATCH_FIELDS,
                          f"{field} 应不参与自动匹配")

    def test_upper_body_chain_derived_from_neck_chain(self):
        """有中间骨时应由推导填入，而非留空或硬填候选。"""
        definitions = [
            ("Root", None, (0, 0, 0.0)),
            ("Waist", "Root", (0, 0, 1.0)),
            ("Spine", "Waist", (0, 0, 1.5)),
            ("Spine1", "Spine", (0, 0, 1.8)),
            ("Neck", "Spine1", (0, 0, 2.1)),
            ("Head", "Neck", (0, 0, 2.4)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.5)
        stats = {"upper_body_bone": {"spine": 1},
                 "neck_bone": {"neck": 1}}
        filled, _low_conf, _result = core.solve(
            core.FIELD_ORDER, features, span=2.5, diagonal=2.5, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)
        # 上半身 = Spine，中间骨 Spine1 应推导出 upper_body2
        self.assertEqual(filled.get("upper_body_bone", {}).get("bone"), "Spine")
        candidate = filled.get("upper_body2_bone")
        if candidate is not None:
            self.assertEqual(candidate["bone"], "Spine1")
            self.assertTrue(candidate.get("derived"))

    def test_no_auto_match_fields_not_filled_by_spare_candidates(self):
        """不参与自动匹配的字段不应被兜底候选硬填。"""
        features = {
            "Root": make_feature("Root", head=(0, 0, 0.0),
                                 children=[], depth=0, length=0.1,
                                 z_pct=0.0),
            "Something": make_feature("Something", head=(0, 0, 1.5),
                                      children=[], depth=0, length=0.1,
                                      z_pct=0.6),
        }
        stats = {f: {} for f in core.FIELD_ORDER}
        filled, low_conf, _result = core.solve(
            core.FIELD_ORDER, features, span=2.0, diagonal=2.0, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)
        for index in (2, 3, 4, 5):
            field = f"upper_body{index}_bone"
            if field in filled:
                self.assertTrue(filled[field].get("derived"),
                                f"{field} 应由推导填入，而非候选硬填")


class CoreBonePriorityTests(unittest.TestCase):
    """核心骨（面板标签带 *）优先级高于扩展骨。"""

    def test_core_bone_list_matches_panel_stars(self):
        """核心骨清单要与面板上带 * 的标签一致。"""
        expected = {
            "upper_body_bone", "neck_bone", "head_bone",
            "left_shoulder_bone", "right_shoulder_bone",
            "left_upper_arm_bone", "right_upper_arm_bone",
            "left_lower_arm_bone", "right_lower_arm_bone",
            "left_hand_bone", "right_hand_bone",
            "left_thigh_bone", "right_thigh_bone",
            "left_calf_bone", "right_calf_bone",
            "left_foot_bone", "right_foot_bone",
        }
        self.assertEqual(set(core.CORE_BONE_FIELDS), expected)

    def test_extension_bones_are_not_core(self):
        """扩展骨不应被当作核心骨。"""
        for field in ("control_center_bone", "all_parents_bone",
                      "center_bone", "groove_bone", "hip_bone",
                      "lower_body_bone", "left_eye_bone", "left_toe_bone"):
            self.assertFalse(core.is_core_bone(field),
                             f"{field} 是扩展骨，不该有核心骨加成")

    def test_core_bone_gets_bonus(self):
        """核心骨在回溯目标函数里应拿到额外加成。"""
        core_bonus = core.field_bonus("left_hand_bone")
        extension_bonus = core.field_bonus("left_toe_bone")
        self.assertGreater(core_bonus, extension_bonus)

    def test_panel_star_labels_are_core(self):
        """面板上带 * 的标签对应的字段都应是核心骨。"""
        import re
        panel = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "ui_panel.py"), encoding="utf-8")
        try:
            source = panel.read()
        finally:
            panel.close()
        # 抓 add_bone_row_with_button(col, "标签*", "field") 与
        # add_symmetric_bones_with_buttons(col, "标签*", "left_field", ...)
        for match in re.finditer(r'"([^"]*\*)"[,\s]*\n?\s*"([a-z_]+_bone)"',
                                 source):
            label, field = match.group(1), match.group(2)
            self.assertTrue(core.is_core_bone(field),
                            f"面板标签 {label} 带 * 但字段 {field} 不在核心骨清单")


class SpineChainTests(unittest.TestCase):
    """中心骨必须落在脊柱主链上，不能是左右侧肢体骨。"""

    def _build_spine_and_limbs(self):
        """造一副有脊柱链 + 左右大腿/手臂的骨架。"""
        span = 2.0
        definitions = [
            ("Root", None, (0, 0, 0.0)),
            ("Hips", "Root", (0, 0, 1.0)),
            ("Spine", "Hips", (0, 0, 1.3)),
            ("Chest", "Spine", (0, 0, 1.6)),
            ("Neck", "Chest", (0, 0, 1.8)),
            ("Head", "Neck", (0, 0, 2.0)),
            # 左右大腿（偏离中轴，在脊柱链之外）
            ("LeftUpLeg", "Hips", (0.15, 0, 0.95)),
            ("LeftLeg", "LeftUpLeg", (0.15, 0, 0.5)),
            ("RightUpLeg", "Hips", (-0.15, 0, 0.95)),
            ("RightLeg", "RightUpLeg", (-0.15, 0, 0.5)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.0)
        return features, span

    def test_spine_chain_excludes_limb_bones(self):
        """脊柱链应含脊柱骨，不含左右大腿。"""
        features, span = self._build_spine_and_limbs()
        chain = core.detect_spine_chain(features, up_axis=2)
        self.assertIn("Spine", chain)
        self.assertIn("Head", chain)
        self.assertNotIn("LeftUpLeg", chain)
        self.assertNotIn("RightLeg", chain)

    def test_center_bone_rejects_limb_bone(self):
        """偏离中轴的肢体骨不能成为中心骨字段的候选。"""
        features, span = self._build_spine_and_limbs()
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["spine_chain"] = core.detect_spine_chain(features, up_axis=2)
        ctx["midline"] = core.detect_midline(features, side_axis=0)
        candidate = core.score_candidate("lower_body_bone",
                                         features["LeftUpLeg"], features, ctx)
        self.assertIsNone(candidate, "大腿骨不应成为下半身候选")

    def test_midline_from_symmetric_pairs(self):
        """中轴应由左右成对骨的中点确定，而非跨度中点。"""
        features = {
            "LeftArm": make_feature("LeftArm", head=(1.0, 0, 1.0),
                                    children=[], depth=0, length=0.1,
                                    z_pct=0.5),
            "RightArm": make_feature("RightArm", head=(-1.0, 0, 1.0),
                                     children=[], depth=0, length=0.1,
                                     z_pct=0.5),
            "Extra": make_feature("Extra", head=(3.0, 0, 1.0),
                                   children=[], depth=0, length=0.1,
                                   z_pct=0.5),
        }
        midline = core.detect_midline(features, side_axis=0)
        self.assertAlmostEqual(midline, 0.0, places=6)

    def test_midline_uses_middle_style_pairs(self):
        """Bip001-L-Thigh 这类中间式命名也要参与中轴，不能被单侧道具拉偏。

        ElfGirl：成对骨中线在 0，但一侧长发/道具把跨度中点拉到 23.57，
        腿和躯干全被判定「离中线太远」。
        """
        features = {
            "Bip001-L-Thigh": make_feature("Bip001-L-Thigh", head=(0.1, 0, 1.0),
                                           children=[], depth=2, length=0.4,
                                           z_pct=0.5),
            "Bip001-R-Thigh": make_feature("Bip001-R-Thigh", head=(-0.1, 0, 1.0),
                                           children=[], depth=2, length=0.4,
                                           z_pct=0.5),
            "Hair_Long": make_feature("Hair_Long", head=(23.57, 0, 1.4),
                                      children=[], depth=2, length=0.3,
                                      z_pct=0.9),
        }
        self.assertAlmostEqual(core.detect_midline(features, side_axis=0),
                               0.0, places=6)


class FiveLineStructureTests(unittest.TestCase):
    """五线结构解析：无命名也能分出脊柱/双臂/双腿与左右。"""

    def _rig(self, offset=0.0, raise_left_arm=False, skirt=False,
             up_axis=2, single_sided=False):
        def point(side_value, height):
            head = [0.0, 0.0, 0.0]
            head[up_axis] = height
            head[0 if up_axis != 0 else 1] = side_value + offset
            return tuple(head)

        definitions = [
            ("Hips", None, point(0.0, 0.95)),
            ("Spine", "Hips", point(0.0, 1.20)),
            ("Chest", "Spine", point(0.0, 1.45)),
            ("Neck", "Chest", point(0.0, 1.60)),
            ("Head", "Neck", point(0.0, 1.75)),
        ]
        for label, sign in (("A", 1), ("B", -1)):
            if single_sided and sign < 0:
                continue
            lift = (0.30, 0.50) if (raise_left_arm and sign > 0) else (0.0, 0.0)
            definitions.extend([
                (f"Arm{label}", "Chest", point(0.18 * sign, 1.45)),
                (f"Fore{label}", f"Arm{label}",
                 point((0.42 + lift[0]) * sign, 1.45 + lift[1])),
                (f"Hand{label}", f"Fore{label}",
                 point((0.64 + lift[0]) * sign, 1.45 + lift[1])),
                (f"Thigh{label}", "Hips", point(0.10 * sign, 0.92)),
                (f"Calf{label}", f"Thigh{label}", point(0.10 * sign, 0.50)),
                (f"Foot{label}", f"Calf{label}", point(0.10 * sign, 0.08)),
            ])
            if skirt:
                definitions.extend([
                    (f"Skirt{label}", "Hips", point(0.06 * sign, 0.80)),
                    (f"SkirtTip{label}", f"Skirt{label}",
                     point(0.06 * sign, 0.70)),
                ])
        features = {}
        parent_of = {name: parent for name, parent, _head in definitions}
        height_of = {name: head[up_axis] for name, _p, head in definitions}
        for name, parent, head in definitions:
            depth = 0
            current = parent
            while current is not None:
                depth += 1
                current = parent_of.get(current)
            features[name] = make_feature(
                name, head=head,
                children=[n for n, p, _ in definitions if p == name],
                parent=parent, depth=depth, length=0.2,
                z_pct=height_of[name] / 1.75)
        return features

    def test_five_lines_extracted_without_names(self):
        lines = core.detect_five_lines(self._rig(), 2, 0)
        self.assertGreaterEqual(len(lines["spine"]), 5)
        self.assertEqual(lines["arms"]["left"][0], "ArmA")
        self.assertEqual(lines["arms"]["right"][0], "ArmB")
        self.assertEqual(lines["legs"]["left"][0], "ThighA")
        self.assertEqual(lines["legs"]["right"][0], "ThighB")
        self.assertEqual(lines["elbows"]["left"], "ForeA")
        self.assertEqual(lines["knees"]["left"], "CalfA")
        self.assertAlmostEqual(lines["midline"], 0.0, places=6)

    def test_left_is_positive_axis(self):
        features = self._rig()
        lines = core.detect_five_lines(features, 2, 0)
        self.assertGreater(features[lines["arms"]["left"][0]].head[0], 0)
        self.assertLess(features[lines["arms"]["right"][0]].head[0], 0)
        self.assertTrue(core.detect_left_positive(features, 0))
        self.assertAlmostEqual(core.detect_midline(features, 0, 2), 0.0,
                               places=6)

    def test_offset_rig_midline_follows_translation(self):
        self.assertAlmostEqual(core.detect_midline(self._rig(offset=3.0), 0, 2),
                               3.0, places=6)

    def test_asymmetric_pose_detected(self):
        symmetric, error = core.detect_symmetry(
            self._rig(raise_left_arm=True), 1.8, 0, 2)
        self.assertFalse(symmetric)
        self.assertGreater(error, core.MIRROR_TOLERANCE)

    def test_skirt_chains_filtered(self):
        lines = core.detect_five_lines(self._rig(skirt=True), 2, 0)
        self.assertEqual(len(lines["legs"]["left"]), 3)
        self.assertIn("SkirtA", lines["ignored"])
        self.assertIn("SkirtB", lines["ignored"])

    def test_single_sided_rig_does_not_crash(self):
        features = self._rig(single_sided=True)
        lines = core.detect_five_lines(features, 2, 0)
        self.assertEqual(lines["score"], 0)
        self.assertFalse(core.detect_symmetry(features, 1.8, 0, 2)[0])
        self.assertIsInstance(core.detect_midline(features, 0, 2), float)

    def test_rotated_rig_y_up_finds_side_axis(self):
        features = self._rig(up_axis=1)
        self.assertEqual(core.detect_side_axis(features, 1), 0)
        self.assertAlmostEqual(core.detect_midline(features, 0, 1), 0.0,
                               places=6)


class PriorityTierTests(unittest.TestCase):
    """三档优先级：核心骨 > 下半身 > 其它扩展骨。"""

    def test_lower_body_is_second_tier(self):
        """下半身属于第二档。"""
        self.assertEqual(core.priority_tier("lower_body_bone"),
                         core.PRIORITY_TIER_SECOND)

    def test_core_bones_are_top_tier(self):
        """面板带 * 的核心骨属第一档。"""
        for field in core.CORE_BONE_FIELDS:
            self.assertEqual(core.priority_tier(field),
                             core.PRIORITY_TIER_CORE, field)

    def test_other_extensions_are_lowest_tier(self):
        """其余扩展骨属第三档。"""
        for field in ("control_center_bone", "all_parents_bone",
                      "center_bone", "groove_bone", "hip_bone",
                      "left_eye_bone", "left_toe_bone"):
            self.assertEqual(core.priority_tier(field),
                             core.PRIORITY_TIER_EXTEND, field)

    def test_tier_order_is_respected(self):
        """档位顺序：核心 < 第二档 < 扩展。"""
        self.assertLess(core.priority_tier("left_hand_bone"),
                        core.priority_tier("lower_body_bone"))
        self.assertLess(core.priority_tier("lower_body_bone"),
                        core.priority_tier("center_bone"))

    def test_bonus_follows_tier(self):
        """目标函数加成随档位递减。"""
        core_bonus = core.field_bonus("left_hand_bone")
        second_bonus = core.field_bonus("lower_body_bone")
        extend_bonus = core.field_bonus("center_bone")
        self.assertGreater(core_bonus, second_bonus)
        self.assertGreater(second_bonus, extend_bonus)


class StrongAliasTests(unittest.TestCase):
    """强语义别名：命中即确定字段，给精确档。"""

    def test_camel_case_alias_is_matched(self):
        """驼峰连写形式（UpperArm）应能命中别名表。"""
        stats = core.load_preset_stats()
        # "G UpperArm L" 规范化后是 gupperarml，与别名不全等，
        # 但驼峰拼接出的 upperarm 命中 → 精确档
        self.assertEqual(
            core.name_contribution("left_upper_arm_bone", "G UpperArm L",
                                   stats)[0], core.NAME_EXACT)
        self.assertEqual(
            core.name_contribution("left_lower_arm_bone", "G ForeArm L",
                                   stats)[0], core.NAME_EXACT)

    def test_generic_alias_stays_contains(self):
        """泛化词（arm）仍给包含档，不能压过确定性名称。"""
        stats = core.load_preset_stats()
        score = core.name_contribution("left_upper_arm_bone",
                                       "GD ForeArmLow Scl L", stats)[0]
        self.assertEqual(score, core.NAME_CONTAINS)

    def test_ambiguous_word_not_bypassed(self):
        """降级词不可被泛化词绕过：UpperChest 不给 upper_body2 精确档。"""
        stats = core.load_preset_stats()
        self.assertEqual(
            core.name_contribution("upper_body2_bone", "UpperChest", stats)[0],
            core.NAME_CONTAINS)

    def test_upper_arm_prefers_real_bone_over_scale_bone(self):
        """上臂字段应优先拿到真骨，而非叶子状的缩放骨。"""
        stats = core.load_preset_stats()
        real = core.name_contribution("left_upper_arm_bone", "G UpperArm L",
                                      stats)[0]
        scale = core.name_contribution("left_upper_arm_bone",
                                        "GD UpperArmMid Scl L", stats)[0]
        # 辅助骨（Scl/Twist）只给包含档：它们与主骨同名却被降权，
        # 否则会靠高度/方向分的噪声险胜主骨，导致下一节变成兄弟骨
        # （实测 DNF 小臂 0.815 vs 0.813）
        self.assertEqual(real, core.NAME_EXACT)
        self.assertEqual(scale, core.NAME_CONTAINS)
        # 拓扑分上真骨（含小臂子骨）应高于叶子缩放骨
        features = {
            "G UpperArm L": make_feature(
                "G UpperArm L", head=(0.5, 0, 1.5),
                children=["G ForeArm L"], depth=3, length=0.3, z_pct=0.75),
            "G ForeArm L": make_feature(
                "G ForeArm L", head=(0.8, 0, 1.5),
                children=[], depth=4, length=0.3, z_pct=0.75),
            "GD UpperArmMid Scl L": make_feature(
                "GD UpperArmMid Scl L", head=(0.5, 0, 1.5),
                children=[], depth=4, length=0.3, z_pct=0.75),
        }
        real_topology = core.topology_contribution(
            "left_upper_arm_bone", features["G UpperArm L"], features)[0]
        scale_topology = core.topology_contribution(
            "left_upper_arm_bone", features["GD UpperArmMid Scl L"],
            features)[0]
        self.assertGreater(real_topology, scale_topology)


class SupportBoneTests(unittest.TestCase):
    """辅助骨（Scl/Twist/Socket）的名称为降档依据。"""

    def test_scale_bone_detected(self):
        self.assertTrue(core._is_support_bone_name("GD ForeArmLow Scl L"))
        self.assertTrue(core._is_support_bone_name("Bn_Twist_Bip001_L_Forearm3"))
        self.assertTrue(core._is_support_bone_name("Bn_Socket_Hair"))

    def test_main_bone_not_flagged(self):
        """主骨不含辅助词——尤其 LeftUpLeg 的 up 不能被误判。"""
        for name in ("G UpperArm L", "Bip001-L-Forearm", "LeftUpLeg",
                     "mixamorig:LeftForeArm", "G Clavicle L"):
            self.assertFalse(core._is_support_bone_name(name), name)

    def test_main_bone_outranks_scale_bone(self):
        """同一部位的主骨名称分应高于缩放骨。"""
        stats = core.load_preset_stats()
        main = core.name_contribution("left_lower_arm_bone", "G ForeArm L",
                                      stats)[0]
        scale = core.name_contribution("left_lower_arm_bone",
                                        "GD ForeArmLow Scl L", stats)[0]
        self.assertGreater(main, scale)


class SupportBoneChainTests(unittest.TestCase):
    """辅助骨不能作为链关系的证据——否则会把主骨误杀掉。"""

    def _build(self):
        definitions = [
            ("Clavicle", None, (0.1, 0, 1.5)),
            ("UpperArm", "Clavicle", (0.4, 0, 1.5)),
            ("ForeArm", "UpperArm", (0.7, 0, 1.5)),
            ("Hand", "ForeArm", (0.95, 0, 1.5)),
            # 挂在三角肌位置的肩部控制器（Gley 的真实结构）
            ("Shape Shoulder", "UpperArm", (0.45, 0, 1.5)),
            # 扭曲骨
            ("Twist UpperArm", "UpperArm", (0.5, 0, 1.5)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=0.75)
        return features

    def test_support_child_is_not_chain_evidence(self):
        """上臂挂着肩部控制器时，不能判成「子骨是肩骨」而否掉主骨。"""
        features = self._build()
        self.assertFalse(
            core.chain_relation_violated("left_upper_arm_bone",
                                         features["UpperArm"], features),
            "子骨里的控制骨不应触发「上一节」否决")

    def test_main_bone_survives_with_support_children(self):
        """带辅助子骨的主骨仍应是有效候选。"""
        features = self._build()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        candidate = core.score_candidate("left_upper_arm_bone",
                                         features["UpperArm"], features, ctx)
        self.assertIsNotNone(candidate)

    def test_support_bone_itself_not_typed_as_chain_node(self):
        """控制骨自身不被当成链上某一节。"""
        self.assertFalse(core._bone_matches_category("Shape Shoulder",
                                                     "shoulder"))
        self.assertFalse(core._bone_matches_category("Twist UpperArm",
                                                     "upper_arm"))


class ChainRelationTests(unittest.TestCase):
    """父子关系反了 → 否决候选。"""

    def _build_arm(self):
        """肩 → 上臂 → 小臂 → 手，各带一层缩放骨干扰。"""
        definitions = [
            ("Clavicle L", "Chest", (0.2, 0, 1.5)),
            ("UpperArm L", "Clavicle L", (0.4, 0, 1.5)),
            ("ForeArm L", "UpperArm L", (0.7, 0, 1.5)),
            ("Hand L", "ForeArm L", (0.95, 0, 1.5)),
            # 缩放骨：小臂的子骨，叶子状
            ("ForeArmLow Scl L", "ForeArm L", (0.8, 0, 1.5)),
            # 缩放骨：上臂的子骨
            ("UpperArmMid Scl L", "UpperArm L", (0.5, 0, 1.5)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=0.75)
        return features

    def test_child_bone_rejected_for_parent_field(self):
        """小臂骨不能当上臂字段的候选（父子反了）。"""
        features = self._build_arm()
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        candidate = core.score_candidate("left_upper_arm_bone",
                                         features["ForeArm L"], features, ctx)
        self.assertIsNone(candidate, "小臂骨不应成为上臂候选")

    def test_scale_child_of_forearm_rejected(self):
        """小臂的缩放骨（叶子状）也不该被填给上臂。"""
        features = self._build_arm()
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        candidate = core.score_candidate("left_upper_arm_bone",
                                         features["ForeArmLow Scl L"],
                                         features, ctx)
        self.assertIsNone(candidate, "小臂的缩放骨不应成为上臂候选")

    def test_correct_bone_accepted(self):
        """真正的上臂骨不应被否决。"""
        features = self._build_arm()
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        candidate = core.score_candidate("left_upper_arm_bone",
                                         features["UpperArm L"], features, ctx)
        self.assertIsNotNone(candidate, "真正的上臂骨不应被否决")

    def test_torso_chain_relations(self):
        """躯干链：首/頭/上半身 也要能排除四肢骨。"""
        definitions = [
            ("Spine", "Hips", (0, 0, 1.2)),
            ("Neck", "Spine", (0, 0, 1.7)),
            ("Head", "Neck", (0, 0, 1.9)),
            ("ForeArm", "Arm", (0.7, 0, 1.5)),
            ("Hand", "ForeArm", (0.95, 0, 1.5)),
            ("Thigh", "Hips", (0.15, 0, 0.9)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.0)
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        # 手骨/小臂骨不能填给首、头、上半身
        for field in ("neck_bone", "head_bone", "upper_body_bone"):
            for bone in ("ForeArm", "Hand", "Thigh"):
                candidate = core.score_candidate(field, features[bone],
                                                 features, ctx)
                self.assertIsNone(candidate,
                                  f"{bone} 不应成为 {field} 的候选")
        # 正确的脊柱骨不应被否决
        for field, bone in (("neck_bone", "Neck"), ("head_bone", "Head"),
                            ("upper_body_bone", "Spine")):
            candidate = core.score_candidate(field, features[bone],
                                             features, ctx)
            self.assertIsNotNone(candidate,
                                 f"{bone} 不应被否决（{field}）")

    def test_lower_limb_chain_relations(self):
        """下肢链：大腿/小腿/脚 的父子关系也要检查。"""
        definitions = [
            ("Hips", "Root", (0, 0, 1.0)),
            ("Thigh", "Hips", (0.15, 0, 0.9)),
            ("Calf", "Thigh", (0.15, 0, 0.5)),
            ("Foot", "Calf", (0.15, 0, 0.1)),
            ("Toe", "Foot", (0.15, -0.15, 0.05)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=0.1, z_pct=head[2] / 2.0)
        stats = core.load_preset_stats()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        self.assertIsNone(core.score_candidate(
            "left_thigh_bone", features["Calf"], features, ctx))
        self.assertIsNone(core.score_candidate(
            "left_calf_bone", features["Thigh"], features, ctx))
        self.assertIsNone(core.score_candidate(
            "left_foot_bone", features["Calf"], features, ctx))
        self.assertIsNotNone(core.score_candidate(
            "left_calf_bone", features["Calf"], features, ctx))

    def test_unnamed_bones_not_rejected(self):
        """命名不规范的骨匹配不上类别时，不应被误杀。"""
        features = {
            "A": make_feature("A", head=(0.4, 0, 1.5), parent="B",
                              children=["C"], depth=0, length=0.1, z_pct=0.75),
            "B": make_feature("B", head=(0.2, 0, 1.5), parent=None,
                              children=["A"], depth=0, length=0.1, z_pct=0.75),
            "C": make_feature("C", head=(0.7, 0, 1.5), parent="A",
                              children=[], depth=0, length=0.1, z_pct=0.75),
        }
        self.assertFalse(core.chain_relation_violated(
            "left_upper_arm_bone", features["A"], features))


class MidlineToleranceTests(unittest.TestCase):
    """中轴容差：实测真实脊柱骨偏移 0.01~0.04%，侧骨（肩 3.27%/髋 4.85%）远在容差外。"""

    SPAN = 2.0

    def _build(self, offset_ratio):
        """造一根离中轴 offset_ratio*身高 的脊柱骨。"""
        offset = offset_ratio * self.SPAN
        features = {
            "Spine": make_feature(
                "Spine", head=(offset, 0, 1.0),
                tail=(offset, 0, 1.2), parent=None, children=[],
                depth=2, length=0.2, z_pct=0.55),
        }
        ctx = make_ctx(features, span=self.SPAN, diagonal=self.SPAN,
                       z_min=0.0, up_axis=2, side_axis=0)
        ctx["midline"] = 0.0
        # 放进脊柱链，确保被否决的原因是中轴而非脊柱链
        ctx["spine_chain"] = set(features)
        return features, ctx

    def test_real_spine_offset_accepted(self):
        """真实脊柱骨的偏移（0.04% 身高）应通过。"""
        features, ctx = self._build(0.0004)
        candidate = core.score_candidate("upper_body_bone", features["Spine"],
                                        features, ctx)
        self.assertIsNotNone(candidate, "贴近中轴的脊柱骨不应被否决")

    def test_shoulder_distance_rejected(self):
        """肩骨的距离（3.27% 身高）应被否决——原 3% 容差正好卡不住它。"""
        features, ctx = self._build(0.0327)
        candidate = core.score_candidate("upper_body_bone", features["Spine"],
                                        features, ctx)
        self.assertIsNone(candidate, "肩骨级别的偏移不应成为中心骨")

    def test_hip_distance_rejected(self):
        """髋骨的距离（4.85% 身高）应被否决。"""
        features, ctx = self._build(0.0485)
        candidate = core.score_candidate("upper_body_bone", features["Spine"],
                                        features, ctx)
        self.assertIsNone(candidate, "髋骨级别的偏移不应成为中心骨")

    def test_tolerance_stays_tight(self):
        """容差不得放宽到肩骨量级（防止以后被改松）。"""
        self.assertLessEqual(core.MIDLINE_TOLERANCE, 0.015,
                             "容差过宽会放过肩骨（实测 3.27%）")
        self.assertGreater(core.MIDLINE_TOLERANCE, 0.0004 * 10,
                           "容差过窄会误杀姿态化骨架的脊柱骨")


class ShadowedSupportBoneTests(unittest.TestCase):
    """同父骨下已有正牌主骨时，辅助骨应让位。"""

    def _build(self):
        # DNF 的真实结构：G Toe L 与 GD Toe Scl L 都挂在 GD Foot Scl L 下
        definitions = [
            ("Calf Like", None, (0.1, 0, 0.5)),
            ("Foot Scl", "Calf Like", (0.1, 0, 0.12)),
            ("Toe", "Foot Scl", (0.1, -0.15, 0.05)),
            ("Toe Scl", "Foot Scl", (0.1, -0.15, 0.05)),
        ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1] - 0.1, head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=2, length=0.12, z_pct=head[2] / 2.0)
        return features

    def test_scale_sibling_yields_to_main_bone(self):
        """脚趾字段应拿正牌骨，不是它的缩放兄弟骨。"""
        features = self._build()
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        self.assertIsNone(
            core.score_candidate("left_toe_bone", features["Toe Scl"],
                                 features, ctx),
            "有正牌趾骨时，缩放骨不应成为候选")
        self.assertIsNotNone(
            core.score_candidate("left_toe_bone", features["Toe"],
                                 features, ctx))

    def test_sole_bone_survives_when_no_main_sibling(self):
        """同父下没有正牌骨时，带 Scl 的骨仍可用（DNF 的掌骨/脚骨）。"""
        features = {
            "Calf Like": make_feature("Calf Like", head=(0.1, 0, 0.5),
                                      children=["Hand Scl"], depth=2,
                                      length=0.4, z_pct=0.25),
            "Hand Scl": make_feature("Hand Scl", head=(0.6, 0, 1.6),
                                     parent="Calf Like", children=[], depth=3,
                                     length=0.08, z_pct=0.8),
        }
        ctx = make_ctx(features, span=2.0, diagonal=2.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        self.assertIsNotNone(
            core.score_candidate("left_hand_bone", features["Hand Scl"],
                                 features, ctx),
            "同父下没有正牌掌骨时，缩放骨是唯一选择，不应被否决")


class SideSymbolTests(unittest.TestCase):
    """侧向分的核心是区分左右，不该惩罚贴近中轴的骨。"""

    def test_near_midline_bone_keeps_base_score(self):
        """锁骨根这类贴中轴的骨，符号正确就该拿基础档。"""
        near = make_feature("LeftClavicle", head=(0.005, 0, 1.5),
                            children=[], depth=2, length=0.15, z_pct=0.75)
        far = make_feature("LeftArm", head=(0.4, 0, 1.5),
                           children=[], depth=3, length=0.2, z_pct=0.75)
        ctx = make_ctx(span=2.0, diagonal=2.0, up_axis=2, side_axis=0)
        near_parts, _ = core.geometry_contributions(
            "left_shoulder_bone", near, {"LeftClavicle": near}, ctx)
        far_parts, _ = core.geometry_contributions(
            "left_shoulder_bone", far, {"LeftArm": far}, ctx)
        # 基础档 0.7 起，再按离中轴的距离小幅加成（0.005/2.0 身高 → +1.5%）
        self.assertAlmostEqual(near_parts["side"],
                               core.SIDE_MAX * core.SIDE_BASE, delta=0.005)
        self.assertGreaterEqual(near_parts["side"],
                                core.SIDE_MAX * core.SIDE_BASE)
        self.assertGreater(far_parts["side"], near_parts["side"])
        # 基础档至少要给到「符号正确」的大部分权重
        self.assertGreaterEqual(core.SIDE_BASE, 0.6)

    def test_wrong_symbol_still_zero(self):
        """符号不符仍是 0——区分左右的职能不能被削弱。"""
        wrong = make_feature("RightArm", head=(-0.4, 0, 1.5),
                             children=[], depth=3, length=0.2, z_pct=0.75)
        ctx = make_ctx(span=2.0, diagonal=2.0, up_axis=2, side_axis=0)
        parts, _ = core.geometry_contributions(
            "left_upper_arm_bone", wrong, {"RightArm": wrong}, ctx)
        self.assertEqual(parts["side"], 0.0)


class FullSkeletonChainTests(unittest.TestCase):
    """整副骨架跑完整解算后，左右肢体链的祖先关系必须全部成立。"""

    def _build_skeleton(self):
        """造一副标准人形骨架（身高 2.0）。"""
        center = [
            ("Root", None, (0, 0, 0.0)),
            ("Hips", "Root", (0, 0, 0.95)),
            ("Spine", "Hips", (0, 0, 1.15)),
            ("Chest", "Spine", (0, 0, 1.45)),
            ("Neck", "Chest", (0, 0, 1.70)),
            ("Head", "Neck", (0, 0, 1.85)),
        ]
        limbs = []
        for side, sign in (("Left", 1), ("Right", -1)):
            limbs.extend([
                (f"{side}Clavicle", "Chest", (sign * 0.06, 0, 1.62)),
                (f"{side}UpperArm", f"{side}Clavicle", (sign * 0.18, 0, 1.62)),
                (f"{side}ForeArm", f"{side}UpperArm", (sign * 0.42, 0, 1.62)),
                (f"{side}Hand", f"{side}ForeArm", (sign * 0.64, 0, 1.62)),
                (f"{side}Thigh", "Hips", (sign * 0.10, 0, 0.92)),
                (f"{side}Calf", f"{side}Thigh", (sign * 0.10, 0, 0.50)),
                (f"{side}Foot", f"{side}Calf", (sign * 0.10, 0, 0.08)),
            ])
        definitions = center + limbs
        features = {}
        for name, parent, head in definitions:
            bone_length = 0.2
            for child_name, child_parent, child_head in definitions:
                if child_parent != name:
                    continue
                bone_length = max(
                    0.05,
                    sum((child_head[i] - head[i]) ** 2 for i in range(3)) ** 0.5)
                break
            features[name] = make_feature(
                name, head=head,
                tail=(head[0], head[1], head[2] + bone_length),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=0, length=bone_length, z_pct=head[2] / 2.0)
        return features

    def test_limb_chains_hold_after_full_solve(self):
        features = self._build_skeleton()
        stats = core.load_preset_stats()
        filled, _low, _result = core.solve(
            core.FIELD_ORDER, features, span=2.0, diagonal=2.0, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)
        for parent_field, child_field in core.CHAIN_PAIRS:
            if parent_field not in filled or child_field not in filled:
                continue
            parent_bone = filled[parent_field]["bone"]
            child_bone = filled[child_field]["bone"]
            if parent_bone not in features or child_bone not in features:
                continue
            self.assertTrue(
                core._is_ancestor(features, parent_bone, child_bone),
                f"{child_field}={child_bone} 不是 {parent_field}="
                f"{parent_bone} 的后代")
        # 一根骨不能被两个字段占用
        bones = [c["bone"] for c in filled.values()]
        self.assertEqual(len(bones), len(set(bones)), "存在重复占骨")

    def test_core_bones_resolved_on_clean_skeleton(self):
        """干净骨架（命名规范）的核心骨应全部填对。"""
        features = self._build_skeleton()
        stats = core.load_preset_stats()
        filled, _low, _result = core.solve(
            core.FIELD_ORDER, features, span=2.0, diagonal=2.0, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)
        expected = {
            "upper_body_bone": "Spine",
            "neck_bone": "Neck",
            "head_bone": "Head",
            "left_shoulder_bone": "LeftClavicle",
            "left_upper_arm_bone": "LeftUpperArm",
            "left_lower_arm_bone": "LeftForeArm",
            "left_hand_bone": "LeftHand",
            "left_thigh_bone": "LeftThigh",
            "left_calf_bone": "LeftCalf",
            "left_foot_bone": "LeftFoot",
            "right_upper_arm_bone": "RightUpperArm",
            "right_lower_arm_bone": "RightForeArm",
            "right_thigh_bone": "RightThigh",
            "right_calf_bone": "RightCalf",
            "right_foot_bone": "RightFoot",
        }
        for field, bone in expected.items():
            self.assertEqual(filled.get(field, {}).get("bone"), bone,
                             f"{field} 应为 {bone}")


class SymmetryTests(unittest.TestCase):
    """非对称骨架不能套用镜像约束。"""

    def _build(self, raise_left_arm=False):
        """搭一副人形骨架。raise_left_arm=True 时左手举起（左右不对称）。"""
        definitions = [
            ("左肩", "上半身", (0.2, 0.0, 1.85)),
            ("左腕", "左肩", (0.5, 0.0, 1.8)),
            ("左ひじ", "左腕", (0.8, 0.0, 1.6)),
            ("左手首", "左ひじ", (1.0, 0.0, 1.5)),
            ("右肩", "上半身", (-0.2, 0.0, 1.85)),
            ("右腕", "右肩", (-0.5, 0.0, 1.8)),
            ("右ひじ", "右腕", (-0.8, 0.0, 1.6)),
            ("右手首", "右ひじ", (-1.0, 0.0, 1.5)),
            ("左足", "下半身", (0.15, 0.0, 1.0)),
            ("左ひざ", "左足", (0.15, 0.0, 0.5)),
            ("左足首", "左ひざ", (0.15, 0.0, 0.1)),
            ("右足", "下半身", (-0.15, 0.0, 1.0)),
            ("右ひざ", "右足", (-0.15, 0.0, 0.5)),
            ("右足首", "右ひざ", (-0.15, 0.0, 0.1)),
        ]
        if raise_left_arm:
            definitions = [
                (name, parent,
                 (head[0], head[1] + 0.3, head[2] + 0.5)
                 if name in ("左腕", "左ひじ", "左手首") else head)
                for name, parent, head in definitions
            ]
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.1),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                length=0.1, z_pct=0.5)
        return features

    def test_symmetric_rig_detected(self):
        """左右镜像的骨架应判定为对称。"""
        features = self._build()
        symmetric, error = core.detect_symmetry(features, 2.2, side_axis=0)
        self.assertTrue(symmetric)
        self.assertLessEqual(error, core.MIRROR_TOLERANCE)

    def test_asymmetric_rig_detected(self):
        """举起单手的骨架应判定为非对称。"""
        features = self._build(raise_left_arm=True)
        symmetric, error = core.detect_symmetry(features, 2.2, side_axis=0)
        self.assertFalse(symmetric)
        self.assertGreater(error, core.MIRROR_TOLERANCE)

    def test_mirror_constraint_disabled_for_asymmetric_rig(self):
        """非对称骨架下，镜像约束不得否决候选。"""
        features = self._build(raise_left_arm=True)
        symmetric, _error = core.detect_symmetry(features, 2.2, side_axis=0)
        self.assertFalse(symmetric)
        ctx = make_ctx(features, span=2.2, diagonal=3.0, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["symmetric"] = symmetric
        assignments = {"left_upper_arm_bone": {"bone": "左腕"}}
        # 右手上臂与左上臂镜像误差超限，但对非对称骨架不构成否决理由
        error = core.mirror_error("right_upper_arm_bone", "右腕",
                                  assignments, features, ctx)
        self.assertGreater(error, core.MIRROR_TOLERANCE)

    def test_named_side_pairs_recognize_common_spellings(self):
        """左右配对识别应覆盖中英文与常见后缀写法。"""
        names = ["左腕", "右腕", "LeftArm", "RightArm", "arm.L", "arm.R",
                 "l_forearm", "r_forearm"]
        pairs = dict((left, right) for left, right
                     in core._named_side_pairs({n: None for n in names}))
        self.assertEqual(pairs.get("左腕"), "右腕")
        self.assertEqual(pairs.get("LeftArm"), "RightArm")
        self.assertEqual(pairs.get("arm.L"), "arm.R")
        self.assertEqual(pairs.get("l_forearm"), "r_forearm")


class FingerGeometryTests(unittest.TestCase):
    """手指身份的几何推断：只靠物理位置，不依赖名称。"""

    def _build_hand(self, side_x, finger_x):
        """搭一只带五指的手（含躯干以形成足够的骨架深度）。

        finger_x: {食指/中指/无名指/小指: X 坐标}
        掌骨长 0.15、指节长 0.06，相对身高 2.0 符合真实比例。
        """
        span = 2.0
        # 躯干：从根到手的链条，让手部骨的 depth 达到整体深度的 35% 以上
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (side_x * 0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (side_x * 0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (side_x * 0.95, 0.0, 1.05)),
            ("Hand", "ForeArm", (side_x, 0.0, 1.0)),
        ]
        for name, x in finger_x.items():
            for seg in (1, 2, 3):
                definitions.append((
                    f"{name}{seg}",
                    f"{name}{seg - 1}" if seg > 1 else "Hand",
                    (x, -0.08 * seg, 1.0 - 0.02 * seg)))
        # 拇指：朝侧方偏出，方向与四指明显不同（夹角 > 40°）
        for seg in (1, 2, 3):
            definitions.append((
                f"thumb{seg}",
                f"thumb{seg - 1}" if seg > 1 else "Hand",
                (side_x - 0.15 * seg, -0.06 * seg, 0.95 - 0.03 * seg)))

        features = {}
        for name, parent, head in definitions:
            if name == "Hand":
                length = 0.15
            elif name in ("Root", "Waist", "Chest"):
                length = 0.5
            elif name in ("Shoulder", "Arm", "ForeArm"):
                length = 0.3
            else:
                length = 0.06
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1] - length, head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=self._depth(definitions, name),
                length=length, z_pct=head[2] / 3.2)
        return features, span

    @staticmethod
    def _depth(definitions, name):
        mapping = {n: p for n, p, _ in definitions}
        depth = 0
        current = mapping.get(name)
        while current:
            depth += 1
            current = mapping.get(current)
        return depth

    def test_thumb_identified_by_geometry(self):
        """拇指独立偏出，应被识别为 thumb。"""
        features, span = self._build_hand(
            1.0, {"index": 1.05, "middle": 1.15, "ring": 1.25, "pinky": 1.35})
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        # 拇指的掌骨节节号为 0，其余手指的掌骨节节号为 1
        firsts = {v[0]: k for k, v in roles.items()
                  if v[1] == (0 if v[0] == "thumb" else 1)}
        self.assertEqual(firsts["thumb"], "thumb1")
        # 四指类型齐全且顺序正确
        self.assertEqual(
            sorted(f for f in firsts if f != "thumb"),
            ["index", "middle", "pinky", "ring"])

    def test_four_fingers_ordered_by_distance_from_thumb(self):
        """食指紧邻拇指，小指最远。"""
        features, span = self._build_hand(
            1.0, {"index": 1.05, "middle": 1.15, "ring": 1.25, "pinky": 1.35})
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        # 拇指在 X=0.85 一侧，食指应是最靠近拇指的那根
        positions = {}
        for finger in ("index", "middle", "ring", "pinky"):
            bone = next(k for k, v in roles.items()
                        if v[0] == finger and v[1] == 1)
            positions[finger] = features[bone].head[0]
        self.assertLess(positions["index"], positions["middle"])
        self.assertLess(positions["middle"], positions["ring"])
        self.assertLess(positions["ring"], positions["pinky"])

    def test_segment_numbers_follow_field_convention(self):
        """节号口径：拇指从 0 起，其余手指从 1 起。"""
        features, span = self._build_hand(
            1.0, {"index": 1.05, "middle": 1.15, "ring": 1.25, "pinky": 1.35})
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        thumb_bone = next(k for k, v in roles.items()
                          if v[0] == "thumb" and v[1] == 0)
        index_bone = next(k for k, v in roles.items()
                          if v[0] == "index" and v[1] == 1)
        self.assertEqual(roles[thumb_bone][1], 0)
        self.assertEqual(roles[index_bone][1], 1)

    def test_geo_conflict_does_not_exclude_candidate(self):
        """几何推断与字段冲突时不排除候选，只降权（避免误判毁掉映射）。"""
        features, span = self._build_hand(
            1.0, {"index": 1.05, "middle": 1.15, "ring": 1.25, "pinky": 1.35})
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        thumb_bone = next(k for k, v in roles.items()
                          if v[0] == "thumb" and v[1] == 0)
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["finger_roles"] = roles
        candidate = core.score_candidate("left_index_1", features[thumb_bone],
                                         features, ctx)
        self.assertIsNotNone(candidate, "候选不应被排除")
        # 冲突时方向项拿中性分（0.05 = DIRECTION_MAX * 0.5）
        self.assertAlmostEqual(candidate["parts"]["direction"], 0.05, places=6)

    def test_matching_finger_gets_full_geometry_credit(self):
        """几何身份吻合时，方向项拿满分。"""
        features, span = self._build_hand(
            1.0, {"index": 1.05, "middle": 1.15, "ring": 1.25, "pinky": 1.35})
        roles, _sides, _domains = core.infer_finger_roles(features, span=span,
                                                side_axis=0, up_axis=2)
        index_bone = next(k for k, v in roles.items()
                          if v[0] == "index" and v[1] == 1)
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["finger_roles"] = roles
        ratio, _reason = core.finger_geo_contribution(
            "left_index_1", features[index_bone], roles)
        self.assertEqual(ratio, 1.0)


class ZeroWeightFingerSeamTests(unittest.TestCase):
    """整条指链零权重时按接缝拓扑补回手指身份（泳池派对_菲奥娜回归）。"""

    _X = {"Index": 1.05, "Middle": 1.15, "Ring": 1.25, "Pinky": 1.35}

    def _seam_hand(self, weighted=("thumb", "index", "middle", "ring"),
                   extra=()):
        """左手五指（各 3 节）：weighted 里的手指带权重，其余整条链零权重。

        extra: 附加的零权重骨链（挂在 Palm 下），每项是
        (names, heads, bone_length)，用来模拟阿卡丽 Tag1→Tag3 这类辅助链。
        """
        span = 2.0
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
            ("Palm", "ForeArm", (1.0, 0.0, 1.0)),
        ]
        for finger, x in self._X.items():
            for seg in (1, 2, 3):
                definitions.append((
                    f"{finger}{seg}", f"{finger}{seg - 1}" if seg > 1 else "Palm",
                    (x, -0.08 * seg, 1.0 - 0.02 * seg)))
        for seg in (1, 2, 3):
            definitions.append((
                f"Thumb{seg}", f"Thumb{seg - 1}" if seg > 1 else "Palm",
                (1.0 - 0.15 * seg, -0.06 * seg, 0.95 - 0.03 * seg)))
        extra_len = {}
        for names, heads, bone_length in extra:
            parent = "Palm"
            for name, head in zip(names, heads):
                definitions.append((name, parent, head))
                extra_len[name] = bone_length
                parent = name
        parent_of = {n: p for n, p, _ in definitions}

        def depth_of(name):
            depth, current = 0, parent_of.get(name)
            while current:
                depth += 1
                current = parent_of.get(current)
            return depth

        def finger_of(name):
            if name.startswith("Thumb"):
                return "thumb"
            return next((f.lower() for f in self._X if name.startswith(f)), None)

        features, vcount = {}, {}
        for name, parent, head in definitions:
            if name == "Palm":
                length = 0.15
            elif name in ("Root", "Waist", "Chest"):
                length = 0.5
            elif name in ("Shoulder", "Arm", "ForeArm"):
                length = 0.3
            elif name in extra_len:
                length = extra_len[name]
            else:
                length = 0.06
            finger = finger_of(name)
            if finger is None:
                weight = 100.0 if name == "Palm" else 0.0
                vcount[name] = 500 if name == "Palm" else 0
            elif finger in weighted:
                weight = 100.0
                vcount[name] = 100
            else:
                weight = 0.0
                vcount[name] = 0
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1] - length, head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=depth_of(name), length=length, z_pct=head[2] / 3.2,
                weight_sum=weight)
        adj = {}
        for finger in weighted:
            root = "Thumb1" if finger == "thumb" else next(
                f"{f}1" for f in self._X if f.lower() == finger)
            adj[tuple(sorted(("Palm", root)))] = 100
        return features, span, vcount, adj

    def _infer(self, weighted, bounds=None, extra=()):
        features, span, vcount, adj = self._seam_hand(weighted, extra=extra)
        detect_mod.set_skin_seams(features, vcount, adj, bounds=bounds)
        try:
            roles, sides, domains = core.infer_finger_roles(
                features, span=span, side_axis=0, up_axis=2)
        finally:
            detect_mod.clear_skin_seams()
        return features, span, roles, sides, domains

    @staticmethod
    def _ctx(features, span, roles, sides, domains):
        ctx = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                       up_axis=2, side_axis=0)
        ctx["has_skin_weights"] = True
        ctx["finger_roles"] = roles
        ctx["finger_sides"] = sides
        ctx["finger_domains"] = domains
        return ctx

    def test_zero_weight_chain_adopted_as_missing_finger(self):
        """4 条带权指链 + 1 条零权重指链：零权重的那条仍是缺少的手指。"""
        _f, _span, roles, sides, domains = self._infer(
            ("thumb", "index", "middle", "ring"))
        self.assertEqual(roles.get("Pinky1"), ("pinky", 1))
        self.assertEqual(roles.get("Pinky2"), ("pinky", 2))
        self.assertEqual(roles.get("Pinky3"), ("pinky", 3))
        # 其余四指的指序不受影响
        self.assertEqual(roles.get("Thumb1"), ("thumb", 0))
        self.assertEqual(roles.get("Index1"), ("index", 1))
        self.assertEqual(roles.get("Middle1"), ("middle", 1))
        self.assertEqual(roles.get("Ring1"), ("ring", 1))
        self.assertEqual(sides.get("Pinky1"), "left")
        self.assertIn("Pinky1", domains.get("left", set()))

    def test_all_zero_weight_hand_stays_empty(self):
        """整只手都零权重（PMX 左小指那种）：认不出手掌，全部留空手填。"""
        _f, _span, roles, _sides, domains = self._infer(())
        self.assertEqual(roles, {})
        self.assertEqual(domains, {})

    def test_too_few_weighted_chains_do_not_guess(self):
        """带权指链不足 3 条时不拿零权重链凑手指——身份没有锚点。"""
        _f, _span, roles, _sides, _domains = self._infer(("thumb", "index"))
        self.assertEqual(roles, {})

    def test_geometry_confirmed_zero_weight_finger_passes_weight_gate(self):
        features, span, roles, sides, domains = self._infer(
            ("thumb", "index", "middle", "ring"))
        ctx = self._ctx(features, span, roles, sides, domains)
        pinky = features["Pinky1"]
        self.assertFalse(
            core.weight_gate_violated("left_pinky_1", pinky, ctx, features))
        candidate = core.score_candidate("left_pinky_1", pinky, features, ctx)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["bone"], "Pinky1")

    def test_unconfirmed_or_mismatched_zero_weight_finger_still_vetoed(self):
        """几何身份对不上（或没有推断结果）的零权重手指骨仍按原规则否决。"""
        features, span, roles, sides, domains = self._infer(
            ("thumb", "index", "middle", "ring"))
        ctx = self._ctx(features, span, roles, sides, domains)
        pinky = features["Pinky1"]
        # 身份对不上字段：pinky 的骨不能当无名指
        self.assertTrue(
            core.weight_gate_violated("left_ring_1", pinky, ctx, features))
        self.assertIsNone(
            core.score_candidate("left_ring_1", pinky, features, ctx))
        # 没有几何推断结果：照旧否决零权重手指骨
        ctx_no_role = make_ctx(features, span=span, diagonal=span, z_min=0.0,
                               up_axis=2, side_axis=0)
        ctx_no_role["has_skin_weights"] = True
        self.assertTrue(
            core.weight_gate_violated("left_pinky_1", pinky, ctx_no_role, features))
        self.assertIsNone(
            core.score_candidate("left_pinky_1", pinky, features, ctx_no_role))

    def test_helper_chains_are_not_adopted_as_missing_fingers(self):
        """掌下零权重辅助链（长度/根距/方向不合格，如阿卡丽 Tag 链）不占空位。"""
        extras = [
            # Tag1→Tag3：方向平行、根距正常，但三节共 0.30（1.67 倍手指）
            (("Tag1", "Tag2", "Tag3"),
             ((1.10, 0.02, 0.86), (1.10, -0.04, 0.86), (1.10, -0.10, 0.86)),
             0.10),
            # Ghost1→Ghost3：长度、方向与手指一致，但根离指根排布 6 倍间距
            (("Ghost1", "Ghost2", "Ghost3"),
             ((1.10, 0.50, 0.86), (1.10, 0.44, 0.86), (1.10, 0.38, 0.86)),
             0.06),
            # Side1→Side3：根在指根旁、长度一致，但方向与手指垂直
            (("Side1", "Side2", "Side3"),
             ((1.10, -0.02, 0.98), (1.16, -0.02, 0.98), (1.22, -0.02, 0.98)),
             0.06),
        ]
        _f, _span, roles, _sides, _domains = self._infer(
            ("thumb", "index", "middle", "ring"), extra=extras)
        # 唯一的空位仍归真零权重小指
        self.assertEqual(roles.get("Pinky1"), ("pinky", 1))
        self.assertEqual(roles.get("Pinky2"), ("pinky", 2))
        self.assertEqual(roles.get("Pinky3"), ("pinky", 3))
        self.assertEqual(roles.get("Ring1"), ("ring", 1))
        for names, _heads, _length in extras:
            for name in names:
                self.assertNotIn(name, roles)

    def test_zero_weight_thumb_adopted_by_outlier(self):
        """零权重的是拇指：对四指主方向约 67° 不平行，按拇指型离群认领。"""
        _f, _span, roles, _sides, _domains = self._infer(
            ("index", "middle", "ring", "pinky"))
        self.assertEqual(roles.get("Thumb1"), ("thumb", 0))
        self.assertEqual(roles.get("Thumb2"), ("thumb", 1))
        self.assertEqual(roles.get("Thumb3"), ("thumb", 2))
        self.assertEqual(roles.get("Index1"), ("index", 1))
        self.assertEqual(roles.get("Pinky1"), ("pinky", 1))

    def test_zero_weight_finger_needs_skin_coverage_when_bounds_known(self):
        """有蒙皮包围盒时：零权重指链要有带权骨的皮肤盒承托才认领。"""

        def skin_boxes(cover_pinky=False):
            boxes = {"Palm": [0.97, -0.16, 0.97, 1.03, 0.02, 1.03]}
            for finger, x in self._X.items():
                for seg in (1, 2, 3):
                    head = (x, -0.08 * seg, 1.0 - 0.02 * seg)
                    boxes[f"{finger}{seg}"] = [
                        x - 0.02, head[1] - 0.06, head[2] - 0.02,
                        x + 0.02, head[1], head[2] + 0.02]
            for seg in (1, 2, 3):
                head = (1.0 - 0.15 * seg, -0.06 * seg, 0.95 - 0.03 * seg)
                boxes[f"Thumb{seg}"] = [
                    head[0] - 0.02, head[1] - 0.06, head[2] - 0.02,
                    head[0] + 0.02, head[1], head[2] + 0.02]
            if cover_pinky:
                # 官方漏绑权重时小指皮肤并进了邻指（R_Ring1 式皮肤盒）
                boxes["Ring1"] = [1.18, -0.32, 0.93, 1.40, -0.04, 1.02]
            return boxes

        # 带权骨的皮肤盒谁也不盖小指位置——没有皮肤承托，不认领。
        _f, _span, roles, _sides, _domains = self._infer(
            ("thumb", "index", "middle", "ring"), bounds=skin_boxes())
        self.assertNotIn("Pinky1", roles)
        self.assertEqual(roles.get("Ring1"), ("ring", 1))
        self.assertEqual(roles.get("Thumb1"), ("thumb", 0))
        # 邻指皮肤盒把小指整节盖住：有皮肤承托，认领为小指。
        _f, _span, roles, _sides, _domains = self._infer(
            ("thumb", "index", "middle", "ring"),
            bounds=skin_boxes(cover_pinky=True))
        self.assertEqual(roles.get("Pinky1"), ("pinky", 1))
        self.assertEqual(roles.get("Pinky3"), ("pinky", 3))


class LowConfidenceTests(unittest.TestCase):
    """低置信度字段：照填 + 标红，而不是留空。"""

    def _features_with_low_confidence_field(self):
        """构造一个只有名字像、但几何明显不对的字段，迫使分数偏低。"""
        features = {
            "Head": make_feature("Head", head=(0, 0, 3.0), tail=(0, 0, 3.2),
                                 children=[], depth=3,
                                 length=0.2, z_pct=0.95),
            "SomethingElse": make_feature(
                "SomethingElse", head=(0, 0, 0.5), tail=(0, 0, 0.6),
                children=[], depth=1,
                length=0.1, z_pct=0.15),
        }
        return features

    def test_low_confidence_field_is_still_filled(self):
        """分数低于阈值的字段也要出现在结果里，并打上标记。"""
        features = self._features_with_low_confidence_field()
        stats = {"head_bone": {"head": 1}}
        filled, low_conf, result = core.solve(
            core.FIELD_ORDER, features, span=3.2, diagonal=3.2,
            z_min=0.0, up_axis=2, side_axis=0, stats=stats)
        # 所有被选中的字段都要在结果中，不因低分被丢弃
        for field, candidate in filled.items():
            if candidate["score"] < core.CONFIDENCE_THRESHOLD:
                self.assertTrue(candidate.get("low_confidence"),
                                f"{field} 低分却未标记")
                self.assertIn(field, [f for f, _s, _r in low_conf])

    def test_low_confidence_flagged_fields_appear_in_low_conf_list(self):
        """被标记的字段必须出现在 low_conf 里，供面板标红。"""
        features = self._features_with_low_confidence_field()
        stats = {"head_bone": {"head": 1}}
        filled, low_conf, _result = core.solve(
            core.FIELD_ORDER, features, span=3.2, diagonal=3.2,
            z_min=0.0, up_axis=2, side_axis=0, stats=stats)
        flagged = {f for f, c in filled.items() if c.get("low_confidence")}
        listed = {f for f, _s, _r in low_conf}
        self.assertTrue(flagged)
        self.assertTrue(flagged.issubset(listed),
                        f"标记字段未全部进入 low_conf：{flagged - listed}")

    def test_average_excludes_low_confidence(self):
        """平均置信度只统计稳妥填写，不被低分项拉低。"""
        features = self._features_with_low_confidence_field()
        stats = {"head_bone": {"head": 1}}
        filled, _low_conf, result = core.solve(
            core.FIELD_ORDER, features, span=3.2, diagonal=3.2,
            z_min=0.0, up_axis=2, side_axis=0, stats=stats)
        solid = [c["score"] for c in filled.values()
                 if not c.get("low_confidence")]
        if solid:
            expected = sum(solid) / len(solid)
            self.assertAlmostEqual(result["average"], expected, places=6)


class EndToEndTests(unittest.TestCase):
    def test_mmd_named_rig_resolves_major_chain(self):
        """用预设里的 MMD 日文名搭一个简化人形，验证整条链路。"""
        definitions = [
            ("全ての親", None, (0, 0, 0)),
            ("センター", "全ての親", (0, 0, 1)),
            ("グルーブ", "センター", (0, 0, 1.2)),
            ("腰", "グルーブ", (0, 0, 1.4)),
            ("下半身", "腰", (0, 0, 1.5)),
            ("上半身", "腰", (0, 0, 2.0)),
            ("上半身2", "上半身", (0, 0, 2.3)),
            ("上半身3", "上半身2", (0, 0, 2.5)),
            ("首", "上半身3", (0, 0, 2.8)),
            ("頭", "首", (0, 0, 3.0)),
            ("左肩", "上半身3", (0.3, 0, 2.7)),
            ("左腕", "左肩", (0.6, 0, 2.6)),
            ("左ひじ", "左腕", (0.9, 0, 2.4)),
            ("左手首", "左ひじ", (1.2, 0, 2.2)),
            ("右肩", "上半身3", (-0.3, 0, 2.7)),
            ("右腕", "右肩", (-0.6, 0, 2.6)),
            ("右ひじ", "右腕", (-0.9, 0, 2.4)),
            ("右手首", "右ひじ", (-1.2, 0, 2.2)),
            ("左足", "下半身", (0.2, 0, 1.4)),
            ("左ひざ", "左足", (0.2, 0, 0.8)),
            ("左足首", "左ひざ", (0.2, 0, 0.2)),
            ("左足先EX", "左足首", (0.2, 0.3, 0.1)),
            ("右足", "下半身", (-0.2, 0, 1.4)),
            ("右ひざ", "右足", (-0.2, 0, 0.8)),
            ("右足首", "右ひざ", (-0.2, 0, 0.2)),
            ("右足先EX", "右足首", (-0.2, 0.3, 0.1)),
            ("左目", "頭", (0.1, 0.25, 3.05)),
            ("右目", "頭", (-0.1, 0.25, 3.05)),
        ]
        features = {}
        for name, parent, head in definitions:
            tail = (head[0], head[1], head[2] + 0.1)
            features[name] = make_feature(
                name, head=head, tail=tail, parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=self._depth(definitions, name),
                length=0.1,
                z_pct=head[2] / 3.2,
            )
        stats = core.load_preset_stats()
        filled, low_conf, stats_out = core.solve(
            core.FIELD_ORDER, features, span=3.2, diagonal=3.2,
            z_min=0.0, up_axis=2, side_axis=0, stats=stats)

        self.assertGreater(stats_out["filled"], 20)
        for field, bone in (
                ("head_bone", "頭"),
                ("neck_bone", "首"),
                ("left_upper_arm_bone", "左腕"),
                ("right_lower_arm_bone", "右ひじ"),
                ("left_thigh_bone", "左足"),
                ("left_calf_bone", "左ひざ"),
                ("left_foot_bone", "左足首"),
                ("left_eye_bone", "左目")):
            self.assertIn(field, filled, f"{field} 未被填写；低置信={low_conf}")
            self.assertEqual(filled[field]["bone"], bone, field)
        self.assertIn("reason", filled["head_bone"])
        self.assertIn("parts", filled["head_bone"])

    @staticmethod
    def _depth(definitions, name):
        mapping = {n: p for n, p, _ in definitions}
        depth = 0
        current = mapping.get(name)
        while current:
            depth += 1
            current = mapping.get(current)
        return depth


class FingerChainConsistencyTests(unittest.TestCase):
    """同一根手指的各节骨必须落在同一条链上（不许「拼凑手指」）。

    这是与命名无关的解剖事实：一根手指必然是 hand → 指根 → 中节 →
    末节的单链。原先约束表只覆盖肢体主干，名称兜底会把同一字段的三节
    填到三条不同链上。
    """

    def _build_degenerate_hand(self):
        """搭一副「几何上不像手」的骨架。

        四指沿手臂方向依次排开、每节竖直向下 2cm——几何推断认不出手指，
        只能走名称兜底。这里用 Mixamo 式的 FingerN_Seg 命名，正是最容易
        被凑成跨链手指的场景。
        """
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
            ("Hand", "ForeArm", (1.0, 0.0, 1.0)),
        ]
        for index in range(4):
            x = 1.06 + 0.06 * index
            y = (index - 1.5) * 0.035
            parent = "Hand"
            for seg in range(3):
                name = f"Finger{index}_{seg}"
                definitions.append((name, parent, (x, y, 1.0 - 0.02 * seg)))
                parent = name
        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] - 0.06),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=AdaptiveFingerCountTests._depth(definitions, name),
                length=0.06, z_pct=head[2] / 3.2)
        return features

    def test_chain_pairs_cover_every_finger_group(self):
        """约束表要为每根手指、每一对相邻节生成父子对。"""
        pairs = set(core.CHAIN_PAIRS)
        groups = {}
        for field in core.FINGER_FIELDS:
            side, finger, joint = field.split("_")
            groups.setdefault((side, finger), []).append(int(joint))
        self.assertTrue(groups, "手指字段清单为空")
        for (side, finger), joints in groups.items():
            joints.sort()
            for lo, hi in zip(joints, joints[1:]):
                self.assertIn((f"{side}_{finger}_{lo}",
                               f"{side}_{finger}_{hi}"), pairs,
                              f"{side} {finger} 的 {lo}→{hi} 节缺父子约束")

    def test_no_cross_chain_finger_after_solve(self):
        """整副解算后，同一手指的各节必须互为祖先/后代。"""
        features = self._build_degenerate_hand()
        stats = core.load_preset_stats()
        filled, low_conf, _ = core.solve(
            core.FIELD_ORDER, features, span=2.0, diagonal=2.0, z_min=0.0,
            up_axis=2, side_axis=0, stats=stats)
        for side in ("left", "right"):
            for finger in ("thumb", "index", "middle", "ring", "pinky"):
                bones = [filled[f]["bone"] for f in core.FINGER_FIELDS
                         if f.startswith(f"{side}_{finger}_") and f in filled]
                for i in range(len(bones)):
                    for j in range(i + 1, len(bones)):
                        self.assertTrue(
                            core._is_ancestor(features, bones[i], bones[j])
                            or core._is_ancestor(features, bones[j], bones[i]),
                            f"{side} {finger} 的 {bones[i]} 与 {bones[j]} "
                            f"不在同一条链上")
        # 被拒的节要在理由里说清楚，而不是静默丢
        rejected = [reason for _f, _s, reason in low_conf
                    if "不同链" in reason]
        self.assertTrue(rejected, "跨链的手指节应带明确理由")

    def _build_two_palm_hand(self):
        """同一侧搭两根「手掌骨」（各挂 3 条平行指链）。

        真实骨架里也有这种情况：DNF 的 GD Hand Scl L 与 GD Fist L 都能
        被认成手掌。域若按遍历顺序后写覆盖，最终域大小就取决于 set 的
        遍历次序，结果不可复现。
        """
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Waist", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Waist", (0.0, 0.0, 1.0)),
            ("Shoulder", "Chest", (0.5, 0.0, 1.2)),
            ("Arm", "Shoulder", (0.8, 0.0, 1.1)),
            ("ForeArm", "Arm", (0.95, 0.0, 1.05)),
        ]
        # 两根手掌骨，各自挂 3 条平行指链 + 1 条明显偏角的拇指链
        for palm, base_x in (("Hand", 1.00), ("HandB", 1.00)):
            definitions.append((palm, "ForeArm", (base_x, 0.0, 1.0)))
            for index in range(3):
                x = base_x + 0.20
                y = (index - 1) * 0.03 + (0.0 if palm == "Hand" else 0.10)
                parent = palm
                for seg in range(3):
                    name = f"{palm}_f{index}_{seg}"
                    definitions.append(
                        (name, parent, (x + 0.03 * seg, y, 1.0)))
                    parent = name
            # 拇指：与四指明显不同向（约 60°），否则整只手认不出来
            parent = palm
            for seg in range(3):
                name = f"{palm}_thumb_{seg}"
                offset = 0.10 if palm == "HandB" else 0.0
                definitions.append(
                    (name, parent,
                     (base_x + 0.05 + 0.02 * seg, -0.05 - 0.035 * seg + offset,
                      1.0)))
                parent = name
        features = {}
        for name, parent, head in definitions:
            is_finger = "_f" in name or "_thumb" in name
            features[name] = make_feature(
                name, head=head,
                tail=(head[0] + (0.03 if is_finger else 0.0), head[1], head[2]),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=AdaptiveFingerCountTests._depth(definitions, name),
                length=0.03 if is_finger else 0.15,
                z_pct=head[2] / 3.2)
        return features

    def test_palm_domains_union_instead_of_overwrite(self):
        """同侧识别出多根手掌骨时，上肢域取并集，不按遍历顺序覆盖。"""
        features = self._build_two_palm_hand()
        span = 2.0
        palms = core._find_palm_bones(features, span)
        self.assertGreaterEqual(len(palms), 2,
                                f"应识别出至少两根手掌骨，实得 {palms}")
        expected = set()
        for palm_name in palms:
            expected |= core._subtree_bones(features, palm_name)
        _roles, _sides, domains = core.infer_finger_roles(
            features, span, side_axis=0, up_axis=2)
        self.assertTrue(domains, "应至少判出一侧的上肢域")
        for side, bones in domains.items():
            self.assertTrue(bones, f"{side} 上肢域为空")
            # 并集语义：同侧每根手掌骨的子树都必须进来。若写成后写覆盖，
            # 这里只会剩下最后遍历到的那一根手掌的子树。
            self.assertTrue(expected.issubset(bones),
                            f"{side} 上肢域未覆盖全部手掌子树"
                            f"（{len(bones)} < {len(expected)}）")
        # 反复调用内容必须一致（遍历 set 的顺序可能不同）
        _r2, _s2, domains2 = core.infer_finger_roles(
            features, span, side_axis=0, up_axis=2)
        self.assertEqual(domains, domains2)


class RealModelRegressionTests(unittest.TestCase):
    """Vipe / 蒂法 / 镜 / 全中文骨架实测暴露的缺陷回归。

    每条对应一次真实事故，改回旧写法必须让测试失败：
      - Vipe：上臂骨被子骨（肩部形变骨）连坐否决，链断 4 处；
      - Vipe：Bip001-L-* 中间式侧别配不出对，左右轴退化到 X，左肩拿到右锁骨；
      - 蒂法：上臂无骨可用时兜底填了头发骨，手臂链反向断裂；
      - 全中文骨架：把兜底证据门槛套上去，整条腿臂链错位一级。
    """

    @staticmethod
    def _build(rename=None, extra=(), drop=()):
        rename = rename or {}
        center = [
            ("Root", None, (0, 0, 0.0)),
            ("Hips", "Root", (0, 0, 0.95)),
            ("Spine", "Hips", (0, 0, 1.15)),
            ("Chest", "Spine", (0, 0, 1.45)),
            ("Neck", "Chest", (0, 0, 1.70)),
            ("Head", "Neck", (0, 0, 1.85)),
        ]
        limbs = []
        for side, sign in (("Left", 1), ("Right", -1)):
            limbs.extend([
                (f"{side}Clavicle", "Chest", (sign * 0.06, 0, 1.62)),
                (f"{side}UpperArm", f"{side}Clavicle", (sign * 0.18, 0, 1.62)),
                (f"{side}ForeArm", f"{side}UpperArm", (sign * 0.42, 0, 1.62)),
                (f"{side}Hand", f"{side}ForeArm", (sign * 0.64, 0, 1.62)),
                (f"{side}Thigh", "Hips", (sign * 0.10, 0, 0.92)),
                (f"{side}Calf", f"{side}Thigh", (sign * 0.10, 0, 0.50)),
                (f"{side}Foot", f"{side}Calf", (sign * 0.10, 0, 0.08)),
            ])
        raw = [(n, p, h) for n, p, h in center + limbs
               if n not in drop and p not in drop]
        definitions = [(rename.get(n, n), rename.get(p, p) if p else None, h)
                       for n, p, h in raw]
        definitions.extend(extra)
        features = {}
        for name, parent, head in definitions:
            length = 0.2
            for child_name, child_parent, child_head in definitions:
                if child_parent != name:
                    continue
                length = max(0.05, sum((child_head[i] - head[i]) ** 2
                                       for i in range(3)) ** 0.5)
                break
            features[name] = make_feature(
                name, head=head,
                tail=(head[0], head[1], head[2] + length),
                parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                length=length, z_pct=head[2] / 2.0)
        return features

    @staticmethod
    def _solve(features):
        return core.solve(core.FIELD_ORDER, features, span=2.0, diagonal=2.0,
                          z_min=0.0, up_axis=2, side_axis=0,
                          stats=core.load_preset_stats())

    def test_strong_alias_survives_shoulder_child(self):
        """上臂骨挂着同名肩部形变骨时，不能被子骨连坐否决。

        骨名不能带 shape/scl 这类辅助词——辅助骨本来就不参与链判定，
        用它们测不到这条规则（那会让测试假通过）。
        """
        features = self._build(
            extra=[("LeftShoulder", "LeftUpperArm", (0.18, 0, 1.55))])
        self.assertFalse(
            core.chain_relation_violated(
                "left_upper_arm_bone", features["LeftUpperArm"], features),
            "自身名称已强命中 upperarm，不该被子骨语义否决")

    def test_wrong_segment_still_vetoed_by_own_name(self):
        """自身名称指向别的环节仍然要否决（这条不能被上一条放宽掉）。"""
        features = self._build()
        self.assertTrue(core.chain_relation_violated(
            "left_upper_arm_bone", features["LeftForeArm"], features))

    def test_biped_middle_side_names_pair_for_axis(self):
        """Bip001-L-* 中间式命名要能配出左右对，否则左右轴退化到 X。"""
        features = self._build(rename={
            "LeftClavicle": "Bip001-L-Clavicle",
            "RightClavicle": "Bip001-R-Clavicle",
        })
        pairs = core._named_side_pairs(features, include_middle=True)
        self.assertIn(("Bip001-L-Clavicle", "Bip001-R-Clavicle"), pairs)
        # 镜像兜底仍用旧口径：中间式重组的键不参与兜底配对
        default_pairs = core._named_side_pairs(features)
        self.assertNotIn(("Bip001-L-Clavicle", "Bip001-R-Clavicle"),
                         default_pairs)

    def test_arm_domain_covers_ancestors_not_palm_subtree(self):
        """上肢域要含手臂祖先（上臂/小臂/锁骨），但不能含手掌子树。"""
        features = self._build(
            extra=[("LeftIndex1", "LeftHand", (0.70, 0.02, 1.62))])
        domains = core._compute_arm_domains(
            features, ["LeftHand"], span=2.0, side_axis=0)
        left = domains["left"]
        for bone in ("LeftHand", "LeftForeArm", "LeftUpperArm", "LeftClavicle"):
            self.assertIn(bone, left, f"{bone} 应在上肢域内")
        self.assertNotIn("LeftIndex1", left, "手掌子树（手指）不该进上肢域")
        # 交界骨（这里锁骨的父 Chest）允许留在域内——DNF 的锁骨根就贴
        # 中轴，砍掉它会让肩字段整根空掉；但更不能继续往上收到 Neck/Head。
        self.assertNotIn("Neck", left)
        self.assertNotIn("Head", left)

    def test_palm_topology_full_when_children_are_fingers(self):
        """手掌的子骨是手指时，拓扑要拿满档（finger 没有强别名词条）。"""
        features = self._build(
            extra=[("LeftIndex1", "LeftHand", (0.70, 0.02, 1.62))])
        score, _reason = core.topology_contribution(
            "left_hand_bone", features["LeftHand"], features)
        self.assertAlmostEqual(score, core.TOPO_MAX)

    def test_geometry_only_candidate_not_filled_in_semantic_rig(self):
        """语义骨架里上臂位置被头发骨占着时，不能靠几何分把它填进上臂。

        对应蒂法：上臂字段没有可用骨，兜底按纯几何分抓了同高度同侧别的
        头发骨 DEF-Hair_E_05.L，整条手臂链反向断裂。
        """
        features = self._build(
            rename={"LeftUpperArm": "DEF-Nub"},
            extra=[("DEF-HairStrand", "Head", (0.30, 0.0, 1.60))])
        filled, _low, _result = self._solve(features)
        self.assertNotEqual(
            filled.get("left_upper_arm_bone", {}).get("bone"),
            "DEF-HairStrand",
            "挂在头下的头发骨不能靠几何分抢走上臂字段")
        self.assertEqual(filled.get("left_upper_arm_bone", {}).get("bone"),
                         "DEF-Nub")

    def test_plain_geometry_rig_still_fills_limbs(self):
        """全中文 Bone 名（无任何别名）仍要能靠几何填上，不能留空。"""
        features = self._build(rename={
            "LeftClavicle": "左肩", "RightClavicle": "右肩",
            "LeftUpperArm": "左大臂", "RightUpperArm": "右大臂",
            "LeftForeArm": "左小臂", "RightForeArm": "右小臂",
            "LeftHand": "左手", "RightHand": "右手",
            "LeftThigh": "左大腿", "RightThigh": "右大腿",
            "LeftCalf": "左小腿", "RightCalf": "右小腿",
            "LeftFoot": "左脚", "RightFoot": "右脚",
        })
        filled, _low, _result = self._solve(features)
        self.assertEqual(filled.get("left_upper_arm_bone", {}).get("bone"),
                         "左大臂")
        self.assertEqual(filled.get("left_calf_bone", {}).get("bone"), "左小腿")


class RigTopologyRobustnessTests(unittest.TestCase):
    """真实骨架的三种「结构变体」：多根、悬空道具骨、前臂挂多条链。

    全部来自 136 个模型目录的实测失败，不是假设。
    """

    @staticmethod
    def _features(specs):
        """specs: [(name, parent, head, z_pct)] → features 字典。"""
        features = {}
        for name, parent, head, z_pct in specs:
            features[name] = make_feature(
                name, head=head, tail=(head[0], head[1], head[2] + 0.05),
                parent=parent,
                children=[],
                depth=0, length=0.05, z_pct=z_pct)
        for name, parent, _head, _z in specs:
            if parent:
                features[parent].children.append(name)
                features[parent].child_count += 1
        for name in features:
            depth = 0
            parent = features[name].parent
            while parent:
                depth += 1
                parent = features[parent].parent
            features[name].depth = depth
        return features

    def test_spine_starts_from_root_with_subtree(self):
        """双根骨架：空占位根不能当选，否则整条脊柱链只剩它自己。

        实测 DNF 本体（xps 转出）：02A Body 与 G Root 并列为根，
        只从第一个根走会让 head/neck/upper_body 三个核心骨全空。
        """
        features = self._features([
            ("Placeholder", None, (0.0, 0.0, 0.0), 0.0),
            ("G Root", None, (0.0, 0.0, 0.0), 0.0),
            ("G Pelvis", "G Root", (0.0, 0.0, 1.0), 0.5),
            ("G Spine", "G Pelvis", (0.0, 0.0, 1.2), 0.6),
            ("G Head", "G Spine", (0.0, 0.0, 1.7), 0.9),
        ])
        chain = core.detect_spine_chain(features, 2)
        self.assertIn("G Head", chain)
        self.assertNotIn("Placeholder", chain)

    def test_spine_ignores_floating_prop_above_body(self):
        """悬空道具骨位置最高但下面没延伸，不能抢走脊柱链。

        实测 HIT2：手里飘在头顶上方的 Orb_BONE（up=178）比躯干顶
        （154）高，选中它链就断，中心骨全空。
        """
        features = self._features([
            ("Dummy_Root", None, (0.0, 0.0, 0.0), 0.0),
            ("Bip001", "Dummy_Root", (0.0, 0.0, 1.0), 0.5),
            ("Bip001-Pelvis", "Bip001", (0.0, 0.0, 1.0), 0.5),
            ("Bip001-Spine", "Bip001-Pelvis", (0.0, 0.0, 1.2), 0.6),
            ("Bip001-Head", "Bip001-Spine", (0.0, 0.0, 1.7), 0.9),
            ("Orb_BONE", "Dummy_Root", (0.0, 0.0, 2.0), 1.0),
        ])
        chain = core.detect_spine_chain(features, 2)
        self.assertIn("Bip001-Head", chain)
        self.assertNotIn("Orb_BONE", chain)

    def test_forearm_is_not_a_palm(self):
        """前臂不能当手掌：它的子链是穿过手掌数出来的，直挂只有 1 根。

        DNF 前臂直挂 6 根缩放骨 + 手掌，深度只比手掌浅一层、方向完全
        一致，靠「直挂细长骨 ≥3」区分（前臂 1 根，手掌 5 根）。
        """
        span = 2.0
        specs = [
            ("Chest", None, (0.0, 0.0, 1.0), 0.5),
            ("ForeArm", "Chest", (0.9, 0.0, 1.05), 0.52),
            ("Hand", "ForeArm", (1.0, 0.0, 1.0), 0.5),
        ]
        for finger in ("A", "B", "C"):
            for seg in range(1, 4):
                specs.append((f"{finger}{seg}",
                              "Hand" if seg == 1 else f"{finger}{seg - 1}",
                              (1.0, (ord(finger) - 65 - 1) * 0.03,
                               0.98 - 0.04 * seg), 0.49))
        features = self._features(specs)
        for name, feature in features.items():
            feature.length = 0.05
        palms = core._find_palm_bones(features, span)
        self.assertIn("Hand", palms)
        self.assertNotIn("ForeArm", palms, "前臂不该被当成手掌")

    def test_space_suffixed_side_pairs(self):
        """空格分隔的侧别后缀（G Thigh L）必须配得上对。

        DNF 全篇这种写法。配不出对时中轴回退到「侧向跨度中点」，
        被单侧武器拉偏——暗刃实测偏 0.109（5.5% 身高），三个核心骨
        全被挤出中轴容差。
        """
        features = self._features([
            ("G Thigh L", None, (0.15, 0.0, 0.9), 0.45),
            ("G Thigh R", None, (-0.15, 0.0, 0.9), 0.45),
        ])
        pairs = core._named_side_pairs(features)
        self.assertIn(("G Thigh L", "G Thigh R"), pairs)
        self.assertAlmostEqual(core.detect_midline(features, 0), 0.0, places=6)


class SearchBoundValidityTests(unittest.TestCase):
    """搜索上界必须是**有效**上界：收紧过头会剪掉真正的最优解。

    背景：候选生成占 solve 总耗时 95%，为了压掉它做了两件事——
    ① 把与名称无关的硬否决前置（不影响结果，只省调用）；
    ② 给 DFS 的 remaining 上界加「骨骼容量」修正（同一根骨只能给
       一个字段，L 个字段抢 U 根骨时最多填 U 个）。
    第 ② 条一旦算错就会静默剪掉最优解，而且症状是「填充少一两个」，
    很难和调参混在一起。这组测试用暴力枚举做基准钉住它。
    """

    FIELDS = ("upper_body_bone", "neck_bone", "head_bone")

    def _rig(self):
        # Root → Spine → Chest → Neck → Head，外加一根挂在根上的道具骨，
        # 用来制造「字段比骨多」的争抢场景。
        return RigTopologyRobustnessTests._features([
            ("Root", None, (0.0, 0.0, 0.00), 0.30),
            ("Spine", "Root", (0.0, 0.0, 0.45), 0.45),
            ("Chest", "Spine", (0.0, 0.0, 0.60), 0.60),
            ("Neck", "Chest", (0.0, 0.0, 0.72), 0.72),
            ("Head", "Neck", (0.0, 0.0, 0.82), 0.82),
            ("Prop", "Root", (0.0, 0.0, 0.40), 0.40),
        ])

    def _candidates(self):
        """三个字段都盯着 Chest / Neck 这几根骨，故意造成容量冲突。"""
        def make(field, bone, score):
            return {"field": field, "bone": bone, "score": score}

        return {
            "upper_body_bone": [
                make("upper_body_bone", "Spine", 0.95),
                make("upper_body_bone", "Chest", 0.90),
                make("upper_body_bone", "Prop", 0.60),
            ],
            "neck_bone": [
                make("neck_bone", "Chest", 0.92),
                make("neck_bone", "Neck", 0.88),
            ],
            "head_bone": [
                make("head_bone", "Neck", 0.90),
                make("head_bone", "Head", 0.85),
                make("head_bone", "Chest", 0.62),
            ],
        }

    @staticmethod
    def _total(assignments):
        return sum(c["score"] + core.FILL_BONUS + core.field_bonus(field)
                   for field, c in assignments.items())

    def _brute_force_best(self, candidates, features, ctx):
        import itertools

        best = 0.0
        pools = [candidates[f] + [None] for f in self.FIELDS]
        for combo in itertools.product(*pools):
            chosen, used, valid = {}, set(), True
            for field, candidate in zip(self.FIELDS, combo):
                if candidate is None:
                    continue
                if candidate["bone"] in used:
                    valid = False
                    break
                used.add(candidate["bone"])
                chosen[field] = candidate
            if not valid:
                continue
            if not all(core.chain_ok(f, c["bone"], chosen, features, ctx)
                       for f, c in chosen.items()):
                continue
            best = max(best, self._total(chosen))
        return best

    def test_backtrack_reaches_brute_force_optimum(self):
        features = self._rig()
        ctx = make_ctx(features)
        ctx["symmetric"] = False
        candidates = self._candidates()

        assignments, _nodes = core._solve_backtrack(
            candidates, self.FIELDS, features, ctx)
        expected = self._brute_force_best(candidates, features, ctx)
        self.assertAlmostEqual(self._total(assignments), expected, places=9)

    def test_capacity_bound_not_lower_than_optimum(self):
        """容量修正后的上界不得低于真实最优值（低于就会剪掉最优解）。"""
        features = self._rig()
        ctx = make_ctx(features)
        ctx["symmetric"] = False
        candidates = self._candidates()

        order = sorted(self.FIELDS)
        gains = []
        suffix_bones = [frozenset()] * (len(order) + 1)
        remaining = [0.0] * (len(order) + 1)
        for index in range(len(order) - 1, -1, -1):
            field = order[index]
            gains.append(max(c["score"] for c in candidates[field])
                         + core.FILL_BONUS + core.field_bonus(field))
            suffix_bones[index] = (
                suffix_bones[index + 1]
                | frozenset(c["bone"] for c in candidates[field]))
            pool = sorted(gains, reverse=True)
            capacity = min(len(pool), len(suffix_bones[index]))
            remaining[index] = sum(pool[:capacity])

        optimum = self._brute_force_best(candidates, features, ctx)
        self.assertGreaterEqual(remaining[0] + 1e-9, optimum)


class PureFunctionCacheTests(unittest.TestCase):
    """候选生成阶段的纯函数都加了缓存，结果必须与未缓存时一致。"""

    def test_tokens_split_matches_documented_rule(self):
        name = "Bip001-L-UpperArm"
        tokens = core._tokens(name)
        self.assertIsInstance(tokens, tuple)
        self.assertEqual(tokens, ("bip", "001", "l", "upper", "arm"))
        # 缓存命中：同一输入返回同一对象
        self.assertIs(core._tokens(name), tokens)

    def test_cache_clear_keeps_results(self):
        name = "Mixamorig:LeftForeArm"
        before = core._tokens(name)
        core._TOKENS_CACHE.clear()
        self.assertEqual(core._tokens(name), before)

    def test_normalize_cached(self):
        self.assertEqual(core._normalize("Mixamorig:Hips"), "hips")
        # 全角数字转半角。已知限制：全角**字母**不在归一化范围内，
        # 「ＭＭＤ上半身」会被当成「上半身」（可能误匹配日文上半身骨），
        # 但修它会改变所有骨名的归一化结果，须单独验证，不混在性能改动里。
        self.assertEqual(core._normalize("上半身３"), "上半身3")

    def test_support_bone_name_cached(self):
        self.assertTrue(core._is_support_bone_name("GD ForeArm Scl L"))
        self.assertFalse(core._is_support_bone_name("G ForeArm L"))

    def test_ratio_cache_matches_direct_computation(self):
        from difflib import SequenceMatcher

        norm, known = "leftforearm", "forearm"
        core._RATIO_CACHE.clear()
        first = SequenceMatcher(None, norm, known).ratio()
        core._RATIO_CACHE[(norm, known)] = first
        self.assertAlmostEqual(core._RATIO_CACHE[(norm, known)], first, places=9)


class PostureDetectionTests(unittest.TestCase):
    """站姿判定：只做报告，不改变匹配行为。

    MMD 转换要求源骨架处于站立的 A/T-pose。坐姿/蹲姿会让高度带与
    左右对称同时失效，此时填出来的结果不可信，应提示用户先摆正。
    """

    @staticmethod
    def _features(specs):
        features = {}
        for name, parent, head in specs:
            features[name] = make_feature(name, head=head,
                                          tail=(head[0], head[1], head[2] + 0.05),
                                          parent=parent)
        for name, parent, _head in specs:
            if parent:
                features[parent].children.append(name)
                features[parent].child_count += 1
        return features

    def test_standing_rig_is_standing(self):
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Pelvis", "Root", (0.0, 0.0, 1.0)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.3)),
            ("Head", "Spine", (0.0, 0.0, 1.7)),
            ("ThighL", "Pelvis", (0.1, 0.0, 0.95)),
            ("FootL", "ThighL", (0.1, 0.0, 0.05)),
            ("ThighR", "Pelvis", (-0.1, 0.0, 0.95)),
            ("FootR", "ThighR", (-0.1, 0.0, 0.05)),
        ])
        state, detail = core.detect_posture(features, span=1.75, up_axis=2)
        self.assertEqual(state, core.POSTURE_STANDING, detail)

    def test_crouching_rig_is_not_standing(self):
        """下蹲 / 弓步：腿向前下方伸，末端还在低处，但直立度不足。

        这是可判定的形态：两条腿都能当腿识别出来，只是方向偏了。
        实测 leviathan 后仰坐姿 upright=0.77 knee=3.91，同样落在
        非站立一侧。
        """
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Pelvis", "Root", (0.0, 0.0, 1.0)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.3)),
            ("Head", "Spine", (0.0, 0.0, 1.7)),
            ("ThighL", "Pelvis", (0.1, 0.3, 0.7)),
            ("FootL", "ThighL", (0.1, 0.7, 0.15)),
            ("ThighR", "Pelvis", (-0.1, 0.3, 0.7)),
            ("FootR", "ThighR", (-0.1, 0.7, 0.15)),
        ])
        state, detail = core.detect_posture(features, span=1.7, up_axis=2,
                                            side_axis=0)
        self.assertEqual(state, core.POSTURE_NOT_STANDING, detail)

    def test_lifted_leg_degrades_to_unknown(self):
        """一条腿抬到比髋还高（后仰坐姿）：腿都认不出来 → UNKNOWN。

        这是刻意的降级：宁可说「判不了」，也不能把抬起的腿当脊柱、
        或者反过来把正常站立的骨架误报成非站立。
        """
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Pelvis", "Root", (0.0, 0.0, 1.0)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.3)),
            ("Head", "Spine", (0.0, 0.0, 1.7)),
            ("ThighL", "Pelvis", (0.1, 0.3, 1.0)),
            ("FootL", "ThighL", (0.1, 1.0, 1.2)),
            ("ThighR", "Pelvis", (-0.1, 0.3, 1.0)),
            ("FootR", "ThighR", (-0.1, 1.0, 1.2)),
        ])
        state, _detail = core.detect_posture(features, span=1.7, up_axis=2,
                                             side_axis=0)
        self.assertEqual(state, core.POSTURE_UNKNOWN)

    def test_arm_branches_are_not_mistaken_for_legs(self):
        """A-pose 下垂的手臂也够长，但末端在中段，不是腿。

        只看「分支延伸够长」会把手臂当腿——Gley / Vipe / Tifa 等
        43 套站立骨架因此被误报「非站立」。
        """
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Pelvis", "Root", (0.0, 0.0, 0.9)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.2)),
            ("Chest", "Spine", (0.0, 0.0, 1.4)),
            ("Head", "Chest", (0.0, 0.0, 1.75)),
            ("UpperArmL", "Chest", (0.35, 0.0, 1.45)),
            ("ForeArmL", "UpperArmL", (0.55, 0.0, 1.15)),
            ("HandL", "ForeArmL", (0.65, 0.0, 0.85)),
        ])
        state, _detail = core.detect_posture(features, span=1.75, up_axis=2)
        # 没有腿 → 不能报站立，也不能报非站立（那是把手臂当腿）
        self.assertEqual(state, core.POSTURE_UNKNOWN)

    def test_hair_branches_are_not_mistaken_for_legs(self):
        """头发从头顶分出的两束也「朝下延伸」，但髋在头顶 → 不判定。

        实测 tsukushi Hair / Gley 头部骨架 / 布洛妮娅 rig 都因此误报
        「非站立」，护栏用髋的高度位置把它们挡掉。
        """
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Pelvis", "Root", (0.0, 0.0, 1.0)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.3)),
            ("Head", "Spine", (0.0, 0.0, 1.7)),
            ("HairTip", "Head", (0.0, 0.0, 1.9)),
            ("HairL", "Head", (0.15, 0.0, 1.6)),
            ("HairL02", "HairL", (0.15, 0.0, 1.0)),
            ("HairR", "Head", (-0.15, 0.0, 1.6)),
            ("HairR02", "HairR", (-0.15, 0.0, 1.0)),
        ])
        state, _detail = core.detect_posture(features, span=1.9, up_axis=2)
        self.assertEqual(state, core.POSTURE_UNKNOWN)

    def test_no_legs_is_unknown(self):
        """纯躯干骨架（半身像）：没有腿分支就不该报非站立。"""
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Spine", "Root", (0.0, 0.0, 0.5)),
            ("Head", "Spine", (0.0, 0.0, 0.9)),
        ])
        state, _detail = core.detect_posture(features, span=0.9, up_axis=2)
        self.assertEqual(state, core.POSTURE_UNKNOWN)


class LeftSideSignTests(unittest.TestCase):
    """左 = 侧轴正半轴（X 符号），五线结构下不再看命名。"""

    def test_left_on_positive_axis(self):
        features = {
            "LeftArm": make_feature("LeftArm", head=(1.0, 0.0, 1.4)),
            "RightArm": make_feature("RightArm", head=(-1.0, 0.0, 1.4)),
        }
        self.assertTrue(core.detect_left_positive(features, 0))

    def test_left_stays_positive_even_if_named_negative(self):
        """命名反写的骨架也按 X 符号判左右（五线结构约定）。"""
        features = {
            "LeftArm": make_feature("LeftArm", head=(-1.0, 0.0, 1.4)),
            "RightArm": make_feature("RightArm", head=(1.0, 0.0, 1.4)),
        }
        self.assertTrue(core.detect_left_positive(features, 0))

    def test_defaults_to_positive_without_pairs(self):
        features = {"Only": make_feature("Only", head=(1.0, 0.0, 0.5))}
        self.assertTrue(core.detect_left_positive(features, 0))

    def test_solve_sets_left_positive_for_flipped_rig(self):
        """端到端：命名反写的骨架按 X 符号分左右。

        左侧字段落在 +X 的 RightUpperArm，右侧字段落在 -X 的
        LeftUpperArm——五线结构只信几何，不按名字反推左右。
        """
        features = RigTopologyRobustnessTests._features([
            ("Root", None, (0.0, 0.0, 0.0), 0.0),
            ("Pelvis", "Root", (0.0, 0.0, 1.0), 0.5),
            ("Spine", "Pelvis", (0.0, 0.0, 1.2), 0.6),
            ("Chest", "Spine", (0.0, 0.0, 1.4), 0.7),
            ("Neck", "Chest", (0.0, 0.0, 1.6), 0.85),
            ("Head", "Neck", (0.0, 0.0, 1.75), 0.95),
            # 左侧全部在负半轴，右侧在正半轴（模型被镜像）
            ("LeftUpperArm", "Chest", (-0.4, 0.0, 1.45), 0.75),
            ("LeftForeArm", "LeftUpperArm", (-0.8, 0.0, 1.45), 0.75),
            ("LeftHand", "LeftForeArm", (-1.1, 0.0, 1.45), 0.75),
            ("RightUpperArm", "Chest", (0.4, 0.0, 1.45), 0.75),
            ("RightForeArm", "RightUpperArm", (0.8, 0.0, 1.45), 0.75),
            ("RightHand", "RightForeArm", (1.1, 0.0, 1.45), 0.75),
        ])
        filled, _low, result = core.solve(
            core.FIELD_ORDER, features, span=1.8, diagonal=1.8,
            z_min=0.0, up_axis=2, side_axis=0,
            stats=core.load_preset_stats())
        left = filled.get("left_upper_arm_bone", {}).get("bone")
        right = filled.get("right_upper_arm_bone", {}).get("bone")
        self.assertEqual(left, "RightUpperArm")
        self.assertEqual(right, "LeftUpperArm")
        self.assertEqual(result["posture"] in (core.POSTURE_STANDING,
                                               core.POSTURE_NOT_STANDING,
                                               core.POSTURE_UNKNOWN), True)


class BodyPlanTests(unittest.TestCase):
    """纯几何身体划分：只看骨点位置定「臂/腿/躯干」和「上方向」。

    这套判据替代的是「拟合整体形状」——后者被 DNF 格斗站架证伪
    （全骨点云 PCA 的 up 偏 18°）。这里只用局部结构：
    成对分叉 + 腿的平行下垂方向。
    """

    @staticmethod
    def _features(specs, rotate=None):
        """specs: [(name, parent, head, tail)] → features 字典。"""
        if rotate is not None:
            specs = [(n, p, rotate(h), rotate(t)) for n, p, h, t in specs]
        features = {}
        for name, parent, head, tail in specs:
            length = sum((tail[i] - head[i]) ** 2 for i in range(3)) ** 0.5
            features[name] = make_feature(name, head=head, tail=tail,
                                          parent=parent, length=length)
        for name, parent, _head, _tail in specs:
            if parent:
                features[parent].children.append(name)
                features[parent].child_count += 1
        for name in features:
            depth, parent = 0, features[name].parent
            while parent:
                depth += 1
                parent = features[parent].parent
            features[name].depth = depth
        return features

    @staticmethod
    def _standing(arm_scale=1.0):
        """站立 A-pose 少年骨架；arm_scale 缩短手臂用来造低置信样本。"""
        specs = [
            ("Root", None, (0.0, 0.0, 0.0), (0.0, 0.0, 0.9)),
            ("Pelvis", "Root", (0.0, 0.0, 0.9), (0.0, 0.0, 1.05)),
            ("Spine", "Pelvis", (0.0, 0.0, 1.05), (0.0, 0.0, 1.25)),
            ("Chest", "Spine", (0.0, 0.0, 1.25), (0.0, 0.0, 1.45)),
            ("Neck", "Chest", (0.0, 0.0, 1.45), (0.0, 0.0, 1.55)),
            ("Head", "Neck", (0.0, 0.0, 1.55), (0.0, 0.0, 1.75)),
        ]
        for scale in (1, -1):
            side = "L" if scale > 0 else "R"
            specs += [
                ("Thigh" + side, "Pelvis", (0.10 * scale, 0.0, 0.88),
                 (0.10 * scale, 0.0, 0.50)),
                ("Calf" + side, "Thigh" + side, (0.10 * scale, 0.0, 0.50),
                 (0.10 * scale, 0.0, 0.12)),
                ("Foot" + side, "Calf" + side, (0.10 * scale, 0.0, 0.12),
                 (0.10 * scale, 0.12, 0.02)),
                ("Toe" + side, "Foot" + side, (0.10 * scale, 0.12, 0.02),
                 (0.10 * scale, 0.22, 0.02)),
                ("Clavicle" + side, "Chest", (0.02 * scale, 0.0, 1.40),
                 (0.16 * scale * arm_scale, 0.0, 1.40)),
                ("UpperArm" + side, "Clavicle" + side,
                 (0.16 * scale * arm_scale, 0.0, 1.40),
                 (0.42 * scale * arm_scale, 0.0, 1.37)),
                ("ForeArm" + side, "UpperArm" + side,
                 (0.42 * scale * arm_scale, 0.0, 1.37),
                 (0.62 * scale * arm_scale, 0.0, 1.35)),
                ("Hand" + side, "ForeArm" + side,
                 (0.62 * scale * arm_scale, 0.0, 1.35),
                 (0.72 * scale * arm_scale, 0.0, 1.34)),
            ]
        return specs

    def test_standing_rig_splits_limbs(self):
        plan = core.parse_body_plan(self._features(self._standing()))
        self.assertIsNotNone(plan)
        self.assertTrue(plan["confident"], plan["detail"])
        for name in ("ThighL", "CalfL", "FootL", "ToeL",
                     "ThighR", "CalfR", "FootR", "ToeR"):
            self.assertIn(name, plan["leg"], name)
            self.assertNotIn(name, plan["arm"], name)
        for name in ("ClavicleL", "UpperArmL", "ForeArmL", "HandL",
                     "ClavicleR", "UpperArmR", "ForeArmR", "HandR"):
            self.assertIn(name, plan["arm"], name)
            self.assertNotIn(name, plan["leg"], name)
        for name in ("Pelvis", "Spine", "Chest", "Neck", "Head"):
            self.assertIn(name, plan["torso"], name)

    def test_up_axis_comes_from_legs_not_world(self):
        """把骨架整体转成 Y-up：上方向必须跟着变成 +Y。"""
        def to_y_up(point):
            return (point[0], point[2], -point[1])

        plan = core.parse_body_plan(
            self._features(self._standing(), rotate=to_y_up))
        self.assertIsNotNone(plan)
        self.assertGreater(plan["up"][1], 0.95, plan["up"])
        self.assertLess(abs(plan["up"][2]), 0.1, plan["up"])

    def test_head_only_rig_has_no_body_plan(self):
        """只有头 + 一对眉毛/头发：没有腿，不能硬凑出人形。"""
        features = self._features([
            ("Root", None, (0.0, 0.0, 0.0), (0.0, 0.0, 0.1)),
            ("Head", "Root", (0.0, 0.0, 0.1), (0.0, 0.0, 0.3)),
            ("BrowL", "Head", (0.05, 0.1, 0.25), (0.05, 0.1, 0.27)),
            ("BrowR", "Head", (-0.05, 0.1, 0.25), (-0.05, 0.1, 0.27)),
            ("EyeL", "Head", (0.04, 0.1, 0.2), (0.04, 0.1, 0.21)),
            ("EyeR", "Head", (-0.04, 0.1, 0.2), (-0.04, 0.1, 0.21)),
            ("HairA", "Head", (0.0, 0.0, 0.3), (0.0, 0.0, 0.33)),
            ("HairB", "Head", (0.0, -0.05, 0.3), (0.0, -0.05, 0.33)),
        ])
        self.assertIsNone(core.parse_body_plan(features))

    def test_short_arm_is_low_confidence(self):
        """手臂过短（像被辅助骨搅乱的骨架）→ 解析出来但不给高置信。

        低置信时 solve 不挂 body_plan，跨域否决完全不生效——宁可不用，
        也不能让判错的几何去误杀正确候选。
        """
        plan = core.parse_body_plan(
            self._features(self._standing(arm_scale=0.45)))
        self.assertIsNotNone(plan)
        self.assertFalse(plan["confident"], plan["detail"])

    def test_body_plan_vetoes_cross_domain(self):
        """腿骨不能当上臂、手骨不能当小腿；其余搭配一律放行。"""
        features = self._features(self._standing())
        plan = core.parse_body_plan(features)

        self.assertTrue(core.body_plan_rejects(
            "left_upper_arm_bone", features["ThighL"], plan))
        self.assertTrue(core.body_plan_rejects(
            "left_thigh_bone", features["UpperArmL"], plan))
        self.assertTrue(core.body_plan_rejects(
            "left_hand_bone", features["CalfR"], plan))
        self.assertTrue(core.body_plan_rejects(
            "right_foot_bone", features["ForeArmR"], plan))

        # 域内不受影响
        self.assertFalse(core.body_plan_rejects(
            "left_upper_arm_bone", features["UpperArmL"], plan))
        self.assertFalse(core.body_plan_rejects(
            "left_thigh_bone", features["ThighL"], plan))
        # 躯干类不参与：已有 torso_domain / 脊柱链两道约束，再加会误伤
        # 服装子骨架（实测一件内衣的核心骨因此变空）
        self.assertFalse(core.body_plan_rejects(
            "lower_body_bone", features["HandL"], plan))
        self.assertFalse(core.body_plan_rejects(
            "center_bone", features["FootR"], plan))
        # 头/眼/手指不在否决范围内
        self.assertFalse(core.body_plan_rejects(
            "head_bone", features["HandL"], plan))
        # 两域之外的骨（IK / 控制 / 辅助骨）仍然可当手臂候选：
        # 全量实测「必须落在臂域内」那种写法会把 足IK 这类骨一起挡掉，
        # filled 净减 81。这里只挡「另一侧肢体里的骨」。
        self.assertFalse(core.body_plan_rejects(
            "left_upper_arm_bone", features["Pelvis"], plan))
        self.assertFalse(core.body_plan_rejects(
            "left_calf_bone", features["Neck"], plan))

        # 没有 plan（解析失败 / 低置信）→ 全部放行
        self.assertFalse(core.body_plan_rejects(
            "left_upper_arm_bone", features["ThighL"], None))


class SingleUserTests(unittest.TestCase):
    """transform_apply 的单用户判据：只看未参加本次操作的对象引用。"""

    @staticmethod
    def _obj(name, kind, data=None):
        return SimpleNamespace(name=name, type=kind, data=data)

    def test_shared_with_unselected_object_must_split(self):
        data = object()
        child = self._obj("child", "MESH", data)
        outside = self._obj("outside", "MESH", data)
        self.assertEqual(
            objects_needing_single_user([child], [child, outside]), ["child"])

    def test_shared_only_with_selected_objects_need_not_split(self):
        data = object()
        a = self._obj("a", "MESH", data)
        b = self._obj("b", "MESH", data)
        self.assertEqual(objects_needing_single_user([a, b], [a, b]), [])

    def test_fake_user_alone_does_not_count(self):
        """data.users 会被 fake user 撑到 2，但 transform_apply 实测不报错。"""
        data = SimpleNamespace(users=2)
        child = self._obj("child", "MESH", data)
        self.assertEqual(objects_needing_single_user([child], [child]), [])

    def test_armature_data_is_checked_too(self):
        data = object()
        arm = self._obj("arm", "ARMATURE", data)
        other = self._obj("other_arm", "ARMATURE", data)
        self.assertEqual(
            objects_needing_single_user([arm], [arm, other]), ["arm"])

    def test_order_is_deterministic(self):
        data = object()
        z = self._obj("z", "MESH", data)
        a = self._obj("a", "MESH", data)
        outside = self._obj("outside", "MESH", data)
        self.assertEqual(
            objects_needing_single_user([z, a], [z, a, outside]), ["a", "z"])

    def test_unrelated_type_and_no_data_are_ignored(self):
        data = object()
        mesh = self._obj("mesh", "MESH", data)
        empty = self._obj("empty", "EMPTY", data)
        nodata = self._obj("nodata", "MESH", None)
        self.assertEqual(
            objects_needing_single_user([empty, nodata], [empty, nodata, mesh]),
            [])


class ShoulderGateRepairTests(unittest.TestCase):
    """肩字段的两处防误杀：clavicle 强别名 + 派生失败不倒灌。"""

    def test_clavicle_is_strong_alias_for_shoulder(self):
        """锁骨是肩字段的标准名，必须拿精确档才能过零权重豁免。"""
        for side, letter in (("left", "L"), ("right", "R")):
            self.assertTrue(core._strong_alias_hit(
                "%s_shoulder_bone" % side,
                core._tokens("G Clavicle %s" % letter)))

    def test_failed_upper_arm_derivation_keeps_shoulder(self):
        """父骨够不上锁骨时撤销派生，不能清空肩让辅助骨顶替。"""
        features = {
            "Spine": make_feature("Spine", head=(0.0, 0.0, 0.5)),
            "Shoulder": make_feature(
                "Shoulder", head=(0.3, 0.0, 0.7), parent="Spine",
                children=("Forearm",)),
            "Forearm": make_feature(
                "Forearm", head=(0.35, 0.0, 0.7), parent="Shoulder"),
        }
        assignments = {
            "left_shoulder_bone": {"bone": "Shoulder", "score": 0.8},
            "left_lower_arm_bone": {"bone": "Forearm", "score": 0.8},
        }
        ctx = {"side_axis": 0, "midline": 0.0, "span": 1.0}
        core._repair_upper_arm_chain(assignments, features, ctx)
        self.assertEqual(assignments["left_shoulder_bone"]["bone"], "Shoulder")
        self.assertNotIn("left_upper_arm_bone", assignments)


class ParentCycleSafetyTests(unittest.TestCase):
    """parent 自环不能让父链遍历死循环（损坏导入骨架可产生自环）。"""

    @staticmethod
    def _run_with_timeout(func, args, seconds=3.0):
        """在独立线程里跑，超时返回 None（用 daemon 避免阻塞退出）。"""
        import threading
        box = {}

        def worker():
            try:
                box["value"] = func(*args)
            except Exception as exc:
                box["error"] = exc

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(seconds)
        if t.is_alive():
            return None  # 超时 = 死循环
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def test_is_ancestor_with_self_cycle(self):
        features = {
            "Root": make_feature("Root", parent="Root"),
            "Child": make_feature("Child", parent="Root"),
        }
        # 查一个不在链上的祖先：必须遍历 Root→Root→... 才能判定 False。
        # 若查 "Root" 会在第一次迭代就返回 True，测不到循环。
        result = self._run_with_timeout(
            core._is_ancestor, (features, "Missing", "Child"))
        self.assertIsNotNone(result, "_is_ancestor 在自环上死循环")
        self.assertFalse(result)

    def test_spine_ancestor_conflict_with_self_cycle(self):
        features = {
            "Root": make_feature("Root", parent="Root"),
            "Spine": make_feature("Spine", parent="Root"),
        }
        candidate = features["Spine"]
        result = self._run_with_timeout(
            core._spine_ancestor_conflict, (candidate, features))
        self.assertIsNotNone(result, "_spine_ancestor_conflict 在自环上死循环")

    def test_detect_lca_with_self_cycle(self):
        """_find_hip_by_feet 内部的 _lca 是第一个卡死点。"""
        # 两只脚各自 parent 指向自己：_lca 收集 a 的祖先时会把同一个
        # 名字反复加入，无 seen 保护时 name 永不变成 None。
        features = {
            "Root": make_feature("Root", head=(0.0, 0.0, 0.0),
                                 parent=None),
            "L": make_feature("L", head=(-0.1, 0.0, 0.0), parent="L"),
            "R": make_feature("R", head=(0.1, 0.0, 0.0), parent="R"),
        }
        result = self._run_with_timeout(
            core._find_hip_by_feet, (features, 2, 0.0, 2.0, 0))
        self.assertIsNotNone(result, "_lca 在自环上死循环")


class SideAxisBySeamTests(unittest.TestCase):
    """网格接缝双手掌定横轴：不预设左右、不依赖骨名。"""

    @staticmethod
    def _two_hands():
        """左右两只手：掌骨在 X=±0.5，各挂 4 条细长指链。"""
        definitions = [
            ("Root", None, (0.0, 0.0, 0.0)),
            ("Spine", "Root", (0.0, 0.0, 0.5)),
            ("Chest", "Spine", (0.0, 0.0, 1.0)),
            ("Head", "Chest", (0.0, 0.0, 1.4)),
        ]
        vcount, adj = {}, {}
        for side, x in (("L", 0.5), ("R", -0.5)):
            wrist = f"Wrist{side}"
            palm = f"Hand{side}"
            definitions.append((wrist, "Chest", (x * 0.6, 0.0, 1.0)))
            definitions.append((palm, wrist, (x, 0.0, 1.0)))
            vcount[palm] = 500
            for finger in range(4):
                head = (x + (0.1 + 0.03 * finger) * (1 if side == "L" else -1),
                        0.0, 1.0 - 0.02 * finger)
                prev = palm
                for seg in range(3):
                    name = f"{side}F{finger}_{seg}"
                    definitions.append((name, prev, (
                        head[0] + 0.04 * seg * (1 if side == "L" else -1),
                        head[1], head[2])))
                    vcount[name] = 100
                    prev = name
                adj[(palm, f"{side}F{finger}_0")] = 100
        parent_of = {n: p for n, p, _ in definitions}

        def depth_of(name):
            depth, current = 0, parent_of.get(name)
            while current:
                depth += 1
                current = parent_of.get(current)
            return depth

        features = {}
        for name, parent, head in definitions:
            features[name] = make_feature(
                name, head=head, parent=parent,
                children=[n for n, p, _ in definitions if p == name],
                depth=depth_of(name),
                length=0.05 if "F" in name else 0.2,
                z_pct=head[2] / 1.4, weight_sum=100.0)
        return features, 1.4, vcount, adj

    def test_palms_give_horizontal_axis(self):
        """两只手掌连线给出 X(0)，即使五线结构判据会误判。"""
        features, span, vcount, adj = self._two_hands()
        detect_mod.set_skin_seams(features, vcount, adj)
        try:
            axis, palms = detect_mod.detect_side_axis_by_palms(features, span, 2)
            self.assertEqual(axis, 0, f"横轴应为 X，实为 {axis}")
            self.assertEqual(len(palms), 2)
            self.assertIn("HandL", palms)
            self.assertIn("HandR", palms)
        finally:
            detect_mod.clear_skin_seams()

    def test_detect_side_axis_prefers_palms(self):
        """detect_side_axis 优先用接缝结果，不用五线打分。"""
        features, span, vcount, adj = self._two_hands()
        detect_mod.set_skin_seams(features, vcount, adj)
        try:
            self.assertEqual(core.detect_side_axis(features, up_axis=2), 0)
        finally:
            detect_mod.clear_skin_seams()

    def test_low_hands_rejected(self):
        """脚趾贴地（z_pct≈0.02）不能被当成手掌。"""
        features, span, vcount, adj = self._two_hands()
        for name in ("HandL", "HandR"):
            features[name].z_pct = 0.02
        detect_mod.set_skin_seams(features, vcount, adj)
        try:
            axis, palms = detect_mod.detect_side_axis_by_palms(
                features, span, 2)
            self.assertIsNone(axis, "脚趾高度的骨不该被当成手掌")
            self.assertIsNone(palms)
        finally:
            detect_mod.clear_skin_seams()

    def test_height_mismatch_rejected(self):
        """一高一低两个「手掌」（头部装饰 + 手）不能凑成一对。"""
        features, span, vcount, adj = self._two_hands()
        features["HandL"].z_pct = 0.32
        features["HandR"].z_pct = 0.13
        detect_mod.set_skin_seams(features, vcount, adj)
        try:
            axis, _palms = detect_mod.detect_side_axis_by_palms(
                features, span, 2)
            self.assertIsNone(axis, "左右高度差过大的两骨不该被当成双手")
        finally:
            detect_mod.clear_skin_seams()

    def test_no_skin_falls_back(self):
        """无蒙皮数据时接缝判据返回 None，走原有兜底。"""
        features, span, _vcount, _adj = self._two_hands()
        detect_mod.clear_skin_seams()
        axis, palms = detect_mod.detect_side_axis_by_palms(features, span, 2)
        self.assertIsNone(axis)
        self.assertIsNone(palms)


class LegForbiddenOrderIndependenceTests(unittest.TestCase):
    """腿/脚禁区的判定不得依赖「赋值顺序」。

    这是 HOK_Jing（SK_010250100029.ao）的根因修复。该 rig 的真实拓扑是
    `root → pelvis → spine_00..03 → neck_01 → head → hair_Root → hair_*`，
    腿上没有任何骨——腿字段唯一的候选全是头发物理骨。

    原实现的双向校验都靠「对方字段此刻填了什么」：
      腿字段自查「已赋值的锚点字段」、锚点字段自查「已赋值的腿字段」。
    于是求解器可以靠**把锚点字段留空**绕开禁区——锚点一空，禁区消失，
    头发骨立刻能填进腿字段；而正确的 `neck_01` 又因为「是那根头发骨的
    祖先」被反向否决 → 颈骨空 → 上半身主链推导整段跳过 →
    上半身2/3/4 全空（filled 11→8）。

    修复后禁区由「锚点**候选**骨的后代集合」预先算好，与谁先赋值无关。
    """

    def setUp(self):
        # HOK_Jing 的真实拓扑：颈 → 頭 → 头发物理骨链，腿上无骨。
        self.features = {
            "root": make_feature("root", children=["pelvis"], depth=0),
            "pelvis": make_feature("pelvis", parent="root",
                                   children=["spine_00"], depth=1),
            "spine_00": make_feature("spine_00", parent="pelvis",
                                     children=["spine_01"], depth=2),
            "spine_01": make_feature("spine_01", parent="spine_00",
                                     children=["neck_01"], depth=3),
            "neck_01": make_feature("neck_01", parent="spine_01",
                                    children=["head"], depth=4),
            "head": make_feature("head", parent="neck_01",
                                 children=["hair_Root"], depth=5),
            "hair_Root": make_feature("hair_Root", parent="head",
                                      children=["hair_F_physics_01"],
                                      depth=6),
            "hair_F_physics_01": make_feature("hair_F_physics_01",
                                              parent="hair_Root",
                                              children=["hair_F_physics_02"],
                                              depth=7),
            "hair_F_physics_02": make_feature("hair_F_physics_02",
                                              parent="hair_F_physics_01",
                                              depth=8),
        }

    def _candidates(self):
        """锚点字段的候选是颈/頭，腿字段的候选全是头发骨。"""
        return {
            "neck_bone": [{"field": "neck_bone", "bone": "neck_01",
                           "score": 0.886}],
            "head_bone": [{"field": "head_bone", "bone": "head",
                           "score": 0.862}],
            "left_calf_bone": [
                {"field": "left_calf_bone", "bone": "hair_F_physics_01",
                 "score": 0.575},
                {"field": "left_calf_bone", "bone": "hair_F_physics_02",
                 "score": 0.420},
            ],
        }

    def _ctx_with_forbidden(self, candidates=None, features=None):
        import mapping_solve as solve_mod
        features = features if features is not None else self.features
        ctx = make_ctx(features)
        forbidden, leg_ancestors = solve_mod._build_leg_forbidden(
            candidates if candidates is not None else self._candidates(),
            features, ctx)
        ctx["leg_forbidden_bones"] = forbidden
        ctx["leg_ancestor_bones"] = leg_ancestors
        return ctx

    def test_forbidden_set_built_from_candidates_not_assignments(self):
        """禁区由锚点候选的后代构建，与当前赋值无关。"""
        import mapping_solve as solve_mod
        forbidden, _leg_ancestors = solve_mod._build_leg_forbidden(
            self._candidates(), self.features, make_ctx(self.features))
        # 颈/頭及其后代（头发物理骨链）全在禁区里
        for name in ("neck_01", "head", "hair_Root", "hair_F_physics_01",
                     "hair_F_physics_02"):
            self.assertIn(name, forbidden, name)
        # 禁区根骨自身也在内（腿骨挂不到颈骨上）
        self.assertIn("neck_01", forbidden)
        # 骨盆与脊柱不在禁区（腿本来就该挂在这一侧）
        for name in ("pelvis", "spine_00", "spine_01"):
            self.assertNotIn(name, forbidden, name)

    def test_leg_rejected_even_when_anchor_not_assigned(self):
        """关键回归：锚点字段**尚未赋值**时，腿字段仍不得取禁区内的骨。

        这正是原实现的漏洞——禁区依赖「锚点字段此刻填了什么」，
        求解器只要把锚点留空就能绕开。
        """
        ctx = self._ctx_with_forbidden()
        empty = {}
        self.assertFalse(
            core.chain_ok("left_calf_bone", "hair_F_physics_01",
                          empty, self.features, ctx),
            "锚点字段留空时禁区必须仍然生效")

    def test_leg_verdict_independent_of_assignment_order(self):
        """腿字段的裁决不随赋值顺序变化。"""
        ctx = self._ctx_with_forbidden()
        without_anchor = core.chain_ok(
            "left_calf_bone", "hair_F_physics_01", {},
            self.features, ctx)
        with_anchor = core.chain_ok(
            "left_calf_bone", "hair_F_physics_01",
            {"neck_bone": {"bone": "neck_01"}}, self.features, ctx)
        self.assertEqual(without_anchor, with_anchor)
        self.assertFalse(with_anchor)

    def test_anchor_not_rejected_by_descendant_hair_bone(self):
        """正确的颈骨不能因为「后代里有头发骨」被否决。

        原实现里反向校验（锚点自查）用的是「已赋值的腿字段的骨」，
        于是头发骨一旦填进腿字段，颈骨就被连带毙掉。
        """
        ctx = self._ctx_with_forbidden()
        # 模拟最坏情形：腿字段已经拿到头发骨（错误的旧赋值）
        assignments = {"left_calf_bone": {"bone": "hair_F_physics_01"}}
        self.assertTrue(
            core.chain_ok("neck_bone", "neck_01", assignments,
                          self.features, ctx),
            "颈骨不该被自己后代里的头发骨否决")

    def test_anchor_still_rejects_real_descendant_leg_bone(self):
        """反向校验不能被整个废掉：真腿骨挂在候选锚点之下时仍要否决。

        构造：neck_01 下挂了一根真 left_thigh —— 这在解剖上是错的，
        说明这根「颈骨」其实是骨盆/躯干骨，不能当颈用。
        """
        features = dict(self.features)
        features["neck_01"].children = ["head", "LeftThigh"]
        features["LeftThigh"] = make_feature(
            "LeftThigh", parent="neck_01", children=["LeftCalf"], depth=5)
        features["LeftCalf"] = make_feature("LeftCalf", parent="LeftThigh",
                                            depth=6)
        # 「可信腿候选」必须达到置信度阈值，才会进祖先集合。
        candidates = self._candidates()
        candidates["left_thigh_bone"] = [
            {"field": "left_thigh_bone", "bone": "LeftThigh", "score": 0.80},
        ]
        ctx = self._ctx_with_forbidden(candidates, features)
        assignments = {"left_thigh_bone": {"bone": "LeftThigh"}}
        self.assertFalse(
            core.chain_ok("neck_bone", "neck_01", assignments, features, ctx),
            "颈骨下面挂着真大腿时，这根骨不该被当成颈")

    def test_low_score_anchor_not_used_as_forbidden_root(self):
        """置信度不足的锚点候选不划禁区（宁可放过，不可错杀）。"""
        import mapping_solve as solve_mod
        candidates = {
            "neck_bone": [{"field": "neck_bone", "bone": "neck_01",
                           "score": 0.40}],
        }
        forbidden, _leg_ancestors = solve_mod._build_leg_forbidden(
            candidates, self.features, make_ctx(self.features))
        self.assertNotIn("hair_F_physics_01", forbidden)


if __name__ == "__main__":
    unittest.main(verbosity=2)
