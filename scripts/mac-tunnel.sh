#!/bin/bash
# Temporary Cloudflare quick tunnel for the dashboard (no account or domain needed). Its https://*.trycloudflare.com
# address changes every time it starts; this wrapper writes the current one to var/public_url, which PUBLIC_BASE=auto
# follows. OAuth callbacks registered with the platforms must be updated when it changes, so use a named tunnel
# (TUNNEL_HOSTNAME, re-run the installer) for anything permanent.
cd "$(dirname "$0")/.." || exit 1
mkdir -p var
cloudflared tunnel --no-autoupdate --url http://localhost:8000 2>&1 | while IFS= read -r line; do
  echo "$line"
  url="$(echo "$line" | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | head -1)"
  case "$line" in  # Cloudflare dropped this quick tunnel: stop retrying it; launchd restarts us with a new one
    *"Tunnel not found"*) pkill -f "cloudflared tunnel --no-autoupdate --url" ;;
  esac
  if [ -n "$url" ]; then
    echo "$url" > var/public_url
    echo "public address: $url"
  fi
done
