# Outline Web Manager · v1.1.0

## 一键安装（仅管理面板）

v1.1.0 只安装管理面板及其依赖。Outline Server 由你独立安装，可同机也可异机，可先装面板。安装器不安装或管理 Outline Server、Watchtower，不读取服务器管理文件，不配置或探测其管理端口。旧版 v1.0.0 为整套安装，不要用旧命令。

适用：Debian 12/13 或 Ubuntu 22.04/24.04、systemd、x86_64、root SSH、curl，建议至少 1 GB 内存、4 GiB 可用空间。已有 Docker 时应有 Compose 插件。使用未占用的 TCP 80、443、3000。已有面板、同名容器或项目数据时拒绝重新安装。本脚本不是迁移或卸载工具。

1. 将子域名解析到面板 VPS。首次建议 DNS only。云防火墙允许 SSH、80/443 TCP，不对外开放 3000。若 UFW 正在运行，脚本仅添加 80/443 TCP；不会启用原先禁用的防火墙。
2. 阅读 [Let's Encrypt 订户协议](https://letsencrypt.org/repository/)。输入域名即同意自动申请证书及续期，不登记邮箱。仅输入域名，不带协议或路径。
3. 在 VPS 运行以下命令。不要使用 `bash -x` 或录屏。立即保存仅在终端显示一次的随机账号密码。

```bash
curl -fsSL https://raw.githubusercontent.com/HoganReade/outline-web-manager-dist/v1.1.0/install.sh -o /root/owm-panel.sh && echo 'b6f97a356abcd21ba883535c4167d0edc49c8d2bcf76347c1a00276446cc68b5  /root/owm-panel.sh' | sha256sum -c - && bash /root/owm-panel.sh
```

脚本按需安装 Docker、配置 Nginx 和 Certbot，校验并导入预构建面板镜像。仅监听回环地址，使用 SQLite 持久化卷。安装自检验证登录、初始未绑定状态、注销和 HTTPS 鉴权；不连接 Outline Server。

登录后进入「更多 → 设置 → 修改管理服务器」，粘贴你独立安装时获得的管理 JSON，点「保存并连接」。确认密钥和流量能加载。管理 API 应允许面板容器访问；同机时不要把宿主机地址改为容器的 127.0.0.1。使用 Cloudflare 代理时建议 Full (strict) 并绕过面板缓存。

同版本同域名未完成安装可重试。生成凭据后中断时 `/opt/outline_web_manager/.first-login` 暂存为 root 专用，成功交付后删除。不要发送该文件、.env、管理 JSON 或访问密钥。

安装器 SHA-256：`b6f97a356abcd21ba883535c4167d0edc49c8d2bcf76347c1a00276446cc68b5`。本次只更新安装流程，复用固定提交中的原面板镜像 `1.0.0-amd64`，不下载或执行旧安装器。
