#!/bin/bash
# One-time setup for the browser poster (TikTok web posting + YouTube Private-to-Public), no Claude credits.
cd "$HOME/clipping" || { echo "Can't find ~/clipping"; read -n1; exit 1; }
echo "1/3  Installing Playwright..."
.venv/bin/pip install --quiet playwright || { echo "Install failed (see above)."; read -n1 -r -p "Press any key to close"; exit 1; }
if [ ! -d "/Applications/Google Chrome.app" ]; then
  echo "     Chrome not found, installing Playwright's browser..."
  .venv/bin/playwright install chromium
fi
echo
echo "2/3  A browser window is opening. Sign in on every tab: TikTok, YouTube Studio (EnvyGTA), Facebook,"
echo "     Instagram (envy_gta) and Threads (envy_gta). Then CLOSE that browser window to continue."
.venv/bin/clip browser login
echo
echo "3/3  Test pass (flips Private YouTube uploads, posts anything queued for TikTok, Facebook, Instagram, Threads)..."
.venv/bin/clip browser run
echo
echo "All set. The worker now does this on its own. You can close this window."
read -n1 -r -p "Press any key to close"
