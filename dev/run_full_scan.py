"""全量回归驱动：跑遍模型目录下的所有 .blend，输出扫描快照。

用法：
    python dev/run_full_scan.py <输出文件>

每套骨架一行（TAB 分隔），格式与 dev/scan_all_models.py 一致。
路径含空格，故用 Python 驱动 subprocess，不走 shell，
避免 bash 分词把路径截断。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLENDER = os.environ.get(
    "BLENDER", r"E:\Programs\blender-5.1.0-windows-x64\blender.exe")
MODEL_DIR = os.environ.get(
    "MODEL_DIR", r"E:\3D Objects\downloaded_models_organized")


def main():
    out_path = sys.argv[1]
    models = []
    for dirpath, _dirnames, filenames in os.walk(MODEL_DIR):
        for name in sorted(filenames):
            if name.lower().endswith(".blend"):
                models.append(os.path.join(dirpath, name))
    models.sort()
    print("模型数：%d" % len(models))

    # blender 的 stdout 是块缓冲的：进程退出时若没刷干净，最后一个
    # 模型的输出会整段丢失（实测 YangGuifei 排在最后，两套骨架都没进
    # 快照）。故用 PYTHONUNBUFFERED=1 强制逐行刷新。
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    cmd = [BLENDER, "--background", "--factory-startup",
           "--python", os.path.join(ROOT, "dev", "scan_all_models.py"),
           "--"] + models
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    rows = []
    for line in proc.stdout.splitlines():
        if line.startswith("R\t"):
            rows.append(line)
    with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(rows))
        handle.write("\n")
    print("骨架套数：%d" % len(rows))
    print("已写入：%s" % out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
