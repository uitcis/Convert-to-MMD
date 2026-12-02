# 6 套骨架 × 12 只手：核对「网格落点排序」与「骨 head 排序」的结论是否一致。
# 用法：powershell -ExecutionPolicy Bypass -File dev\run_seam_probe.ps1
param(
    [string]$Blender = "F:\Program Files\Blender\blender-5.2.0-windows-x64\blender.exe",
    [string]$Root = "D:\Users\ASUS\Documents\Code\addons\Convert-to-MMD",
    [string]$Probe = "dev\probe_seam_infer.py"
)
$probe = Join-Path $Root $Probe
$cases = @()
$cases += ,@("D:\Users\ASUS\3D Objects\王者世界镜\镜.blend", "SK_0102503000029.ao")
$cases += ,@("D:\Users\ASUS\3D Objects\sa2familyinfo_f_blue04_SF\04.blend", "PC_TP_Female_Blue04.ao")
$cases += ,@("D:\Users\ASUS\3D Objects\ElfGirl\ElfGirl.blend", "Armature")
$cases += ,@("D:\Users\ASUS\3D Objects\最终幻想7蒂法（完美绑定）\最终幻想7蒂法（完美绑定）.blend", "Tifa_Default_Armature")
$cases += ,@("D:\Users\ASUS\3D Objects\最终幻想7蒂法（完美绑定）\最终幻想7蒂法（完美绑定）.blend", "Tifa_rig")
$cases += ,@("D:\Users\ASUS\3D Objects\征战者（关羽）-贴图未处理\征战者.blend", "Armature")

$index = 0
foreach ($case in $cases) {
    $index++
    $log = Join-Path $env:TEMP ("probe_case_$index.log")
    & $Blender -b $case[0] --factory-startup --python $probe -- $case[0] $case[1] *> $log
    $lines = ([IO.File]::ReadAllText($log, [Text.Encoding]::UTF8)) -split "`r?`n"
    $hit = $lines | Where-Object { $_.TrimEnd().StartsWith("=====") -or $_.TrimEnd().StartsWith("  ---") -or $_.TrimEnd().StartsWith("      DIFF") }
    $hit
}
"PROBE_DONE"
