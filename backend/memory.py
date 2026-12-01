"""记忆系统：错误落库、教训蒸馏、提示词回忆注入。"""
import re
import json

import store
import llm

RULES = [
    ("403", "GitHub API 触发限流（匿名 60 次/小时、搜索 10 次/分钟）：优先使用 Trending 页面，并在设置中填写 GitHub Token 提升配额。"),
    ("rate limit", "GitHub API 触发限流：采集失败时自动降级到 Trending 页面；配置 Token 可显著提升限额。"),
    ("401", "GitHub Token 无效或已过期：重新生成 Personal Access Token 并粘贴到设置页。"),
    ("timed out", "网络或模型推理超时：适当减小单次收录数量（max_repos）并确认代理可用。"),
    ("timeout", "网络或模型推理超时：适当减小单次收录数量（max_repos）并确认代理可用。"),
    ("connection refused", "本地 Ollama 未启动：运行 ollama serve 或打开 Ollama 应用后重试。"),
    ("未发现本地 Ollama", "本地 Ollama 未启动：运行 ollama serve 或打开 Ollama 应用后重试。"),
    ("ConnectionReset", "直连 GitHub 被重置：本机需启用代理（如 127.0.0.1:7892），程序会自动回退到系统代理。"),
    ("json", "模型输出的 JSON 不稳定：提示词中必须强调“只输出 JSON 对象”，解析失败时使用规则化兜底报告。"),
    ("JSON", "模型输出的 JSON 不稳定：提示词中必须强调“只输出 JSON 对象”，解析失败时使用规则化兜底报告。"),
]


def add_error(phase, message, detail="", context="", run_id=None):
    store.add_error(phase, message, detail, context, run_id)
    return None


def add_memory(content, kind="lesson", source="auto", run_id=None):
    return store.add_memory(content, kind, source, run_id)


def recall_prompt(limit=8):
    rows = store.recall_memories(limit)
    if not rows:
        return ""
    lines = [f"- {r['content']}" for r in rows]
    return "【历史经验（务必遵守，避免重复犯错）】\n" + "\n".join(lines)


def rule_lessons(errors):
    lessons = []
    for e in errors:
        text = f"{e.get('phase','')} {e.get('message','')} {e.get('detail','')}".lower()
        raw = f"{e.get('phase','')} {e.get('message','')} {e.get('detail','')}"
        for key, lesson in RULES:
            if key.lower() in text or key in raw:
                if lesson not in lessons:
                    lessons.append(lesson)
                break
    return lessons


def distill_run(run_id, errors=None):
    """把一次运行的错误蒸馏为可复用教训，写入记忆。"""
    errors = errors if errors is not None else store.q(
        "SELECT * FROM errors WHERE run_id=? ORDER BY id", (run_id,))
    if not errors:
        return []
    lessons = rule_lessons(errors)
    for lesson in lessons:
        add_memory(lesson, "lesson", "rule", run_id)

    # 让本地模型再提炼一次（失败不影响主流程）
    try:
        brief = "\n".join(f"- [{e.get('phase')}] {e.get('message')}" for e in errors[:8])
        prompt = [
            {"role": "system", "content": "你是自动化系统的运维助手，只输出中文要点，不要客套话。"},
            {"role": "user", "content": (
                "下面是一次 GitHub 日报采集/分析任务中出现的错误：\n" + brief +
                "\n\n请总结最多 2 条可复用的改进规则，每行一条，以“- ”开头，不要输出其它内容。")},
        ]
        resp = llm.chat(prompt, temperature=0.2, num_predict=300, timeout=180)
        for line in resp["content"].splitlines():
            line = re.sub(r"^\s*[-*\d.、]+\s*", "", line).strip()
            if 6 <= len(line) <= 200 and "规则" not in line:
                if line not in lessons:
                    add_memory(line, "lesson", "llm", run_id)
    except Exception:
        pass
    return lessons


def distill_session(sid):
    """把一次电脑接管会话中的失败步骤蒸馏为教训。"""
    steps = [s for s in store.list_steps(sid) if s["ok"] == 0]
    errors = store.session_errors(sid)
    if not steps and not errors:
        return []
    lessons = []
    for s in steps[:6]:
        tool = s["tool"] or "工具"
        result = (s["result"] or "")[:180].replace("\n", " ")
        lesson = f"电脑接管：调用 {tool} 失败（{result}）——先确认窗口/控件状态与坐标，再重试或换用其它工具。"
        lessons.append(lesson)
    for e in errors[:4]:
        lessons.extend(rule_lessons([e]))
    for lesson in dict.fromkeys(lessons):
        add_memory(lesson, "lesson", "agent")
    return lessons


def stats():
    rows = store.q("SELECT kind, COUNT(*) AS c FROM memories GROUP BY kind")
    err = store.q("SELECT COUNT(*) AS c FROM errors")
    return {"memories": {r["kind"]: r["c"] for r in rows}, "errors": (err[0]["c"] if err else 0)}
