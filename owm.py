#!/usr/bin/python3 -I
# Outline Web Manager CLI — standalone host tool for panel-only installations.
import fcntl
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import bcrypt

VERSION = "1.2.0"
IMAGE = "outline-web-manager:1.0.0-amd64"
CHECKSUM = "bb7ef7c34589e4a9c6d092dffa3248f8ccaa829f1b931047d30941278c1a0a7a"
COMPOSE_SHA = "b7946fd94e1cefaed928ded06df06578db08e96e0de26fef491746bda2ddf30c"
PROJECT = "outline_web_manager"
SERVICE = "outline-web-manager"
VOLUME = PROJECT + "_" + SERVICE + "-data"
APP = Path("/opt") / PROJECT
ENV = APP / ".env"
YAML = APP / "docker-compose.yml"
MARK = APP / "installed"
REMOVED = APP / "uninstalled"
SITE = Path("/etc/nginx/sites-available") / SERVICE
LINK = Path("/etc/nginx/sites-enabled") / SERVICE
WEB = Path("/var/www/owm-acme")
LE = Path("/etc/letsencrypt")
BACKUPS = Path("/opt/backups") / SERVICE
CLI = Path("/usr/local/bin/owm")
LOCK = Path("/run/lock/owm-install.lock")
LOCAL = "http://127.0.0.1:3000"
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
USER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{2,63}")


class Error(Exception):
    pass


def ensure(ok, message):
    if not ok:
        raise Error(message)


def run(*args, timeout=60, check=True):
    # Do not echo commands, Compose interpolation warnings, env data or raw logs.
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout, text=True, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        raise Error(f"{args[0]} 不可用或超时。") from None
    if p.returncode:
        ensure(not check, f"{args[0]} 操作失败，请检查相应服务。")
        return None
    return p.stdout.strip()


def compose(*args):
    return run("docker", "compose", "-p", PROJECT, "-f", str(YAML),
               "--env-file", str(ENV), *args, timeout=150)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    return h.hexdigest()


def private(path, directory=False):
    s = path.lstat()
    ensure((stat.S_ISDIR if directory else stat.S_ISREG)(s.st_mode)
           and s.st_uid == os.geteuid() and not s.st_mode & 0o077,
           f"拒绝不安全的文件类型、属主或权限：{path.name}")


def atomic(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode() if isinstance(content, str) else content)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def valid_domain(name):
    ensure(len(name) <= 253 and DOMAIN.fullmatch(name), "请输入完整域名，不含协议、端口或路径。")
    return name


def identity():
    private(APP, True)
    ensure((APP / "site-created").is_file() and not (APP / "pending").exists(),
           "非已完成的独立面板安装。")
    parts = MARK.read_text().split()
    ensure(not MARK.is_symlink() and len(parts) == 3 and parts[0] in
           ("panel-1.1.0", "panel-1.2.0") and parts[2] == CHECKSUM,
           "安装记录不匹配，仅支持独立面板 v1.1.0 / v1.2.0。")
    return parts[0], valid_domain(parts[1])


def config(path=None):
    path = ENV if path is None else path
    private(path)
    pairs = [line.partition("=") for line in path.read_text().splitlines()
             if line.strip() and not line.startswith("#")]
    data = {k: v for k, _, v in pairs}
    ensure(len(data) == len(pairs) and USER.fullmatch(data.get("ADMIN_USERNAME", ""))
           and re.fullmatch(r"'?\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}'?", data.get("ADMIN_PASSWORD_HASH", ""))
           and all(re.fullmatch("[a-fA-F0-9]{64}", data.get(k, ""))
                   for k in ("JWT_SECRET", "OUTLINE_ENCRYPTION_KEY"))
           and data["JWT_SECRET"] != data["OUTLINE_ENCRYPTION_KEY"]
           and re.fullmatch("[1-9][0-9]{0,4}", data.get("SESSION_MINUTES", "")),
           "面板配置缺失或不兼容，拒绝覆盖。")
    return data


def volume_name(path=None):
    path = YAML if path is None else path
    private(path)
    raw = path.read_bytes()
    base, sep, tail = raw.partition(b"    external: true\n")
    ensure(hashlib.sha256(base).hexdigest() == COMPOSE_SHA, "非标准面板 Compose 配置，拒绝操作。")
    if not sep:
        return VOLUME
    match = re.fullmatch(rb"    name: (" + VOLUME.encode() + rb"_[a-f0-9]{16})\n", tail)
    ensure(match, "面板数据卷名称不匹配。")
    return match[1].decode()


def volume_path(name):
    meta = json.loads(run("docker", "volume", "inspect", name))[0]
    labels = meta.get("Labels") or {}
    owned = (labels.get("com.docker.compose.project") == PROJECT and
             labels.get("com.docker.compose.volume") == SERVICE + "-data") if name == VOLUME else (
                 labels.get("owm.restore") == PROJECT)
    path = Path(meta["Mountpoint"])
    ensure(owned and meta["Name"] == name and meta["Driver"] == "local" and not meta.get("Options")
           and path.is_absolute() and path.parts[-2:] == (name, "_data")
           and path.is_dir() and path.resolve() == path, "非本机面板专属卷，拒绝操作。")
    return path


def container():
    names = run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
    if SERVICE not in names:
        return None
    obj = json.loads(run("docker", "inspect", "--type=container", SERVICE))[0]
    labels = obj["Config"]["Labels"]
    ensure(obj["Config"].get("Image") == IMAGE and labels.get("com.docker.compose.project") == PROJECT
           and labels.get("com.docker.compose.service") == SERVICE
           and any(m.get("Name") == volume_name() and m["Destination"] == "/app/data"
                   for m in obj["Mounts"]), "容器归属或挂载不匹配。")
    return obj


def active():
    ensure(not REMOVED.exists(), "面板已卸载，可执行 owm reinstall。")
    config()
    path = volume_path(volume_name())
    ensure((path / "app.db").is_file() and not (path / "app.db").is_symlink(),
           "找不到原数据库，拒绝创建空面板。")
    return path / "app.db"


def confirm(message):
    ensure(input(message + " [y/N]：").strip().lower() == "y", "已取消。")


def http(url, expected, origin=None):
    args = ["curl", "-q", "-sS", "--max-time", "10", "-o", "/dev/null", "-w", "%{http_code}"]
    if origin:
        args.extend(["--resolve", f"{origin}:443:127.0.0.1"])
    return run(*args, url, check=False) == str(expected)


def ready():
    for _ in range(30):
        if http(LOCAL + "/login", 200) and http(LOCAL + "/api/keys", 401):
            return
        time.sleep(1)
    raise Error("面板启动或鉴权检查失败，请运行 owm doctor。")


def up():
    compose("up", "-d", "--no-build", "--force-recreate", SERVICE)
    ready()


@contextmanager
def database(path, writable=False):
    ensure(path.is_file() and not path.is_symlink(), "数据库文件不存在或为链接。")
    mode = "rw" if writable else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        with db:
            yield db


def check_db(path):
    with database(path) as db:
        ensure(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "SQLite 校验失败。")
        for table in ("admin_sessions", "admin_settings", "outline_server_settings", "key_notes", "audit_logs"):
            db.execute(f"SELECT 1 FROM {table} LIMIT 1")
        ensure(db.execute("SELECT count(*) FROM _prisma_migrations WHERE finished_at IS NOT NULL "
                          "AND rolled_back_at IS NULL").fetchone()[0] == 3, "数据库迁移版本不匹配。")


def sessions(dbfile):
    with database(dbfile) as db:
        count = db.execute("SELECT count(*) FROM admin_sessions WHERE expires_at > ?",
                           (int(time.time() * 1000),)).fetchone()[0]
    print(f"有效会话：{count}，新会话有效期：{config()['SESSION_MINUTES']} 分钟")


def change_account(action):
    dbfile = active()
    updates = {}
    generated = None
    if action == "user change":
        user = input("新用户名（3–64 位字母、数字、点、下划线或短横线）：").strip()
        ensure(USER.fullmatch(user), "用户名格式不正确。")
        updates["ADMIN_USERNAME"] = user
    elif action == "session-timeout":
        minutes = input("会话有效期（1–1440 分钟）：").strip()
        ensure(re.fullmatch("[1-9][0-9]{0,3}", minutes) and int(minutes) <= 1440, "时间无效。")
        updates["SESSION_MINUTES"] = minutes
    elif action.startswith("password"):
        ensure(sys.stdin.isatty() and sys.stdout.isatty(), "请在交互式终端操作密码。")
        if action == "password reset":
            generated = password = secrets.token_urlsafe(24)
        else:
            password = getpass.getpass("新密码（至少 12 个字符，最多 72 字节）：")
            ensure(len(password) >= 12 and len(password.encode()) <= 72 and "\0" not in password,
                   "密码长度或格式不正确。")
            ensure(password == getpass.getpass("再次输入："), "两次输入不一致。")
        hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt(12)).decode()
        updates["ADMIN_PASSWORD_HASH"] = "'" + hashed + "'"
    confirm("将清除所有面板登录会话，运行中的面板会短暂停机，继续？")
    obj = container()
    ensure(obj, "面板容器不存在。")
    running = obj["State"]["Running"]
    if action == "logout-all":
        if running:
            compose("stop", SERVICE)
        try:
            with database(dbfile, True) as db:
                db.execute("DELETE FROM admin_sessions")
        finally:
            if running:
                compose("start", SERVICE)
                ready()
    else:
        previous = ENV.read_text()
        updated = "".join(k + "=" + updates[k] + "\n" if (k := line.partition("=")[0]) in updates
                          else line for line in previous.splitlines(True))
        compose("stop", SERVICE)
        try:
            with database(dbfile, True) as db:
                old = db.execute("SELECT admin_password_hash FROM admin_settings WHERE id='default'").fetchone()
                if "ADMIN_PASSWORD_HASH" in updates:
                    # A web password takes priority over .env. Fall back to the new hash.
                    db.execute("UPDATE admin_settings SET admin_password_hash=NULL,"
                               "updated_at=CURRENT_TIMESTAMP WHERE id='default'")
                db.execute("DELETE FROM admin_sessions")
                atomic(ENV, updated)
                config()
            if running:
                up()
            else:
                compose("create", "--no-build", "--force-recreate", SERVICE)
        except BaseException:
            compose("stop", SERVICE)
            atomic(ENV, previous)
            if "ADMIN_PASSWORD_HASH" in updates and "old" in locals() and old:
                with database(dbfile, True) as db:
                    db.execute("UPDATE admin_settings SET admin_password_hash=? WHERE id='default'", old)
            if running:
                up()
            else:
                compose("create", "--no-build", "--force-recreate", SERVICE)
            raise
    print("已更新，原登录会话已失效。")
    if generated:
        print("用户名：", config()["ADMIN_USERNAME"], "\n随机密码（仅显示一次）：", generated)


FILES = ("app.db", ".env", "docker-compose.yml", "installed", "nginx.conf")
BACKUP_ID = re.compile(r"\d{8}T\d{6}Z-[a-f0-9]{8}")


def backups():
    if not BACKUPS.exists():
        return []
    private(BACKUPS, True)
    return sorted([p for p in BACKUPS.iterdir() if BACKUP_ID.fullmatch(p.name)
                   and p.is_dir() and not p.is_symlink()], reverse=True)


def verify(folder):
    private(folder, True)
    for name in (*FILES, "manifest.json"):
        private(folder / name)
    meta = json.loads((folder / "manifest.json").read_text())
    ensure(meta["image"] == IMAGE and meta["image_id"] and meta["sha256"] == {k: digest(folder / k) for k in FILES},
           "备份校验不通过。")
    config(folder / ".env")
    volume_name(folder / "docker-compose.yml")
    check_db(folder / "app.db")
    print("备份校验通过：", folder.name)


def backup():
    dbfile = active()
    obj = container()
    ensure(not SITE.is_symlink() and SITE.is_file(), "找不到面板站点配置。")
    ensure(BACKUPS.resolve() == BACKUPS, "备份目录不能是链接。")
    BACKUPS.mkdir(parents=True, mode=0o700, exist_ok=True)
    private(BACKUPS, True)
    ident = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(4)
    folder = BACKUPS / ident
    with tempfile.TemporaryDirectory(dir=BACKUPS) as tmp:
        stage = Path(tmp)
        for key, src in zip(FILES[1:], (ENV, YAML, MARK, SITE)):
            atomic(stage / key, src.read_bytes())
        # Online SQLite snapshot includes committed WAL pages. Never copy a live DB file.
        with database(dbfile) as src, closing(sqlite3.connect(stage / "app.db")) as dest:
            src.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
        (stage / "app.db").chmod(0o600)
        image_id = obj["Image"] if obj else run("docker", "image", "inspect", IMAGE, "--format", "{{.Id}}")
        meta = {"image": IMAGE, "image_id": image_id, "cli": VERSION,
                "domain": identity()[1], "sha256": {k: digest(stage / k) for k in FILES}}
        atomic(stage / "manifest.json", json.dumps(meta, sort_keys=True))
        verify(stage)
        stage.rename(folder)
    print("备份已保存（含密钥，勿分享）：", folder)
    return folder


def select_backup(command):
    items = backups()
    if not items:
        ensure(command == "backup list", "暂无备份。")
        print("暂无备份。")
        return
    for i, item in enumerate(items, 1):
        print(f"{i}. {item.name} (UTC)")
    if command == "backup list":
        return
    choice = input("备份序号：").strip()
    ensure(choice.isdigit() and 1 <= int(choice) <= len(items), "无效序号。")
    folder = items[int(choice) - 1]
    if command == "restore":
        restore(folder)
    else:
        verify(folder)


def restore(folder):
    verify(folder)
    ensure(not REMOVED.exists(), "已卸载，请先恢复站点。")
    config()
    original_db = volume_path(volume_name()) / "app.db"
    obj = container()
    running = obj and obj["State"]["Running"]
    expected = json.loads((folder / "manifest.json").read_text())["image_id"]
    ensure(expected == run("docker", "image", "inspect", IMAGE, "--format", "{{.Id}}")
           and (not obj or expected == obj["Image"]),
           "备份与当前镜像不匹配。")
    confirm("恢复将替换数据库、账号与密钥，清空会话并启动面板，保留当前域名。继续？")
    original = YAML.read_bytes()
    env = ENV.read_bytes()
    name = VOLUME + "_" + secrets.token_hex(8)
    if obj:
        compose("stop", SERVICE)
    try:
        try:
            check_db(original_db)
        except (Error, sqlite3.Error):
            confirm("原库缺失或损坏，无法正常快照。保留旧卷和原配置后继续？")
            rescue = APP / ("recovery-" + name[-16:])
            rescue.mkdir(mode=0o700)
            atomic(rescue / ".env", env)
            atomic(rescue / "docker-compose.yml", original)
        else:
            backup()
        run("docker", "volume", "create", "--label", "owm.restore=" + PROJECT, name)
        atomic(APP / "volumes", "\n".join([*recorded_volumes(), name]) + "\n")
        target = volume_path(name)
        ensure(not any(target.iterdir()), "目标卷非空。")
        dbfile = target / "app.db"
        shutil.copyfile(folder / "app.db", dbfile)
        dbfile.chmod(0o600)
        with database(dbfile, True) as db:
            db.execute("DELETE FROM admin_sessions")
        check_db(dbfile)
        atomic(ENV, (folder / ".env").read_bytes())
        base = original.split(b"    external: true\n")[0]
        atomic(YAML, base + f"    external: true\n    name: {name}\n".encode())
        up()
        ensure(container() and active() == dbfile, "恢复后的数据卷未挂载。")
    except BaseException:
        atomic(YAML, original)
        atomic(ENV, env)
        if running:
            up()
        elif obj:
            compose("create", "--no-build", "--force-recreate", SERVICE)
        else:
            compose("rm", "--stop", "--force", SERVICE)
        raise
    print("恢复完成。旧卷已保留；请使用备份时的账号密码重新登录。")


def site_config(name, challenge=False):
    valid_domain(name)
    prefix = f"""server {{
    listen 80;
    listen [::]:80;
    server_name {name};
    location ^~ /.well-known/acme-challenge/ {{ root {WEB}; }}
"""
    if challenge:
        return prefix + "    location / { return 503; }\n}\n"
    return prefix + f"""    location / {{ return 301 https://{name}$request_uri; }}
}}
server {{
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name {name};
    ssl_certificate {LE}/live/{name}/fullchain.pem;
    ssl_certificate_key {LE}/live/{name}/privkey.pem;
""" + """    server_tokens off;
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
"""


def reload_nginx():
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")


def site_guard(name, repair=False):
    ensure(not SITE.is_symlink() and (not SITE.exists() or SITE.is_file()), "站点文件异常。")
    ensure((not LINK.is_symlink() and not LINK.exists()) or
           (LINK.is_symlink() and LINK.readlink() == SITE), "站点链接不属于面板。")
    if SITE.exists() and SITE.read_text() != site_config(name):
        ensure(repair and "proxy_pass http://127.0.0.1:3000;" in SITE.read_text()
               and f"server_name {name};" in SITE.read_text(), "站点已自定义或归属不明，拒绝覆盖。")


def publish_site(text):
    atomic(SITE, text, 0o644)
    if not LINK.is_symlink():
        LINK.symlink_to(SITE)
    reload_nginx()


@contextmanager
def site_transaction(name, repair=False):
    site_guard(name, repair)
    old = SITE.read_bytes() if SITE.exists() else None
    enabled = LINK.is_symlink()
    marker = MARK.read_bytes()
    if old:
        atomic(APP / "nginx.previous", old)
    try:
        yield
    except BaseException:
        atomic(MARK, marker)
        if old is None:
            SITE.unlink(missing_ok=True)
        else:
            atomic(SITE, old, 0o644)
        if not enabled:
            LINK.unlink(missing_ok=True)
        elif not LINK.is_symlink():
            LINK.symlink_to(SITE)
        reload_nginx()
        print("已恢复原站点。")
        raise


def dns(name):
    addresses = sorted({x[4][0] for x in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)})
    ensure(addresses, "域名未解析。")
    print("DNS：", ", ".join(addresses))


def probe(name):
    dns(name)
    path = WEB / ".well-known/acme-challenge"
    ensure(path.resolve() == path, "验证路径不应为链接。")
    for directory in (WEB, WEB / ".well-known", path):
        if not directory.exists():
            directory.mkdir()
            directory.chmod(0o755)
    token = secrets.token_hex(16)
    file = path / token
    atomic(file, token, 0o644)
    try:
        result = run("curl", "-q", "-fsS", "--max-time", "12", "--max-filesize", "128",
                     f"http://{name}/.well-known/acme-challenge/{token}", check=False)
        ensure(result == token, "域名 HTTP 验证失败，请检查解析、80 端口和代理规则。")
    finally:
        file.unlink(missing_ok=True)


def check_https(name):
    for origin in (name, None):
        for _ in range(4):
            if http(f"https://{name}/login", 200, origin) and http(f"https://{name}/api/keys", 401, origin):
                break
            time.sleep(1)
        else:
            raise Error("源站或公网 HTTPS / 鉴权检查失败。")


def cert_file(name):
    return LE / "live" / name / "fullchain.pem"


def cert_days(name):
    end = run("openssl", "x509", "-in", str(cert_file(name)), "-noout", "-enddate")
    expires = datetime.strptime(end.removeprefix("notAfter="), "%b %d %H:%M:%S %Y GMT")
    return (expires.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).days


def cert_owned(name):
    renewal = LE / "renewal" / (name + ".conf")
    ensure(not renewal.is_symlink() and renewal.is_file() and
           str(WEB) in renewal.read_text(), "未识别到本面板的 Certbot 续期配置。")
    ensure(cert_file(name).exists(), "证书记录不完整，请检查 Certbot 证书目录。")
    san = run("openssl", "x509", "-in", str(cert_file(name)), "-noout", "-ext", "subjectAltName")
    ensure(san.splitlines()[1:] and [s.strip() for s in san.splitlines()[1:]] == ["DNS:" + name],
           "证书非面板独占，拒绝操作。")


def cert_exists(name):
    paths = (LE / "live" / name, LE / "archive" / name, LE / "renewal" / (name + ".conf"))
    return any(p.exists() or p.is_symlink() for p in paths)


def issue(name, force=False):
    run("certbot", "certonly", "--non-interactive", "--webroot", "-w", str(WEB),
        "-d", name, "--cert-name", name, "--deploy-hook", "systemctl reload nginx",
        "--force-renewal" if force else "--keep-until-expiring", timeout=240)


def change_domain(name):
    new = valid_domain(input("已解析的新面板域名：").strip().lower())
    ensure(new != name, "域名没有变化。")
    dns(new)
    if cert_exists(new):
        cert_owned(new)
        ensure((APP / "issued" / new).is_file(), "新域名已有其他证书，拒绝接管。")
    confirm(f"从 {name} 切换到 {new}？旧证书将保留。")
    with site_transaction(name):
        old = site_config(name)
        publish_site(old + site_config(new, challenge=True))
        probe(new)
        issue(new)
        (APP / "issued").mkdir(mode=0o700, exist_ok=True)
        atomic(APP / "issued" / name, name)
        atomic(APP / "issued" / new, new)
        publish_site(old + site_config(new))
        check_https(new)
        publish_site(site_config(new))
        check_https(new)
        atomic(MARK, f"{identity()[0]} {new} {CHECKSUM}\n")
    print(f"已切换至 https://{new}/login，原证书保留。")


def ssl_action(name, action):
    if action == "ssl":
        print(run("openssl", "x509", "-in", str(cert_file(name)), "-noout", "-subject", "-issuer", "-dates"))
        print("剩余天数：", cert_days(name), "自动续期：", timer())
        return
    if action not in ("ssl repair", "ssl reissue") or cert_exists(name):
        cert_owned(name)
    if action in ("ssl test", "ssl renew"):
        run("certbot", "renew", "--non-interactive", "--cert-name", name,
            *(["--dry-run"] if action == "ssl test" else []), timeout=240)
        if action == "ssl renew":
            reload_nginx()
        print("模拟续期成功。" if action == "ssl test" else "已检查续期，未到期时不会强制签发。")
        return
    force = action == "ssl reissue"
    confirm("强制重新签发可能触发签发限额，继续？" if force else "修复面板证书配置和自动续期？")
    with site_transaction(name, repair=True):
        publish_site(site_config(name, challenge=not cert_file(name).exists()))
        probe(name)
        issue(name, force)
        publish_site(site_config(name))
        run("systemctl", "enable", "--now", "certbot.timer")
        check_https(name)
    print("证书及 HTTPS 检查通过。")


def timer():
    try:
        return "运行中" if run("systemctl", "is-active", "certbot.timer", check=False) == "active" else "未运行"
    except Error:
        return "无法读取"


def status(name):
    print(f"管理工具 v{VERSION} · {identity()[0]} · 镜像 {IMAGE}")
    print(f"地址：https://{name}/login")
    if REMOVED.exists():
        print("状态：已卸载，数据已保留。")
        return
    def state():
        obj = container()
        if not obj:
            return "容器不存在"
        if not obj["State"]["Running"]:
            return obj["State"]["Status"]
        started = datetime.fromisoformat(obj["State"]["StartedAt"][:19]).replace(tzinfo=timezone.utc)
        elapsed = int((datetime.now(timezone.utc) - started).total_seconds()) // 60
        return f"运行中 {elapsed // 1440} 天 {elapsed // 60 % 24} 小时 {elapsed % 60} 分钟"
    def memory():
        obj = container()
        if obj and obj["State"]["Running"]:
            return run("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", SERVICE)
        return "未运行"
    def space():
        usage = shutil.disk_usage(APP)
        return f"可用 {usage.free / 2**30:.1f} / {usage.total / 2**30:.1f} GiB"
    def recent():
        items = backups()
        return items[0].name if items else "暂无"
    for label, fn in (("管理员", lambda: config()["ADMIN_USERNAME"]), ("状态", state),
                      ("证书剩余天数", lambda: cert_days(name)), ("自动续期", timer),
                      ("内存", memory), ("磁盘", space), ("最近备份", recent)):
        try:
            print(f"{label}：{fn()}")
        except (Error, OSError, ValueError, KeyError):
            print(f"{label}：无法读取")


def health(name, quick=False):
    def bindings():
        ports = container()["HostConfig"]["PortBindings"]
        return ports == {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3000"}]}
    def sql():
        check_db(active())
        return True
    checks = [
        ("本机登录页 200", lambda: http(LOCAL + "/login", 200)),
        ("未登录 API 401", lambda: http(LOCAL + "/api/keys", 401)),
        ("HTTP 跳转", lambda: http(f"http://{name}/login", 301)),
        ("源站 HTTPS", lambda: http(f"https://{name}/login", 200, name)),
        ("公网 HTTPS", lambda: http(f"https://{name}/login", 200)),
        ("公网接口鉴权", lambda: http(f"https://{name}/api/keys", 401)),
    ]
    if not quick:
        checks.extend([
            ("Docker Compose", lambda: run("docker", "compose", "version")),
            ("面板容器", lambda: container()["State"]["Running"]),
            ("端口仅本机监听", bindings),
            ("配置权限和密钥", config),
            ("SQLite 完整性、数据卷与迁移", sql),
            ("Nginx 配置", lambda: run("nginx", "-t") is not None and LINK.resolve() == SITE),
            ("域名解析", lambda: socket.getaddrinfo(name, 443)),
            ("证书有效期超过 7 天", lambda: cert_days(name) >= 7),
            ("续期定时器", lambda: timer() == "运行中"),
            ("磁盘可用空间超过 1 GiB", lambda: shutil.disk_usage(APP).free > 2**30),
        ])
    failed = 0
    for label, fn in checks:
        try:
            ok = bool(fn())
        except (Error, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            ok = False
        print("[通过]" if ok else "[失败]", label)
        failed += not ok
    if not quick and not backups():
        print("[提示] 暂无备份，建议执行 owm backup。")
    ensure(not failed, f"{failed} 项检查失败。")
    print(f"{len(checks)} 项检查通过。")


def logs(follow):
    ensure(container(), "面板容器不存在。")
    # Only show recognized startup messages; arbitrary error messages may contain secrets.
    args = ["docker", "logs", "--tail", "100", "--timestamps"]
    if follow:
        args.append("--follow")
    with subprocess.Popen([*args, SERVICE], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace") as proc:
        try:
            for line in proc.stdout:
                timestamp, _, body = line.partition(" ")
                if not re.fullmatch(r"[0-9T:.\-Z]+", timestamp):
                    timestamp = ""
                safe = re.fullmatch(r"(?:[✓▲] )?(?:Ready in \d+ms|Next\.js [\d.]+|"
                                    r"All migrations have been successfully applied\.|"
                                    r"No pending migrations to apply\.|"
                                    r"\d+ migrations found in prisma/migrations)", body.strip())
                message = "错误（内容已隐藏）" if re.search("error|failed", body, re.I) else "其他日志（已隐藏）"
                print(timestamp, safe[0] if safe else message, flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()


def reinstall(name):
    config()
    path = volume_path(volume_name())
    check_db(path / "app.db")
    obj = container()
    confirm("保留现有数据库、账号和域名，重新创建面板容器和站点？")
    if not REMOVED.exists():
        backup()
    try:
        with site_transaction(name):
            up()
            publish_site(site_config(name))
            check_https(name)
            REMOVED.unlink(missing_ok=True)
    except BaseException:
        if not obj and container():
            compose("rm", "--stop", "--force", SERVICE)
        elif obj and not obj["State"]["Running"]:
            compose("stop", SERVICE)
        raise
    print("重装成功。")


def uninstall(name, purge):
    site_guard(name)
    config()
    vol = volume_name()
    if not REMOVED.exists():
        volume_path(vol)
    obj = container()
    if purge:
        print("彻底卸载：删除面板容器、数据库卷、账号配置及 CLI。备份默认保留。")
        ensure(input("再次输入当前面板域名确认：").strip() == name, "域名不匹配，取消。")
        confirm("确认永久删除面板数据？")
        delete_cert = input("删除当前面板专属证书？默认保留，输入 DELETE 确认：") == "DELETE"
        delete_backups = input("永久删除本工具生成的备份（含卸载前备份）？默认保留，输入 DELETE 确认：") == "DELETE"
        if delete_cert:
            cert_owned(name)
        owned_volumes = sorted({VOLUME, vol, *recorded_volumes()} &
                               set(run("docker", "volume", "ls", "-q").splitlines()))
        for owned in owned_volumes:
            volume_path(owned)
            users = run("docker", "ps", "-a", "--filter", "volume=" + owned, "--format", "{{.Names}}")
            ensure(set(users.splitlines()) <= {SERVICE}, "数据卷被其他容器使用，拒绝删除。")
    else:
        ensure(not REMOVED.exists(), "面板已卸载。")
        confirm("备份后移除面板容器和站点？保留数据、证书和 CLI。")
    if not REMOVED.exists():
        backup()
    if purge and delete_backups:
        for folder in backups():
            verify(folder)
    with site_transaction(name):
        LINK.unlink(missing_ok=True)
        SITE.unlink(missing_ok=True)
        reload_nginx()
        if obj:
            compose("rm", "--stop", "--force", SERVICE)
        atomic(REMOVED, name)
    if not purge:
        print("面板已卸载，使用 owm reinstall 可恢复。")
        return
    # Delete only volumes recorded by this installation, never use down -v or prune.
    for owned in owned_volumes:
        run("docker", "volume", "rm", owned)
    network = PROJECT + "_default"
    if network in run("docker", "network", "ls", "--format", "{{.Name}}").splitlines():
        net = json.loads(run("docker", "network", "inspect", network))[0]
        labels = net.get("Labels") or {}
        if (not net.get("Containers") and labels.get("com.docker.compose.project") == PROJECT
                and labels.get("com.docker.compose.network") == "default"):
            run("docker", "network", "rm", network)
    if not run("docker", "ps", "-aq", "--filter", "ancestor=" + IMAGE):
        run("docker", "image", "rm", IMAGE, check=False)
    if delete_cert:
        run("certbot", "delete", "--non-interactive", "--cert-name", name)
    if delete_backups:
        for folder in backups():
            verify(folder)
            for item in (*FILES, "manifest.json"):
                (folder / item).unlink()
            folder.rmdir()
    for rescue in APP.glob("recovery-*"):
        if (re.fullmatch(r"recovery-[a-f0-9]{16}", rescue.name) and
                rescue.is_dir() and not rescue.is_symlink()):
            for key in (".env", "docker-compose.yml"):
                (rescue / key).unlink(missing_ok=True)
            if not any(rescue.iterdir()):
                rescue.rmdir()
    for item in (ENV, YAML, MARK, REMOVED, APP / "site-created", APP / "nginx.previous",
                 APP / "volumes", APP / ".first-login"):
        item.unlink(missing_ok=True)
    issued = APP / "issued"
    if issued.is_dir() and not issued.is_symlink():
        for entry in issued.iterdir():
            if DOMAIN.fullmatch(entry.name) and entry.is_file() and not entry.is_symlink():
                entry.unlink()
        if not any(issued.iterdir()):
            issued.rmdir()
    if not any(APP.iterdir()):
        APP.rmdir()
    for folder in (WEB / ".well-known/acme-challenge", WEB / ".well-known", WEB):
        if folder.resolve() == folder and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if CLI.is_file() and not CLI.is_symlink() and CLI.read_bytes() == Path(__file__).read_bytes():
        CLI.unlink()
    print("已清除面板数据。保留系统服务、其他站点和未选择删除的备份及证书。")


def recorded_volumes():
    path = APP / "volumes"
    if not path.exists():
        return []
    private(path)
    names = path.read_text().splitlines()
    ensure(all(re.fullmatch(VOLUME + "_[a-f0-9]{16}", n) for n in names), "卷记录不正确。")
    return names


COMMANDS = {
    "status": "安装与运行状态", "start": "启动面板", "stop": "停止面板", "restart": "重启面板",
    "logs": "最近日志（脱敏）", "logs -f": "跟踪日志（Ctrl+C 返回）", "stats": "资源占用",
    "info": "查看登录信息", "user": "管理员用户名", "user change": "修改用户名",
    "password": "手动修改密码", "password reset": "随机重置密码", "sessions": "会话信息",
    "logout-all": "注销所有会话", "session-timeout": "修改登录有效期",
    "domain": "当前域名", "domain change": "更换域名", "domain check": "检查 DNS 和 HTTP 验证",
    "ssl": "查看证书", "ssl renew": "按需续期", "ssl reissue": "强制重新签发",
    "ssl test": "模拟续期", "ssl repair": "修复证书", "nginx test": "检查 Nginx",
    "nginx repair": "修复面板站点", "backup": "创建备份", "backup list": "备份列表",
    "backup verify": "校验备份", "restore": "恢复备份", "doctor": "全面健康检查",
    "test": "部署验收", "version": "版本信息", "reinstall": "保留数据重装",
    "uninstall": "卸载并保留数据", "uninstall --purge": "彻底卸载",
}


def dispatch(cmd):
    if cmd == "--check-install":
        identity()
        config()
        volume_name()
        return
    ensure(cmd in COMMANDS, "无此命令，请执行 owm help。")
    if cmd == "version":
        print(f"OWM CLI v{VERSION}，支持面板镜像 {IMAGE}")
        return
    if not MARK.exists() and cmd == "status":
        print("未完成安装或未安装。")
        return
    _, name = identity()
    if cmd == "status":
        status(name)
    elif cmd == "info":
        print(f"https://{name}/login\n用户名：{config()['ADMIN_USERNAME']}（忘记密码：owm password reset）")
    elif cmd == "user":
        print(config()["ADMIN_USERNAME"])
    elif cmd == "sessions":
        sessions(active())
    elif cmd in ("user change", "password", "password reset", "logout-all", "session-timeout"):
        change_account(cmd)
    elif cmd in ("start", "stop", "restart"):
        active()
        obj = container()
        if not obj and cmd == "start":
            up()
        else:
            ensure(obj, "找不到面板容器，请用 owm start。")
            compose(cmd, SERVICE)
            if cmd != "stop":
                ready()
        print("操作成功。")
    elif cmd.startswith("logs"):
        logs(cmd.endswith("-f"))
    elif cmd == "stats":
        ensure(container(), "容器不存在。")
        print(run("docker", "stats", "--no-stream", SERVICE))
    elif cmd == "domain":
        print(name)
    elif cmd == "domain check":
        probe(name)
        print("域名验证通过。")
    elif cmd == "domain change":
        active()
        change_domain(name)
    elif cmd.startswith("ssl"):
        ensure(not REMOVED.exists(), "面板已卸载。")
        ssl_action(name, cmd)
    elif cmd == "nginx test":
        run("nginx", "-t")
        print("Nginx 语法检查通过。")
    elif cmd == "nginx repair":
        active()
        confirm("备份并重建面板专属站点？")
        with site_transaction(name, repair=True):
            publish_site(site_config(name))
            check_https(name)
        print("站点已修复。")
    elif cmd == "backup":
        backup()
    elif cmd in ("backup list", "backup verify", "restore"):
        select_backup(cmd)
    elif cmd in ("doctor", "test"):
        health(name, cmd == "test")
    elif cmd == "reinstall":
        reinstall(name)
    elif cmd.startswith("uninstall"):
        uninstall(name, cmd.endswith("--purge"))


def menu():
    for index, (cmd, title) in enumerate(COMMANDS.items(), 1):
        if cmd in ("status", "info", "domain", "backup", "doctor", "reinstall"):
            print()
        print(f"{index:2}. owm {cmd:<19} {title}")
    print("\n 0. 退出")


def execute(cmd):
    if cmd == "--check-install":
        # The calling installer already owns this lock; validation is read-only.
        return dispatch(cmd)
    # Only hold the installer lock during operations, not while the menu is idle.
    with LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("其他安装或管理操作进行中。") from None
        dispatch(cmd)


def report(cmd):
    try:
        execute(cmd)
        return 0
    except Error as exc:
        print("提示：", exc, file=sys.stderr)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, IndexError):
        print("读取文件、数据库或系统服务失败，请核对安装记录、权限及 owm doctor。", file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print("\n已中断。", file=sys.stderr)
    return 1


def main(args):
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", LC_ALL="C.UTF-8",
                      DOCKER_HOST="unix:///var/run/docker.sock")
    os.chdir("/")
    if args in (["help"], ["--help"], ["-h"]):
        print(f"Outline Web Manager v{VERSION} · 不带参数打开菜单")
        menu()
        return 0
    ensure(os.geteuid() == 0, "请以 root 执行。")
    if args:
        return report(" ".join(args))
    while True:
        print(f"\n===== Outline Web Manager v{VERSION} =====")
        report("status")
        menu()
        choice = input("请选择编号：").strip()
        if choice == "0":
            return 0
        if choice in map(str, range(1, len(COMMANDS) + 1)):
            cmd = list(COMMANDS)[int(choice) - 1]
            if report(cmd) == 0 and cmd == "uninstall --purge":
                return 0
            input("按回车返回菜单…")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (EOFError, KeyboardInterrupt):
        sys.exit(130)
    except Error as error:
        sys.exit(str(error))
