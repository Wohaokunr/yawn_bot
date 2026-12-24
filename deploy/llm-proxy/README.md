# YawnBot 的 LLM 代理池

这是可选的独立 Compose 服务。只加入现有的 `yawnbot-internal` 网络，不发布宿主机端口。应用通过 HTTP CONNECT 访问上游，目标站点的 TLS 证书由 SDK 校验。

## 部署

在 Linux x86-64 主机把本目录复制到 `/opt/yawnbot/llm-proxy`。在该目录按以下步骤操作。构建上下文只允许已校验的二进制和 CA 根证书。

```sh
set -eu
umask 077
mkdir -p state
printf 'POOL_UID=%s\nPOOL_GID=%s\n' "$(id -u)" "$(id -g)" > .env
curl -fLSs https://github.com/MetaCubeX/mihomo/releases/download/v1.19.35/mihomo-linux-amd64-compatible-v1.19.35.gz -o mihomo.gz
echo '798912cbd19709af3851cfa774870c60750f6475d78dbf3379b56c68cd81ed6f  mihomo.gz' | sha256sum -c -
gzip -dc mihomo.gz > mihomo
cp /etc/ssl/certs/ca-bundle.crt ca-certificates.crt
cp -n config.example.yaml config.yaml
```

Debian 系统的证书文件通常在 `/etc/ssl/certs/ca-certificates.crt`。只在服务器私有的 `config.yaml` 填写可信的 HTTPS 订阅和随机口令，按订阅命名调整筛选条件。应用配置中设置 `AI_PROXY_URL=http://yawn:口令@llm-proxy:7890`，在管理台勾选提供商。订阅、口令、缓存均不得提交。运行 `docker compose up -d --build`，然后重启应用并从模型档位测试。

## 选路与排查

示例仅放行 `api.openai.com`。增加其他提供商时，在末尾的拒绝规则之前添加精确域名规则。节点名称不能证明实际出口地区，请核实供应商与服务可用范围。

每 6 小时刷新订阅，每 5 分钟向模型列表发送不带密钥的 HTTPS HEAD 请求，期望返回 401，超时 5 秒。按可用节点的延迟选路，当前节点失效或慢超过 80 ms 才更换，避免来回切换。新连接使用新节点，已开始的流不会迁移。401 只验证入口，不能证明密钥、额度或模型权限可用。

检查服务用 `docker compose ps`。容器内的只读诊断需求可通过同一网络命名空间访问 `127.0.0.1:9090/proxies/LLM` 的 `now` 字段，请勿对外开放控制接口。更新配置后执行 `docker compose up -d --force-recreate`。停用前先关闭提供商开关并重启应用，再运行 `docker compose down`。
