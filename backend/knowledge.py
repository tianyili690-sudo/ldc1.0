"""本地知识检索：在项目库、历史日报、记忆和错误日志中做关键词混合检索。"""
import re

import store


def _clean(text, limit=180):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit]


def _snippet(text, keyword, width=120):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    idx = text.lower().find(str(keyword).lower())
    if idx < 0:
        return text[:width]
    start = max(0, idx - width // 3)
    tail = text[start:start + width]
    return ("…" if start else "") + tail + ("…" if len(text) > start + width else "")


def search(query, limit=8):
    q = str(query or "").strip()
    if not q:
        return {"query": q, "count": 0, "items": []}
    limit = max(1, min(20, int(limit or 8)))
    like = "%" + q.replace("%", "").replace("_", "") + "%"
    items = []

    for r in store.q("SELECT full_name, description, language, stars, growth, url FROM repos "
                     "WHERE full_name LIKE ? OR COALESCE(description,'') LIKE ? "
                     "ORDER BY stars DESC LIMIT ?", (like, like, limit)):
        items.append({"source": "项目库", "title": r["full_name"],
                      "detail": _clean(f"{r['description'] or ''}（{r['language'] or '未知'} · ★{r['stars']}）"),
                      "ref": r["url"]})

    for r in store.q("SELECT date, title, summary, markdown FROM reports "
                     "WHERE title LIKE ? OR COALESCE(summary,'') LIKE ? OR markdown LIKE ? "
                     "ORDER BY id DESC LIMIT ?", (like, like, like, 3)):
        items.append({"source": "日报", "title": r["title"],
                      "detail": _snippet(r["summary"] or r["markdown"], q),
                      "ref": f"reports/{r['date']}.md"})

    for r in store.q("SELECT kind, content, ts FROM memories WHERE content LIKE ? "
                     "ORDER BY id DESC LIMIT ?", (like, 4)):
        items.append({"source": "记忆", "title": r["kind"] or "记忆",
                      "detail": _clean(r["content"], 220), "ref": r["ts"]})

    for r in store.q("SELECT phase, message, ts FROM errors WHERE message LIKE ? "
                     "OR COALESCE(detail,'') LIKE ? ORDER BY id DESC LIMIT ?",
                     (like, like, 2)):
        items.append({"source": "错误", "title": r["phase"],
                      "detail": _clean(r["message"], 220), "ref": r["ts"]})

    return {"query": q, "count": len(items[:limit]), "items": items[:limit]}
