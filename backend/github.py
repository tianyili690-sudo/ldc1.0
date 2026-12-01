"""GitHub 数据采集：Trending 页面 + 搜索 API，支持代理回退与 Token。"""
import html as html_mod
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import store

API = "https://api.github.com"
TRENDING_URL = "https://github.com/trending?since=daily"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) trae-github-agent/1.0"

_PROXY_OK = {"proxy": None, "tried": False}


class GithubError(RuntimeError):
    def __init__(self, message, code=0, detail="", headers=None):
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.headers = headers or {}


def _registry_proxy():
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if enable and server:
            if "=" in server:
                for part in server.split(";"):
                    if part.startswith("https="):
                        return "http://" + part.split("=", 1)[1]
            return "http://" + server
    except Exception:
        pass
    return ""


def _proxy_candidates():
    cands = []
    for v in (store.get_setting("http_proxy") or "",
              os.environ.get("HTTPS_PROXY", ""), os.environ.get("https_proxy", ""),
              _registry_proxy()):
        v = (v or "").strip()
        if v and v not in cands:
            if not v.startswith("http"):
                v = "http://" + v
            cands.append(v)
    return cands


def _open(url, headers=None, timeout=30):
    """先直连，失败后依次尝试本地代理；记住可用代理，失效时重新探测。"""
    hdrs = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    hdrs.update(headers or {})
    if _PROXY_OK["tried"]:
        plan = [_PROXY_OK["proxy"]]
    else:
        plan = [None] + _proxy_candidates()
    for _round in range(2):
        last = None
        for proxy in plan:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else urllib.request.ProxyHandler({})
            opener = urllib.request.build_opener(handler)
            try:
                req = urllib.request.Request(url, headers=hdrs)
                resp = opener.open(req, timeout=timeout)
                body = resp.read().decode("utf-8", "replace")
                _PROXY_OK.update(proxy=proxy, tried=True)
                return body, dict(resp.headers), resp.status
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                hdrs2 = dict(e.headers or {})
                if e.code in (401, 403, 404, 422):
                    raise GithubError(f"GitHub 返回 HTTP {e.code}", e.code, body[:400], hdrs2)
                last = GithubError(f"GitHub 返回 HTTP {e.code}", e.code, body[:400], hdrs2)
            except Exception as e:
                last = e
        if _PROXY_OK["tried"]:
            _PROXY_OK.update(proxy=None, tried=False)
            plan = [None] + _proxy_candidates()
            continue
        break
    if isinstance(last, GithubError):
        raise last
    raise GithubError(f"GitHub 连接失败：{last if last else '未知错误'}")


def _headers(token):
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def auth_status(token):
    body, headers, _ = _open(API + "/rate_limit", _headers(token))
    data = json.loads(body)
    core = (data.get("resources") or {}).get("core") or {}
    search = (data.get("resources") or {}).get("search") or {}
    return {
        "ok": True,
        "authenticated": bool(token),
        "login_user": headers.get("X-GitHub-User") or "",
        "core_limit": core.get("limit"),
        "core_remaining": core.get("remaining"),
        "search_limit": search.get("limit"),
        "search_remaining": search.get("remaining"),
        "reset": core.get("reset"),
    }


def _search_repos(token, query, per_page, sort="stars"):
    import urllib.parse
    url = f"{API}/search/repositories?q={urllib.parse.quote(query)}&sort={sort}&order=desc&per_page={per_page}"
    body, headers, _ = _open(url, _headers(token))
    data = json.loads(body)
    items = []
    for it in data.get("items", []):
        items.append(_map_api_repo(it))
    return items, headers


def _map_api_repo(it):
    return {
        "full_name": it.get("full_name"),
        "owner": (it.get("owner") or {}).get("login"),
        "name": it.get("name"),
        "url": it.get("html_url"),
        "description": it.get("description") or "",
        "language": it.get("language") or "",
        "stars": it.get("stargazers_count") or 0,
        "forks": it.get("forks_count") or 0,
        "topics": it.get("topics") or [],
        "created_at": it.get("created_at"),
        "pushed_at": it.get("pushed_at"),
        "growth": 0,
        "source": "api",
    }


def _clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return html_mod.unescape(text).strip()


def fetch_trending(limit=15):
    body, _, _ = _open(TRENDING_URL, {"Accept": "text/html"})
    blocks = body.split('<article class="Box-row">')[1:]
    repos = []
    for block in blocks:
        h2 = block.find("<h2")
        head = block[h2:] if h2 != -1 else block
        m = re.search(r'href="/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)"', head)
        if not m:
            continue
        owner, name = m.group(1), m.group(2)
        if owner.lower() in ("sponsors", "login", "signup", "topics"):
            continue
        full = f"{owner}/{name}"
        stars = 0
        sm = re.search(r'stargazers"[\s\S]{0,1500}?</svg>\s*([\d,]+)', block)
        if sm:
            stars = int(sm.group(1).replace(",", ""))
        forks = 0
        fm = re.search(r'/forks"[\s\S]{0,1500}?</svg>\s*([\d,]+)', block)
        if fm:
            forks = int(fm.group(1).replace(",", ""))
        dm = re.search(r'<p class="[^"]*my-1[^"]*">\s*([\s\S]*?)</p>', block)
        desc = _clean(dm.group(1)) if dm else ""
        lm = re.search(r'itemprop="programmingLanguage">([^<]+)<', block)
        lang = _clean(lm.group(1)) if lm else ""
        gm = re.search(r"([\d,]+)\s+stars\s+today", block)
        growth = int(gm.group(1).replace(",", "")) if gm else 0
        repos.append({
            "full_name": full, "owner": owner, "name": name,
            "url": f"https://github.com/{full}", "description": desc,
            "language": lang, "stars": stars, "forks": forks,
            "topics": [], "created_at": None, "pushed_at": None,
            "growth": growth, "source": "trending",
        })
        if len(repos) >= limit:
            break
    return repos


def enrich(repo, token):
    """用 API 补齐 trending 项目的 topics / 创建时间等元信息。"""
    try:
        body, _, _ = _open(API + "/repos/" + repo["full_name"], _headers(token))
        it = json.loads(body)
        repo.update({
            "description": repo.get("description") or (it.get("description") or ""),
            "language": repo.get("language") or (it.get("language") or ""),
            "topics": it.get("topics") or [],
            "created_at": it.get("created_at"),
            "pushed_at": it.get("pushed_at"),
            "stars": repo.get("stars") or it.get("stargazers_count") or 0,
            "forks": repo.get("forks") or it.get("forks_count") or 0,
        })
        return True
    except Exception:
        return False


def collect(max_repos=12, min_stars=200, days=7, token="", errors=None):
    """采集当日高星项目：Trending 为主，搜索 API 补充。"""
    errors = errors if errors is not None else []
    repos = []
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    # 1) 今日 Trending（含今日新增 star 数）
    try:
        trending = fetch_trending(limit=max_repos)
        repos.extend(trending)
    except Exception as e:
        errors.append({"phase": "github-trending", "message": str(e)[:300]})

    # 2) 新晋高星仓库（API 搜索）
    try:
        items, headers = _search_repos(token, f"created:>{since} stars:>={min_stars}", max_repos, "stars")
        known = {r["full_name"] for r in repos}
        for it in items:
            if it["full_name"] not in known:
                repos.append(it)
    except GithubError as e:
        if e.code == 403:
            remain = e.headers.get("X-RateLimit-Remaining", "?")
            errors.append({"phase": "github-search",
                           "message": f"搜索 API 被限流（剩余 {remain}），已降级为 Trending 页面",
                           "detail": e.detail})
        else:
            errors.append({"phase": "github-search", "message": str(e)[:300], "detail": e.detail})
    except Exception as e:
        errors.append({"phase": "github-search", "message": str(e)[:300]})

    # 3) 去重 + 截断
    seen, uniq = set(), []
    for r in repos:
        if not r.get("full_name") or r["full_name"] in seen:
            continue
        seen.add(r["full_name"])
        uniq.append(r)
    uniq.sort(key=lambda r: (r.get("growth") or 0, r.get("stars") or 0), reverse=True)
    uniq = uniq[:max_repos]

    # 4) 有 Token 时补齐元信息（避免额外限流）
    if token:
        for r in uniq:
            if not r.get("topics") or not r.get("created_at"):
                enrich(r, token)

    if not uniq:
        raise GithubError("未能采集到任何项目（Trending 与搜索 API 均失败）")
    return uniq
