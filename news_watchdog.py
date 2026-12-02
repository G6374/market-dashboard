#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
资讯更新看门狗（本机运行）

背景：GitHub Actions 的定时调度常被延迟甚至整段跳过，导致某天资讯缺失。
本脚本只读取一个极小的状态文件 news_status.json（约 30 字节，下载快、不受大文件截断影响），
判断线上最新资讯日期是否落后于「昨天」；若落后，自动通过 GitHub API 触发 update.yml 补更，
并等待完成、复查。用于兜住 GitHub 调度漏跑的情况。

只读操作 + 触发 workflow_dispatch，不改任何数据、不覆盖资讯。
用法：python news_watchdog.py
"""
import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

TZ = dt.timezone(dt.timedelta(hours=8))
STATUS_PATH = "news_status.json"


def yesterday_str():
    return (dt.datetime.now(TZ).date() - dt.timedelta(days=1)).isoformat()


def gh_api():
    remote = subprocess.check_output(["git", "config", "--get", "remote.origin.url"], text=True).strip()
    m = re.match(r"https://([^@]+)@github\.com/([^/]+)/([^/\.]+)", remote)
    if not m:
        raise RuntimeError("无法从 git remote 解析 PAT/仓库")
    pat, owner, repo = m.group(1), m.group(2), m.group(3)
    api = f"https://api.github.com/repos/{owner}/{repo}"
    headers = {"Authorization": "Bearer " + pat, "Accept": "application/vnd.github+json", "User-Agent": "watchdog"}
    return api, headers


def getj(api, headers, path):
    req = urllib.request.Request(api + path, headers=headers)
    return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())


def read_remote_status(api=None, headers=None):
    """通过 Contents API 读取线上状态文件（仅几十字节，稳定不截断）；失败返回 None。"""
    if api is None or headers is None:
        api, headers = gh_api()
    for i in range(4):
        try:
            obj = getj(api, headers, "/contents/" + STATUS_PATH)
            body = base64.b64decode(obj["content"]).decode("utf-8", "replace").strip()
            st = json.loads(body)
            d = str(st.get("updatedAt") or "").strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}$", d):
                return d
            return None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None  # 状态文件尚不存在
            print(f"  读取状态文件失败（HTTP {e.code}），重试 {i+1}/4", flush=True)
        except Exception as e:
            print(f"  读取状态文件失败（{type(e).__name__}），重试 {i+1}/4", flush=True)
        time.sleep(4)
    return None


def dispatch(api, headers):
    req = urllib.request.Request(
        api + "/actions/workflows/update.yml/dispatches",
        data=json.dumps({"ref": "main"}).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    resp = urllib.request.urlopen(req, timeout=30)
    return resp.status


def wait_latest_run(api, headers, known_id, timeout=480):
    start = time.time()
    while time.time() - start < timeout:
        try:
            runs = getj(api, headers, "/actions/workflows/update.yml/runs?per_page=5")["workflow_runs"]
            fresh = [x for x in runs if x["id"] != known_id]
            if fresh:
                x = fresh[0]
                if x["status"] == "completed":
                    print(f"  补更任务 {x['id']} 完成：{x['conclusion']}", flush=True)
                    return True
        except Exception as e:
            print(f"  查询任务状态失败（{type(e).__name__}），稍后重试", flush=True)
        time.sleep(20)
    return False


def main():
    yest = yesterday_str()
    print(f"== 资讯更新看门狗 ==\n北京时间昨天应为：{yest}", flush=True)

    api, headers = gh_api()
    status = read_remote_status(api, headers)
    if status is None:
        # 状态文件尚不存在（首次部署前）：直接触发一次补更，让云端生成它
        print("  线上尚无状态文件，触发一次更新以初始化", flush=True)
        try:
            print("  dispatch:", dispatch(api, headers), flush=True)
        except Exception as e:
            print(f"  触发失败：{type(e).__name__}: {e}", flush=True)
            sys.exit(2)
        return

    print(f"  线上最新资讯日期：{status}", flush=True)
    if status >= yest:
        print("  状态正常，无需补更。", flush=True)
        return

    print("  检测到资讯落后，触发云端补更……", flush=True)
    try:
        runs = getj(api, headers, "/actions/workflows/update.yml/runs?per_page=1")["workflow_runs"]
        known = runs[0]["id"] if runs else None
        print("  dispatch:", dispatch(api, headers), flush=True)
    except Exception as e:
        print(f"  触发失败：{type(e).__name__}: {e}", flush=True)
        sys.exit(2)

    wait_latest_run(api, headers, known)
    new_status = read_remote_status(api, headers)
    print(f"  复查线上最新资讯日期：{new_status}", flush=True)
    if new_status and new_status >= yest:
        print("  补更成功，资讯已追上。", flush=True)
    else:
        print("  补更后仍未追上（可能云端再次漏跑），下次看门狗会再试。", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
