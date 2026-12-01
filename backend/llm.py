"""本地模型客户端：Ollama / llama.cpp(llama-server OpenAI 兼容) 双协议，对话、工具调用、JSON 提取。"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

import store

_EMPTY = ("", (), "")
_CACHE = {"connection": _EMPTY, "configured": "", "ts": 0,
          "checking": False, "generation": 0}
_CACHE_TTL = 20
_CACHE_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
PORT_CANDIDATES = ["11434", "11435", "11436", "11437"]
THINKING_HINTS = ("qwen3", "deepseek-r1", "reason", "thinking", "qwq")
NUM_CTX = 16384  # 工具较多（内置 + MCP），放大上下文避免截断

# llama.cpp 直连配置（Inkling 等新架构模型，Ollama 内核太旧不认识时用）
LLAMA_SERVER = r"E:\llamacpp\bin\llama-server.exe"
LLAMA_MODEL = r"E:\models\Inkling-2-Mini-Q4_K_M.gguf"
LLAMA_ALIAS = "inkling2-mini"
LLAMA_PORT = "11436"

# Strata 分层调度服务（生图时会临时让出显存，用完需自动重启）
STRATA_PY = r"E:\strata\control\python\python.exe"
STRATA_CLI = r"E:\strata\control\strata.py"
STRATA_PROFILE = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                              "Strata", "launch", "sq-15-32k.json")
STRATA_PORT = "11437"


def reset_cache():
    """清空探测缓存（服务被外部停掉后，避免命中过期结果）。"""
    with _CACHE_LOCK:
        _CACHE.update(connection=_EMPTY, ts=0, generation=_CACHE["generation"] + 1)


def _strata_ready():
    try:
        _http_json(f"http://127.0.0.1:{STRATA_PORT}/v1/models", timeout=3)
        return True
    except Exception:
        return False


def _ensure_strata():
    """Strata 不在线就拉起（生图时显存被让出过），最多等 180 秒加载模型。"""
    if _strata_ready():
        return True
    if not (os.path.isfile(STRATA_PY) and os.path.isfile(STRATA_CLI)
            and os.path.isfile(STRATA_PROFILE)):
        return False
    subprocess.Popen(
        [STRATA_PY, STRATA_CLI, "serve", "--profile", STRATA_PROFILE,
         "--port", STRATA_PORT],
        cwd=os.path.dirname(STRATA_CLI),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x8)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    deadline = time.time() + 180
    while time.time() < deadline:
        if _strata_ready():
            return True
        time.sleep(4)
    return False


class LLMError(RuntimeError):
    pass


def _http_json(url, payload=None, timeout=30):
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _llama_running():
    try:
        _http_json(f"http://127.0.0.1:{LLAMA_PORT}/health", timeout=3)
        return True
    except Exception:
        return False


def _ensure_llama_server():
    """llama-server 不在线就拉起（脱离本进程独立存活），最多等 120 秒加载模型。"""
    if _llama_running():
        return True
    if not (os.path.isfile(LLAMA_SERVER) and os.path.isfile(LLAMA_MODEL)):
        return False
    subprocess.Popen(
        [LLAMA_SERVER, "-m", LLAMA_MODEL, "--alias", LLAMA_ALIAS,
         "--host", "127.0.0.1", "--port", LLAMA_PORT,
         "-ngl", "99", "--jinja", "-c", str(NUM_CTX)],
        cwd=os.path.dirname(LLAMA_SERVER),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x8)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    deadline = time.time() + 120
    while time.time() < deadline:
        if _llama_running():
            return True
        time.sleep(3)
    return False


def _configured_host():
    host = (store.get_setting("ollama_host") or os.environ.get("OLLAMA_HOST", "")).strip().rstrip("/")
    return "http://" + host if host and "://" not in host else host


def _probe_connections(configured):
    candidates = [configured] if configured else []
    candidates.extend(f"http://127.0.0.1:{port}" for port in PORT_CANDIDATES)
    empty_ollama = _EMPTY
    for host in dict.fromkeys(candidates):
        try:
            data = _http_json(host + "/api/tags", timeout=2)
            if isinstance(data.get("models"), list):
                models = tuple(m["name"] for m in data["models"] if m.get("name"))
                if models or host == configured:
                    return host, models, "ollama"
                if not empty_ollama[0]:
                    empty_ollama = (host, (), "ollama")
                continue
        except Exception:
            pass
        try:
            data = _http_json(host + "/v1/models", timeout=2)
            models = tuple(m["id"] for m in data.get("data", []) if m.get("id"))
            if models:
                return host, models, "openai"
        except Exception:
            pass
    return empty_ollama


def _refresh_health(configured, generation):
    connection = _EMPTY
    try:
        connection = _probe_connections(configured)
    finally:
        with _CACHE_LOCK:
            if generation == _CACHE["generation"]:
                _CACHE.update(connection=connection, configured=configured, ts=time.monotonic())
            _CACHE["checking"] = False


def _connection_for_work(configured):
    with _START_LOCK:
        with _CACHE_LOCK:
            generation = _CACHE["generation"]
            connection = _CACHE["connection"]
            if (_CACHE["configured"] == configured and connection[0]
                    and time.monotonic() - _CACHE["ts"] < _CACHE_TTL):
                return connection
        connection = _probe_connections(configured)
        strata_wanted = configured.rsplit(":", 1)[-1] == STRATA_PORT
        try:
            if strata_wanted and connection[0] != configured:
                # 配置的是 Strata 却落到备用服务：优先把 Strata 拉回来，
                # 否则只要 Ollama 还活着就会一直困在回退模型上。
                if _ensure_strata():
                    connection = _probe_connections(configured)
            if not connection[0]:
                if _ensure_llama_server():
                    connection = _probe_connections(configured)
        except OSError:
            pass
        with _CACHE_LOCK:
            if generation == _CACHE["generation"]:
                _CACHE.update(connection=connection, configured=configured, ts=time.monotonic())
        return connection


def _model_for_connection(want, models, fallback=False):
    if not models or want in models:
        return want or store.DEFAULTS["model"]
    if want and want + ":latest" in models:
        return want + ":latest"
    if not want or fallback:
        preferred = store.DEFAULTS["model"]
        return preferred if preferred in models else models[0]
    return want


def health():
    configured = _configured_host()
    with _CACHE_LOCK:
        pending = _CACHE["configured"] != configured or not _CACHE["ts"]
        fresh = not pending and time.monotonic() - _CACHE["ts"] < _CACHE_TTL
        host, models, _ = _EMPTY if pending else _CACHE["connection"]
        if not fresh and not _CACHE["checking"]:
            _CACHE["checking"] = True
            generation = _CACHE["generation"]
            threading.Thread(target=_refresh_health, args=(configured, generation), daemon=True).start()
    want = (store.get_setting("model") or "").strip()
    fallback_host = bool(configured and host and configured != host)
    model = _model_for_connection(want, models, fallback_host)
    return {
        "ok": bool(host),
        "host": host,
        "models": models,
        "model": model,
        "model_installed": model in models,
        "checking": pending,
        "configured_model": want,
        "fallback": fallback_host and model in models,
    }


def _to_openai_messages(messages):
    """把内部消息格式转成严格 OpenAI 格式：tool_calls 带 id/type、arguments 序列化、tool 消息带 tool_call_id。"""
    out = []
    pending = []
    for m in messages or []:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            pending = []
            for i, c in enumerate(m["tool_calls"]):
                fn = c.get("function") or {}
                cid = c.get("id") or f"call_{int(time.time() * 1000)}_{i}"
                args = fn.get("arguments")
                if not isinstance(args, str):
                    args = json.dumps(args if args is not None else {}, ensure_ascii=False)
                tcs.append({"id": cid, "type": "function",
                            "function": {"name": fn.get("name") or "", "arguments": args}})
                pending.append(cid)
            out.append({"role": "assistant", "content": m.get("content") or "",
                        "tool_calls": tcs})
        elif role == "tool":
            cid = pending.pop(0) if pending else f"call_orphan_{int(time.time() * 1000)}"
            out.append({"role": "tool", "tool_call_id": cid,
                        "content": m.get("content") or ""})
        elif role in ("system", "user", "assistant"):
            # 图片内容对纯文本服务无意义，仅保留文字，避免 400
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def _chat_openai(host, model, messages, tools, temperature, num_predict, timeout):
    payload = {"model": model, "messages": _to_openai_messages(messages),
               "temperature": temperature, "max_tokens": num_predict, "stream": False}
    if tools:
        payload["tools"] = tools
    data = _http_json(host + "/v1/chat/completions", payload, timeout=timeout)
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    return {
        "content": clean_content(msg.get("content") or ""),
        "tool_calls": normalize_tool_calls(msg.get("tool_calls")),
        "model": model,
        "eval_count": (data.get("usage") or {}).get("completion_tokens", 0),
        "done_reason": (data.get("choices") or [{}])[0].get("finish_reason", ""),
    }


def chat(messages, tools=None, temperature=0.3, num_predict=1024, timeout=600, model=None,
         json_schema=None):
    configured = _configured_host()
    host, models, kind = _connection_for_work(configured)
    if not host:
        raise LLMError("未发现本地模型服务（11434-11437 均不可达），请先启动 Ollama 或 llama-server")
    want = (store.get_setting("model") or "").strip()
    model = model or _model_for_connection(want, models, bool(configured and host != configured))
    try:
        if kind == "openai":
            return _chat_openai(host, model, messages, tools, temperature, num_predict, timeout)
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": num_predict, "num_ctx": NUM_CTX},
        }
        if any(h in model.lower() for h in THINKING_HINTS):
            payload["think"] = False
        if tools:
            payload["tools"] = tools
        if json_schema:
            payload["format"] = json_schema
        data = _http_json(host + "/api/chat", payload, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        raise LLMError(f"本地模型调用失败 HTTP {e.code}: {detail}")
    except Exception as e:
        raise LLMError(f"本地模型调用失败: {e}")
    msg = data.get("message") or {}
    return {
        "content": clean_content(msg.get("content") or ""),
        "tool_calls": normalize_tool_calls(msg.get("tool_calls")),
        "model": data.get("model", model),
        "eval_count": data.get("eval_count", 0),
        "done_reason": data.get("done_reason", ""),
    }


def clean_content(text):
    text = re.sub(r"<\|?think\|?>.*?<\|?/think\|?>", "", text or "", flags=re.S)
    text = re.sub(r"^\s*```[a-zA-Z]*\s*\n(.*)\n```\s*$", r"\1", text, flags=re.S)
    return text.strip()


def normalize_tool_calls(calls):
    out = []
    for i, call in enumerate(calls or []):
        fn = call.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except Exception:
                args = {"_raw": args}
        if not isinstance(args, dict):
            args = {"_value": args}
        out.append({
            "id": call.get("id") or f"call_{int(time.time() * 1000)}_{i}",
            "name": fn.get("name") or "",
            "args": args,
        })
    return out


def extract_json(text):
    """从模型输出里抠出第一个合法 JSON 对象/数组。"""
    if not text or not text.strip():
        raise ValueError("模型返回空内容")
    t = text.strip()
    t = re.sub(r"```(?:json)?", "```", t)
    t = re.sub(r"```", "", t).strip()
    # 修复模型常见的键名重复： "full,"full_name": -> "full_name":
    for _ in range(3):
        t2 = re.sub(r'"([A-Za-z0-9_]+)\s*,\s*"\1"', r'"\1"', t)
        if t2 == t:
            break
        t = t2
    for opener, closer in (("{", "}"), ("[", "]")):
        start = t.find(opener)
        while start != -1:
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(t)):
                ch = t[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        cand = t[start:i + 1]
                        for attempt in (cand, re.sub(r",\s*([}\]])", r"\1", cand)):
                            try:
                                return json.loads(attempt)
                            except Exception:
                                continue
                        break
            start = t.find(opener, start + 1)
    raise ValueError("模型输出中未找到合法 JSON")
