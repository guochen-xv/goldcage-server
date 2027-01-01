#!/usr/bin/env bash
# Optional helper: install extra AI coding apps inside a running GoldCage desktop container
# Includes:
# - ChatGPT Desktop + bundled `codex` CLI
# - Google Antigravity App + `agy` CLI
# - Orca IDE (`orca-ide`)
# - Meta official Muse Code CLI (`muse`) + desktop shortcuts
# - Symlinks all CLIs into /usr/local/bin so GUI apps (Orca, etc.) detect them on PATH
# - Restores Google Chrome as default browser (ChatGPT .deb overrides http/https handlers)
# - Syncs ~/.claude/CLAUDE.md to ~/.codex/AGENTS.md and ~/.gemini/GEMINI.md
#
# Usage (run on host):
#   ./server/scripts/install-extra-apps.sh <desktop-container-name>

set -euo pipefail
CONTAINER="${1:?Usage: $0 <desktop-container-name>}"

docker exec -u root "$CONTAINER" bash -c '
  set -euo pipefail
  ARCH="$(dpkg --print-architecture)"
  echo "Detected container arch: $ARCH"

  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq curl gnupg ca-certificates apt-transport-https

  # 1. Node.js 22 (optional useful runtime)
  if ! command -v node >/dev/null 2>&1; then
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
    apt-get install -y -qq nodejs
  fi

  # 2. ChatGPT Desktop (bundles codex CLI at /usr/lib/chatgpt/resources/codex)
  if ! dpkg -s chatgpt >/dev/null 2>&1; then
    curl -fsSL "https://persistent.oaistatic.com/sidekick/public/chatgpt-linux-${ARCH}.deb" -o /tmp/chatgpt.deb
    apt-get install -y -qq /tmp/chatgpt.deb || apt-get install -f -y -qq
    rm -f /tmp/chatgpt.deb
  fi
  [ -x /usr/lib/chatgpt/resources/codex ] && ln -sf /usr/lib/chatgpt/resources/codex /usr/local/bin/codex

  # 3. Google Antigravity App + agy CLI
  if ! dpkg -s antigravity >/dev/null 2>&1; then
    mkdir -p /etc/apt/keyrings
    curl -fsSL https://us-central1-apt.pkg.dev/doc/repo-signing-key.gpg | gpg --dearmor -o /etc/apt/keyrings/antigravity-repo-key.gpg
    echo "deb [signed-by=/etc/apt/keyrings/antigravity-repo-key.gpg] https://us-central1-apt.pkg.dev/projects/antigravity-auto-updater-dev/ antigravity-debian main" \
      > /etc/apt/sources.list.d/antigravity.list
    apt-get update -qq
    apt-get install -y -qq antigravity
  fi
  for p in /usr/bin/agy /usr/share/antigravity/bin/agy; do
    [ -x "$p" ] && ln -sf "$p" /usr/local/bin/agy && break
  done

  # 4. Orca IDE
  if ! command -v orca-ide >/dev/null 2>&1; then
    ORCA_ARCH="$( [ "$ARCH" = "arm64" ] && echo arm64 || echo amd64 )"
    curl -fsSL "https://orca.dev/download/linux-${ORCA_ARCH}.deb" -o /tmp/orca.deb || true
    if [ -s /tmp/orca.deb ]; then
      apt-get install -y -qq /tmp/orca.deb || apt-get install -f -y -qq
      rm -f /tmp/orca.deb
    fi
  fi

  # 5. Symlink Claude Code CLI into /usr/local/bin for GUI apps
  [ -x /config/.local/bin/claude ] && ln -sf /config/.local/bin/claude /usr/local/bin/claude

  # 6. Restore Google Chrome as default browser & enable smooth scrolling / GPU rasterization
  for f in /config/.local/share/applications/*.desktop /config/Desktop/*.desktop; do
    if [ -f "$f" ] && grep -q -- "--no-sandbox" "$f" && ! grep -q -- "--enable-smooth-scrolling" "$f"; then
      sed -i "s|--no-sandbox|--no-sandbox --enable-smooth-scrolling --enable-gpu-rasterization|g" "$f"
    fi
  done
  mkdir -p /config/.config/xfce4 /config/.local/share/applications /config/.local/share/xfce4/helpers
  cat > /config/.config/mimeapps.list <<EOF
[Default Applications]
x-scheme-handler/http=google-chrome.desktop
x-scheme-handler/https=google-chrome.desktop
x-scheme-handler/about=google-chrome.desktop
x-scheme-handler/unknown=google-chrome.desktop
text/html=google-chrome.desktop
application/xhtml+xml=google-chrome.desktop
EOF
  cp /config/.config/mimeapps.list /config/.local/share/applications/mimeapps.list
  cat > /config/.local/share/xfce4/helpers/google-chrome.desktop <<EOF
[Desktop Entry]
Version=1.0
Encoding=UTF-8
Icon=google-chrome
Name=Google Chrome
NoDisplay=true
StartupNotify=false
Terminal=false
Type=X-XFCE-Helper
X-XFCE-Binaries=google-chrome-stable;google-chrome;
X-XFCE-Category=WebBrowser
X-XFCE-Commands=/usr/bin/google-chrome-stable --no-sandbox --enable-smooth-scrolling --enable-gpu-rasterization --lang=en-US --force-webrtc-ip-handling-policy=disable_non_proxied_udp --force-device-scale-factor=2 --password-store=basic
X-XFCE-CommandsWithParameter=/usr/bin/google-chrome-stable --no-sandbox --enable-smooth-scrolling --enable-gpu-rasterization --lang=en-US --force-webrtc-ip-handling-policy=disable_non_proxied_udp --force-device-scale-factor=2 --password-store=basic "%s"
EOF
  cp /config/.local/share/xfce4/helpers/google-chrome.desktop /config/.local/share/xfce4/helpers/custom-WebBrowser.desktop
  printf "WebBrowser=google-chrome\n" > /config/.config/xfce4/helpers.rc
  chown -R abc:abc /config/.config/mimeapps.list /config/.local/share/applications/mimeapps.list /config/.local/share/xfce4 /config/.config/xfce4/helpers.rc
' </dev/null

# 7. Meta official Muse Code CLI (installed as abc user)
docker exec -u abc -e HOME=/config "$CONTAINER" bash -c '
  set -euo pipefail
  if [ ! -x /config/.local/bin/muse ]; then
    curl -fsSL https://dev.meta.ai/install.sh | bash
  fi
  if [ -f /config/.claude/CLAUDE.md ]; then
    mkdir -p /config/.codex /config/.gemini
    cp /config/.claude/CLAUDE.md /config/.codex/AGENTS.md
    cp /config/.claude/CLAUDE.md /config/.gemini/GEMINI.md
  fi
' </dev/null

docker exec -u root "$CONTAINER" ln -sf /config/.local/bin/muse /usr/local/bin/muse </dev/null
echo "✓ Extra AI tools installed & PATH/browser configured."
