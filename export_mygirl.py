#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
导出微信 4.2.x 单个会话的完整聊天记录（中文）。

数据来源：已解密��明文 SQLite（wcdb-key-tool 解出）
  - message/message_N.db 的 Msg_<md5(username)[:32]> 表  -> 原始消息（含全部类型）
  - message/message_fts.db 的 name2id                  -> rowid <-> username
  - contact/contact.db 的 contact                     -> username -> 备注名/昵称

用法：
  python export_mygirl.py --decrypted <解密目录> --peer wxid_xxx --out <输出目录>
"""
import argparse
import csv
import datetime
import hashlib
import html
import json
import os
import re
import sqlite3
import sys

try:
    import zstandard
except ImportError:
    zstandard = None

# 微信 local_type -> 中文名
TYPE_NAMES = {
    1: "文本", 3: "图片", 34: "语音", 43: "视频", 47: "表情", 48: "位置",
    50: "音视频通话", 42: "名片", 10000: "系统消息", 10002: "系统消息",
    244813135921: "引用消息", 266287972401: "拍一拍", 81604378673: "合并转发",
    8589934592049: "转账", 8594229559345: "红包", 25769803825: "文件",
    219043332145: "视频号", 12884901937: "音乐", 103079215153: "收藏笔记",
    104018744848: "接龙", 73014455032: "链接", 154618822705: "小程序",
    326417514545: "接龙", 34359738417: "系统消息", 21474836529: "系统消息",
    17179869233: "系统消息", 335544385: "位置", 2000: "转账",
}


def zstd_decompress(data: bytes) -> bytes:
    """CT=4 表示 zstd 压缩。

    微信的压缩帧前面带自定义前缀（如撤回消息是 b'\\xb5/\\xfd\\x93\\xcd\\x03\\x00\\x84\\x06' + zstd帧），
    所以要跳过若干偏移逐个尝试。zstd 帧自带魔数 0x28B52FFD，
    用它定位比暴力试偏移可靠得多。
    """
    if not data:
        return b""
    if zstandard is None:
        return b""
    dctx = zstandard.ZstdDecompressor()
    # 优先按 zstd 魔数定位真实帧起点
    magic = b"\x28\xb5\x2f\xfd"
    starts = []
    idx = data.find(magic)
    while idx != -1 and len(starts) < 8:
        starts.append(idx)
        idx = data.find(magic, idx + 1)
    for s in starts:
        try:
            return dctx.decompress(data[s:], max_output_size=64 * 1024 * 1024)
        except Exception:
            try:
                return dctx.stream_reader(data[s:]).read(64 * 1024 * 1024)
            except Exception:
                continue
    # 兜底：暴力尝试常见前缀长度
    for skip in range(0, 24):
        try:
            return dctx.decompress(data[skip:], max_output_size=64 * 1024 * 1024)
        except Exception:
            continue
    return b""


def decode_field(raw, ct):
    """按 WCDB_CT_* 解出文本。CT=0 明文，CT=4 zstd。"""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if ct == 0:
        try:
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return ""
    if ct == 4:
        out = zstd_decompress(raw)
        if out:
            return out.decode("utf-8", errors="replace")
    return ""


def strip_sender_prefix(text: str) -> str:
    """去掉 '<wxid_xxx>:\n' 这类发送者前缀。"""
    return re.sub(r"^wxid_[a-z0-9_]+:\s*\n?", "", text)


def extract_xml_title(xml_text: str) -> str:
    m = re.search(r"<title><!\[CDATA\[(.*?)\]\]></title>", xml_text, re.DOTALL)
    if m:
        return m.group(1)
    m = re.search(r"<title>(.*?)</title>", xml_text, re.DOTALL)
    if m:
        return m.group(1)
    return ""


def build_contact_map(contact_db):
    """username -> 显示名（优先备注，其次昵称）"""
    info = {}
    if not os.path.exists(contact_db):
        return info
    c = sqlite3.connect(contact_db)
    try:
        for u, remark, nick in c.execute(
                "SELECT username, remark, nick_name FROM contact"):
            name = (remark or "").strip() or (nick or "").strip() or u
            info[u] = name
    finally:
        c.close()
    return info


def load_name2id_of(db_path):
    """读取单个库的 Name2Id -> {rowid: username}。

    ⚠️ 关键：每个 message_N.db 的 Name2Id rowid 编号互相独立！
    同一个 wxid 在 message_1.db 可能是 rowid=101，在 message_2.db 是 rowid=11。
    跨库共用一张映射表会把所有发送者认错（实测对方一半消息被标成别人）。
    """
    if not os.path.exists(db_path):
        return {}
    c = sqlite3.connect(db_path)
    try:
        cols = [d[1] for d in c.execute("PRAGMA table_info(Name2Id)")]
        col = "user_name" if "user_name" in cols else "username"
        return {rid: u for rid, u in c.execute(f"SELECT rowid, {col} FROM Name2Id")}
    except Exception:
        return {}
    finally:
        c.close()


def build_name2id(fts_db, msg_db):
    """全局兜底映射（仅在单库映射缺失时使用）。"""
    n2i = load_name2id_of(msg_db)
    if n2i:
        return n2i
    if os.path.exists(fts_db):
        c = sqlite3.connect(fts_db)
        try:
            return {rid: u for rid, u in c.execute("SELECT rowid, username FROM name2id")}
        except Exception:
            return {}
        finally:
            c.close()
    return {}


def extract_appmsg(source_text: str, local_type: int) -> str:
    """appmsg 类消息：从 source XML 提取标题 / 接龙内容等。"""
    if not source_text:
        return ""
    if "<solitaire_info>" in source_text:
        import html as _h
        m = re.search(
            r"<solitaire_info><!\[CDATA\[(.*?)\]\]></solitaire_info>",
            source_text, re.DOTALL)
        if m:
            raw = _h.unescape(m.group(1))
            users = re.findall(r"<u>(.*?)</u>", raw)
            if users:
                return "接龙：" + "、".join(users[:50])
    t = extract_xml_title(source_text)
    return t.strip()


def load_messages(base, peer_username, n2i, contact_info):
    """从所有 message_*.db 的 Msg_<hash> 表收集消息。

    每条消息带上它所属库的 Name2Id 映射，用于正确还原发送者。
    返回 (rows, table, n2i_by_db)
    """
    h = hashlib.md5(peer_username.encode()).hexdigest()[:32]
    table = f"Msg_{h}"
    msg_dir = os.path.join(base, "message")
    rows = []
    n2i_by_db = {}
    for fn in sorted(os.listdir(msg_dir)):
        if not fn.endswith(".db"):
            continue
        if fn.startswith("message_fts"):
            continue
        p = os.path.join(msg_dir, fn)
        try:
            c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        except Exception:
            continue
        try:
            exists = c.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()[0]
            if not exists:
                continue
            # 每个库用自己的 Name2Id
            local_n2i = load_name2id_of(p)
            n2i_by_db[fn] = local_n2i
            cur = c.execute(
                f"SELECT local_id, local_type, real_sender_id, create_time, "
                f"sort_seq, server_id, message_content, source, "
                f"WCDB_CT_message_content, WCDB_CT_source "
                f"FROM {table}")
            for r in cur:
                rows.append((fn, r))
        finally:
            c.close()
    return rows, table, n2i_by_db


def render_content(local_type, mc_text, src_text, ct_mc, ct_src):
    """生成消息正文 + 类型标签。"""
    tag = TYPE_NAMES.get(local_type, f"类型{local_type}")
    body = ""

    if local_type == 1:
        body = strip_sender_prefix(mc_text).strip()
    else:
        # 非文本类型：优先用 source XML 的标题
        src_dec = decode_field(src_text, ct_src) if ct_src else ""
        if not src_dec and mc_text:
            src_dec = mc_text
        # 撤回消息等系统消息：正文在 message_content 的 XML 里
        if "<sysmsg" in mc_text:
            m = re.search(r"<content>(.*?)</content>", mc_text, re.DOTALL)
            if m:
                body = m.group(1).strip()
            else:
                m = re.search(r"<content>(.*?)(?:</content>|</sysmsg>)",
                              mc_text, re.DOTALL)
                if m:
                    body = m.group(1).strip()
            if body:
                tag = "系统消息"
        if not body:
            t = extract_appmsg(src_dec, local_type)
            if t:
                body = t
            elif local_type == 3:
                body = "[图片]"
            elif local_type == 34:
                body = "[语音]"
            elif local_type == 43:
                body = "[视频]"
            elif local_type == 47:
                body = "[表情]"
            elif local_type == 48:
                body = "[位置]"
            elif local_type == 50:
                body = "[音视频通话]"
            elif local_type == 42:
                body = "[名片]"
            elif local_type in (10000, 10002):
                body = strip_sender_prefix(mc_text).strip() or "[系统消息]"
            elif local_type == 244813135921:
                body = "[引用消息] " + (strip_sender_prefix(mc_text).strip() or "")
            else:
                body = strip_sender_prefix(mc_text).strip() or f"[{tag}]"
    return tag, body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--decrypted", required=True)
    ap.add_argument("--peer", required=True, help="对方 username (wxid_xxx)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--me", default="", help="你自己的 wxid")
    args = ap.parse_args()

    base = args.decrypted
    contact_info = build_contact_map(os.path.join(base, "contact", "contact.db"))
    n2i = build_name2id(
        os.path.join(base, "message", "message_fts.db"),
        os.path.join(base, "message", "message_1.db"))

    rows, table, n2i_by_db = load_messages(base, args.peer, n2i, contact_info)
    print(f"[+] 会话表 {table}: 收集 {len(rows)} 条原始消息", flush=True)

    my_name = contact_info.get(args.me, args.me)
    peer_name = contact_info.get(args.peer, args.peer)

    msgs = []
    seen = set()
    for fn, r in rows:
        (local_id, local_type, sender_id, create_time, sort_seq, server_id,
         mc, src, ct_mc, ct_src) = r
        # 去重：跨分片可能重复
        key = (local_id, server_id, create_time, sender_id)
        if key in seen:
            continue
        seen.add(key)

        mc_text = decode_field(mc, ct_mc)
        src_text = decode_field(src, ct_src) if ct_src else ""
        tag, body = render_content(local_type, mc_text, src_text, ct_mc, ct_src)

        # 优先用该库自己的 Name2Id。
        # ⚠️ 绝对不要用别的库的 rowid 兜底：各库 rowid 编号独立，
        # 跨库兜底会把消息安到完全无关的人身上
        # （实测 message_1.db 的 rowid=15 是"肖楚权"，message_2.db 的 rowid=15 是空的）。
        local_n2i = n2i_by_db.get(fn, {})
        sender_u = local_n2i.get(sender_id) or ""
        if not sender_u:
            # 撤回消息等系统消息的 real_sender_id 在 Name2Id 里对应空 username，
            # 实际归属是发起撤回的一方，这里归给会话对方。
            sender_u = args.peer
        who = contact_info.get(sender_u, sender_u)
        is_me = (sender_u == args.me)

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

    msgs.sort(key=lambda x: (x["time"], x["sort"], x["local_id"]))

    os.makedirs(args.out, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]', "_", peer_name)

    # ---------- CSV ----------
    csv_path = os.path.join(args.out, f"聊天记录_{safe}.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["时间", "发送者", "是否我", "类型", "内容"])
        for m in msgs:
            ts = datetime.datetime.fromtimestamp(m["time"]).strftime("%Y-%m-%d %H:%M:%S")
            w.writerow([ts, m["sender"], "我" if m["is_me"] else m["sender"],
                        m["type_name"], m["content"]])

    # ---------- TXT ----------
    txt_path = os.path.join(args.out, f"聊天记录_{safe}.txt")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(f"对话：{my_name}  <->  {peer_name}\n")
        f.write(f"消息数：{len(msgs)} 条\n")
        f.write(f"时间范围：{datetime.datetime.fromtimestamp(msgs[0]['time']).strftime('%Y-%m-%d %H:%M')} ~ "
                f"{datetime.datetime.fromtimestamp(msgs[-1]['time']).strftime('%Y-%m-%d %H:%M')}\n")
        f.write("=" * 60 + "\n\n")
        last_day = None
        for m in msgs:
            dt = datetime.datetime.fromtimestamp(m["time"])
            day = dt.strftime("%Y-%m-%d")
            if day != last_day:
                f.write(f"\n—— {day} ——\n")
                last_day = day
            tag = "" if m["type_name"] == "文本" else f"[{m['type_name']}] "
            f.write(f"{dt.strftime('%H:%M:%S')}  {m['sender']}: {tag}{m['content']}\n")

    # ---------- HTML ----------
    html_path = os.path.join(args.out, f"聊天记录_{safe}.html")
    esc = html.escape
    parts = ["""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>聊天记录</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#ededed;font:16px/1.6 -apple-system,"Microsoft YaHei",sans-serif;color:#191919}
.wrap{max-width:900px;margin:0 auto;background:#ededed;min-height:100vh}
header{background:#2e2e2e;color:#fff;padding:18px 20px;position:sticky;top:0;z-index:10}
header h1{margin:0 0 6px;font-size:18px;font-weight:600}
header .meta{font-size:13px;opacity:.85}
.day{text-align:center;margin:18px 0 10px}
.day span{background:#c8c8c8;color:#fff;font-size:12px;padding:3px 10px;border-radius:4px}
.msg{display:flex;margin:10px 16px;gap:10px;align-items:flex-start}
.msg.me{flex-direction:row-reverse}
.av{width:38px;height:38px;border-radius:4px;flex:0 0 38px;
   display:flex;align-items:center;justify-content:center;color:#fff;font-size:15px;font-weight:600}
.bub{max-width:70%;background:#fff;padding:8px 11px;border-radius:6px;
   word-break:break-word;white-space:pre-wrap;position:relative}
.msg.me .bub{background:#95ec69}
.msg .who{font-size:11px;color:#999;margin-bottom:3px}
.ts{font-size:11px;color:#aaa;margin-top:4px;text-align:right}
.sys{text-align:center;margin:10px 0;font-size:12px;color:#999}
.tag{display:inline-block;background:#e8e8e8;color:#666;font-size:11px;
     padding:1px 6px;border-radius:3px;margin-right:5px;vertical-align:middle}
input[type=search]{width:100%;padding:8px 10px;border:0;border-radius:5px;
     margin-top:10px;font-size:14px}
.hide{display:none!important}
</style></head><body><div class="wrap">
"""]
    parts.append(f"<header><h1>{esc(my_name)} ↔ {esc(peer_name)}</h1>"
                 f"<div class='meta'>共 {len(msgs)} 条 · "
                 f"{datetime.datetime.fromtimestamp(msgs[0]['time']).strftime('%Y-%m-%d')} ~ "
                 f"{datetime.datetime.fromtimestamp(msgs[-1]['time']).strftime('%Y-%m-%d')}</div>"
                 f"<input type='search' id='q' placeholder='搜索聊天内容…'></header>")

    last_day = None
    for m in msgs:
        dt = datetime.datetime.fromtimestamp(m["time"])
        day = dt.strftime("%Y-%m-%d")
        if day != last_day:
            parts.append(f"<div class='day'><span>{day}</span></div>")
            last_day = day
        txt = esc(m["content"])
        if m["type_name"] != "文本":
            txt = f"<span class='tag'>{esc(m['type_name'])}</span>{txt}"
        if m["is_me"]:
            av = esc(my_name[:1])
            parts.append(
                f"<div class='msg me' data-c='{esc(m['content'])}'>"
                f"<div class='av' style='background:#4c8bf5'>{av}</div>"
                f"<div><div class='bub'>{txt}</div>"
                f"<div class='ts'>{dt.strftime('%H:%M:%S')}</div></div></div>")
        else:
            av = esc(peer_name[:1])
            parts.append(
                f"<div class='msg' data-c='{esc(m['content'])}'>"
                f"<div class='av' style='background:#e06c6c'>{av}</div>"
                f"<div><div class='who'>{esc(m['sender'])}</div>"
                f"<div class='bub'>{txt}</div>"
                f"<div class='ts'>{dt.strftime('%H:%M:%S')}</div></div></div>")

    parts.append("""</div><script>
const q=document.getElementById('q');
q.addEventListener('input',function(){
  const k=q.value.trim().toLowerCase();
  document.querySelectorAll('.msg').forEach(function(el){
    el.classList.toggle('hide', k && !el.dataset.c.toLowerCase().includes(k));
  });
});
</script></body></html>""")

    with open(html_path, "w", encoding="utf-8") as f:
        f.write("".join(parts))

    # ---------- JSON ----------
    json_path = os.path.join(args.out, f"聊天记录_{safe}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"peer": peer_name, "me": my_name, "count": len(msgs),
                   "messages": msgs}, f, ensure_ascii=False, indent=2)

    print(f"[+] 已导出 {len(msgs)} 条")
    print(f"    HTML: {html_path}")
    print(f"    TXT : {txt_path}")
    print(f"    CSV : {csv_path}")
    print(f"    JSON: {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
