"""每日日报：采集 → 本地大模型分析 → 结构化渲染 → 落库/落盘。"""
import json
import os
import traceback
from datetime import datetime

import github
import llm
import memory
import store

CATEGORY_HINTS = [
    ("AI/大模型", ["ai", "llm", "gpt", "agent", "model", "diffusion", "transformer", "rag", "mcp",
                   "openai", "claude", "qwen", "deepseek", "prompt", "embedding", "vision"]),
    ("前端/Web", ["react", "vue", "svelte", "next", "css", "tailwind", "web", "html", "ui", "frontend",
                  "typescript", "javascript", "browser"]),
    ("开发工具", ["cli", "tool", "editor", "vscode", "terminal", "shell", "git", "debug", "test",
                  "lint", "build", "package", "sdk"]),
    ("数据/数据库", ["database", "sql", "postgres", "sqlite", "redis", "data", "etl", "analytics",
                     "stream", "kafka", "vector", "duckdb"]),
    ("安全", ["security", "pentest", "exploit", "vulnerability", "malware", "crypt", "auth", "scan"]),
    ("系统/基础设施", ["kernel", "docker", "kubernetes", "linux", "rust", "go", "wasm", "proxy",
                        "network", "server", "cloud", "devops"]),
    ("移动/跨端", ["android", "ios", "flutter", "swift", "kotlin", "mobile", "miniapp", "wechat"]),
]


def fmt_stars(n):
    n = int(n or 0)
    if n >= 1000:
        s = f"{n / 1000:.1f}"
        return (s[:-2] if s.endswith(".0") else s) + "k"
    return str(n)


def guess_category(repo):
    text = " ".join([
        repo.get("language") or "", repo.get("description") or "",
        " ".join(repo.get("topics") or []), repo.get("name") or "",
    ]).lower()
    for cat, words in CATEGORY_HINTS:
        if any(w in text for w in words):
            return cat
    return "其它"


def _repo_brief(repos):
    brief = []
    for r in repos:
        brief.append({
            "full_name": r.get("full_name"),
            "desc": (r.get("description") or "")[:220],
            "lang": r.get("language") or "未知",
            "stars": r.get("stars") or 0,
            "growth_today": r.get("growth") or 0,
            "topics": (r.get("topics") or [])[:8],
            "created": (r.get("created_at") or "")[:10],
        })
    return brief


SYSTEM = ("你是资深开源技术分析师，为中文技术团队撰写 GitHub 高星项目日报。"
          "语言必须为简体中文，风格专业、克制、信息密度高，不吹捧、不编造。"
          "只能依据给定的仓库元数据推断，不要杜撰不存在的功能。"
          "只输出一个 JSON 对象，不要输出 markdown 代码块或任何解释。")

SCHEMA_HINT = """输出 JSON 结构：
{"overview":"3-5 句话的今日整体观察，说明这批项目的共同主题与技术信号",
 "trends":["趋势要点1","趋势要点2","趋势要点3"],
 "items":[{"full_name":"owner/repo","category":"分类","one_liner":"一句话定位（不超过30字）",
           "insight":"技术看点与差异化（60-120字）","audience":"适合谁用（20-40字）","score":4}],
 "closing":"一句面向团队的技术选型提醒"}
要求：items 必须覆盖输入里的每一个 full_name；score 为 1-5 整数；不要输出多余字段。"""

REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "trends": {"type": "array", "items": {"type": "string"}},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "full_name": {"type": "string"},
                    "category": {"type": "string"},
                    "one_liner": {"type": "string"},
                    "insight": {"type": "string"},
                    "audience": {"type": "string"},
                    "score": {"type": "integer"},
                },
                "required": ["full_name", "category", "one_liner", "insight", "audience", "score"],
            },
        },
        "closing": {"type": "string"},
    },
    "required": ["overview", "trends", "items", "closing"],
}


def build_report(repos, errors=None):
    errors = errors or []
    model_name = ""
    lessons = memory.recall_prompt(6)
    brief = _repo_brief(repos)
    user = (f"今天是 {store.today()}。以下是今日采集到的 {len(brief)} 个 GitHub 高星项目元数据：\n"
            f"{json.dumps(brief, ensure_ascii=False)}\n\n{SCHEMA_HINT}")
    if lessons:
        user += "\n\n" + lessons

    analysis = None
    last_err = None
    for attempt in range(2):
        try:
            resp = llm.chat(
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                temperature=0.35, num_predict=2400, timeout=600,
                json_schema=REPORT_SCHEMA if attempt == 0 else None)
            analysis = llm.extract_json(resp["content"])
            if isinstance(analysis, list):
                analysis = {"items": analysis}
            if isinstance(analysis, dict) and "items" in analysis:
                model_name = resp["model"]
                break
            if isinstance(analysis, dict) and analysis.get("full_name"):
                analysis = {"items": [analysis]}
                model_name = resp["model"]
                break
            analysis = None
        except Exception as e:
            last_err = e
            user += "\n\n注意：上一次输出不是合法 JSON，请只输出一个 JSON 对象，禁止任何额外文字。"

    if not isinstance(analysis, dict):
        memory.add_error("report-llm", f"模型结构化输出失败：{last_err}", "", "", None)
        analysis = {}

    markdown, summary = render(repos, analysis, model_name, errors)
    return markdown, summary, model_name


def render(repos, analysis, model_name, errors):
    date = store.today()
    items = {i.get("full_name"): i for i in (analysis.get("items") or []) if isinstance(i, dict)}
    overview = (analysis.get("overview") or "").strip() or (
        f"今日共收录 {len(repos)} 个高星项目，覆盖 "
        f"{'、'.join(sorted({guess_category(r) for r in repos}))} 等方向，"
        "以下按今日热度与总星标排序整理。")
    trends = [t.strip() for t in (analysis.get("trends") or []) if isinstance(t, str) and t.strip()][:5]
    closing = (analysis.get("closing") or "").strip()

    generator = f"本地模型 `{model_name}` 生成" if model_name else "按 GitHub 元数据整理"
    lines = [f"# GitHub 高星项目日报 · {date}", "",
             f"> {generator} · 数据来源 GitHub Trending + Search API · "
             f"共收录 {len(repos)} 个项目 · 生成时间 {datetime.now().strftime('%H:%M')}", "",
             "## 一、今日概览", "", overview, ""]

    if trends:
        lines += ["## 二、趋势要点", ""] + [f"- {t}" for t in trends] + [""]

    lines += ["## 三、项目速览", "",
              "| # | 项目 | 语言 | 星标 | 今日 + | 分类 | 推荐 |",
              "|---|------|------|------|--------|------|------|"]
    for idx, r in enumerate(repos, 1):
        meta = items.get(r["full_name"], {})
        cat = meta.get("category") or guess_category(r)
        score = meta.get("score")
        score_txt = ("★" * max(1, min(5, int(score))) + "☆" * (5 - max(1, min(5, int(score))))) if score else "—"
        desc = (r.get("description") or "").replace("|", "\\|")
        name = f"[{r['full_name']}]({r.get('url') or 'https://github.com/' + r['full_name']})"
        lines.append(f"| {idx} | {name} | {r.get('language') or '—'} | {fmt_stars(r.get('stars'))} | "
                     f"+{r.get('growth') or 0} | {cat} | {score_txt} |")
    lines.append("")

    lines += ["## 四、精选解读", ""]
    for idx, r in enumerate(repos, 1):
        meta = items.get(r["full_name"], {})
        one = (meta.get("one_liner") or r.get("description") or "暂无描述").strip()
        cat = meta.get("category") or guess_category(r)
        insight = (meta.get("insight") or "").strip()
        audience = (meta.get("audience") or "").strip()
        lines.append(f"### {idx}. {r['full_name']} — {one}")
        lines.append("")
        lines.append(f"- **分类**：{cat}　**语言**：{r.get('language') or '未知'}　"
                     f"**星标**：{fmt_stars(r.get('stars'))}（今日 +{r.get('growth') or 0}）")
        if r.get("description"):
            lines.append(f"- **仓库简介**：{r['description']}")
        if insight:
            lines.append(f"- **技术看点**：{insight}")
        if audience:
            lines.append(f"- **适合人群**：{audience}")
        if r.get("topics"):
            lines.append(f"- **标签**：{'、'.join(r['topics'][:8])}")
        lines.append(f"- **地址**：{r.get('url') or 'https://github.com/' + r['full_name']}")
        lines.append("")

    lines += ["## 五、选型提醒", "",
              closing or "星标高不代表适配你的场景：引入前请确认许可证、维护活跃度与团队技术栈匹配度。", ""]

    if errors:
        lines += ["## 六、采集备注", "",
                  "本次采集过程中出现以下问题（已写入记忆库，后续自动规避）：", ""]
        for e in errors[:5]:
            lines.append(f"- `{e.get('phase')}`：{e.get('message')}")
        lines.append("")

    markdown = "\n".join(lines).strip() + "\n"
    summary = overview.replace("\n", " ")[:160]
    return markdown, summary


def run(trigger="manual"):
    if store.running_run("daily_report"):
        return {"ok": False, "message": "已有日报任务正在运行"}
    run_id = store.start_run("daily_report", trigger)
    errors = []
    try:
        s = store.all_settings()
        token = (s.get("github_token") or "").strip()
        max_repos = max(3, min(30, int(s.get("max_repos") or 12)))
        min_stars = int(s.get("min_stars") or 200)

        repos = github.collect(max_repos=max_repos, min_stars=min_stars, token=token, errors=errors)
        for e in errors:
            memory.add_error(e.get("phase", "github"), e.get("message", ""),
                             e.get("detail", ""), "", run_id)

        created, updated = store.upsert_repos(repos)
        markdown, summary, model_name = build_report(repos, errors)
        date = store.today()
        title = f"GitHub 高星项目日报 · {date}"
        report_id = store.save_report(date, title, markdown, summary, model_name, len(repos), run_id)

        md_path = os.path.join(store.REPORT_DIR, f"{date}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(markdown)

        stats = {"repos": len(repos), "created": created, "updated": updated,
                 "warnings": len(errors), "model": model_name}
        learned = {}
        try:
            import insight
            learned = insight.run(markdown, summary, repos, trigger)
            stats["learned"] = learned.get("learned", 0)
            stats["learned_skills"] = learned.get("skills", 0)
        except Exception as e:
            memory.add_error("self-learn", f"自我学习失败：{e}", "", "", run_id)
        try:
            import diskguard
            guard = diskguard.enforce()
            stats["used_gb"] = guard["used_gb"]
            if guard["actions"]:
                stats["cleanup"] = guard["actions"]
        except Exception as e:
            memory.add_error("diskguard", f"体积检查失败：{e}", "", "", run_id)
        store.finish_run(run_id, "done", f"收录 {len(repos)} 个项目", stats)
        memory.distill_run(run_id)
        return {"ok": True, "run_id": run_id, "report_id": report_id,
                "repos": len(repos), "message": f"已收录 {len(repos)} 个项目并生成日报"}
    except Exception as e:
        tb = traceback.format_exc()[:2000]
        memory.add_error("report", str(e), tb, "", run_id)
        store.finish_run(run_id, "failed", str(e)[:300], {"warnings": len(errors)})
        memory.distill_run(run_id)
        return {"ok": False, "run_id": run_id, "message": f"生成失败：{e}"}
