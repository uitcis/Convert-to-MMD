#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convert-to-MMD 独立发版脚本（不依赖 Gitee 流水线，不依赖 AI 记忆）。

一条命令完成 Gitee 发版全流程：
  1. 自动发现 Gitee 访问令牌（三处来源，见 find_token）
  2. 从 CHANGELOG.md 解析版本号（权威来源，无需外部传参）
  3. 打包 zip（顶层目录 Convert-to-MMD/，按白名单排除 dev/ 等非插件文件）
  4. 重建附注标签 V<x.y>（标签说明 = CHANGELOG 全文，uitype=tag）
  5. 创建 Release（发布正文 = CHANGELOG 全文）
  6. 上传发行包附件

用法：
  python dev/release.py --dry-run     # 只解析 + 打包，不做任何 git/网络写操作
  python dev/release.py               # 完整发版
  python dev/release.py --version V1.11  # 显式指定版本（默认从 CHANGELOG 解析）

前置条件：CHANGELOG.md 顶部版本号已更新并已提交（两次提交约定中的第 2 次纯版本号提交）。
本脚本不修改、不提交 CHANGELOG.md，只读取它。

幂等性：可重复运行。已存在的 tag / Release / 附件会被先删除再重建，结果一致。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
RELEASE_DIR = ROOT / "dev" / "_release"
API = "https://gitee.com/api/v5"

# 发行包白名单：与（已废弃的）.workflow/发版.yml 打包规则一致
INCLUDE_FILES = [
    "__init__.py", "properties.py", "ui_panel.py",
    "bone_map_and_group.py", "bone_utils.py", "encoding_patch.py",
    "README.md", "LICENSE", "CHANGELOG.md",
]
INCLUDE_DIRS = ["operators", "presets", "tools"]
SKIP_DIRS = {"__pycache__", ".workflow", ".workbuddy", ".git"}
SKIP_EXT = {".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ds_store"}
ZIP_TOP = "Convert-to-MMD"


def log(msg):
    print(msg, flush=True)


def run(cmd, **kw):
    """在仓库根目录执行子进程，返回 CompletedProcess（文本输出）。"""
    return subprocess.run(
        cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", **kw
    )


# ---------------------------------------------------------------- token ----
def find_token(explicit=None):
    """按优先级自动发现 Gitee 令牌；不把令牌写死在脚本或记忆里。

    顺序：
      1. --token 显式传入
      2. 环境变量 GITEE_TOKEN
      3. git credential fill（Windows 凭据管理器 / 系统 credential helper）
      4. ~/.gitee_token 纯文本文件
    """
    if explicit:
        return explicit.strip()
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if tok:
        log("[token] 来源：环境变量 GITEE_TOKEN")
        return tok
    # git credential helper（本机 git push 已可用，说明此处有凭据）
    try:
        p = run(["git", "credential", "fill"], input="protocol=https\nhost=gitee.com\n\n")
        for line in p.stdout.splitlines():
            if line.startswith("password="):
                tok = line.split("=", 1)[1].strip()
                if tok:
                    log("[token] 来源：git credential helper")
                    return tok
    except Exception:
        pass
    # 纯文本文件
    f = Path.home() / ".gitee_token"
    if f.is_file():
        tok = f.read_text(encoding="utf-8", errors="replace").strip()
        if tok:
            log("[token] 来源：~/.gitee_token")
            return tok
    raise RuntimeError(
        "未找到 Gitee 令牌。请设置其一：环境变量 GITEE_TOKEN、"
        "git credential（git push gitee 能成功即有）、或 ~/.gitee_token 文件。"
    )


# ------------------------------------------------------------------ repo ----
def parse_repo():
    """从 git remote origin 解析 owner/repo。"""
    p = run(["git", "remote", "get-url", "origin"])
    if p.returncode != 0:
        raise RuntimeError("读取 git remote origin 失败：" + p.stdout.strip())
    url = p.stdout.strip()
    m = re.search(r"[:/]([^:/]+)/([^/]+?)(?:\.git)?$", url)
    if not m:
        raise RuntimeError("无法从 remote 解析 owner/repo：" + url)
    return m.group(1), m.group(2)


# --------------------------------------------------------------- version ----
def parse_version(explicit=None):
    """从 CHANGELOG.md 第一个 '## [x.y] ...' 条目解析版本号。"""
    if explicit:
        v = explicit.strip().lstrip("Vv")
        return v, "V" + v
    text = CHANGELOG.read_text(encoding="utf-8")
    m = re.search(r"^##\s*\[?(\d+\.\d+(?:\.\d+)?)\]?", text, re.M)
    if not m:
        raise RuntimeError("CHANGELOG.md 中找不到 '## [x.y]' 版本条目")
    v = m.group(1)
    return v, "V" + v


def head_sha():
    p = run(["git", "rev-parse", "HEAD"])
    if p.returncode != 0:
        raise RuntimeError("读取 HEAD 失败：" + p.stdout.strip())
    return p.stdout.strip()


def check_conditions():
    """发版前的基础校验，失败即中止（不产生任何副作用）。"""
    if not CHANGELOG.is_file():
        raise RuntimeError("CHANGELOG.md 不存在")
    p = run(["git", "status", "--porcelain"])
    unexpected = [l for l in p.stdout.splitlines() if l.strip()]
    # 允许 dev/_release（打包产物）存在，其余工作区改动提示但不阻断
    real = [l for l in unexpected if "dev/_release" not in l]
    if real:
        log("[warn] 工作区存在未提交改动（打包将使用当前工作区文件）：")
        for l in real[:10]:
            log("       " + l)
    p = run(["git", "rev-parse", "--is-inside-work-tree"])
    if p.stdout.strip() != "true":
        raise RuntimeError("当前目录不是 git 仓库")


# ---------------------------------------------------------------- package ---
def build_zip(version, tag):
    """按白名单打包，返回 zip 绝对路径。"""
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    out = RELEASE_DIR / f"Convert-to-MMD-{tag}.zip"
    stage_root = Path(tempfile.mkdtemp(prefix="c2mm_release_"))
    stage = stage_root / ZIP_TOP
    stage.mkdir()
    try:
        for name in INCLUDE_FILES:
            src = ROOT / name
            if not src.is_file():
                raise RuntimeError(f"打包缺少必需文件：{name}")
            shutil.copy2(src, stage / name)
        for d in INCLUDE_DIRS:
            src = ROOT / d
            if not src.is_dir():
                raise RuntimeError(f"打包缺少必需目录：{d}/")
            for cur, dirs, files in os.walk(src):
                dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
                rel = Path(cur).relative_to(ROOT)
                dst = stage / rel
                dst.mkdir(parents=True, exist_ok=True)
                for fn in files:
                    if Path(fn).suffix.lower() in SKIP_EXT or fn == ".DS_Store":
                        continue
                    shutil.copy2(Path(cur) / fn, dst / fn)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for cur, dirs, files in os.walk(stage):
                dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
                for fn in files:
                    p = Path(cur) / fn
                    z.write(p, p.relative_to(stage_root).as_posix())
        return out, len(zipfile.ZipFile(out).namelist())
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


# -------------------------------------------------------------------- api ---
def api(method, path, token, params=None, body=None):
    """调用 Gitee v5 API，返回 (status, json对象)。"""
    q = {"access_token": token}
    if params:
        q.update(params)
    url = API + path + "?" + urllib.parse.urlencode(q)
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"message": raw[:300]}


def require(status, data, action):
    if status >= 400:
        raise RuntimeError(f"{action} 失败（HTTP {status}）：{data}")
    return data


def get_release_by_tag(owner, repo, tag, token):
    st, d = api("GET", f"/repos/{owner}/{repo}/releases/tags/{tag}", token)
    return d if st == 200 and isinstance(d, dict) and d.get("id") else None


def upload_asset(owner, repo, rel_id, zip_path, token):
    # 先删同名附件（Gitee 不允许同名重复上传）
    st, assets = api("GET", f"/repos/{owner}/{repo}/releases/{rel_id}/assets", token)
    if st == 200 and isinstance(assets, list):
        for a in assets:
            if a.get("name") == zip_path.name:
                api("DELETE", f"/repos/{owner}/{repo}/releases/assets/{a['id']}", token)
    boundary = "----ConvertToMMDReleaseBoundary"
    payload = zip_path.read_bytes()
    body = bytearray()
    body += f"--{boundary}\r\n".encode("ascii")
    body += (
        f'Content-Disposition: form-data; name="file"; filename="{zip_path.name}"\r\n'
        "Content-Type: application/zip\r\n\r\n"
    ).encode("utf-8")
    body += payload
    body += f"\r\n--{boundary}--\r\n".encode("ascii")
    q = urllib.parse.urlencode({"access_token": token})
    url = f"{API}/repos/{owner}/{repo}/releases/{rel_id}/attach_files?{q}"
    req = urllib.request.Request(url, data=bytes(body), method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"message": raw[:300]}


# -------------------------------------------------------------------- git ---
def remote_tag_exists(tag):
    p = run(["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"])
    return bool(p.stdout.strip())


def delete_tag(tag):
    if remote_tag_exists(tag):
        log(f"[git] 删除远端 tag {tag}")
        p = run(["git", "push", "origin", "--delete", tag])
        if p.returncode != 0:
            raise RuntimeError("删除远端 tag 失败：" + p.stdout.strip())
    p = run(["git", "tag", "-d", tag])
    if p.returncode == 0:
        log(f"[git] 删除本地 tag {tag}")


def create_annotated_tag(tag, sha, body_text):
    # 用 CHANGELOG 全文作为附注说明
    msg_file = RELEASE_DIR / f".tagmsg_{tag}.tmp"
    msg_file.write_text(body_text, encoding="utf-8")
    try:
        p = run(["git", "-c", "user.name=uitcis", "tag", "-a", tag, "-F", str(msg_file), sha])
        if p.returncode != 0:
            raise RuntimeError("创建附注 tag 失败：" + p.stdout.strip())
        p = run(["git", "push", "origin", tag])
        if p.returncode != 0:
            raise RuntimeError("推送 tag 失败：" + p.stdout.strip())
        log(f"[git] 已创建并推送附注 tag {tag} -> {sha[:8]}")
    finally:
        msg_file.unlink(missing_ok=True)


# -------------------------------------------------------------------- main --
def main():
    ap = argparse.ArgumentParser(description="Convert-to-MMD 独立发版脚本")
    ap.add_argument("--dry-run", action="store_true", help="只解析+打包，不做 git/网络写操作")
    ap.add_argument("--version", help="显式指定版本（如 V1.11），默认从 CHANGELOG.md 解析")
    ap.add_argument("--token", help="显式指定 Gitee token（否则自动发现）")
    args = ap.parse_args()

    log("=" * 60)
    log("Convert-to-MMD 独立发版" + ("（dry-run，不写远端）" if args.dry_run else ""))
    log("=" * 60)

    check_conditions()
    version, tag = parse_version(args.version)
    owner, repo = parse_repo()
    sha = head_sha()
    log(f"[info] 版本：{version}  tag：{tag}")
    log(f"[info] 仓库：{owner}/{repo}  HEAD：{sha[:8]}")

    body_text = CHANGELOG.read_text(encoding="utf-8")
    zip_path, nfiles = build_zip(version, tag)
    log(f"[pack] 已打包：{zip_path.name}  ({zip_path.stat().st_size} 字节, {nfiles} 个文件)")

    if args.dry_run:
        log("[done] dry-run 完成。未执行任何 git/网络写操作。")
        log(f"       发行包：{zip_path}")
        return 0

    token = find_token(args.token)
    st, me = api("GET", "/user", token)
    require(st, me, "校验令牌")
    log(f"[info] 令牌身份：{me.get('login')}")

    # 删 tag 会级联删掉该 tag 下的 Release，所以只需删 tag，不要再单独删 Release。
    # （曾因「删 Release + 删 tag」两次删除叠加产生时序竞争，把随后新建的 Release 也清掉。）
    delete_tag(tag)
    # 等待删除落地：确认远端 tag 与 Release 都消失
    for i in range(15):
        if not remote_tag_exists(tag) and not get_release_by_tag(owner, repo, tag, token):
            break
        time.sleep(1)
    log("[gitee] 旧 tag / Release 已清除")

    # 重建附注 tag（轻量 tag 无法补 message）
    create_annotated_tag(tag, sha, body_text)

    # 创建 Release
    release_body = {
        "tag_name": tag,
        "name": tag,
        "body": body_text,
        "target_commitish": sha,
        "prerelease": False,
    }
    st, d = api("POST", f"/repos/{owner}/{repo}/releases", token, body=release_body)
    require(st, d, "创建 Release")
    rel_id = d.get("id")
    log(f"[gitee] 已创建 Release id={rel_id}  tag={d.get('tag_name')}")

    # 等待 Release 持久化：确认按 tag 能查到且 id 一致，再传附件
    for i in range(15):
        persisted = get_release_by_tag(owner, repo, tag, token)
        if persisted and persisted.get("id") == rel_id:
            break
        time.sleep(1)
    else:
        raise RuntimeError(f"Release {rel_id} 创建后未能持久化，停止（未上传附件）")
    log(f"[gitee] Release {rel_id} 已持久化")

    # 上传附件
    st, d = upload_asset(owner, repo, rel_id, zip_path, token)
    require(st, d, "上传附件")
    log(f"[gitee] 已上传附件：{d.get('name')}  ({d.get('size')} 字节)")

    # 复核
    st, latest = api("GET", f"/repos/{owner}/{repo}/releases/latest", token)
    log(f"[verify] latest release = {latest.get('tag_name')}")
    log("=" * 60)
    log(f"完成：{tag} 已发布，标签说明与发布正文均为 CHANGELOG 全文。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        log("[ERROR] " + str(e))
        sys.exit(1)
