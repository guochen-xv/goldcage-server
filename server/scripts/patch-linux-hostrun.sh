#!/usr/bin/env bash
# Patch GoldCage hostrun & box-hostrun-setup for Ubuntu/Debian Linux hosts:
# 1. Support custom host sshd port (e.g. non-22 port)
# 2. Install user-local Ubuntu static zsh (~/.local/bin/zsh) without sudo when host lacks zsh
# 3. Fix GNU/Linux `stat -f %z` bug in hostrun's `file_size()` (try `stat -c %s` first)
# 4. Preserve host user's full login bash PATH (conda/cuda/tmux) in ~/.zshenv
#
# Usage (run on the Linux host):
#   ./server/scripts/patch-linux-hostrun.sh --container goldcage-desktop-1 --ssh-port 22

set -euo pipefail

CONTAINER=""
SSH_PORT="22"
VM_NAME="$(hostname -s)"
HOST_USER="$(whoami)"
EXTRA_MAPS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --container) CONTAINER="$2"; shift 2 ;;
    --ssh-port)  SSH_PORT="$2"; shift 2 ;;
    --vm-name)   VM_NAME="$2"; shift 2 ;;
    --map)       EXTRA_MAPS+=("--map" "$2"); shift 2 ;;
    -h|--help)
      echo "Usage: $0 --container <desktop-container-name> [--ssh-port 22] [--vm-name name] [--map /container=/host ...]"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

[[ -n "$CONTAINER" ]] || { echo "Error: --container is required" >&2; exit 1; }

echo "=== 1. Ensure user-local zsh exists on Linux host (no sudo) ==="
if ! command -v zsh >/dev/null 2>&1 && [[ ! -x "$HOME/.local/bin/zsh" ]]; then
  if command -v apt-get >/dev/null 2>&1 && command -v dpkg-deb >/dev/null 2>&1; then
    mkdir -p "$HOME/.local/bin"
    TMPD="$(mktemp -d)"
    (
      cd "$TMPD"
      apt-get download zsh-static >/dev/null
      dpkg-deb -x zsh-static_*.deb .
      install -m 755 bin/zsh-static "$HOME/.local/bin/zsh"
    )
    rm -rf "$TMPD"
    echo "✓ Installed static zsh to $HOME/.local/bin/zsh"
  else
    echo "Error: zsh not found and apt-get unavailable. Please install zsh first." >&2
    exit 1
  fi
fi

echo "=== 2. Patch container /usr/local/bin/hostrun & /usr/local/bin/box-hostrun-setup ==="
docker exec -i -u root "$CONTAINER" python3 - "$SSH_PORT" <<'PY'
import sys

ssh_port = sys.argv[1]

# Patch /usr/local/bin/hostrun:
# (a) Prepend $HOME/.local/bin to PATH before exec zsh
# (b) Use GNU stat -c %s before BSD stat -f %z in file_size()
p_hr = "/usr/local/bin/hostrun"
s = open(p_hr).read()

needle_ssh = '"exec zsh -c '
repl_ssh = '"export PATH=\\"\\$HOME/.local/bin:\\$PATH\\"; exec zsh -c '
if repl_ssh not in s and needle_ssh in s:
    s = s.replace(needle_ssh, repl_ssh)
    s = s.replace('emulate zsh\n', 'emulate zsh\nexport PATH="$HOME/.local/bin:$PATH"\n', 1)

old_stat = 'file_size() { stat -f %z "$1" 2>/dev/null || stat -c %s "$1" 2>/dev/null }'
new_stat = 'file_size() { stat -c %s "$1" 2>/dev/null || stat -f %z "$1" 2>/dev/null }'
if old_stat in s:
    s = s.replace(old_stat, new_stat)

open(p_hr, "w").write(s)
print("✓ Patched /usr/local/bin/hostrun")

# Patch /usr/local/bin/box-hostrun-setup for custom SSH port
if ssh_port != "22":
    p_setup = "/usr/local/bin/box-hostrun-setup"
    b = open(p_setup).read()
    b = b.replace("/dev/tcp/${HOST_IP}/22", f"/dev/tcp/${{HOST_IP}}/{ssh_port}")
    b = b.replace("宿主机 SSH 可达：${HOST_IP}:22", f"宿主机 SSH 可达：${{HOST_IP}}:{ssh_port}")
    if f"Port {ssh_port}" not in b:
        b = b.replace("HostName $HOST_IP\n", f"HostName $HOST_IP\n    Port {ssh_port}\n")
    open(p_setup, "w").write(b)
    print(f"✓ Patched /usr/local/bin/box-hostrun-setup for SSH port {ssh_port}")
PY

echo "=== 3. Authorize container SSH pubkey in ~/.ssh/authorized_keys ==="
PUB="$(docker exec -u abc -e HOME=/config "$CONTAINER" /usr/local/bin/box-hostrun-setup --print-pubkey --vm-name "$VM_NAME" </dev/null | tr -d '\r' | tail -n1)"
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys" && chmod 600 "$HOME/.ssh/authorized_keys"
if ! grep -qF -- "$PUB" "$HOME/.ssh/authorized_keys" 2>/dev/null; then
  { [ -s "$HOME/.ssh/authorized_keys" ] && echo; printf '%s\n' "$PUB"; } >> "$HOME/.ssh/authorized_keys"
  echo "✓ Authorized container pubkey"
fi

echo "=== 4. Run box-hostrun-setup & preserve full login bash PATH in ~/.zshenv ==="
LOGIN_PATH="$(bash -lc 'printf %s "$PATH"' 2>/dev/null || echo '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin')"
docker exec -u abc -e HOME=/config "$CONTAINER" /usr/local/bin/box-hostrun-setup \
  --host-user "$HOST_USER" \
  --host-ip host.docker.internal \
  --vm-name "$VM_NAME" \
  "${EXTRA_MAPS[@]}" </dev/null

cat > "$HOME/.zshenv" <<ZSHENV
# Managed for GoldCage hostrun on Linux host
export PATH="$HOME/.local/bin:$LOGIN_PATH:\$PATH"
ZSHENV
echo "✓ Updated $HOME/.zshenv with full host PATH"

echo "=== 5. Verify end-to-end hostrun ==="
docker exec -u abc -e HOME=/config "$CONTAINER" hostrun -H "hostname && uname -a" </dev/null
