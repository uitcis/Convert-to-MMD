# dev —— 非插件内容

**这个目录不属于 Blender 插件本体，不会被打进发行包。**

## 发版（不依赖流水线，也不需要记步骤）

`dev/release.py` 是唯一的发版入口，纯 Python 标准库实现，把以前流水线的全部步骤固化在脚本里。
Gitee 流水线 `release@gitee` 插件的发布授权已失效（报 `you don't have permission to get release`），
**不要再依赖流水线发版**，直接跑本脚本：

```bash
python dev/release.py --dry-run   # 先演练：只解析版本 + 打包，不碰远端
python dev/release.py             # 正式发版：建附注 tag + Release + 上传附件，一条命令全做完
```

脚本自动完成（无需人工记忆任何端点或路径）：

1. **发现令牌**，按序尝试：`--token` 参数 → 环境变量 `GITEE_TOKEN` → `git credential`
   （本机 `git push` 能成功就说明此处有）→ `~/.gitee_token` 文本文件。都不用就把令牌写死。
2. **解析版本**：读 `CHANGELOG.md` 第一个 `## [x.y]` 条目得到版本号与 tag（`V<x.y>`）。
3. **打包**：按与旧流水线相同的白名单生成 `dev/_release/Convert-to-MMD-V<x.y>.zip`，
   zip 顶层目录 `Convert-to-MMD/`，可直接用 Blender「从磁盘安装」。
4. **重建附注 tag**：tag 说明 = CHANGELOG 全文（因此标签页能看到更新日志；轻量 tag 不行）。
5. **创建 Release**：发布正文 = CHANGELOG 全文。
6. **上传附件**：同名附件先删再传，可重复运行，结果一致（幂等）。

发版前只需做一件事：把 `CHANGELOG.md` 改成当前版本内容并提交（即「两次提交」中的纯版本号提交），
脚本只读取、不修改、不提交 CHANGELOG。可选 `--version V1.11` 显式指定版本。

---

原流水线按白名单复制 `__init__.py properties.py ui_panel.py
bone_map_and_group.py bone_utils.py encoding_patch.py operators presets tools
README.md LICENSE CHANGELOG.md`，`dev/` 不在其中，所以这里放什么都不影响安装包体积。

判断一个文件该放哪：**插件运行时会不会 import / 读取它**。
会 → 放 `tools/` 或仓库根；不会（验证脚本、测试、截图、笔记、审查报告）→ 放 `dev/`。

## 目录结构

```
dev/
├── run_all_checks.ps1         一条命令跑完：语法 → 单测 → 域划分 → 四工程全链路
├── test_mapping_core.py       骨骼映射算法单测（不需要 Blender）
├── test_apose_validate.py     A-Pose 输入校验提示文案单测（不需要 Blender）
├── test_armature_merge.py     多骨架合并命名规则单测（不需要 Blender）
├── _smoke52_chain.py          真实模型全链路：自动映射 → 重命名 → 重建 → 清理（输出 PROBLEM_COUNT）
├── _probe_unified.py          每套骨架实际走了哪条域读法（bottom_up / 无域）
├── _probe_bottomup.py         第 2 步验证：脚 → 髋 → 沿中轴向上
├── _probe_arms.py             第 3 步验证：从躯干长出的臂根是不是真手臂
├── _probe_rig.py              蒂法 1820 骨那套读法的卡点
├── _probe_space.py            坐标系核查：骨架矩阵 / 网格矩阵是否同一空间
├── check_baseline.py          基线检查：filled/solid/low/链断裂 + 关键字段（支持 --armature）
├── check_core.py              核心骨取值核对
├── check_chain.py             14 类错配探针（父子关系反了应被否决）
├── verify_mapping.py          映射结果人工可读导出
├── generality_probe.py        泛化探针：4 套未参与调参的命名体系
├── probe_structure.py         骨架结构探针：多骨架文件的骨数/根骨/命名样本
├── explain_field.py           字段候选解释：为什么选中这根、正确骨为何被否决
├── debug_chain.py             单根骨的链关系判定明细（父子语义/辅助骨/域）
├── scan_all_models.py         批量扫描：目录里每个 .blend 的每套骨架能否识别
├── scan_snapshot.txt          上面脚本在 136 个模型的目录上跑出的快照（对比用）
├── scan_new.txt               候选生成优化后的同一份扫描（对比对象为上一行）
├── scan_axis.txt              侧轴/上轴判据修正后的扫描快照
├── scan_fix.txt               姿态判定与侧别修复前的扫描快照
├── scan_geo.txt               几何身体划分接入后的扫描快照（回退前旧基线）
├── scan_fixed.txt             肩字段权重门修复后的扫描快照
├── scan_after_seamaxis.txt    网格接缝双手掌定侧轴后的全量扫描快照（当前基线）
├── posture_scan.txt           193 套骨架的站姿判定结果
├── geo_scan.txt               9 套骨架的几何划分与骨名对账
├── compare_scan.py            对比两份扫描快照，列出变好/变差的骨架
├── probe_search_cost.py       每套骨架的回溯节点数与耗时（SEARCH_CAP / NO_EDIT 可覆盖）
├── probe_profile.py           cProfile 剖析 solve 各阶段耗时
├── probe_geo_limbs.py         几何身体划分探针：不看骨名的臂/腿/躯干划分，与骨名对账
├── probe_posture.py           站姿判定探针（站立 A/T-pose / 非站立 / 判不了）
├── probe_classify.py          人形 / 部分人形 / 非人形分类结果
├── probe_axes.py              各骨架的侧轴与上轴候选及其分布
├── probe_axis_rot.py          骨架绕高度轴的旋转量（检验轴对齐假设）
├── probe_symmetry.py          镜像对称面拟合（旋转不变量）
├── probe_side.py              侧别符号与左右配对统计
├── probe_orientation.py       骨架朝向（上/前/侧）判定
├── probe_restpose.py          rest 姿态下的骨骼旋转是否为单位（判断模型自带非站姿）
├── probe_pose_source.py       骨骼坐标取自 rest 还是 pose/动画
├── probe_noname.py            抹掉骨名后仅靠几何能否定位各部位
├── probe_shoulder_gate.py     零权重正骨被 weight_gate 否决的条件探针（GATE_FIELD/GATE_WORDS 可指定字段）
├── render_model.py            正交三视图 + 透视 X-Ray 渲染，人工核对骨架（输出到 renders/）
├── smoke_multi_user.py        多用户网格冒烟测试：共享数据自动拆分、层级外对象不受影响
├── smoke_one_click.py         一键全流程端到端冒烟测试
├── fuzz_solver.py             畸形骨架 fuzz：空骨/删骨/NaN/parent 自环/重名等，查死循环与非法状态
├── probe_field_gaps.py        各字段「没填上/填错」的原因探针：逐字段输出候选与落选理由
├── probe_upper_debug.py       上半身字段的候选打分与落选原因调试
├── probe_oneclick_timing.py   一键全流程各阶段耗时
├── probe_perf_batch.py        批量场景的求解耗时与内存占用
├── apose_operator_smoke.py    A-Pose 最小场景跨版本兼容（4.0/4.2 无工程文件）
├── apose_operator_verify.py   A-Pose 真实工程端到端
├── smoke_apose_geo_up.py      A-Pose up 轴几何兜底：上半身/首留空时仍能定纵轴
├── apose_render/              A-Pose 渲染对照脚本与截图（脚本用 __file__ 同目录出图）
├── docs/                      审查报告与算法笔记
└── reference/                 本地参考资料（.gitignore 忽略，不进仓库）
```

## 骨骼域划分：从脚往上看（当前唯一机制）

`tools/mapping_detect.py` 里域划分只剩一套读法，入口是 `fit_regions_unified()`：

```
最低处成对的双脚 → 两条腿的交汇点 = 髋 → 沿中轴向上走到最高
                → 全身朝两侧伸得最远的一对 = 双臂 → 剩下的全是躯干
```

- 全程不看骨名，无候选枚举、无逐项打分、无第二套算法兜底。
- 两个 O(N) 基础件：`_subtree_stats()`（一次后序扫描给出每根骨的子树最外
  侧距离与最高点）、`_torso_axis_from_hip()`（按深度降序的 DP 表）。早期版本
  对每根骨重算子树，蒂法 2907 骨那套退化成 O(N²)，直接把 Blender 跑崩
  （exit `-1073741819`），改完 O(N) 才稳定。
- 读不出来时返回 `None`，由 `mapping_solve` 里既有的「没有域就用宽松约束」
  分支接管，不再换第二种读法重算。

常量只有三个尺度，全部相对身高：`ARM_MIN_REACH`（0.10H）、`ARM_PAIR_RATIO`
（0.7）、`ARM_MIN_ATTACH`（0.60H）。

已删除（连同依赖链）：`fit_humanoid_regions`、`_limb_shape`、`_ramp`、
`_limb_penalty`、`_pair_cost`、`_limb_pair_ok`、`_torso_axis_chain`、
`_is_axial_bone`、`_arms_from_torso`，以及 `REGION_ARM_*`、`REGION_MAX_COST`、
`TORSO_*` 等旧常量。`REGION_LEG_*` 保留，因为 `detect_posture` 的 `_find_hip`
还在用。

四套工程实测（`dev/_probe_unified.py` 与 `dev/_smoke52_chain.py`）：

| 工程 | 骨架 | 髋 | 臂 / 腿 / 躯干 | 字段 |
|---|---|---|---|---|
| 镜 | SK_0102503000029.ao | pelvis | 29/29 · 8/8 · 47 | 58/64 |
| 镜 | SK_01025020029.ao | — | 无域（本就没有腿） | — |
| 04 | PC_TP_Female_Blue04.ao | Bip001-Pelvis001 | 26/28 · 8/8 · 47 | 54/64 |
| ElfGirl | Armature | Bip001-Pelvis | 10/10 · 4/4 · 44 | 37/64 |
| 蒂法 | Tifa_Default_Armature | DEF-Hip | 54/51 · 13/13 · 223 | 57/64 |
| 蒂法 | Tifa_metarig | Hip | 56/51 · 19/19 · 588 | |
| 蒂法 | Tifa_rig | ORG-Hip | 221/214 · 65/65 · 1255 | |

04 的第一人称骨架 `PC_FP_Female_Blue04.ao` 已从测试样本中剔除：
它的手部网格没有手指（右手只剩 13 个三角面），手部映射无从验证。
`run_all_checks.ps1` 的 `-SkipArmatures` 默认就带它。

04 的 54 是预期值：`control_center_bone` 以前绑在占位骨 `World_Dummy`
（置信度 0.41），现在留空交给「重建标准骨骼」生成真正的 センター。

## 多骨架合并：同名即同骨

`tools/merge_plan.py` 只回答两件事：哪些骨并进主骨架、哪些骨新建。

- 次骨架的骨名与主骨架（或此前已并入的骨）同名 → 视为同一根骨，**不加任何
  来源前缀**，不重复新建；子骨直接挂到主骨架那根同名父骨上，顶点组本来就
  同名，无需改名（`dev/verify_armature_merge.py --synthetic` 覆盖这条路径）。
- 不同名 → 按世界位置新建，与旧行为一致。
- 同名但两套骨架里位置差超过 `MERGED_DRIFT_WARN`（0.05 m）会在合并报告里
  提示核对，防止把「同名不同物」并到一起。

实测（`dev/run_all_checks.ps1` 第 4 段）：

| 工程 | 主骨架 | 并入的同名骨 | 新建 | 合并后总骨 | 字段 |
|---|---|---|---|---|---|
| 镜 | SK_0102503000029.ao | 23（15 + 8） | 178 | 299 | 58/64 |
| 04 | PC_TP_Female_Blue04.ao | 0（Bip001/Bip002 名称不同） | 89 | 206 | 55/64 |
| 蒂法 | Tifa_rig | 998（333 + 665） | 89→裁回 | 1820 | 59/64 |

蒂法那两套次骨架（Default / metarig）在合并后没有贡献任何字段，按「没贡献
就退回独立」的既有规则被还原，共享名的那 998 根骨本来就属于主骨架，所以
总骨数回到 1820。镜这次两套次骨架都留下了（旧版带前缀时第二套被判无贡献）。

## 常用命令

以下命令都在**仓库根目录**执行。

```bash
# 一条命令跑完全部检查：语法 → 单测(197 项) → 域划分来源 → 四工程全链路
#   加 -SkipChain 跳过全链路（约 20 秒）；-Blender/ -Models 可覆盖路径
powershell -ExecutionPolicy Bypass -File dev/run_all_checks.ps1

# 单测（197 项，纯 Python，无需 Blender）
python -m unittest dev.test_mapping_core dev.test_apose_validate dev.test_armature_merge

# 域划分来源：每套骨架实际走了哪条读法（现有只有 bottom_up）
"$BLENDER" -b --factory-startup --python dev/_probe_unified.py -- model.blend

# 泛化探针（四套命名体系，核心骨应 15/15）
python dev/generality_probe.py

# 多用户网格自动拆分（内置合成场景，无需工程文件）
"$BLENDER" --background --factory-startup --python dev/smoke_multi_user.py

# 基线 / 核心骨 / 错配探针（需要 Blender）
BLENDER="/e/Programs/blender-5.1.0-windows-x64/blender.exe"
"$BLENDER" --background --factory-startup --python dev/check_baseline.py -- model.blend
"$BLENDER" --background --factory-startup --python dev/check_core.py     -- model.blend
"$BLENDER" --background --factory-startup --python dev/check_chain.py    -- model.blend

# 一个 .blend 里有多套骨架时（角色 FP/TP/头发、DAZ 的服装+rig），
# 默认取第一套，可能不是主骨架，必须指定：
"$BLENDER" --background --factory-startup --python dev/check_baseline.py -- \
    model.blend --armature "PC_TP_Female_Red02.ao"
"$BLENDER" --background --factory-startup --python dev/probe_structure.py -- \
    model.blend --all          # 先看有哪些骨架、骨名怎么写

# 某字段选错了，查它为什么选这根骨：
"$BLENDER" --background --factory-startup --python dev/explain_field.py -- \
    model.blend --armature 2 left_upper_arm_bone
"$BLENDER" --background --factory-startup --python dev/debug_chain.py    -- \
    model.blend --armature 2 left_upper_arm_bone Bip001-L-UpperArm001

# 整个目录扫一遍（每套骨架一行，TAB 分隔，便于 awk/python 汇总）
"$BLENDER" --background --python dev/scan_all_models.py -- a.blend b.blend ...

# 性能：每套骨架的回溯节点数与耗时（判断有没有撞搜索上限）
"$BLENDER" --background --factory-startup --python dev/probe_search_cost.py -- a.blend
#   环境变量：SEARCH_CAP=20000000 放宽节点上限看精确解；NO_EDIT=1 关闭编辑距离档

# 性能：把 solve 各阶段耗时拆开（cProfile，开销约 2~3 倍）
"$BLENDER" --background --factory-startup --python dev/probe_profile.py -- a.blend

# 对比两次全量扫描，列出所有变好/变差的骨架
python dev/compare_scan.py dev/scan_snapshot.txt dev/scan_new.txt
```

## 当前基线（确定性，可复现）

三套长期回归基线（改动后必须复测，数字不得回退）：

| 模型 | 骨架 | 填充 | 稳妥 | 链断裂 |
|---|---|---|---|---|
| Vipe - test（TP） | PC_TP_Female_Red02.ao | 54/64 | 38 | 0 |
| Gley | TFD_Gley | 54/64 | 52 | 0 |
| DNF | gai.blend | 55/64 | 22 | 0 |

> 2026-12-05 校准：`CONFIDENCE_THRESHOLD` 0.55→0.66、`LOW_CONF_REPORT_SCORE`
> 0.45→0.54 之后，solid 口径收紧，旧表里的 46/53/50 是旧阈值下的数字。
> 以上为同模型连跑 3 次完全一致的确定性结果。关键字段（肩/上臂/小臂/手/腿/
> 小腿/脚/趾）三套全部命中正确骨，链断裂均为 0。

新增模型实测（2026-11-28）：

| 模型 | 骨架 | 填充 | 稳妥 | 链断裂 | 说明 |
|---|---|---|---|---|---|
| Vipe - test（FP） | PC_FP_Female_Red02.ao | 50/64 | 38 | 0 | 修前 46/28，左右反、中心骨全空 |
| 蒂法 | Tifa_Default_Armature | 58/64 | 52 | 0 | 无独立上臂 DEF 骨，上臂留空 |
| 蒂法 | Tifa_metarig | 61/64 | 56 | 0 | |
| 镜 | SK_0102503000029.ao | 52/64 | 51 | 0 | 前两套是面部 / 头发物理骨架 |
| knight | root | 57/64 | 52 | 0 | |
| tsukushi | Tsukushi_rig | 54/64 | 35 | 0 | 24 套骨架；rig 含大量控制骨 |
| tsukushi | Armature | 50/64 | 52 | 0 | 上臂骨名为 arm left shoulder，无 upperarm |
| HIT2 Orb2 | Armature | 45/64 | 42 | 0 | 修前 39/37，法球骨抢占脊柱链 |

OG_14 没有骨架（未绑定），无法测试。

### 目录批量扫描（136 个 .blend，2026-11-28）

`E:\3D Objects\downloaded_models` 全量扫描（`scan_snapshot.txt`）：

| 项 | 结果 |
|---|---|
| .blend 文件 | 136 个 |
| 无骨架（静态场景 / 未绑定模型） | 46 个文件 |
| 骨架总数 | 147 套 |
| 其中骨数 ≥30（角色 / 半身） | 116 套，平均填充 46.6/64 |
| 其中骨数 <30（道具 / 单件服装子骨架） | 31 套，不参与评价 |
| 核心骨 17/17 全对 | 66 套（57%），修前 30 套 |
| 有链断裂 | 32 套 |
| 左右侧别判反 | 5 套 |

候选生成优化后（2026-11-28 第二轮，`scan_new.txt`）：

| 指标 | 优化前 | 优化后 |
|---|---|---|
| 合计填充 | 5792 | 5794 |
| 合计稳妥 | 4346 | 4350 |
| 链断裂合计 | 196 | 184 |
| 核心骨非空骨架 | 146 | 146 |

198 条骨架里 185 条填充数完全不变、188 条稳妥数完全不变。4 条填入数少 1
而**链断裂同时减少**（沙袋 12→10、Rebirth 头发 10→6）——搜索真正跑到
目标函数最优后，选了「少填一根但总分更高」的解。目标是
`score + FILL_BONUS`，与 filled 指标本来就不是一回事。

## 候选生成的性能（2026-11-28）

`solve()` 的耗时分布（Tifa_rig，1792 骨，改前总计 40.5s 含 profile 开销）：

| 阶段 | 改前 | 说明 |
|---|---|---|
| `score_candidate` | 95.5% | 64 字段 × 骨数，逐个打分 |
| 其中 `difflib.ratio` | 43% | 编辑距离档，49 万次调用 |
| 其中 `_tokens` / `re.sub` | 20% | 87 万次，**原先无缓存** |
| `chain_relation_violated` | 23% | 内部别名判定同样无缓存 |
| DFS 回溯 | <2% | 200k 节点上限**不是**瓶颈 |

三处改动，全部是「等价加速」，不改判定逻辑：

1. **纯函数缓存**：`_normalize` / `_tokens` / `_is_support_bone_name` /
   `_bone_matches_category` / `difflib.ratio`。输入空间只有骨名那么多，
   同一根骨名会被 64 个字段各问一遍。
   `_tokens` 返回 **tuple**（可缓存），调用方只读不改性。
2. **硬否决前置**：`score_candidate` 里把脊柱链 / 中轴 / 手指域 / 手臂域
   这些「集合成员测试」提到 `name_contribution` 之前。否决之间是 AND，
   先后不影响结果，但能把注定被否决的骨挡在编辑距离之外——大骨架
   70% 以上的骨是被域过滤掉的，`name_contribution` 调用从 11.3 万降到 5.3 万。
3. **DFS 上界修正**：`remaining` 原来对**没有候选**的字段也累加
   `FILL_BONUS + field_bonus`（每个空字段白送 0.27），上界虚高导致剪枝
   永不触发——仅 10 根骨的服装骨架也会跑满 20 万节点。修正两处：
   空字段不计入上界并从搜索顺序里剔除；上界按「骨骼容量」取前
   `min(字段数, 候选骨并集大小)` 大的 gain 之和，而不是逐字段求和
   （15 个字段抢 4 根骨时原上界高估 4 倍）。

实测（单文件冷启动，`probe_search_cost.py`）：

| 骨架 | 骨数 | 改前 | 改后 |
|---|---|---|---|
| Tifa_Default_Armature | 354 | 5834 ms | 1024 ms |
| Tifa_metarig | 733 | 10996 ms | 1936 ms |
| Tifa_rig | 1792 | 16909 ms | 9110 ms |

**搜索上限不是瓶颈**，不要为它换求解器：把 `SEARCH_CAP` 放到 3000 万
（150 倍）跑沙袋骨架，filled/solid 与 200k 截断**完全一致**。
真正的耗时在候选生成。

`SearchBoundValidityTests` 用暴力枚举钉住上界：把它故意低估 1，
测试立刻报「2.71 不 ≥ 最优 4.03」。

编辑距离档**不能删**：`NO_EDIT=1` 实测 `Tifa_Default_Armature` 稳妥从
52 掉到 24，多个模型填充 -1~-2。

Blender 内嵌 Python 无视 `PYTHONHASHSEED`，任何影响排序的 set 遍历必须 `sorted()`。
改动后须同模型连跑 ≥3 次比对 STAT 完全一致。

## 脚本的路径约定

`dev/` 根下的脚本用

```python
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
```

上溯两级得到**仓库根**，再据此定位 `__init__.py`、`tools/`。因此：

- 放在 `dev/` 根 → `ROOT` 正确；
- 放进更深一层子目录（如 `dev/probes/`）→ `ROOT` 会算成 `dev/`，路径全断。

只有**完全不依赖 ROOT** 的脚本（仅用 `__file__` 同目录出图，如 `apose_render/` 里的渲染脚本）
才能放子目录。新增验证脚本默认放 `dev/` 根。
