"""MCP 客户端：用 stdio JSON-RPC 连接外部 MCP 服务器，把其工具并入本地 Agent。

协议参考 modelcontextprotocol/python-sdk：
  initialize -> notifications/initialized -> tools/list -> tools/call
配置写在 settings 的 mcp_servers 字段（JSON 数组），每个服务器形如：
  {"name": "filesystem", "command": "npx",
   "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\"],
   "env": {}, "cwd": "", "enabled": true}
工具名统一加前缀：mcp__<server>__<tool>，避免与内置工具冲突。
"""
import atexit
import json
import os
import queue
import subprocess
import threading
import time

import memory
import store

PROTOCOL_VERSION = "2025-06-18"
CONNECT_TIMEOUT = 90   # 首次用 npx 拉取服务器包可能较慢
LIST_TIMEOUT = 30
CALL_TIMEOUT = 120
MAX_TOOLS_PER_SERVER = 40

_lock = threading.RLock()
_clients = {}      # name -> StdioClient
_status = {}       # name -> {"ok":bool,"error":str,"tools":[...],"connected_at":ts}


def _clean_name(name):
    keep = "".join(c if (c.isalnum() or c in "_-") else "_" for c in str(name))
    return keep.strip("_") or "server"


class StdioClient:
    """单个 MCP 服务器的 stdio 客户端。"""

    def __init__(self, name, command, args=None, env=None, cwd=""):
        self.name = name
        self.command = command
        self.args = [str(a) for a in (args or [])]
        self.env = {str(k): str(v) for k, v in (env or {}).items()}
        self.cwd = cwd or store.BASE_DIR
        self.proc = None
        self.tools = []
        self.error = ""
        self._q = queue.Queue()
        self._req_lock = threading.Lock()
        self._next_id = 0
        self._stderr = []

    # ---------- 进程与 IO ----------
    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        env = os.environ.copy()
        env.update(self.env)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self.proc = subprocess.Popen(
            [self.command] + self.args,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=self.cwd, env=env, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=0x08000000,
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._q.put(json.loads(line))
            except Exception:
                self._stderr.append(line[:300])

    def _read_stderr(self):
        for line in self.proc.stderr:
            line = (line or "").strip()
            if line:
                self._stderr.append(line[:300])
                del self._stderr[:-40]

    def alive(self):
        return bool(self.proc and self.proc.poll() is None)

    def _write(self, msg):
        if not self.alive():
            raise RuntimeError(f"MCP 服务器 {self.name} 进程未运行")
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._write(msg)

    def _request(self, method, params=None, timeout=60):
        with self._req_lock:
            self._next_id += 1
            rid = self._next_id
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
            deadline = time.time() + timeout
            while True:
                remain = deadline - time.time()
                if remain <= 0:
                    raise TimeoutError(f"{self.name}: {method} 超时（{timeout}s）")
                try:
                    msg = self._q.get(timeout=remain)
                except queue.Empty:
                    raise TimeoutError(f"{self.name}: {method} 超时（{timeout}s）")
                if msg.get("id") != rid:
                    continue
                if "error" in msg:
                    err = msg["error"] or {}
                    raise RuntimeError(err.get("message") or f"{method} 调用失败")
                return msg.get("result") or {}

    # ---------- 协议 ----------
    def initialize(self):
        self.start()
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "star-radar-agent", "version": "1.1.0"},
        }, timeout=CONNECT_TIMEOUT)
        self._notify("notifications/initialized", {})
        self.tools = self.list_tools()
        return self.tools

    def list_tools(self):
        tools, cursor = [], None
        for _ in range(5):
            params = {"cursor": cursor} if cursor else {}
            res = self._request("tools/list", params, timeout=LIST_TIMEOUT)
            for t in res.get("tools") or []:
                tools.append({
                    "name": str(t.get("name") or ""),
                    "description": (t.get("description") or "").strip(),
                    "schema": t.get("inputSchema") or {"type": "object", "properties": {}},
                })
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools[:MAX_TOOLS_PER_SERVER]

    def call_tool(self, tool, arguments, timeout=CALL_TIMEOUT):
        res = self._request("tools/call", {"name": tool, "arguments": arguments or {}},
                            timeout=timeout)
        parts = []
        for item in res.get("content") or []:
            if item.get("type") == "text":
                parts.append(item.get("text") or "")
            elif item.get("type") == "image":
                parts.append("[图片结果]")
            elif item.get("type") == "resource":
                parts.append(f"[资源] {item.get('resource', {}).get('uri', '')}")
            else:
                parts.append(json.dumps(item, ensure_ascii=False)[:500])
        text = "\n".join(p for p in parts if p).strip()
        if not text and res.get("structuredContent") is not None:
            text = json.dumps(res["structuredContent"], ensure_ascii=False)
        return (not res.get("isError")), (text or "(工具无返回内容)")

    def stop(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass


def parse_config(raw=None):
    """解析 settings 中的 mcp_servers 配置，返回规范化列表。"""
    if raw is None:
        raw = store.get_setting("mcp_servers") or "[]"
    if isinstance(raw, str):
        try:
            data = json.loads(raw or "[]")
        except Exception:
            return []
    else:
        data = raw
    items = []
    if isinstance(data, dict):
        data = [dict(v, name=k) if isinstance(v, dict) else {"name": k, "command": v}
                for k, v in data.items()]
    token = (store.get_setting("github_token") or "").strip()
    for it in data or []:
        if not isinstance(it, dict):
            continue
        command = str(it.get("command") or "").strip()
        if not command:
            continue
        env = {str(k): str(v).replace("${GITHUB_TOKEN}", token)
               for k, v in (it.get("env") or {}).items()}
        items.append({
            "name": _clean_name(it.get("name") or command.split()[0]),
            "command": command,
            "args": [str(a) for a in (it.get("args") or [])],
            "env": env,
            "cwd": str(it.get("cwd") or ""),
            "enabled": it.get("enabled", True) not in (False, 0, "0", "false", "False"),
        })
    return items


def _connect(item):
    client = StdioClient(item["name"], item["command"], item["args"], item["env"], item["cwd"])
    try:
        tools = client.initialize()
        client.error = ""
        _status[item["name"]] = {"ok": True, "error": "", "tools": [t["name"] for t in tools],
                                 "connected_at": store.now(), "stderr": ""}
        return client
    except Exception as e:
        client.error = str(e)
        detail = "\n".join(client._stderr[-6:])
        _status[item["name"]] = {"ok": False, "error": str(e), "tools": [],
                                 "connected_at": store.now(), "stderr": detail[:800]}
        memory.add_error("mcp", f"{item['name']}: {e}", detail)
        client.stop()
        return None


def reload_all(force=False):
    """按配置并行重连所有 MCP 服务器（每台最多等待 CONNECT_TIMEOUT 秒）。"""
    with _lock:
        old = dict(_clients)
        _clients.clear()
        if str(store.get_setting("mcp_enabled") or "1") != "1":
            for name in _status:
                _status[name]["ok"] = False
            for c in old.values():
                c.stop()
            return status()
        items = parse_config()
        pending = []
        for item in items:
            if not item["enabled"]:
                _status[item["name"]] = {"ok": False, "error": "已禁用", "tools": [],
                                         "connected_at": store.now(), "stderr": ""}
            elif not force and item["name"] in old and old[item["name"]].alive():
                _clients[item["name"]] = old[item["name"]]
            else:
                pending.append(item)
    for name, c in old.items():
        if name not in _clients:
            c.stop()

    results = {}

    def work(item):
        results[item["name"]] = _connect(item)

    threads = [threading.Thread(target=work, args=(it,), daemon=True) for it in pending]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=CONNECT_TIMEOUT + 5)
    with _lock:
        for name, client in results.items():
            if client:
                _clients[name] = client
    return status()


_ensured = {"done": False, "thread": None}


def ensure_ready():
    """后台预连接（应用启动时调用，不阻塞 UI）。"""
    with _lock:
        if _ensured["done"] or (_ensured["thread"] and _ensured["thread"].is_alive()):
            return
        _ensured["done"] = True

    def work():
        try:
            reload_all()
        except Exception as e:
            memory.add_error("mcp", f"预连接失败: {e}")
    t = threading.Thread(target=work, daemon=True)
    _ensured["thread"] = t
    t.start()


def status():
    """返回服务器状态与工具数量。"""
    out = []
    with _lock:
        for item in parse_config():
            st = _status.get(item["name"]) or {}
            client = _clients.get(item["name"])
            tools = []
            if client and client.alive():
                tools = [{"name": f"mcp__{client.name}__{t['name']}", "raw": t["name"],
                          "description": t["description"][:160]} for t in client.tools]
            out.append({
                "name": item["name"], "command": item["command"], "args": item["args"],
                "enabled": item["enabled"],
                "connected": bool(client and client.alive()),
                "ok": bool(st.get("ok")),
                "error": st.get("error") or (client.error if client else ""),
                "stderr": st.get("stderr", ""),
                "connected_at": st.get("connected_at", ""),
                "tools": tools,
            })
    return out


def tools_for_llm():
    """把已连接服务器的工具转成 Ollama/OpenAI 工具定义。"""
    defs = []
    with _lock:
        for name, client in _clients.items():
            if not client.alive():
                continue
            for t in client.tools:
                desc = (t["description"] or t["name"]).strip()
                defs.append({"type": "function", "function": {
                    "name": f"mcp__{name}__{t['name']}",
                    "description": f"[MCP:{name}] {desc[:400]}",
                    "parameters": t["schema"],
                }})
    return defs


def is_mcp_tool(name):
    return str(name).startswith("mcp__")


def dispatch(name, args):
    """调用 MCP 工具，返回 (ok, text)。"""
    parts = str(name).split("__")
    if len(parts) < 3:
        return False, f"无法解析 MCP 工具名：{name}"
    server, tool = parts[1], "__".join(parts[2:])
    with _lock:
        client = _clients.get(server)
    if not client:
        return False, f"MCP 服务器 {server} 未连接，请在设置中重载"
    try:
        ok, text = client.call_tool(tool, args or {})
        if not ok:
            memory.add_error("mcp-tool", f"{server}.{tool} 返回错误", text[:800])
        return ok, text[:200000]
    except Exception as e:
        memory.add_error("mcp-tool", f"{server}.{tool}: {e}")
        return False, f"MCP 工具调用失败：{e}"


def test_server(name):
    """单独测试某个服务器：连接、列出工具、不并入 Agent。"""
    item = next((i for i in parse_config() if i["name"] == _clean_name(name)), None)
    if not item:
        return {"ok": False, "error": f"配置中找不到服务器 {name}"}
    client = StdioClient(item["name"], item["command"], item["args"], item["env"], item["cwd"])
    try:
        tools = client.initialize()
        return {"ok": True, "tools": [t["name"] for t in tools],
                "stderr": "\n".join(client._stderr[-6:])[:800]}
    except Exception as e:
        return {"ok": False, "error": str(e),
                "stderr": "\n".join(client._stderr[-6:])[:800]}
    finally:
        client.stop()


def stop_all():
    with _lock:
        for c in _clients.values():
            c.stop()
        _clients.clear()


atexit.register(stop_all)
