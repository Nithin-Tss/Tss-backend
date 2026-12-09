# Tss-backend
# for backend installation
# brew install python
# python3 -m venv .venv
# source .venv/bin/activate
# pip install -r requirements.txt

# running celery locally on macOS
# the default "prefork" pool crashes on macOS (Python uses "spawn", not "fork",
# so task registration doesn't reach the spawned child) - always pass --pool=solo
# celery -A config worker -l info --pool=solo
