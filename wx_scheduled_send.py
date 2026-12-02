# -*- coding: utf-8 -*-
# wx_scheduled_send.py — 定时发送脚本（电脑端独立运行）v4
# 注意：需要同目录的 pc_helper 模块（提供 _dpi、_wx_capture、_wx_click、_wx_paste、OUT_DIR），
# 本库不含 pc_helper；参数文件 wx_send_chat.txt / wx_send_text.txt / wx_send_mode.txt 放在同目录。
# 用法：由计划任务在指定时间运行，读 wx_send_chat.txt / wx_send_text.txt / wx_send_mode.txt
#   wx_send_mode.txt: "single_only"（默认，标题必须单人，无 "(" 或 "|"）
#                     "allow_group"（测试用，允许群标题）
#   wx_send_dryrun.txt 存在时只做“找到人、打开聊天、验标题”，不粘贴、不发送（测试用）
# 流程：DPI 先行 -> 参数校验（防乱码）-> 前台+最大化
#      -> 聊天已打开？（标题在，直接跳过找人）
#      -> 否则滚到列表真顶（滚动后列表不变才算到顶）-> 找目标行（只认名字行，不认消息预览）
#      -> 点行打开（标题不对就再点一次）-> 还打不开走搜索框：输名字+回车打开首个结果
#      -> 验标题 -> 贴文本 -> 验输入框 -> 回车发送 -> 验历史+输入框已空
# 坐标口径（2026-12-02 实测，2582x1550 最大化窗口）：列表人名中心 rx~242，标题中心 rx~487，
# 列表宽约 420，标题在右窗格左缘。所以行用 rx<450、标题用 rx>400（绝对值，v1 已验证）；
# 行 ry>120（排除搜索框），标题 ry<160。不要改成按窗口宽度的相对值——会把标题当成列表行。
# 名字行判定：含名字、不含 '：' 或 ':'（消息预览里“人名：消息”会被排除）、长度不超过名字+6。
# 搜索框输字后列表不 visibly 过滤（2026-12-02 实测），但回车会打开首个匹配，所以搜索备用路用回车、不用点结果行。
# 结果写 out\wx_scheduled_send.json，截图 sched_*.png
import sys, os, json, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))
import pc_helper as H
H._dpi()
from rapidocr_onnxruntime import RapidOCR
import win32gui, win32con, win32api

BASE = os.path.dirname(os.path.abspath(__file__))
DRYRUN = os.path.exists(os.path.join(BASE, 'wx_send_dryrun.txt'))
ROW_RX = 450    # 列表行：人名中心在左窗格（rx<450）；标题中心 rx~487，不会误判
TITLE_RX = 400  # 右窗格标题：中心 rx~487（rx>400）；列表人名 rx~242，不会误判

# 乱码（二次编码的 mojibake）典型残留：框线符、拉丁-1 杂质、替换字符。
# 正常中文消息基本不会出现这些字符；出现就说明参数文件写错了编码，宁可不发。
_MOJIBAKE_CHARS = set('\ufffd'
    '€‚ƒ„…†‡ˆ‰Š‹ŒŽ˜™š›œžŸ'
    ''.join(chr(c) for c in range(0x2500, 0x2580)))

def read_param(path, default, what):
    """读参数文件：严格 UTF-8 解码 + 乱码检查。
    返回 (text, error)：error 非空表示文件有问题，调用方直接报错退出，绝不发送。"""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except Exception:
        return default, None
    try:
        t = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None, '%s is not valid UTF-8 (bad encoding)' % what
    t = t.strip()
    if not t:
        return default, None
    bad = [c for c in t if c in _MOJIBAKE_CHARS]
    if bad:
        return None, '%s looks garbled (mojibake), refusing to send' % what
    return t, None

CHAT, _err_chat = read_param(os.path.join(BASE, 'wx_send_chat.txt'), '好友名字', 'chat file')
TEXT, _err_text = read_param(os.path.join(BASE, 'wx_send_text.txt'), '你好', 'text file')
MODE, _err_mode = read_param(os.path.join(BASE, 'wx_send_mode.txt'), 'single_only', 'mode file')
if MODE not in ('single_only', 'allow_group'):
    MODE = 'single_only'
PROBE = TEXT[:4] if TEXT and len(TEXT) < 8 else (TEXT[:8] if TEXT else '')
# 列表里长名字会被 OCR 截断（如 "Confused.."），只用前 8 个字符做匹配
KEY = CHAT.lower().replace(' ', '')[:8] if CHAT else ''
res = {'ok': False, 'chat': CHAT, 'text': TEXT, 'mode': MODE, 'version': 'sched4', 'dryrun': DRYRUN}
t0 = time.time()
eng = RapidOCR()

def fg(hwnd):
    try:
        win32api.keybd_event(0x12, 0, 0, 0)
        win32api.keybd_event(0x12, 0, win32con.KEYEVENTF_KEYUP, 0)
    except Exception:
        pass
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.5)

def key(vk):
    win32api.keybd_event(vk, 0, 0, 0)
    time.sleep(0.08)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.15)

def ctrl_key(vk):
    win32api.keybd_event(0x11, 0, 0, 0)
    time.sleep(0.08)
    key(vk)
    win32api.keybd_event(0x11, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.15)

def wheel(x, y, delta):
    win32api.SetCursorPos((x, y))
    time.sleep(0.2)
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
    time.sleep(0.8)

def name_hit(text):
    t = text.lower().replace(' ', '')
    return KEY in t or CHAT.lower() in text.lower()

def is_name_line(text):
    # 只认聊天名字行：含名字、不含 '：' 或 ':'（那是消息预览“人名：消息”）、长度接近名字本身。
    # 否则常在群里说话的人，会被群预览行骗过。
    if not name_hit(text):
        return False
    if '：' in text or ':' in text:
        return False
    return len(text) <= len(CHAT) + 6

def titles_in(lines):
    return [x for x in lines if name_hit(x['text']) and x['ry'] < 160 and x['rx'] > TITLE_RX]

def finish():
    res['elapsed_s'] = round(time.time() - t0, 1)
    res['ran_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    try:
        with open(os.path.join(H.OUT_DIR, 'wx_scheduled_send.json'), 'w', encoding='utf-8') as f:
            json.dump(res, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass
    # RapidOCR/ONNX 有时在解释器退出时挂住，直接 _exit 保证任务结束、json 已落盘
    os._exit(0)

# 参数文件有问题：直接报错，不碰微信
if _err_chat or _err_text or _err_mode:
    res['error'] = _err_chat or _err_text or _err_mode
    finish()

target = None
def cb(hwnd, _):
    global target
    try:
        if win32gui.GetClassName(hwnd) == 'Qt51514QWindowIcon' and win32gui.GetWindowText(hwnd) == '微信':
            target = hwnd
    except Exception:
        pass
win32gui.EnumWindows(cb, None)
if not target:
    res['error'] = 'main window not found (wechat not running / not logged in)'
    finish()
hwnd = target
if win32gui.IsIconic(hwnd):
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    time.sleep(1.0)
fg(hwnd)
win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
time.sleep(1.5)
fg(hwnd)
l, tp, r, b = win32gui.GetWindowRect(hwnd)
W, Hh = r - l, b - tp
res['win'] = [W, Hh]
# 清搜索框，避免旧文字干扰
H._wx_click(hwnd, 230, 95)
time.sleep(0.5)
ctrl_key(0x41)
key(0x2E)
time.sleep(1.0)
lx, ly = l + 260, tp + 700

def list_sig(lines):
    # 列表可见行的签名（只取左窗格、搜索框以下的前 6 行）
    rows = [x['text'] for x in lines if x['rx'] < ROW_RX and x['ry'] > 120]
    return tuple(rows[:6])

def open_by_search():
    # 搜索备用路：输名字+回车打开首个结果（列表不 visibly 过滤，但回车会开首个匹配，2026-12-02 实测）。
    res['search_fallback'] = True
    H._wx_click(hwnd, 230, 95)
    time.sleep(0.5)
    ctrl_key(0x41)
    key(0x2E)
    time.sleep(0.5)
    H._wx_paste(CHAT)
    time.sleep(1.5)
    key(0x0D)
    time.sleep(2.0)
    lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_search.png'))
    res['search_sample'] = [x['text'] for x in lines[:25]]
    return lines

# 先看聊天是不是已经打开：标题在，就不用再去列表里找人
lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_start.png'))
already_open = bool(titles_in(lines))
res['already_open'] = already_open

if not already_open:
    # 滚到列表真顶：一直往上滚，直到连续两次看到的列表不变（真正到顶），
    # 或目标名字行已出现。v1 的毛病：见“25计科中外”就停，但那不是真顶。
    # 注意：只认名字行（is_name_line），消息预览不算；只认左窗格（rx<450），标题不算。
    stable = 0
    prev_sig = None
    scroll_stop = 'rounds_exhausted'
    for rnd in range(8):
        for _ in range(10):
            wheel(lx, ly, 1200)
        lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_top%d.png' % rnd))
        if any(is_name_line(x['text']) and x['rx'] < ROW_RX for x in lines):
            scroll_stop = 'target_visible'
            break
        sig = list_sig(lines)
        if sig and sig == prev_sig:
            stable += 1
            if stable >= 1:
                scroll_stop = 'top_stable'
                break
        else:
            stable = 0
        prev_sig = sig
    res['scroll_stop'] = scroll_stop
    # 找目标行：先当前页，再向下翻页（最多 8 页），只认名字行
    row = None
    for pg in range(8):
        if lines is None:
            lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_page%d.png' % pg))
        for x in lines:
            if is_name_line(x['text']) and x['rx'] < ROW_RX and x['ry'] > 120:
                row = x
                break
        if row:
            res['row_page'] = pg
            break
        for _ in range(3):
            wheel(lx, ly, -1200)
        lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_page%d.png' % (pg + 1)))

    opened = False
    if row:
        res['row'] = [row['text'], row['rx'], row['ry']]
        H._wx_click(hwnd, row['rx'], row['ry'])
        time.sleep(2.0)
        lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_open.png'))
        if titles_in(lines):
            opened = True
        else:
            # 点一次没打开，再点一次（名字行点开是验证过的，2026-12-02 探针实测）
            res['row_retry'] = True
            H._wx_click(hwnd, row['rx'], row['ry'])
            time.sleep(2.0)
            lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_open2.png'))
            opened = bool(titles_in(lines))
    if not opened:
        lines = open_by_search()
        opened = bool(titles_in(lines))
    if not opened:
        res['error'] = 'target not found/opened in list or search: ' + CHAT
        res['ocr_sample'] = [x['text'] for x in (lines or [])[:25]]
        finish()

res['open_sample'] = [x['text'] for x in lines[:25]]
titles = titles_in(lines)
res['titles'] = [(x['text'], x['rx'], x['ry']) for x in titles]
is_group = any('(' in x['text'] or '|' in x['text'] for x in titles)
res['is_group_title'] = is_group
if not titles:
    res['error'] = 'chat did not open (title not found)'
    finish()
if MODE == 'single_only' and is_group:
    res['error'] = 'opened chat is a group, not single (aborted before send)'
    finish()
if DRYRUN:
    res['ok'] = True
    res['dryrun_ok'] = True
    finish()

H._wx_click(hwnd, int(W * 0.6), int(Hh * 0.88))
time.sleep(0.5)
H._wx_paste(TEXT)
time.sleep(0.9)
lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_typed.png'))
typed = [x for x in lines if PROBE in x['text']]
res['typed_hits'] = [(x['text'], x['rx'], x['ry']) for x in typed]
typed_in_composer = any(x['ry'] > int(Hh * 0.65) for x in typed)
res['typed_in_composer'] = typed_in_composer
if not typed_in_composer:
    H._wx_click(hwnd, int(W * 0.6), int(Hh * 0.88))
    time.sleep(0.5)
    H._wx_paste(TEXT)
    time.sleep(0.9)
    lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_typed2.png'))
    typed = [x for x in lines if PROBE in x['text']]
    res['typed_hits2'] = [(x['text'], x['rx'], x['ry']) for x in typed]
    typed_in_composer = any(x['ry'] > int(Hh * 0.65) for x in typed)
    res['typed_in_composer'] = typed_in_composer
    if not typed_in_composer:
        res['error'] = 'typed text not visible in composer, aborted before send'
        finish()
key(0x0D)
time.sleep(2.0)
# 先写一份“已按回车、待核验”的中间结果：即使随后 OCR 崩了，
# 磁盘上也有发送已执行的记录（2026-12-01 实测：after 截图已存、
# 消息已在历史里，但 after 的 OCR 抛错导致最终 json 没写出来）
res['sent_unverified'] = True
res['sent_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
try:
    with open(os.path.join(H.OUT_DIR, 'wx_scheduled_send.json'), 'w', encoding='utf-8') as _f:
        json.dump(res, _f, ensure_ascii=False)
except Exception:
    pass
try:
    lines = H._wx_capture(hwnd, eng, os.path.join(H.OUT_DIR, 'sched_after.png'))
    res['after_sample'] = [x['text'] for x in lines[:25]]
    in_hist = any(PROBE in x['text'] and x['rx'] > TITLE_RX and x['ry'] < int(Hh * 0.88) for x in lines)
    composer_empty = not any(PROBE in x['text'] and x['ry'] > int(Hh * 0.88) for x in lines)
    res['in_history'] = in_hist
    res['composer_empty'] = composer_empty
    res['ok'] = bool(in_hist and composer_empty)
    if not res['ok']:
        res['error'] = 'not verified in history after send'
except Exception as e:
    res['error'] = 'verify after send failed: %s (message was sent, see sched_after.png)' % e
finish()
