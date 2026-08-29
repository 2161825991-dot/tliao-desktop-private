# t聊 Relay 单机内部测试部署

本目录用于一台 Ubuntu 22.04 x86_64 服务器的内部测试部署。它不是正式的
腾讯云双节点、托管PostgreSQL/Redis方案，也不能替代备案、KMS、CLS、CLB和
商店发布前的法律材料。

## 安全边界

- 公网只开放SSH 22、HTTP 80和HTTPS/WSS 443。
- Relay API不映射宿主机端口，只能经Caddy访问。
- PostgreSQL和Redis仅位于Docker内部网络，不发布端口。
- 正式配置关闭FastAPI文档和OpenAPI入口。
- `.env`必须为`0600`，不得提交、复制到诊断包或写入日志。
- Caddy自动申请和续期公开TLS证书；主机名必须先解析到服务器公网IP。
- `privacy.html`和`terms.html`明确标记为内部测试稿，不能直接用于应用商店。

## 目录约定

```text
/srv/tliao/apps/tliao/relay   Relay代码与Compose
/srv/tliao/data/docker        Docker数据
/srv/tliao/backups/relay      PostgreSQL备份
/srv/tliao/secrets            服务器秘密材料
```

## 首次部署

```bash
cd /srv/tliao/apps/tliao/relay
cp production.env.example .env
chmod 600 .env
# 编辑.env；所有秘密必须独立随机生成，禁止使用示例值。
./deploy/deploy.sh
```

部署后必须验证：

```bash
curl --fail https://<hostname>/healthz
curl --fail https://<hostname>/readyz
test "$(curl -sS -o /dev/null -w '%{http_code}' https://<hostname>/docs)" = 404
docker compose --env-file .env ps
docker compose --env-file .env exec -T postgres pg_isready -U relay -d relay
docker compose --env-file .env exec -T redis redis-cli ping
```

## 备份

`backup.sh`使用PostgreSQL自定义格式生成一致性逻辑备份，默认保留14天。首次
部署后安装并启动Timer：

```bash
sudo install -m 0644 deploy/tliao-relay-backup.service /etc/systemd/system/
sudo install -m 0644 deploy/tliao-relay-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tliao-relay-backup.timer
./deploy/backup.sh
```

恢复必须在隔离数据库中先演练，不能直接覆盖线上库：

```bash
createdb relay_restore_test
pg_restore --exit-on-error --clean --if-exists --no-owner \
  --dbname=relay_restore_test /path/to/relay-<timestamp>.dump
```

## 当前功能限制

生产模式的邮箱Provider在配置真实SMTP/腾讯云SES前会拒绝发送验证码。不得为绕过
该限制在公网启用`TLIAO_DEV_EXPOSE_EMAIL_CODE`或把服务切到development。健康检查、
Hub连接和密文路由可以先验收；手机账号登录需在邮件Provider完成后开放。
