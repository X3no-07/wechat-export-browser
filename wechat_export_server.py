#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微信一键导出 - 本地浏览器版（只在你电脑上跑，不上公网）

原理（复用已验证的 export_mygirl.py）：
  只读已解密的明文 SQLite（wcdb-key-tool 解出的那份），不做取密钥、
  不读 all_keys.json、不碰加密原库。
  - message/message_N.db 的 Msg_<md5(username)> 表 -> 原始消息
  - contact/contact.db 的 contact -> username -> 备注名/昵称
  - session/session.db 的 SessionTable -> 会话列表

安全：
  - 只绑 127.0.0.1（本机）+ 可选 Tailscale IP，默认端口 8765
  - 全站要密码（首次运行自动生成，存在同目录 password.txt，只有本机能读）
  - 绝不提供 all_keys.json、绝不提供 decrypted/*.db 原文件下载
  - 发前必须在页面点预览确认，才会生成 JSON
  - 发送 = 在本机生成 JSON + 写 outbox/send_request.json，
    再由接收方经 Tailscale 来取（PC 不能反向连接收方），
    发送 = 在本机生成 JSON + 写 send_request.json，等接收方来取

用法（在电脑上）：
  python wechat_export_server.py
  浏览器打开 http://127.0.0.1:8765 ，输入 password.txt 里的密码
  勾选人/群 -> 选 新增 / 全部 -> 预览 -> 确认导出 -> 发送

依赖：只用 Python 标准库 + export_mygirl.py（同目录）。
"""
import hashlib
import html
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Windows 控制台默认是 GBK，名字里带 ❤️ 这类表情会让 print 直接炸掉。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import export_mygirl as em
except Exception as e:
    print(f"[!] 找不到 export_mygirl.py: {e}", flush=True)
    raise

# ---- 配置：改这里，或用同目录 config.json 覆盖 ----
DECRYPTED = r"C:\path\to\decrypted"  # 改成你自己解密库的路径，或在 config.json 里填 decrypted
OUT_DIR = r"C:\path\to\export"  # 改成你自己的导出目录，或在 config.json 里填 out_dir
ME_WXID = "wxid_your_own_id"  # 改成你自己的微信号 wxid，或在 config.json 里填 me_wxid
PORT = 8765
CONFIG_PATH = os.path.join(HERE, "config.json")
if os.path.exists(CONFIG_PATH):
    try:
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        DECRYPTED = cfg.get("decrypted", DECRYPTED)
        OUT_DIR = cfg.get("out_dir", OUT_DIR)
        ME_WXID = cfg.get("me_wxid", ME_WXID)
        PORT = int(cfg.get("port", PORT))
    except Exception as e:
        print(f"[!] config.json 读失败，用默认: {e}", flush=True)

PASSWORD_PATH = os.path.join(HERE, "password.txt")
if os.path.exists(PASSWORD_PATH):
    with open(PASSWORD_PATH, encoding="utf-8") as f:
        PASSWORD = f.read().strip()
else:
    PASSWORD = secrets.token_urlsafe(12)
    with open(PASSWORD_PATH, "w", encoding="utf-8") as f:
        f.write(PASSWORD)
    print(f"[+] 已生成密码，存在 {PASSWORD_PATH}", flush=True)

WATERMARK_PATH = os.path.join(OUT_DIR, "watermark.json")

def load_watermark():
    if os.path.exists(WATERMARK_PATH):
        try:
            with open(WATERMARK_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_watermark(wm):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(WATERMARK_PATH, "w", encoding="utf-8") as f:
        json.dump(wm, f, ensure_ascii=False, indent=2)

def load_auto_peers():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            return list(cfg.get("auto_peers", []) or [])
        except Exception:
            return []
    return []

def save_auto_peers(peers):
    # 只改 auto_peers，其他配置原样保留
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    cfg["decrypted"] = cfg.get("decrypted", DECRYPTED)
    cfg["out_dir"] = cfg.get("out_dir", OUT_DIR)
    cfg["me_wxid"] = cfg.get("me_wxid", ME_WXID)
    cfg["port"] = cfg.get("port", PORT)
    seen = set()
    clean = []
    for p in peers or []:
        if isinstance(p, str) and p and p not in seen:
            seen.add(p)
            clean.append(p)
    cfg["auto_peers"] = clean
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return clean

def load_pinned_peers():
    # 页面上手动置顶的会话：微信的置顶状态不在解密库里（SessionTable 没有置顶字段），
    # 所以置顶只能在这里记一份，存在 config.json 的 pinned_peers 里，置顶的排在列表最前面。
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            return list(cfg.get("pinned_peers", []) or [])
        except Exception:
            return []
    return []

def save_pinned_peers(peers):
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    cfg["decrypted"] = cfg.get("decrypted", DECRYPTED)
    cfg["out_dir"] = cfg.get("out_dir", OUT_DIR)
    cfg["me_wxid"] = cfg.get("me_wxid", ME_WXID)
    cfg["port"] = cfg.get("port", PORT)
    seen = set()
    clean = []
    for p in peers or []:
        if isinstance(p, str) and p and p not in seen:
            seen.add(p)
            clean.append(p)
    cfg["pinned_peers"] = clean
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return clean

def list_sessions():
    """返回 423 个会话：username、显示名、单聊/群、最后时间、摘要。"""
    base = DECRYPTED
    contact_info = em.build_contact_map(os.path.join(base, "contact", "contact.db"))
    # 群名：chat_room_info_detail 里没有名字，用 contact 的 nick/remark；群 username 以 @chatroom 结尾
    sessions = []
    sdb = os.path.join(base, "session", "session.db")
    if not os.path.exists(sdb):
        return sessions, contact_info
    c = sqlite3.connect(f"file:{sdb}?mode=ro", uri=True)
    try:
        rows = c.execute(
            "SELECT username, type, summary, last_timestamp FROM SessionTable ORDER BY sort_timestamp DESC"
        ).fetchall()
    finally:
        c.close()
    for username, stype, summary, last_ts in rows:
        name = contact_info.get(username, username)
        is_group = username.endswith("@chatroom") or stype == 2
        # summary 在 WCDB 里可能是压缩/二进制，只取可打印部分做预览
        summ = ""
        if isinstance(summary, bytes):
            try:
                summ = summary.decode("utf-8", errors="ignore")[:80]
            except Exception:
                summ = ""
        elif isinstance(summary, str):
            summ = summary[:80]
        sessions.append({
            "username": username,
            "name": name,
            "is_group": bool(is_group),
            "type": int(stype) if stype is not None else 0,
            "last_timestamp": int(last_ts) if last_ts else 0,
            "last_time": datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d %H:%M") if last_ts else "",
            "summary": summ,
        })
    # 置顶的排最前面（其余仍按最后消息时间排）。注意：原来 render 只取前 200 条，
    # 排 200 名开外的会话在列表里根本看不到，只能靠搜索框找，这次一起修掉，全部都渲染。
    pinned = set(load_pinned_peers())
    for s in sessions:
        s["pinned"] = s["username"] in pinned
    sessions.sort(key=lambda s: (not s["pinned"], -(s["last_timestamp"] or 0)))
    return sessions, contact_info

def export_peer(peer, mode="all"):
    """导出单个会话为 MY_GIRL.json 同格式。mode=new 只导 watermark 之后的新消息。"""
    base = DECRYPTED
    contact_info = em.build_contact_map(os.path.join(base, "contact", "contact.db"))
    n2i = em.build_name2id(
        os.path.join(base, "message", "message_fts.db"),
        os.path.join(base, "message", "message_1.db"))
    rows, table, n2i_by_db = em.load_messages(base, peer, n2i, contact_info)
    wm = load_watermark()
    since = 0
    if mode == "new":
        since = int(wm.get(peer, {}).get("last_time", 0))
    my_name = contact_info.get(ME_WXID, ME_WXID)
    peer_name = contact_info.get(peer, peer)
    msgs = []
    seen = set()
    max_time = since
    for fn, r in rows:
        (local_id, local_type, sender_id, create_time, sort_seq, server_id,
         mc, src, ct_mc, ct_src) = r
        if mode == "new" and create_time <= since:
            continue
        key = (local_id, server_id, create_time, sender_id)
        if key in seen:
            continue
        seen.add(key)
        mc_text = em.decode_field(mc, ct_mc)
        src_text = em.decode_field(src, ct_src) if ct_src else ""
        tag, body = em.render_content(local_type, mc_text, src_text, ct_mc, ct_src)
        local_n2i = n2i_by_db.get(fn, {})
        sender_u = local_n2i.get(sender_id) or ""
        if not sender_u:
            sender_u = peer
        who = contact_info.get(sender_u, sender_u)
        is_me = (sender_u == ME_WXID)
        msgs.append({
            "time": create_time,
            "sort": sort_seq or 0,
            "local_id": local_id,
            "type": local_type,
            "type_name": tag,
            "sender_u": sender_u,
            "sender": who,
            "is_me": 1 if is_me else 0,
            "content": body,
        })
        if create_time > max_time:
            max_time = create_time
    msgs.sort(key=lambda x: (x["time"], x["sort"], x["local_id"]))
    os.makedirs(OUT_DIR, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in ("_", "-", " ") else "_" for ch in peer_name)[:50].strip() or peer[:12]
    out_path = os.path.join(OUT_DIR, f"{safe}.json")
    if mode == "new" and not msgs:
        # 新增为 0 时不覆盖已有的全量文件，避免把旧文件写成空
        return {"peer": peer, "peer_name": peer_name, "count": 0,
                "mode": mode, "since": since, "max_time": max_time,
                "file": out_path, "time_range": [0, 0]}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"peer": peer_name, "me": my_name, "count": len(msgs),
                   "messages": msgs, "mode": mode, "since": since}, f, ensure_ascii=False, indent=2)
    # 更新水位：只在导出的消息确实更新时才动，first_time 只记第一次（或更早的补导）
    if msgs and max_time > since:
        old = wm.get(peer, {})
        first_time = old.get("first_time") or msgs[0]["time"]
        if old.get("first_time") and msgs[0]["time"] < old["first_time"]:
            first_time = msgs[0]["time"]
        wm[peer] = {"first_time": int(first_time), "last_time": max_time, "last_export": int(time.time()), "count": len(msgs)}
        save_watermark(wm)
    return {"peer": peer, "peer_name": peer_name, "count": len(msgs),
            "mode": mode, "since": since, "max_time": max_time,
            "file": out_path,
            "time_range": [msgs[0]["time"], msgs[-1]["time"]] if msgs else [0, 0]}

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>微信一键导出（本机）</title>
<style>
/* Apple 设计（WWDC《Designing Fluid Interfaces》）：系统字体、紧字距大标题、
   毛玻璃材质、按下即反馈、弹簧动效、减弱动效与深色模式。功能与接口一字未动。 */
:root{
  --bg:#f5f5f7; --bg-translucent:rgba(245,245,247,.45);
  --card:rgba(255,255,255,.42); --card-solid:#fff;
  --text:#1d1d1f; --muted:#86868b; --hairline:rgba(0,0,0,.08);
  --accent:#07c160; --sec:#576b95;
  --field:rgba(0,0,0,.05); --bubble-peer:#fff; --bubble-me:#95ec69;
  --warn:#b3261e; --shadow:0 8px 24px rgba(0,0,0,.08);
  --spring:cubic-bezier(.22,1,.36,1);
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#000; --bg-translucent:rgba(0,0,0,.45);
    --card:rgba(28,28,30,.42); --card-solid:#1c1c1e;
    --text:#f5f5f7; --muted:#98989d; --hairline:rgba(255,255,255,.12);
    --field:rgba(255,255,255,.1); --bubble-peer:#2c2c2e;
    --shadow:0 8px 24px rgba(0,0,0,.4);
  }
  .chip-tag{background:#1d3a24;border-color:#2e5c35;color:#e5f5e9}
  .mini-btn.pin-on{background:#4a3f10;color:#ffe58a}
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.6 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
/* 液态玻璃要折射的东西：页面底下慢慢漂的彩色光晕（深色下是暗色光晕） */
body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;
  background:
    radial-gradient(480px 360px at 12% 8%, rgba(7,193,96,.20), transparent 70%),
    radial-gradient(520px 420px at 88% 18%, rgba(87,107,149,.22), transparent 70%),
    radial-gradient(560px 460px at 70% 88%, rgba(64,156,255,.16), transparent 70%),
    radial-gradient(420px 340px at 25% 78%, rgba(255,196,0,.12), transparent 70%);
  animation:drift 36s ease-in-out infinite alternate}
@keyframes drift{from{transform:translate3d(0,0,0) scale(1)}to{transform:translate3d(3%,-2%,0) scale(1.06)}}
.wrap{max-width:860px;margin:0 auto;padding:20px 16px 48px}
header{position:sticky;top:0;z-index:10;margin:-20px -16px 0;padding:20px 16px 12px;background:var(--bg-translucent)}
h1{font-size:28px;line-height:1.05;letter-spacing:-.02em;font-weight:700;margin:0}
.sub{color:var(--muted);font-size:13px;margin-top:4px}
.card{background:var(--card);border:1px solid var(--hairline);border-radius:16px;padding:16px;margin:14px 0}
/* 液态玻璃（hyalite）：Chromium 里是真折射 + 边缘亮光，其他浏览器退回毛玻璃 */
.glass{backdrop-filter:var(--hyalite, blur(20px) saturate(180%));-webkit-backdrop-filter:var(--hyalite, blur(20px) saturate(180%));box-shadow:var(--hyalite-edge, 0 8px 24px rgba(0,0,0,.08))}
.card h2{font-size:17px;line-height:1.25;letter-spacing:-.01em;font-weight:600;margin:0}
.card-head{display:flex;justify-content:space-between;align-items:center;gap:12px}
.hint{color:var(--muted);font-size:13px;line-height:1.5}
.warn{color:var(--warn);font-size:13px;line-height:1.5}
input[type=search]{width:100%;padding:10px 12px;border:0;border-radius:10px;background:var(--field);color:var(--text);font-size:15px;outline:none}
input[type=search]:focus{box-shadow:0 0 0 2px var(--accent)}
input[type=checkbox]{accent-color:var(--accent)}
.row{display:flex;gap:8px;align-items:center;padding:10px 4px;border-bottom:1px solid var(--hairline)}
.row:last-child{border-bottom:0}
.row:hover{background:rgba(128,128,128,.08)}
label.row{cursor:pointer}
.nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.meta{color:var(--muted);font-size:12px;white-space:nowrap}
button{font:inherit;cursor:pointer;border:0}
.btn{padding:12px 20px;margin:0 8px 8px 0;border-radius:12px;background:var(--accent);color:#fff;font-size:15px;font-weight:600;transition:transform 100ms ease-out,background 150ms ease-out}
.btn.sec{background:var(--sec)}
.btn:active{transform:scale(.97)}
.btn:disabled{opacity:.5}
.mini-btn{padding:6px 12px;font-size:13px;border-radius:999px;background:var(--field);color:var(--text);transition:transform 100ms ease-out}
.mini-btn:active{transform:scale(.95)}
.mini-btn.on{background:var(--accent);color:#fff}
.mini-btn.pin-on{background:#fff3cd;color:#856404}
.fold-btn{padding:6px 12px;font-size:13px;border-radius:999px;background:var(--field);color:var(--text);transition:transform 100ms ease-out}
.fold-btn:active{transform:scale(.95)}
.chip-tag{display:inline-block;background:#e8f5e9;border:1px solid #a5d6a7;border-radius:999px;padding:4px 10px;margin:2px;font-size:13px;color:#1d1d1f}
.chip-tag a{color:#b3261e;text-decoration:none;margin-left:4px}
.seg{display:inline-flex;background:var(--field);border-radius:10px;padding:2px;gap:2px}
.seg label{margin:0}
.seg span{display:block;padding:6px 14px;border-radius:8px;font-size:14px;cursor:pointer;transition:transform 100ms ease-out}
.seg input{position:absolute;opacity:0;pointer-events:none}
.seg input:checked+span{background:var(--card-solid);box-shadow:0 1px 4px rgba(0,0,0,.12);font-weight:600}
.seg span:active{transform:scale(.96)}
#preview{background:var(--field);border-radius:12px;padding:12px;max-height:420px;overflow:auto}
.phead{font-weight:600;margin-bottom:8px;font-size:14px}
.msg{max-width:85%;margin:8px 0;padding:8px 12px;border-radius:14px;clear:both}
.msg.peer{float:left;background:var(--bubble-peer);border:1px solid var(--hairline)}
.msg.me{float:right;background:var(--bubble-me);color:#1d1d1f}
.msg .meta{color:#888;font-size:12px;margin-bottom:2px}
.msg .body{white-space:pre-wrap;word-break:break-word}
#status{margin-top:12px;font-size:14px}
.fade-in{animation:fadeUp .35s var(--spring)}
@keyframes fadeUp{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{transition:none!important;animation:none!important}
  body::before{animation:none}
}
@media (prefers-reduced-transparency: reduce){
  .card,header{background:var(--card-solid);backdrop-filter:none;-webkit-backdrop-filter:none}
}
@media (prefers-contrast: more){
  .card{border:1px solid var(--text)}
}
</style></head><body><div class="wrap">
<header class="glass"><h1>微信一键导出</h1><div class="sub">只在你电脑上跑 · 不上公网</div></header>
<div class="card glass"><div>密码已验证。本页只读已解密的库，不碰密钥文件。选好人/群，先预览，确认后再导出发送。</div>
<div class="warn" style="margin-top:6px">发送 = 在本机生成 JSON + 写 send_request.json，等接收方经 Tailscale 来取；图片/视频/文件正文目前是 [图片]/[视频] 占位 + 标题，不含原文件字节。</div></div>
<div class="card glass"><div class="card-head"><h2>自动导出列表</h2></div><div class="hint">每小时自动导新增，改完立即生效，下次定时跑就按新名单</div><div id="autoList" style="margin-top:10px">加载中…</div></div>
<div class="card glass"><div class="card-head"><h2>发送历史</h2><button id="btnHistFold" class="fold-btn">展开</button></div><div class="hint">每个聊天已经发了从哪天到哪天</div><div id="histList" style="margin-top:8px;display:none">加载中…</div></div>
<div class="card glass"><div class="card-head"><h2>会话列表</h2><button id="btnListFold" class="fold-btn">收起</button></div>
<div id="listWrap">
<input type="search" id="q" placeholder="搜名字 / 备注 / 群名…" style="margin-top:12px">
<div style="margin:12px 0"><span class="seg"><label><input type="radio" name="mode" value="new" checked><span>新增</span></label><label><input type="radio" name="mode" value="all"><span>全部</span></label></span><span class="hint" style="margin-left:8px">新增 = 上次导完之后的新消息</span></div>
<div class="hint">📌 置顶：微信里的置顶这个库里没有标记，点每行右边的“📌 置顶”就能让它排在最前面。列表现在全部显示（原来只显示前 200 个，排后面的根本看不到）。</div>
<div id="list">加载中…</div>
</div></div>
<div class="card glass"><button id="btnPrev" class="btn">预览选中</button><button id="btnExp" class="btn sec">导出选中 JSON</button><button id="btnSend" class="btn">发送</button>
<div id="status"></div><div id="preview" style="margin-top:10px"></div></div>
<script>
let sessions=[];
let autoSet=new Set();
let pinSet=new Set();
async function loadPins(){ try{ const r=await fetch('/api/pinned'); const j=await r.json(); pinSet=new Set(j.pinned_peers||[]); }catch(e){} }
async function togglePin(u){ const cur=[...pinSet]; const i=cur.indexOf(u); if(i>=0) cur.splice(i,1); else cur.push(u); const r=await fetch('/api/pinned',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peers:cur})}); const j=await r.json(); pinSet=new Set(j.pinned_peers||cur); await load(); render(document.getElementById('q').value); }
async function loadAuto(){ try{ const r=await fetch('/api/auto_peers'); const j=await r.json(); autoSet=new Set(j.auto_peers||[]); const el=document.getElementById('autoList'); const d=j.details||[]; el.innerHTML=d.length?d.map(x=>`<span class="chip-tag">${x.name} ${x.is_group?'(群)':''} <a href="#" data-rm="${x.username}">×</a></span>`).join(''):'还没加，点下面每行右边的“＋ 自动”就能加'; el.querySelectorAll('[data-rm]').forEach(a=>a.onclick=async(e)=>{e.preventDefault(); await toggleAuto(a.getAttribute('data-rm'));}); }catch(e){ document.getElementById('autoList').textContent='加载失败'; } }
async function toggleAuto(u){ const cur=[...autoSet]; const i=cur.indexOf(u); if(i>=0) cur.splice(i,1); else cur.push(u); const r=await fetch('/api/auto_peers',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peers:cur})}); const j=await r.json(); autoSet=new Set(j.auto_peers||cur); await loadAuto(); render(document.getElementById('q').value); }
async function loadHist(){ try{ const r=await fetch('/api/history'); const j=await r.json(); const el=document.getElementById('histList'); const h=j.history||[]; el.innerHTML=h.length?h.map(x=>`<div class="row"><span class="nm">${x.name} ${x.is_group?'(群)':''}</span><span class="meta">${x.first_date||''} → ${x.last_date||''} · 最后发 ${x.last_export_str||''}</span></div>`).join(''):'还没发过，勾选上面的人、导出发送后这里就会显示'; }catch(e){ document.getElementById('histList').textContent='加载失败'; } }
async function load(){ const r=await fetch('/api/sessions'); const j=await r.json(); sessions=j.sessions||[]; await loadAuto(); await loadPins(); await loadHist(); render(''); }
function render(k){ const el=document.getElementById('list'); k=(k||'').toLowerCase();
 const f=sessions.filter(s=>!k||s.name.toLowerCase().includes(k)||s.username.toLowerCase().includes(k));
 el.innerHTML=f.map(s=>{ const inAuto=autoSet.has(s.username); const inPin=pinSet.has(s.username); return `<div class="row"><label style="flex:1;display:flex;gap:8px;align-items:center;cursor:pointer;min-width:0"><input type="checkbox" class="pick" value="${s.username}"><span class="nm">${inPin?'📌 ':''}${s.name} ${s.is_group?'(群)':''}</span><span class="meta">${s.last_time||''}</span></label><button class="mini-btn${inPin?' pin-on':''}" data-pin="${s.username}">${inPin?'📌 已置顶':'📌 置顶'}</button><button class="mini-btn${inAuto?'':' on'}" data-auto="${s.username}">${inAuto?'✓ 自动':'＋ 自动'}</button></div>`; }).join('')||'没找到';
 el.querySelectorAll('[data-auto]').forEach(b=>b.onclick=async()=>{ await toggleAuto(b.getAttribute('data-auto')); });
 el.querySelectorAll('[data-pin]').forEach(b=>b.onclick=async()=>{ await togglePin(b.getAttribute('data-pin')); }); }
document.getElementById('btnHistFold').onclick=()=>{ const el=document.getElementById('histList'); const btn=document.getElementById('btnHistFold'); const hidden=el.style.display==='none'; el.style.display=hidden?'block':'none'; if(hidden){ el.classList.remove('fade-in'); void el.offsetWidth; el.classList.add('fade-in'); } btn.textContent=hidden?'收起':'展开'; };
document.getElementById('btnListFold').onclick=()=>{ const el=document.getElementById('listWrap'); const btn=document.getElementById('btnListFold'); const hidden=el.style.display==='none'; el.style.display=hidden?'block':'none'; if(hidden){ el.classList.remove('fade-in'); void el.offsetWidth; el.classList.add('fade-in'); } btn.textContent=hidden?'收起':'展开'; };
document.getElementById('q').addEventListener('input',e=>render(e.target.value));
function picks(){return [...document.querySelectorAll('.pick:checked')].map(x=>x.value);}
function mode(){return document.querySelector('input[name=mode]:checked').value;}
document.getElementById('btnPrev').onclick=async()=>{ const p=picks(); if(!p.length) return alert('先勾选');
 const r=await fetch('/api/preview?peer='+encodeURIComponent(p[0])+'&mode='+mode()); const j=await r.json();
 const el=document.getElementById('preview'); el.innerHTML='';
 const head=document.createElement('div'); head.className='phead'; head.textContent=(j.peer_name||'')+' · 共 '+(j.count||0)+' 条 · 只看前 20 条'; el.appendChild(head);
 (j.preview||[]).forEach(m=>{ const d=document.createElement('div'); d.className='msg '+(m.is_me?'me':'peer');
  const meta=document.createElement('div'); meta.className='meta'; meta.textContent=(m.time_str||'')+'  '+m.sender+(m.type_name&&m.type_name!=='文本'?'  ['+m.type_name+']':''); d.appendChild(meta);
  const body=document.createElement('div'); body.className='body'; body.textContent=m.content||''; d.appendChild(body); el.appendChild(d); });
 if(!(j.preview||[]).length){ const t=document.createElement('div'); t.textContent='没有新消息（新增模式下上次导完后无新消息，试试选“全部”）'; el.appendChild(t); }
 document.getElementById('status').textContent='预览：'+(j.peer_name||'')+' 共 '+(j.count||0)+' 条（只看第一个选中的，导出是全部选中）'; };
document.getElementById('btnExp').onclick=async()=>{ const p=picks(); if(!p.length) return alert('先勾选');
 document.getElementById('status').textContent='导出中…';
 const r=await fetch('/api/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peers:p,mode:mode()})});
 const j=await r.json(); document.getElementById('status').textContent='已导出：'+JSON.stringify(j.results||j); await loadHist(); };
document.getElementById('btnSend').onclick=async()=>{ const p=picks(); if(!p.length) return alert('先勾选');
 const r=await fetch('/api/send',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({peers:p,mode:mode()})});
 const j=await r.json(); document.getElementById('status').textContent='已写 send_request.json：'+JSON.stringify(j); await loadHist(); };
load();
</script>
<script src="/hyalite.js"></script>
<script>
// 液态玻璃：只在 Chromium 里是真折射，其他浏览器走 CSS 的毛玻璃兜底。
if (window.Hyalite && Hyalite.supported()) {
  Hyalite.watch(document.body, '.glass', { bevel: 28, thickness: 48, materialize: 220 });
}
</script>
</div></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        try:
            with open(os.path.join(HERE, "server.log"), "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {fmt % args}\n")
        except Exception:
            pass
    def handle_error(self, request, client_address):
        try:
            with open(os.path.join(HERE, "server_err.log"), "a", encoding="utf-8") as f:
                f.write(f"\n--- {datetime.now()} {client_address} ---\n")
                traceback.print_exc(file=f)
        except Exception:
            pass
        try:
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"internal"}')
        except Exception:
            pass
    def _auth(self):
        # 密码：优先 Authorization: Bearer <pw>，其次 Cookie token=<pw>，其次 ?token=
        q = urllib.parse.urlparse(self.path).query
        qs = urllib.parse.parse_qs(q)
        token = ""
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:].strip()
        if not token:
            cookie = self.headers.get("Cookie", "")
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("token="):
                    token = part[6:].strip()
        if not token and "token" in qs:
            token = qs["token"][0]
        return token == PASSWORD
    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def _send_html(self, s, code=200):
        data = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/login":
            self._send_html("""<form method="post" action="/login">密码：<input type="password" name="pw"><button>登录</button></form>""")
            return
        if not self._auth():
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        if parsed.path == "/hyalite.js":
            # 液态玻璃引擎（hyalite v0.5.0，MIT，VII-Cae/hyalite--liquid-glass）：
            # 只服务同目录的 hyalite.js 这一个文件，不提供其他文件下载。
            p = os.path.join(HERE, "hyalite.js")
            if not os.path.exists(p):
                self._send_json({"error": "hyalite.js missing"}, 404)
                return
            with open(p, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == "/":
            self._send_html(INDEX_HTML)
            return
        if parsed.path == "/api/sessions":
            sessions, _ = list_sessions()
            self._send_json({"count": len(sessions), "sessions": sessions})
            return
        if parsed.path == "/api/auto_peers":
            peers = load_auto_peers()
            try:
                sessions, contact_info = list_sessions()
                name_map = {s["username"]: s["name"] for s in sessions}
                group_map = {s["username"]: s["is_group"] for s in sessions}
            except Exception:
                name_map = {}
                group_map = {}
                contact_info = {}
            details = []
            for u in peers:
                nm = name_map.get(u) or contact_info.get(u, u)
                details.append({"username": u, "name": nm, "is_group": bool(group_map.get(u, False))})
            self._send_json({"auto_peers": peers, "details": details})
            return
        if parsed.path == "/api/pinned":
            self._send_json({"pinned_peers": load_pinned_peers()})
            return
        if parsed.path == "/api/history":
            wm = load_watermark()
            try:
                sessions, contact_info = list_sessions()
                name_map = {s["username"]: s["name"] for s in sessions}
                group_map = {s["username"]: s["is_group"] for s in sessions}
            except Exception:
                name_map = {}
                group_map = {}
                contact_info = {}
            items = []
            for u, v in wm.items():
                first_ts = int(v.get("first_time") or v.get("last_time") or 0)
                last_ts = int(v.get("last_time") or 0)
                last_exp = int(v.get("last_export") or 0)
                nm = name_map.get(u) or contact_info.get(u, u)
                items.append({
                    "username": u,
                    "name": nm,
                    "is_group": bool(group_map.get(u, False)),
                    "first_time": first_ts,
                    "first_date": datetime.fromtimestamp(first_ts).strftime("%Y-%m-%d") if first_ts else "",
                    "last_time": last_ts,
                    "last_date": datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d") if last_ts else "",
                    "last_export": last_exp,
                    "last_export_str": datetime.fromtimestamp(last_exp).strftime("%Y-%m-%d %H:%M") if last_exp else "",
                    "count": int(v.get("count", 0)),
                })
            items.sort(key=lambda x: x["last_time"], reverse=True)
            self._send_json({"count": len(items), "history": items})
            return
        if parsed.path == "/api/preview":
            qs = urllib.parse.parse_qs(parsed.query)
            peer = qs.get("peer", [""])[0]
            mode = qs.get("mode", ["new"])[0]
            if not peer:
                self._send_json({"error": "peer required"}, 400)
                return
            # 预览不写文件、不动水位：先导出到内存再只取前 20 条
            base = DECRYPTED
            contact_info = em.build_contact_map(os.path.join(base, "contact", "contact.db"))
            n2i = em.build_name2id(os.path.join(base, "message", "message_fts.db"), os.path.join(base, "message", "message_1.db"))
            rows, table, n2i_by_db = em.load_messages(base, peer, n2i, contact_info)
            wm = load_watermark()
            since = int(wm.get(peer, {}).get("last_time", 0)) if mode == "new" else 0
            msgs = []
            seen = set()
            for fn, r in rows:
                (local_id, local_type, sender_id, create_time, sort_seq, server_id, mc, src, ct_mc, ct_src) = r
                if create_time <= since:
                    continue
                key = (local_id, server_id, create_time, sender_id)
                if key in seen:
                    continue
                seen.add(key)
                mc_text = em.decode_field(mc, ct_mc)
                src_text = em.decode_field(src, ct_src) if ct_src else ""
                tag, body = em.render_content(local_type, mc_text, src_text, ct_mc, ct_src)
                sender_u = n2i_by_db.get(fn, {}).get(sender_id) or peer
                who = contact_info.get(sender_u, sender_u)
                msgs.append({"time": create_time, "time_str": datetime.fromtimestamp(create_time).strftime("%Y-%m-%d %H:%M:%S"), "sender": who, "is_me": 1 if sender_u == ME_WXID else 0, "type_name": tag, "content": body})
            msgs.sort(key=lambda x: x["time"])
            self._send_json({"peer": peer, "peer_name": contact_info.get(peer, peer), "mode": mode, "since": since, "count": len(msgs), "preview": msgs[:20]})
            return
        self._send_json({"error": "not found"}, 404)
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/login":
            ln = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(ln).decode("utf-8", errors="ignore")
            qs = urllib.parse.parse_qs(body)
            pw = qs.get("pw", [""])[0]
            if pw == PASSWORD:
                self.send_response(302)
                self.send_header("Set-Cookie", f"token={PASSWORD}; Path=/; HttpOnly")
                self.send_header("Location", "/")
                self.end_headers()
            else:
                self._send_html("密码不对", 403)
            return
        if not self._auth():
            self._send_json({"error": "unauthorized"}, 401)
            return
        ln = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(ln) if ln else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            data = {}
        if parsed.path == "/api/auto_peers":
            peers = data.get("peers", None)
            if peers is None and "peer" in data:
                cur = load_auto_peers()
                if data.get("action") == "remove":
                    cur = [x for x in cur if x != data["peer"]]
                else:
                    if data["peer"] not in cur:
                        cur.append(data["peer"])
                peers = cur
            if peers is None:
                peers = load_auto_peers()
            clean = save_auto_peers(peers)
            self._send_json({"ok": True, "auto_peers": clean})
            return
        if parsed.path == "/api/pinned":
            peers = data.get("peers", None)
            if peers is None and "peer" in data:
                cur = load_pinned_peers()
                if data.get("action") == "remove":
                    cur = [x for x in cur if x != data["peer"]]
                else:
                    if data["peer"] not in cur:
                        cur.append(data["peer"])
                peers = cur
            if peers is None:
                peers = load_pinned_peers()
            clean = save_pinned_peers(peers)
            self._send_json({"ok": True, "pinned_peers": clean})
            return
        if parsed.path == "/api/export":
            peers = data.get("peers", [])
            mode = data.get("mode", "new")
            results = []
            for p in peers:
                try:
                    results.append(export_peer(p, mode))
                except Exception as e:
                    results.append({"peer": p, "error": str(e)})
            self._send_json({"results": results})
            return
        if parsed.path == "/api/send":
            peers = data.get("peers", [])
            mode = data.get("mode", "new")
            # 先确保已导出，再写 marker
            results = []
            for p in peers:
                try:
                    results.append(export_peer(p, mode))
                except Exception as e:
                    results.append({"peer": p, "error": str(e)})
            os.makedirs(OUT_DIR, exist_ok=True)
            manifest = {"time": int(time.time()), "time_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "peers": peers, "mode": mode, "results": results,
                        "files": [r.get("file") for r in results if r.get("file")]}
            mpath = os.path.join(OUT_DIR, "send_request.json")
            with open(mpath, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
            # 可选提醒：公开版不带私有实现。
            # 想在发送后提醒接收方，在这里接你自己的办法（比如发一条微信/邮件），
            # 只发文字提醒，不发文件本身。默认不发，只写 send_request.json。
            wechat_note = ""
            self._send_json({"ok": True, "manifest": mpath, "results": results, "wechat_note": wechat_note})
            return
        self._send_json({"error": "not found"}, 404)

if __name__ == "__main__":
    os.makedirs(OUT_DIR, exist_ok=True)
    print(f"[+] 微信导出浏览器版启动：http://127.0.0.1:{PORT}/  密码在 {PASSWORD_PATH}", flush=True)
    print(f"[+] 解密库：{DECRYPTED}", flush=True)
    print(f"[+] 导出目录：{OUT_DIR}", flush=True)
    # 只绑本机，避免公网直接访问；手机经 Tailscale 访问时用 YOUR_TAILSCALE_IP:8765 需另起一个只绑 Tailscale IP 的实例
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
