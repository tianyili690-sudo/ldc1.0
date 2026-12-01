"""HTTP 服务：静态界面 + JSON API + 每日定时调度。"""
import argparse
import base64
import binascii
import json
import mimetypes
import os
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 打包版用 Python embeddable 运行时不会自动把脚本目录加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import agent as agent_mod
import computer
import diskguard
import github
import image_edit
import image_vision
import knowledge
import llm
import mcp_client
import memory
import reporter
import skills
import store

store.init()
UI_DIR = os.path.join(store.CODE_DIR, "ui")
if not os.path.isdir(UI_DIR):
    UI_DIR = os.path.join(store.BASE_DIR, "ui")
STARTED_AT = store.now()
_IMAGE_BODY_LIMIT = 28 * 1024 * 1024
_IMAGE_LOCK = threading.Lock()


class LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            # Windows SO_REUSEADDR can bind over an existing local listener.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _decode_image_url(value, mask=False):
    if not isinstance(value, str):
        raise ValueError("遮罩格式无效" if mask else "请选择原图")
    header, _, encoded = value.partition(",")
    formats = {"data:image/png;base64": b"\x89PNG\r\n\x1a\n"}
    if not mask:
        formats["data:image/jpeg;base64"] = b"\xff\xd8"
    if header not in formats or not encoded:
        raise ValueError("遮罩必须是 PNG" if mask else "请上传 PNG 或 JPEG 图片")
    if len(encoded) > 4 * ((image_edit.MAX_IMAGE_BYTES + 2) // 3):
        raise ValueError("原图或遮罩超过 10 MB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("图片编码无效") from error
    if len(data) > image_edit.MAX_IMAGE_BYTES or not data.startswith(formats[header]):
        raise ValueError("图片格式不符或超过 10 MB")
    return data


def _safe(fn):
    def wrapper(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except Exception as e:
            tb = traceback.format_exc()[:1500]
            memory.add_error("api", f"{self.path} -> {e}", tb)
            self.send_json({"ok": False, "error": str(e)}, 500)
    return wrapper


class Handler(BaseHTTPRequestHandler):
    server_version = "TraeGithubAgent/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers ----------
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type=None):
        with open(path, "rb") as f:
            data = f.read()
        ctype = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {}

    def split(self):
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        return parsed.path, query

    # ---------- GET ----------
    @_safe
    def do_GET(self):
        path, query = self.split()
        if path in ("/", "/index.html"):
            return self.send_file(os.path.join(UI_DIR, "index.html"))
        if path == "/app.js" or path == "/style.css":
            return self.send_file(os.path.join(UI_DIR, path.lstrip("/")))
        if path.startswith("/shots/"):
            name = os.path.basename(path)
            full = os.path.join(store.SHOT_DIR, name)
            if os.path.exists(full):
                return self.send_file(full, "image/png")
            return self.send_json({"ok": False, "error": "截图不存在"}, 404)
        if path == "/api/ready":
            return self.send_json({"service": "star-radar", "ok": True})
        if path == "/api/health":
            return self.api_health()
        if path == "/api/overview":
            return self.api_overview()
        if path == "/api/reports":
            return self.send_json({"ok": True, "items": store.list_reports()})
        if path == "/api/report":
            report = store.get_report(int(query.get("id") or 0))
            return self.send_json({"ok": bool(report), "item": report})
        if path == "/api/repos":
            return self.api_repos(query)
        if path == "/api/memories":
            return self.send_json({"ok": True, "items": store.list_memories(),
                                   "stats": memory.stats()})
        if path == "/api/kb":
            limit = int(query.get("limit") or 8)
            return self.send_json({"ok": True, **knowledge.search(
                query.get("q") or query.get("query") or "", limit)})
        if path == "/api/skills":
            return self.send_json({"ok": True, "builtin": skills.SKILLS,
                                   "learned": skills.dynamic()})
        if path == "/api/errors":
            return self.send_json({"ok": True, "items": store.list_errors()})
        if path == "/api/settings":
            return self.send_json({"ok": True, "settings": store.public_settings(),
                                   "llm": llm.health()})
        if path == "/api/runs":
            return self.send_json({"ok": True, "items": store.q(
                "SELECT * FROM runs ORDER BY id DESC LIMIT 20")})
        if path == "/api/agent/session":
            return self.api_agent_session(query)
        if path == "/api/agent/sessions":
            return self.send_json({"ok": True, "items": store.list_sessions()})
        if path == "/api/agent/tools":
            return self.api_agent_tools()
        if path == "/api/mcp":
            return self.send_json({"ok": True, "enabled": str(store.get_setting("mcp_enabled")) == "1",
                                   "servers": mcp_client.status(),
                                   "config": mcp_client.parse_config()})
        if path == "/api/github/auth":
            token = (query.get("token") or store.get_setting("github_token") or "").strip()
            return self.send_json({"ok": True, "data": github.auth_status(token)})
        if path == "/api/system/info":
            return self.send_json({"ok": True, "screen": computer.screen_info(),
                                   "active": computer.active_window(),
                                   "windows": computer.list_windows()[:15]})
        return self.send_json({"ok": False, "error": "not found"}, 404)

    # ---------- POST ----------
    @_safe
    def do_POST(self):
        path, query = self.split()
        if path in ("/api/image/analyze", "/api/image/edit"):
            return self.api_image(path.endswith("/edit"))
        body = self.read_json()
        if path == "/api/settings":
            settings = body.get("settings") or body
            store.set_settings(settings)
            if "model" in settings or "ollama_host" in settings:
                llm.reset_cache()
            if body.get("restart_schedule"):
                pass
            return self.send_json({"ok": True, "settings": store.public_settings()})
        if path == "/api/reports/run":
            if store.running_run("daily_report"):
                return self.send_json({"ok": False, "message": "已有任务在运行"})
            threading.Thread(target=reporter.run, args=("manual",), daemon=True).start()
            return self.send_json({"ok": True, "message": "已开始采集，请稍候…"})
        if path == "/api/agent/chat":
            message = (body.get("message") or "").strip()
            if not message:
                return self.send_json({"ok": False, "error": "消息为空"})
            image_preset = body.get("image_preset")
            if image_preset is not None and (not isinstance(image_preset, str)
                                             or image_preset not in agent_mod.IMAGE_PRESETS):
                return self.send_json({"ok": False, "error": "未知画质模板"}, 400)
            sid = agent_mod.agent.start(message, image_preset=image_preset)
            return self.send_json({"ok": True, "session_id": sid})
        if path == "/api/agent/stop":
            sid = body.get("session_id") or ""
            agent_mod.agent.stop(sid)
            return self.send_json({"ok": True})
        if path == "/api/memories":
            content = (body.get("content") or "").strip()
            if not content:
                return self.send_json({"ok": False, "error": "内容为空"})
            store.add_memory(content, body.get("kind") or "rule", "user")
            return self.send_json({"ok": True})
        if path == "/api/mcp/save":
            servers = body.get("servers")
            if servers is None:
                return self.send_json({"ok": False, "error": "缺少 servers 配置"})
            if isinstance(servers, str):
                try:
                    servers = json.loads(servers)
                except Exception as e:
                    return self.send_json({"ok": False, "error": f"JSON 格式错误：{e}"}, 400)
            if isinstance(servers, list):
                # Token 只存占位符，避免轮换后旧值残留在配置里
                for item in servers:
                    if isinstance(item, dict) and isinstance(item.get("env"), dict):
                        for key in list(item["env"]):
                            if key.upper().endswith("TOKEN"):
                                item["env"][key] = "${GITHUB_TOKEN}"
            store.set_setting("mcp_servers", servers if isinstance(servers, str)
                              else json.dumps(servers, ensure_ascii=False))
            if body.get("enabled") is not None:
                store.set_setting("mcp_enabled", "1" if body.get("enabled") else "0")
            threading.Thread(target=mcp_client.reload_all, kwargs={"force": True}, daemon=True).start()
            return self.send_json({"ok": True, "message": "已保存，正在后台重连 MCP 服务器"})
        if path == "/api/mcp/reload":
            threading.Thread(target=mcp_client.reload_all, kwargs={"force": True}, daemon=True).start()
            return self.send_json({"ok": True, "message": "正在重连…"})
        if path == "/api/mcp/test":
            name = (body.get("name") or "").strip()
            return self.send_json(mcp_client.test_server(name))
        if path == "/api/memories/delete":
            store.delete_memory(int(body.get("id") or 0))
            return self.send_json({"ok": True})
        if path == "/api/errors/clear":
            store.clear_errors()
            return self.send_json({"ok": True})
        if path == "/api/github/test":
            token = (body.get("token") or "").strip() or (store.get_setting("github_token") or "").strip()
            try:
                data = github.auth_status(token)
                return self.send_json({"ok": True, "data": data})
            except Exception as e:
                return self.send_json({"ok": False, "error": str(e)}, 400)
        if path == "/api/shots/clean":
            removed = 0
            for name in os.listdir(store.SHOT_DIR):
                try:
                    os.remove(os.path.join(store.SHOT_DIR, name))
                    removed += 1
                except Exception:
                    pass
            return self.send_json({"ok": True, "removed": removed})
        return self.send_json({"ok": False, "error": "not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # ---------- API impl ----------
    def api_image(self, editing):
        origin = self.headers.get("Origin")
        port = self.server.server_port
        if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self.close_connection = True
            return self.send_json({"ok": False, "error": "请从 ldc1.0 页面打开图片工具"}, 403)
        if self.headers.get_content_type() != "application/json":
            self.close_connection = True
            return self.send_json({"ok": False, "error": "图片请求必须使用 JSON"}, 415)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if not 0 < length <= _IMAGE_BODY_LIMIT:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "图片请求为空或过大"}, 413)
        try:
            body = self.read_json()
            if not isinstance(body, dict):
                raise ValueError("图片请求格式无效")
            image = _decode_image_url(body.get("image"))
            text = body.get("prompt" if editing else "instruction", "")
            if not isinstance(text, str) or len(text) > image_edit.MAX_PROMPT_LENGTH:
                raise ValueError("请输入不超过 2000 字的要求")
            if editing and not text.strip():
                raise ValueError("请填写编辑要求")
            preset = body.get("preset", "general")
            if editing and (not isinstance(preset, str) or preset not in image_edit.PRESETS):
                raise ValueError("未知原图编辑模板")
            mask = _decode_image_url(body["mask"], mask=True) if editing and "mask" in body else None
        except ValueError as error:
            return self.send_json({"ok": False, "error": str(error)}, 400)

        if not _IMAGE_LOCK.acquire(blocking=False):
            return self.send_json({"ok": False, "error": "已有图片任务正在运行"}, 409)
        try:
            if editing:
                result = image_edit.edit_image(image, text, mask=mask, preset=preset)
            else:
                result = {"analysis": image_vision.analyze_image(image, text)}
            return self.send_json({"ok": True, **result})
        except ValueError as error:
            return self.send_json({"ok": False, "error": str(error)}, 400)
        except (image_edit.ImageEditError, image_vision.VisionError) as error:
            return self.send_json({"ok": False, "error": str(error)}, 503)
        finally:
            _IMAGE_LOCK.release()

    def api_health(self):
        health = llm.health()
        running = store.running_run("daily_report")
        settings = store.all_settings()
        last = store.q("SELECT * FROM runs WHERE kind='daily_report' ORDER BY id DESC LIMIT 1")
        return self.send_json({
            "ok": True,
            "started_at": STARTED_AT,
            "llm": health,
            "running": bool(running),
            "running_since": running["started_at"] if running else "",
            "last_run": last[0] if last else None,
            "stats": store.repo_stats(),
            "reports": len(store.list_reports(999)),
            "token_set": bool((settings.get("github_token") or "").strip()),
            "schedule": {"auto": settings.get("auto_daily") == "1",
                         "time": settings.get("daily_time")},
            "memory": memory.stats(),
            "mcp": self._mcp_brief(),
            "storage": diskguard.status(),
            "self_learn": str(settings.get("self_learn") or "1") != "0",
            "learned_skills": len(skills.dynamic()),
        })

    def _mcp_brief(self):
        try:
            servers = mcp_client.status()
        except Exception:
            return {"enabled": False, "servers": 0, "connected": 0, "tools": 0}
        return {"enabled": str(store.get_setting("mcp_enabled")) == "1",
                "servers": len(servers),
                "connected": sum(1 for s in servers if s["connected"]),
                "tools": sum(len(s["tools"]) for s in servers)}

    def api_agent_tools(self):
        builtin = [{"name": t["function"]["name"],
                    "description": (t["function"].get("description") or "")[:120],
                    "source": "内置"} for t in agent_mod.TOOLS]
        try:
            extra = [{"name": t["function"]["name"],
                      "description": (t["function"].get("description") or "")[:120],
                      "source": "MCP"} for t in mcp_client.tools_for_llm()]
        except Exception:
            extra = []
        return self.send_json({"ok": True, "items": builtin + extra})

    def api_overview(self):
        latest = store.latest_report()
        top_growth = store.q("SELECT * FROM repos ORDER BY growth DESC, stars DESC LIMIT 6")
        return self.send_json({
            "ok": True,
            "stats": store.repo_stats(),
            "languages": store.language_stats(),
            "latest_report": {k: latest[k] for k in
                              ("id", "date", "title", "summary", "model", "repo_count", "created_at")}
            if latest else None,
            "top_growth": top_growth,
            "runs": store.q("SELECT * FROM runs ORDER BY id DESC LIMIT 8"),
            "reports": store.list_reports(6),
            "memory": memory.stats(),
        })

    def api_repos(self, query):
        items = store.list_repos(
            search=query.get("q", ""), language=query.get("language", ""),
            sort=query.get("sort", "stars"), limit=int(query.get("limit") or 300))
        langs = store.q("SELECT DISTINCT language FROM repos WHERE language<>'' ORDER BY language")
        return self.send_json({"ok": True, "items": items,
                               "languages": [r["language"] for r in langs]})

    def api_agent_session(self, query):
        sid = query.get("id") or ""
        session = store.get_session(sid)
        if not session:
            return self.send_json({"ok": False, "error": "会话不存在"}, 404)
        steps = store.list_steps(sid)
        for s in steps:
            try:
                s["args"] = json.loads(s["args"]) if s["args"] else {}
            except Exception:
                s["args"] = {}
            if s.get("image"):
                s["image_url"] = "/" + s["image"].replace("\\", "/")
        return self.send_json({"ok": True, "session": session, "steps": steps,
                               "running": agent_mod.agent.is_running(sid)})


def scheduler_loop():
    while True:
        try:
            s = store.all_settings()
            if str(s.get("auto_daily")) == "1":
                target = s.get("daily_time") or "09:00"
                now_hm = datetime.now().strftime("%H:%M")
                latest = store.latest_report()
                done_today = bool(latest and latest["date"] == store.today())
                if now_hm >= target and not done_today and not store.running_run("daily_report"):
                    print(f"[scheduler] 触发每日采集 {now_hm}")
                    reporter.run("schedule")
        except Exception as e:
            memory.add_error("scheduler", str(e), traceback.format_exc()[:800])
        time.sleep(20)


def serve(port):
    httpd = None
    chosen = port
    for candidate in range(port, port + 12):
        try:
            httpd = LocalHTTPServer(("127.0.0.1", candidate), Handler)
            chosen = httpd.server_port
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit(f"端口 {port}-{port + 11} 均被占用")
    print(f"TRAE_AGENT_PORT={chosen}", flush=True)
    print(f"GitHub 高星项目 Agent 已启动：http://127.0.0.1:{chosen}", flush=True)
    mcp_client.ensure_ready()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("TRAE_AGENT_PORT", 8765)))
    args = parser.parse_args()
    serve(args.port)
