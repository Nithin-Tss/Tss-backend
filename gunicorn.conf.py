"""
Gunicorn settings, loaded automatically from the project root.

The code editor / customizer live-sync keeps a Server-Sent Events stream open per
browser tab (apps/themes/views/theme_admin.py ThemeEventsView). Its event bus
(apps/themes/section_sync.py EventBus) runs on Redis pub/sub when REDIS_URL is set,
so events reach every worker and the web tier can scale horizontally; without
REDIS_URL it falls back to this process's own memory, so only ONE worker sees them.
Many threads regardless (a stream parks a thread, not the whole server) - with the
default sync worker a single open stream blocked every other request, including
sign-in, until it hit WORKER TIMEOUT.
"""
import os

worker_class = "gthread"
workers = int(os.getenv("WEB_CONCURRENCY", "4" if os.getenv("REDIS_URL") else "1"))
threads = int(os.getenv("GUNICORN_THREADS", "32"))
# Longer than the 55s stream plus slow cold queries; threads keep the heartbeat alive
timeout = int(os.getenv("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
