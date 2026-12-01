"""自我学习：日报生成后判断是否带来可复用技能/知识，值得就自动写入记忆与动态技能。"""
import json
import re

import llm
import memory
import store

SYSTEM = """你是 Agent 的知识蒸馏器。输入是本地模型当天对 GitHub 高星项目的分析。
请判断其中是否包含可直接复用的技能或结论，用于提升之后做开发、排障、选型的效率与安全性。
只输出一个 JSON 对象：
{"learn": true/false, "reason": "一句话", "skills": [{"name": "...", "trigger": "...", "steps": "..."}], "facts": ["..."]}
规则：
1. 泛泛而谈（如“要多学习”“注意安全”）一律丢弃；facts 必须是具体技术结论、选型建议或安全注意点。
2. skills 必须能指导具体操作，steps 至少包含 2 个动作；最多 2 条，name 不超过 16 字。
3. facts 最多 4 条，每条不超过 120 字。
4. 没有可复用内容时 learn=false，skills 与 facts 都为空数组。"""

KEEP_SKILLS = 8


def _dynamic():
    try:
        items = json.loads(store.get_setting("agent_skills") or "[]")
    except Exception:
        items = []
    return [i for i in items if isinstance(i, dict) and i.get("name")]


def run(markdown, summary, repos, trigger="daily"):
    if str(store.get_setting("self_learn") or "1") == "0":
        return {"skipped": "self_learn_off"}
    if not repos:
        return {"skipped": "no_repos"}

    brief = [{"full_name": r.get("full_name"), "language": r.get("language"),
              "stars": r.get("stars"), "growth": r.get("growth"),
              "description": (r.get("description") or "")[:160]} for r in repos[:12]]
    user = (f"今日项目（{len(repos)} 个）：\n" + json.dumps(brief, ensure_ascii=False)
            + "\n\n日报摘要：\n" + (summary or "")[:600]
            + "\n\n日报正文（节选）：\n" + (markdown or "")[:4000])
    try:
        resp = llm.chat([{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": user}],
                        temperature=0.2, num_predict=800, timeout=300)
        data = llm.extract_json(resp.get("content") or "")
    except Exception as e:
        memory.add_error("self-learn", f"自我学习失败：{e}", "", "", None)
        return {"ok": False, "error": str(e)}
    if not isinstance(data, dict) or not data.get("learn"):
        return {"ok": True, "learned": 0, "skills": 0}

    existing = set()
    for m in store.list_memories(200) or []:
        existing.add(str(m["content"])[:80])

    facts = 0
    for f in (data.get("facts") or [])[:4]:
        text = re.sub(r"\s+", " ", str(f)).strip()[:200]
        if len(text) < 10 or text[:80] in existing:
            continue
        memory.add_memory("[知识] " + text, kind="knowledge", source="self-learn")
        existing.add(text[:80])
        facts += 1

    dyn = _dynamic()
    names = {i["name"] for i in dyn}
    added = 0
    for s in (data.get("skills") or [])[:2]:
        if not isinstance(s, dict):
            continue
        name = re.sub(r"\s+", "", str(s.get("name") or ""))[:16]
        steps = str(s.get("steps") or "").strip()[:220]
        trig = str(s.get("trigger") or "").strip()[:60]
        if not name or len(steps) < 12 or name in names:
            continue
        dyn.append({"name": name, "trigger": trig, "steps": steps,
                    "learned": store.now(), "from": trigger})
        names.add(name)
        added += 1
    store.set_setting("agent_skills",
                      json.dumps(dyn[-KEEP_SKILLS:], ensure_ascii=False))
    return {"ok": True, "learned": facts, "skills": added,
            "total_skills": len(dyn[-KEEP_SKILLS:])}
