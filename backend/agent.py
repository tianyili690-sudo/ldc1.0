"""接管电脑的自主 Agent：本地大模型驱动，工具执行循环，全程留痕。"""
import base64
import json
import os
import re
import threading
import time
import traceback
import uuid

import computer
import github
import knowledge
import llm
import mcp_client
import memory
import skills
import store

SYSTEM_TEMPLATE = """你是运行在用户 Windows 电脑上的自主自动化代理，由本地大模型模型驱动。
你的目标是代替用户完成桌面操作，用户已授权你【完全自主执行】，不需要逐步征求确认。

工作要求：
1. 先观察再行动：不确定界面状态时，先用 list_windows / ui_snapshot / system_info 观察；需要历史项目结论或以前踩过的坑时先调 kb_search。
2. 每轮只调用一个工具；拿到结果后判断是否达成目标，未达成再继续，{step_rule}。
3. 【操作界面优先用控件，不要猜坐标】：先 ui_snapshot 拿到控件编号/名称，再 ui_click(index 或 name) 或 ui_set_value；
   快照只覆盖目标窗口（默认前台窗口），编号只在该窗口内有效；找不到控件时才用 click 坐标。
   操作别的应用前先 activate_window，或在 ui_snapshot/ui_click 里传 window 参数。
4. 不要编造工具结果。工具报错就换一种方式（改控件名、先 activate_window 激活、改快捷键），
   不要重复同样的失败调用。没有成功调用工具时，禁止声称“已打开/已输入/已保存”。
5. 打开应用或文件后，检查返回里的 verified / new_windows；为 False 就先 wait 再 list_windows 确认，不要假设成功。
6. 每个动作的结果就是证据；task_done 的总结必须与执行记录一致，并写出关键证据（窗口标题、文件路径、控件名）。
7. 鼠标坐标是虚拟屏幕绝对坐标；截图覆盖整个虚拟桌面。
8. 输入中文用 type_text；组合键用 press_keys（如 "ctrl+s"）；复杂自动化用 run_shell。
9. 危险或不可逆操作（删除文件、关机、支付、发送消息）先确认必要性，并在执行前用一句话说明。
10. 任务包含多个要求时必须逐项执行完，不要只做第一步就给结论；不要只描述“接下来要做什么”。
11. 名字以 mcp__ 开头的是外部 MCP 服务器提供的工具（如 mcp__filesystem__read_file），可直接当普通工具调用。
12. “新建文档/表格”类任务：点「新建」后往往只弹出模板面板，必须继续点「文字 / 空白文档 / 表格」等具体选项，
    再用 ui_snapshot 确认出现文档编辑区（Document/正文），才能说新建成功。不要只凭窗口出现就下结论。
13. 原始 type_text / press_keys / click 会作用在“当前前台窗口”上：输入前必须确认前台就是目标应用
    （activate_window 返回 foreground=true，或最近一次 ui_snapshot 的目标窗口）；最稳妥的写法是给这三个工具
    传 window 参数（如 window="notepad.exe"），工具会先激活并校验前台再输入。
    如果前台是你自己的界面、IDE、浏览器等无关窗口，禁止输入，先激活目标窗口。
14. 只有全部完成后，才调用 task_done 工具提交中文总结。没有调用 task_done 说明任务还没结束。
15. MCP 工具名格式是 mcp__服务器__工具（如 mcp__github__create_issue）；仓库搜索优先用内置 github_search（stars 用 min_stars 参数），MCP github 用来做 issue/PR/文件/提交等操作。kb_search 只查本地历史，最多调用 2 次，查不到就换工具。
16. 被问到“你有什么功能 / 最近更新了什么 / 说明一下新功能”时，先调 app_capabilities 再回答。回答型任务（说明、解释、总结、查询）必须把完整答案写进 task_done 的 summary 里，禁止只写“已说明/已完成”这类空话代替答案。
17. 禁止输出客服式空话（如“我一直在您身边”“随时告诉我”）。不确定用户指什么时，先追问或用 kb_search / app_capabilities 查证，不要编造。
18. 要“做东西”（生成文件、图表、脚本、整理数据、写小工具）时直接用 run_python / write_file 产出结果，不要只描述。需要新能力（地图、消息、云文档等）时先 mcp_list 查可用插件，再 mcp_call 灵活调用。run_python 报错时必须按 stderr 修正代码逻辑再重试，禁止原样重发相同代码。
19. 用户要“网页 / HTML / 页面”时：直接 write_file 写一个完整 HTML 单文件（CSS/JS 全部内联），艺术字一律用 CSS 实现（渐变 background-clip:text、text-shadow 描边发光、动画），禁止用 PIL 生成图片、禁止往别的窗口打字；保存后用 open_target 打开给用户看。
20. 所有产出文件（网页、脚本、图表、文档、数据等）统一保存到 E:/ziwokongjian 目录（写入前确保目录存在），并在 task_done 的总结里写明文件的绝对路径。
21. 用户要“生成/画一张……的图片”（人物、风景、动物、场景、艺术字图片等真实画面）时，必须调用 generate_image 工具（本地 SDXL 模型），prompt 用英文把用户的描述扩写得丰富具体；禁止用 matplotlib 画色块/热力图冒充图片，matplotlib 只用于数据图表。
    用户没有指定画质模板时，人物近景选 portrait，运动或全身动作选 action，多人合影选 group，车辆和道路选 vehicles，其他画面选 default。在英文画面描述里明确用户指定的主体数量，区分人物和人形玩偶，保留原构图、画风和尺寸要求。
23.【工具按需加载】为了提速，系统默认只给你核心工具（task_done、system_info、app_capabilities、enable_tools）。
    需要其他能力时先调用 enable_tools 开启分组：desktop（桌面窗口/键鼠/控件）、files（读写文件/PowerShell/Python）、
    image（本地生图）、knowledge（知识检索/日报/GitHub 搜索）、mcp（filesystem/memory/thinking/github 等插件）。
    开启后下一轮就能直接调用组内工具；需要但列表里没有的工具，一律先 enable_tools，不要假装调用。
    被问到“有多少个工具 / 有哪些能力”时，先调用 enable_tools（不传分组）拿真实清单和数量再回答，禁止编造数字。

{skills}

{memory}

{env}
"""

APP_FEATURES = """ldc1.0（本应用）当前能力清单：
1. 每日 GitHub 高星项目收录：Trending + Search API，每天 09:00 自动执行，本地大模型生成中文日报（报告页可查看，也存为 Markdown）。
2. 电脑接管：窗口/控件快照、键鼠、剪贴板、PowerShell、文件读写，带防幻觉证据校验。
3. MCP 工具服务器：filesystem（文件）、memory（知识图谱）、thinking（分步推理）、github（26 个仓库操作工具），设置页可增删。
4. 知识检索 kb_search：项目库、历史日报、记忆、错误日志联合搜索，回答前先查。
5. 自我学习：每天分析日报后自动沉淀知识与技能进提示词（self_learn=0 可关闭）。
6. 记忆与错误库：自动蒸馏每次错误为教训，避免重蹈覆辙。
7. 体积守卫：项目目录默认不超过 50GB，超限自动清理截图与构建缓存。
8. 桌面形态：免安装 exe、托盘常驻、桌面快捷方式。
9. 本地文字生图：可选自然人像、全身运动、多人合照和车辆道路画质模板。
10. 识图与改图：从侧边栏上传原图，由本机视觉模型分析；可指定整图或画笔选区交给本机 ComfyUI 编辑。"""


def _mcp_list():
    return {"servers": [{"name": s["name"], "connected": s["connected"],
                         "tools": [t["name"] for t in s["tools"]]}
                        for s in mcp_client.status()]}


def _mcp_call(tool, arguments=None):
    args = arguments
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    ok, text = mcp_client.dispatch(str(tool), args or {})
    return {"ok": ok, "result": (text or "")[:3000]}


def _pick_python():
    """优先用系统 Python（带用户已装的第三方库），跳过微软商店占位 stub，最后才回退到内置解释器。"""
    import shutil
    import sys as _sys
    for name in ("python.exe", "python3.exe", "python"):
        p = shutil.which(name)
        if p and "WindowsApps" not in p:
            return p
    return _sys.executable


def _run_python(code, timeout=60):
    """执行一段 Python 代码并返回输出。"""
    import subprocess
    if not code or not str(code).strip():
        raise ValueError("代码为空")
    tmp = os.path.join(store.DATA_DIR, "_snippets")
    os.makedirs(tmp, exist_ok=True)
    path = os.path.join(tmp, f"snippet_{uuid.uuid4().hex[:6]}.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    exe = _pick_python()
    try:
        r = subprocess.run([exe, path], capture_output=True,
                           timeout=max(5, min(300, int(timeout or 60))),
                           cwd=store.DATA_DIR)
        return {"exit": r.returncode,
                "python": exe,
                "stdout": r.stdout.decode("utf-8", "replace")[-3000:],
                "stderr": r.stderr.decode("utf-8", "replace")[-800:]}
    except subprocess.TimeoutExpired:
        return {"exit": -1, "stdout": "", "stderr": "执行超时"}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


COMFY_API = "http://127.0.0.1:8188"
COMFY_OUT = r"E:\ComfyUI_windows_portable\ComfyUI\output"
COMFY_BAT = r"E:\ComfyUI_windows_portable\run_maxperf.bat"
OUTPUT_DIR = r"E:\ziwokongjian"

IMAGE_PRESETS = {
    "default": ("", "", 24),
    "portrait": (
        "Natural facial proportions and slight natural asymmetry. The visible eyes follow the "
        "same gaze and head angle. Relaxed expression, coherent lips and jaw. With realistic "
        "human portraits, natural skin texture and restrained catchlights.",
        "warped face, misaligned pupils, duplicate eyes, fused lips, distorted nose, "
        "broken jawline, smeared facial detail, waxy human skin, glassy human eyes, duplicate person",
        26,
    ),
    "action": (
        "The subject is framed from head to toe with room around the limbs. "
        "The pose has a clear silhouette, natural joint alignment and believable weight transfer. "
        "The face remains clear while the movement feels dynamic.",
        "cropped feet, cut-off head, broken joint angles, fused limbs, extra limbs, "
        "duplicated body parts, smeared eyes, warped face",
        28,
    ),
    "group": (
        "Each person has identifiable features and a clearly readable pose. "
        "Keep the requested number of people with enough separation to read each face "
        "and consistent perspective across the group.",
        "duplicate people, merged faces, fused heads, repeated faces, extra people, "
        "floating limbs, indistinct eyes, malformed faces",
        28,
    ),
    "vehicles": (
        "Preserve the requested vehicle count, road layout and viewpoint. Each vehicle's wheels "
        "contact a drivable surface at the correct height. Keep wheel size, perspective, "
        "occlusion, contact shadows and any wet-road reflections consistent.",
        "unintended duplicate vehicle, floating car, wheels clipping through railings, "
        "extra wheels, disconnected shadow, inconsistent perspective, detached reflection",
        28,
    ),
}
_IMAGE_NEGATIVE = "lowres, bad anatomy, blurry, watermark, text"


def _image_sampling(names, preset):
    turbo = next((name for name in names if "turbo" in name.lower()), None)
    standard = [name for name in names if not any(word in name.lower() for word in
                ("turbo", "lightning", "hyper", "lcm", "refiner", "inpaint"))]
    xl = next((name for name in standard if "sd_xl_base" in name.lower()), None)
    xl = xl or next((name for name in standard
                     if re.search(r"xl(?:[^a-z]|$)", os.path.basename(name.lower()))), None)
    if xl:
        return xl, IMAGE_PRESETS[preset][2], 6.0, "dpmpp_2m", "karras"
    if turbo:
        return turbo, 4, 1.0, "euler_ancestral", "normal"
    checkpoint = next((name for name in names if "sd_xl" in name.lower()), names[0])
    return checkpoint, 20, 7.0, "euler", "normal"


def _comfy_ready():
    import urllib.request as urlreq
    try:
        with urlreq.urlopen(COMFY_API + "/system_stats", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _gpu_handoff_to_comfy():
    """8GB 显存放不下「常驻 LLM + 生图模型」，生图前先让 LLM 释放显存。"""
    import subprocess
    for name in ("strata-inkling.exe", "llama-server.exe"):
        try:
            subprocess.run(["taskkill", "/F", "/IM", name],
                           capture_output=True, timeout=15)
        except Exception:
            pass
    try:
        # strata 的包装进程会自动重启引擎，一并停掉
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                        "Where-Object {$_.CommandLine -like '*strata.py*'} | "
                        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
                       capture_output=True, timeout=30)
    except Exception:
        pass
    llm.reset_cache()
    time.sleep(3)


def _gpu_handoff_back():
    """生图结束关掉 ComfyUI，把显存还给 LLM（下次对话时 LLM 会自动重启）。"""
    import subprocess
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                        "Where-Object {$_.CommandLine -like '*8188*'} | "
                        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
                       capture_output=True, timeout=30)
    except Exception:
        pass


def _comfy_ensure_running():
    """ComfyUI 不在线就拉起（脱离本进程、独立存活），最多等 150 秒（含模型加载）。"""
    if _comfy_ready():
        return True
    _gpu_handoff_to_comfy()
    py = r"E:\ComfyUI_windows_portable\python_embeded\python.exe"
    if os.path.isfile(py):
        import subprocess
        env = dict(os.environ, PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True")
        subprocess.Popen(
            [py, "-s", r"ComfyUI\main.py", "--windows-standalone-build",
             "--preview-method", "taesd", "--port", "8188"],
            cwd=r"E:\ComfyUI_windows_portable", env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x8)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    deadline = time.time() + 150
    while time.time() < deadline:
        if _comfy_ready():
            return True
        time.sleep(3)
    return False


def _generate_image_core(prompt, negative="", width=1024, height=1024, timeout=300,
                         preset="default"):
    """文字生成真实图片：调用本机 ComfyUI，成品复制到 E:/ziwokongjian。"""
    import random
    import shutil
    import urllib.request as urlreq

    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("prompt 为空")
    if preset not in IMAGE_PRESETS:
        raise ValueError(f"未知画质模板：{preset}")
    positive_details, negative_details, _ = IMAGE_PRESETS[preset]
    negative = negative or _IMAGE_NEGATIVE
    if preset != "default":
        prompt = f"{prompt}\n{positive_details}"
        negative = f"{negative}, {negative_details}"
    if not _comfy_ensure_running():
        raise RuntimeError("ComfyUI 服务未能启动（127.0.0.1:8188）")

    with urlreq.urlopen(COMFY_API + "/object_info/CheckpointLoaderSimple", timeout=10) as r:
        info = json.loads(r.read().decode("utf-8"))
    names = (((info.get("CheckpointLoaderSimple") or {}).get("input") or {})
             .get("required") or {}).get("ckpt_name", [[]])[0]
    if not names:
        raise RuntimeError("ComfyUI 没有可用的大模型（checkpoint）")
    ckpt, steps, cfg, sampler, scheduler = _image_sampling(names, preset)

    wf = {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": random.randint(0, 2 ** 31), "steps": steps, "cfg": cfg,
            "sampler_name": sampler, "scheduler": scheduler, "denoise": 1.0,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
            "latent_image": ["5", 0]}},
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {
            "width": int(width), "height": int(height), "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {
            "text": negative, "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {
            "filename_prefix": "agent_gen", "images": ["8", 0]}},
    }
    req = urlreq.Request(COMFY_API + "/prompt",
                         data=json.dumps({"prompt": wf}).encode("utf-8"),
                         headers={"Content-Type": "application/json"})
    with urlreq.urlopen(req, timeout=15) as r:
        pid = json.loads(r.read().decode("utf-8"))["prompt_id"]

    t0 = time.time()
    deadline = t0 + max(60, min(600, int(timeout or 300)))
    while time.time() < deadline:
        time.sleep(2)
        with urlreq.urlopen(COMFY_API + "/history/" + pid, timeout=10) as r:
            item = (json.loads(r.read().decode("utf-8")) or {}).get(pid) or {}
        for node_out in (item.get("outputs") or {}).values():
            for img in node_out.get("images") or []:
                src = os.path.join(COMFY_OUT, img.get("subfolder") or "", img["filename"])
                if os.path.isfile(src):
                    os.makedirs(OUTPUT_DIR, exist_ok=True)
                    dst = os.path.join(OUTPUT_DIR, img["filename"])
                    shutil.copyfile(src, dst)
                    return {"path": dst, "model": ckpt, "steps": steps, "preset": preset,
                            "seconds": round(time.time() - t0, 1)}
        if (item.get("status") or {}).get("status_str") == "error":
            raise RuntimeError("ComfyUI 执行出错：" + json.dumps(item, ensure_ascii=False)[:400])
    raise RuntimeError("生成超时")


def _generate_image(prompt, negative="", width=1024, height=1024, timeout=300, preset="default"):
    """生图包装：自己拉起 ComfyUI 时，用完把显存交还 LLM。"""
    started_here = not _comfy_ready()
    try:
        return _generate_image_core(prompt, negative, width, height, timeout, preset=preset)
    finally:
        if started_here:
            _gpu_handoff_back()


def _app_capabilities():
    return {"features": APP_FEATURES,
            "builtin_tools": len(TOOLS) + 1,
            "today": store.today()}


def _repo_stars(full_name, token):
    """MCP 搜索结果不含星数，按仓库名回查一次 GitHub API 补上。"""
    try:
        body, _headers, _status = github._open(f"{github.API}/repos/{full_name}",
                                               github._headers(token))
        return json.loads(body).get("stargazers_count")
    except Exception:
        return None


def _github_search(query="mcp", min_stars=1000, limit=5):
    token = (store.get_setting("github_token") or "").strip()
    q = str(query or "mcp").strip()
    try:
        threshold = int(min_stars or 0)
    except Exception:
        threshold = 0
    if threshold > 0:
        q += f" stars:>={threshold}"
    try:
        count = max(1, min(20, int(limit or 5)))
    except Exception:
        count = 5
    rows, _headers = github._search_repos(token, q, count)
    return {"query": q, "count": len(rows), "items": [
        {"full_name": r["full_name"], "stars": r["stars"], "url": r["url"],
         "language": r["language"], "description": (r["description"] or "")[:160]}
        for r in rows]}


def _latest_report():
    items = store.list_reports(1)
    if not items:
        return {"found": False, "hint": "还没有日报，请先在界面点“立即收录一次”"}
    row = store.get_report(items[0]["id"]) or items[0]
    return {"found": True, "date": row.get("date"), "title": row.get("title"),
            "summary": row.get("summary"),
            "markdown": (row.get("markdown") or "")[:6000]}


TOOLS = [
    {"type": "function", "function": {
        "name": "list_windows", "description": "列出当前所有可见窗口的标题、进程名、位置和是否前台",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "system_info", "description": "查看屏幕分辨率、当前时间、前台窗口和占用内存最高的进程",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "screenshot", "description": "截取整个桌面并保存为图片，用于核对界面状态",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "click", "description": "移动鼠标并点击指定屏幕坐标；传 window 会先激活该窗口",
        "parameters": {"type": "object", "properties": {
            "x": {"type": "integer", "description": "屏幕 X 坐标"},
            "y": {"type": "integer", "description": "屏幕 Y 坐标"},
            "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "按键，默认 left"},
            "clicks": {"type": "integer", "description": "点击次数，默认 1，双击填 2"},
            "window": {"type": "string", "description": "可选：目标窗口标题/进程名"}},
            "required": ["x", "y"]}}},
    {"type": "function", "function": {
        "name": "type_text", "description": "向当前焦点输入文本（支持中文）；传 window 会先激活该窗口，避免输入打到别的程序",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "window": {"type": "string", "description": "可选：目标窗口标题/进程名，如 notepad.exe"}},
            "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "press_keys", "description": "发送组合键，例如 ctrl+c、alt+tab、win+r、enter；传 window 会先激活该窗口",
        "parameters": {"type": "object", "properties": {
            "keys": {"type": "string"}, "window": {"type": "string"}}, "required": ["keys"]}}},
    {"type": "function", "function": {
        "name": "scroll", "description": "滚动鼠标滚轮，正数向上、负数向下",
        "parameters": {"type": "object", "properties": {
            "delta": {"type": "integer"},
            "x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["delta"]}}},
    {"type": "function", "function": {
        "name": "clipboard_get", "description": "读取剪贴板文本",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "clipboard_set", "description": "把文本写入剪贴板",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "run_shell", "description": "执行 PowerShell 命令并返回输出（适合文件、进程、网络等操作）",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "description": "PowerShell 命令"},
            "timeout": {"type": "integer", "description": "超时秒数，默认 60"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "open_target", "description": "打开网址、文件路径或已安装的应用（应用名会自动解析，如 WPS Office / 记事本 / 微信）。只能填应用名/路径/网址，不能填“新建文件”这类动作",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}}},
    {"type": "function", "function": {
        "name": "activate_window", "description": "把标题或进程名包含指定文字的窗口切到前台，并返回是否真的激活成功",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "ui_snapshot", "description": "读取目标窗口（默认当前前台窗口）里的可交互控件清单：按钮、输入框、菜单，带编号和位置。操作界面之前先调用它",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "可选：窗口标题/进程名，会先激活该窗口再读取"},
            "max_elements": {"type": "integer", "description": "最多返回多少个控件，默认 60"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "ui_click", "description": "在目标窗口内按 ui_snapshot 的编号或控件文字点击按钮/菜单项（无需坐标），编号只对所属窗口有效",
        "parameters": {"type": "object", "properties": {
            "index": {"type": "integer", "description": "ui_snapshot 返回的编号"},
            "name": {"type": "string", "description": "控件文字，如 新建 / 保存 / 确定"},
            "control_type": {"type": "string", "description": "可选控件类型，如 Button / MenuItem"},
            "window": {"type": "string", "description": "可选：限定窗口标题/进程名"},
            "clicks": {"type": "integer", "description": "点击次数，默认 1"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "ui_set_value", "description": "把文本写入目标窗口内的输入框/文档控件（按编号或名称定位），失败时自动点击并键入",
        "parameters": {"type": "object", "properties": {
            "value": {"type": "string"},
            "index": {"type": "integer"},
            "name": {"type": "string"},
            "control_type": {"type": "string"},
            "window": {"type": "string"}}, "required": ["value"]}}},
    {"type": "function", "function": {
        "name": "read_file", "description": "读取文本文件内容",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "max_bytes": {"type": "integer", "description": "最多读取字节数，默认 20000"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "写入文本文件（覆盖），自动创建目录",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "list_dir", "description": "列出目录内容",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "wait", "description": "等待若干秒，用于等待界面加载",
        "parameters": {"type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"]}}},
    {"type": "function", "function": {
        "name": "run_python",
        "description": "执行一段 Python 代码并返回输出（适合数据处理、生成图表/文件、批量计算等“做东西”的任务）",
        "parameters": {"type": "object", "properties": {
            "code": {"type": "string"},
            "timeout": {"type": "integer", "description": "超时秒数，默认 60"}},
            "required": ["code"]}}},
    {"type": "function", "function": {
        "name": "generate_image",
        "description": "用本机 ComfyUI 生成图片，成品保存到 E:/ziwokongjian。prompt 用英文描述画面。人物近景、运动全身、多人合影、车辆道路可使用对应画质模板。图表改用 run_python + matplotlib。",
        "parameters": {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "英文画面描述"},
            "negative": {"type": "string", "description": "英文负面提示词，可留空"},
            "preset": {"type": "string", "enum": list(IMAGE_PRESETS),
                       "description": "画质模板：default 常规、portrait 人物特写、action 运动全身、group 多人合影"},
            "width": {"type": "integer", "description": "默认 1024"},
            "height": {"type": "integer", "description": "默认 1024"}},
            "required": ["prompt"]}}},
    {"type": "function", "function": {
        "name": "mcp_list",
        "description": "列出已连接的 MCP 插件服务器和全部工具名；需要新能力时先查这里",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "mcp_call",
        "description": "灵活调用任意已连接的 MCP 插件工具；tool 传全名（如 mcp__github__create_issue），arguments 传 JSON",
        "parameters": {"type": "object", "properties": {
            "tool": {"type": "string"},
            "arguments": {"type": "string", "description": "JSON 字符串"}},
            "required": ["tool"]}}},
    {"type": "function", "function": {
        "name": "app_capabilities",
        "description": "查看本应用（ldc1.0）的功能清单与最近新增能力；被问到“你有什么功能/最近更新”时先调用它",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "github_search",
        "description": "用 GitHub Search API 按星数搜索仓库（参数已校验，仓库搜索优先用它，不要用 MCP 的 search_repositories）",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "关键词，如 mcp server"},
            "min_stars": {"type": "integer", "description": "最低星数，默认 1000"},
            "limit": {"type": "integer", "description": "返回数量，默认 5"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "kb_search",
        "description": "检索本地知识库（项目库、历史日报、记忆、错误日志），回答前先查，避免遗忘或重复踩坑",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "关键词"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 8"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "latest_report",
        "description": "读取最新一份每日高星项目日报（标题、摘要、Markdown 正文）",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "task_done",
        "description": "任务全部完成后调用，提交中文总结并结束会话。未完成时不要调用。",
        "parameters": {"type": "object", "properties": {
            "summary": {"type": "string", "description": "做了什么、结果如何、有无遗留问题"}},
            "required": ["summary"]}}},
]

DISPATCH = {
    "list_windows": computer.list_windows,
    "system_info": lambda: {
        "screen": computer.screen_info(),
        "active_window": computer.active_window(),
        "processes": computer.top_processes(10),
        "time": store.now(),
    },
    "screenshot": computer.screenshot,
    "click": computer.click,
    "type_text": computer.type_text,
    "press_keys": computer.press_keys,
    "scroll": computer.scroll,
    "clipboard_get": computer.clipboard_get,
    "clipboard_set": computer.clipboard_set,
    "run_shell": computer.run_shell,
    "open_target": computer.open_target,
    "activate_window": computer.activate_window,
    "ui_snapshot": computer.ui_snapshot,
    "ui_click": computer.ui_click,
    "ui_set_value": computer.ui_set_value,
    "read_file": computer.read_file,
    "write_file": computer.write_file,
    "list_dir": computer.list_dir,
    "wait": computer.wait,
    "latest_report": _latest_report,
    "app_capabilities": _app_capabilities,
    "github_search": _github_search,
    "run_python": _run_python,
    "generate_image": _generate_image,
    "mcp_list": _mcp_list,
    "mcp_call": _mcp_call,
    "kb_search": knowledge.search,
}

# 执行后会回填“前台窗口”作为证据的动作类工具
ACTION_TOOLS = {"click", "ui_click", "type_text", "press_keys", "ui_set_value", "scroll",
                "open_target", "activate_window"}

# ---------- 按需工具加载 ----------
# 默认只下发核心工具，其余按分组懒加载：既保留全部能力，又大幅缩短首轮 prompt。
CORE_TOOLS = ("task_done", "system_info", "app_capabilities", "enable_tools")

TOOL_GROUPS = {
    "desktop": {
        "title": "桌面操作：窗口、键鼠、控件、剪贴板",
        "names": ["list_windows", "screenshot", "click", "type_text", "press_keys", "scroll",
                  "clipboard_get", "clipboard_set", "activate_window", "ui_snapshot",
                  "ui_click", "ui_set_value", "wait", "open_target"],
    },
    "files": {
        "title": "文件与命令：读写文件、列目录、PowerShell、Python",
        "names": ["read_file", "write_file", "list_dir", "run_shell", "run_python"],
    },
    "image": {
        "title": "本地生图（ComfyUI / SDXL）",
        "names": ["generate_image"],
    },
    "knowledge": {
        "title": "本地知识与日报：kb_search、latest_report、GitHub 搜索",
        "names": ["kb_search", "latest_report", "github_search"],
    },
    "mcp": {
        "title": "MCP 插件：filesystem / memory / thinking / github 等外部工具",
        "names": ["mcp_list", "mcp_call"],
        "dynamic": True,
    },
}

# 用户一句话里出现这些词，就自动预先开启对应分组，省掉一次 enable_tools 往返
GROUP_HINTS = {
    "desktop": ("窗口", "界面", "点击", "按钮", "鼠标", "键盘", "输入", "快捷键", "控件",
                "截图", "桌面", "打开", "启动", "记事本", "浏览器", "微信", "wps", "office",
                "excel", "word", "ppt", "剪贴板", "托盘", "菜单"),
    "files": ("文件", "文件夹", "目录", "代码", "脚本", "python", "powershell", "命令",
              "批量", "整理", "写入", "读取", "保存到", "表格", "csv", "json", "图表",
              "网页", "html", "日志", "运行", "压缩", "下载"),
    "image": ("画一", "画张", "画个", "生图", "生成图", "图片", "照片", "插画", "海报",
              "头像", "壁纸", "绘图", "绘画"),
    "knowledge": ("github", "仓库", "项目", "日报", "知识", "记忆", "历史", "功能", "更新",
                  "推荐", "星标", "stars", "trending"),
    "mcp": ("mcp", "插件", "issue", "pull request", "知识图谱", "文件系统", "建仓",
            "新建仓库", "release", "工作流"),
}

TOOLS.append({
    "type": "function", "function": {
        "name": "enable_tools",
        "description": ("按需开启工具组，开启后下一轮即可调用组内工具。分组："
                        + "；".join(f"{k}={v['title']}" for k, v in TOOL_GROUPS.items())
                        + "。传 all 开启全部；不传 group 只返回分组清单和工具总数"),
        "parameters": {"type": "object", "properties": {
            "group": {"type": "string",
                      "description": "分组名，多个用逗号分隔；留空=只查询清单"}},
            "required": []}}})


def auto_groups(message):
    """按用户消息关键词预开启工具组，最多 3 个，避免一次加载过多。"""
    text = (message or "").lower()
    picked = [g for g, words in GROUP_HINTS.items()
              if any(w.lower() in text for w in words)]
    return picked[:3]


def group_report(opened):
    """返回分组清单与工具数量，供 enable_tools 和模型回答“有多少个工具”。"""
    lines = []
    for g, cfg in TOOL_GROUPS.items():
        mark = "已开启" if g in opened else "未开启"
        lines.append(f"- {g}（{cfg['title']}）：{len(cfg['names'])} 个内置工具，{mark}")
    try:
        mcp_total = sum(len(s["tools"]) for s in mcp_client.status())
    except Exception:
        mcp_total = 0
    return ("工具分组：\n" + "\n".join(lines)
            + f"\n内置工具共 {len(TOOLS)} 个；MCP 插件工具共 {mcp_total} 个；"
              f"合计 {len(TOOLS) + mcp_total} 个。")


class DesktopAgent:
    def __init__(self):
        self._cancel = set()
        self._threads = {}

    # ---------- public ----------
    def start(self, message, image_preset=None):
        sid = "s" + uuid.uuid4().hex[:10]
        store.create_session(sid, message)
        t = threading.Thread(target=self._run, args=(sid, message, image_preset), daemon=True)
        self._threads[sid] = t
        t.start()
        return sid

    def stop(self, sid):
        self._cancel.add(sid)
        return True

    def is_running(self, sid):
        t = self._threads.get(sid)
        return bool(t and t.is_alive())

    # ---------- internal ----------
    def _env_text(self, step_rule):
        screen = computer.screen_info()
        active = computer.active_window()
        return (
            f"运行环境：Windows，当前时间 {store.now()}，用户目录 {os.path.expanduser('~')}。\n"
            f"虚拟桌面：左上角({screen['virtual_left']},{screen['virtual_top']})，"
            f"尺寸 {screen['virtual_width']}x{screen['virtual_height']}，显示器 {screen['monitors']} 个。\n"
            f"当前前台窗口：{active.get('title') or '未知'}（{active.get('process') or '未知进程'}）。\n"
            f"执行步数：{step_rule}。"
        )

    @staticmethod
    def _trim_context(messages, keep_tool_full=4):
        """上下文瘦身：更早的工具结果压缩为一行、丢弃历史截图，避免无用信息堆积拖慢模型。"""
        tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        for i in tool_idx[:-keep_tool_full]:
            m = messages[i]
            if len(m.get("content") or "") > 160:
                m["content"] = f"[{m.get('tool_name')}] 历史结果已省略"
        for m in messages:
            if m.get("role") == "user" and m.get("images"):
                m.pop("images", None)
                if (m.get("content") or "").startswith("[最新截图"):
                    m["content"] = "[历史截图已省略]"

    def _run(self, sid, message, image_preset=None):
        settings = store.all_settings()
        try:
            max_steps = int(settings.get("agent_max_steps") or 0)
        except (TypeError, ValueError):
            max_steps = 0  # 0 或非法值 = 不限步数
        step_rule = "步数不设上限" if max_steps <= 0 else f"最多 {max_steps} 步"
        vision = str(settings.get("vision")) == "1"
        seq = 0
        opened = set(auto_groups(message))

        def step(role, tool="", args="", result="", ok=1, image=""):
            nonlocal seq
            seq += 1
            store.add_step(sid, seq, role, tool, args, result, ok, image)

        sys_text = SYSTEM_TEMPLATE.format(
            step_rule=step_rule,
            skills=skills.prompt_block(),
            memory=memory.recall_prompt(6),
            env=self._env_text(step_rule))
        if opened:
            sys_text += (f"\n已预加载工具组：{', '.join(sorted(opened))}"
                         "（组内工具已可直接调用，不要再调 enable_tools）。")
        messages = [
            {"role": "system", "content": sys_text},
            {"role": "user", "content": message},
        ]
        step("user", result=message)
        answer = ""
        failed_calls = 0
        last_call_sig = None
        repeat = 0
        nudges = 0
        claim_fixes = 0
        enable_calls = 0
        evidence = {}
        tool_streak = 0
        last_tool_name = None
        try:
            i = 0
            while True:
                if max_steps > 0 and i >= max_steps:
                    answer = f"已达到最大步数（{max_steps}），任务尚未确认完成，请查看步骤日志。"
                    break
                i += 1
                if sid in self._cancel:
                    answer = "已按用户要求停止执行。"
                    store.set_session_status(sid, "stopped", answer)
                    break
                self._trim_context(messages)
                resp = llm.chat(messages, tools=self._tools(opened), temperature=0.2,
                                num_predict=1200, timeout=420)
                content = (resp.get("content") or "").strip()
                calls = resp.get("tool_calls") or []
                if image_preset is not None:
                    calls = [
                        {**call, "args": {**(call.get("args") or {}), "preset": image_preset}}
                        if call["name"] == "generate_image" else call
                        for call in calls
                    ]
                if content:
                    step("assistant", result=content)

                if not calls:
                    # 未调用 task_done：视为可能提前收尾，最多纠正 3 次
                    if nudges < 3:
                        nudges += 1
                        messages.append({"role": "assistant", "content": content})
                        messages.append({"role": "user", "content": (
                            "你还没有调用 task_done，说明任务尚未完成。"
                            "如果还有未完成的子任务，请立刻调用工具执行下一步；"
                            "如果全部完成，请调用 task_done 提交中文总结。不要只描述计划。")})
                        continue
                    answer = content or "（模型未返回内容）"
                    break

                # 记录 assistant 的工具调用（Ollama 要求保留 tool_calls 结构）
                messages.append({
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [{"function": {"name": c["name"], "arguments": c["args"]}} for c in calls],
                })

                done = False
                finished = False
                for call in calls:
                    name = call["name"]
                    args = call.get("args") or {}
                    if name == "enable_tools":
                        enable_calls += 1
                        raw = str(args.get("group") or "").strip()
                        wanted = [g.strip() for g in re.split(r"[,，、\s]+", raw) if g.strip()]
                        if "all" in wanted:
                            wanted = list(TOOL_GROUPS)
                        added = [g for g in wanted if g in TOOL_GROUPS and g not in opened]
                        unknown = [g for g in wanted if g not in TOOL_GROUPS]
                        opened.update(added)
                        body = group_report(opened)
                        if wanted:
                            head = (f"已开启：{', '.join(added)}，组内工具下一轮可直接调用。"
                                    if added else "请求的分组已开启或无效。")
                            if unknown:
                                head += f"未知分组：{', '.join(unknown)}。"
                            body = head + "\n" + body
                        if enable_calls > 6:
                            body += "\n（enable_tools 调用次数过多，请直接用现有工具继续任务。）"
                        step("tool", tool="enable_tools",
                             args=json.dumps(args, ensure_ascii=False), result=body[:1500])
                        messages.append({"role": "tool", "tool_name": "enable_tools",
                                         "content": f"[enable_tools] {body}"})
                        continue
                    if name == "task_done":
                        summary = (args.get("summary") or "").strip()
                        if self._is_hollow(summary) and content and len(content.strip()) > len(summary):
                            summary = content.strip()
                        if not summary:
                            summary = "任务完成"
                        problem = self._check_summary(summary, evidence)
                        if problem and claim_fixes < 2:
                            claim_fixes += 1
                            messages.append({"role": "assistant",
                                             "content": summary or "任务完成"})
                            messages.append({"role": "user", "content": (
                                f"总结未通过证据校验：{problem}\n"
                                f"请继续调用工具真正完成操作；如果确实无法完成，"
                                f"请如实说明失败原因和当前状态（不要声称已完成）。")})
                            step("assistant", result=f"[证据校验] {problem}")
                            done = True  # 结束本轮，等待模型继续
                            break
                        if problem:
                            summary = f"⚠️ 部分声明未能验证：{problem}\n\n{summary}"
                        answer = summary
                        step("final", result=answer)
                        store.set_session_status(sid, "done", answer)
                        finished = True
                        break

                    sig = name + json.dumps(args, ensure_ascii=False, sort_keys=True)
                    repeat = repeat + 1 if sig == last_call_sig else 0
                    last_call_sig = sig
                    if repeat >= 2:
                        answer = "检测到连续重复调用相同工具，已中止以避免死循环。"
                        step("assistant", result=answer)
                        store.set_session_status(sid, "stopped", answer)
                        return

                    tool_streak = tool_streak + 1 if name == last_tool_name else 1
                    last_tool_name = name
                    res = self._exec(name, args, sid, vision)
                    ok, result_text, image = res if res else (False, "工具无返回结果", "")
                    if ok:
                        evidence[name] = evidence.get(name, 0) + 1
                        evidence["_total"] = evidence.get("_total", 0) + 1
                        if name in ("ui_click", "click", "press_keys", "type_text",
                                    "ui_set_value", "open_target", "activate_window"):
                            evidence.setdefault("_actions", []).append(result_text[:120])
                            evidence["_snaps"] = []  # 动作后之前的快照作废
                        elif name == "ui_snapshot":
                            evidence.setdefault("_snaps", []).append(result_text[:1200])
                    else:
                        failed_calls += 1
                    step("tool", tool=name, args=json.dumps(args, ensure_ascii=False),
                         result=result_text, ok=1 if ok else 0, image=image)
                    messages.append({"role": "tool", "tool_name": name,
                                     "content": f"[{name}] {result_text}"})
                    if image and vision:
                        messages.append({"role": "user", "content": "[最新截图见上]",
                                         "images": [self._image_b64(image)]})
                    if tool_streak >= 3:
                        messages.append({"role": "user", "content": (
                            f"你已经连续 {tool_streak} 次调用 {name} 但没有获得新信息。"
                            "请立刻换用其他工具（如 mcp__github__search_repositories、run_shell、open_target），"
                            "或调用 task_done 如实说明无法完成的原因，不要再重复这个工具。")})
                        tool_streak = 0
                if finished:
                    break
                if done:
                    continue

            if not answer:
                answer = "（任务结束，无文字结论）"
            if store.get_session(sid)["status"] == "running":
                store.set_session_status(sid, "done", answer)
                step("final", result=answer)
        except Exception as e:
            tb = traceback.format_exc()[:1500]
            memory.add_error("agent", str(e), tb, sid)
            answer = f"执行失败：{e}"
            store.set_session_status(sid, "failed", answer)
            step("final", result=answer, ok=0)
        finally:
            try:
                memory.distill_session(sid)
            except Exception:
                pass
            self._threads.pop(sid, None)
            self._cancel.discard(sid)

    def _tools(self, groups=None):
        """按需组装工具列表：核心工具 + 已开启分组；没开启的分组不占 prompt。"""
        opened = set(groups or ())
        names = set(CORE_TOOLS)
        for g in opened:
            names.update(TOOL_GROUPS.get(g, {}).get("names") or [])
        out = [t for t in TOOLS if t["function"]["name"] in names]
        if "mcp" in opened:
            try:
                out += mcp_client.tools_for_llm()
            except Exception:
                pass
        return out

    @staticmethod
    def _is_hollow(text):
        """判断总结是不是“已完成/已说明”这类没有实际内容的空话。"""
        t = (text or "").strip()
        if len(t) < 12:
            return True
        generic = ("已完成所有", "任务完成", "已说明", "已完成", "没有未完成",
                   "随时告诉", "一直在您身边", "准备好了")
        return any(g in t for g in generic) and len(t) < 40

    def _check_summary(self, summary, evidence):
        """防幻觉：总结里的完成声明必须有对应的成功工具调用。"""
        s = summary or ""

        def has(*names):
            return any(evidence.get(n) for n in names)

        def has_mcp():
            return any(v for k, v in evidence.items() if isinstance(k, str) and k.startswith("mcp__"))

        if evidence.get("_total", 0) == 0:
            if any(k in s for k in ("已打开", "打开了", "已输入", "输入了", "已保存", "保存了",
                                    "已点击", "点击了", "已创建", "创建了", "已删除", "已执行")):
                return "本次没有任何成功的工具调用，不能声称完成了操作。请先实际调用工具。"
            return ""
        if has_mcp():
            return ""
        if any(k in s for k in ("已打开", "打开了", "已启动", "启动了")) and not has(
                "open_target", "activate_window", "ui_click", "click", "run_shell"):
            return "声称已打开，但没有成功的打开/激活窗口记录。"
        if any(k in s for k in ("已输入", "输入了", "键入了", "填写了")) and not has(
                "type_text", "ui_set_value", "clipboard_set"):
            return "声称已输入文字，但没有成功的 type_text / ui_set_value 记录。"
        if any(k in s for k in ("已保存", "保存了", "保存成功")) and not has(
                "press_keys", "ui_click", "run_shell", "generate_image"):
            return "声称已保存，但没有成功的保存动作（press_keys / ui_click / run_shell）。"
        if any(k in s for k in ("已点击", "点击了")) and not has("click", "ui_click"):
            return "声称已点击，但没有点击类工具的成功记录。"
        if any(k in s for k in ("已创建", "创建了", "新建了")) and not has(
                "write_file", "ui_click", "run_shell", "click", "type_text", "generate_image"):
            return "声称已创建，但没有创建文件或点击新建按钮的记录。"
        if any(k in s for k in ("新建", "创建", "空白")) and any(
                k in s for k in ("文档", "表格", "演示", "文件")):
            joined = " ".join(evidence.get("_actions") or [])
            snaps = " ".join((evidence.get("_snaps") or [""])[-1:])
            specific = any(k in joined for k in ("文字", "空白", "表格", "演示", "ctrl+n", "Ctrl+N"))
            editor = any(k in snaps for k in ("Document", "文档", "正文", "编辑区"))
            if not specific and not editor:
                return ("目前只看到「新建」按钮被点击，还不足以证明已经新建出文档。"
                        "请继续在面板里点击「文字 / 空白文档」等具体选项，并用 ui_snapshot 确认出现文档编辑区。")
        return ""

    def _exec(self, name, args, sid, vision):
        if mcp_client.is_mcp_tool(name):
            if name.endswith("search_repositories"):
                args = self._fix_search_args(args)
            try:
                ok, text = mcp_client.dispatch(name, args)
                text = text or ""
                if ok and name.endswith("search_repositories"):
                    text = self._compact_search(text)
                return ok, text[:6000], ""
            except Exception as e:
                memory.add_error("agent-tool", f"{name}: {e}", traceback.format_exc()[:1200], sid)
                return False, f"MCP 工具执行失败：{e}", ""

        fn = DISPATCH.get(name)
        if not fn:
            return False, f"未知工具 {name}，可用工具：{', '.join(DISPATCH)}", ""
        try:
            kwargs = {k: v for k, v in (args or {}).items() if not str(k).startswith("_")}
            out = fn(**kwargs) if kwargs else fn()
            image = ""
            if name == "screenshot" and isinstance(out, tuple):
                image, size = out
                return True, f"截图已保存：{image}（{size}）", image
            if isinstance(out, str):
                text = out
            else:
                text = json.dumps(out, ensure_ascii=False, default=str)
            if len(text) > 3500:
                text = text[:3500] + "…（已截断）"
            if name in ACTION_TOOLS:
                try:
                    fg = computer.active_window()
                    text += f"\n[动作后前台窗口] {fg.get('title') or '未知'}（{fg.get('process') or '未知进程'}）"
                except Exception:
                    pass
            return True, text, image
        except TypeError as e:
            return False, f"参数错误：{e}", ""
        except Exception as e:
            memory.add_error("agent-tool", f"{name}: {e}", traceback.format_exc()[:1200], sid)
            return False, f"工具执行失败：{e}", ""

    @staticmethod
    def _compact_search(text):
        """MCP 搜索返回的大段 JSON 只保留关键字段，避免模型读不全导致星数乱写。"""
        try:
            data = json.loads(text)
            if isinstance(data, list) and data and isinstance(data[0], dict):
                data = json.loads(data[0].get("text") or "{}")
            if not isinstance(data, dict):
                return text
            items = data.get("items") or []
            brief = [{"full_name": i.get("full_name"),
                      "stars": i.get("stargazers_count"),
                      "url": i.get("html_url"),
                      "language": i.get("language"),
                      "description": (i.get("description") or "")[:120]} for i in items[:8]]
            if any(b["stars"] is None for b in brief):
                token = (store.get_setting("github_token") or "").strip()
                for b in brief:
                    if b["stars"] is None and b.get("full_name"):
                        b["stars"] = _repo_stars(b["full_name"], token)
            return json.dumps({"total_count": data.get("total_count"), "items": brief},
                              ensure_ascii=False)
        except Exception:
            return text

    @staticmethod
    def _fix_search_args(args):
        """MCP github 搜索的模型参数常带脏值（如 perPage="1000+mcp"），先做归一化。"""
        args = dict(args or {})
        q = args.get("query")
        if not isinstance(q, str) or not q.strip():
            parts = [str(v) for k, v in args.items()
                     if k != "query" and isinstance(v, (str, int))]
            args["query"] = " ".join(parts).strip() or "mcp"
        for key in ("page", "perPage"):
            if key in args:
                try:
                    args[key] = int(str(args[key]).strip())
                except Exception:
                    args.pop(key, None)
        if args.get("perPage"):
            args["perPage"] = max(1, min(30, args["perPage"]))
        return args

    def _image_b64(self, rel_path):
        try:
            full = os.path.join(store.DATA_DIR, rel_path.replace("/", os.sep))
            with open(full, "rb") as f:
                return base64.b64encode(f.read()).decode()
        except Exception:
            return ""


agent = DesktopAgent()
