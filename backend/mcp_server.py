"""MCP stdio 服务器：把本机的窗口/控件/键鼠/文件能力暴露给任意 MCP 客户端。

在支持 MCP 的客户端（Claude Desktop、Cursor、本应用的 MCP 配置）里这样接入：
    command: python
    args:    ["<项目目录>/backend/mcp_server.py"]
协议：JSON-RPC 2.0，按行分隔，stdout 只输出协议消息。
"""
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import computer  # noqa: E402

PROTO = "2025-06-18"
OUT = sys.stdout
sys.stdout = sys.stderr  # 任何 print/异常输出都改走 stderr，避免污染协议流


def _schema(props=None, required=None):
    s = {"type": "object", "properties": props or {}}
    if required:
        s["required"] = required
    return s


TOOLS = [
    {"name": "list_windows", "description": "列出当前所有可见窗口（标题、进程、位置、是否前台）",
     "inputSchema": _schema()},
    {"name": "system_info", "description": "屏幕尺寸、前台窗口、占用内存最高的进程",
     "inputSchema": _schema()},
    {"name": "screenshot", "description": "截取整个虚拟桌面，返回保存路径",
     "inputSchema": _schema()},
    {"name": "open_target", "description": "打开网址、文件路径或已安装应用（自动解析应用名）",
     "inputSchema": _schema({"target": {"type": "string"}}, ["target"])},
    {"name": "activate_window", "description": "把标题/进程名包含指定文字的窗口切到前台",
     "inputSchema": _schema({"name": {"type": "string"}}, ["name"])},
    {"name": "snapshot", "description": "读取目标窗口（默认前台窗口）内的控件树，返回带编号清单",
     "inputSchema": _schema({"max_elements": {"type": "integer"}, "window": {"type": "string"}})},
    {"name": "click_element", "description": "按控件编号或文字点击按钮/菜单项（推荐，无需坐标）",
     "inputSchema": _schema({"index": {"type": "integer"}, "name": {"type": "string"},
                             "control_type": {"type": "string"}, "window": {"type": "string"}})},
    {"name": "set_value", "description": "向输入框/文档控件写入文本",
     "inputSchema": _schema({"value": {"type": "string"}, "index": {"type": "integer"},
                             "name": {"type": "string"}, "window": {"type": "string"}}, ["value"])},
    {"name": "click", "description": "按屏幕坐标点击", "inputSchema": _schema(
        {"x": {"type": "integer"}, "y": {"type": "integer"},
         "button": {"type": "string"}, "clicks": {"type": "integer"},
         "window": {"type": "string"}}, ["x", "y"])},
    {"name": "type_text", "description": "向当前焦点输入文本（支持中文）；传 window 会先激活目标窗口",
     "inputSchema": _schema({"text": {"type": "string"}, "window": {"type": "string"}}, ["text"])},
    {"name": "press_keys", "description": "发送组合键，如 ctrl+s、alt+tab、enter；传 window 会先激活目标窗口",
     "inputSchema": _schema({"keys": {"type": "string"}, "window": {"type": "string"}}, ["keys"])},
    {"name": "scroll", "description": "滚动鼠标滚轮（正数向上）",
     "inputSchema": _schema({"delta": {"type": "integer"}, "x": {"type": "integer"},
                             "y": {"type": "integer"}}, ["delta"])},
    {"name": "clipboard_get", "description": "读取剪贴板文本", "inputSchema": _schema()},
    {"name": "clipboard_set", "description": "写入剪贴板文本",
     "inputSchema": _schema({"text": {"type": "string"}}, ["text"])},
    {"name": "run_shell", "description": "执行 PowerShell 命令并返回输出",
     "inputSchema": _schema({"command": {"type": "string"}, "timeout": {"type": "integer"}},
                            ["command"])},
    {"name": "read_file", "description": "读取文本文件",
     "inputSchema": _schema({"path": {"type": "string"}, "max_bytes": {"type": "integer"}},
                            ["path"])},
    {"name": "write_file", "description": "写入文本文件（覆盖）",
     "inputSchema": _schema({"path": {"type": "string"}, "content": {"type": "string"}},
                            ["path", "content"])},
    {"name": "list_dir", "description": "列出目录内容",
     "inputSchema": _schema({"path": {"type": "string"}}, ["path"])},
]

DISPATCH = {
    "list_windows": computer.list_windows,
    "system_info": lambda: {"screen": computer.screen_info(),
                            "active_window": computer.active_window(),
                            "processes": computer.top_processes(10)},
    "screenshot": computer.screenshot,
    "open_target": computer.open_target,
    "activate_window": computer.activate_window,
    "snapshot": computer.ui_snapshot,
    "click_element": computer.ui_click,
    "set_value": computer.ui_set_value,
    "click": computer.click,
    "type_text": computer.type_text,
    "press_keys": computer.press_keys,
    "scroll": computer.scroll,
    "clipboard_get": computer.clipboard_get,
    "clipboard_set": computer.clipboard_set,
    "run_shell": computer.run_shell,
    "read_file": computer.read_file,
    "write_file": computer.write_file,
    "list_dir": computer.list_dir,
}


def _send(msg):
    OUT.write(json.dumps(msg, ensure_ascii=False) + "\n")
    OUT.flush()


def _result(rid, result):
    _send({"jsonrpc": "2.0", "id": rid, "result": result})


def _error(rid, code, message):
    _send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def handle(msg):
    method = msg.get("method") or ""
    rid = msg.get("id")
    params = msg.get("params") or {}
    if rid is None:  # notification，无需响应
        return
    if method == "initialize":
        return _result(rid, {
            "protocolVersion": PROTO,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "star-radar-agent-desktop", "version": "1.1.0"},
        })
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        fn = DISPATCH.get(name)
        if not fn:
            return _result(rid, {"content": [{"type": "text", "text": f"未知工具：{name}"}],
                                 "isError": True})
        try:
            kwargs = {k: v for k, v in args.items() if not str(k).startswith("_")}
            out = fn(**kwargs) if kwargs else fn()
            if isinstance(out, tuple):
                out = "/".join(str(x) for x in out)
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
            return _result(rid, {"content": [{"type": "text", "text": text[:20000]}]})
        except Exception as e:
            return _result(rid, {"content": [{"type": "text",
                                              "text": f"工具执行失败：{e}"}], "isError": True})
    if method == "resources/list":
        return _result(rid, {"resources": []})
    if method == "prompts/list":
        return _result(rid, {"prompts": []})
    return _error(rid, -32601, f"不支持的方法：{method}")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            _send({"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "JSON 解析失败"}})
            continue
        try:
            handle(msg)
        except Exception as e:
            traceback.print_exc()
            if msg.get("id") is not None:
                _error(msg["id"], -32603, str(e))


if __name__ == "__main__":
    main()
