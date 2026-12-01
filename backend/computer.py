"""电脑接管能力：窗口/截图/键鼠/剪贴板/命令/文件。

全部基于 ctypes + PowerShell，无需第三方库。
注意：本模块按用户要求处于“完全自主执行”模式，不弹确认框，所有动作写入日志。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import time
import uuid

import store

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
CREATE_NO_WINDOW = 0x08000000
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

# 声明 DPI 感知，否则在 4K/缩放下坐标会被系统虚拟化（1280x800 假分辨率）
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.argtypes = [ctypes.c_void_p]
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
user32.SetClipboardData.restype = ctypes.c_void_p
user32.GetClipboardData.argtypes = [ctypes.c_uint]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]

VK = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    "capslock": 0x14, "printscreen": 0x2C,
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint


def screen_info():
    gsm = user32.GetSystemMetrics
    return {
        "virtual_left": gsm(76), "virtual_top": gsm(77),
        "virtual_width": gsm(78), "virtual_height": gsm(79),
        "primary_width": gsm(0), "primary_height": gsm(1),
        "monitors": gsm(80),
    }


def _process_name(pid):
    if not pid:
        return ""
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(h)
    return ""


def _class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                 "Windows.UI.Core.CoreWindow", "TaskListThumbnailWnd",
                 "ForegroundStaging", "ApplicationFrameWindow"}


def list_windows():
    items = []
    proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def callback(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            if length > 0:
                user32.GetWindowTextW(hwnd, buf, length + 1)
            rect = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w, h = rect.right - rect.left, rect.bottom - rect.top
            title = buf.value
            if not title:
                # 无标题窗口（如 WPS 新建面板）只在足够大、位于屏幕内且不是桌面/任务栏时纳入
                if w < 260 or h < 200 or rect.left < -10000 or rect.top < -10000:
                    return True
                if _class_name(hwnd) in SHELL_CLASSES:
                    return True
                title = "(无标题)"
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            items.append({
                "hwnd": int(hwnd),
                "title": title,
                "process": _process_name(pid.value),
                "pid": pid.value,
                "rect": [rect.left, rect.top, rect.right, rect.bottom],
                "foreground": int(hwnd) == int(user32.GetForegroundWindow() or 0),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(proc_type(callback), 0)
    items.sort(key=lambda w: not w["foreground"])  # 稳定排序：前台优先，其余保持 Z 序
    return items


def active_window():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {}
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {"hwnd": int(hwnd), "title": buf.value, "process": _process_name(pid.value)}


def activate_window(name):
    """按标题/进程名把窗口切到前台，并返回是否真的成为前台窗口（证据）。"""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("name 不能为空，请填窗口标题或进程名的一部分")
    wins = list_windows()
    cands = [w for w in wins
             if key in (w.get("title") or "").lower() or key in (w.get("process") or "").lower()]
    if not cands:
        names = "、".join((w.get("title") or w.get("process") or "?") for w in wins[:8])
        raise RuntimeError(f"没有标题或进程包含「{name}」的窗口。当前可见窗口：{names}。"
                           f"可先用 open_target 打开目标应用")
    win = next((w for w in cands if w["foreground"]), cands[0])  # 前台优先，否则 Z 序最上
    ok = _focus_hwnd(win["hwnd"])
    return {"activated": win["title"], "process": win["process"], "foreground": ok,
            "hwnd": win["hwnd"], "rect": win["rect"]}


# ---------------- UI Automation：按控件操作，避免瞎猜坐标 ----------------
UIA_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uia.ps1")
_LAST_SNAPSHOT = {"ts": 0.0, "items": []}


def _run_uia(params, timeout=60):
    if not os.path.exists(UIA_SCRIPT):
        raise RuntimeError("缺少界面自动化脚本 backend/uia.ps1")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-File", UIA_SCRIPT]
    for k, v in params.items():
        cmd += ["-" + k, str(v)]
    r = subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout)
    out = _decode(r.stdout or b"").strip()
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                continue
    err = _decode(r.stderr or b"").strip()
    raise RuntimeError(f"界面控件查询失败：{err[:400] or out[:400] or '无输出'}")


def _focus_hwnd(hwnd):
    """把指定窗口切到前台，返回是否成功。"""
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)
    time.sleep(0.1)
    if int(user32.GetForegroundWindow() or 0) != hwnd:
        try:
            fg = user32.GetForegroundWindow()
            tid_fg = user32.GetWindowThreadProcessId(fg, None) if fg else 0
            tid_me = kernel32.GetCurrentThreadId()
            if tid_fg:
                user32.AttachThreadInput(tid_fg, tid_me, True)
            # 模拟 ALT 按键可解除系统的前台锁定
            user32.keybd_event(0x12, 0, 0, 0)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 0x0002, 0)
            if tid_fg:
                user32.AttachThreadInput(tid_fg, tid_me, False)
        except Exception:
            pass
    time.sleep(0.25)
    return int(user32.GetForegroundWindow() or 0) == hwnd


def _hwnd_alive(hwnd):
    try:
        return bool(hwnd) and bool(user32.IsWindow(hwnd))
    except Exception:
        return False


def _require_foreground(hwnd, title, action="操作"):
    """操作前确认目标窗口已在前台，避免把点击/输入打到用户正在用的其它窗口。"""
    for _ in range(2):
        if _focus_hwnd(hwnd):
            return True
        time.sleep(0.2)
    fg = active_window() or {}
    raise RuntimeError(
        f"无法把「{title or hwnd}」切到前台（当前前台：{fg.get('title') or fg.get('process') or '未知'}），"
        f"已取消{action}以避免误操作。请重新 activate_window，确认 foreground=true 后再试")


def _resolve_window(window):
    """窗口名解析：先按标题/进程激活；失败再尝试匹配上一份快照的 UIA 窗口名。"""
    try:
        info = activate_window(window)
        return int(info["hwnd"]), info["activated"]
    except Exception:
        snap = _LAST_SNAPSHOT
        key = str(window or "").strip().lower()
        names = ((snap.get("uia_name") or "") + "|" + (snap.get("window") or "")).lower()
        if snap.get("hwnd") and key and key in names and _hwnd_alive(int(snap["hwnd"])):
            hwnd = int(snap["hwnd"])
            _focus_hwnd(hwnd)
            return hwnd, snap.get("window") or snap.get("uia_name") or ""
        raise


def _target_hwnd(window=None):
    """确定要操作的窗口：指定名称则激活它，否则取当前前台窗口。"""
    if window:
        return _resolve_window(window)
    aw = active_window() or {}
    return int(aw.get("hwnd") or 0), (aw.get("title") or aw.get("process") or "")


def ui_snapshot(max_elements=60, window=None):
    """只读取目标窗口（默认前台窗口）内的控件，返回带编号的清单。"""
    hwnd, title = _target_hwnd(window)
    params = {"Action": "snapshot", "Max": max(10, int(max_elements))}
    if hwnd:
        params["Hwnd"] = hwnd
    try:
        data = _run_uia(params)
    except RuntimeError as e:
        if "FromHandle" in str(e):
            raise RuntimeError(f"窗口「{title or hwnd}」已经关闭或句柄失效，请重新 activate_window / open_target")
        raise
    items = data.get("items") or []
    if isinstance(items, dict):
        items = [items]
    uia_name = data.get("window") or ""
    _LAST_SNAPSHOT.update(ts=time.time(), items=items, hwnd=hwnd, window=title, uia_name=uia_name)
    lines = []
    for it in items:
        r = it.get("r") or [0, 0, 0, 0]
        flag = "" if it.get("e", True) else " [禁用]"
        lines.append(f"[{it.get('i')}] {it.get('t')}「{it.get('n') or ''}」"
                     f" 位置({r[0]},{r[1]}) 尺寸{r[2]}x{r[3]}{flag}")
    proc = ""
    try:
        proc = _process_name(user32.GetWindowThreadProcessId(hwnd, None)) if hwnd else ""
    except Exception:
        pass
    return {"window": title or uia_name,
            "uia_name": uia_name,
            "hwnd": hwnd,
            "count": len(items),
            "elements": "\n".join(lines) or "(该窗口内没有可交互控件，可尝试 screenshot 或快捷键)",
            "hint": (f"后续 ui_click/ui_set_value 可用 index，或传 window=\"{proc}\" 锁定该窗口"
                     if proc else "可先用 activate_window 切到目标窗口")}


def _resolve_element(index=None, name=None, control_type="", window=None):
    """把快照编号/控件名解析成“窗口 + 查询条件 + 控件矩形”，编号只在所属窗口内生效。"""
    hwnd, title, query, aid, ctl = 0, "", str(name or "").strip(), "", control_type
    rect = None
    snap = _LAST_SNAPSHOT
    if index is not None and str(index) != "":
        found = None
        for it in snap.get("items") or []:
            if int(it.get("i", -1)) == int(index):
                found = it
                break
        if not found:
            raise ValueError(f"当前快照里没有编号 {index}，请先重新调用 ui_snapshot")
        query = found.get("n") or ""
        aid = found.get("a") or ""
        ctl = found.get("t") or control_type
        rect = found.get("r")
        hwnd = int(snap.get("hwnd") or 0)
        title = snap.get("window") or ""
    if window:
        hwnd, title = _resolve_window(window)
    if not hwnd:
        hwnd, title = _target_hwnd(None)
    if not hwnd:
        raise RuntimeError("没有可操作的前台窗口，请先用 open_target 或 activate_window")
    if not query and not aid and not rect:
        raise ValueError("需要提供 index（来自 ui_snapshot）或 name（控件文字）")
    return hwnd, title, query, aid, ctl, rect


def _same_app(hwnd, fg):
    if int(fg.get("hwnd") or 0) == hwnd:
        return True
    try:
        proc = _process_name(user32.GetWindowThreadProcessId(hwnd, None)) if hwnd else ""
    except Exception:
        proc = ""
    return bool(proc) and fg.get("process") == proc


def ui_click(index=None, name=None, control_type="", window=None, button="left", clicks=1):
    """在目标窗口内按控件编号/名称触发（优先 Invoke/Select，失败退回鼠标点击中心）。"""
    hwnd, title, query, aid, ctl, rect = _resolve_element(index, name, control_type, window)
    if not _hwnd_alive(hwnd):
        raise RuntimeError(f"窗口「{title or hwnd}」已经关闭，请重新 activate_window / open_target")
    _require_foreground(hwnd, title, "点击")
    if not query and not aid and rect:
        center = [int(rect[0] + rect[2] / 2), int(rect[1] + rect[3] / 2)]
        click(center[0], center[1], button, clicks)
        time.sleep(0.3)
        fg = active_window() or {}
        return {"clicked": f"坐标{center}", "type": ctl, "how": "coord", "window": title,
                "foreground_after": _same_app(hwnd, fg),
                "front_window": fg.get("title") or fg.get("process") or ""}
    res = _run_uia({"Action": "click", "Hwnd": hwnd, "Query": query, "Aid": aid, "Ctl": ctl})
    if not res.get("ok"):
        raise RuntimeError(f"{res.get('error') or '未找到匹配的控件'}"
                           f"（窗口：{title or hwnd}；可用 ui_snapshot 查看控件清单）")
    how = res.get("how") or ""
    center = res.get("center") or [0, 0]
    if how == "need_click":
        click(center[0], center[1], button, clicks)
        how = "mouse"
    time.sleep(0.35)
    fg = active_window() or {}
    return {"clicked": res.get("name") or query or ctl,
            "type": res.get("type"), "how": how, "window": title,
            "foreground_after": _same_app(hwnd, fg),
            "front_window": fg.get("title") or fg.get("process") or ""}


def ui_set_value(value, index=None, name=None, control_type="", window=None):
    """在目标窗口内给输入框/文档控件赋值；不支持时退回 点击+全选+键入。"""
    hwnd, title, query, aid, ctl, rect = _resolve_element(index, name, control_type, window)
    if not _hwnd_alive(hwnd):
        raise RuntimeError(f"窗口「{title or hwnd}」已经关闭，请重新 activate_window / open_target")
    _require_foreground(hwnd, title, "输入")
    if not query and not aid and rect:
        center = [int(rect[0] + rect[2] / 2), int(rect[1] + rect[3] / 2)]
        click(center[0], center[1])
        time.sleep(0.25)
        press_keys("ctrl+a")
        type_text(str(value))
        return {"set": str(value), "how": "coord+type", "window": title, "target": ctl}
    res = _run_uia({"Action": "setvalue", "Hwnd": hwnd, "Query": query, "Aid": aid,
                    "Ctl": ctl, "Value": str(value)})
    if res.get("ok"):
        return {"set": str(value), "how": res.get("how"), "window": title,
                "target": res.get("name") or query or ctl}
    center = res.get("center")
    if center:
        click(center[0], center[1])
        time.sleep(0.25)
        press_keys("ctrl+a")
        type_text(str(value))
        return {"set": str(value), "how": "click+type", "window": title,
                "target": res.get("name") or query or ctl}
    raise RuntimeError(res.get("error") or "该控件不支持写入")


SHOT_PS1 = r"""param([string]$Path)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System.Runtime.InteropServices;
public class DpiUtil { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DpiUtil]::SetProcessDPIAware() | Out-Null
$vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $vs.Width, $vs.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($vs.Left, $vs.Top, 0, 0, $bmp.Size)
$bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose()
$bmp.Dispose()
Write-Output ("{0}x{1}" -f $vs.Width, $vs.Height)
"""


def screenshot():
    """截取整个虚拟桌面，返回 (相对路径, 宽度x高度)。"""
    path = os.path.join(store.SHOT_DIR, f"shot_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.png")
    script = os.path.join(store.DATA_DIR, "_shot.ps1")
    if not os.path.exists(script):
        with open(script, "w", encoding="utf-8") as f:
            f.write(SHOT_PS1)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", script, "-Path", path],
                       capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=40)
    if not os.path.exists(path):
        err = (r.stderr or r.stdout).decode("utf-8", "replace")[:300]
        raise RuntimeError(f"截图失败：{err}")
    size = r.stdout.decode("utf-8", "replace").strip() or ""
    return f"shots/{os.path.basename(path)}", size


def move_mouse(x, y):
    user32.SetCursorPos(int(x), int(y))
    return {"x": int(x), "y": int(y)}


def click(x, y, button="left", clicks=1, window=None):
    if window:
        _require_foreground(*_resolve_window(window), action="点击")
    move_mouse(x, y)
    time.sleep(0.08)
    if button == "right":
        down, up = 0x0008, 0x0010
    elif button == "middle":
        down, up = 0x0020, 0x0040
    else:
        down, up = 0x0002, 0x0004
    for _ in range(max(1, int(clicks))):
        user32.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.04)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.12)
    return {"clicked": [int(x), int(y)], "button": button, "clicks": clicks}


def scroll(delta, x=None, y=None):
    if x is not None and y is not None:
        move_mouse(x, y)
    user32.mouse_event(0x0800, 0, 0, int(delta) * 120, 0)
    return {"scrolled": int(delta)}


def _send_input(*inputs):
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def type_text(text, window=None):
    if window:
        hwnd, title = _resolve_window(window)
        if not _hwnd_alive(hwnd):
            raise RuntimeError(f"窗口「{title or hwnd}」已经关闭")
        _require_foreground(hwnd, title, "输入")
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            continue
        down = INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004, time=0, dwExtraInfo=0)))
        up = INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=0x0004 | 0x0002, time=0, dwExtraInfo=0)))
        _send_input(down, up)
        time.sleep(0.012)
    return {"typed_chars": len(text)}


def _vk(key):
    key = key.strip().lower()
    if key in VK:
        return VK[key]
    if len(key) == 1:
        return ord(key.upper())
    if key.startswith("f") and key[1:].isdigit():
        return 0x70 + int(key[1:]) - 1
    raise ValueError(f"无法识别的按键：{key}")


def press_keys(keys, window=None):
    if window:
        hwnd, title = _resolve_window(window)
        if not _hwnd_alive(hwnd):
            raise RuntimeError(f"窗口「{title or hwnd}」已经关闭")
        _require_foreground(hwnd, title, "按键")
    parts = [p for p in str(keys).replace(" ", "").split("+") if p]
    if not parts:
        raise ValueError("未指定按键")
    codes = [_vk(p) for p in parts]
    for c in codes:
        user32.keybd_event(c, 0, 0, 0)
        time.sleep(0.03)
    for c in reversed(codes):
        user32.keybd_event(c, 0, 0x0002, 0)
        time.sleep(0.03)
    return {"pressed": "+".join(parts)}


def clipboard_get():
    if not user32.OpenClipboard(None):
        raise RuntimeError("无法打开剪贴板")
    try:
        handle = user32.GetClipboardData(13)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_set(text):
    text = str(text)
    if not user32.OpenClipboard(None):
        raise RuntimeError("无法打开剪贴板")
    try:
        user32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(0x0042, len(data))
        ptr = kernel32.GlobalLock(handle)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(13, handle)
    finally:
        user32.CloseClipboard()
    return {"clipboard": "已写入 %d 字" % len(text)}


def _decode(raw):
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def run_shell(command, timeout=60):
    full = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "$OutputEncoding=[System.Text.Encoding]::UTF8;" + str(command))
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", full],
                           capture_output=True, timeout=max(5, int(timeout)),
                           creationflags=CREATE_NO_WINDOW)
        out = _decode(r.stdout or b"").strip()
        err = _decode(r.stderr or b"").strip()
        text = out or ""
        if err:
            text = (text + "\n[stderr] " + err).strip()
        return {"exit_code": r.returncode, "output": text[:6000] or "(无输出)"}
    except subprocess.TimeoutExpired:
        return {"exit_code": -1, "output": f"命令超时（>{timeout}s）"}


APP_ALIASES = {
    "记事本": "notepad.exe", "notepad": "notepad.exe",
    "画图": "mspaint.exe", "计算器": "calc.exe",
    "资源管理器": "explorer.exe", "任务管理器": "taskmgr.exe",
    "控制面板": "control.exe", "命令提示符": "cmd.exe", "终端": "wt.exe",
    "word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe",
    "wps": "wps.exe", "wps office": "wps.exe",
    "wps文字": "wpp.exe", "wps表格": "et.exe", "wps演示": "wpp.exe",
}


def _candidate_exes(name):
    base = str(name).strip()
    cands = []
    alias = APP_ALIASES.get(base.lower())
    if alias:
        cands.append(alias)
    compact = base.replace(" ", "")
    for c in (base, base + ".exe", compact + ".exe", base.split()[0] + ".exe"):
        if c and c.lower() not in [x.lower() for x in cands]:
            cands.append(c)
    return cands


def _app_path_registry(cand):
    try:
        import winreg
    except Exception:
        return ""
    subs = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\\" + cand,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\\" + cand)
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in subs:
            try:
                with winreg.OpenKey(root, sub) as key:
                    path, _ = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            path = str(path).strip().strip('"')
            if path and os.path.exists(path):
                return path
    return ""


def _start_menu_lnk(name):
    target = str(name).strip().lower()
    if not target:
        return ""
    boundary = re.compile(r"(^|[\s\-_（(【\[])" + re.escape(target) + r"($|[\s\-_）)】\]])")
    dirs = [os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs")]
    hits, exact = [], []
    for base in dirs:
        if not base or not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for f in files:
                if not f.lower().endswith(".lnk"):
                    continue
                stem = f[:-4]
                low = stem.lower()
                if low == target:
                    exact.append(os.path.join(root, f))
                elif boundary.search(low):
                    hits.append(os.path.join(root, f))
    return (exact or hits or [""])[0]


def _start_app_id(name):
    safe = str(name).replace("'", "''")
    r = run_shell("Get-StartApps | Where-Object { $_.Name -like '*%s*' } | "
                  "Select-Object -First 1 -ExpandProperty AppID" % safe, timeout=30)
    out = (r.get("output") or "").strip()
    if out and "\n" not in out and 0 < len(out) < 200 and "无输出" not in out and "error" not in out.lower():
        return out
    return ""


def resolve_app(name):
    """把应用名解析为可执行文件路径 / 快捷方式 / AppsFolder 标识。"""
    if not str(name).strip():
        return ""
    for cand in _candidate_exes(name):
        path = _app_path_registry(cand)
        if path:
            return path
        try:
            r = subprocess.run(["where", cand], capture_output=True,
                               creationflags=CREATE_NO_WINDOW, timeout=15)
            if r.returncode == 0:
                first = _decode(r.stdout or b"").splitlines()[0].strip() if r.stdout else ""
                if first and os.path.exists(first):
                    return first
        except Exception:
            pass
    lnk = _start_menu_lnk(name)
    if lnk:
        return lnk
    appid = _start_app_id(name)
    if appid:
        return "shell:AppsFolder\\" + appid
    return ""


ACTION_HINT = re.compile(r"新建|创建|打开|关闭|输入|填写|保存|另存|点击|双击|删除|重命名|编辑|写入|发送|搜索|登录|下载|安装")


def looks_like_target(t):
    t = str(t or "").strip()
    if not t:
        return False
    if t.startswith(("http://", "https://", "mailto:", "shell:")) or os.path.exists(t):
        return True
    if t.lower() in APP_ALIASES:
        return True
    return not ACTION_HINT.search(t)


def open_target(target):
    t = str(target).strip().strip('"')
    if not t:
        raise ValueError("target 不能为空")
    if not looks_like_target(t):
        raise ValueError(
            f"「{t}」是动作描述而不是可打开的对象。target 必须是应用名、文件路径或网址；"
            f"要新建/编辑文档，请先 open_target 打开应用，再用 ui_snapshot + ui_click 点击「新建」或按 ctrl+n。")
    before = {w["hwnd"] for w in list_windows()}
    proc_hint = ""
    if t.startswith(("http://", "https://", "mailto:")) or os.path.exists(t):
        os.startfile(t)
        how = "direct"
    else:
        resolved = resolve_app(t)
        if not resolved:
            raise RuntimeError(
                f"找不到应用「{t}」。请改用完整可执行文件路径或网址；"
                f"例如 WPS 可尝试 C:\\Users\\<用户名>\\AppData\\Local\\Kingsoft\\WPS Office\\<版本>\\office6\\wps.exe")
        if resolved.startswith("shell:AppsFolder"):
            subprocess.Popen(["explorer.exe", resolved], creationflags=CREATE_NO_WINDOW)
        else:
            os.startfile(resolved)
            proc_hint = os.path.basename(resolved)
        how, t = "resolved", resolved
    # 等待并抓取新出现的窗口，作为“确实打开了”的证据
    fresh = []
    for _ in range(15):
        time.sleep(0.4)
        fresh = [{"title": w["title"], "process": w["process"], "hwnd": w["hwnd"]}
                 for w in list_windows()
                 if w["hwnd"] not in before and w["title"] and w["title"] != "Default IME"]
        if fresh:
            break
    # 应用之前就在运行（只是被切到前台）时，补充同名进程的窗口
    if proc_hint:
        for w in list_windows():
            if (w["process"].lower() == proc_hint.lower()
                    and w["title"] not in ("(无标题)", "Default IME")
                    and all(w["hwnd"] != f["hwnd"] for f in fresh)):
                fresh.append({"title": w["title"], "process": w["process"],
                              "hwnd": w["hwnd"], "existing": True})
    fresh.sort(key=lambda w: w["title"] == "(无标题)")
    return {"opened": t, "how": how, "new_windows": fresh,
            "verified": bool(fresh),
            "front_window": (active_window() or {}).get("title", ""),
            "hint": "" if fresh else "未观察到新窗口，可能仍在加载；可稍后 list_windows 确认"}


def read_file(path, max_bytes=20000):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read(max_bytes)


def write_file(path, content):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return {"written": path, "bytes": len(content.encode("utf-8"))}


def list_dir(path="."):
    rows = []
    for name in sorted(os.listdir(path))[:200]:
        full = os.path.join(path, name)
        try:
            size = os.path.getsize(full) if os.path.isfile(full) else 0
        except Exception:
            size = 0
        rows.append({"name": name, "dir": os.path.isdir(full), "size": size})
    return rows


def top_processes(limit=12):
    r = run_shell("Get-Process | Sort-Object -Descending WorkingSet | Select-Object -First %d "
                  "Id,ProcessName,@{n='MB';e={[math]::Round($_.WorkingSet/1MB)}} | "
                  "Format-Table -AutoSize | Out-String -Width 120" % limit)
    return r.get("output", "")


def wait(seconds):
    s = min(max(float(seconds), 0.2), 60)
    time.sleep(s)
    return {"waited": s}
