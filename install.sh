#!/usr/bin/env bash
# Fresh public-IPv4 VPS only. Starting this installer accepts the Let's Encrypt
# Subscriber Agreement: https://letsencrypt.org/repository/
set +x
set -Eeuo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset DOCKER_CONTEXT DOCKER_HOST COMPOSE_FILE COMPOSE_PROJECT_NAME
app=/opt/outline_web_manager
site=/etc/nginx/sites-available/outline-web-manager
enabled=/etc/nginx/sites-enabled/outline-web-manager
webroot=/var/www/owm-acme
image=outline-web-manager:1.0.0-amd64
release=https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.0.0
checksum=bb7ef7c34589e4a9c6d092dffa3248f8ccaa829f1b931047d30941278c1a0a7a
outline_rev=fccab3f426c55a9b642d33e588447f6dc9f88d55
outline_sha=8e22f129b214c9a0d958a9c2467de8e9103acfc8c5887967f153d3600806946d

die() { printf '错误：%s\n' "$*" >&2; exit 1; }
step() { stage=$1; printf '\n[%s/7] %s\n' "$1" "$2"; }

valid_domain() {
  local pattern='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
  [[ ${#1} -le 253 && $1 =~ $pattern ]]
}

check_host() {
  [[ $EUID == 0 && -d /run/systemd/system ]] || die '请在新 VPS 上以 root 运行。'
  ssh_port=$(awk '{print $4}' <<< "${SSH_CONNECTION:-}")
  [[ $ssh_port =~ ^[0-9]+$ ]] || die '无法识别 SSH 端口，请从 SSH 会话以 root 执行。'
  [[ $(uname -m) == x86_64 ]] || die '当前镜像仅支持 x86_64。'
  # shellcheck disable=SC1091
  source /etc/os-release
  case "$ID:$VERSION_ID" in
    debian:12|debian:13|ubuntu:22.04|ubuntu:24.04) ;;
    *) die '支持 Debian 12/13 或 Ubuntu 22.04/24.04。' ;;
  esac
  exec 9>/run/lock/owm-install.lock
  flock -n 9 || die '已有安装进程。'
  [[ ! -e $app/installed ]] || die '已经完成部署，不会重置密码。'
  if [[ -e $app || -L $app ]]; then
    [[ ! -L $app && -f $app/pending && $(stat -c %u:%a "$app") == 0:700 &&
       $(<"$app/pending") == "$domain $checksum" ]] || die '面板目录已存在或版本、域名不同，拒绝覆盖。'
    [[ ! -e "$site" || -f $app/site-created ]] || die '检测到其他站点，拒绝覆盖。'
    return
  fi
  local path
  for path in /opt/outline "$site" "$enabled" "$webroot" "/etc/letsencrypt/live/$domain"; do
    [[ ! -e $path && ! -L $path ]] || die "$path 已存在；只支持全新安装。"
  done
  [[ $(df -Pk /opt | awk 'NR==2 {print $4}') -gt 4194304 ]] || die '需要至少 4 GiB 可用空间。'
  if command -v ss >/dev/null; then
    [[ -z $(ss -H -lntu 'sport = :80 or sport = :443 or sport = :3000 or sport = :58296 or sport = :60312') ]] ||
      die '安装所需端口已占用，请使用空白 VPS。'
  fi
  if command -v docker >/dev/null; then
    docker info >/dev/null
    local resources
    resources=$(docker ps -aq)
    resources+=$(docker volume ls -q)
    [[ -z $resources ]] || die '已有容器或数据卷，拒绝安装。'
  fi
  install -d -m 700 "$app"
  printf '%s %s\n' "$domain" "$checksum" > "$app/pending"
}

packages() {
  apt-get update -qq
  apt-get -y -qq --no-install-recommends install ca-certificates curl openssl nginx certbot \
    python3 python3-bcrypt ufw iproute2 util-linux
  if ! command -v docker >/dev/null; then
    install -d -m 755 /etc/apt/keyrings
    curl -fsSL --retry 3 "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/owm-docker.asc
    chmod 644 /etc/apt/keyrings/owm-docker.asc
    printf 'deb [arch=amd64 signed-by=/etc/apt/keyrings/owm-docker.asc] https://download.docker.com/linux/%s %s stable\n' \
      "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/owm-docker.list
    apt-get update -qq
    apt-get -y -qq --no-install-recommends install docker-ce docker-ce-cli containerd.io docker-compose-plugin
  fi
  systemctl enable --now docker nginx certbot.timer
  docker compose version >/dev/null
}

firewall() {
  ufw allow "$ssh_port/tcp"
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw allow 60312/tcp
  ufw allow 60312/udp
  # Host-network Shadowbox API is local to this VPS and the dedicated bridge.
  ufw insert 1 deny 58296/tcp
  ufw insert 1 allow in on br-owm to any port 58296 proto tcp
  ufw --force enable
}

download() {
  local part
  for part in aa ab ac; do
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --max-time 600 \
      "$release/manager.gz.$part" -o "$work/$part"
  done
  cat "$work/aa" "$work/ab" "$work/ac" > "$work/manager.gz"
  printf '%s  %s\n' "$checksum" "$work/manager.gz" | sha256sum -c -
  docker load -i "$work/manager.gz"
  [[ $(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}') == linux/amd64 ]]
  curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 \
    "https://raw.githubusercontent.com/OutlineFoundation/outline-server/$outline_rev/src/server_manager/install_scripts/install_server.sh" \
    -o "$work/outline.sh"
  printf '%s  %s\n' "$outline_sha" "$work/outline.sh" | sha256sum -c -
}

configure_site() {
  local mode=$1
  {
    printf 'server {\n    listen 80;\n    listen [::]:80;\n    server_name %s;\n' "$domain"
    printf '    location ^~ /.well-known/acme-challenge/ { root %s; }\n' "$webroot"
    if [[ $mode == challenge ]]; then
      printf '    location / { return 503; }\n}\n'
    else
      # shellcheck disable=SC2016  # $request_uri belongs to nginx
      printf '    location / { return 301 https://%s$request_uri; }\n}\n' "$domain"
      printf 'server {\n    listen 443 ssl;\n    listen [::]:443 ssl;\n    server_name %s;\n' "$domain"
      printf '    ssl_certificate /etc/letsencrypt/live/%s/fullchain.pem;\n' "$domain"
      printf '    ssl_certificate_key /etc/letsencrypt/live/%s/privkey.pem;\n' "$domain"
      cat <<'NGINX'
    server_tokens off;
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        proxy_hide_header Cache-Control;
        add_header Cache-Control "private, no-store" always;
    }
}
NGINX
    fi
  } > "$site.new"
  mv "$site.new" "$site"
  if [[ ! -L $enabled ]]; then ln -s "$site" "$enabled"; fi
  nginx -t
  systemctl reload nginx
}

certificate() {
  local token path
  install -d -m 755 "$webroot/.well-known/acme-challenge"
  touch site-created
  configure_site challenge
  token=$(openssl rand -hex 16)
  path="/.well-known/acme-challenge/$token"
  printf '%s' "$token" > "$webroot$path"
  curl -fsS --retry 4 --retry-all-errors --max-time 10 "http://$domain$path" -o "$work/probe" ||
    die '域名 HTTP 验证不可用，请检查 A 记录、80 端口和 Cloudflare 重定向。'
  cmp -s "$work/probe" "$webroot$path" || die '域名未指向本机或 HTTP 验证被拦截。'
  rm -- "$webroot$path"
  certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
    --webroot -w "$webroot" -d "$domain" --cert-name "$domain" --keep-until-expiring \
    --deploy-hook 'systemctl reload nginx'
}

install_outline() {
  if [[ ! -f outline-ready ]]; then
    [[ ! -e /opt/outline && ! -L /opt/outline ]] ||
      die '检测到未完成的 Outline 安装，拒绝重写密钥。'
    [[ -z $(docker ps -a --format '{{.Names}}' | grep -Ex 'shadowbox|watchtower' || :) ]] ||
      die '已有同名容器，拒绝覆盖。'
    # Upstream prints the management secret and the initial client key.
    if ! timeout 600 bash "$work/outline.sh" --hostname "$ip" --api-port 58296 \
        --keys-port 60312 </dev/null >/dev/null 2>&1; then
      die 'Outline 安装未完成。请检查镜像下载、内存和容器状态，切勿删除已有密钥。'
    fi
    chmod 700 /opt/outline
    chmod 600 /opt/outline/access.txt
    touch outline-ready
  fi
  [[ -s /opt/outline/access.txt && $(docker inspect -f '{{.State.Running}}' shadowbox) == true ]]
}

write_compose() {
  printf 'services:\n  outline-web-manager:\n    image: %s\n' "$image"
  cat <<'YAML'
    container_name: outline-web-manager
    restart: unless-stopped
    pull_policy: never
    env_file: .env
    environment:
      DATABASE_URL: file:/app/data/app.db
      HOSTNAME: "0.0.0.0"
      PORT: "3000"
    ports:
      - "127.0.0.1:3000:3000"
    volumes:
      - outline-web-manager-data:/app/data
    mem_limit: 384m
    cpus: 0.75
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
    labels:
      com.centurylinklabs.watchtower.enable: "false"
volumes:
  outline-web-manager-data:
networks:
  default:
    driver_opts:
      com.docker.network.bridge.name: br-owm
YAML
}

credentials() {
  python3 - <<'PY'
import bcrypt, secrets
from pathlib import Path
from os import replace
# Keep pending credentials only until a verified installation can be handed off.
pending = Path(".first-login")
if not pending.exists():
    if Path(".env").exists():
        raise SystemExit("已有配置，不会重置密码。")
    account = "admin_" + secrets.token_hex(5)
    secret = secrets.token_urlsafe(24)
    Path(".first-login.tmp").write_text(account + "\n" + secret + "\n")
    replace(".first-login.tmp", pending)
if not Path(".env").exists():
    account, secret = pending.read_text().splitlines()
    hashed = bcrypt.hashpw(secret.encode(), bcrypt.gensalt(12)).decode()
    Path(".env.tmp").write_text(
        f"ADMIN_USERNAME={account}\nADMIN_PASSWORD_HASH='{hashed}'\n"
        f"JWT_SECRET={secrets.token_hex(32)}\nOUTLINE_ENCRYPTION_KEY={secrets.token_hex(32)}\n"
        "SESSION_MINUTES=30\nTRUST_PROXY=false\nOUTLINE_REQUEST_TIMEOUT_MS=10000\n")
    replace(".env.tmp", ".env")
PY
}

connect_outline() {
  # No secrets in command arguments, logs or public requests.
  python3 - <<'PY'
import json, re, sys
from pathlib import Path
from http.client import HTTPConnection
from http.cookies import SimpleCookie

def call(path, data=None, method="GET"):
    conn = HTTPConnection("127.0.0.1", 3000, timeout=30)
    conn.request(method, "/api/" + path, json.dumps(data) if data else None, headers)
    res = conn.getresponse()
    if res.status != 200:
        sys.exit(f"{path} HTTP {res.status}，请检查容器和管理接口。")
    result = json.loads(res.read())
    if path == "auth/login":
        cookie = SimpleCookie(res.getheader("Set-Cookie"))
        headers["Cookie"] = cookie.output(header="").strip().split(";")[0]
    conn.close()
    return result

headers = {"Content-Type": "application/json"}
try:
    user, password = Path(".first-login").read_text().splitlines()
    fields = dict(line.split(":", 1) for line in Path("/opt/outline/access.txt").read_text().splitlines() if ":" in line)
    if not re.fullmatch(r"https://[0-9.]+:58296/[a-zA-Z0-9_-]+", fields["apiUrl"]):
        sys.exit("Outline 地址异常")
    if not re.fullmatch("[a-fA-F0-9]{64}", fields["certSha256"]):
        sys.exit("Outline 证书指纹异常")
    call("auth/login", {"username": user, "password": password}, "POST")
    try:
        if not call("settings/outline").get("configured"):
            config = {k:fields[k] for k in ("apiUrl", "certSha256")}
            call("settings/outline", {"managerKey": json.dumps(config)}, "PUT")
        if call("settings/outline").get("source") != "database":
            sys.exit("服务器配置未保存")
        if not isinstance(call("keys")["accessKeys"], list) or not isinstance(call("metrics")["bytesTransferredByUserId"], dict):
            sys.exit("Outline 接口校验失败")
    finally:
        call("auth/logout", {}, "POST")
except Exception:
    sys.exit("管理面板自检失败，请检查本地 API 和 Outline 状态。")
PY
}

main() {
  step 1 '检查系统和域名'
  printf "仅限空白 VPS。继续即同意 Let's Encrypt 订户协议：https://letsencrypt.org/repository/\n" >/dev/tty
  read -r -p '已解析的面板域名（如 panel.example.com）：' domain </dev/tty
  domain=${domain,,}
  valid_domain "$domain" || die '只填写完整域名，不含协议、路径或端口。'
  check_host
  cd "$app"
  umask 022
  work=$(mktemp -d /var/tmp/owm.XXXXXXXX)
  trap 'rm -f -- "$work"/{aa,ab,ac,manager.gz,outline.sh,probe}; rmdir "$work" || :' EXIT
  trap 'printf "第 %s 步失败，行号 %s。请修正问题后重试，不要发送密钥。\n" "$stage" "$LINENO" >&2' ERR

  step 2 '安装 Docker、Nginx 和 Certbot'
  packages
  ip=$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1);exit}}')
  python3 -c 'import ipaddress,sys; sys.exit(not ipaddress.IPv4Address(sys.argv[1]).is_global)' "$ip" ||
    die '需要直接绑定公网 IPv4 的 VPS。'
  getent ahostsv4 "$domain" >/dev/null || die '域名未解析，请等待 DNS 生效后重试。'

  step 3 '下载并验证管理面板与 Outline 安装器'
  download
  step 4 '配置防火墙、验证域名并签发 HTTPS 证书'
  firewall
  certificate
  step 5 '安装 Outline Server 和自动更新服务'
  install_outline
  step 6 '启动面板，自动连接并验证密钥与流量'
  umask 077
  credentials
  write_compose > docker-compose.yml
  docker compose config --quiet
  docker compose up -d --no-build
  curl -fs --retry 15 --retry-delay 2 --retry-all-errors --max-time 5 \
    http://127.0.0.1:3000/login -o /dev/null || die '面板启动超时，请检查 docker compose ps。'
  connect_outline

  step 7 '检查源站和公网 HTTPS'
  configure_site live
  curl -fsS --retry 4 --retry-all-errors --max-time 10 --resolve "$domain:443:127.0.0.1" \
    "https://$domain/login" -o /dev/null
  [[ $(curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "https://$domain/login") == 200 ]] ||
    die '公网登录页不可用。请检查 DNS、Cloudflare SSL 模式和防火墙。'
  [[ $(curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "https://$domain/api/keys") == 401 ]] ||
    die '公网鉴权检查未通过。'
  mapfile -t login < .first-login
  printf '\n部署成功。请立即保存到密码管理器，密码仅显示一次。\n地址：https://%s/login\n用户名：%s\n密码：%s\n' \
    "$domain" "${login[0]}" "${login[1]}" >/dev/tty
  mv pending installed
  rm -- .first-login
}

if [[ ${BASH_SOURCE[0]:-"$0"} == "$0" ]]; then main; fi
