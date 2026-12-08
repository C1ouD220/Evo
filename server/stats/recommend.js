// 推荐主播（2026-12-08，反馈版 #136；用户定的）：玩家在 Evo 电竞页「正在进行」标题那行、主播的看直播页名单最下面点「推荐主播」，
// 填直播间地址、是选手还是主播、在哪个平台、推荐理由（最多 REASON_MAX 个字），发到这里（code/recommend.py）。
// 赛管在 Evo 后台 team.evotracker.cn 的「主播推荐」页审核（server/team/recommend.js，同一个数据库）：点"通过"打开填好平台和房间号的
// 表单，选手加进选手库、主播加进主播名单，发布以后大家才看得到。
// - 不用登录（用户定的）：和反馈版一样用 Evo 的"反馈编号"认电脑，这里只存它的 SHA-256（feedback.js 的 digest，同一种算法）。
//   不存 IP 地址
// - 不公开：玩家看不到别人推荐了谁，自己推荐的也不显示审核结果（用户定的），所以只有一个 POST
// - 表在 recommend.sql（和反馈版、匿名统计在同一个 D1 数据库 evo-stats 里）
//
// POST /v1/recommend：{id 反馈编号, url 直播间地址, platform, kind player 选手 / streamer 主播, reason 推荐理由, version}
//   → {ok, n 编号}。同一台电脑一天内推荐过同一个地址：不再记一条，回原来那条（again: true）
// - 地址只收这几个平台的网站（HOSTS，手机 App 分享的短链 b23.tv、v.douyin.com 也收），平台要和地址对得上；
//   能从地址里认出房间号的（roomFromLink，规则照 PureLive 的 roomIdFromUrl）一起存下，给后台填表、认"已经在名单里了"用
// - 理由查敏感词和网址（feedback.js 的 blocked）；不查联系方式：理由只有赛管看得到，写房间号这种长数字也不该挡
// - 一台电脑一天最多 DAILY_PER_DEVICE 条、全站一天最多 DAILY_TOTAL 条；同一个 IP 一分钟最多 5 次（RECOMMEND_LIMITER，
//   只在 Cloudflare 那边短时间计数，同 feedback.js）
// 回答里的 error 是代号，Evo 换成给玩家看的话（code/recommend.py 的 ERRORS）。
// 测试：node server/stats/test_recommend.mjs

import { rateKey } from "../relay/client_ip.js";
import { blocked, cleanText, digest } from "./feedback.js";

export const RECOMMEND_PATH = "/v1/recommend";
export const KINDS = ["player", "streamer"];
export const STATUSES = ["pending", "approved", "rejected"];
export const REASON_MAX = 100;
export const URL_MAX = 300;
export const DAILY_PER_DEVICE = 5;
export const DAILY_TOTAL = 300;  // 一天所有人加起来最多收几条（有人换着编号刷时兜底）
const MAX_BODY = 8 * 1024;
const FID = /^[0-9a-f]{32}$/;
const VERSION = /^[0-9A-Za-z.\-]{1,20}$/;

// 每个平台认哪些网站：exact 只认这几个主机名，domain 连子域名一起认（www.、m. 这些）
const HOSTS = {
  douyu: { domain: ["douyu.com"] },
  huya: { domain: ["huya.com"] },
  bilibili: { exact: ["live.bilibili.com", "www.bilibili.com", "bilibili.com", "b23.tv"] },
  douyin: { exact: ["live.douyin.com", "www.douyin.com", "v.douyin.com"] },
  twitch: { exact: ["www.twitch.tv", "twitch.tv", "m.twitch.tv", "player.twitch.tv"] },
};
// 房间号的规矩同 server/team/esports.js 的 roomOk（Evo 的 live_status.room_ok）：斗鱼、虎牙、B站是数字，抖音、Twitch 是字母、数字、下划线
const ROOM = { douyin: /^[A-Za-z0-9_]{1,24}$/, twitch: /^[A-Za-z0-9_]{1,25}$/ };
const DIGITS = /^\d{1,24}$/;
// Twitch 自己的页面，不是哪个频道（twitch.tv/directory……）
const TWITCH_PAGES = new Set(["directory", "videos", "settings", "subscriptions", "inventory", "wallet", "drops", "search", "p",
  "downloads", "jobs", "turbo", "prime", "store", "friends", "messages", "login", "signup", "user", "broadcast", "following",
  "moderator", "popout", "embed", "team", "collections", "clip", "clips", "privacy", "legal", "creatorcamp", "bits"]);

class Bad extends Error {}

function answer(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

// ---------- 认地址 ----------

// 玩家贴的地址 → 整理过的网址（http/https、不带账号密码、不带端口、不超过 URL_MAX 个字），不像网址返回 null
export function cleanLink(raw) {
  if (typeof raw !== "string") return null;
  const text = raw.trim();
  if (!text || text.length > URL_MAX || /[\p{Cc}\s\\]/u.test(text)) return null;
  let url;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.port) return null;
  return url.href.length <= URL_MAX ? url.href : null;
}

function hostIs(host, domain) {
  return host === domain || host.endsWith(`.${domain}`);
}

// 网址是哪个平台的：斗鱼、虎牙、B站、抖音、Twitch 之一，别的网站返回 null
export function linkPlatform(href) {
  let host;
  try {
    host = new URL(href).hostname.toLowerCase();
  } catch {
    return null;
  }
  for (const [platform, rule] of Object.entries(HOSTS)) {
    if ((rule.exact ?? []).includes(host) || (rule.domain ?? []).some((d) => hostIs(host, d))) return platform;
  }
  return null;
}

function segments(url) {
  return url.pathname.split("/").filter(Boolean).map((s) => {
    try {
      return decodeURIComponent(s);
    } catch {
      return s;
    }
  });
}

function positive(text) {
  if (!DIGITS.test(text ?? "")) return null;
  const n = String(BigInt(text));
  return n === "0" ? null : n;
}

// 从网址里认房间号（照 PureLive 各平台的 roomIdFromUrl，只要不用联网就能认出来的）：{platform, room}；
// 短链（b23.tv、v.douyin.com）、斗鱼虎牙的字母房间（douyu.com/lpl）这类认不出房间号，room 是 null（赛管点开地址自己看）。
// 不是这几个平台的返回 null
export function roomFromLink(href) {
  const platform = linkPlatform(href);
  if (!platform) return null;
  const url = new URL(href);
  const host = url.hostname.toLowerCase();
  const parts = segments(url);
  let room = null;
  if (platform === "douyu") {
    // www.douyu.com/9999、m.douyu.com/9999、分享页 /room/share/9999、专题页 ?rid=9999
    if (parts.length === 3 && parts[0] === "room" && parts[1] === "share") room = positive(parts[2]);
    else if (parts.length) room = positive(parts[0]);
    room ??= positive(url.searchParams.get("rid"));
  } else if (platform === "huya") {
    if (parts.length) room = positive(parts[0]);
  } else if (platform === "bilibili") {
    if (host === "live.bilibili.com" && parts.length) {
      room = positive(parts.length >= 2 && ["h5", "blanc"].includes(parts[0]) ? parts[1] : parts[0]);
    } else if (host !== "b23.tv" && parts.length === 1) {
      room = positive(parts[0]);  // 旧写法 www.bilibili.com/房间号
    }
  } else if (platform === "douyin") {
    if (host === "live.douyin.com" && parts.length && parts[0].toLowerCase() !== "webcast" && ROOM.douyin.test(parts[0])) {
      room = parts[0].toLowerCase();
    } else if (host === "www.douyin.com" && parts.length === 1 && /^\d{1,20}$/.test(parts[0])) {
      room = parts[0];
    }
  } else if (platform === "twitch") {
    let login = null;
    if (host === "player.twitch.tv") login = (url.searchParams.get("channel") ?? "").trim();
    else if (parts.length) login = parts[0].toLowerCase() === "popout" && parts.length >= 2 ? parts[1] : parts[0];
    if (login && ROOM.twitch.test(login) && !TWITCH_PAGES.has(login.toLowerCase())) room = login.toLowerCase();
  }
  return { platform, room };
}

// ---------- 收推荐 ----------

async function limited(binding, request, env) {
  if (!binding) return false;
  const { success } = await binding.limit({ key: rateKey(request, env) });
  return !success;
}

async function readJson(request) {
  if (!(request.headers.get("Content-Type") || "").startsWith("application/json")) throw new Bad();
  if (Number(request.headers.get("Content-Length") || 0) > MAX_BODY) throw new Bad();
  const raw = await request.text();
  if (raw.length > MAX_BODY) throw new Bad();
  const body = JSON.parse(raw);
  if (typeof body !== "object" || body === null || Array.isArray(body)) throw new Bad();
  return body;
}

async function create(body, request, env) {
  if (typeof body.id !== "string" || !FID.test(body.id)) throw new Bad();
  if (!KINDS.includes(body.kind) || !Object.hasOwn(HOSTS, body.platform)) throw new Bad();
  const url = cleanLink(body.url);
  const found = url ? roomFromLink(url) : null;
  if (!found) return answer({ ok: false, error: "bad_url" }, 400);
  if (found.platform !== body.platform) return answer({ ok: false, error: "platform_mismatch", platform: found.platform }, 400);
  const reason = cleanText(body.reason ?? "", REASON_MAX, false);
  if (reason === null) return answer({ ok: false, error: "reason_long" }, 400);
  if (!reason) return answer({ ok: false, error: "reason_empty" }, 400);
  const why = blocked(reason);
  if (why === "words" || why === "link") return answer({ ok: false, error: "blocked", reason: why }, 422);
  if (await limited(env.RECOMMEND_LIMITER, request, env)) return answer({ ok: false, error: "too_many" }, 429);

  const author = await digest(body.id);
  const now = new Date();
  const since = new Date(now.getTime() - 24 * 3600 * 1000).toISOString();
  const [same, mine, all] = await env.DB.batch([
    // 同一台电脑一天内推荐过同一个地址（Evo 重试、手快点了两次）：不再记一条，回原来那条
    env.DB.prepare("SELECT id FROM streamer_recommend WHERE author = ? AND created_at > ? AND url = ? LIMIT 1").bind(author, since, url),
    env.DB.prepare("SELECT COUNT(*) AS n FROM streamer_recommend WHERE author = ? AND created_at > ?").bind(author, since),
    env.DB.prepare("SELECT COUNT(*) AS n FROM streamer_recommend WHERE created_at > ?").bind(since),
  ]);
  if (same.results.length) return answer({ ok: true, n: same.results[0].id, again: true });
  if (mine.results[0].n >= DAILY_PER_DEVICE) return answer({ ok: false, error: "daily" }, 429);
  if (all.results[0].n >= DAILY_TOTAL) return answer({ ok: false, error: "busy" }, 429);
  const raw = typeof body.version === "string" ? body.version : "";
  const row = await env.DB.prepare(
    `INSERT INTO streamer_recommend (url, platform, room, kind, reason, version, author, created_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id`,
  ).bind(url, found.platform, found.room, body.kind, reason, VERSION.test(raw) ? raw : null, author, now.toISOString()).first();
  return answer({ ok: true, n: row.id });
}

export function isRecommendPath(pathname) {
  return pathname === RECOMMEND_PATH;
}

export async function handleRecommend(request, env) {
  if (request.method !== "POST") return answer({ ok: false, error: "method_not_allowed" }, 405);
  try {
    return await create(await readJson(request), request, env);
  } catch (e) {
    if (e instanceof Bad || e instanceof SyntaxError) return answer({ ok: false, error: "bad_request" }, 400);
    throw e;
  }
}
