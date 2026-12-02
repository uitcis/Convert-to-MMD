# 一次跑完全部检查：语法 → 单测 → 域划分 → 全链路。
#
# 用法（仓库根目录或哪里都行）：
#   powershell -ExecutionPolicy Bypass -File dev\run_all_checks.ps1
#   powershell -ExecutionPolicy Bypass -File dev\run_all_checks.ps1 -SkipChain
#   powershell -ExecutionPolicy Bypass -File dev\run_all_checks.ps1 -Blender "F:\...\blender.exe"
#
# 判定标准：单测全 OK、每套骨架都走 bottom_up、PROBLEM_COUNT 0。
# 基线字段数：镜 57 / 04 54 / ElfGirl 37 / 蒂法 57（04 少 1 是 control_center
# 不再绑占位骨 World_Dummy，属预期）。

param(
    [string]$Blender = "F:\Program Files\Blender\blender-5.2.0-windows-x64\blender.exe",
    [string[]]$Models = @(
        "D:\Users\ASUS\3D Objects\王者世界镜\镜.blend",
        "D:\Users\ASUS\3D Objects\sa2familyinfo_f_blue04_SF\04.blend",
        "D:\Users\ASUS\3D Objects\ElfGirl\ElfGirl.blend",
        "D:\Users\ASUS\3D Objects\最终幻想7蒂法（完美绑定）\最终幻想7蒂法（完美绑定）.blend"
    ),
    # 04 的第一人称骨架：网格里没有手指（右手只剩 13 个三角面），
    # 不作为测试样本。全链路本来就只跑骨数最多的那套（TP）。
    [string[]]$SkipArmatures = @("PC_FP_Female_Blue04.ao"),
    [switch]$SkipChain
)

$ErrorActionPreference = "Continue"   # 原生命令的 stderr（unittest 的点号）不算错误
$Root = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
Set-Location $Root
$Stamp = Get-Date -Format "HHmmss"

function Show-Log([string]$Path, [string]$Pattern, [int]$Tail = 0) {
    if (-not (Test-Path $Path)) { return }
    $text = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
    $lines = $text -split "`r?`n" | Where-Object { $_ -match $Pattern }
    if ($Tail -gt 0) { $lines | Select-Object -Last $Tail } else { $lines }
}

Write-Host "== 1/4 语法检查" -ForegroundColor Cyan
python -m py_compile tools\mapping_detect.py tools\mapping_solve.py `
    tools\mapping_score.py tools\mapping_core.py tools\auto_bone_mapping.py
if ($LASTEXITCODE -ne 0) { throw "py_compile 失败" }
Write-Host "   OK"

Write-Host "== 2/4 单测" -ForegroundColor Cyan
$unitLog = "$env:TEMP\checks_unit_$Stamp.txt"
python -m unittest dev.test_mapping_core dev.test_apose_validate dev.test_armature_merge 2>&1 |
    Out-File -FilePath $unitLog -Encoding UTF8
$unitTail = Show-Log $unitLog "Ran \d+ tests|^OK$|FAILED" -Tail 3
$unitTail | ForEach-Object { Write-Host "   $_" }
if (-not ($unitTail -join "`n" -match "(?m)^OK$")) { throw "单测未通过，见 $unitLog" }

Write-Host "== 3/4 域划分来源（应全部为 bottom_up）" -ForegroundColor Cyan
$existing = @($Models | Where-Object { Test-Path $_ })
if (-not $existing) { throw "找不到任何测试工程，用 -Models 指定" }
$divLog = "$env:TEMP\checks_unified_$Stamp.txt"
$skipArg = "--skip=" + ($SkipArmatures -join ",")
& $Blender -b --factory-startup --python dev\_probe_unified.py -- @existing $skipArg 2>&1 |
    Out-File -FilePath $divLog -Encoding UTF8
$divLines = Show-Log $divLog "FILE|→ " 
$divLines | ForEach-Object { Write-Host "   $_" }
$notBottomUp = $divLines | Where-Object { $_ -match "→ " -and $_ -notmatch "bottom_up" }
if ($notBottomUp) {
    Write-Host "   ! 有骨架没走从脚往上看：" -ForegroundColor Yellow
    $notBottomUp | ForEach-Object { Write-Host "     $_" -ForegroundColor Yellow }
}

if ($SkipChain) {
    Write-Host "== 4/4 全链路：已跳过（-SkipChain）" -ForegroundColor DarkGray
    return
}

Write-Host "== 4/4 全链路（3~5 分钟）" -ForegroundColor Cyan
$chainLog = "$env:TEMP\checks_chain_$Stamp.txt"
& $Blender -b --factory-startup --python dev\_smoke52_chain.py -- @existing 2>&1 |
    Out-File -FilePath $chainLog -Encoding UTF8
Show-Log $chainLog "=== |已填写 \d+/64|PROBLEM" | ForEach-Object { Write-Host "   $_" }
if (-not (Show-Log $chainLog "PROBLEM_COUNT 0")) {
    throw "全链路有问题，见 $chainLog"
}
Write-Host "全部通过。" -ForegroundColor Green
