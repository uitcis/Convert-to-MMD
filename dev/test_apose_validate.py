"""A-Pose 输入校验与提示文案的单测（不依赖 Blender）。

运行：python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

# 直接按文件名导入：tools/__init__.py 会连带导入依赖 bpy 的模块，
# 纯 Python 环境（无 bpy）下不能走 `from tools import ...`。
import apose_validate as av  # noqa: E402


EXISTING = {"UB", "Neck", "LU", "LL", "RU", "RL"}


def settings(**kwargs):
    """按字段名出配置；未给出的字段为空。"""
    base = {field: "" for field, *_ in av.APOSE_FIELDS}
    base.update(kwargs)
    return base


def collect(conf, existing=EXISTING):
    return av.collect_issues(conf.get, existing)


class CollectIssuesTests(unittest.TestCase):

    def test_all_empty_reports_four_required_items(self):
        issues = collect(settings())
        self.assertEqual(len(issues), 4)
        self.assertTrue(all(i["kind"] == av.KIND_EMPTY for i in issues))
        self.assertFalse({i["field"] for i in issues} & set(av.UP_FIELDS))

    def test_complete_config_has_no_issue(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual(issues, [])

    def test_only_one_side_reports_the_other_side(self):
        """左臂完整、右臂全空：只应报右侧两项，不能连左侧一起报。"""
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="", right_lower_arm_bone=""))
        fields = {i["field"] for i in issues}
        self.assertEqual(fields, {"right_upper_arm_bone",
                                  "right_lower_arm_bone"})

    def test_upper_arms_only_reports_both_lower_arms(self):
        """左右上臂都有、小臂全空：必须点出两个小臂，而不是笼统说「骨骼缺失」。"""
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", right_upper_arm_bone="RU"))
        fields = {i["field"] for i in issues}
        self.assertEqual(fields, {"left_lower_arm_bone",
                                  "right_lower_arm_bone"})
        self.assertTrue(all(i["kind"] == av.KIND_EMPTY for i in issues))

    def test_nonexistent_bone_keeps_name_and_kind(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="NoSuchBone", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["field"], "left_upper_arm_bone")
        self.assertEqual(issue["kind"], av.KIND_MISSING)
        self.assertEqual(issue["value"], "NoSuchBone")

    def test_duplicate_bones_flagged(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="LU", right_lower_arm_bone="RL"))
        kinds = [i["kind"] for i in issues]
        self.assertIn(av.KIND_DUPLICATE, kinds)

    def test_blank_and_whitespace_treated_as_empty(self):
        """必需字段的空白按未设置报；可选躯干字段不再报。"""
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="   ",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="  "))
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["field"], "right_lower_arm_bone")
        self.assertEqual(issues[0]["kind"], av.KIND_EMPTY)


class UpAxisOptionalTests(unittest.TestCase):
    """上半身/首不再是硬必需；缺失时不应拦住一键流程。"""

    def test_center_fields_missing_is_not_an_issue(self):
        issues = collect(settings(
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual(issues, [])

    def test_center_fields_nonexistent_is_not_an_issue(self):
        issues = collect(settings(
            upper_body_bone="NoSuchBone", neck_bone="AlsoMissing",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual(issues, [])

    def test_center_fields_duplicate_does_not_block(self):
        """上半身/首指向同一根骨时交给几何兜底，不列 duplicate。"""
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="UB",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual(issues, [])

    def test_all_empty_reports_four_arm_items(self):
        issues = collect(settings())
        self.assertEqual(len(issues), 4)
        self.assertTrue(all(i["kind"] == av.KIND_EMPTY for i in issues))
        self.assertFalse({i["field"] for i in issues} & set(av.UP_FIELDS))

    def test_missing_upper_arm_still_blocked(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        self.assertEqual([i["field"] for i in issues],
                         ["left_upper_arm_bone"])

    def test_requirement_text_no_longers_claims_six_required(self):
        self.assertIn("上半身/首可选", av.REQUIREMENT_TEXT)


class InferUpAxisTests(unittest.TestCase):
    """横轴 + 成对骨中点几何推断纵轴（不依赖上半身/首字段）。"""

    @staticmethod
    def _humanoid(height_axis=2):
        """构造 T-Pose 对称骨架：脚→髋→脊柱→肩→上臂（左右分开）。"""
        def pt(x, y, z):
            if height_axis == 2:
                return (x, y, z)
            if height_axis == 1:
                return (x, z, y)
            return (z, y, x)

        heads = {
            "Root": pt(0, 0, 0),
            "Hips": pt(0, 0, 0.5),
            "Spine": pt(0, 0, 0.8),
            "Chest": pt(0, 0, 1.0),
            "Neck": pt(0, 0, 1.3),
            "Head": pt(0, 0, 1.4),
        }
        parents = {"Root": None, "Hips": "Root", "Spine": "Hips",
                   "Chest": "Spine", "Neck": "Chest", "Head": "Neck"}
        for side, sign in (("L", 1), ("R", -1)):
            heads[f"Clavicle_{side}"] = pt(sign * 0.1, 0, 1.25)
            heads[f"UpperArm_{side}"] = pt(sign * 0.4, 0, 1.25)
            heads[f"ForeArm_{side}"] = pt(sign * 0.7, 0, 1.25)
            heads[f"Hand_{side}"] = pt(sign * 0.95, 0, 1.25)
            heads[f"Thigh_{side}"] = pt(sign * 0.1, 0, 0.45)
            heads[f"Shin_{side}"] = pt(sign * 0.1, 0, 0.25)
            heads[f"Foot_{side}"] = pt(sign * 0.1, 0.1, 0.05)
            parents[f"Clavicle_{side}"] = "Chest"
            parents[f"UpperArm_{side}"] = f"Clavicle_{side}"
            parents[f"ForeArm_{side}"] = f"UpperArm_{side}"
            parents[f"Hand_{side}"] = f"ForeArm_{side}"
            parents[f"Thigh_{side}"] = "Hips"
            parents[f"Shin_{side}"] = f"Thigh_{side}"
            parents[f"Foot_{side}"] = f"Shin_{side}"
        return heads, parents

    def test_up_is_along_height_axis(self):
        for axis in range(3):
            with self.subTest(axis=axis):
                heads, parents = self._humanoid(height_axis=axis)
                up, reason = av.infer_up_axis(
                    heads, parents, "UpperArm_L", "UpperArm_R")
                self.assertIsNotNone(up, reason)
                self.assertGreater(abs(up[axis]), 0.99)
                self.assertGreater(up[axis], 0.0,
                                   "纵轴符号必须指向头顶，不能倒立")

    def test_parent_cycle_does_not_hang(self):
        heads, parents = self._humanoid()
        parents["Chest"] = "Spine"
        parents["Spine"] = "Chest"   # 人为制造环
        up, reason = av.infer_up_axis(
            heads, parents, "UpperArm_L", "UpperArm_R")
        self.assertIsNotNone(up, reason)

    def test_same_arm_heads_rejected(self):
        heads, parents = self._humanoid()
        heads["UpperArm_R"] = heads["UpperArm_L"]
        up, reason = av.infer_up_axis(
            heads, parents, "UpperArm_L", "UpperArm_R")
        self.assertIsNone(up)
        self.assertIn("横轴退化", reason)

    def test_too_few_pairs_rejected(self):
        heads = {"LU": (1, 0, 1), "RU": (-1, 0, 1), "Root": (0, 0, 0)}
        parents = {"LU": None, "RU": None, "Root": None}
        up, reason = av.infer_up_axis(heads, parents, "LU", "RU")
        self.assertIsNone(up)
        self.assertIn("不足以拟合", reason)


class MessageTests(unittest.TestCase):

    def test_message_names_side_part_and_state(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", right_upper_arm_bone="RU"))
        message = av.build_message(issues)
        self.assertIn("左侧小臂", message)
        self.assertIn("右侧小臂", message)
        self.assertIn("左ひじ", message)
        self.assertIn("右ひじ", message)
        self.assertIn("未设置", message)

    def test_message_includes_requirement(self):
        message = av.build_message(collect(settings()))
        self.assertIn(av.REQUIREMENT_TEXT, message)
        for word in ("上半身", "首", "左腕", "右腕", "左ひじ", "右ひじ"):
            self.assertIn(word, message)

    def test_message_does_not_leak_internal_field_names(self):
        """提示里不能出现 left_lower_arm 这类内部字段名。"""
        issues = collect(settings())
        message = av.build_message(issues)
        for field, *_ in av.APOSE_FIELDS:
            self.assertNotIn(field, message,
                             f"提示泄漏了内部字段名 {field}")

    def test_missing_bone_message_shows_actual_name(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="NoSuchBone", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone="RL"))
        message = av.build_message(issues)
        self.assertIn("NoSuchBone", message)
        self.assertIn("左腕", message)
        self.assertIn("不存在", message)

    def test_single_issue_message_reads_naturally(self):
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone=""))
        message = av.build_message(issues)
        self.assertTrue(message.startswith("无法执行 A-Pose："))
        self.assertNotIn("1 项", message)

    def test_detail_lines_list_each_issue_with_role(self):
        issues = collect(settings())
        lines = av.build_detail_lines(issues)
        self.assertTrue(lines[0].startswith("[A-Pose]"))
        self.assertEqual(len(lines), 1 + len(issues) + 1)
        self.assertIn("确定身体左右轴", "\n".join(lines))

    def test_side_and_part_read_naturally(self):
        """侧别与部位拼接出的位置描述要自然，不能出现重复词。"""
        issues = collect(settings(
            upper_body_bone="UB", neck_bone="Neck",
            left_upper_arm_bone="LU", left_lower_arm_bone="LL",
            right_upper_arm_bone="RU", right_lower_arm_bone=""))
        message = av.build_message(issues)
        self.assertIn("右侧小臂", message)
        self.assertNotIn("右侧右", message)
        # 躯干字段不再进 issue，提示里也不会出现「躯干躯干」
        self.assertNotIn("躯干躯干", message)

    def test_no_issues_gives_empty_message(self):
        self.assertEqual(av.build_message([]), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
