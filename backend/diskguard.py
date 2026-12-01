"""项目体积守卫：整个项目目录不超过上限（默认 50GB），超限自动清理可再生内容。"""
import os
import shutil
import time

import store

DEFAULT_LIMIT_GB = 50
_cache = {"ts": 0, "data": None}


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _prune_shots(keep=300):
    if not os.path.isdir(store.SHOT_DIR):
        return 0
    files = []
    for name in os.listdir(store.SHOT_DIR):
        p = os.path.join(store.SHOT_DIR, name)
        if os.path.isfile(p):
            files.append((os.path.getmtime(p), p))
    files.sort()
    removed = 0
    for _ts, p in files[:-keep]:
        try:
            os.remove(p)
            removed += 1
        except OSError:
            pass
    return removed


def _prune_win_unpacked():
    target = os.path.join(store.CODE_DIR, "dist", "win-unpacked")
    if os.path.isdir(target):
        shutil.rmtree(target, ignore_errors=True)
        return True
    return False


def enforce():
    limit_gb = float(store.get_setting("max_project_gb") or DEFAULT_LIMIT_GB)
    used = dir_size(store.BASE_DIR)
    over = used > limit_gb * 1024 ** 3
    actions = []
    if over:
        removed = _prune_shots()
        if removed:
            actions.append(f"清理旧截图 {removed} 张")
        if _prune_win_unpacked():
            actions.append("清理 dist/win-unpacked 构建缓存")
        used = dir_size(store.BASE_DIR)
        over = used > limit_gb * 1024 ** 3
        if over:
            actions.append("仍超出上限：请清理 node_modules/build 或调高 max_project_gb")
    data = {"limit_gb": limit_gb, "used_gb": round(used / 1024 ** 3, 2),
            "over": over, "actions": actions, "checked_at": store.now()}
    _cache.update(ts=time.time(), data=data)
    return data


def status(max_age=600):
    if not _cache["data"] or time.time() - _cache["ts"] > max_age:
        return enforce()
    return _cache["data"]
