# 国内备案线路（server/relay-cn）

有的国内网络（福州联通家宽、一些校园网）按域名把 evotracker.cn 和香港备用线路的 cnevo.cn 都拦了。这台在中国内地、域名 `evonote.cn` 做了 ICP 备案，Evo 前两条都连不上时改连 `*.evonote.cn`，由它转出去：先转 Cloudflare（`*.evotracker.cn`），连不上才转香港（`*.cnevo.cn`）。为什么这样做、用户定了什么，见 `docs/底座.md`「国内备案线路」。

**备案号下来以前不能对外开**（阿里云会拦没备案的域名）：不加解析、防火墙不开 80/443，只在服务器本机试（下面「上线前在服务器本机试」）。

## 服务器

- 阿里云轻量应用服务器，华东 1（杭州），通用型 BGP，2 vCPU / 2 GiB / 40 GiB，峰值 200 Mbps、不限流量，Ubuntu 24.04，包年包月 1 年 459 元（2026-12-05 用户买的；备案要求包年包月、大于 3 个月）
- 公网 IP `121.40.54.208`；域名 `evonote.cn`（阿里云注册、阿里云解析，持有人是用户本人，备案时不开隐私保护）
- **只做转发和一页首页**：不在上面跑别的东西
- 登录：只能用钥匙（密码登录关着），钥匙只在开发电脑上（`%USERPROFILE%\.ssh\evo_cn`，阿里云控制台里绑的公钥叫 `evo-cn`）

```powershell
ssh -i $HOME\.ssh\evo_cn root@121.40.54.208
```

## 转发什么

备案报的是"不提供交互服务"（用户定的：玩家自己写字、别人看得到的功能前期不走这条线路），所以比香港那台少：

| 子域名 | 转给（先 → 后） | 不转 |
|---|---|---|
| `account.evonote.cn` | `account.evotracker.cn` → `account.cnevo.cn`（登录、云备份） | 改昵称（`POST /v1/me`） |
| `pool.evonote.cn` | `pool.evotracker.cn` → `pool.cnevo.cn`（素材池） | —（传图转香港时香港自己回 503） |
| `stats.evonote.cn` | `stats.evotracker.cn` → `stats.cnevo.cn`（地图轮换、全体玩家、猎杀线、训练赛积分、发送日志、匿名统计） | 反馈版（`/v1/feedback…`） |
| `dl.evonote.cn` | `dl.evotracker.cn` → `dl.cnevo.cn` 上的 `notice.json`、`latest.json`、`esports.json`、`esports_test.json`、`finance.json`、`esports/logos/*`、`promo/*` | 别的（安装包、补丁包）回 404 |
| `evonote.cn` | 首页（静态网页，服务器上的 `/var/www/evonote`，页脚有备案号） | — |
| `www.evonote.cn` | 跳到 `evonote.cn` | — |

组队大厅（`squad`）、方案分享（`community`）没有子域名：没有证书，握手就失败。别的子域名、直接用 IP 访问也一样，不是开放代理。

"先 → 后"：Caddy 先连 Cloudflare，连接或握手失败才转香港，之后 30 秒都先转香港；Cloudflare 回的出错（4xx、5xx）照原样回给 Evo。转香港时香港那台会把玩家的 IP 换成这台的 IP（香港还没设成信任这台），这时经这里转香港的玩家按同一个 IP 限速。

每个转出去的请求带两个头：`X-Evo-Client-IP`（玩家的真实 IP）、`X-Evo-Relay`（口令，和香港那台同一个，Worker 那边不用改）。玩家自己带了这两个头也会被换掉；`X-Forwarded-*` 去掉。

## 服务器上的文件

| 服务器上 | 仓库里 |
|---|---|
| `/etc/caddy/Caddyfile` | `server/relay-cn/Caddyfile`（**上线前**服务器上的是空的：只有出错日志的设置，什么网站都不开） |
| `/etc/systemd/system/caddy.service.d/relay.conf` | `server/relay/relay.conf`（和香港那台一样） |
| `/etc/caddy/relay.env`（口令，只有 root 能读） | 不进仓库；12-05 从香港那台直接抄过来的（不经过屏幕） |
| `/etc/caddy/Caddyfile.default`（装 Caddy 时自带的，留着备查） | — |
| `/var/www/evonote/`（首页） | 还没做 |

Caddy 是从它官方的软件源装的（`dl.cloudsmith.io/public/caddy/stable`），2026-12-05 装的是 2.11.9；系统自动装安全更新（unattended-upgrades）。

## 上线前在服务器本机试

另起一个只听 `127.0.0.1:8443` 的 Caddy（自己签的证书、文件都在 `/tmp/evo-cn-test`），用 `curl --resolve` 把该转的、不该转的都发一遍，看状态码和多快，最后验 Worker 认的是玩家的 IP；试完关掉、删掉，不动正式的 Caddy。在 `E:\Evo-Apex\Evo` 里（不用开 `.venv`）：

```powershell
ssh -i $HOME\.ssh\evo_cn root@121.40.54.208 "mkdir -p /tmp/evo-cn-test"
```

```powershell
scp -i $HOME\.ssh\evo_cn server\relay-cn\Caddyfile root@121.40.54.208:/tmp/evo-cn-test/Caddyfile.src
```

```powershell
scp -i $HOME\.ssh\evo_cn server\relay-cn\try_local.sh root@121.40.54.208:/tmp/evo-cn-test/try_local.sh
```

```powershell
ssh -i $HOME\.ssh\evo_cn root@121.40.54.208 "bash /tmp/evo-cn-test/try_local.sh"
```

每行前面 ✓ 就对了，最后一行"全部对"。把最后一条换成 `bash /tmp/evo-cn-test/try_local.sh --no-cloudflare`：Cloudflare 的地址换成连不上的，看是不是都改转香港（这时不验 IP）。

## 上线那天（备案号下来以后，每一步先问用户）

1. 首页放到 `/var/www/evonote/`，页脚写上备案号（链接 `https://beian.miit.gov.cn/`）
2. 用户在阿里云：域名解析加 A 记录（`@`、`www`、`account`、`pool`、`stats`、`dl` → `121.40.54.208`）；轻量服务器的防火墙打开 TCP 80、443
3. 部署 `Caddyfile`（下面），Caddy 自己申请 Let's Encrypt 的证书（要 80、443 都通、解析生效）
4. 从外面试：`curl -s https://account.evonote.cn/v1/me` 回 `{"ok":false,"error":"signed_out"}`；`curl -sI https://dl.evonote.cn/notice.json` 回 200；`curl -sI https://dl.evonote.cn/Evo-0.8.3-win64.zip` 回 404；`https://evonote.cn` 打得开、页脚有备案号
5. 30 天内办公安联网备案（全国互联网安全管理服务平台 beian.mps.gov.cn），办好以后页脚加上公安备案号

## 改了 Caddyfile 以后部署

```powershell
scp -i $HOME\.ssh\evo_cn server\relay-cn\Caddyfile root@121.40.54.208:/etc/caddy/Caddyfile
```

```powershell
ssh -i $HOME\.ssh\evo_cn root@121.40.54.208 "caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && systemctl reload caddy && systemctl is-active caddy"
```

最后一行是 `Valid configuration` 和 `active` 就对了。

## 查看

- 在不在跑：`systemctl status caddy`
- 出错记录（只记出错，不记每个请求）：`journalctl -u caddy -n 50 --no-pager`
