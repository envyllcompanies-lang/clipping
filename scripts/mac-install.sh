#!/bin/bash
# One-command install / update for running the whole clipping system 24/7 on a MacBook (Apple Silicon).
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/envyllcompanies-lang/clipping/refs/heads/claude/gta6-clipping-auto-post-afpoki/scripts/mac-install.sh)"
#
# Installs Homebrew, Python 3.11, ffmpeg, Postgres 16, tesseract and cloudflared; clones the repo to ~/clipping;
# creates .env (asks you to paste your secrets once); runs migrations; sets up a Cloudflare Tunnel for a public
# HTTPS address (OAuth callbacks + the public video links Instagram/Threads fetch); installs launchd agents for the
# worker (radar, recorder, chat, scoring, scheduler, publishers + h264_videotoolbox renderer), the dashboard, the
# tunnel and caffeinate, all starting at login and restarting if they crash. Safe to re-run: it updates and restarts.
set -euo pipefail

REPO="https://github.com/envyllcompanies-lang/clipping.git"
BRANCH="${CLIPPING_BRANCH:-claude/gta6-clipping-auto-post-afpoki}"
DIR="$HOME/clipping"
LA="$HOME/Library/LaunchAgents"
LABEL="com.envygta.clipping"
TTY=/dev/tty

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ask() { local prompt="$1" var; printf '%s' "$prompt" > "$TTY"; IFS= read -r var < "$TTY" || true; printf '%s' "$var"; }

[ "$(uname -s)" = "Darwin" ] || { echo "This installer is for macOS."; exit 1; }
UPDATE=0; [ -f "$LA/$LABEL.worker.plist" ] && UPDATE=1  # already installed: this run is an update, no questions

# ---------- 1. Homebrew + packages ----------
if ! command -v brew >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/brew ]; then
  say "Installing Homebrew (it will ask for your Mac password once)"
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" < "$TTY"
fi
eval "$(/opt/homebrew/bin/brew shellenv 2>/dev/null || /usr/local/bin/brew shellenv)"
BREW_PREFIX="$(brew --prefix)"

say "Installing Python 3.11, ffmpeg, Postgres 16, tesseract, cloudflared, git"
brew install python@3.11 ffmpeg postgresql@16 tesseract cloudflared git wget >/dev/null
brew services start postgresql@16 >/dev/null || true
PG_BIN="$BREW_PREFIX/opt/postgresql@16/bin"
for _ in $(seq 1 30); do "$PG_BIN/pg_isready" -q -h localhost && break; sleep 1; done
"$PG_BIN/createdb" -h localhost clipping 2>/dev/null || true

# ---------- 2. Code ----------
if [ -d "$DIR/.git" ]; then
  say "Updating ~/clipping"
  # The Mac never edits code, so match the branch exactly. reset --hard also replaces untracked files the
  # backtester wrote locally (eval/reports/...) that a new commit adds; .env, var/ and .venv are untouched.
  # Keep what the system learned and cached into config/games/*.yaml (Twitch ids, HUD profiles) across the reset.
  KEEP="$(mktemp -d)"; cp -p "$DIR"/config/games/*.yaml "$KEEP"/ 2>/dev/null || true
  git -C "$DIR" fetch -q origin "$BRANCH"
  git -C "$DIR" checkout -q -f -B "$BRANCH" "origin/$BRANCH"
  git -C "$DIR" reset -q --hard "origin/$BRANCH"
  cp -p "$KEEP"/*.yaml "$DIR"/config/games/ 2>/dev/null || true; rm -rf "$KEEP"
else
  say "Cloning the repo to ~/clipping"
  git clone -q --branch "$BRANCH" "$REPO" "$DIR"
fi
cd "$DIR"
mkdir -p var/logs var/data

say "Installing Python packages (first run downloads Whisper/torch, takes a few minutes)"
[ -x .venv/bin/python ] || "$BREW_PREFIX/bin/python3.11" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e ".[asr,audio]"

# ---------- 3. .env ----------
touch .env && chmod 600 .env
setkey() {  # setkey NAME VALUE  (replace or append, value kept verbatim)
  local k="$1" v="$2"
  python3 - "$k" "$v" <<'PY'
import re, sys, pathlib
k, v = sys.argv[1], sys.argv[2]
p = pathlib.Path(".env"); s = p.read_text() if p.exists() else ""
line = f"{k}={v}"
s = re.sub(rf"^{re.escape(k)}=.*$", lambda m: line, s, flags=re.M) if re.search(rf"^{re.escape(k)}=", s, re.M) else (s.rstrip("\n") + "\n" + line + "\n").lstrip("\n")
p.write_text(s)
PY
}
getkey() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }

if [ -z "$(getkey TWITCH_CLIENT_ID)" ]; then
  say "Paste your secrets block (NAME=value lines), then type END on its own line and press Return"
  while IFS= read -r line < "$TTY"; do
    [ "$line" = "END" ] && break
    case "$line" in *=*) k="${line%%=*}"; v="${line#*=}"; k="$(echo "$k" | tr -d '[:space:]')"; [ -n "$k" ] && setkey "$k" "$v";; esac
  done
fi
[ -n "$(getkey TOKEN_ENCRYPTION_KEY)" ] || setkey TOKEN_ENCRYPTION_KEY "$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
setkey DATABASE_URL "postgresql://$(whoami)@localhost:5432/clipping"
setkey CLIPPING_DATA_DIR "$DIR/var/data"
setkey CLIPPING_SELF_UPDATE 1   # relaunch worker/dashboard when code on disk changes (clipping/core/selfupdate.py)
setkey COOKIE_SECURE "1"
# Google Desktop OAuth client: loopback callback, finished by the dashboard on this Mac (connect from this Mac's browser)
setkey OAUTH_REDIRECT_YOUTUBE "http://127.0.0.1:8000/youtube/callback"

# ---------- 4. Public HTTPS address (Cloudflare Tunnel) ----------
HOST="$(getkey TUNNEL_HOSTNAME)"
if [ -z "$HOST" ] && [ ! -f var/.tunnel_asked ]; then
  HOST="$(ask $'\nPublic hostname for the dashboard on a domain managed by Cloudflare (e.g. clips.yourdomain.com).\nLeave empty to use a temporary quick tunnel for now: ')"
  touch var/.tunnel_asked
  [ -n "$HOST" ] && setkey TUNNEL_HOSTNAME "$HOST"
fi
if [ -n "$HOST" ]; then
  say "Setting up the named Cloudflare Tunnel for $HOST"
  [ -f "$HOME/.cloudflared/cert.pem" ] || { echo "A browser window opens: pick the domain for $HOST and authorize."; cloudflared tunnel login; }
  cloudflared tunnel list 2>/dev/null | grep -q " clipping " || cloudflared tunnel create clipping
  TID="$(cloudflared tunnel list 2>/dev/null | awk '$2=="clipping"{print $1}')"
  cloudflared tunnel route dns clipping "$HOST" 2>/dev/null || true
  mkdir -p "$HOME/.cloudflared"
  cat > "$HOME/.cloudflared/config.yml" <<YML
tunnel: $TID
credentials-file: $HOME/.cloudflared/$TID.json
ingress:
  - hostname: $HOST
    service: http://localhost:8000
  - service: http_status:404
YML
  TUNNEL_CMD="<string>$BREW_PREFIX/bin/cloudflared</string><string>tunnel</string><string>--config</string><string>$HOME/.cloudflared/config.yml</string><string>run</string><string>clipping</string>"
  setkey PUBLIC_BASE "https://$HOST"
  setkey PUBLIC_BASE_URL "https://$HOST/public"
else
  say "Using a temporary quick tunnel (address changes when it restarts; set TUNNEL_HOSTNAME later for a permanent one)"
  TUNNEL_CMD="<string>/bin/bash</string><string>$DIR/scripts/mac-tunnel.sh</string>"
  setkey PUBLIC_BASE "auto"
  setkey PUBLIC_BASE_URL "auto"
fi
setkey OAUTH_REDIRECT_TEMPLATE "{base}/{platform}/callback"

# ---------- 5. Database ----------
say "Running database migrations"
.venv/bin/clip db migrate >/dev/null

if ! .venv/bin/python -c "
from clipping.core import db
with db.connect() as c: import sys; sys.exit(0 if db.scalar(c, 'SELECT count(*) FROM app_user WHERE is_owner') else 1)" 2>/dev/null; then
  EMAIL="$(ask $'\nEmail for your dashboard login: ')"
  say "Creating your dashboard login (add the 2FA secret below to an authenticator app)"
  .venv/bin/clip dashboard create-owner --email "$EMAIL" < "$TTY"
fi

# ---------- 6. launchd agents ----------
say "Installing background services (start at login, restart if they crash)"
mkdir -p "$LA"
ENVBLOCK="<key>EnvironmentVariables</key><dict><key>PATH</key><string>$DIR/.venv/bin:$BREW_PREFIX/bin:/usr/bin:/bin:/usr/sbin:/sbin</string><key>PYTHONUNBUFFERED</key><string>1</string></dict>"
plist() {  # plist NAME "<string>arg</string>..."
  local name="$1" args="$2" f="$LA/$LABEL.$1.plist"
  cat > "$f" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL.$name</string>
  <key>ProgramArguments</key><array>$args</array>
  <key>WorkingDirectory</key><string>$DIR</string>
  $ENVBLOCK
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$DIR/var/logs/$name.log</string>
  <key>StandardErrorPath</key><string>$DIR/var/logs/$name.log</string>
</dict></plist>
PL
  launchctl bootout "gui/$(id -u)/$LABEL.$name" 2>/dev/null || true
  # bootout returns before the old job is gone; bootstrapping too early fails with "5: Input/output error"
  for _ in $(seq 40); do launchctl print "gui/$(id -u)/$LABEL.$name" >/dev/null 2>&1 || break; sleep 0.25; done
  launchctl bootstrap "gui/$(id -u)" "$f" 2>/dev/null || { sleep 3; launchctl bootstrap "gui/$(id -u)" "$f"; }
}
plist worker "<string>$DIR/.venv/bin/clip</string><string>worker</string><string>all</string>"
plist dashboard "<string>$DIR/.venv/bin/clip</string><string>dashboard</string><string>serve</string><string>--host</string><string>127.0.0.1</string><string>--port</string><string>8000</string>"
plist tunnel "$TUNNEL_CMD"
plist awake "<string>/usr/bin/caffeinate</string><string>-ims</string>"

if [ "$UPDATE" = 0 ] && [ ! -f var/.pmset_asked ]; then  # asked once; updates never stop here
  touch var/.pmset_asked
  if [ "$(ask $'\nAlso set the Mac to restart automatically after a power cut and never sleep on power? (needs your password) [Y/n]: ')" != "n" ]; then
    sudo pmset -c sleep 0 disksleep 0 autorestart 1 < "$TTY" || echo "Skipped. Run later: sudo pmset -c sleep 0 disksleep 0 autorestart 1"
  fi
fi

# ---------- 7. Done ----------
say "Waiting for the dashboard and the public address"
for _ in $(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:8000/healthz && break; sleep 2; done
for _ in $(seq 1 60); do
  BASE="$(.venv/bin/python -c 'from clipping.core import settings; print(settings.env("PUBLIC_BASE") or "")')"
  [ -n "$BASE" ] && curl -fsS -o /dev/null "$BASE/healthz" && break; sleep 3
done
echo
echo "Dashboard:      ${BASE:-'(public address not up yet: run ~/clipping/scripts/mac-status.sh)'}"
echo "Local:          http://127.0.0.1:8000"
echo
echo "Register these callback URLs in each developer console:"
for p in facebook threads tiktok snapchat; do echo "  $p:  ${BASE}/$p/callback"; done
echo "  youtube:   (Desktop client: nothing to register; connect it from this Mac's browser)"
echo
echo "Connect accounts from this Mac (no login needed on http://127.0.0.1:8000):"
for p in youtube facebook instagram threads tiktok snapchat; do echo "  http://127.0.0.1:8000/connect/$p"; done
echo
echo "Check it's running:  ~/clipping/scripts/mac-status.sh"
echo "Keep the lid OPEN (macOS sleeps on lid close even with caffeinate) and the charger plugged in."
