# -*- coding: utf-8 -*-
"""为每个分段生成 edge-tts 中文配音，输出到 音频/ 目录并记录时长。"""
import asyncio
import json
import os
import subprocess

import edge_tts
import imageio_ffmpeg

BASE = os.path.dirname(os.path.abspath(__file__))
AUDIO_DIR = os.path.join(BASE, "audio")
os.makedirs(AUDIO_DIR, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
VOICE = "zh-CN-YunjianNeural"   # 沉稳讲解男声
RATE = "+8%"

SEGMENTS = {
    "b01": "Convert to MMD 插件，11 月更新说明。",
    "b02": "本次完善了标准骨骼重建。骨骼坐标采用独立快照管理，重建后位置稳定不偏移；膝盖增加 0.5 度预弯下限，弯曲不足的腿部自动校正到 179.5 度；上下身骨骼链统一读取快照，保持连续。同时新增 VRM 骨骼预设。",
    "b03": "全新加入自动骨骼映射。名称、拓扑、几何、权重四类证据综合打分，配合回溯约束求解，保证左右镜像和主链父子顺序；左右轴由成对骨骼坐标自动推断，横躺模型也能识别。低置信度字段自动留空标红，映射依据可一键查看。",
    "b04": "映射能力持续增强。常用名表覆盖日文规范名与英文常用名，纯英文命名的骨架也能识别；打分求解独立成算法模块，新增二十二项单元测试；主界面转换按钮也已上移到面板顶部。",
    "b05": "A-Pose 转换全面升级。摆出 A-Pose 姿态后，直接读取 Blender 依赖图里变形后的网格顶点，写回基础形态键，再把当前姿态应用为新的静置姿态。全程不复制修改器、不重建形态键，修改器栈和表情数据保持原样。方案在 4.0 到 5.2 五个版本与真实工程中验证通过，转换前后画面零跳变。",
    "b06": "更多预设与转换流程，欢迎到 Gitee 与 B 站获取最新版本。",
}


async def synth(name, text):
    out = os.path.join(AUDIO_DIR, f"{name}.mp3")
    tts = edge_tts.Communicate(text, VOICE, rate=RATE)
    await tts.save(out)
    return out


def duration(path):
    r = subprocess.run(
        [FFMPEG, "-i", path, "-f", "null", "-"],
        capture_output=True, text=True,
    )
    for line in r.stderr.splitlines():
        if "time=" in line:
            t = line.split("time=")[1].split(" ")[0]
            hh, mm, ss = t.split(":")
            return int(hh) * 3600 + float(mm) * 60 + float(ss)
    return 0.0


async def main():
    durations = {}
    for name, text in SEGMENTS.items():
        out = await synth(name, text)
        d = duration(out)
        durations[name] = round(d, 2)
        print(f"{name}: {d:.2f}s  {os.path.basename(out)}")
    with open(os.path.join(AUDIO_DIR, "durations.json"), "w", encoding="utf-8") as f:
        json.dump(durations, f, ensure_ascii=False, indent=1)
    total = sum(durations.values())
    print(f"TOTAL: {total:.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
