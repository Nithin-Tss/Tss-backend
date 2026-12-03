"""
Theme preparation cache.

A theme is brought up to date (_prepare) once per state of its files and settings, not on every
request. The state is read in one cheap query; any save of a file or of the theme's settings
changes it, so the next request prepares again. A new deploy starts with an empty cache, so starter
upgrades still run, and the short lifetime bounds how long another worker's edit (or a write that
skips updated_at) can go unseen.
"""
import time

from django.db.models import Count, Max, Sum

_CACHE_TTL = 60
_CACHE_MAX = 256
_prepared = {}
_files_cache = {}


def _files_state(theme):
    """(file count, newest save, total size) of a theme's files: changes whenever one is added, saved or removed."""
    row = theme.files.aggregate(n=Count("pk"), newest=Max("updated_at"), size=Sum("file_size"))
    return (row["n"], row["newest"], row["size"])


def _remember(cache, key, value):
    if len(cache) >= _CACHE_MAX:
        cache.pop(next(iter(cache)), None)
    cache[key] = (time.monotonic(), value)


def _recall(cache, key):
    hit = cache.get(key)
    if hit is None or time.monotonic() - hit[0] > _CACHE_TTL:
        return None
    return hit[1]


def clear_theme_caches():
    """Forget what was prepared and loaded (tests, and after changes made behind the ORM's back)."""
    _prepared.clear()
    _files_cache.clear()
