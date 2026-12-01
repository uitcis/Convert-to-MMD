"""多骨架合并命名规则的纯 Python 单测（不依赖 Blender）。

运行：python -m unittest discover -s dev -p "test_*.py"
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import merge_plan  # noqa: E402


class TokenizeTests(unittest.TestCase):
    def test_splits_on_punctuation(self):
        self.assertEqual(
            merge_plan.tokenize("PC_FP_Female_Blue04.ao"),
            ["PC", "FP", "Female", "Blue04", "ao"])

    def test_keeps_chinese_tokens(self):
        self.assertEqual(merge_plan.tokenize("左腕-ひじ"), ["左腕", "ひじ"])

    def test_empty(self):
        self.assertEqual(merge_plan.tokenize(""), [])
        self.assertEqual(merge_plan.tokenize(None), [])


class VariantPairTests(unittest.TestCase):
    def test_single_token_difference(self):
        self.assertEqual(
            merge_plan.variant_pair("PC_FP_Female_Blue04.ao",
                                    "PC_TP_Female_Blue04.ao"),
            (1, "FP", "TP"))

    def test_same_name_is_not_variant(self):
        self.assertIsNone(merge_plan.variant_pair("miku.ao", "miku.ao"))

    def test_two_differences_rejected(self):
        self.assertIsNone(
            merge_plan.variant_pair("PC_FP_Female_Blue04.ao",
                                    "PC_TP_Male_Blue04.ao"))

    def test_different_token_count_rejected(self):
        self.assertIsNone(merge_plan.variant_pair("PC_FP_Body.ao",
                                                  "PC_FP_Body_L.ao"))

    def test_case_insensitive(self):
        self.assertIsNone(merge_plan.variant_pair("Body_L", "body_l"))


class PlanBoneNamesTests(unittest.TestCase):
    def test_no_conflict_keeps_name(self):
        existing = {"Hips", "Spine"}
        mapping, merged = merge_plan.plan_bone_names(["Arm", "Leg"], existing)
        self.assertEqual(mapping, {"Arm": "Arm", "Leg": "Leg"})
        self.assertEqual(merged, set())
        self.assertEqual(existing, {"Hips", "Spine", "Arm", "Leg"})

    def test_conflict_merges_into_existing(self):
        existing = {"Head", "Spine"}
        mapping, merged = merge_plan.plan_bone_names(["Head", "Arm"], existing)
        self.assertEqual(mapping, {"Head": "Head", "Arm": "Arm"})
        self.assertEqual(merged, {"Head"})
        # 并入的骨不扩充集合，集合里不会出现重名项
        self.assertEqual(existing, {"Head", "Spine", "Arm"})

    def test_never_adds_prefix(self):
        existing = {"Head"}
        mapping, _merged = merge_plan.plan_bone_names(["Head", "Head"], existing)
        self.assertEqual(mapping, {"Head": "Head"})

    def test_second_secondary_merges_into_first(self):
        existing = {"Hips"}
        _, merged_a = merge_plan.plan_bone_names(["Arm"], existing)
        _, merged_b = merge_plan.plan_bone_names(["Arm"], existing)
        self.assertEqual(merged_a, set())
        self.assertEqual(merged_b, {"Arm"})


class BothSidesTests(unittest.TestCase):
    def test_english_markers(self):
        names = ["Bip-L-UpperArm", "Bip-L-Hand", "Bip-L-Leg",
                 "Bip-R-UpperArm", "Bip-R-Hand", "Bip-R-Leg"]
        self.assertTrue(merge_plan.has_both_sides(names))

    def test_left_only_rejected(self):
        names = ["Bip-L-UpperArm", "Bip-L-Hand", "Bip-L-Leg", "Root"]
        self.assertFalse(merge_plan.has_both_sides(names))

    def test_chinese_markers(self):
        names = ["左腕", "左ひじ", "左足", "右腕", "右ひじ", "右足"]
        self.assertTrue(merge_plan.has_both_sides(names))

    def test_dot_suffix_markers(self):
        names = ["upper_arm.L", "hand.L", "thigh.L",
                 "upper_arm.R", "hand.R", "thigh.R"]
        self.assertTrue(merge_plan.has_both_sides(names))


if __name__ == "__main__":
    unittest.main()
