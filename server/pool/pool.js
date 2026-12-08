// 素材池（2026-12-02 用户定的）：玩家贡献截图和录像片段，给 Evo 的识别做适配、回归测试、训练小模型。
// Cloudflare Worker evo-pool，地址 https://pool.evotracker.cn（worker.js 只是外壳，逻辑都在这里，测试直接 import 这个文件）。
//
// 用户定的：Evo 自动贡献为主、网站上传为辅，两边进同一个池子（同一个上传接口、同一套信息）；必须登录 Evo 账户才能贡献；
// 不打码（截图里别的玩家的名字也拿来训练读名字），所以素材只给本人和开发者看，公开的只有张数；不设保留期、不自动清理；
// 征集清单只显示"已有累计几份"、不设上限（2026-12-05 起 Evo 自动传的一格满 ENOUGH 份就不收了，见 ENOUGH）；贡献榜按份数排，玩家自己选显示昵称还是匿名（默认匿名），后台能删、能拉黑、能藏昵称；
// 贡献榜只算网站上手动传的（2026-12-02 用户定的：Evo 自动传的全都不算，不然榜成了比谁玩得多；征集清单、我的份数照样都算）；
// 每份都能溯源（用户定的）：哪个账户、什么时候传的、从哪传的、Evo 版本，Evo 传的还有截图是什么时候截的、属于哪一局；
// 注销 Evo 账户时贡献的素材一起删（账户服务器经 service binding 调 worker.js 的 AccountHooks.deleteAccount）。
//
// 文件存不公开的 R2 存储桶 evo-pool（绑定 FILES），信息存 D1 数据库 evo-pool（绑定 DB，表见 schema.sql）。
// 认人：Evo 带账户的登录钥匙（Authorization: Bearer），这里经 service binding（ACCOUNT）问账户服务器 GET /v1/me；
// 网站在服务器上替玩家登录账户、拿到 id 和昵称以后马上让那把钥匙作废，给浏览器发素材池自己的 Cookie（账户的钥匙能下载云备份、
// 注销账户，不能进浏览器；2026-12-02 和"账号系统长线规划"窗口商量的）。不存邮箱、不存 IP、不写日志（wrangler.toml 关了 observability）。
//
// 接口（都回 JSON，出错 {ok: false, error: 代号}）：
// - GET  /v1/needs：征集清单 {ok, totals, levels, events, aspects, campaigns: [{id, title, note, kind, aspect, lang, event, have}],
//   coverage: [{aspect, lang, n}], cube: [{aspect, lang, event, n}]}，缓存 CACHE_SECONDS 秒。网站按"语言 × 画面比例 × 事件"三维显示
//   （2026-12-02 用户定的：征集清单先选你的语言和比例、再挑缺的事件；成果展示是每种语言一张小热力图），levels 是"急缺 / 还要 / 有一些 / 够多了"的分界
// - GET  /v1/board：贡献榜前 BOARD_SIZE 名 {ok, totals, board: [{rank, name（匿名是 null）, items, images, clips}]}（份数只算网站上传的），缓存 CACHE_SECONDS 秒
// - GET  /v1/me：我的 {ok, account: {nickname, show_name, name_block}, items, images, clips, bytes（全部）, web_items, web_images, web_clips（网站上传的）,
//   rank（按网站上传的排，没在网站上传过是 null）}
// - POST /v1/me {show_name}：榜上显示昵称还是匿名；昵称就是邮箱 @ 前面那段（QQ 号）、过不了词表时不能显示（422 name_not_allowed）
// - GET  /v1/items/check?sha256=…：这个文件我传过没有 {ok, exists}（Evo 传大文件前先问，省玩家的上传流量）
// - POST /v1/items：传一份。请求体就是文件本身；Content-Type 是 TYPES 里的一种，要有 Content-Length 和 X-Content-SHA256（文件的
//   SHA-256，R2 存的时候核对），X-Pool-Meta 是百分号编码的 JSON（screen、aspect、lang、reason、event（EVENTS 里的一种；不给就按 screen、reason
//   算，见 eventOf）、width、height，
//   captured_at 截图的时刻（毫秒）、match 这一局的编号（Evo 每局随便起的 16 位十六进制，同一局的串得起来），别的照原样存进 meta）。
//   同一个账户传同一个文件回 {ok, id, duplicate: true}，不算两次。一个账户一分钟最多 30 份（UPLOAD_LIMITER，回 429 too_many），
//   超了配额（QUOTA_TOTAL、QUOTA_DAY 等，见 overQuota）回 429 {error: "quota", which, max}；
//   Evo 自动传的、所在的格子已经满了 ENOUGH 份，回 400 {error: "enough"}（见 ENOUGH）
// - GET  /v1/my/items?before=编号：我传的，新的在前，一次 PAGE_SIZE 份；GET /v1/my/items/编号/file：下载我传的一份；DELETE /v1/my/items/编号：删掉
// - POST /v1/web/code {email, turnstile?}、POST /v1/web/login {email, code}、POST /v1/web/logout：网站登录（转给账户服务器）
// 网站用 Cookie 登录时，会改东西的请求（POST、DELETE）要带 X-Pool: 1 头（别的网站的网页发不出带这个头的请求，防跨站伪造）。
// 不回 CORS 头：网站和接口在同一个域名下。
// 暂停 Evo 自动上传（2026-12-07 用户要的）：wrangler.toml 的 EVO_UPLOAD_PAUSED 是 "1" 时，Evo 带钥匙来查重、上传
// （GET /v1/items/check、POST /v1/items）一律回 503 {error: "paused"}：挡在认人之前（不为它问账户服务器），什么都不存。
// Evo 0.8.1 起收到 503 只是这一轮停下、10 分钟后再试，截图留在玩家电脑上（对局中的截图攒到 3000 张就不再存新的），
// 不弹提示，只在运行记录里写一行；改回 "0" 再部署，就接着传（每天的配额照样管着，补传不会一下子冲上来）。
// 不能回 400、413、415：Evo 会当成"这一份不收"，把队列里的截图删掉。网站上传、我的、贡献榜、征集清单照常。
//
// 测试：node server/pool/test.mjs（不用 wrangler、不联网）

import { clientIp } from "../relay/client_ip.js";
import { readCappedText } from "../relay/body.js";  // 请求体带上限地流式读（2026-12-06）
import { blocked, cleanText } from "../stats/feedback.js";

export const MB = 1024 * 1024;
export const TYPES = {
  "image/jpeg": { kind: "image", ext: "jpg", max: 20 * MB },
  "image/png": { kind: "image", ext: "png", max: 20 * MB },
  "image/webp": { kind: "image", ext: "webp", max: 20 * MB },
  "video/mp4": { kind: "clip", ext: "mp4", max: 95 * MB },  // 一个请求最多 100 MB（域名的套餐定的），留点余地
};
export const MAX_META = 8192;       // X-Pool-Meta 解开以后最多几个字（JSON）
export const PAGE_SIZE = 50;
export const BOARD_SIZE = 100;
export const CACHE_SECONDS = 120;
export const SESSION_DAYS = 30;
export const COOKIE = "pool_s";
export const WEB_LABEL = "素材池网站";
export const GONE_MS = 3600 * 1000;  // 注销以后这么久里同一个账户传上来的不收（注销那一刻正好在传的）
// 配额（2026-12-04 安全修复，用户同意的数；原来只有一分钟几份的限速，一个账户能无限往 R2 里塞）：
// 一个账户算数的素材加起来最多 QUOTA_TOTAL；24 小时里最多 QUOTA_DAY_ITEMS 份、QUOTA_DAY 字节，
// 第一次传起 NEW_DAYS 天以内每天最多 QUOTA_DAY_NEW。一局对局中的截图最多 80 张 JPG，打得多的人一天几百 MB
export const QUOTA_TOTAL = 20 * 1024 * MB;
export const QUOTA_DAY = 1024 * MB;
export const QUOTA_DAY_NEW = 200 * MB;
export const QUOTA_DAY_ITEMS = 3000;
export const NEW_DAYS = 7;
const DAY_MS = 24 * 3600 * 1000;
const TOUCH_MS = 12 * 3600 * 1000;   // 网站登录最多 12 小时记一次"最后用过"
const MAX_JSON = 4096;
const ACCOUNT_URL = "https://account.internal";  // service binding 不看域名，随便写一个

const ID = /^[0-9a-z]{17}$/;
const SHA = /^[0-9a-f]{64}$/;
const ACCOUNT_ID = /^[0-9a-f]{32}$/;
const TAG = /^[a-z0-9_]{1,32}$/;
const ASPECT = /^\d{1,3}:\d{1,3}$/;
const LANG = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$/;
const VERSION = /^[0-9A-Za-z.\-]{1,20}$/;
const MATCH = /^[0-9a-f]{16}$/;
// 征集清单的"事件"一维（2026-12-02 用户定的 10 种，加上开箱的两种画面、对局中任意画面）：网站上选，Evo 传的按画面和挑它的原因算（eventOf）。
// 开箱：pack_open 开启组合包那一页；pack_multi 一次开多个组合包、开完的"组合包奖励"页（只开一个时没有这一页，用户说的）
export const EVENTS = ["summary", "xp", "lobby", "match_start", "hud_top", "knock", "assist_knock", "kill", "eliminated", "champion",
  "spectate", "pack_open", "pack_multi", "in_match"];  // assist_knock 助攻击倒提示（用户 12-02 要的，和击倒分开）
// 网站上分开显示的画面比例（2026-12-02 用户定的：4:3 分拉伸和带黑边；21:9、32:9 不算主流），别的算"其他"
// （other；网站上让玩家填游戏的长和宽，存在 meta 里；Evo 传的 21:9 照原样存，网站上算进"其他"）。
// 16:11 是 2026-12-07 加的（用户要征集 16:11 的截图，准备适配）。Evo 记的 29:20（2088×1440 这类）先照原样存、不算进 16:11（用户 12-07 说的）
export const ASPECTS = ["16:9", "16:10", "16:11", "4:3-stretch", "4:3-bars"];
export const LEVELS = [5, 30, 200];  // 少于 5 份急缺、少于 30 还要、少于 200 有一些、再多够多了（网站上传的照样收）
// 收够了就不收 Evo 自动传的（2026-12-05 用户定的：0.8.1 发布以后一天收七万份、三十几 GB，九成落在同几格的击杀、对局中、总结页截图）：
// 一格（类型 × 比例 × 语言 × 事件，和覆盖表、网站上的格子一样）没藏的满 ENOUGH 份以后，Evo 自动传来的回 400 enough
// （Evo 0.8.x 当成"这一份不收"：跳过、以后不再传这一份，接着传下一份）。照收：网站上手动传的、玩家在战绩页改过的局（reason corrected，
// Evo 认错了）、待确认的局（pending）。已经收下的不删；藏、删、注销让一格降到 ENOUGH 以下，就又收了
export const ENOUGH = 500;
const ALWAYS_REASONS = ["corrected", "pending"];
const FROM_REASON = { knock: "knock", assist_knock: "assist_knock", kill_change: "kill" };

// 画面比例统一成网站上的写法：ASPECTS 里的、other 照收；只写了 4:3 的（老版本、别的写法）按有没有黑边分拉伸 / 带黑边；
// 别的 16:9 这样的写法照收（网站上算"其他"）
export function aspectOf(aspect, bars) {
  if (typeof aspect !== "string") return "";
  if (ASPECTS.includes(aspect) || aspect === "other") return aspect;
  if (aspect === "4:3") return bars ? "4:3-bars" : "4:3-stretch";
  return ASPECT.test(aspect) ? aspect : "";
}

// 一份素材算哪种事件：给了 EVENTS 里的就用它；Evo 对局中存的按挑它的原因（击倒、击杀数变了），别的按画面
export function eventOf(screen, reason, event) {
  if (EVENTS.includes(event)) return event;
  if (screen === "in_match") return FROM_REASON[reason] || "in_match";
  return EVENTS.includes(screen) ? screen : "";
}
const CAPTURED_PAST = 400 * 86400 * 1000;  // 截图的时刻最早一年多以前（开关打开时可以连以前存下的一起传）
const CAPTURED_AHEAD = 86400 * 1000;       // 最晚比服务器快一天（玩家电脑的时钟不准）

// ---------- 小工具 ----------

export function reply(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...headers },
  });
}
const fail = (error, status = 400, extra = {}) => reply({ ok: false, error, ...extra }, status);

// 暂停 Evo 自动上传时要挡回的请求：Evo（带 Bearer 钥匙）来查重、上传，且 EVO_UPLOAD_PAUSED 是 "1"（见开头）
export function evoUploadPaused(env, request, pathname, method) {
  if (String(env.EVO_UPLOAD_PAUSED ?? "").trim() !== "1") return false;
  if (!/^Bearer /.test(request.headers.get("Authorization") || "")) return false;
  return (pathname === "/v1/items" && method === "POST") || (pathname === "/v1/items/check" && method === "GET");
}

export function randomHex(bytes) {
  return [...crypto.getRandomValues(new Uint8Array(bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function sha256(text) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// 时间在前的编号：9 位 36 进制毫秒（到 5188 年都是 9 位）+ 8 位十六进制随机
export function newId(now = Date.now()) {
  return now.toString(36).padStart(9, "0") + randomHex(4);
}

// 43 个字母数字的随机串（网站登录的 Cookie）
function newToken() {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  let out = "";
  while (out.length < 43) {
    for (const b of crypto.getRandomValues(new Uint8Array(64))) {
      if (b < 248 && out.length < 43) out += chars[b % 62];
    }
  }
  return out;
}

async function readJson(request) {
  // 带上限地流式读（server/relay/body.js）：以前是 `await request.text()` 再比长度，
  // 一个 100 MB 的 body 会先被整个读进内存才被拒（2026-12-06）
  const text = await readCappedText(request, MAX_JSON);
  if (text === null) return null;
  try {
    const body = JSON.parse(text);
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

// 玩家的 IP：经香港备用线路来的认它带来的真实 IP（口令对上才认，server/relay/client_ip.js）
const ipOf = (request, env) => clientIp(request, env, "");

function cookieOf(request) {
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const [name, ...rest] = part.trim().split("=");
    if (name === COOKIE) return rest.join("=");
  }
  return null;
}

// 昵称能不能公开：空 = 能；email_prefix 就是邮箱 @ 前面那段（新账户没有游戏名时默认用它，QQ 邮箱就是 QQ 号）；
// 别的是 feedback.js 词表的理由（words / link / contact）
export function nameBlock(nickname, email) {
  if (!nickname) return "empty";
  const prefix = typeof email === "string" ? email.split("@")[0].toLowerCase() : "";
  if (prefix && nickname.trim().toLowerCase() === prefix) return "email_prefix";
  return blocked(nickname) || "";
}

// ---------- 认人 ----------

// 问账户服务器这把钥匙是谁。把玩家的 IP 原样带过去（账户服务器按 IP 限速）
async function accountMe(env, request, token) {
  const res = await env.ACCOUNT.fetch(new Request(`${ACCOUNT_URL}/v1/me`, {
    headers: { Authorization: `Bearer ${token}`, "CF-Connecting-IP": ipOf(request, env) },
  }));
  if (res.status === 401) return { error: "signed_out", status: 401 };
  if (!res.ok) return { error: "account_unavailable", status: 503 };
  const body = await res.json().catch(() => null);
  const a = body?.account;
  if (!a || typeof a.id !== "string" || !ACCOUNT_ID.test(a.id)) return { error: "account_unavailable", status: 503 };
  const nickname = cleanText(a.nickname, 32) || "";
  return { id: a.id, nickname, name_block: nameBlock(nickname, a.email) };
}

// 贡献者那一行：没有就建，昵称变了就跟着改（不存邮箱）
async function touchContributor(env, who, now = Date.now()) {
  await env.DB.prepare(
    "INSERT INTO contributors (account_id, nickname, name_block, first_at, last_at) VALUES (?, ?, ?, ?, ?) "
    + "ON CONFLICT (account_id) DO UPDATE SET nickname = excluded.nickname, name_block = excluded.name_block "
    + "WHERE contributors.nickname != excluded.nickname OR contributors.name_block != excluded.name_block",
  ).bind(who.id, who.nickname, who.name_block, now, now).run();
}

// 这个请求是谁：Evo 带 Bearer 钥匙（source evo），网站带 Cookie（source web）。都没有回 null
async function whoIs(env, request) {
  const bearer = /^Bearer (\S{10,100})$/.exec(request.headers.get("Authorization") || "");
  if (bearer) {
    const me = await accountMe(env, request, bearer[1]);
    if (me.error) return me;
    await touchContributor(env, me);
    return { ...me, source: "evo" };
  }
  const token = cookieOf(request);
  if (!token) return null;
  const now = Date.now();
  const h = await sha256(token);
  const row = await env.DB.prepare(
    "SELECT s.account_id, s.seen_at, s.expires_at, c.nickname, c.name_block FROM web_sessions s "
    + "LEFT JOIN contributors c ON c.account_id = s.account_id WHERE s.h = ?",
  ).bind(h).first();
  if (!row || row.expires_at < now) {
    if (row) await env.DB.prepare("DELETE FROM web_sessions WHERE h = ?").bind(h).run();
    return { error: "signed_out", status: 401 };
  }
  if (now - row.seen_at > TOUCH_MS) {
    await env.DB.prepare("UPDATE web_sessions SET seen_at = ? WHERE h = ?").bind(now, h).run();
  }
  return { id: row.account_id, nickname: row.nickname ?? "", name_block: row.name_block ?? "", source: "web", session: h };
}

// ---------- 公开的：征集清单、贡献榜 ----------

async function cached(request, make) {
  const cache = globalThis.caches?.default;
  const key = new Request(new URL(request.url).origin + new URL(request.url).pathname);
  if (cache) {
    const hit = await cache.match(key);
    if (hit) return hit;
  }
  const body = await make();
  const res = new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": `public, max-age=${CACHE_SECONDS}` },
  });
  if (cache) await cache.put(key, res.clone());
  return res;
}

// 总数：份数算全部（Evo 自动传的也算）；贡献的玩家只数在网站上主动传过的（2026-12-02 用户定的，和贡献榜一样不算 Evo 自动传的）
async function totals(env) {
  const row = await env.DB.prepare(
    "SELECT COALESCE(SUM(CASE WHEN web_items > 0 THEN 1 ELSE 0 END), 0) AS contributors, COALESCE(SUM(items), 0) AS items, "
    + "COALESCE(SUM(images), 0) AS images, COALESCE(SUM(clips), 0) AS clips FROM contributors WHERE banned = 0 AND items > 0",
  ).first();
  return { contributors: row.contributors, items: row.items, images: row.images, clips: row.clips };
}

export async function needs(env) {
  const campaigns = await env.DB.prepare(
    "SELECT c.id, c.title, c.note, c.kind, c.aspect, c.lang, c.event, COALESCE((SELECT SUM(v.n) FROM coverage v WHERE "
    + "(c.kind = '' OR v.kind = c.kind) AND (c.aspect = '' OR v.aspect = c.aspect) AND (c.lang = '' OR v.lang = c.lang) "
    + "AND (c.event = '' OR v.event = c.event)), 0) AS have FROM campaigns c WHERE c.active = 1 ORDER BY c.sort, c.id",
  ).all();
  const coverage = await env.DB.prepare(
    "SELECT aspect, lang, SUM(n) AS n FROM coverage GROUP BY aspect, lang HAVING SUM(n) > 0 ORDER BY n DESC",
  ).all();
  const cube = await env.DB.prepare(
    "SELECT aspect, lang, event, SUM(n) AS n FROM coverage GROUP BY aspect, lang, event HAVING SUM(n) > 0",
  ).all();
  return {
    ok: true, totals: await totals(env), levels: LEVELS, events: EVENTS, aspects: ASPECTS,
    campaigns: campaigns.results, coverage: coverage.results, cube: cube.results,
  };
}

const shownName = (r) => (r.show_name && !r.name_hidden && !r.name_block ? r.nickname : null);

export async function board(env) {
  const rows = await env.DB.prepare(
    "SELECT nickname, name_block, show_name, name_hidden, web_items, web_images, web_clips FROM contributors "
    + "WHERE banned = 0 AND web_items > 0 ORDER BY web_items DESC, first_at ASC LIMIT ?",
  ).bind(BOARD_SIZE).all();
  const list = rows.results.map((r, i) => ({
    rank: i + 1, name: shownName(r), items: r.web_items, images: r.web_images, clips: r.web_clips,
  }));
  return { ok: true, totals: await totals(env), board: list };
}

// ---------- 我的 ----------

async function myView(env, who) {
  const c = await env.DB.prepare("SELECT * FROM contributors WHERE account_id = ?").bind(who.id).first();
  if (!c) {
    return {
      ok: true, account: { nickname: who.nickname, show_name: false, name_block: who.name_block },
      items: 0, images: 0, clips: 0, bytes: 0, web_items: 0, web_images: 0, web_clips: 0, rank: null,
    };
  }
  let rank = null;  // 和贡献榜一样只按网站上传的排
  if (!c.banned && c.web_items > 0) {
    const r = await env.DB.prepare(
      "SELECT COUNT(*) AS n FROM contributors WHERE banned = 0 AND web_items > 0 AND (web_items > ? OR (web_items = ? AND first_at < ?))",
    ).bind(c.web_items, c.web_items, c.first_at).first();
    rank = r.n + 1;
  }
  return {
    ok: true,
    account: { nickname: c.nickname, show_name: !!c.show_name, name_block: c.name_block, name_hidden: !!c.name_hidden, banned: !!c.banned },
    items: c.items, images: c.images, clips: c.clips, bytes: c.bytes,
    web_items: c.web_items, web_images: c.web_images, web_clips: c.web_clips, rank,
  };
}

async function setShowName(env, request, who) {
  const body = await readJson(request);
  if (!body || typeof body.show_name !== "boolean") return fail("bad_request");
  if (body.show_name && who.name_block) return fail("name_not_allowed", 422, { reason: who.name_block });
  await env.DB.prepare("UPDATE contributors SET show_name = ? WHERE account_id = ?").bind(body.show_name ? 1 : 0, who.id).run();
  return reply(await myView(env, who));
}

async function myItems(env, url, who) {
  const before = url.searchParams.get("before");
  const rows = await env.DB.prepare(
    "SELECT id, kind, source, content_type, bytes, screen, aspect, lang, reason, event, width, height, hidden, captured_at, "
    + "match_key, created_at "
    + "FROM items WHERE account_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
  ).bind(who.id, before && ID.test(before) ? before : "~", PAGE_SIZE).all();
  return reply({ ok: true, items: rows.results.map((r) => ({ ...r, hidden: !!r.hidden })), more: rows.results.length === PAGE_SIZE });
}

async function myFile(env, who, id) {
  const item = await env.DB.prepare("SELECT r2_key, content_type FROM items WHERE id = ? AND account_id = ?").bind(id, who.id).first();
  if (!item) return fail("not_found", 404);
  const obj = await env.FILES.get(item.r2_key);
  if (!obj) return fail("not_found", 404);
  return new Response(obj.body, { headers: { "Content-Type": item.content_type, "Cache-Control": "private, max-age=3600" } });
}

// ---------- 上传 ----------

function magicOk(type, head) {
  const at = (i, bytes) => bytes.every((b, k) => head[i + k] === b);
  const ascii = (s) => [...s].map((c) => c.charCodeAt(0));
  if (type === "image/jpeg") return at(0, [0xff, 0xd8, 0xff]);
  if (type === "image/png") return at(0, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  if (type === "image/webp") return at(0, ascii("RIFF")) && at(8, ascii("WEBP"));
  if (type === "video/mp4") return at(4, ascii("ftyp"));
  return false;
}

// X-Pool-Meta → 单独存的几列 + 原样存的 meta（JSON）。格式不对回 null
export function cleanMeta(header, now = Date.now()) {
  let raw = {};
  if (header) {
    let text;
    try {
      text = decodeURIComponent(header);
    } catch {
      return null;
    }
    if (text.length > MAX_META) return null;
    try {
      raw = JSON.parse(text);
    } catch {
      return null;
    }
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  }
  const tag = (v) => (typeof v === "string" && TAG.test(v) ? v : "");
  const size = (v) => (Number.isInteger(v) && v > 0 && v <= 20000 ? v : null);
  return {
    screen: tag(raw.screen),
    aspect: aspectOf(raw.aspect, raw.bars),
    lang: typeof raw.lang === "string" && LANG.test(raw.lang) ? raw.lang : "",
    reason: tag(raw.reason),
    event: eventOf(tag(raw.screen), tag(raw.reason), tag(raw.event)),
    width: size(raw.width),
    height: size(raw.height),
    captured_at: Number.isInteger(raw.captured_at) && raw.captured_at > now - CAPTURED_PAST && raw.captured_at < now + CAPTURED_AHEAD
      ? raw.captured_at : null,
    match: typeof raw.match === "string" && MATCH.test(raw.match) ? raw.match : "",
    meta: JSON.stringify(raw),
  };
}

async function checkExists(env, url, who) {
  const sha = (url.searchParams.get("sha256") || "").toLowerCase();
  if (!SHA.test(sha)) return fail("bad_sha256");
  const row = await env.DB.prepare("SELECT id FROM items WHERE account_id = ? AND sha256 = ?").bind(who.id, sha).first();
  return reply({ ok: true, exists: !!row, id: row?.id ?? null });
}

async function recentlyGone(env, accountId, now = Date.now()) {
  const row = await env.DB.prepare("SELECT at FROM gone WHERE account_id = ?").bind(accountId).first();
  return !!row && now - row.at < GONE_MS;
}

// 这一份传上来会不会超配额：超了回 {which, max}，没超回 null。今天的按 items 数（编号是时间在前的，按编号范围只扫最近 24 小时的；
// 藏起来的也算，R2 里照样占地方），一共的按 contributors.bytes（算数的）。"第一次传"按这个账户最早那份的编号算出时刻
async function overQuota(env, accountId, length, now) {
  const since = (now - DAY_MS).toString(36).padStart(9, "0");
  const row = await env.DB.prepare(
    "SELECT COUNT(*) AS n, COALESCE(SUM(bytes), 0) AS day_bytes, (SELECT MIN(id) FROM items WHERE account_id = ?) AS first, "
    + "(SELECT bytes FROM contributors WHERE account_id = ?) AS total FROM items WHERE account_id = ? AND id >= ?",
  ).bind(accountId, accountId, accountId, since).first();
  const firstAt = row.first ? parseInt(row.first.slice(0, 9), 36) : now;
  const dayCap = now - firstAt < NEW_DAYS * DAY_MS ? QUOTA_DAY_NEW : QUOTA_DAY;
  if ((row.total ?? 0) + length > QUOTA_TOTAL) return { which: "total", max: QUOTA_TOTAL };
  if (row.n >= QUOTA_DAY_ITEMS) return { which: "day_items", max: QUOTA_DAY_ITEMS };
  if (row.day_bytes + length > dayCap) return { which: "day", max: dayCap };
  return null;
}

// 这一份所在的格子收够了没有（只管 Evo 自动传的，见 ENOUGH）
async function enough(env, who, kind, meta) {
  if (who.source !== "evo" || ALWAYS_REASONS.includes(meta.reason)) return false;
  const row = await env.DB.prepare("SELECT n FROM coverage WHERE kind = ? AND aspect = ? AND lang = ? AND event = ?")
    .bind(kind, meta.aspect, meta.lang, meta.event).first();
  return (row?.n ?? 0) >= ENOUGH;
}

// 把请求体读完扔掉（不存）
async function drain(body) {
  try {
    await body.pipeTo(new WritableStream());
  } catch { /* 玩家那边断了也没关系 */ }
}

async function upload(env, request, who) {
  const now = Date.now();
  if (await recentlyGone(env, who.id, now)) return fail("signed_out", 401);
  const c = await env.DB.prepare("SELECT banned FROM contributors WHERE account_id = ?").bind(who.id).first();
  if (c?.banned) return fail("banned", 403);
  if (env.UPLOAD_LIMITER) {
    const { success } = await env.UPLOAD_LIMITER.limit({ key: who.id });
    if (!success) return fail("too_many", 429);
  }
  const type = (request.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase();
  const spec = TYPES[type];
  if (!spec) return fail("bad_type", 415);
  const length = Number(request.headers.get("Content-Length"));
  if (!Number.isInteger(length) || length <= 0) return fail("length_required", 411);
  if (length > spec.max) return fail("too_large", 413, { max: spec.max });
  const sha = (request.headers.get("X-Content-SHA256") || "").toLowerCase();
  if (!SHA.test(sha)) return fail("bad_sha256");
  const meta = cleanMeta(request.headers.get("X-Pool-Meta"), now);
  if (!meta) return fail("bad_meta");
  const version = request.headers.get("X-Evo-Version") || "";
  if (!request.body) return fail("length_required", 411);

  const dup = await env.DB.prepare("SELECT id FROM items WHERE account_id = ? AND sha256 = ?").bind(who.id, sha).first();
  if (dup) {
    await request.body.cancel().catch(() => {});
    return reply({ ok: true, id: dup.id, duplicate: true });
  }
  // 收够了的格子回 400 enough。先把文件读完再回：没读完就回，Evo 可能还没发完、连接被断，当成"连不上"，
  // 过一会儿又传这一份、一直卡在它上面；读完了回 400，Evo 0.8.x 跳过这一份、以后不再传
  if (await enough(env, who, spec.kind, meta)) {
    await drain(request.body);
    return fail("enough", 400);
  }
  // 超配额回 429：Evo 0.8.x 收到 429 是"这一轮先停、过一会儿再传"；400、413、415 是"这一份不收、以后不再传"，不能用那几个
  const over = await overQuota(env, who.id, length, now);
  if (over) {
    await request.body.cancel().catch(() => {});
    return fail("quota", 429, over);
  }

  // 一边收一边查：开头几个字节是不是这种文件、总共是不是 Content-Length 那么多；R2 存的时候再核对 SHA-256
  const id = newId(now);
  const day = new Date(now).toISOString().slice(0, 7).replace("-", "/");
  const key = `${spec.kind}/${day}/${id}.${spec.ext}`;
  let problem = null;
  let seen = 0;
  let head = new Uint8Array(0);
  let checked = false;
  const checkHead = (controller) => {
    checked = true;
    if (!magicOk(type, head)) {
      problem = "bad_file";
      controller.error(new Error(problem));
      return false;
    }
    return true;
  };
  const checker = new TransformStream({
    transform(chunk, controller) {
      seen += chunk.byteLength;
      if (seen > length) {
        problem = "too_large";
        controller.error(new Error(problem));
        return;
      }
      if (!checked) {
        const merged = new Uint8Array(head.length + chunk.byteLength);
        merged.set(head);
        merged.set(chunk, head.length);
        head = merged.slice(0, 16);
        if (head.length >= 12 && !checkHead(controller)) return;
      }
      controller.enqueue(chunk);
    },
    flush(controller) {
      if (!checked && !checkHead(controller)) return;
      if (seen !== length) {
        problem = "bad_length";
        controller.error(new Error(problem));
      }
    },
  });
  const fixed = typeof FixedLengthStream === "function" ? new FixedLengthStream(length) : new TransformStream();
  request.body.pipeThrough(checker).pipeTo(fixed.writable).catch(() => {});
  try {
    await env.FILES.put(key, fixed.readable, {
      sha256: sha,
      httpMetadata: { contentType: type },
      customMetadata: { account: who.id, id },
    });
  } catch (e) {
    if (problem) return fail(problem, problem === "too_large" ? 413 : 400);
    // Workers R2 将错误码放在消息末尾；只把 InvalidDigest 和 BadDigest 判为永久拒收。
    const code = /\((\d+)\)\s*$/.exec(String(e?.message ?? ""))?.[1];
    if (code === "10014" || code === "10037") return fail("bad_sha256", 400);
    console.error("pool: R2 写入失败，等客户端重试", code ?? "unknown");
    return fail("busy", 503);
  }

  // 记下来。注销那一刻正好在传的不记（gone），同一个文件同时传了两次的只记一次（唯一索引）
  const k = [spec.kind, meta.aspect, meta.lang, meta.event];
  try {
    const [ins] = await env.DB.batch([
      env.DB.prepare(
        "INSERT INTO items (id, account_id, kind, source, content_type, bytes, sha256, r2_key, screen, aspect, lang, reason, event, "
        + "width, height, evo_version, meta, captured_at, match_key, created_at) "
        + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? "
        + "WHERE NOT EXISTS (SELECT 1 FROM gone WHERE account_id = ? AND at > ?)",
      ).bind(id, who.id, spec.kind, who.source, type, length, sha, key, meta.screen, meta.aspect, meta.lang, meta.reason,
        meta.event, meta.width, meta.height, VERSION.test(version) ? version : "", meta.meta, meta.captured_at, meta.match, now,
        who.id, now - GONE_MS),
      env.DB.prepare(
        `UPDATE contributors SET items = items + 1, ${counted(spec.kind, who.source === "web")}, `
        + "bytes = bytes + ?, last_at = ? WHERE account_id = ? AND EXISTS (SELECT 1 FROM items WHERE id = ?)",
      ).bind(length, now, who.id, id),
      env.DB.prepare(
        "INSERT INTO coverage (kind, aspect, lang, event, n) SELECT ?, ?, ?, ?, 1 WHERE EXISTS (SELECT 1 FROM items WHERE id = ?) "
        + "ON CONFLICT (kind, aspect, lang, event) DO UPDATE SET n = n + 1",
      ).bind(...k, id),
    ]);
    if (!ins.meta.changes) {
      await env.FILES.delete(key);
      return fail("signed_out", 401);
    }
  } catch (e) {
    await env.FILES.delete(key);
    const again = await env.DB.prepare("SELECT id FROM items WHERE account_id = ? AND sha256 = ?").bind(who.id, sha).first();
    if (again) return reply({ ok: true, id: again.id, duplicate: true });
    throw e;
  }
  return reply({ ok: true, id });
}

// ---------- 删、藏（玩家删自己的、后台用）----------

// 让一批没藏起来的素材不再算数：覆盖表按（类型 × 比例 × 语言 × 画面）减掉
function coverageDown(env, rows) {
  const groups = new Map();
  for (const r of rows) {
    if (r.hidden) continue;
    const key = JSON.stringify([r.kind, r.aspect, r.lang, r.event]);
    groups.set(key, (groups.get(key) ?? 0) + 1);
  }
  return [...groups].map(([key, n]) => env.DB.prepare(
    "UPDATE coverage SET n = MAX(n - ?, 0) WHERE kind = ? AND aspect = ? AND lang = ? AND event = ?",
  ).bind(n, ...JSON.parse(key)));
}

// 上传时给贡献者加一的那几列：全部的份数，网站上传的另外再记一份（贡献榜只看网站上传的）
function counted(kind, web) {
  const each = kind === "clip" ? "clips" : "images";
  return `${each} = ${each} + 1${web ? `, web_items = web_items + 1, web_${each} = web_${each} + 1` : ""}`;
}

// 按 items 重新数贡献者的份数（删、藏、拉黑以后用；上传时是直接加一）。where 挑要数的贡献者
function recountSql(where) {
  const mine = "FROM items i WHERE i.account_id = contributors.account_id AND i.hidden = 0";
  const n = (more = "") => `(SELECT COUNT(*) ${mine}${more})`;
  return "UPDATE contributors SET "
    + `items = ${n()}, images = ${n(" AND i.kind = 'image'")}, clips = ${n(" AND i.kind = 'clip'")}, `
    + `web_items = ${n(" AND i.source = 'web'")}, web_images = ${n(" AND i.source = 'web' AND i.kind = 'image'")}, `
    + `web_clips = ${n(" AND i.source = 'web' AND i.kind = 'clip'")}, `
    + `bytes = (SELECT COALESCE(SUM(i.bytes), 0) ${mine}) WHERE ${where}`;
}

function recount(env, accountId) {
  return env.DB.prepare(recountSql("account_id = ?")).bind(accountId);
}

// 一次数一批贡献者（编号用一个 JSON 数组传：D1 每条语句最多绑定 100 个参数）
function recountMany(env, accountIds) {
  return env.DB.prepare(recountSql("account_id IN (SELECT value FROM json_each(?))")).bind(JSON.stringify(accountIds));
}

export async function deleteItem(env, id, accountId = null) {
  if (typeof id !== "string" || !ID.test(id)) return false;
  const item = await env.DB.prepare("SELECT * FROM items WHERE id = ?").bind(id).first();
  if (!item || (accountId && item.account_id !== accountId)) return false;
  await env.FILES.delete(item.r2_key);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM items WHERE id = ?").bind(id),
    ...coverageDown(env, [item]),
    recount(env, item.account_id),
  ]);
  return true;
}

export async function setItemHidden(env, id, hidden) {
  if (typeof id !== "string" || !ID.test(id)) return false;
  const item = await env.DB.prepare("SELECT * FROM items WHERE id = ?").bind(id).first();
  if (!item || !!item.hidden === !!hidden) return !!item;
  const k = [item.kind, item.aspect, item.lang, item.event];
  await env.DB.batch([
    env.DB.prepare("UPDATE items SET hidden = ? WHERE id = ?").bind(hidden ? 1 : 0, id),
    hidden ? coverageDown(env, [item])[0] : env.DB.prepare(
      "INSERT INTO coverage (kind, aspect, lang, event, n) VALUES (?, ?, ?, ?, 1) "
      + "ON CONFLICT (kind, aspect, lang, event) DO UPDATE SET n = n + 1",
    ).bind(...k),
    recount(env, item.account_id),
  ]);
  return true;
}

// 拉黑：不收他传的、不上榜，他传过的都藏起来（取消拉黑不会自动放出来，要一份份放）
export async function setBanned(env, accountId, banned) {
  if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId)) return false;
  const c = await env.DB.prepare("SELECT banned FROM contributors WHERE account_id = ?").bind(accountId).first();
  if (!c) return false;
  if (!banned) {
    await env.DB.prepare("UPDATE contributors SET banned = 0 WHERE account_id = ?").bind(accountId).run();
    return true;
  }
  const rows = (await env.DB.prepare("SELECT kind, aspect, lang, event, hidden FROM items WHERE account_id = ? AND hidden = 0")
    .bind(accountId).all()).results;
  await env.DB.batch([
    env.DB.prepare("UPDATE items SET hidden = 1 WHERE account_id = ? AND hidden = 0").bind(accountId),
    ...coverageDown(env, rows),
    env.DB.prepare("UPDATE contributors SET banned = 1 WHERE account_id = ?").bind(accountId),
    recount(env, accountId),
  ]);
  return true;
}

export async function setNameHidden(env, accountId, hidden) {
  if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId)) return false;
  const r = await env.DB.prepare("UPDATE contributors SET name_hidden = ? WHERE account_id = ?").bind(hidden ? 1 : 0, accountId).run();
  return r.meta.changes > 0;
}

// 注销 Evo 账户时账户服务器调（worker.js 的 AccountHooks.deleteAccount）：这个账户传的全删掉。
// 能重复调；一份都没有也算成功。先记下 gone，注销那一刻正好在传的也不会留下
export async function deleteAccount(env, accountId) {
  if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId)) throw new Error("bad account id");
  const now = Date.now();
  await env.DB.batch([
    env.DB.prepare("INSERT INTO gone (account_id, at) VALUES (?, ?) ON CONFLICT (account_id) DO UPDATE SET at = excluded.at")
      .bind(accountId, now),
    env.DB.prepare("DELETE FROM gone WHERE at < ?").bind(now - 24 * GONE_MS),
  ]);
  let deleted = 0;
  for (;;) {
    const rows = (await env.DB.prepare("SELECT id, r2_key, kind, aspect, lang, event, hidden FROM items WHERE account_id = ? LIMIT 500")
      .bind(accountId).all()).results;
    if (!rows.length) break;
    await env.FILES.delete(rows.map((r) => r.r2_key));
    const ids = rows.map((r) => r.id);
    await env.DB.batch([
      // 每批最多 500 条，D1 每条语句最多绑定 100 个参数；用一个 JSON 数组传这一批编号。
      env.DB.prepare("DELETE FROM items WHERE id IN (SELECT value FROM json_each(?))").bind(JSON.stringify(ids)),
      ...coverageDown(env, rows),
    ]);
    deleted += rows.length;
  }
  await env.DB.batch([
    env.DB.prepare("DELETE FROM contributors WHERE account_id = ?").bind(accountId),
    env.DB.prepare("DELETE FROM web_sessions WHERE account_id = ?").bind(accountId),
  ]);
  return { ok: true, deleted };
}

// 清空 Evo 自动传的（2026-12-07 用户定的：给服务器减负，那时约 10 万张、48 GB；本机没备份，用户说直接删）。
// 网站上手动传的不动，藏起来的也一起删。后台「素材」页的按钮调：一次最多 PURGE_ROUNDS 批、每批 PURGE_BATCH 份
// （一次运行能发的子请求有上限，每批 3 个），回 {deleted 这次删了几份, left 还剩几份}，没删完再点一次。
// 和注销一样先删 R2 的文件、再删记录（删到一半出错，重来时记录还在，接着删），覆盖表按删掉的减，贡献者的份数按剩下的重数。
// 自动上传要一直停着（开头的 EVO_UPLOAD_PAUSED）：删了以后每一格都不满 ENOUGH 了，一恢复又会收进来
export const PURGE_BATCH = 500;
export const PURGE_ROUNDS = 20;

export async function purgeEvo(env, rounds = PURGE_ROUNDS) {
  let deleted = 0;
  for (let i = 0; i < rounds; i++) {
    const rows = (await env.DB.prepare(
      "SELECT id, account_id, r2_key, kind, aspect, lang, event, hidden FROM items WHERE source = 'evo' LIMIT ?",
    ).bind(PURGE_BATCH).all()).results;
    if (!rows.length) break;
    await env.FILES.delete(rows.map((r) => r.r2_key));
    await env.DB.batch([
      env.DB.prepare("DELETE FROM items WHERE id IN (SELECT value FROM json_each(?))").bind(JSON.stringify(rows.map((r) => r.id))),
      ...coverageDown(env, rows),
      recountMany(env, [...new Set(rows.map((r) => r.account_id))]),
    ]);
    deleted += rows.length;
  }
  return { deleted, left: await evoCount(env) };
}

async function evoCount(env) {
  return (await env.DB.prepare("SELECT COUNT(*) AS n FROM items WHERE source = 'evo'").first()).n;
}

// ---------- 后台（worker.js 的 Admin，只能经 service binding 调）----------

export async function overview(env) {
  const coverage = (await env.DB.prepare("SELECT kind, aspect, lang, event, n FROM coverage WHERE n > 0 ORDER BY n DESC").all()).results;
  const campaigns = (await env.DB.prepare("SELECT * FROM campaigns ORDER BY sort, id").all()).results;
  return { totals: await totals(env), coverage, campaigns, evo: await evoCount(env) };  // evo：Evo 自动传的还有几份（藏了的也算）
}

// 后台列素材（新的在前）：可以只看某个账户、某一局（match）、藏没藏。每一行带着谁传的（账户编号、昵称）、什么时候传的、截的
export async function listItems(env, { before, account, match, hidden, limit } = {}) {
  const where = ["i.id < ?"];
  const args = [typeof before === "string" && ID.test(before) ? before : "~"];
  if (typeof account === "string" && ACCOUNT_ID.test(account)) {
    where.push("i.account_id = ?");
    args.push(account);
  }
  if (typeof match === "string" && MATCH.test(match)) {
    where.push("i.match_key = ?");
    args.push(match);
  }
  if (hidden === true || hidden === false) {
    where.push("i.hidden = ?");
    args.push(hidden ? 1 : 0);
  }
  const n = Math.min(Math.max(Number.isInteger(limit) ? limit : PAGE_SIZE, 1), 200);
  const rows = await env.DB.prepare(
    `SELECT i.*, c.nickname FROM items i LEFT JOIN contributors c ON c.account_id = i.account_id WHERE ${where.join(" AND ")} `
    + "ORDER BY i.id DESC LIMIT ?",
  ).bind(...args, n).all();
  return rows.results;
}

export async function itemFile(env, id) {
  if (typeof id !== "string" || !ID.test(id)) return null;
  const item = await env.DB.prepare("SELECT r2_key, content_type FROM items WHERE id = ?").bind(id).first();
  if (!item) return null;
  const obj = await env.FILES.get(item.r2_key);
  return obj ? { contentType: item.content_type, body: obj.body } : null;
}

// ---------- 导出：批量下载去训练（2026-12-04 用户定的，经后台 server/team 的下载钥匙调） ----------
// 同步脚本 tools/pool_sync.py 每次先列全部编号（exportIds），本机没有的再要详情（exportRows）、下载文件（exportFile）；
// 服务器上没有了的（删了、藏了、拉黑、注销）本机也删。只给没藏的；不给账户编号、昵称、存储位置（训练用不上，少给）
export const EXPORT_IDS_MAX = 5000;
export const EXPORT_ROWS_MAX = 100;
const EXPORT_COLUMNS = "id, kind, source, content_type, bytes, sha256, screen, aspect, lang, reason, event, width, height, "
  + "evo_version, meta, created_at, captured_at, match_key";

// 没藏的素材按编号从小到大（上传的先后）一页页列：{items: [[编号, SHA-256], ...], next: 下一页从哪个编号之后接着列，没有了是 null}
export async function exportIds(env, { after, limit } = {}) {
  const n = Number.isInteger(limit) ? Math.min(Math.max(limit, 1), EXPORT_IDS_MAX) : EXPORT_IDS_MAX;
  const from = typeof after === "string" && ID.test(after) ? after : "";
  const rows = (await env.DB.prepare("SELECT id, sha256 FROM items WHERE hidden = 0 AND id > ? ORDER BY id LIMIT ?")
    .bind(from, n).all()).results;
  return { items: rows.map((r) => [r.id, r.sha256]), next: rows.length === n ? rows.at(-1).id : null };
}

// 一次最多 100 份的详情（编号不对的、藏了的、删了的不回）；meta 解开成对象（里面有这一局的答案）
export async function exportRows(env, ids) {
  const want = [...new Set(Array.isArray(ids) ? ids.filter((id) => typeof id === "string" && ID.test(id)) : [])].slice(0, EXPORT_ROWS_MAX);
  if (!want.length) return [];
  const rows = (await env.DB.prepare(`SELECT ${EXPORT_COLUMNS} FROM items WHERE hidden = 0 AND id IN (${want.map(() => "?").join(",")}) ORDER BY id`)
    .bind(...want).all()).results;
  return rows.map((r) => {
    let meta = {};
    try { meta = JSON.parse(r.meta); } catch { /* 坏了就当空的 */ }
    return { ...r, meta };
  });
}

// 下载一份（藏了的、删了的回 null）
export async function exportFile(env, id) {
  if (typeof id !== "string" || !ID.test(id)) return null;
  const item = await env.DB.prepare("SELECT r2_key, content_type, bytes, sha256 FROM items WHERE id = ? AND hidden = 0").bind(id).first();
  if (!item) return null;
  const obj = await env.FILES.get(item.r2_key);
  return obj ? { contentType: item.content_type, bytes: item.bytes, sha256: item.sha256, body: obj.body } : null;
}

export async function saveCampaign(env, c) {
  const title = cleanText(c?.title, 60);
  if (!title) return null;
  const note = cleanText(c.note ?? "", 300, true) ?? "";
  const kind = c.kind === "image" || c.kind === "clip" ? c.kind : "";
  const aspect = aspectOf(c.aspect, false);
  const lang = typeof c.lang === "string" && LANG.test(c.lang) ? c.lang : "";
  const event = EVENTS.includes(c.event) ? c.event : "";
  const active = c.active === false ? 0 : 1;
  const sort = Number.isInteger(c.sort) ? c.sort : 0;
  if (Number.isInteger(c.id)) {
    await env.DB.prepare("UPDATE campaigns SET title = ?, note = ?, kind = ?, aspect = ?, lang = ?, event = ?, active = ?, sort = ? WHERE id = ?")
      .bind(title, note, kind, aspect, lang, event, active, sort, c.id).run();
    return c.id;
  }
  const r = await env.DB.prepare(
    "INSERT INTO campaigns (title, note, kind, aspect, lang, event, active, sort, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
  ).bind(title, note, kind, aspect, lang, event, active, sort, Date.now()).run();
  return r.meta.last_row_id;
}

export async function deleteCampaign(env, id) {
  const r = await env.DB.prepare("DELETE FROM campaigns WHERE id = ?").bind(id).run();
  return r.meta.changes > 0;
}

// ---------- 网站登录 ----------

async function verifyTurnstile(env, token, ip) {
  if (!env.TURNSTILE_SECRET) return true;
  if (typeof token !== "string" || !token || token.length > 2048) return false;
  const form = new FormData();
  form.append("secret", env.TURNSTILE_SECRET);
  form.append("response", token);
  if (ip) form.append("remoteip", ip);
  try {
    const res = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body: form });
    return (await res.json())?.success === true;
  } catch {
    return false;
  }
}

// 转给账户服务器，原样回它的话
async function toAccount(env, request, path, body, token = null) {
  const headers = { "Content-Type": "application/json", "CF-Connecting-IP": ipOf(request, env) };
  if (token) headers.Authorization = `Bearer ${token}`;
  return env.ACCOUNT.fetch(new Request(`${ACCOUNT_URL}${path}`, { method: "POST", headers, body: JSON.stringify(body) }));
}

async function passThrough(res) {
  return new Response(await res.text(), {
    status: res.status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

async function webCode(env, request) {
  const body = await readJson(request);
  if (!body || typeof body.email !== "string") return fail("bad_request");
  if (!(await verifyTurnstile(env, body.turnstile, ipOf(request, env)))) return fail("turnstile", 403);
  return passThrough(await toAccount(env, request, "/v1/code", { email: body.email }));
}

// 在服务器上替玩家登录账户 → 问是谁 → 马上让那把钥匙作废 → 发素材池自己的 Cookie。账户的钥匙一直不出服务器
async function webLogin(env, request) {
  const body = await readJson(request);
  if (!body || typeof body.email !== "string" || typeof body.code !== "string") return fail("bad_request");
  const res = await toAccount(env, request, "/v1/login", { email: body.email, code: body.code, device: randomHex(16), label: WEB_LABEL });
  if (!res.ok) return passThrough(res);
  const login = await res.json().catch(() => null);
  if (!login?.token) return fail("account_unavailable", 503);
  const me = await accountMe(env, request, login.token);
  await toAccount(env, request, "/v1/logout", {}, login.token).catch(() => {});
  if (me.error) return fail(me.error, me.status);
  const now = Date.now();
  await touchContributor(env, me, now);
  const token = newToken();
  await env.DB.batch([
    env.DB.prepare("INSERT INTO web_sessions (h, account_id, created_at, seen_at, expires_at) VALUES (?, ?, ?, ?, ?)")
      .bind(await sha256(token), me.id, now, now, now + SESSION_DAYS * 24 * 3600 * 1000),
    env.DB.prepare("DELETE FROM web_sessions WHERE expires_at < ?").bind(now),
  ]);
  const view = await myView(env, { ...me, source: "web" });
  return reply(view, 200, {
    "Set-Cookie": `${COOKIE}=${token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${SESSION_DAYS * 24 * 3600}`,
  });
}

async function webLogout(env, request) {
  const token = cookieOf(request);
  if (token) await env.DB.prepare("DELETE FROM web_sessions WHERE h = ?").bind(await sha256(token)).run();
  return reply({ ok: true }, 200, { "Set-Cookie": `${COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0` });
}

// ---------- 路由 ----------

export async function handle(request, env) {
  const url = new URL(request.url);
  const { pathname } = url;
  const method = request.method;
  try {
    if (method === "GET" && pathname === "/v1/needs") return await cached(request, () => needs(env));
    if (method === "GET" && pathname === "/v1/board") return await cached(request, () => board(env));
    if (method === "POST" && pathname === "/v1/web/code") return await webCode(env, request);
    if (method === "POST" && pathname === "/v1/web/login") return await webLogin(env, request);
    if (method === "POST" && pathname === "/v1/web/logout") return await webLogout(env, request);

    const mine = /^\/v1\/my\/items\/([0-9a-z]{17})(\/file)?$/.exec(pathname);
    const known = pathname === "/v1/me" || pathname === "/v1/items" || pathname === "/v1/items/check"
      || pathname === "/v1/my/items" || mine;
    if (!known) return fail("not_found", 404);
    if (evoUploadPaused(env, request, pathname, method)) return fail("paused", 503);

    const who = await whoIs(env, request);
    if (!who) return fail("signed_out", 401);
    if (who.error) return fail(who.error, who.status);
    // 网站（Cookie）发的会改东西的请求要带 X-Pool 头：别的网站的网页带不了这个头（防跨站伪造）
    if (who.source === "web" && method !== "GET" && request.headers.get("X-Pool") !== "1") return fail("forbidden", 403);

    if (pathname === "/v1/me") {
      if (method === "GET") return reply(await myView(env, who));
      if (method === "POST") return await setShowName(env, request, who);
    } else if (pathname === "/v1/items/check" && method === "GET") {
      return await checkExists(env, url, who);
    } else if (pathname === "/v1/items" && method === "POST") {
      return await upload(env, request, who);
    } else if (pathname === "/v1/my/items" && method === "GET") {
      return await myItems(env, url, who);
    } else if (mine && mine[2] && method === "GET") {
      return await myFile(env, who, mine[1]);
    } else if (mine && !mine[2] && method === "DELETE") {
      return (await deleteItem(env, mine[1], who.id)) ? reply({ ok: true }) : fail("not_found", 404);
    }
    return fail("method_not_allowed", 405);
  } catch (e) {
    console.error(e?.stack || e);
    return fail("server_error", 500);
  }
}
