# uu.conf 唯一基准

本仓库当前唯一认可的 Shadowrocket 主配置基准如下。

- 基准日期：2026-12-14（北京时间）
- 基准标识：uu-baseline-2026-12-14
- 仓库：instarrys-bit/default
- 分支：main
- 配置文件：modules/uu.conf
- 基准提交：27de50d54919422a0385dead0295e818c4d8276b
- 配置文件 Blob SHA：a8d0a7c7e911318c93da8edf83a9ccbf87b3ba42
- 文件行数：2437

## DNS 基准

```ini
dns-server = https://cloudflare-dns.com/dns-query#proxy, https://dns.google/dns-query#proxy
fallback-dns-server = system
proxy-dns-server = system
dns-direct-system = true
dns-direct-fallback-proxy = false
allow-dns-svcb = true
```

## 本基准的精确 Apple 代理规则

```ini
DOMAIN,contacts.fe2.apple-dns.net,PROXY
DOMAIN,caldav.fe2.apple-dns.net,PROXY
```

## 保护原则

1. `modules/uu.conf` 是唯一主配置文件。
2. 后续所有修改、审查和回滚均以本文件记录的基准提交及 Blob SHA 为起点；如主分支已发生后续授权修改，应先核对变更，不得盲目覆盖。
3. 未经用户明确授权，不得修改 `uu.conf`。
4. 自动化仅可处理规则集，不得改写 `uu.conf` 中的用户规则、代码或原有功能。
5. 每次修改后必须重新读取文件并核验 Blob SHA；明确区分 GitHub 提交成功与手机端订阅刷新。

## 恢复方式

如需恢复此基准，应从提交 `27de50d54919422a0385dead0295e818c4d8276b` 取回 `modules/uu.conf`，并在覆盖前核对当前文件状态。
