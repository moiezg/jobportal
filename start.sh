#!/usr/bin/env bash
# One command to set up and run the portal locally. Safe to run every time:
#   ./start.sh                     first run: venv, packages, .env, password, data import, tests, start
#   ./start.sh path/to/data.json   import a specific userdata export (only into a fresh database)
#   ./start.sh --skip-tests        start faster        ./start.sh --no-run   set up only, don't start
# Non-interactive: APP_PASSWORD=... ./start.sh   (used only when .env has no password yet)
set -euo pipefail
cd "$(dirname "$0")"

RUN=1; TESTS=1; DATA=""; PORT="${PORT:-8000}"
for arg in "$@"; do
  case "$arg" in
    --no-run) RUN=0 ;;
    --skip-tests) TESTS=0 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *.json) DATA="$arg" ;;
    *) echo "Unknown option: $arg (see ./start.sh --help)"; exit 2 ;;
  esac
done

say() { printf '\n==> %s\n' "$1"; }

# 1. Python 3.12+
PY=""
for c in python3.14 python3.13 python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then echo "Python 3.12 or newer is needed: brew install python@3.12"; exit 1; fi

# 2. venv + packages (reinstalled only when the requirements files change)
if [ ! -x .venv/bin/python ]; then say "Creating the virtual environment (.venv) with $PY"; "$PY" -m venv .venv; fi
REQ_HASH="$(cat requirements.txt requirements-dev.txt | shasum | cut -d' ' -f1)"
if [ "$(cat .venv/.requirements-hash 2>/dev/null || true)" != "$REQ_HASH" ]; then
  say "Installing packages (first run takes a minute)"
  .venv/bin/python -m pip install -q --upgrade pip
  .venv/bin/python -m pip install -q -r requirements-dev.txt
  echo "$REQ_HASH" > .venv/.requirements-hash
fi

# 3. .env: create it, fill a strong SECRET_KEY and local-only cookie setting if missing
if [ ! -f .env ]; then say "Creating .env from .env.example"; cp .env.example .env; chmod 600 .env; fi
.venv/bin/python - <<'EOF'
import re, secrets
path = ".env"
text = open(path).read()
def get(key):
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip() if m else None
def put(key, value):
    global text
    if get(key) is None:
        text += ("" if text.endswith("\n") else "\n") + f"{key}={value}\n"
    else:
        text = re.sub(rf"^{key}=.*$", f"{key}={value}", text, count=1, flags=re.M)
if len(get("SECRET_KEY") or "") < 32:
    put("SECRET_KEY", secrets.token_urlsafe(48)); print("    generated SECRET_KEY")
if get("COOKIE_SECURE") != "0":
    put("COOKIE_SECURE", "0"); print("    COOKIE_SECURE=0 (plain http on this laptop; use 1 behind HTTPS)")
open(path, "w").write(text)
EOF

# 4. Login password (asked once, hidden; stored only in .env)
CURRENT_PW="$(grep -E '^APP_PASSWORD=' .env | head -1 | cut -d= -f2- || true)"
if [ "${#CURRENT_PW}" -lt 12 ]; then
  NEW_PW="${APP_PASSWORD:-}"
  while [ "${#NEW_PW}" -lt 12 ]; do
    printf '\nChoose the portal login password (12+ characters, hidden): '; read -rs NEW_PW; echo
    printf 'Type it again: '; read -rs AGAIN; echo
    if [ "$NEW_PW" != "$AGAIN" ]; then echo "They don't match, try again."; NEW_PW=""; continue; fi
    [ "${#NEW_PW}" -lt 12 ] && echo "Too short: at least 12 characters."
  done
  APP_PW="$NEW_PW" .venv/bin/python - <<'EOF'
import os, re
path, pw = ".env", os.environ["APP_PW"]
text = open(path).read()
if re.search(r"^APP_PASSWORD=", text, re.M):
    text = re.sub(r"^APP_PASSWORD=.*$", lambda m: f"APP_PASSWORD={pw}", text, count=1, flags=re.M)
else:
    text += f"\nAPP_PASSWORD={pw}\n"
open(path, "w").write(text)
EOF
  echo "    password saved in .env"
fi

# 5. Load settings
set -a; . ./.env; set +a
DATA_DIR="${DATA_DIR:-./data}"

# 6. First run: import your exported data into a fresh database
if [ -z "$DATA" ]; then
  DATA="$(ls -t ../data/userdata-*.json 2>/dev/null | head -1 || true)"
fi
if [ ! -f "$DATA_DIR/portal.db" ] && [ -n "$DATA" ] && [ -f "$DATA" ]; then
  say "Importing your data from $DATA"
  .venv/bin/python -m app.userdata import "$DATA"
fi

# 7. Tests
if [ "$TESTS" = 1 ]; then
  say "Running the tests"
  .venv/bin/python -m pytest -q
fi

# 8. Chrome / Chromium for PDFs
if ! .venv/bin/python -c "import sys; from app.pdfgen import find_chrome; sys.exit(0 if find_chrome() else 1)"; then
  echo "    Note: Google Chrome not found, so PDF downloads won't work (brew install --cask google-chrome)."
fi

[ "$RUN" = 1 ] || { say "Setup done. Start the portal with ./start.sh"; exit 0; }

# 9. Start and open the browser
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use (is the portal already running?). Try: PORT=8001 ./start.sh"; exit 1
fi
say "Starting the portal on http://localhost:$PORT  (Ctrl+C to stop)"
( sleep 2; command -v open >/dev/null && open "http://localhost:$PORT" ) >/dev/null 2>&1 &
exec .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port "$PORT"
