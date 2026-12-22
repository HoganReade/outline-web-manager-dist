# Outline Web Manager · v1.2.0

## 一键安装（仅管理面板）

v1.2.0 安装管理面板、宿主机 `owm` 中文管理工具及其依赖。Outline Server 由你独立安装，可同机也可异机，可先装面板。安装器不安装或管理 Outline Server、Watchtower，不读取服务器管理文件，不配置或探测其管理端口。旧版 v1.0.0 为整套安装，不要用旧命令。

适用：Debian 12/13 或 Ubuntu 22.04/24.04、systemd、x86_64、root SSH、curl，建议至少 1 GB 内存、4 GiB 可用空间。已有 Docker 时应有 Compose 插件。使用未占用的 TCP 80、443、3000。已有 v1.1.0 纯面板请使用下方 `--cli-only` 命令；其他同名容器或项目数据不接管。

1. 将子域名解析到面板 VPS。首次建议 DNS only。云防火墙允许 SSH、80/443 TCP，不对外开放 3000。若 UFW 正在运行，脚本仅添加 80/443 TCP；不会启用原先禁用的防火墙。
2. 阅读 [Let's Encrypt 订户协议](https://letsencrypt.org/repository/)。输入域名即同意自动申请证书及续期，不登记邮箱。仅输入域名，不带协议或路径。
3. 在 VPS 上运行以下命令。校验通过才会启动安装器。不要使用 `bash -x` 或录屏。立即保存仅在终端显示一次的随机账号密码。

```bash
curl -fsSL https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.2.0/install.sh -o /root/owm-panel.sh && echo 'f77dae2a4f6f4b32c0e3565ba1ac1d728d706f21708deb126e976e14a661af1b  /root/owm-panel.sh' | sha256sum -c - && bash /root/owm-panel.sh
```

脚本按需安装 Docker、配置 Nginx 和 Certbot，校验并导入预构建面板镜像。仅监听回环地址，使用 SQLite 持久化卷。安装自检验证登录、初始未绑定状态、注销和 HTTPS 鉴权；不连接 Outline Server。

登录后进入「更多 → 设置 → 修改管理服务器」，粘贴你独立安装时获得的管理 JSON，点「保存并连接」。确认密钥和流量能加载。管理 API 应允许面板容器访问；同机时不要把宿主机地址改为容器的 127.0.0.1。使用 Cloudflare 代理时建议 Full (strict) 并绕过面板缓存。

同版本同域名未完成安装可重试。生成凭据后中断时 `/opt/outline_web_manager/.first-login` 暂存为 root 专用，成功交付后删除。不要发送该文件、.env、管理 JSON 或访问密钥。

## OWM CLI v1.2.0

仅支持未改动标准 Compose 模板的独立安装器 v1.1.0 / v1.2.0、root、本机 Docker Engine 及本地命名卷，不接管 v1.0.0、手工部署、远程 Docker 或共享卷。面板镜像仍为 1.0.0-amd64。无新增环境变量。

### 安装和原地接入

**已安装标准 v1.1.0 纯面板**：以 root 登录原 VPS，执行以下命令。仅校验安装记录、配置、Compose 指纹和 CLI 摘要后安装到 `/usr/local/bin/owm`，不会重启面板、重置密码、更换域名或重建数据库。同名不同内容拒绝覆盖。

```bash
curl -fsSL https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.2.0/install.sh -o /root/owm-panel.sh && echo 'f77dae2a4f6f4b32c0e3565ba1ac1d728d706f21708deb126e976e14a661af1b  /root/owm-panel.sh' | sha256sum -c - && bash /root/owm-panel.sh --cli-only
```

**全新安装**用上方一键命令，只输入域名；已完成安装时，同一命令自动接入菜单。安装器和 CLI 共用操作锁。CLI 需要宿主机的 Python 3、python3-bcrypt、Docker Compose、Nginx、Certbot 等，均由面板安装器提供。root 在任意目录输入 `owm` 打开菜单或 `owm help` 查看全部命令。没有自动更新或后台遥测。

| 命令（均以 owm 开头） | 说明 |
| --- | --- |
| `status`, `info`, `version`, `stats` | 安装状态、账号及地址、工具和镜像版本、资源占用 |
| `start`, `stop`, `restart`, `logs`, `logs -f` | 面板启停和最近 100 条/实时日志，未识别的内容隐藏；Ctrl+C 停止跟踪 |
| `user`, `user change`, `password`, `password reset` | 查看/修改用户名，隐藏输入新密码或随机生成并仅显示一次；不显示旧密码 |
| `sessions`, `logout-all`, `session-timeout` | 有效会话数、强制退出、设置 1–1440 分钟。账号和会话变更会清空会话并短暂停机 |
| `domain`, `domain check`, `domain change` | 当前域名、DNS/HTTP 验证、新域名签发和切换 |
| `ssl`, `ssl renew`, `ssl test`, `ssl reissue`, `ssl repair` | 证书状态、按需续期、模拟续期、强制签发、修复验证路径和续期服务。仅针对面板证书 |
| `nginx test`, `nginx repair` | 检查 Nginx、备份重建面板站点；重载会加载整机 Nginx 的有效配置 |
| `test`, `doctor` | 源站与公网验收、详细健康检查；失败时返回非零退出码，不需要管理员密码 |
| `backup`, `backup list`, `backup verify`, `restore` | 本地备份、列表、校验和交互式恢复 |
| `reinstall`, `uninstall`, `uninstall --purge` | 保留数据重建、可恢复卸载、彻底卸载 |

### 注意事项

- 切换前先解析新域名，保留旧域名解析。HTTP 验证需要 80 端口可直达；新旧域名并行验证 HTTPS 和匿名接口，失败时尝试回退站点。切换后旧站点停止服务，旧证书和 Certbot 记录保留，后续请自行核查不再使用的续期记录。强制签发可能触发限额。证书记录残缺、共享或站点归属不明时请人工检查。
- `owm backup` 使用 SQLite 在线快照，保存到 `/opt/backups/outline-web-manager/`，同时保留 .env、Compose、安装记录、Nginx 站点及校验清单。**本地备份含解密密钥，未额外加密**，仅限 root，异地存储前请加密。不会备份 TLS 私钥、镜像或 Outline Server；不自动清理旧卷或备份，注意磁盘容量。
- `owm restore` 用于本机同镜像恢复，不是迁移工具。按序号选择并校验，正常时先停面板备份；源库损坏需再次确认保留旧卷和配置。新卷启动检查失败尝试切回原卷。恢复数据库和对应 .env，注销旧会话，沿用当前域名及证书；使用备份时的用户名和密码。不会执行备份中的 Compose 或 Nginx 文件。
- `owm uninstall` 备份后移除容器和面板站点，保留 CLI、数据、配置与证书；用 `owm reinstall` 恢复。彻底卸载需输入域名并确认，仅移除面板专属资源，备份和当前专属证书默认保留，分别输入 DELETE 才删除。保留的证书会影响同域名全新安装。不会卸载共享软件、调整防火墙或操作 Outline Server、Watchtower。

安装器 SHA-256：`f77dae2a4f6f4b32c0e3565ba1ac1d728d706f21708deb126e976e14a661af1b`。CLI SHA-256：`b6e1072c959504d9025942599d0f945780b44f69eb39abee8f709a4d644f4eaa`。
