#!/usr/bin/env bash
# Double-click on macOS to install & open the GoldCage Server visual control panel
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
"$SCRIPT_DIR/build-remote-app.sh" --name "GoldCage Server"
open -a "/Applications/GoldCage Server.app"
