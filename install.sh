#!/usr/bin/env bash
# Panel only. No Outline Server installation or configuration.
# Entering the domain accepts https://letsencrypt.org/repository/
set +x
set -Eeuo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset DOCKER_CONTEXT DOCKER_HOST COMPOSE_FILE COMPOSE_PROJECT_NAME
app=/opt/outline_web_manager
site=/etc/nginx/sites-available/outline-web-manager
enabled=/etc/nginx/sites-enabled/outline-web-manager
webroot=/var/www/owm-acme
image=outline-web-manager:1.0.0-amd64
# Reuse only the panel image chunks, never the old combined installer.
release=https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/04751717118bb691a296c1e882343b56954ac6c9
checksum=bb7ef7c34589e4a9c6d092dffa3248f8ccaa829f1b931047d30941278c1a0a7a
project=outline_web_manager
cli=/usr/local/bin/owm
cli_sha=b6e1072c959504d9025942599d0f945780b44f69eb39abee8f709a4d644f4eaa
cli_source=$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")/owm.py

install_cli() (
  umask 077
  local staged
  if [[ -e $cli || -L $cli ]]; then
    [[ -f $cli && ! -L $cli && $(stat -c %u "$cli") == 0 &&
       $(sha256sum "$cli" | cut -d' ' -f1) == "$cli_sha" ]] ||
      die '已有其他版本或同名 owm，不会覆盖。'
    "$cli" --check-install
    return
  fi
  [[ -d /usr/local/bin ]] || install -d -m 755 /usr/local/bin
  staged=$(mktemp "${cli}.XXXXXXXX")
  trap 'rm -f -- "$staged"' EXIT
  if [[ -f $cli_source ]]; then
    cp -- "$cli_source" "$staged"
  else
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --max-time 90 \
      https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.2.0/owm.py -o "$staged"
  fi
  printf '%s  %s\n' "$cli_sha" "$staged" | sha256sum -c - || die '管理工具校验失败。'
  chmod 755 "$staged"
  "$staged" --check-install || die '管理工具自检失败。'
  ln -- "$staged" "$cli"
)

die() { printf '错误：%s\n' "$*" >&2; exit 1; }
step() { stage=$1; printf '\n[%s/6] %s\n' "$1" "$2"; }

valid_domain() {
  local pattern='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
  [[ ${#1} -le 253 && $1 =~ $pattern ]]
}

# Refuse collisions with this application, not unrelated Docker workloads.
check_docker() {
  local names resources
  docker info >/dev/null
  docker compose version >/dev/null || die '已有 Docker 缺少 Compose 插件，请先安装。'
  names=$(docker ps -a --format '{{.Names}}')
  if grep -Fxq 'outline-web-manager' <<< "$names"; then die '面板容器已存在。'; fi
  resources=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
  resources+=$(docker volume ls -q --filter "name=${project}_outline-web-manager-data")
  resources+=$(docker network ls -q --filter "name=${project}_default")
  [[ -z $resources ]] || die '面板项目、数据卷或网络已存在，不会复用。'
}

check_pending() {
  [[ ! -e $app/installed ]] || die '已经完成部署，不会重置密码。'
  [[ ! -L $app && -f $app/pending && $(stat -c %u:%a "$app") == 0:700 &&
     $(<"$app/pending") == "panel-1.2.0 $domain $checksum" ]] || die '面板目录已存在或版本、域名不同，拒绝覆盖。'
  [[ ! -e "$site" || -f $app/site-created ]] || die '检测到其他站点，拒绝覆盖。'
}

check_host() {
  [[ $EUID == 0 && -d /run/systemd/system ]] || die '请在使用 systemd 的 VPS 上以 root 运行。'
  [[ $(uname -m) == x86_64 ]] || die '当前镜像仅支持 x86_64。'
  # shellcheck disable=SC1091
  source /etc/os-release
  case "$ID:$VERSION_ID" in
    debian:12|debian:13|ubuntu:22.04|ubuntu:24.04) ;;
    *) die '支持 Debian 12/13 或 Ubuntu 22.04/24.04。' ;;
  esac
  if [[ -e $app || -L $app ]]; then
    check_pending
    return
  fi
  local path
  for path in "$site" "$enabled" "$webroot" "/etc/letsencrypt/live/$domain"; do
    [[ ! -e $path && ! -L $path ]] || die "$path 已存在；只支持全新安装。"
  done
  [[ $(df -Pk /opt | awk 'NR==2 {print $4}') -gt 4194304 ]] || die '需要至少 4 GiB 可用空间。'
  if ! command -v ss >/dev/null; then
    apt-get update -qq
    apt-get -y -qq --no-install-recommends install iproute2
  fi
  local listening
  listening=$(ss -H -lnt 'sport = :80 or sport = :443 or sport = :3000')
  [[ -z $listening ]] || die '面板需要空闲的 80、443、3000 TCP 端口，现有服务不会被替换。'
  if command -v docker >/dev/null; then check_docker; fi
  install -d -m 700 "$app"
  printf 'panel-1.2.0 %s %s\n' "$domain" "$checksum" > "$app/pending"
}

packages() {
  apt-get update -qq
  apt-get -y -qq --no-install-recommends install ca-certificates curl openssl nginx certbot \
    python3 python3-bcrypt util-linux
  if ! command -v docker >/dev/null; then
    install -d -m 755 /etc/apt/keyrings
    curl -fsSL --retry 3 "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/owm-docker.asc
    chmod 644 /etc/apt/keyrings/owm-docker.asc
    printf 'deb [arch=amd64 signed-by=/etc/apt/keyrings/owm-docker.asc] https://download.docker.com/linux/%s %s stable\n' \
      "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/owm-docker.list
    apt-get update -qq
    apt-get -y -qq --no-install-recommends install docker-ce docker-ce-cli containerd.io docker-compose-plugin
  fi
  if ! systemctl is-active --quiet docker; then systemctl enable --now docker; fi
  systemctl enable --now nginx certbot.timer
  docker compose version >/dev/null
}

firewall() {
  # Never enable a previously disabled firewall on a shared machine.
  if command -v ufw >/dev/null; then
    local status
    status=$(ufw status)
    if grep -Fxq 'Status: active' <<< "$status"; then
      ufw allow 80/tcp
      ufw allow 443/tcp
    fi
  fi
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

check_panel() {
  # No secrets in command arguments, logs or public requests.
  python3 - <<'PY'
import json, sys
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
    call("auth/login", {"username": user, "password": password}, "POST")
    try:
        if call("settings/outline").get("configured") is not False:
            sys.exit("检测到已有管理配置，不会覆盖。")
    finally:
        call("auth/logout", {}, "POST")
except Exception:
    sys.exit("管理面板自检失败，请检查本地面板 API。")
PY
}

main() {
  [[ $EUID == 0 ]] || die '请以 root 执行。'
  [[ $# == 0 || ($# == 1 && $1 == --cli-only) ]] || die '用法：bash install.sh [--cli-only]'
  exec 9>>/run/lock/owm-install.lock
  flock -n 9 || die '已有安装或管理进程。'
  if [[ -f $app/installed ]]; then
    install_cli
    printf '已接入管理工具 v1.2.0，输入 owm 打开菜单。\n'
    if [[ $# == 0 ]]; then
      exec 9>&-
      exec "$cli" </dev/tty
    fi
    return
  fi
  [[ $# == 0 ]] || die '未检测到已完成的纯面板安装。'
  [[ ! -e $cli && ! -L $cli ]] || die '已有同名管理工具，请先检查。'
  step 1 '检查系统和域名'
  printf "仅安装管理面板。继续即同意 Let's Encrypt 订户协议：https://letsencrypt.org/repository/\n" >/dev/tty
  read -r -p '已解析的面板域名（如 panel.example.com）：' domain </dev/tty
  domain=${domain,,}
  valid_domain "$domain" || die '只填写完整域名，不含协议、路径或端口。'
  check_host
  cd "$app"
  umask 022
  work=$(mktemp -d /var/tmp/owm.XXXXXXXX)
  trap 'rm -f -- "$work"/{aa,ab,ac,manager.gz,probe}; rmdir "$work" || :' EXIT
  trap 'printf "第 %s 步失败，行号 %s。请修正问题后重试，不要发送密钥。\n" "$stage" "$LINENO" >&2' ERR

  step 2 '安装 Docker、Nginx 和 Certbot'
  packages
  getent ahosts "$domain" >/dev/null || die '域名未解析，请等待 DNS 生效后重试。'

  step 3 '下载并验证管理面板镜像'
  download
  step 4 '验证域名并签发 HTTPS 证书'
  firewall
  certificate
  step 5 '启动管理面板并验证管理员登录'
  umask 077
  credentials
  write_compose > docker-compose.yml
  docker compose -p "$project" -f docker-compose.yml config --quiet
  docker compose -p "$project" -f docker-compose.yml up -d --no-build
  curl -fs --retry 15 --retry-delay 2 --retry-all-errors --max-time 5 \
    http://127.0.0.1:3000/login -o /dev/null || die '面板启动超时，请检查 docker compose ps。'
  check_panel

  step 6 '检查源站和公网 HTTPS'
  configure_site live
  curl -fsS --retry 4 --retry-all-errors --max-time 10 --resolve "$domain:443:127.0.0.1" \
    "https://$domain/login" -o /dev/null
  [[ $(curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "https://$domain/login") == 200 ]] ||
    die '公网登录页不可用。请检查 DNS、Cloudflare SSL 模式和防火墙。'
  [[ $(curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "https://$domain/api/keys") == 401 ]] ||
    die '公网鉴权检查未通过。'
  # Do not mark a fresh install as delivered before the CLI passes validation.
  (
    mv pending installed
    trap 'mv installed pending' EXIT
    install_cli
    trap - EXIT
  )
  mapfile -t login < .first-login
  printf '\n部署成功。请立即保存到密码管理器，密码仅显示一次。\n地址：https://%s/login\n用户名：%s\n密码：%s\n' \
    "$domain" "${login[0]}" "${login[1]}" >/dev/tty
  printf '登录后在「设置 → 修改管理服务器」粘贴你自己的 Outline 管理 JSON。\n' >/dev/tty
  printf '输入 owm 打开管理菜单。\n' >/dev/tty
  rm -- .first-login
}

if [[ ${BASH_SOURCE[0]:-"$0"} == "$0" ]]; then main "$@"; fi
