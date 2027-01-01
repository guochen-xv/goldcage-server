#!/usr/bin/env python3
"""
GoldCage Server Control Panel Backend (macOS / Linux, Python 3 stdlib only)
Based on GoldCage by jidouqie (https://github.com/jidouqie/goldcage).
Manages remote headless Linux GoldCage servers: SSH tunnels, standalone desktop launch,
live status/GPU/NVENC inspection, and visual configuration editing.
"""

import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import urllib.parse
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "goldcage-server"
PROFILES_FILE = CONFIG_DIR / "profiles.json"
PANEL_DIR = Path(__file__).resolve().parent
INDEX_HTML = PANEL_DIR / "index.html"
STATE_FILE = CONFIG_DIR / "panel-state.json"

DEFAULT_PORT = int(os.environ.get("GOLDCAGE_PANEL_PORT", "18765"))
API_TOKEN = os.environ.get("GOLDCAGE_PANEL_TOKEN") or secrets.token_hex(16)


def ensure_config():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    if not PROFILES_FILE.exists():
        save_profiles([])


def load_profiles():
    ensure_config()
    try:
        data = json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_profiles(profiles):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROFILES_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(PROFILES_FILE)


def safe_id(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")
    return s[:40] or f"srv-{secrets.token_hex(3)}"


def sock_path(profile_id: str, local_port: int) -> str:
    # Always under /tmp with no spaces to avoid OpenSSH ControlPath whitespace & 104-byte sun_path issues
    return f"/tmp/gc-srv-{safe_id(profile_id)}-{int(local_port)}.sock"


def check_local_http(local_port: int) -> tuple[bool, int]:
    try:
        r = subprocess.run(
            [
                "curl", "-s", "--noproxy", "*", "-o", "/dev/null",
                "-w", "%{http_code}", "--max-time", "2",
                f"http://127.0.0.1:{int(local_port)}/",
            ],
            capture_output=True, text=True, timeout=4,
        )
        code = int((r.stdout or "0").strip() or "0")
        return code in (200, 401), code
    except Exception:
        return False, 0


def ssh_base_args(profile: dict) -> list[str]:
    args = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
    ]
    ssh_port = str(profile.get("ssh_port") or "").strip()
    if ssh_port.isdigit():
        args += ["-p", ssh_port]
    return args


def ssh_target(profile: dict) -> str:
    host = (profile.get("ssh_host") or "").strip()
    user = (profile.get("ssh_user") or "").strip()
    if user and "@" not in host:
        return f"{user}@{host}"
    return host


def start_tunnel(profile: dict) -> tuple[bool, str]:
    local_port = int(profile.get("local_port") or 13100)
    remote_port = int(profile.get("remote_port") or 13100)
    auth_mode = (profile.get("auth_mode") or "unix_socket").strip()
    remote_socket = (profile.get("remote_socket") or "").strip()
    target = ssh_target(profile)
    if not target:
        return False, "请先填写 SSH 主机名（或 ~/.ssh/config 中的别名）"
    if auth_mode == "unix_socket" and not remote_socket:
        return False, "SSH 免密（Unix Socket）模式需要填写远端 Unix Socket 路径"

    ok, code = check_local_http(local_port)
    if ok:
        return True, f"本地 127.0.0.1:{local_port} 已就绪（HTTP {code}）"

    sock = sock_path(profile.get("id", "default"), local_port)
    # Clean stale control socket if present
    subprocess.run(["ssh", "-S", sock, "-O", "exit", target], capture_output=True, timeout=4)
    try:
        os.unlink(sock)
    except FileNotFoundError:
        pass

    forward_spec = (
        f"127.0.0.1:{local_port}:{remote_socket}"
        if auth_mode == "unix_socket"
        else f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}"
    )

    cmd = ssh_base_args(profile) + [
        "-f", "-N",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-o", "ControlMaster=yes",
        "-o", f"ControlPath={sock}",
        "-o", "ControlPersist=yes",
        "-L", forward_spec,
        target,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        return False, f"SSH 隧道建立失败：{err or '请检查网络/VPN 或 ssh ' + target}"

    import time
    for _ in range(20):
        ok, code = check_local_http(local_port)
        if ok:
            dest_label = remote_socket if auth_mode == "unix_socket" else f"127.0.0.1:{remote_port}"
            return True, f"隧道已建立：127.0.0.1:{local_port} → {target}:{dest_label}（HTTP {code}）"
        time.sleep(0.25)

    return False, f"SSH 隧道已连上，但远端目标无响应，请检查远端容器与 socket/端口是否已启动"


def stop_tunnel(profile: dict) -> tuple[bool, str]:
    local_port = int(profile.get("local_port") or 13100)
    target = ssh_target(profile)
    sock = sock_path(profile.get("id", "default"), local_port)
    if target:
        subprocess.run(["ssh", "-S", sock, "-O", "exit", target], capture_output=True, timeout=5)
    try:
        os.unlink(sock)
    except FileNotFoundError:
        pass
    return True, f"已关闭 127.0.0.1:{local_port} 隧道"


def find_chromium() -> str:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def open_desktop_window(profile: dict) -> tuple[bool, str]:
    ok, msg = start_tunnel(profile)
    if not ok:
        return False, msg

    local_port = int(profile.get("local_port") or 13100)
    url = f"http://127.0.0.1:{local_port}"
    chrome_bin = find_chromium()
    pid = safe_id(profile.get("id", "default"))
    prof_dir = Path.home() / "Library" / "Application Support" / f"GoldCage-Server-{pid}" / "chrome-profile"
    if sys.platform != "darwin":
        prof_dir = CONFIG_DIR / f"chrome-profile-{pid}"
    prof_dir.mkdir(parents=True, exist_ok=True)

    if chrome_bin:
        subprocess.Popen(
            [
                chrome_bin,
                f"--app={url}",
                f"--user-data-dir={prof_dir}",
                "--window-size=1600,1000",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=Translate",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"已在独立窗口打开 {url}"
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, f"已用默认浏览器打开 {url}"


def inspect_remote(profile: dict) -> dict:
    target = ssh_target(profile)
    local_port = int(profile.get("local_port") or 13100)
    tunnel_ok, http_code = check_local_http(local_port)
    info = {
        "tunnel_ok": tunnel_ok,
        "http_code": http_code,
        "ssh_ok": False,
        "container_status": "未探测",
        "encoder": "-",
        "gpu": "未开启 / 未知",
        "cpuset": "-",
        "gpus_list": [],
        "error": "",
    }
    if not target:
        info["error"] = "未配置 SSH 主机"
        return info

    container = (profile.get("container_name") or "").strip()
    remote_script = f"""
CONTAINER={json.dumps(container)}
if [ -n "$CONTAINER" ]; then
  STATUS="$(docker ps -a --filter "name=^/${{CONTAINER}}$" --format '{{{{.Status}}}}' 2>/dev/null | head -n1)"
  CPUSET="$(docker inspect "$CONTAINER" --format '{{{{.HostConfig.CpusetCpus}}}}' 2>/dev/null || true)"
  ENC="$(docker inspect "$CONTAINER" --format '{{{{range .Config.Env}}}}{{{{println .}}}}{{{{end}}}}' 2>/dev/null | grep '^SELKIES_ENCODER=' | cut -d= -f2- || true)"
  GPU_LOG="$(docker logs "$CONTAINER" 2>&1 | grep -E 'GPU:|Render node .* encodes' | tail -n 2 | tr '\\n' ' ' || true)"
  echo "STATUS=$STATUS"
  echo "CPUSET=$CPUSET"
  echo "ENC=$ENC"
  echo "GPU_LOG=$GPU_LOG"
fi
nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu --format=csv,noheader 2>/dev/null | sed 's/^/GPU_ITEM=/' || true
"""
    try:
        res = subprocess.run(
            ssh_base_args(profile) + [target, "bash -s"],
            input=remote_script,
            capture_output=True,
            text=True,
            timeout=12,
        )
        if res.returncode != 0:
            info["error"] = (res.stderr or "SSH 连接失败").strip().splitlines()[-1]
            return info
        info["ssh_ok"] = True
        for line in res.stdout.splitlines():
            if line.startswith("STATUS="):
                info["container_status"] = line[7:] or "容器不存在"
            elif line.startswith("CPUSET="):
                info["cpuset"] = line[7:] or "未绑定"
            elif line.startswith("ENC="):
                info["encoder"] = line[4:] or "default"
            elif line.startswith("GPU_LOG="):
                val = line[8:].strip()
                if val:
                    info["gpu"] = val
            elif line.startswith("GPU_ITEM="):
                info["gpus_list"].append(line[9:].strip())
    except Exception as e:
        info["error"] = str(e)
    return info


def render_compose_yaml(profile: dict) -> str:
    remote_port = int(profile.get("remote_port") or 13100)
    local_port = int(profile.get("local_port") or 13100)
    cpuset = (profile.get("cpuset") or "").strip()
    encoder = (profile.get("encoder") or "h264enc").strip()
    crf = (profile.get("video_crf") or "20,10-35").strip()
    bitrate = (profile.get("video_bitrate") or "16000,4000-50000").strip()
    framerate = (profile.get("framerate") or "60,8-120").strip()
    cc = "true" if profile.get("congestion_control", True) else "false"
    puid = str(profile.get("puid") or "1000").strip()
    pgid = str(profile.get("pgid") or "1000").strip()
    image = (profile.get("desktop_image") or "").strip()
    extra_groups = [g.strip() for g in str(profile.get("group_add") or "").split(",") if g.strip()]
    extra_mounts = [m.strip() for m in str(profile.get("extra_mounts") or "").splitlines() if m.strip() and ":" in m]
    use_relay = bool(profile.get("use_relay", True))
    gpu_enable = bool(profile.get("gpu_enable", False))
    gpu_index = str(profile.get("gpu_index") if profile.get("gpu_index") not in (None, "") else "0").strip()
    drinode = (profile.get("drinode") or "").strip()
    auth_mode = (profile.get("auth_mode") or "unix_socket").strip()
    use_unix_sock = auth_mode == "unix_socket"

    lines = [
        "# Generated by GoldCage Server Control Panel (based on jidouqie/goldcage)",
        "services:",
    ]
    if use_relay:
        lines += [
            "  relay:",
            "    image: ghcr.io/sagernet/sing-box:latest",
            "    network_mode: host",
            "    volumes:",
            "      - ./proxy/relay-bridge.json:/etc/sing-box/relay.json:ro",
            '    command: ["run", "-c", "/etc/sing-box/relay.json"]',
            "    restart: unless-stopped",
            "",
        ]
    if use_relay or use_unix_sock:
        lines.append("  net:")
        if use_relay:
            lines += [
                "    depends_on:",
                "      - relay",
            ]
        if use_unix_sock:
            lines.append("    ports: !reset []")
        lines.append("")
    if use_unix_sock:
        bridge_img = image or "goldcage-desktop:latest"
        lines += [
            "  sockbridge:",
            f"    image: {bridge_img}",
            '    network_mode: "service:net"',
            "    depends_on:",
            "      - net",
            f'    user: "{puid}:{pgid}"',
            '    entrypoint: ["/lsiopy/bin/python3", "/unix-sock-bridge"]',
            "    environment:",
            f'      PUID: "{puid}"',
            f'      PGID: "{pgid}"',
            '      GOLDCAGE_UNIX_SOCK: "/run-sock/desktop.sock"',
            '      GOLDCAGE_TARGET_PORT: "3000"',
            "    volumes:",
            "      - ./run:/run-sock",
            "      - ./scripts/unix-sock-bridge:/unix-sock-bridge:ro",
            "    restart: unless-stopped",
            "",
        ]
    lines.append("  desktop:")
    if image:
        lines.append(f"    image: {image}")
    if cpuset:
        lines.append(f'    cpuset: "{cpuset}"')
    if extra_groups:
        lines.append("    group_add:")
        for g in extra_groups:
            lines.append(f'      - "{g}"')
    if gpu_enable:
        lines += [
            "    deploy:",
            "      resources:",
            "        reservations:",
            "          devices:",
            "            - driver: cdi",
            "              capabilities: [gpu]",
            "              device_ids:",
            f"                - nvidia.com/gpu={gpu_index}",
        ]
    origins = f"http://127.0.0.1:{local_port},http://localhost:{local_port},http://127.0.0.1:{remote_port},http://localhost:{remote_port},http://127.0.0.1:3200,http://localhost:3200"
    lines += [
        "    environment:",
        f'      PUID: "{puid}"',
        f'      PGID: "{pgid}"',
        '      LP_NUM_THREADS: "8"',
        '      OMP_NUM_THREADS: "8"',
    ]
    if gpu_enable and drinode:
        lines.append(f'      DRINODE: "{drinode}"')
    lines += [
        '      SELKIES_WAYLAND: "true"',
        f'      SELKIES_ENCODER: "{encoder}"',
        f'      SELKIES_CONGESTION_CONTROL: "{cc}"',
        '      SELKIES_RATE_CONTROL_MODE: "crf"',
        f'      SELKIES_VIDEO_CRF: "{crf}"',
        f'      SELKIES_VIDEO_BITRATE: "{bitrate}"',
        f'      SELKIES_FRAMERATE: "{framerate}"',
    ]
    if use_unix_sock:
        lines += [
            '      SELKIES_ENABLE_BASIC_AUTH: "false"',
            '      CUSTOM_USER: ""',
            '      PASSWORD: ""',
        ]
    else:
        lines += [
            '      SELKIES_ENABLE_BASIC_AUTH: "true"',
            '      CUSTOM_USER: "${DESKTOP_USER:-user}"',
            '      PASSWORD: "${DESKTOP_PASS}"',
        ]
    lines.append(f'      SELKIES_ALLOWED_ORIGINS: "{origins}"')

    if extra_mounts:
        lines.append("    volumes:")
        for m in extra_mounts:
            lines.append(f"      - {m}")
    return "\n".join(lines) + "\n"


def apply_remote_config(profile: dict) -> tuple[bool, str]:
    target = ssh_target(profile)
    remote_dir = (profile.get("remote_dir") or "").strip()
    project = (profile.get("compose_project") or "").strip()
    if not target or not remote_dir or not project:
        return False, "应用配置到远端需要填写：SSH 主机、远端项目目录、Compose 项目名"

    yaml_text = render_compose_yaml(profile)
    container = (profile.get("container_name") or f"{project}-desktop-1").strip()
    script = f"""set -euo pipefail
cd {json.dumps(remote_dir)}
cat > compose.custom.yaml <<'GOLDCAGE_YAML'
{yaml_text}GOLDCAGE_YAML
docker compose -p {json.dumps(project)} -f compose.yaml -f compose.override.yaml -f compose.custom.yaml up -d --no-build --no-deps desktop
for i in $(seq 1 20); do
  CODE="$(curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{int(profile.get('remote_port') or 13100)}/ || true)"
  if [ "$CODE" = "401" ] || [ "$CODE" = "200" ]; then break; fi
  sleep 1
done
docker exec -u root {json.dumps(container)} bash -c '[ -x /config/.local/bin/muse ] && ln -sf /config/.local/bin/muse /usr/local/bin/muse || true' </dev/null
echo "APPLIED_OK"
"""
    try:
        res = subprocess.run(
            ssh_base_args(profile) + [target, "bash -s"],
            input=script,
            capture_output=True,
            text=True,
            timeout=90,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return False, f"远端应用失败：{err[-400:]}"
        return True, "配置已写入远端 compose.custom.yaml 并平滑重建 desktop 容器生效！"
    except Exception as e:
        return False, f"远端应用异常：{e}"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        return self.headers.get("X-GoldCage-Token", "") == API_TOKEN

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html = INDEX_HTML.read_text(encoding="utf-8")
            html = html.replace("__GOLDCAGE_TOKEN__", API_TOKEN)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/health":
            self._send_json(200, {"ok": True})
            return

        if parsed.path == "/api/profiles":
            if not self._check_auth():
                self._send_json(403, {"error": "forbidden"})
                return
            profiles = load_profiles()
            enriched = []
            for p in profiles:
                p_copy = dict(p)
                ok, code = check_local_http(int(p.get("local_port") or 13100))
                p_copy["_tunnel_ok"] = ok
                p_copy["_http_code"] = code
                enriched.append(p_copy)
            self._send_json(200, {"profiles": enriched})
            return

        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if not self._check_auth():
            self._send_json(403, {"error": "forbidden"})
            return
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "invalid json"})
            return

        parsed = urllib.parse.urlparse(self.path)
        profiles = load_profiles()

        if parsed.path == "/api/profiles/save":
            prof = payload.get("profile") or {}
            pid = safe_id(prof.get("id") or prof.get("name") or prof.get("ssh_host") or "server")
            prof["id"] = pid
            found = False
            for idx, item in enumerate(profiles):
                if item.get("id") == pid:
                    profiles[idx] = prof
                    found = True
                    break
            if not found:
                profiles.append(prof)
            save_profiles(profiles)
            self._send_json(200, {"ok": True, "profile": prof})
            return

        if parsed.path == "/api/profiles/delete":
            pid = payload.get("id")
            profiles = [p for p in profiles if p.get("id") != pid]
            save_profiles(profiles)
            self._send_json(200, {"ok": True})
            return

        if parsed.path == "/api/action":
            action = payload.get("action")
            pid = payload.get("id")
            prof = next((p for p in profiles if p.get("id") == pid), None)
            if not prof:
                self._send_json(404, {"ok": False, "message": "未找到该服务器配置"})
                return

            if action == "connect":
                ok, msg = start_tunnel(prof)
                self._send_json(200, {"ok": ok, "message": msg})
            elif action == "disconnect":
                ok, msg = stop_tunnel(prof)
                self._send_json(200, {"ok": ok, "message": msg})
            elif action == "open":
                ok, msg = open_desktop_window(prof)
                self._send_json(200, {"ok": ok, "message": msg})
            elif action == "inspect":
                info = inspect_remote(prof)
                self._send_json(200, {"ok": True, "info": info})
            elif action == "preview_yaml":
                self._send_json(200, {"ok": True, "yaml": render_compose_yaml(prof)})
            elif action == "apply_remote":
                ok, msg = apply_remote_config(prof)
                self._send_json(200, {"ok": ok, "message": msg})
            else:
                self._send_json(400, {"ok": False, "message": f"未知操作：{action}"})
            return

        self._send_json(404, {"error": "not found"})


def pick_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferred


def main():
    ensure_config()
    port = pick_port(DEFAULT_PORT)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    STATE_FILE.write_text(json.dumps({"port": port, "pid": os.getpid()}, indent=2), encoding="utf-8")
    os.chmod(STATE_FILE, 0o600)
    print(f"GoldCage Server Panel listening on http://127.0.0.1:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
