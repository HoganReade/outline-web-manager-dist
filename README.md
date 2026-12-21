# Outline Web Manager · VPS installer

仅用于空白 Debian 12/13、Ubuntu 22.04/24.04 x86_64 VPS，公网 IPv4，root SSH、curl、systemd、1 GB RAM、4 GiB 可用磁盘。先设置面板子域名的 A 记录，建议初次安装用 DNS only。云防火墙需允许 SSH、80/443 TCP 和 60312 TCP/UDP。

请先阅读 [Let's Encrypt 订户协议](https://letsencrypt.org/repository/)。执行并输入域名即同意脚本以无邮箱方式自动申请及续期。

```bash
curl -fsSL https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.0.0/install.sh -o /root/owm-install.sh && bash /root/owm-install.sh
```

安装 Docker、Nginx、Certbot、UFW、[Outline Server](https://github.com/OutlineFoundation/outline-server) 及 Watchtower，导入 AMD64 管理面板。UFW 保留当前 SSH 端口，放行上列服务端口，管理 API 仅供本机和专用桥接网络使用。安装成功后立即保管终端显示的随机凭据。若被中断，使用同域名重试；不支持重装或覆盖已有数据。

- 安装器 SHA-256：`f10c4d2e2d13959760ece988946b358f30da27918db411927a52260e748b5f60`
- 成品镜像为三个文件，按 aa、ab、ac 顺序拼接后由脚本自动校验并导入。不要单独解压。
- 不要公开 .env、.first-login、管理配置或访问密钥。
