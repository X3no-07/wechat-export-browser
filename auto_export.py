#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自动导出（定时只导新增）

用法：
  python auto_export.py
  python auto_export.py --peers wxid_aaa,wxid_bbb
  python auto_export.py --mode all   （默认 new：只导上次之后的新消息）

干的事：
  1. 按 config.json 里的 auto_peers（或 --peers 指定的）逐个导出，mode=new
  2. 写 send_request.json（和网页版“发送”写的一样，等接收方来取）
  3. 写 auto_export.log，记时间、每个会话导了几条、有没有失败

推不出去怎么办：
  - 这里的“推送” = 写好 send_request.json，等接收方经 Tailscale 来取。
    本机不能反向连接收方，所以脚本本身不主动发文件，只写好等取。
  - 如果写失败（比如解密库不见了、磁盘满了、库被微信占用锁住了），
    脚本会在日志里写清楚哪一步失败，并以非零退出码结束，
    定时任务会显示失败，你打开 auto_export.log 就能看到原因。
  - 如果成功但 0 条新消息，不算失败，日志里写“无新消息”。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

# Windows 控制台默认是 GBK，名字里带 ❤️ 这类表情会让 print 直接炸掉。
# 先把 stdout/stderr 改成 UTF-8，改不成就算了，log() 里还有一层兜底。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

LOG_PATH = os.path.join(HERE, "auto_export.log")


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_config():
    p = os.path.join(HERE, "config.json")
    if not os.path.exists(p):
        raise FileNotFoundError("找不到 config.json，请先把 config.example.json 复制成 config.json 并填好")
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--peers", default="", help="逗号分隔的 username（wxid_xxx），不填就用 config.json 里的 auto_peers")
    ap.add_argument("--mode", default="new", choices=["new", "all"], help="new=只导新增（默认），all=全部")
    ap.add_argument("--config", default="", help="配置文件路径，默认同目录 config.json")
    args = ap.parse_args()

    try:
        cfg = load_config() if not args.config else json.load(open(args.config, encoding="utf-8-sig"))
    except Exception as e:
        log(f"推送失败：读配置失败：{e}")
        return 1

    peers = [p.strip() for p in args.peers.split(",") if p.strip()]
    if not peers:
        peers = cfg.get("auto_peers", [])
    if not peers:
        # 没配 auto_peers 时，用水位文件里已有的会话（即以前导过的）
        try:
            out_dir = cfg.get("out_dir", "./export")
            wm_path = os.path.join(out_dir, "watermark.json")
            if os.path.exists(wm_path):
                with open(wm_path, encoding="utf-8") as f:
                    wm = json.load(f)
                peers = list(wm.keys())
        except Exception as e:
            log(f"推送失败：读水位失败：{e}")
            return 1
    if not peers:
        log("推送失败：没有要导的会话，请在 config.json 里填 auto_peers，或用 --peers 指定")
        return 1

    try:
        import wechat_export_server as srv
    except Exception as e:
        log(f"推送失败：加载导出模块失败：{e}")
        return 1

    results = []
    failed = []
    total = 0
    for p in peers:
        try:
            r = srv.export_peer(p, mode=args.mode)
            results.append(r)
            total += int(r.get("count", 0))
            log(f"导出 {r.get('peer_name', p)}：{r.get('count', 0)} 条（{args.mode}）")
        except Exception as e:
            failed.append(p)
            log(f"导出失败 {p}：{e}")

    # 写 send_request.json，和网页版“发送”一致
    try:
        out_dir = srv.OUT_DIR
        os.makedirs(out_dir, exist_ok=True)
        manifest = {
            "time": int(time.time()),
            "time_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "peers": peers,
            "mode": args.mode,
            "results": results,
            "files": [r.get("file") for r in results if r.get("file")],
            "failed": failed,
        }
        mpath = os.path.join(out_dir, "send_request.json")
        with open(mpath, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        log(f"已写 {mpath}，共 {total} 条，失败 {len(failed)} 个")
    except Exception as e:
        log(f"推送失败：写 send_request.json 失败：{e}")
        return 1

    if failed:
        log(f"推送未完成：{len(failed)} 个会话导出失败：{', '.join(failed)}，请看上面日志")
        return 1
    if total == 0 and args.mode == "new":
        log("无新消息：这次没有新增，不算失败")
    else:
        log(f"推送就绪：共 {total} 条，等接收方来取")
    return 0


if __name__ == "__main__":
    sys.exit(main())
