# 香港备用线路（server/relay）

有的国内网络按域名拦 evotracker.cn。Evo 连不上时改连 `*.cnevo.cn`，由阿里云香港的这台服务器原样转给 evotracker.cn 上对应的服务器（Cloudflare）。为什么这样做、用户定了什么，见 `docs/底座.md`「香港备用线路」。

## 服务器

- 阿里云轻量应用服务器，中国香港，**通用型**（BGP 中国优化线路，不是国际型），2 vCPU / 2 GiB / 40 GiB，Ubuntu 24.04，56 元 / 月、自动续费（2026-12-04 用户买的）
- 公网 IP `47.242.57.106`；域名 `cnevo.cn`（阿里云注册、阿里云解析，一条 A 记录：主机记录 `*` → 这个 IP）
- **只做转发**（用户定的）：不在上面跑别的东西
- 登录：只能用钥匙（密码登录关着），钥匙只在开发电脑上（`%USERPROFILE%\.ssh\evo_hk`，阿里云控制台里绑的公钥叫 `evo-hk`）

```powershell
ssh -i $HOME\.ssh\evo_hk root@47.242.57.106
```

## 转发什么

| 子域名 | 转给 |
|---|---|
| `account.cnevo.cn` | `account.evotracker.cn`（登录、云备份） |
| `pool.cnevo.cn` | `pool.evotracker.cn`（素材池）；传图（`POST /v1/items`）不转、回 503（2026-12-05：这台的公网带宽只有约 1 Mbit/s，被传图挤满了，见 `docs/底座.md`「香港备用线路」"12-05 被挤满"） |
| `community.cnevo.cn` | `community.evotracker.cn`（方案分享） |
| `stats.cnevo.cn` | `stats.evotracker.cn`（地图轮换、全体玩家、猎杀线、训练赛积分、反馈版、发送日志、匿名统计） |
| `dl.cnevo.cn` | `dl.evotracker.cn` 上的 `notice.json`、`latest.json`、`esports.json`、`esports_test.json`、`finance.json`、`esports/logos/*`、`promo/*`（赞助位的清单和图片，2026-12-03 加的）；别的（安装包、补丁包）回 404 |

别的子域名、直接用 IP 访问：没有证书，握手就失败，不转发。**以后新加连 evotracker.cn 的功能，在 `Caddyfile` 里加上它的子域名（或 dl 上的文件）再部署**（AGENTS.md 的规矩）。DNS 是 `*`，不用另加记录；Caddy 重新加载以后会自己给新的子域名申请证书。

每个转出去的请求带两个头：`X-Evo-Client-IP`（玩家的真实 IP）、`X-Evo-Relay`（口令）。玩家自己带了这两个头也会被换掉；`X-Forwarded-*` 去掉。

## Worker 那边（第 2 步，2026-12-04 部署）

按 IP 限速的 Worker 不能直接用 `CF-Connecting-IP`：经香港来的都是这台服务器的 IP，会互相挡住。它们都 import 这里的 `client_ip.js`：口令和 Worker 的 secret `RELAY_SECRET` 对上时用 `X-Evo-Client-IP`，否则（直连、口令不对、没设口令）照旧用 `CF-Connecting-IP`。用它的：`evo-account`（发验证码、登录、其余接口的限速）、`evo-pool`、`evo-community`（转给账户服务器时带上玩家的 IP，素材池的人机验证）、`evo-stats`（反馈版、发送日志的限速）、`evo-squad`（组队大厅，还没部署：建车按 IP 限速、转给账户服务器时带上玩家的 IP）。**以后新的 Worker 要按 IP 限速，也用它、也存 `RELAY_SECRET`**。测试 `node server/relay/test.mjs`。

四个 Worker 的 `RELAY_SECRET` 是直接从服务器读出来存进去的（不经过屏幕），在 `server\<名字>` 里：

```bash
ssh -i ~/.ssh/evo_hk root@47.242.57.106 "sed -n 's/^EVO_RELAY_SECRET=//p' /etc/caddy/relay.env | tr -d '\n'" | wrangler secret put RELAY_SECRET
```

## 服务器上的文件

| 服务器上 | 仓库里 |
|---|---|
| `/etc/caddy/Caddyfile` | `server/relay/Caddyfile` |
| `/etc/systemd/system/caddy.service.d/relay.conf` | `server/relay/relay.conf` |
| `/etc/caddy/relay.env`（口令 `EVO_RELAY_SECRET=…`，64 位十六进制，只有 root 能读） | 不进仓库 |
| `/etc/caddy/Caddyfile.default`（装 Caddy 时自带的，留着备查） | — |

Caddy 是从它官方的软件源装的（`dl.cloudsmith.io/public/caddy/stable`），2026-12-04 装的是 2.11.9；系统自动装安全更新（unattended-upgrades），Caddy 跟着 `apt upgrade` 更新。证书是 Let's Encrypt 的，Caddy 自己续。

## 改了 Caddyfile 以后部署

在 `E:\Evo-Apex\Evo` 里（不用开 `.venv`）：

```powershell
scp -i $HOME\.ssh\evo_hk server\relay\Caddyfile root@47.242.57.106:/etc/caddy/Caddyfile
```

```powershell
ssh -i $HOME\.ssh\evo_hk root@47.242.57.106 "caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && systemctl reload caddy && systemctl is-active caddy"
```

最后一行是 `Valid configuration` 和 `active` 就对了。改了 `relay.conf` 或口令要 `systemctl daemon-reload && systemctl restart caddy`（`reload` 不会重新读环境变量）。

## 查看

- 在不在跑：`systemctl status caddy`
- 出错记录（只记出错，不记每个请求）：`journalctl -u caddy -n 50 --no-pager`
- 从外面试：`curl -s https://account.cnevo.cn/v1/me` 回 `{"ok":false,"error":"signed_out"}`；`curl -sI https://dl.cnevo.cn/notice.json` 回 200；`curl -sI https://dl.cnevo.cn/Evo-0.8.1-win64.zip` 回 404；`curl -s -X POST --data-binary x https://pool.cnevo.cn/v1/items` 回 503 `relay_no_upload`（传图不转）
- 带宽（这台的公网只有约 1 Mbit/s，2026-12-05 测的）：每秒采一次网卡 `awk '/eth0/{print $2, $10}' /proc/net/dev`（收、发的字节数，前后相减）；玩家连接数 `ss -tn state established "( sport = :443 )" | wc -l`

## 换口令

服务器上 `echo "EVO_RELAY_SECRET=$(openssl rand -hex 32)" > /etc/caddy/relay.env && chmod 600 /etc/caddy/relay.env && systemctl restart caddy`，再照上面那条命令把新口令存进四个 Worker。换的那一两分钟里口令对不上，经香港来的请求会被当成同一个 IP 限速（不会被拒绝）。口令不要打印到屏幕、不要写进仓库。

## 怎么确认 Worker 认的是玩家的 IP（12-04 这样验的）

Cloudflare 的限速换一条连接就重新数，单看"被限住了没有"说明不了问题。办法是让两个"玩家"都经这里转发：服务器本机 `curl --resolve account.cnevo.cn:443:127.0.0.1`（玩家 IP 是 127.0.0.1）在一条连接里连发 40 次空的 `POST /v1/login`，后 20 次回 429；同一分钟里开发电脑经 `account.cnevo.cn` 发照样回 400（`bad_email`），服务器本机再发还是 429。口令没对上的话两边都是这台服务器的 IP、会一起被限。`stats.cnevo.cn/v1/logs`（一分钟 3 次）同样。空的登录、坏的日志包都不会发信、不会存东西。
