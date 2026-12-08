// Evo 账户服务器（2026-12-01 用户决定做账户系统，见 docs/底座.md"Evo 账户和云备份"）：Cloudflare Worker，
// 地址 https://account.evotracker.cn。和统计服务器（server/stats）分开放：账户认得出是谁，匿名统计不能和它对上。
//
// 登录只用邮箱验证码（不用密码，第一次登录就是注册；12-01 用户定的，不做 Steam）。登录以后 Evo 拿到一把登录钥匙
// （43 个字母数字），之后每个请求带 Authorization: Bearer <钥匙>。服务器只存钥匙的 SHA-256：数据库被人看到也拿不到能登录的东西。
// 账户、登录钥匙、验证码存在 D1 数据库 evo-account（表见 schema.sql）；云备份存在不公开的 R2 存储桶 evo-sync。
//
// 接口（都回 JSON；出错回 {ok: false, error: 代号}，Evo 换成给玩家看的话，见 code/account.py 的 ERRORS）：
// - POST /v1/code {email}：给这个邮箱发 6 位验证码（CODE_MINUTES 分钟有效）。同一个邮箱 1 分钟 1 次、1 小时 SENDS_PER_HOUR 次，
//   同一个 IP（IPv6 按 /64 算）1 分钟 5 次（CODE_LIMITER），所有邮箱加起来 1 小时 GLOBAL_PER_HOUR、一天 GLOBAL_PER_DAY 封。
//   回 {ok, wait: 再过几秒能重新发}
// - POST /v1/login {email, code, device, label, nickname?}：核对验证码，对了回 {ok, token, account}；邮箱还没有账户就新建一个
//   （nickname 是 Evo 建议的昵称：最常打的游戏账号的名字；没有就用邮箱 @ 前面那段）。一个验证码输错 MAX_TRIES 次就作废，
//   同时来的请求也一样（见 checkCode）；一个邮箱 24 小时里一共输错 FAILS_PER_DAY 次就先锁着（发验证码、登录都回 too_often）
// - GET  /v1/me：{ok, account: {id, email, nickname, created, nick_next}}（nick_next：下次能改昵称的时刻，毫秒；现在就能改是 null）
// - POST /v1/me {nickname}：改昵称（1–16 个字，不审核）。2026-12-05 起 NICK_WAIT_MS（30 天）只能改一次（用户定的：组队大厅会公开昵称；
//   注册时那个不算一次，改成和现在一样的不算）；没到时间回 409 nickname_wait {until}
// - POST /v1/email/code {email}：换邮箱第一步，给新邮箱发验证码（别人用着的邮箱也照发，核对以后才回 email_taken）；
//   POST /v1/email {email, code}：核对以后换成新邮箱
// - POST /v1/logout：这把钥匙作废（这台电脑退出登录；云端的备份还在）
// - POST /v1/delete：注销：删掉账户、所有登录钥匙、所有云备份，和别的服务里这个账户的东西（素材池贡献的素材、分享的启动项方案和赞踩；
//   先删那些，见 deleteAccount）。回 {ok, backups: 删了几份备份, contributions: 素材池删了几份, presets: 删了几份方案}；
//   那些没删掉回 503 cleanup_failed（12-03 以前叫 pool_failed），账户原样不动
// - PUT  /v1/backup：上传一份数据库备份（请求体是 gzip 压缩的 SQLite 数据库，最多 MAX_BACKUP）。头里写 X-Evo-Device（这台电脑的编号）、
//   X-Evo-Label（电脑的名字）、X-Evo-Matches（几局）、X-Evo-Last（最后一局结束的时间）、X-Evo-Version、X-Evo-Schema（表结构版本）。
//   每台电脑每天（UTC）一份，同一天再传就盖掉；每台电脑只留最近 KEEP_DAYS 份（上传了一份坏的，还能退回前几天的）。
//   X-Evo-Device 要是这把登录钥匙登录时的那台电脑（对不上回 401 device_mismatch，客户端不会因此退出登录）；一个账户所有电脑的备份加起来最多 MAX_BACKUP_TOTAL
// - GET  /v1/backups：这个账户所有电脑的备份，新的在前 {ok, backups: [{device, label, day, at, size, matches, last, version, schema}]}
// - GET  /v1/backup?device=…&day=…：下载一份备份（原样的 gzip）
// 组队邮件（2026-12-05，docs/组队大厅.md）：组队服务器（server/squad）经 service binding 调 entry.js 的 SquadHooks.mail(账户编号, 种类, 内容)，
// 这里查出邮箱、用固定的几句话发（squadMail；只走 Cloudflare，腾讯云只能用审核过的验证码模板）。组队服务器不存邮箱。
// 发验证码：先用 Cloudflare Email Service（env.EMAIL）；它回"今天的额度用完了"时换腾讯云邮件推送再发一次（第二条通道，
// 2026-12-03 用户定的：上线第一天晚上额度用完，705 个邮箱没登录上。见下面"腾讯云邮件推送"和 docs/底座.md）。
// 不存 IP 地址、不写日志、不放 Cookie；不回 CORS 头（网页里的脚本没法调）。
// 定时任务（每天一次）：删掉一天以前的发信记录、输错记录和过期的验证码。
//
// 部署见 wrangler.toml 开头；测试：node server/account/test.mjs（不用 wrangler、不联网）

import { rateKey } from "../relay/client_ip.js";
import { readCappedText } from "../relay/body.js";  // 请求体带上限地流式读（2026-12-06）
import { MAX_SYNC_BODY, readMatches, writeMatches } from "./match_sync.js";

export const CODE_MINUTES = 10;
export const MAX_TRIES = 5;
export const RESEND_SECONDS = 60;
export const SENDS_PER_HOUR = 5;
// 2026-12-04 安全修复（用户同意的数）：一个邮箱 24 小时里一共输错 FAILS_PER_DAY 次就锁到最早那几次满 24 小时
// （重发新验证码不清零）；所有邮箱加起来 1 小时最多发 GLOBAL_PER_HOUR 封、24 小时最多 GLOBAL_PER_DAY 封
// （/v1/code 是公开的，挡住拿它刷 Cloudflare 的额度和腾讯云的按量费用）
export const FAILS_PER_DAY = 20;
export const GLOBAL_PER_HOUR = 300;
export const GLOBAL_PER_DAY = 2000;
export const KEEP_DAYS = 7;
export const MAX_BACKUP = 50 * 1024 * 1024;
export const MAX_BACKUP_TOTAL = 1024 * 1024 * 1024;  // 一个账户所有电脑的备份加起来最多 1 GB（2026-12-04）
export const MAX_SESSIONS = 20;      // 一个账户最多同时在几台电脑上登录，多了挤掉最久没用的
export const NICK_MAX = 16;
export const NICK_WAIT_MS = 30 * 24 * 3600 * 1000;  // 昵称 30 天只能改一次（2026-12-05 用户定的）
export const SENDER = { email: "noreply@evotracker.cn", name: "Evo" };
const MAX_JSON = 4096;
const TOUCH_MS = 12 * 3600 * 1000;   // 登录钥匙最多 12 小时记一次"最后用过"（每个请求都写太浪费）
const DAY_MS = 24 * 3600 * 1000;

// 邮箱只收常见的字符（@ 前面：字母、数字、. _ % + -；后面：几段字母数字连字符，最后一段是字母或 xn-- 开头的中文域名）。
// 2026-12-02 改严的：发出去退信的多了，Cloudflare 的发信信誉变差（2% 以上算有风险），每天的发信额度涨得慢
const EMAIL = /^[a-z0-9._%+-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:[a-z]{2,}|xn--[a-z0-9-]+)$/;
// 常用邮箱：后缀和它们差一个字（多一个、少一个、错一个，或相邻两个颠倒）的当作写错了，不发信。
// 上线第一天 13 封退信里至少 5 封是这样：qq.cpm、qq.coom、qq.cim、icoud.com，还有带引号的 qq.com'（上面的字符那条拦）
const COMMON_DOMAINS = new Set([
  "qq.com", "foxmail.com", "163.com", "126.com", "yeah.net", "139.com", "189.cn", "sina.com", "sina.cn", "sohu.com",
  "aliyun.com", "gmail.com", "outlook.com", "hotmail.com", "live.com", "icloud.com", "yahoo.com",
]);
const REAL_DOMAINS = new Set(["mail.com", "email.com", "ymail.com"]);  // 和上面差一个字、但确实是别家的邮箱
const DEVICE = /^[0-9a-f]{32}$/;
const ACCOUNT = /^[0-9a-f]{32}$/;
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
const CODE = /^\d{6}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const VERSION = /^[0-9A-Za-z.\-]{1,20}$/;
const CONTROL = new RegExp("[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", "g");

function reply(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}
const fail = (error, status = 400, extra = {}) => reply({ ok: false, error, ...extra }, status);

export async function sha256(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function randomHex(bytes) {
  return [...crypto.getRandomValues(new Uint8Array(bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// 登录钥匙：32 个随机字节，写成 43 个字母数字（base64url）
export function newToken() {
  const raw = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...raw)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// 6 位验证码：随机字节里丢掉 4000000000 及以上的（每个数的机会一样大）
export function newCode() {
  for (;;) {
    const n = crypto.getRandomValues(new Uint32Array(1))[0];
    if (n < 4000000000) return String(n % 1000000).padStart(6, "0");
  }
}

// 两个字符串是不是只差一个字：多一个、少一个、错一个，或相邻两个颠倒（一样的不算）
export function oneEditApart(a, b) {
  if (a === b || Math.abs(a.length - b.length) > 1) return false;
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i += 1;
  if (a.length > b.length) return a.slice(i + 1) === b.slice(i);
  if (a.length < b.length) return a.slice(i) === b.slice(i + 1);
  return a.slice(i + 1) === b.slice(i + 1)
    || (a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2));
}

// 发验证码、登录、换邮箱都用这个（四处一样严，发出去的验证码登录时一定对得上）。不收的回 bad_email（0.8.0 显示"邮箱格式不对"）
export function cleanEmail(value) {
  if (typeof value !== "string") return null;
  const email = value.trim().toLowerCase();
  if (email.length > 254 || !EMAIL.test(email)) return null;
  const [local, domain] = email.split("@");
  if (local.startsWith(".") || local.endsWith(".") || local.includes("..")) return null;
  if (!COMMON_DOMAINS.has(domain) && !REAL_DOMAINS.has(domain)
      && [...COMMON_DOMAINS].some((common) => oneEditApart(domain, common))) return null;
  return email;
}

// 昵称、电脑的名字：连续的空白（含换行）合成一个空格，再去掉控制字符和看不见的字符；太长截掉（按字算，不按字节）
export function cleanText(value, max) {
  if (typeof value !== "string") return "";
  const text = value.replace(/\s+/g, " ").replace(CONTROL, "").trim();
  return [...text].slice(0, max).join("");
}

const codeHash = (email, purpose, code) => sha256(`${email}|${purpose}|${code}`);

// 按玩家的 IP 限速：经香港备用线路来的认它带来的真实 IP（口令对上才认）；IPv4 整个地址、IPv6 按 /64 算
// （一户人家的 IPv6 地址能随便换，按整个地址限速等于没限）。见 server/relay/client_ip.js 的 rateKey
async function limited(limiter, request, env) {
  if (!limiter) return false;  // 测试、本机运行时没有限速绑定
  const { success } = await limiter.limit({ key: rateKey(request, env) });
  return !success;
}

async function readJson(request) {
  // 带上限地流式读（server/relay/body.js）：以前是 `await request.text()` 再比长度，
  // 一个 100 MB 的 body 会先被整个读进内存才被拒（2026-12-06）
  const raw = await readCappedText(request, MAX_JSON);
  if (raw === null) return null;
  try {
    const body = JSON.parse(raw);
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

// 一边读一边数，超过 max 就停（不先把整个请求读进内存）；超了返回 null
async function readCapped(request, max) {
  if (!request.body) return new Uint8Array(0);
  const reader = request.body.getReader();
  const parts = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel();
      return null;
    }
    parts.push(value);
  }
  const out = new Uint8Array(size);
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.byteLength;
  }
  return out;
}

// nickAt：上次改昵称的时刻（nick_changes 表；没改过是 null）
function accountView(row, nickAt = null) {
  const next = nickAt ? nickAt + NICK_WAIT_MS : null;
  return { id: row.id, email: row.email, nickname: row.nickname, created: row.created_at, nick_next: next && next > Date.now() ? next : null };
}

async function nickChangedAt(env, accountId) {
  const row = await env.DB.prepare("SELECT at FROM nick_changes WHERE account_id = ?").bind(accountId).first();
  return row ? row.at : null;
}

// ---------- 验证码 ----------

// 邮件里的口号"APEX 爱好家"（12-01 用户要的，和官网的一样；蓝色用官网的 --blue）
export const SLOGAN = "APEX 爱好家";

function mailBody(code, purpose) {
  const what = purpose === "change" ? "换绑邮箱" : "登录";
  const who = what === "登录" ? "登录 Evo" : "给 Evo 账户换邮箱";
  const text = `Evo · ${SLOGAN}\n\n你的 Evo ${what}验证码是 ${code}，${CODE_MINUTES} 分钟内有效。\n\n`
    + `如果不是你本人在${who}，不用理会这封邮件。\n\n— Evo · ${SLOGAN}（evotracker.cn）`;
  const html = `<div style="font-family:'Microsoft YaHei',sans-serif;font-size:15px;line-height:1.7;color:#17191E">`
    + `<p style="margin:0 0 20px;font-size:18px;font-weight:700;letter-spacing:2px">EVO`
    + `<span style="margin-left:10px;color:#0F47C4;letter-spacing:1px">${SLOGAN}</span></p>`
    + `<p>你的 Evo ${what}验证码是</p>`
    + `<p style="font-size:30px;font-weight:700;letter-spacing:8px;margin:8px 0 16px">${code}</p>`
    + `<p>${CODE_MINUTES} 分钟内有效。如果不是你本人在${who}，不用理会这封邮件。</p>`
    + `<p style="color:#5F6670;font-size:13px">— Evo · ${SLOGAN}（evotracker.cn）</p></div>`;
  return { subject: `Evo ${what}验证码：${code}`, text, html };
}

// ---------- 组队邮件（组队服务器经 entry.js 的 SquadHooks 调） ----------

// 北京时间"12月6日 21:00"
export function beijingTime(ms) {
  const d = new Date(ms + 8 * 3600 * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getUTCMonth() + 1}月${d.getUTCDate()}日 ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

// 和 server/squad/squad.js 的 MODES、SERVERS 的名字一样
const SQUAD_MODES = ["排位", "匹配", "双人赛", "外卡", "娱乐"];
const SQUAD_SERVERS = ["港服", "新加坡服", "日服", "欧服", "美东服", "美西服"];

const SQUAD_TEXT = {
  applied: (car, info) => ["有人申请上你的车",
    `${car}有人申请上车${info.pending > 1 ? `（现在有 ${info.pending} 个在等）` : ""}。打开 Evo 的「组队」页同意或拒绝，30 分钟没处理会自动作废。`],
  soon: (car, info) => ["15 分钟后开打",
    `${car}15 分钟后开打${info.missing ? `，还差 ${info.missing} 个人，人不齐到点会自动取消` : "，人已经齐了"}。打开 Evo 的「组队」页看队友的 Oopz ID。`],
  departed: (car) => ["发车了", `${car}人齐了，发车！打开 Evo 的「组队」页看队友的 Oopz ID，去 Oopz 碰头。`],
};

// 组队邮件的标题和正文（只有固定的几句话，info 里只有模式、服务器的名字和数字，没有玩家写的字）
export function squadMailBody(kind, info) {
  const make = SQUAD_TEXT[kind];
  if (!make || !info || typeof info !== "object") return null;
  const mode = SQUAD_MODES.includes(info.mode) ? info.mode : "组队";      // 只收认得的名字：邮件里不会出现别的字
  // 一辆车可以选几个服务器（2026-12-05）：组队服务器传名字的列表；以前传一个名字的也认
  const server = (Array.isArray(info.server) ? info.server : [info.server]).filter((s) => SQUAD_SERVERS.includes(s)).join("、");
  const when = Number.isSafeInteger(info.start) ? `${beijingTime(info.start)} 的` : "现在就打的";
  const car = `${when}${mode}车${server ? `（${server}）` : ""}`;
  const [title, line] = make(car, { pending: Number(info.pending) || 0, missing: Number(info.missing) || 0 });
  const text = `Evo · ${SLOGAN}\n\n${line}\n\n不想再收到这种邮件：建车、上车时不勾"也发到我的邮箱"。\n\n— Evo · ${SLOGAN}（evotracker.cn）`;
  const html = `<div style="font-family:'Microsoft YaHei',sans-serif;font-size:15px;line-height:1.7;color:#17191E">`
    + `<p style="margin:0 0 20px;font-size:18px;font-weight:700;letter-spacing:2px">EVO`
    + `<span style="margin-left:10px;color:#0F47C4;letter-spacing:1px">${SLOGAN}</span></p>`
    + `<p>${line}</p>`
    + `<p style="color:#5F6670;font-size:13px">不想再收到这种邮件：建车、上车时不勾"也发到我的邮箱"。</p>`
    + `<p style="color:#5F6670;font-size:13px">— Evo · ${SLOGAN}（evotracker.cn）</p></div>`;
  return { subject: `Evo 组队：${title}`, text, html };
}

// 发一封组队邮件：发出去回 true；账户不在了、种类不认识、发不出去回 false（组队服务器那边不管结果）
export async function squadMail(env, accountId, kind, info) {
  if (typeof accountId !== "string" || !ACCOUNT.test(accountId) || !env.EMAIL) return false;
  const body = squadMailBody(kind, info);
  if (!body) return false;
  const row = await env.DB.prepare("SELECT email FROM accounts WHERE id = ?").bind(accountId).first();
  if (!row) return false;
  try {
    await env.EMAIL.send({ to: row.email, from: SENDER, ...body });
    return true;
  } catch {
    return false;
  }
}

// ---------- 腾讯云邮件推送（第二条发信通道） ----------
// Cloudflare 回额度错误（E_DAILY_LIMIT_EXCEEDED / E_RATE_LIMIT_EXCEEDED）时才用；别的错误（地址不存在、被退过信）不换，
// 免得把坏地址也发到腾讯云、拖累那边的信誉。用控制台里审核通过的模板发（腾讯云只能用模板），交给它的只有收件邮箱和验证码。
// 设置：wrangler.toml 的 [vars]（地域、发件地址、模板编号），密钥用 wrangler secret put TENCENT_SECRET_ID / TENCENT_SECRET_KEY
// （用户自己填，最好是只能发邮件的子账号）。缺一样（比如模板编号还是 0）就当没有这条通道，和以前一样回 busy。
// 接口：SendEmail（2020-10-02 版），签名 TC3-HMAC-SHA256（https://cloud.tencent.com/document/api/213/30654），用 WebCrypto 自己算、不加依赖。
const TENCENT_HOST = "ses.tencentcloudapi.com";
const TENCENT_VERSION = "2020-10-02";
const TENCENT_TIMEOUT_MS = 8000;
const TC3_CONTENT_TYPE = "application/json; charset=utf-8";

const utf8 = (text) => new TextEncoder().encode(text);
const toHex = (bytes) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");

async function hmac(key, text) {
  const k = await crypto.subtle.importKey("raw", typeof key === "string" ? utf8(key) : key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", k, utf8(text)));
}

// TC3-HMAC-SHA256 签名（只签 content-type、host、x-tc-action 三个头，和官方示例一样）。canonical、stringToSign 也返回，测试拿官方示例核对
export async function tc3Sign({ secretId, secretKey, service, host, action, timestamp, payload }) {
  const date = new Date(timestamp * 1000).toISOString().slice(0, 10);  // 一定按 UTC 算日期（官方特意提醒：用北京时间凌晨会签错）
  const signedHeaders = "content-type;host;x-tc-action";
  const canonical = `POST\n/\n\ncontent-type:${TC3_CONTENT_TYPE}\nhost:${host}\nx-tc-action:${action.toLowerCase()}\n\n`
    + `${signedHeaders}\n${await sha256(payload)}`;
  const scope = `${date}/${service}/tc3_request`;
  const stringToSign = `TC3-HMAC-SHA256\n${timestamp}\n${scope}\n${await sha256(canonical)}`;
  const signing = await hmac(await hmac(await hmac(`TC3${secretKey}`, date), service), "tc3_request");
  const signature = toHex(await hmac(signing, stringToSign));
  return {
    canonical, stringToSign,
    authorization: `TC3-HMAC-SHA256 Credential=${secretId}/${scope}, SignedHeaders=${signedHeaders}, Signature=${signature}`,
  };
}

// 调一次腾讯云邮件推送的接口，回 Response 里的内容；出错抛异常，e.code 是腾讯云的错误代号（或 HTTP_状态码）
export async function tencentCall(env, action, body) {
  const payload = JSON.stringify(body);
  const timestamp = Math.floor(Date.now() / 1000);
  const { authorization } = await tc3Sign({
    secretId: env.TENCENT_SECRET_ID, secretKey: env.TENCENT_SECRET_KEY, service: "ses", host: TENCENT_HOST, action, timestamp, payload,
  });
  const response = await fetch(`https://${TENCENT_HOST}/`, {
    method: "POST",
    headers: {
      "Content-Type": TC3_CONTENT_TYPE, Authorization: authorization, "X-TC-Action": action,
      "X-TC-Timestamp": String(timestamp), "X-TC-Version": TENCENT_VERSION, "X-TC-Region": env.TENCENT_SES_REGION,
    },
    body: payload,
    signal: AbortSignal.timeout(TENCENT_TIMEOUT_MS),
  });
  const data = await response.json().catch(() => null);
  const error = data?.Response?.Error;
  if (!response.ok || !data?.Response || error) {
    throw Object.assign(new Error(error?.Message || `HTTP ${response.status}`), { code: error?.Code || `HTTP_${response.status}` });
  }
  return data.Response;
}

export function tencentReady(env) {
  return Boolean(env.TENCENT_SECRET_ID && env.TENCENT_SECRET_KEY && env.TENCENT_SES_REGION && env.TENCENT_SES_FROM
    && Number(env.TENCENT_SES_TEMPLATE) > 0);
}

// 模板（server/account/tencent_template.html）里只有一个变量 {{code}}；标题照 Cloudflare 那封（标题不进模板审核）。
// TriggerType 1 = 触发类（验证码这种要马上到的）
export async function tencentSend(env, email, code, purpose) {
  return tencentCall(env, "SendEmail", {
    FromEmailAddress: env.TENCENT_SES_FROM,
    Destination: [email],
    Subject: mailBody(code, purpose).subject,
    Template: { TemplateID: Number(env.TENCENT_SES_TEMPLATE), TemplateData: JSON.stringify({ code }) },
    TriggerType: 1,
  });
}

// 测试邮箱（secret TENCENT_TEST_EMAILS，逗号或空格分隔；2026-12-03 用户要的）：发给这些地址的验证码不管 Cloudflare 额度剩多少，
// 都直接走腾讯云。用来随时确认线上存的密钥、模板真能用（平时额度没用完，腾讯云这条路走不到；密钥粘贴错了要等额度用完那天才暴露）。
// 腾讯云发的信发件人是 noreply@mail.evotracker.cn（Cloudflare 的是 noreply@evotracker.cn）。存成 secret：开发者自己的邮箱不进 git
export function tencentTestEmail(env, email) {
  return String(env.TENCENT_TEST_EMAILS || "").toLowerCase().split(/[\s,，;；]+/).filter(Boolean).includes(email);
}

// 发一封验证码信：Cloudflare 发出去回 null；发不出去回给玩家的错误代号（busy：今天的额度用完了；send_failed：别的原因）
async function deliver(env, email, code, purpose) {
  if (tencentTestEmail(env, email)) {
    // 测试邮箱：只走腾讯云。没配好（密钥被删了、模板编号是 0）或者发不出去都回 send_failed（"验证码没发出去"），
    // 不退回 Cloudflare：退回去就看不出腾讯云坏了
    if (!tencentReady(env)) return "send_failed";
    try {
      await tencentSend(env, email, code, purpose);
      return null;
    } catch {
      return "send_failed";
    }
  }
  if (!env.EMAIL) return "send_failed";
  try {
    await env.EMAIL.send({ to: email, from: SENDER, ...mailBody(code, purpose) });
    return null;
  } catch (e) {
    if (!(e && (e.code === "E_RATE_LIMIT_EXCEEDED" || e.code === "E_DAILY_LIMIT_EXCEEDED"))) return "send_failed";
  }
  if (!tencentReady(env)) return "busy";
  try {
    await tencentSend(env, email, code, purpose);
    return null;
  } catch {
    return "busy";  // 两边都没发出去：玩家看到的还是"今天的验证码名额用完了"
  }
}

const waitSeconds = (until, now) => Math.max(1, Math.ceil((until - now) / 1000));

// 这个邮箱现在是不是因为 24 小时里输错太多被锁着：锁着回解锁的时刻（毫秒），没锁回 0。
// 倒数第 FAILS_PER_DAY 次输错还在 24 小时以内就是锁着，等它满 24 小时解锁（code_fails 表，定时任务删掉一天以前的）
async function lockedUntil(env, email, now) {
  const row = await env.DB.prepare("SELECT at FROM code_fails WHERE email = ? AND at > ? ORDER BY at DESC LIMIT 1 OFFSET ?")
    .bind(email, now - DAY_MS, FAILS_PER_DAY - 1).first();
  return row ? row.at + DAY_MS : 0;
}

// 发一个验证码：先查限速，再发信，发出去了才存验证码（发信失败的也记一次发信记录，算进 1 小时的次数；
// 换腾讯云重发不再记一次，免得一次请求吃掉两次名额）。锁着的邮箱、超过全部邮箱的总数，都回 Evo 认得的
// too_often（带 wait，0.8.0 起显示"太频繁了，N 秒后再试"）或 busy（今天的名额用完了），不用改 Evo
async function sendCode(env, request, email, purpose, accountId = null) {
  if (await limited(env.CODE_LIMITER, request, env)) return fail("too_often", 429, { wait: RESEND_SECONDS });
  const now = Date.now();
  const locked = await lockedUntil(env, email, now);
  if (locked) return fail("too_often", 429, { wait: waitSeconds(locked, now) });
  const last = await env.DB.prepare("SELECT sent_at FROM codes WHERE email = ? AND purpose = ?").bind(email, purpose).first();
  if (last && now - last.sent_at < RESEND_SECONDS * 1000) {
    return fail("too_often", 429, { wait: Math.ceil((RESEND_SECONDS * 1000 - (now - last.sent_at)) / 1000) });
  }
  const sends = await env.DB.prepare("SELECT COUNT(*) AS n, MIN(at) AS first FROM code_sends WHERE email = ? AND at > ?")
    .bind(email, now - 3600 * 1000).first();
  if (sends && sends.n >= SENDS_PER_HOUR) {
    return fail("too_often", 429, { wait: Math.ceil((sends.first + 3600 * 1000 - now) / 1000) });
  }
  // 所有邮箱加起来（code_sends 的 at 索引；一天以前的定时删掉，所以最多数一天的）
  const all = await env.DB.prepare(
    "SELECT COUNT(*) AS day, COALESCE(SUM(at > ?), 0) AS hour, MIN(CASE WHEN at > ? THEN at END) AS hour_first "
    + "FROM code_sends WHERE at > ?",
  ).bind(now - 3600 * 1000, now - 3600 * 1000, now - DAY_MS).first();
  if (all && all.day >= GLOBAL_PER_DAY) return fail("busy", 503);
  if (all && all.hour >= GLOBAL_PER_HOUR) {
    return fail("too_often", 429, { wait: waitSeconds(all.hour_first + 3600 * 1000, now) });
  }
  await env.DB.prepare("INSERT INTO code_sends (email, at) VALUES (?, ?)").bind(email, now).run();
  const code = newCode();
  const problem = await deliver(env, email, code, purpose);
  if (problem) return fail(problem, 503);
  await env.DB.prepare(
    "INSERT INTO codes (email, purpose, h, account_id, expires_at, tries, sent_at) VALUES (?, ?, ?, ?, ?, 0, ?) "
    + "ON CONFLICT (email, purpose) DO UPDATE SET h = excluded.h, account_id = excluded.account_id, "
    + "expires_at = excluded.expires_at, tries = 0, sent_at = excluded.sent_at",
  ).bind(email, purpose, await codeHash(email, purpose, code), accountId, now + CODE_MINUTES * 60 * 1000, now).run();
  return reply({ ok: true, wait: RESEND_SECONDS });
}

// 核对验证码：对了删掉（只能用一次），回 null；不对回出错的回答（输错 MAX_TRIES 次作废）。
// 2026-12-04 改成先占一次机会再比（原来先读输错几次、比完再加一：几十个请求同时来都读到 0 次，一个验证码能猜几十次）：
// ① 一句 UPDATE 把 tries 加一，只有没用完、没过期、是这个账户的才加得上（D1 一句一句地做，同时来的也只有 MAX_TRIES 个加得上）；
// ② 比对了，再用一句 DELETE（带上验证码的哈希）兑现，删掉的正好一行才算：同一个验证码同时交两次只有一次能登录
async function checkCode(env, email, purpose, code, accountId = null) {
  const now = Date.now();
  const locked = await lockedUntil(env, email, now);
  if (locked) return fail("too_often", 429, { wait: waitSeconds(locked, now) });
  const owner = purpose === "change" ? accountId : null;  // 登录的验证码不属于哪个账户；换邮箱的属于要换邮箱的那个
  const row = await env.DB.prepare(
    "UPDATE codes SET tries = tries + 1 WHERE email = ? AND purpose = ? AND account_id IS ? AND tries < ? AND expires_at > ? "
    + "RETURNING h, tries",
  ).bind(email, purpose, owner, MAX_TRIES, now).first();
  if (!row) {
    // 没占上：看看是为什么，只为了告诉玩家。这里不删：机会用完的那一行，占到最后一次机会的请求比完会自己删
    // （这里删了，同时来的、正在比的那个对的验证码就兑现不了）；过期的定时任务删
    const old = await env.DB.prepare("SELECT account_id, expires_at, tries FROM codes WHERE email = ? AND purpose = ?")
      .bind(email, purpose).first();
    if (!old || (old.account_id ?? null) !== owner) return fail("no_code");
    if (old.expires_at <= now) return fail("expired");
    return fail(old.tries >= MAX_TRIES ? "too_many_tries" : "no_code");
  }
  if (CODE.test(code) && (await codeHash(email, purpose, code)) === row.h) {
    const used = await env.DB.prepare("DELETE FROM codes WHERE email = ? AND purpose = ? AND h = ?").bind(email, purpose, row.h).run();
    return used.meta.changes === 1 ? null : fail("no_code");
  }
  await env.DB.prepare("INSERT INTO code_fails (email, at) VALUES (?, ?)").bind(email, now).run();
  if (row.tries >= MAX_TRIES) {
    await env.DB.prepare("DELETE FROM codes WHERE email = ? AND purpose = ? AND h = ?").bind(email, purpose, row.h).run();
  }
  const lockedNow = await lockedUntil(env, email, now);
  if (lockedNow) return fail("too_often", 429, { wait: waitSeconds(lockedNow, now) });
  if (row.tries >= MAX_TRIES) return fail("too_many_tries");
  return fail("bad_code", 400, { left: MAX_TRIES - row.tries });
}

// ---------- 登录 ----------

async function login(env, request) {
  if (await limited(env.LOGIN_LIMITER, request, env)) return fail("too_often", 429, { wait: 60 });
  const body = await readJson(request);
  const email = cleanEmail(body?.email);
  if (!email) return fail("bad_email");
  const device = typeof body.device === "string" && DEVICE.test(body.device) ? body.device : null;
  const scope = body.scope === "android" ? "android" : "desktop";
  if (!device) return fail("bad_request");
  const wrong = await checkCode(env, email, "login", typeof body.code === "string" ? body.code.trim() : "");
  if (wrong) return wrong;
  const now = Date.now();
  const byEmail = env.DB.prepare("SELECT * FROM accounts WHERE email = ?").bind(email);
  let account = await byEmail.first();
  if (!account) {
    // 同一个邮箱几乎同时建账户（别的账户正好换成这个邮箱）：撞上 UNIQUE(email) 不报错，用先建好的那个
    const nickname = cleanText(body.nickname, NICK_MAX) || cleanText(email.split("@")[0], NICK_MAX) || "玩家";
    account = await env.DB.prepare(
      "INSERT INTO accounts (id, email, nickname, created_at, seen_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (email) DO NOTHING RETURNING *",
    ).bind(randomHex(16), email, nickname, now, now).first() || await byEmail.first();
    if (!account) return fail("no_code");
  }
  const token = newToken();
  const label = cleanText(body.label, 40) || "电脑";
  await env.DB.batch([
    env.DB.prepare("INSERT INTO sessions (h, account_id, device, label, created_at, seen_at, scope) VALUES (?, ?, ?, ?, ?, ?, ?)")
      .bind(await sha256(token), account.id, device, label, now, now, scope),
    // 同一台电脑以前登录过的钥匙作废（重新登录就换一把新的）
    env.DB.prepare("DELETE FROM sessions WHERE account_id = ? AND device = ? AND scope = ? AND created_at < ?")
      .bind(account.id, device, scope, now),
    env.DB.prepare(`DELETE FROM sessions WHERE account_id = ? AND h NOT IN (SELECT h FROM sessions WHERE account_id = ?
      ORDER BY seen_at DESC LIMIT ${MAX_SESSIONS})`).bind(account.id, account.id),
    env.DB.prepare("UPDATE accounts SET seen_at = ? WHERE id = ?").bind(now, account.id),
  ]);
  return reply({ ok: true, token, account: accountView(account), scope });
}

// 请求里的登录钥匙 → {account, session}；没带、不对、作废了都是 null
async function signedIn(env, request) {
  const match = /^Bearer (\S+)$/.exec(request.headers.get("Authorization") || "");
  if (!match || !TOKEN.test(match[1])) return null;
  const h = await sha256(match[1]);
  const row = await env.DB.prepare(
    "SELECT s.h, s.device, s.label, s.scope, s.seen_at AS s_seen, a.* FROM sessions s JOIN accounts a ON a.id = s.account_id WHERE s.h = ?",
  ).bind(h).first();
  if (!row) return null;
  const now = Date.now();
  if (now - row.s_seen > TOUCH_MS) {
    await env.DB.batch([
      env.DB.prepare("UPDATE sessions SET seen_at = ? WHERE h = ?").bind(now, h),
      env.DB.prepare("UPDATE accounts SET seen_at = ? WHERE id = ?").bind(now, row.id),
    ]);
  }
  return { account: row, session: { h, device: row.device, label: row.label, scope: row.scope } };
}

async function matchSync(env, request, url, me) {
  let result;
  if (request.method === "GET") {
    result = await readMatches(env.DB, me.account.id, url.searchParams.get("after") ?? "0");
  } else {
    const bytes = await readCapped(request, MAX_SYNC_BODY);
    if (!bytes) return fail("too_big", 413);
    let payload;
    try {
      payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    } catch {
      return fail("bad_request");
    }
    result = await writeMatches(env.DB, me, payload);
  }
  return result.ok ? reply(result) : fail(result.error, result.status ?? 400);
}

// ---------- 云备份 ----------

const backupPrefix = (accountId, device) => `b/${accountId}/${device ? device + "/" : ""}`;

async function listAll(bucket, prefix) {
  const out = [];
  let cursor;
  do {
    const page = await bucket.list({ prefix, cursor, include: ["customMetadata"] });
    out.push(...page.objects);
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  return out;
}

// 电脑的名字可能有中文：Evo 用百分号编码放进头里（头里只能是英文字符），这里解开；格式不对当作没写
function decodeHeader(value) {
  try {
    return value ? decodeURIComponent(value) : "";
  } catch {
    return "";
  }
}

function headerInt(request, name, [low, high]) {
  const value = Number(request.headers.get(name));
  return Number.isInteger(value) && value >= low && value <= high ? value : null;
}

// 2026-12-04：只能传登录时那台电脑（X-Evo-Device 要和这把登录钥匙的设备编号一样）——原来随便写一个设备编号就能多占 7 份；
// 2026-12-06：对不上回 401 device_mismatch，不再回 signed_out。回 signed_out 时 Evo 收到 401 会把还好的登录钥匙删掉，
// 玩家被登出、还得重新收验证码，真正的原因也被掩盖成"还没登录"；现在钥匙留着，Evo 只说"在账户页点「退出登录」，
// 再用邮箱验证码登录一次"。Evo 登录时把设备编号一起存进 account_login.bin，云备份用它，settings.json 丢了也对得上。
// 一个账户所有电脑的备份加起来最多 MAX_BACKUP_TOTAL（超了回 too_big，Evo 显示"备份太大，传不上去"）
async function putBackup(env, request, me) {
  const device = request.headers.get("X-Evo-Device") || "";
  if (!DEVICE.test(device)) return fail("bad_request");
  if (device !== me.session.device) return fail("device_mismatch", 401);
  const body = await readCapped(request, MAX_BACKUP);
  if (body === null) return fail("too_big", 413);
  if (body.length < 18 || body[0] !== 0x1f || body[1] !== 0x8b) return fail("bad_request");  // 不是 gzip
  const version = request.headers.get("X-Evo-Version") || "";
  const meta = {
    label: cleanText(decodeHeader(request.headers.get("X-Evo-Label")), 40) || me.session.label,
    matches: String(headerInt(request, "X-Evo-Matches", [0, 10000000]) ?? ""),
    last: cleanText(request.headers.get("X-Evo-Last") || "", 32),
    version: VERSION.test(version) ? version : "",
    schema: String(headerInt(request, "X-Evo-Schema", [0, 999]) ?? ""),
    at: String(Date.now()),
  };
  const day = new Date().toISOString().slice(0, 10);
  const prefix = backupPrefix(me.account.id, device);
  const key = prefix + day + ".gz";
  // 传完以后这台电脑留哪几份（加上这一份的最近 KEEP_DAYS 份），算上别的电脑的，看总数超没超
  const all = await listAll(env.SYNC, backupPrefix(me.account.id));
  const mine = [...new Set([...all.filter((o) => o.key.startsWith(prefix)).map((o) => o.key), key])].sort().reverse();
  const keep = new Set(mine.slice(0, KEEP_DAYS));
  const total = all.filter((o) => o.key !== key && (!o.key.startsWith(prefix) || keep.has(o.key)))
    .reduce((sum, o) => sum + o.size, body.length);
  if (total > MAX_BACKUP_TOTAL) return fail("too_big", 413, { quota: MAX_BACKUP_TOTAL });
  await env.SYNC.put(key, body, { httpMetadata: { contentType: "application/gzip" }, customMetadata: meta });
  const old = mine.slice(KEEP_DAYS);
  if (old.length) await env.SYNC.delete(old);
  return reply({ ok: true, day, at: Number(meta.at), size: body.length });
}

async function listBackups(env, me) {
  const objects = await listAll(env.SYNC, backupPrefix(me.account.id));
  const backups = [];
  for (const o of objects) {
    const m = /^b\/[0-9a-f]{32}\/([0-9a-f]{32})\/(\d{4}-\d{2}-\d{2})\.gz$/.exec(o.key);
    if (!m) continue;
    const c = o.customMetadata || {};
    backups.push({
      device: m[1], day: m[2], size: o.size, at: Number(c.at) || null, label: c.label || "",
      matches: c.matches === "" || c.matches == null ? null : Number(c.matches), last: c.last || "",
      version: c.version || "", schema: c.schema === "" || c.schema == null ? null : Number(c.schema),
      mine: m[1] === me.session.device,
    });
  }
  backups.sort((a, b) => (b.at || 0) - (a.at || 0));
  return reply({ ok: true, backups });
}

async function getBackup(env, url, me) {
  const device = url.searchParams.get("device") || "";
  const day = url.searchParams.get("day") || "";
  if (!DEVICE.test(device) || !DAY.test(day)) return fail("bad_request");
  const object = await env.SYNC.get(backupPrefix(me.account.id, device) + day + ".gz");
  if (!object) return fail("not_found", 404);
  return new Response(object.body, {
    headers: { "Content-Type": "application/gzip", "Cache-Control": "no-store", "Content-Length": String(object.size) },
  });
}

// ---------- 账户 ----------

async function changeNickname(env, request, me) {
  const body = await readJson(request);
  const nickname = cleanText(body?.nickname, NICK_MAX + 1);
  if (!nickname) return fail("bad_nickname");
  if ([...nickname].length > NICK_MAX) return fail("nickname_too_long");
  const last = await nickChangedAt(env, me.account.id);
  if (nickname === me.account.nickname) return reply({ ok: true, account: accountView(me.account, last) });
  const now = Date.now();
  if (last && now - last < NICK_WAIT_MS) return fail("nickname_wait", 409, { until: last + NICK_WAIT_MS });
  await env.DB.batch([
    env.DB.prepare("UPDATE accounts SET nickname = ? WHERE id = ?").bind(nickname, me.account.id),
    env.DB.prepare("INSERT INTO nick_changes (account_id, at) VALUES (?, ?) ON CONFLICT (account_id) DO UPDATE SET at = excluded.at")
      .bind(me.account.id, now),
  ]);
  return reply({ ok: true, account: accountView({ ...me.account, nickname }, now) });
}

// 换邮箱第一步：别的账户用着的邮箱也照常发验证码（2026-12-04：原来直接回 email_taken，登录了的人能一个一个试出
// 哪些邮箱注册过 Evo）。只有收得到那个邮箱的人，核对了验证码（第二步）才会看到 email_taken
async function emailCode(env, request, me) {
  const body = await readJson(request);
  const email = cleanEmail(body?.email);
  if (!email) return fail("bad_email");
  if (email === me.account.email) return fail("same_email");
  return sendCode(env, request, email, "change", me.account.id);
}

const uniqueClash = (e) => /UNIQUE/i.test(String(e?.message ?? e));

async function changeEmail(env, request, me) {
  const body = await readJson(request);
  const email = cleanEmail(body?.email);
  if (!email) return fail("bad_email");
  const wrong = await checkCode(env, email, "change", typeof body.code === "string" ? body.code.trim() : "", me.account.id);
  if (wrong) return wrong;
  const taken = await env.DB.prepare("SELECT id FROM accounts WHERE email = ?").bind(email).first();
  if (taken) return fail("email_taken");
  try {
    await env.DB.prepare("UPDATE accounts SET email = ? WHERE id = ?").bind(email, me.account.id).run();
  } catch (e) {
    if (uniqueClash(e)) return fail("email_taken");  // 刚查完、正好有人用这个邮箱注册了
    throw e;
  }
  return reply({ ok: true, account: accountView({ ...me.account, email }) });
}

// 注销时要一起删的别的服务（经 service binding 调它们的 AccountHooks.deleteAccount(账户编号)，都能重复调、一份都没有也回成功、失败抛异常）：
// 素材池 POOL（server/pool，2026-12-02 用户定的：贡献的素材一起删）、方案分享 COMMUNITY（server/community，12-03：分享的启动项方案和赞踩一起删）。
// 绑定写在 wrangler.toml 的 [[services]]；没有绑定（测试、本机运行、那个服务还没部署）就跳过
const ACCOUNT_HOOKS = [
  { binding: "POOL", count: (r) => ({ contributions: Number(r?.deleted) || 0 }) },
  { binding: "COMMUNITY", count: (r) => ({ presets: Number(r?.presets) || 0 }) },
  { binding: "SQUAD", count: (r) => ({ squad_cars: Number(r?.cars) || 0 }) },  // 组队大厅（server/squad，2026-12-05）
];

async function deleteAccount(env, me) {
  // 先删别的服务里的：哪一个删不掉就整个注销回错、账户原样不动，玩家重试（前面已经删掉的再删一次也没事），
  // 不会出现账户没了、素材和方案还挂在网上
  const counts = { contributions: 0, presets: 0, squad_cars: 0 };
  for (const hook of ACCOUNT_HOOKS) {
    if (!env[hook.binding]) continue;
    try {
      Object.assign(counts, hook.count(await env[hook.binding].deleteAccount(me.account.id)));
    } catch {
      return fail("cleanup_failed", 503);
    }
  }
  const keys = (await listAll(env.SYNC, backupPrefix(me.account.id))).map((o) => o.key);
  for (let i = 0; i < keys.length; i += 1000) await env.SYNC.delete(keys.slice(i, i + 1000));
  await env.DB.batch([
    env.DB.prepare("DELETE FROM sessions WHERE account_id = ?").bind(me.account.id),
    env.DB.prepare("DELETE FROM codes WHERE email = ? OR account_id = ?").bind(me.account.email, me.account.id),
    env.DB.prepare("DELETE FROM nick_changes WHERE account_id = ?").bind(me.account.id),
    env.DB.prepare("DELETE FROM accounts WHERE id = ?").bind(me.account.id),
  ]);
  return reply({ ok: true, backups: keys.length, ...counts });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;
    const method = request.method;
    if (method === "GET" && pathname === "/") {
      return new Response("Evo account server\n", { headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    if (method === "POST" && pathname === "/v1/code") {
      const body = await readJson(request);
      const email = cleanEmail(body?.email);
      if (!email) return fail("bad_email");
      return sendCode(env, request, email, "login");
    }
    if (method === "POST" && pathname === "/v1/login") return login(env, request);

    // 下面的都要登录
    const routes = {
      "GET /v1/me": async (me) => reply({ ok: true, account: accountView(me.account, await nickChangedAt(env, me.account.id)) }),
      "POST /v1/me": (me) => changeNickname(env, request, me),
      "POST /v1/email/code": (me) => emailCode(env, request, me),
      "POST /v1/email": (me) => changeEmail(env, request, me),
      "POST /v1/logout": async (me) => {
        await env.DB.prepare("DELETE FROM sessions WHERE h = ?").bind(me.session.h).run();
        return reply({ ok: true });
      },
      "POST /v1/delete": (me) => deleteAccount(env, me),
      "PUT /v1/backup": (me) => putBackup(env, request, me),
      "GET /v1/backups": (me) => listBackups(env, me),
      "GET /v1/backup": (me) => getBackup(env, url, me),
      "GET /v1/matches": (me) => matchSync(env, request, url, me),
      "PUT /v1/matches": (me) => matchSync(env, request, url, me),
    };
    const route = routes[`${method} ${pathname}`];
    if (!route) return fail("not_found", 404);
    if (await limited(env.API_LIMITER, request, env)) return fail("too_often", 429, { wait: 60 });
    const me = await signedIn(env, request);
    if (!me) return fail("signed_out", 401);
    if (me.session.scope === "android" && !["GET /v1/matches", "POST /v1/logout"].includes(`${method} ${pathname}`)) {
      return fail("forbidden", 403);
    }
    return route(me);
  },

  async scheduled(event, env) {
    const now = Date.now();
    await env.DB.batch([
      env.DB.prepare("DELETE FROM code_sends WHERE at < ?").bind(now - DAY_MS),
      env.DB.prepare("DELETE FROM codes WHERE expires_at < ?").bind(now),
      env.DB.prepare("DELETE FROM code_fails WHERE at < ?").bind(now - DAY_MS),
    ]);
  },
};
