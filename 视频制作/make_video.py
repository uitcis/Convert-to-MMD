# -*- coding: utf-8 -*-
"""合成更新说明视频：分段幻灯片 + AI 配音 + 硬字幕 → MP4。"""
import json
import os
import subprocess

from PIL import Image, ImageDraw, ImageFont

import imageio_ffmpeg

BASE = os.path.dirname(os.path.abspath(__file__))
PNG_DIR = os.path.join(BASE, "slides_png")
AUDIO_DIR = os.path.join(BASE, "audio")
OUT_DIR = os.path.join(BASE, "output")
os.makedirs(OUT_DIR, exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
W, H = 1920, 1080
FPS = 30
LEAD = 0.4    # 旁白前置静音
TAIL = 0.6    # 段尾留白
SUB_FONT = "C:/Windows/Fonts/msyh.ttc"
SUB_SIZE = 44

SEGMENTS = {
    "b01": "Convert to MMD 插件，11 月更新说明。",
    "b02": "本次完善了标准骨骼重建。骨骼坐标采用独立快照管理，重建后位置稳定不偏移；膝盖增加 0.5 度预弯下限，弯曲不足的腿部自动校正到 179.5 度；上下身骨骼链统一读取快照，保持连续。同时新增 VRM 骨骼预设。",
    "b03": "全新加入自动骨骼映射。名称、拓扑、几何、权重四类证据综合打分，配合回溯约束求解，保证左右镜像和主链父子顺序；左右轴由成对骨骼坐标自动推断，横躺模型也能识别。低置信度字段自动留空标红，映射依据可一键查看。",
    "b04": "映射能力持续增强。常用名表覆盖日文规范名与英文常用名，纯英文命名的骨架也能识别；打分求解独立成算法模块，新增二十二项单元测试；主界面转换按钮也已上移到面板顶部。",
    "b05": "A-Pose 转换全面升级。摆出 A-Pose 姿态后，直接读取 Blender 依赖图里变形后的网格顶点，写回基础形态键，再把当前姿态应用为新的静置姿态。全程不复制修改器、不重建形态键，修改器栈和表情数据保持原样。方案在 4.0 到 5.2 五个版本与真实工程中验证通过，转换前后画面零跳变。",
    "b06": "更多预设与转换流程，欢迎到 Gitee 与 B 站获取最新版本。",
}


def split_subtitles(text, limit=26):
    """把段落拆成 ≤limit 字的字幕短句。"""
    clauses = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "。；，、：？！":
            clauses.append(buf)
            buf = ""
    if buf:
        clauses.append(buf)
    subs, cur = [], ""
    for c in clauses:
        if len(cur) + len(c) <= limit:
            cur += c
        else:
            if cur:
                subs.append(cur)
            cur = c
    if cur:
        subs.append(cur)
    return subs


def render_sub_png(name, text):
    """渲染一条字幕到透明 PNG（带描边），返回文件路径。"""
    font = ImageFont.truetype(SUB_FONT, SUB_SIZE)
    dummy = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(dummy)
    box = d.textbbox((0, 0), text, font=font, stroke_width=3)
    tw, th = box[2] - box[0], box[3] - box[1]
    img = Image.new("RGBA", (tw + 40, th + 40), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    dr.text((20 - box[0], 20 - box[1]), text, font=font,
            fill=(255, 255, 255, 255), stroke_width=3,
            stroke_fill=(10, 14, 24, 220))
    p = os.path.join(OUT_DIR, f"sub_{name}.png")
    img.save(p)
    return p, tw + 40


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-3000:])


def make_segment(name, dur, idx):
    """单段视频：静态页 + 延迟 0.4s 的配音 + 字幕 overlay。"""
    img = os.path.join(PNG_DIR, f"slide_{idx + 1:02d}.png")
    mp3 = os.path.join(AUDIO_DIR, f"{name}.mp3")
    out = os.path.join(OUT_DIR, f"seg_{name}.mp4")

    subs = split_subtitles(SEGMENTS[name])
    d = dur - LEAD - TAIL
    total_chars = sum(len(s) for s in subs)
    t0 = LEAD
    entries, last = [], []
    for s in subs:
        span = d * len(s) / total_chars
        entries.append((s, t0, t0 + span))
        t0 += span

    inputs = ["-loop", "1", "-framerate", str(FPS), "-i", img, "-i", mp3]
    sub_pngs = [render_sub_png(f"{name}_{k}", s) for k, (s, a, b) in enumerate(entries)]
    for p, _w in sub_pngs:
        inputs += ["-i", p]

    fc = [f"[1:a]adelay={int(LEAD * 1000)}|{int(LEAD * 1000)}[a]"]
    cur = "0:v"
    for k, (_s, a, b) in enumerate(entries):
        nxt = f"v{k + 1}" if k < len(entries) - 1 else "vout"
        _, sw = sub_pngs[k]
        fc.append(
            f"[{cur}][{k + 2}:v]overlay=(W-w)/2:H-h-48:"
            f"enable='between(t,{a:.2f},{b:.2f})'[{nxt}]"
        )
        cur = nxt
    fc.append(f"[vout]format=yuv420p[v]")
    fc.append("[a]anull[aout]")

    cmd = [FFMPEG, "-y", *inputs,
           "-filter_complex", ";".join(fc),
           "-map", "[v]", "-map", "[aout]",
           "-t", f"{dur:.2f}", "-r", str(FPS),
           "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-c:a", "aac", "-b:a", "160k", out]
    run(cmd)
    return out


def main():
    durations = json.load(open(os.path.join(AUDIO_DIR, "durations.json"), encoding="utf-8"))
    order = [f"b{i:02d}" for i in range(1, 7)]
    seg_files = []
    for i, name in enumerate(order):
        dur = durations[name] + LEAD + TAIL
        out = make_segment(name, dur, i)
        seg_files.append(out)
        print(f"{name}: seg done ({dur:.2f}s)")

    # 拼接
    list_file = os.path.join(OUT_DIR, "concat.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for p in seg_files:
            f.write(f"file '{p}'\n")
    final = os.path.join(BASE, "更新说明视频_11月.mp4")
    run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", list_file,
         "-c", "copy", final])
    print("FINAL:", final, f"({os.path.getsize(final) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
