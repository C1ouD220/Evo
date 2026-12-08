// 组队大厅（2026-12-05 用户定的，规则见 docs/组队大厅.md）：玩家在 Evo 里发起一辆"车"，别人上车，人齐了（预约的车还要到点）就发车，
// 然后各自去 Oopz 语音碰头。Cloudflare Worker evo-squad，地址 https://squad.evotracker.cn
// （worker.js 只是外壳，逻辑都在这里，测试直接 import 这个文件）。
//
// 用户定的（细节见 docs/组队大厅.md）：
// - 登录的、匿名的都能建车、上车。模式：排位、匹配、双人赛（2 人）、外卡、娱乐；服务器：港服、新加坡服、日服、欧服、美东服、美西服
// - 现在就打（人齐就发车；车主取消、车主 5 分钟没联系服务器、挂满 1 小时自动取消）或预约（15 分钟整、7 天以内；人齐并且到点才发车，
//   到点人不齐自动取消，开打前 15 分钟提醒）
// - 只有排位车有段位范围、缺的号位，每个人选自己的号位和身份。都只作参考，不拦人
// - 自由加入 / 申请制。申请不能留言，30 分钟没处理就作废；被拒绝、作废、被踢过的不能再上这辆车。车主能踢人，发车前能自己下车
// - 不能打字：全是固定选项，唯一要填的是 Oopz ID（纯数字），只给同车的人看
// - 同一时间只能在一辆车上：两辆车开打时间相差不到 CONFLICT_MS 算撞车（现在就打的车按"现在"算）
// - 鸽子：车上有人时车主解散 / 下车且离开打不到 2 小时（现在就打的一直算）；预约的车开打前 15 分钟以内自己下车；
//   发车后队友评分时都点了"没来"（三人车两个队友都点，双人赛一个就够；评分截止时结算）。鸽子率 = 鸽子 ÷ 参加过的车（发了车的 + 得鸽子的那几次），
//   参加满 SHOW_MIN 辆才给。匿名的不记
// - 评分：发车后 RATE_MS 内给每个（登录的）队友打 1 白 … 5 红，或 0 没来；能改。被评满 SHOW_MIN 次才给平均。匿名的不评、不被评
// - 邮件只发给登录的、勾了"也发到我的邮箱"的人：有人申请（给车主）、开打前 15 分钟、发车。由账户服务器发（这里不存邮箱），一人一天 MAIL_PER_DAY 封
//
// 认人：登录的带 Evo 账户的登录钥匙（Authorization: Bearer），经 service binding（ACCOUNT）问账户服务器 GET /v1/me（同启动项分享）；
// 没登录的带 X-Evo-Squad-Key（Evo 随机生成的 43 位钥匙），这里只存它的 SHA-256。两个都带时按登录的算。
// 玩家键：登录的 "a:" + 账户编号，匿名的 "d:" + SHA-256(钥匙) 的前 32 位。页面上用车里的编号（slot）指人，不露出玩家键。
// 数据在 D1 evo-squad（绑定 DB，表见 schema.sql）。不存邮箱、IP、钥匙原文，不写日志（wrangler.toml 关了 observability）。
// 没有网站，不回 CORS 头、不发 Cookie。
//
// 接口（都回 JSON，出错 {ok: false, error: 代号}）：
// - GET  /v1/cars?kind=ranked|other|all&from=毫秒&to=毫秒：等人的车（不用认人；小程序也用这个），缓存 CACHE_SECONDS 秒。
//   from / to 只留开打时间在这段里的预约车（日历用，现在就打的车不在里面）。{ok, now, cars: [车]}，车见 carView（没有 Oopz ID）
// - GET  /v1/me?since=消息编号：我的车（带同车人的 Oopz ID、车主看得到申请）、我的申请、能评分的车、since 以后给我的消息。
//   不带 since 只回 last_event（刚装的 Evo 不收以前的消息）。也算"联系了服务器"（车主掉线看这个）。
//   departed：RECENT_MS 内刚发车的车（带 Oopz ID，匿名的也有）。
//   {ok, now, me, cars, departed, rate, applications, events, last_event, active}
// - POST /v1/cars {mode, servers: [hk|sg|…]（可以多选，至少一个；2026-12-05 用户定的）, join: open|apply, start: 毫秒或 null, rank: [低, 高], need: [号位], seat}：建一辆车，自己是车主
//   seat = {oopz, positions: [1–3], identities: [lead|gun|rookie|fun], card, mail}（排位车才看号位、身份；card、mail 只收登录的）
// - POST /v1/cars/编号/join {seat}：自由加入的直接上车（人齐、现在就打就马上发车）；申请制的提交申请
// - POST /v1/cars/编号/leave：下车（车主下车 = 解散）。回 {ok, pigeon: 得没得鸽子}
// - POST /v1/cars/编号/kick {slot}：车主踢人
// - POST /v1/cars/编号/applications/申请编号 {accept: true|false}：车主同意 / 拒绝
// - POST /v1/applications/申请编号/withdraw：撤回自己的申请
// - POST /v1/cars/编号/rate {slot, value: 0–5}：给队友评分（0 是"没来"）；POST /v1/cars/编号/rate/skip：这辆车不评了
//
// 定时任务（每分钟，tick）：到点发车 / 取消、15 分钟提醒、申请作废、现在就打的车车主掉线 / 挂满 1 小时、评分截止结算"没来"、删旧数据。
// 注销 Evo 账户：账户服务器经 service binding 调 worker.js 的 AccountHooks.deleteAccount（deleteAccount）。
//
// 测试：node server/squad/test.mjs（不用 wrangler、不联网）

import { clientIp, rateKey } from "../relay/client_ip.js";
import { readCappedText } from "../relay/body.js";  // 请求体带上限地流式读（2026-12-06）
import { blocked, cleanText } from "../stats/feedback.js";
import { LEGENDS } from "./legends.js";

const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export const MODES = {
  ranked: { label: "排位", size: 3 },
  pubs: { label: "匹配", size: 3 },
  duos: { label: "双人赛", size: 2 },
  wildcard: { label: "外卡", size: 3 },
  fun: { label: "娱乐", size: 3 },
};
export const SERVERS = { hk: "港服", sg: "新加坡服", jp: "日服", eu: "欧服", use: "美东服", usw: "美西服" };
const SERVER_KEYS = Object.keys(SERVERS);  // 一辆车可以选几个服务器（2026-12-05 用户定的），按这个顺序排
export const TIERS = ["菜鸟", "青铜", "白银", "黄金", "白金", "钻石", "大师", "猎杀者"];  // 同 Evo 的 config/ranks.json
export const DIVIDED = 6;               // 大师（TIERS 里的编号）起不分段
export const DIVISIONS = ["IV", "III", "II", "I"];
export const POSITIONS = [1, 2, 3];
export const IDENTITIES = { lead: "指挥", gun: "枪男", rookie: "新手", fun: "娱乐" };
export const COLORS = ["没来", "白", "蓝", "紫", "金", "红"];  // 评分的值 0–5

export const SLOT_MS = 15 * MINUTE;      // 预约精确到 15 分钟
export const MAX_AHEAD_MS = 7 * DAY;     // 最多约到 7 天以后
export const NOW_CAR_MS = HOUR;          // 现在就打的车最多挂 1 小时（用户定的）
export const OFFLINE_MS = 5 * MINUTE;    // 车主这么久没联系服务器（Evo 关了）：取消现在就打的车
export const APPLY_MS = 30 * MINUTE;     // 申请 30 分钟没处理就作废（用户定的）
export const REMIND_MS = 15 * MINUTE;    // 开打前 15 分钟提醒（用户定的）
export const LEAVE_PIGEON_MS = 15 * MINUTE;    // 预约的车，开打前 15 分钟以内自己下车算鸽子（用户定的）
export const DISSOLVE_PIGEON_MS = 2 * HOUR;    // 车上有人时车主解散，离开打不到 2 小时算鸽子（用户定的）
export const CONFLICT_MS = HOUR;         // 两辆车开打时间相差不到 1 小时算撞车
export const RATE_MS = 3 * DAY;          // 发车后 3 天内能评分
export const SHOW_MIN = 3;               // 被评满 3 次才给平均颜色，参加满 3 辆车才给鸽子率（用户定的）
export const MAX_IN = 5;                 // 一个人最多同时在几辆车上（包括自己建的）
export const MAX_OWNED = 3;              // 自己建的、还在等人的车最多几辆
export const MAX_PENDING = 5;            // 最多几个申请在等
// 同一辆车同时挂着的申请最多几条（2026-12-06）：以前只限"每个人挂几个"，不限"一辆车挂几个"——
// 一个人换 43 位随机钥匙就是新玩家，1000 个钥匙各申请一次，车主的 /v1/me 就被灌成 187 KB / 1000 条，
// 而且真实的"发车了"通知会被挤到 1000 条消息之后（客户端一次只取 100 条）
export const MAX_PENDING_PER_CAR = 50;
export const KEEP_MS = 30 * DAY;         // 结束的车、消息留 30 天
export const MAIL_PER_DAY = 20;          // 一个人一天最多收几封组队邮件
export const CACHE_SECONDS = 10;
export const LIST_SIZE = 300;
export const EVENTS_PAGE = 100;
export const RECENT_MS = 6 * HOUR;       // 刚发车的车在"我的"里留多久（带 Oopz ID：发车以后去 Oopz 找人要用；匿名的也有）

const OOPZ = /^\d{5,12}$/;
const SQUAD_KEY = /^[A-Za-z0-9_-]{43}$/;
const ACCOUNT_ID = /^[0-9a-f]{32}$/;
const ACCOUNT_URL = "https://account.internal";  // service binding 不看域名，随便写一个
const MAX_JSON = 4096;
const IDENTITY_KEYS = Object.keys(IDENTITIES);

export function reply(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...headers },
  });
}
const fail = (error, status = 400, extra = {}) => reply({ ok: false, error, ...extra }, status);

async function readJson(request) {
  // 带上限地流式读（server/relay/body.js）：以前是 `await request.text()` 再比长度，
  // 一个 100 MB 的 body 会先被整个读进内存才被拒（2026-12-06）
  const text = await readCappedText(request, MAX_JSON);
  if (text === null) return null;
  if (!text) return {};
  try {
    const body = JSON.parse(text);
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

export async function sha256(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// 昵称能不能公开（同启动项分享的 nameBlock）：空 = 能；email_prefix：和邮箱 @ 前面那段一样（QQ 邮箱就是 QQ 号）；别的是词表的理由
export function nameBlock(nickname, email) {
  if (!nickname) return "empty";
  const prefix = typeof email === "string" ? email.split("@")[0].toLowerCase() : "";
  if (prefix && nickname.trim().toLowerCase() === prefix) return "email_prefix";
  return blocked(nickname) || "";
}

const signedKey = (player) => typeof player === "string" && player.startsWith("a:");

// ---------- 认人 ----------

async function whoIs(env, request) {
  const bearer = /^Bearer (\S{10,100})$/.exec(request.headers.get("Authorization") || "");
  if (bearer) {
    if (!env.ACCOUNT) return { error: "account_unavailable", status: 503 };
    const res = await env.ACCOUNT.fetch(new Request(`${ACCOUNT_URL}/v1/me`, {
      headers: { Authorization: `Bearer ${bearer[1]}`, "CF-Connecting-IP": clientIp(request, env, "") },  // 经香港来的：玩家的真实 IP（账户服务器按它限速）
    }));
    if (res.status === 401) return { error: "signed_out", status: 401 };
    if (!res.ok) return { error: "account_unavailable", status: 503 };
    const a = (await res.json().catch(() => null))?.account;
    if (!a || typeof a.id !== "string" || !ACCOUNT_ID.test(a.id)) return { error: "account_unavailable", status: 503 };
    const nickname = cleanText(a.nickname, 32) || "";
    return { player: `a:${a.id}`, signed: true, nickname, name_block: nameBlock(nickname, a.email) };
  }
  const key = request.headers.get("X-Evo-Squad-Key") || "";
  if (SQUAD_KEY.test(key)) return { player: `d:${(await sha256(`evo-squad:${key}`)).slice(0, 32)}`, signed: false, nickname: "", name_block: "" };
  return { error: "no_identity", status: 401 };
}

// 记下"联系了服务器"、昵称跟着账户服务器改；回这个玩家的那一行
async function touch(env, who, now) {
  await env.DB.prepare(
    "INSERT INTO players (player, nickname, name_block, seen_at, created_at) VALUES (?, ?, ?, ?, ?) "
    + "ON CONFLICT (player) DO UPDATE SET nickname = excluded.nickname, name_block = excluded.name_block, seen_at = excluded.seen_at",
  ).bind(who.player, who.nickname, who.name_block, now, now).run();
  return env.DB.prepare("SELECT * FROM players WHERE player = ?").bind(who.player).first();
}

async function limited(binding, key) {
  if (!binding) return false;
  const { success } = await binding.limit({ key });
  return !success;
}

// ---------- 整理玩家传上来的 ----------

// 从 allowed 里挑的几个（不重复）；按 allowed 的顺序排。格式不对回 null；没给回 []
export function pickSet(value, allowed) {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > allowed.length) return null;
  const seen = new Set();
  for (const v of value) {
    if (!allowed.includes(v) || seen.has(v)) return null;
    seen.add(v);
  }
  return allowed.filter((a) => seen.has(a));
}

// 卡片上的数据（Evo 算好的本赛季排位）：{rank: {tier, division} | null, kd, dmg, legends: [编号], games}。
// 不展示（null / 没给）回 null；格式不对回 undefined。只收认得的值，不收任何玩家能随便写的字
export function cleanCard(card) {
  if (card === undefined || card === null) return null;
  if (typeof card !== "object" || Array.isArray(card)) return undefined;
  const out = { rank: null, kd: null, dmg: null, legends: [], games: 0 };
  if (card.rank !== undefined && card.rank !== null) {
    const { tier, division } = card.rank;
    if (!Number.isInteger(tier) || tier < 0 || tier >= TIERS.length) return undefined;
    if (tier < DIVIDED && !DIVISIONS.includes(division)) return undefined;
    out.rank = { tier, division: tier < DIVIDED ? division : null };
  }
  if (card.kd !== undefined && card.kd !== null) {
    if (typeof card.kd !== "number" || !Number.isFinite(card.kd) || card.kd < 0 || card.kd > 99) return undefined;
    out.kd = Math.round(card.kd * 100) / 100;
  }
  if (card.dmg !== undefined && card.dmg !== null) {
    if (!Number.isInteger(card.dmg) || card.dmg < 0 || card.dmg > 9999) return undefined;
    out.dmg = card.dmg;
  }
  if (card.legends !== undefined && card.legends !== null) {
    if (!Array.isArray(card.legends) || card.legends.length > 3) return undefined;
    const seen = new Set();
    for (const l of card.legends) {
      if (!LEGENDS.includes(l) || seen.has(l)) return undefined;
      seen.add(l);
    }
    out.legends = [...card.legends];
  }
  if (!Number.isInteger(card.games) || card.games < 0 || card.games > 99999) return undefined;
  out.games = card.games;
  return out;
}

// 上车 / 申请时填的：{oopz, positions, identities, card, mail}。回整理好的，或 {error}
export function cleanSeat(seat, mode, signed) {
  if (!seat || typeof seat !== "object" || Array.isArray(seat)) return { error: "bad_request" };
  const oopz = typeof seat.oopz === "string" ? seat.oopz.trim() : (Number.isSafeInteger(seat.oopz) ? String(seat.oopz) : "");
  if (!OOPZ.test(oopz)) return { error: "bad_oopz" };
  const ranked = mode === "ranked";
  const positions = ranked ? pickSet(seat.positions, POSITIONS) : [];
  const identities = ranked ? pickSet(seat.identities, IDENTITY_KEYS) : [];
  if (positions === null || identities === null) return { error: "bad_request" };
  const card = signed ? cleanCard(seat.card) : null;  // 匿名的没有数据可以展示
  if (card === undefined) return { error: "bad_card" };
  return {
    oopz,
    positions: positions.join(","),
    identities: identities.join(","),
    card: card ? JSON.stringify(card) : null,
    mail: signed && seat.mail === true ? 1 : 0,
  };
}

const splitNums = (text) => (text ? text.split(",").map(Number) : []);
const splitText = (text) => (text ? text.split(",") : []);
const parseJson = (text) => {
  try {
    return text ? JSON.parse(text) : null;
  } catch {
    return null;
  }
};
const round2 = (x) => Math.round(x * 100) / 100;

// ---------- 给页面看的样子 ----------

export function ratingOf(p) {
  if (!p || !signedKey(p.player) || p.rating_n < SHOW_MIN) return null;
  const avg = p.rating_sum / p.rating_n;
  return { avg: round2(avg), color: Math.min(5, Math.max(1, Math.round(avg))), n: p.rating_n };
}

export function pigeonOf(p) {
  if (!p || !signedKey(p.player) || p.cars_n < SHOW_MIN) return null;
  return { rate: round2(Math.min(1, p.pigeons / p.cars_n)), pigeons: p.pigeons, cars: p.cars_n };
}

// 车上的一个人（m 是 members 和 players 连起来的一行）。withOopz：看的人也在这辆车上
function memberView(m, car, viewer, withOopz) {
  const signed = signedKey(m.player);
  const out = {
    slot: m.slot,
    owner: m.player === car.owner,
    anon: !signed,
    name: signed && !m.name_block ? m.nickname : null,  // null：匿名玩家（anon），或者昵称不能公开（页面写"Evo 玩家"）
    card: parseJson(m.card),
    positions: splitNums(m.positions),
    identities: splitText(m.identities),
    rating: ratingOf(m),
    pigeon: pigeonOf(m),
  };
  if (viewer) out.you = m.player === viewer;
  if (withOopz) out.oopz = m.oopz;
  return out;
}

function summary(car) {
  return { id: car.id, mode: car.mode, servers: splitText(car.servers), size: car.size, start: car.start_at };
}

function carView(car, members, viewer = null, withOopz = false) {
  const list = members.filter((m) => m.car_id === car.id).sort((a, b) => a.slot - b.slot);
  return {
    ...summary(car),
    join: car.join_mode,
    created: car.created_at,
    rank: car.rank_lo === null || car.rank_lo === undefined ? null : [car.rank_lo, car.rank_hi],
    need: splitNums(car.need),
    state: car.state,
    end_reason: car.end_reason || null,
    ended: car.ended_at || null,
    count: list.length,
    members: list.map((m) => memberView(m, car, viewer, withOopz)),
  };
}

function applicationView(a, viewerIsOwner) {
  const signed = signedKey(a.player);
  const out = {
    id: a.id,
    car: a.car_id,
    at: a.at,
    state: a.state,
    expires: a.at + APPLY_MS,
  };
  if (viewerIsOwner) {
    Object.assign(out, {
      anon: !signed,
      name: signed && !a.name_block ? a.nickname : null,
      card: parseJson(a.card),
      positions: splitNums(a.positions),
      identities: splitText(a.identities),
      rating: ratingOf(a),
      pigeon: pigeonOf(a),
    });
  }
  return out;
}

const MEMBER_SELECT = "SELECT m.*, p.nickname, p.name_block, p.rating_sum, p.rating_n, p.pigeons, p.cars_n "
  + "FROM members m LEFT JOIN players p ON p.player = m.player";

async function membersOf(env, carIds) {
  if (!carIds.length) return [];
  const out = [];
  for (let i = 0; i < carIds.length; i += 90) {
    const part = carIds.slice(i, i + 90);
    const { results } = await env.DB.prepare(`${MEMBER_SELECT} WHERE m.car_id IN (${part.map(() => "?").join(",")})`).bind(...part).all();
    out.push(...results);
  }
  return out;
}

// ---------- 公开的列表 ----------

export async function listCars(env, { kind = "all", from = null, to = null } = {}, now = Date.now()) {
  const where = ["state = 'open'"];
  const args = [];
  if (kind === "ranked") where.push("mode = 'ranked'");
  else if (kind === "other") where.push("mode != 'ranked'");
  if (from !== null || to !== null) {
    where.push("start_at IS NOT NULL");
    if (from !== null) { where.push("start_at >= ?"); args.push(from); }
    if (to !== null) { where.push("start_at < ?"); args.push(to); }
  }
  const { results: cars } = await env.DB.prepare(
    `SELECT * FROM cars WHERE ${where.join(" AND ")} ORDER BY (start_at IS NOT NULL), COALESCE(start_at, created_at), id LIMIT ?`,
  ).bind(...args, LIST_SIZE).all();
  const members = await membersOf(env, cars.map((c) => c.id));
  return { ok: true, now, cars: cars.map((c) => carView(c, members)) };
}

async function cached(request, path, make) {
  const cache = globalThis.caches?.default;
  const key = new Request(`${new URL(request.url).origin}${path}`);
  if (cache) {
    const hit = await cache.match(key);
    if (hit) return hit;
  }
  const res = new Response(JSON.stringify(await make()), {
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": `public, max-age=${CACHE_SECONDS}` },
  });
  if (cache) await cache.put(key, res.clone());
  return res;
}

function timeParam(value) {
  if (value === null || value === "") return null;
  const n = Number(value);
  return Number.isSafeInteger(n) && n >= 0 ? n : undefined;
}

// ---------- 消息和邮件 ----------

async function notify(env, players, kind, car, data = {}, now = Date.now()) {
  const list = [...new Set(players)].filter(Boolean);
  if (!list.length) return;
  const body = JSON.stringify({ car: car ? summary(car) : null, ...data });
  await env.DB.batch(list.map((p) => env.DB.prepare("INSERT INTO events (player, at, kind, car_id, data) VALUES (?, ?, ?, ?, ?)")
    .bind(p, now, kind, car ? car.id : null, body)));
}

// 发一封组队邮件（只给登录的、勾了"也发到我的邮箱"的）：经 service binding 交给账户服务器（它知道邮箱）。发不出去不影响别的
async function mail(env, player, kind, car, extra = {}, now = Date.now()) {
  if (!signedKey(player) || !env.MAIL) return false;
  const sent = await env.DB.prepare("SELECT COUNT(*) AS n FROM mails WHERE player = ? AND at > ?").bind(player, now - DAY).first();
  if (sent.n >= MAIL_PER_DAY) return false;
  await env.DB.prepare("INSERT INTO mails (player, at) VALUES (?, ?)").bind(player, now).run();
  try {
    await env.MAIL.mail(player.slice(2), kind, {
      mode: MODES[car.mode]?.label || car.mode, server: splitText(car.servers).map((k) => SERVERS[k]).filter(Boolean),
      start: car.start_at, ...extra,
    });
    return true;
  } catch (e) {
    console.error(e?.stack || e);
    return false;
  }
}

// ---------- 车的状态变化（都先用带条件的 UPDATE 抢到这次变化，抢到了才发消息：同时来的请求、定时任务不会重复发） ----------

async function depart(env, car, now) {
  const r = await env.DB.prepare("UPDATE cars SET state = 'departed', end_reason = 'departed', ended_at = ? WHERE id = ? AND state = 'open'")
    .bind(now, car.id).run();
  if (r.meta.changes !== 1) return false;
  const done = { ...car, state: "departed", ended_at: now };
  const { results: members } = await env.DB.prepare("SELECT player, mail FROM members WHERE car_id = ?").bind(car.id).all();
  const signed = members.filter((m) => signedKey(m.player)).map((m) => m.player);
  if (signed.length) {
    await env.DB.prepare(`UPDATE players SET cars_n = cars_n + 1 WHERE player IN (${signed.map(() => "?").join(",")})`).bind(...signed).run();
  }
  await closeApplications(env, done, now);
  await notify(env, members.map((m) => m.player), "departed", done, { rate: signed.length >= 2 }, now);
  for (const m of members) if (m.mail) await mail(env, m.player, "departed", done, {}, now);
  return true;
}

// reason：dissolved 车主解散 / owner_cancel 车主一个人时取消 / not_full / owner_offline / expired / account_deleted。
// actor（解散的车主）不收"车取消了"的消息
async function cancel(env, car, reason, now, actor = null) {
  const r = await env.DB.prepare("UPDATE cars SET state = 'cancelled', end_reason = ?, ended_at = ? WHERE id = ? AND state = 'open'")
    .bind(reason, now, car.id).run();
  if (r.meta.changes !== 1) return false;
  const done = { ...car, state: "cancelled", ended_at: now };
  await closeApplications(env, done, now);
  const { results: members } = await env.DB.prepare("SELECT player FROM members WHERE car_id = ?").bind(car.id).all();
  await notify(env, members.map((m) => m.player).filter((p) => p !== actor), "cancelled", done, { reason }, now);
  return true;
}

async function closeApplications(env, car, now) {
  const { results } = await env.DB.prepare("SELECT id, player FROM applications WHERE car_id = ? AND state = 'pending'").bind(car.id).all();
  if (!results.length) return;
  await env.DB.prepare("UPDATE applications SET state = 'closed' WHERE car_id = ? AND state = 'pending'").bind(car.id).run();
  for (const a of results) await notify(env, [a.player], "app_closed", car, { application: a.id, why: car.state }, now);
}

async function addPigeon(env, player, kind, car, now) {
  if (!signedKey(player)) return false;
  await env.DB.prepare(`UPDATE players SET pigeons = pigeons + 1${kind === "no_show" ? "" : ", cars_n = cars_n + 1"} WHERE player = ?`)
    .bind(player).run();
  await notify(env, [player], "pigeon", car, { why: kind }, now);
  return true;
}

// 车上加一个人：一条语句里查"还没满、还在等人"并占一个空的编号，同时来的两个人不会超员、不会撞编号。成功回编号，没坐上回 0
function seatStmt(env, car, player, seat, now, extraWhere = "", extraArgs = []) {
  return env.DB.prepare(
    "INSERT INTO members (car_id, player, slot, joined_at, positions, identities, oopz, card, mail) "
    + "SELECT ?, ?, (SELECT MIN(n) FROM (SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3) "
    + "WHERE n <= ? AND n NOT IN (SELECT slot FROM members WHERE car_id = ?)), ?, ?, ?, ?, ?, ? "
    + "WHERE (SELECT COUNT(*) FROM members WHERE car_id = ?) < ? AND EXISTS (SELECT 1 FROM cars WHERE id = ? AND state = 'open') "
    + `AND NOT EXISTS (SELECT 1 FROM members WHERE car_id = ? AND player = ?)${extraWhere} RETURNING slot`,
  ).bind(car.id, player, car.size, car.id, now, seat.positions, seat.identities, seat.oopz, seat.card, seat.mail,
    car.id, car.size, car.id, car.id, player, ...extraArgs);
}

async function seatInto(env, car, player, seat, now) {
  const row = await seatStmt(env, car, player, seat, now).first();
  return row ? row.slot : 0;
}

const carTime = (car, now) => (car.start_at === null || car.start_at === undefined ? now : car.start_at);

// 这个人现在在哪些车上、哪些申请在等（建车、上车、申请、同意申请前查撞车和上限）
async function busy(env, player) {
  const { results: cars } = await env.DB.prepare(
    "SELECT c.* FROM cars c JOIN members m ON m.car_id = c.id WHERE m.player = ? AND c.state = 'open'",
  ).bind(player).all();
  const { results: pending } = await env.DB.prepare(
    "SELECT c.*, a.id AS application_id FROM applications a JOIN cars c ON c.id = a.car_id "
    + "WHERE a.player = ? AND a.state = 'pending' AND c.state = 'open'",
  ).bind(player).all();
  return { cars, pending };
}

function clash(state, target, now) {
  const t = carTime(target, now);
  return [...state.cars, ...state.pending].find((c) => c.id !== target.id && Math.abs(carTime(c, now) - t) < CONFLICT_MS) || null;
}

async function blockedFrom(env, carId, player) {
  return !!(await env.DB.prepare("SELECT 1 FROM car_blocks WHERE car_id = ? AND player = ?").bind(carId, player).first());
}

// ---------- 接口 ----------

async function createCar(env, request, who, me, now) {
  if (me.banned) return fail("banned", 403);
  if (await limited(env.CREATE_LIMITER, rateKey(request, env))) return fail("too_fast", 429);
  const body = await readJson(request);
  if (!body) return fail("bad_request");
  const mode = Object.hasOwn(MODES, body.mode) ? body.mode : null;
  const servers = pickSet(body.servers, SERVER_KEYS);
  const join = body.join === "open" || body.join === "apply" ? body.join : null;
  if (!mode || !servers || !servers.length || !join) return fail("bad_request");
  let start = null;
  if (body.start !== undefined && body.start !== null) {
    if (!Number.isSafeInteger(body.start) || body.start % SLOT_MS !== 0) return fail("bad_time");
    if (body.start <= now) return fail("too_soon");
    if (body.start > now + MAX_AHEAD_MS) return fail("too_far");
    start = body.start;
  }
  let rankLo = null;
  let rankHi = null;
  let need = [];
  if (mode === "ranked") {
    const rank = body.rank === undefined || body.rank === null ? [0, TIERS.length - 1] : body.rank;
    if (!Array.isArray(rank) || rank.length !== 2 || !rank.every((t) => Number.isInteger(t) && t >= 0 && t < TIERS.length)
      || rank[0] > rank[1]) return fail("bad_request");
    [rankLo, rankHi] = rank;
    need = pickSet(body.need, POSITIONS);
    if (need === null) return fail("bad_request");
  }
  const seat = cleanSeat(body.seat, mode, who.signed);
  if (seat.error) return fail(seat.error);

  const state = await busy(env, who.player);
  if (state.cars.filter((c) => c.owner === who.player).length >= MAX_OWNED) return fail("too_many_owned", 409, { max: MAX_OWNED });
  if (state.cars.length >= MAX_IN) return fail("too_many", 409, { max: MAX_IN });
  const draft = { id: 0, start_at: start };
  const other = clash(state, draft, now);
  if (other) return fail("conflict", 409, { car: summary(other) });

  const car = await env.DB.prepare(
    "INSERT INTO cars (owner, mode, servers, size, join_mode, start_at, rank_lo, rank_hi, need, created_at) "
    + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *",
  ).bind(who.player, mode, servers.join(","), MODES[mode].size, join, start, rankLo, rankHi, need.join(","), now).first();
  await seatInto(env, car, who.player, seat, now);
  const members = await membersOf(env, [car.id]);
  return reply({ ok: true, car: carView(car, members, who.player, true) });
}

async function openCar(env, id) {
  const car = await env.DB.prepare("SELECT * FROM cars WHERE id = ?").bind(id).first();
  if (!car) return { error: fail("not_found", 404) };
  if (car.state !== "open") return { error: fail("closed", 409, { state: car.state }) };
  return { car };
}

async function joinCar(env, request, who, me, id, now) {
  if (me.banned) return fail("banned", 403);
  const body = await readJson(request);
  if (!body) return fail("bad_request");
  const { car, error } = await openCar(env, id);
  if (error) return error;
  if (car.start_at !== null && car.start_at <= now) return fail("closed", 409, { state: "starting" });
  if (await env.DB.prepare("SELECT 1 FROM members WHERE car_id = ? AND player = ?").bind(id, who.player).first()) {
    return fail("already_in", 409);
  }
  if (await blockedFrom(env, id, who.player)) return fail("blocked_car", 403);
  const seat = cleanSeat(body.seat, car.mode, who.signed);
  if (seat.error) return fail(seat.error);
  const state = await busy(env, who.player);
  if (state.cars.length >= MAX_IN) return fail("too_many", 409, { max: MAX_IN });
  const other = clash(state, car, now);
  if (other) return fail("conflict", 409, { car: summary(other) });
  const count = (await env.DB.prepare("SELECT COUNT(*) AS n FROM members WHERE car_id = ?").bind(id).first()).n;
  if (count >= car.size) return fail("full", 409);

  if (car.join_mode === "apply") {
    if (state.pending.some((c) => c.id === id)) return fail("already_applied", 409);
    if (state.pending.length >= MAX_PENDING) return fail("too_many_pending", 409, { max: MAX_PENDING });
    const queued = (await env.DB.prepare("SELECT COUNT(*) AS n FROM applications WHERE car_id = ? AND state = 'pending'")
      .bind(id).first()).n;
    // 车上的申请满了回 full（409），和"座位满了"同一个码（2026-12-06 返工，PR #68 维护者意见）：
    // 原来回 too_many_pending，Evo 前端把两种原因都显示成「最多同时申请 5 辆车，先撤回一个」，
    // 玩家撤回自己的申请也没用（真正的原因是车满了）。回 full 前端就显示现成的「车已经满了」，不用加新文案。
    if (queued >= MAX_PENDING_PER_CAR) return fail("full", 409);
    const app = await env.DB.prepare(
      "INSERT INTO applications (car_id, player, at, positions, identities, oopz, card, mail) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *",
    ).bind(id, who.player, now, seat.positions, seat.identities, seat.oopz, seat.card, seat.mail).first();
    const pending = queued + 1;
    await notify(env, [car.owner], "applied", car, { application: app.id, pending }, now);
    const owner = await env.DB.prepare("SELECT mail FROM members WHERE car_id = ? AND player = ?").bind(id, car.owner).first();
    if (owner?.mail) await mail(env, car.owner, "applied", car, { pending }, now);
    return reply({ ok: true, applied: true, application: applicationView(app, false) });
  }

  const slot = await seatInto(env, car, who.player, seat, now);
  if (!slot) return fail("full", 409);
  await notify(env, [car.owner], "joined", car, { slot }, now);
  let departed = false;
  if (car.start_at === null && count + 1 >= car.size) departed = await depart(env, car, now);
  return reply({ ok: true, applied: false, slot, departed });
}

async function leaveCar(env, who, id, now) {
  const car = await env.DB.prepare("SELECT * FROM cars WHERE id = ?").bind(id).first();
  if (!car) return fail("not_found", 404);
  const member = await env.DB.prepare("SELECT * FROM members WHERE car_id = ? AND player = ?").bind(id, who.player).first();
  if (!member) return fail("not_in", 409);
  if (car.state !== "open") return fail("closed", 409, { state: car.state });
  if (car.owner === who.player) {
    const others = (await env.DB.prepare("SELECT COUNT(*) AS n FROM members WHERE car_id = ? AND player != ?").bind(id, who.player).first()).n;
    if (!others) {
      await cancel(env, car, "owner_cancel", now, who.player);
      return reply({ ok: true, pigeon: false, dissolved: true });
    }
    const late = car.start_at === null || car.start_at - now < DISSOLVE_PIGEON_MS;
    if (!(await cancel(env, car, "dissolved", now, who.player))) return fail("closed", 409);
    const pigeon = late && (await addPigeon(env, who.player, "dissolved", car, now));
    return reply({ ok: true, pigeon, dissolved: true });
  }
  const r = await env.DB.prepare("DELETE FROM members WHERE car_id = ? AND player = ?").bind(id, who.player).run();
  if (r.meta.changes !== 1) return fail("not_in", 409);
  const late = car.start_at !== null && car.start_at - now <= LEAVE_PIGEON_MS;
  const pigeon = late && (await addPigeon(env, who.player, "left_late", car, now));
  const { results: rest } = await env.DB.prepare("SELECT player FROM members WHERE car_id = ?").bind(id).all();
  await notify(env, rest.map((m) => m.player), "left", car, { slot: member.slot }, now);
  return reply({ ok: true, pigeon, dissolved: false });
}

async function kick(env, request, who, id, now) {
  const body = await readJson(request);
  if (!body || !Number.isInteger(body.slot)) return fail("bad_request");
  const { car, error } = await openCar(env, id);
  if (error) return error;
  if (car.owner !== who.player) return fail("not_owner", 403);
  const target = await env.DB.prepare("SELECT * FROM members WHERE car_id = ? AND slot = ?").bind(id, body.slot).first();
  if (!target || target.player === who.player) return fail("bad_target", 400);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM members WHERE car_id = ? AND player = ?").bind(id, target.player),
    env.DB.prepare("INSERT OR REPLACE INTO car_blocks (car_id, player, reason) VALUES (?, ?, 'kicked')").bind(id, target.player),
  ]);
  await notify(env, [target.player], "kicked", car, {}, now);
  return reply({ ok: true });
}

async function decide(env, request, who, id, appId, now) {
  const body = await readJson(request);
  if (!body || typeof body.accept !== "boolean") return fail("bad_request");
  const { car, error } = await openCar(env, id);
  if (error) return error;
  if (car.owner !== who.player) return fail("not_owner", 403);
  const app = await env.DB.prepare("SELECT * FROM applications WHERE id = ? AND car_id = ?").bind(appId, id).first();
  if (!app) return fail("not_found", 404);
  if (app.state !== "pending") return fail("not_pending", 409, { state: app.state });
  if (!body.accept) {
    const r = await env.DB.prepare("UPDATE applications SET state = 'rejected' WHERE id = ? AND state = 'pending'").bind(appId).run();
    if (r.meta.changes !== 1) return fail("not_pending", 409);
    await env.DB.prepare("INSERT OR REPLACE INTO car_blocks (car_id, player, reason) VALUES (?, ?, 'rejected')").bind(id, app.player).run();
    await notify(env, [app.player], "rejected", car, { application: appId }, now);
    return reply({ ok: true });
  }
  if (car.start_at !== null && car.start_at <= now) return fail("closed", 409, { state: "starting" });
  const state = await busy(env, app.player);
  if (state.cars.length >= MAX_IN || clash(state, car, now)) return fail("applicant_busy", 409);
  const seat = { positions: app.positions, identities: app.identities, oopz: app.oopz, card: app.card, mail: app.mail };
  // 同一个事务（DB.batch）里原子完成"校验并认下申请 → 占座 → 落定 accepted"：
  // 用事务内临时状态 'accepting' 串联前后两句（事务外不可见，任一句异常整批回滚），
  // 彻底避免两步之间被发车/取消夹击漏关并回滚出幽灵 pending，也不会把"人已在车上"误改成 accepted、
  // 或把"早就 accepted 但已下车"误重新占座
  const [, seated, , after] = await env.DB.batch([
    env.DB.prepare(
      "UPDATE applications SET state = 'accepting' "
      + "WHERE id = ? AND car_id = ? AND state = 'pending' "
      + "AND EXISTS (SELECT 1 FROM cars WHERE id = ? AND state = 'open') "
      + "AND (SELECT COUNT(*) FROM members WHERE car_id = ?) < ? "
      + "AND NOT EXISTS (SELECT 1 FROM members WHERE car_id = ? AND player = ?)",
    ).bind(appId, id, id, id, car.size, id, app.player),
    seatStmt(env, car, app.player, seat, now,
      " AND EXISTS (SELECT 1 FROM applications WHERE id = ? AND car_id = ? AND state = 'accepting')",
      [appId, id]),
    env.DB.prepare(
      "UPDATE applications SET state = CASE WHEN EXISTS (SELECT 1 FROM members WHERE car_id = ? AND player = ?) "
      + "THEN 'accepted' ELSE 'pending' END WHERE id = ? AND car_id = ? AND state = 'accepting'",
    ).bind(id, app.player, appId, id),
    env.DB.prepare(
      "SELECT (SELECT state FROM cars WHERE id = ?) AS car_state, "
      + "(SELECT state FROM applications WHERE id = ? AND car_id = ?) AS app_state",
    ).bind(id, appId, id),
  ]);
  const slot = seated.results[0]?.slot || 0;
  if (!slot) {
    const info = after.results[0];
    if (!info?.car_state) return fail("not_found", 404);
    if (info.car_state !== "open") return fail("closed", 409, { state: info.car_state });
    if (info.app_state !== "pending") return fail("not_pending", 409, info.app_state ? { state: info.app_state } : {});
    return fail("full", 409);
  }
  await notify(env, [app.player], "accepted", car, { application: appId, slot }, now);
  const count = (await env.DB.prepare("SELECT COUNT(*) AS n FROM members WHERE car_id = ?").bind(id).first()).n;
  let departed = false;
  if (car.start_at === null && count >= car.size) departed = await depart(env, car, now);
  return reply({ ok: true, slot, departed });
}

async function withdraw(env, who, appId) {
  const r = await env.DB.prepare("UPDATE applications SET state = 'withdrawn' WHERE id = ? AND player = ? AND state = 'pending'")
    .bind(appId, who.player).run();
  return r.meta.changes === 1 ? reply({ ok: true }) : fail("not_pending", 409);
}

async function rate(env, request, who, id, now, skip) {
  if (!who.signed) return fail("need_login", 403);
  const car = await env.DB.prepare("SELECT * FROM cars WHERE id = ?").bind(id).first();
  if (!car) return fail("not_found", 404);
  if (car.state !== "departed" || now - car.ended_at > RATE_MS) return fail("rate_closed", 409);
  const me = await env.DB.prepare("SELECT * FROM members WHERE car_id = ? AND player = ?").bind(id, who.player).first();
  if (!me) return fail("not_in", 409);
  if (skip) {
    await env.DB.prepare("UPDATE members SET rate_done = 1 WHERE car_id = ? AND player = ?").bind(id, who.player).run();
    return reply({ ok: true });
  }
  const body = await readJson(request);
  if (!body || !Number.isInteger(body.slot) || !Number.isInteger(body.value) || body.value < 0 || body.value > 5) return fail("bad_request");
  const target = await env.DB.prepare("SELECT * FROM members WHERE car_id = ? AND slot = ?").bind(id, body.slot).first();
  if (!target || target.player === who.player || !signedKey(target.player)) return fail("bad_target");
  const old = await env.DB.prepare("SELECT value FROM ratings WHERE car_id = ? AND rater = ? AND target = ?")
    .bind(id, who.player, target.player).first();
  const before = old && old.value > 0 ? old.value : 0;
  const after = body.value > 0 ? body.value : 0;
  await env.DB.batch([
    env.DB.prepare("INSERT INTO ratings (car_id, rater, target, value, at) VALUES (?, ?, ?, ?, ?) "
      + "ON CONFLICT (car_id, rater, target) DO UPDATE SET value = excluded.value, at = excluded.at")
      .bind(id, who.player, target.player, body.value, now),
    env.DB.prepare("UPDATE players SET rating_sum = rating_sum - ? + ?, rating_n = rating_n - ? + ? WHERE player = ?")
      .bind(before, after, before ? 1 : 0, after ? 1 : 0, target.player),
  ]);
  return reply({ ok: true });
}

// 我的：在等人的车（带 Oopz ID；车主还看得到在等的申请）、刚发车的车（带 Oopz ID）、能评分的车、我的申请、新消息
async function mine(env, who, me, since, now) {
  const { results: cars } = await env.DB.prepare(
    "SELECT c.* FROM cars c JOIN members m ON m.car_id = c.id WHERE m.player = ? AND c.state = 'open' ORDER BY COALESCE(c.start_at, c.created_at)",
  ).bind(who.player).all();
  const { results: done } = await env.DB.prepare(
    "SELECT c.*, m.rate_done FROM cars c JOIN members m ON m.car_id = c.id WHERE m.player = ? AND c.state = 'departed' AND c.ended_at > ? "
    + "ORDER BY c.ended_at DESC",
  ).bind(who.player, now - RATE_MS).all();
  const members = await membersOf(env, [...cars, ...done].map((c) => c.id));
  const owned = cars.filter((c) => c.owner === who.player).map((c) => c.id);
  let waiting = [];
  if (owned.length) {
    const { results } = await env.DB.prepare(
      "SELECT a.*, p.nickname, p.name_block, p.rating_sum, p.rating_n, p.pigeons, p.cars_n FROM applications a "
      + `LEFT JOIN players p ON p.player = a.player WHERE a.state = 'pending' AND a.car_id IN (${owned.map(() => "?").join(",")}) ORDER BY a.at`,
    ).bind(...owned).all();
    waiting = results;
  }
  const carsOut = cars.map((c) => {
    const view = carView(c, members, who.player, true);
    const owner = c.owner === who.player;
    const others = view.count - 1;
    view.you_own = owner;
    // 现在下车 / 解散会不会得鸽子（页面先弹确认框）。匿名的不记鸽子
    view.leave_pigeon = who.signed && (owner
      ? others > 0 && (c.start_at === null || c.start_at - now < DISSOLVE_PIGEON_MS)
      : c.start_at !== null && c.start_at - now <= LEAVE_PIGEON_MS);
    if (owner) view.applications = waiting.filter((a) => a.car_id === c.id).map((a) => applicationView(a, true));
    return view;
  });
  let rateOut = [];
  if (who.signed && done.length) {
    const { results: given } = await env.DB.prepare(
      `SELECT car_id, target, value FROM ratings WHERE rater = ? AND car_id IN (${done.map(() => "?").join(",")})`,
    ).bind(who.player, ...done.map((c) => c.id)).all();
    rateOut = done.map((c) => {
      const view = carView(c, members, who.player, true);
      const mates = members.filter((m) => m.car_id === c.id && m.player !== who.player && signedKey(m.player));
      view.skipped = !!c.rate_done;
      view.until = c.ended_at + RATE_MS;
      view.ratings = Object.fromEntries(mates.map((m) => {
        const g = given.find((r) => r.car_id === c.id && r.target === m.player);
        return [m.slot, g ? g.value : null];
      }));
      view.rated_all = mates.length > 0 && mates.every((m) => given.some((r) => r.car_id === c.id && r.target === m.player));
      return view;
    });
  }
  const { results: apps } = await env.DB.prepare(
    "SELECT * FROM applications WHERE player = ? AND (state = 'pending' OR at > ?) ORDER BY at DESC LIMIT 20",
  ).bind(who.player, now - DAY).all();
  const appCars = apps.length ? (await env.DB.prepare(
    `SELECT * FROM cars WHERE id IN (${apps.map(() => "?").join(",")})`,
  ).bind(...apps.map((a) => a.car_id)).all()).results : [];
  const appMembers = await membersOf(env, appCars.filter((c) => c.state === "open").map((c) => c.id));
  const appsOut = apps.map((a) => {
    const car = appCars.find((c) => c.id === a.car_id);
    return { ...applicationView(a, false), detail: car ? carView(car, appMembers) : null };
  });
  const last = (await env.DB.prepare("SELECT MAX(id) AS id FROM events WHERE player = ?").bind(who.player).first())?.id || 0;
  let events = [];
  if (since !== null) {
    const { results } = await env.DB.prepare("SELECT id, at, kind, data FROM events WHERE player = ? AND id > ? ORDER BY id LIMIT ?")
      .bind(who.player, since, EVENTS_PAGE).all();
    events = results.map((e) => ({ id: e.id, at: e.at, kind: e.kind, ...parseJson(e.data) }));
  }
  return {
    ok: true,
    now,
    me: {
      signed: who.signed,
      name: who.signed && !who.name_block ? who.nickname : null,
      name_block: who.signed ? who.name_block || null : null,
      rating: ratingOf(me),
      pigeon: pigeonOf(me),
      raw: who.signed ? { cars: me.cars_n, pigeons: me.pigeons, rated: me.rating_n } : null,
      banned: !!me.banned,
    },
    cars: carsOut,
    departed: done.filter((c) => now - c.ended_at < RECENT_MS).map((c) => carView(c, members, who.player, true)),
    rate: rateOut,
    applications: appsOut,
    events,
    last_event: last,
    active: cars.length > 0 || apps.some((a) => a.state === "pending"),
  };
}

// ---------- 定时任务（每分钟） ----------

export async function tick(env, now = Date.now()) {
  const out = { departed: 0, cancelled: 0, reminded: 0, expired: 0, settled: 0 };
  // 15 分钟提醒（人不齐也提醒，写上还差几个人）；离开打不到 15 分钟才建的车不发
  const { results: soon } = await env.DB.prepare(
    "SELECT * FROM cars WHERE state = 'open' AND reminded = 0 AND start_at IS NOT NULL AND start_at <= ?",
  ).bind(now + REMIND_MS).all();
  for (const car of soon) {
    const r = await env.DB.prepare("UPDATE cars SET reminded = 1 WHERE id = ? AND reminded = 0").bind(car.id).run();
    if (r.meta.changes !== 1 || car.start_at - car.created_at <= REMIND_MS || car.start_at <= now) continue;
    const { results: members } = await env.DB.prepare("SELECT player, mail FROM members WHERE car_id = ?").bind(car.id).all();
    const missing = Math.max(0, car.size - members.length);
    await notify(env, members.map((m) => m.player), "soon", car, { missing }, now);
    for (const m of members) if (m.mail) await mail(env, m.player, "soon", car, { missing }, now);
    out.reminded += 1;
  }
  // 预约的车到点：人齐就发车，不齐就取消
  const { results: due } = await env.DB.prepare(
    "SELECT c.*, (SELECT COUNT(*) FROM members m WHERE m.car_id = c.id) AS n FROM cars c "
    + "WHERE c.state = 'open' AND c.start_at IS NOT NULL AND c.start_at <= ?",
  ).bind(now).all();
  for (const car of due) {
    if (car.n >= car.size) out.departed += (await depart(env, car, now)) ? 1 : 0;
    else out.cancelled += (await cancel(env, car, "not_full", now)) ? 1 : 0;
  }
  // 现在就打的车：挂满 1 小时、车主掉线
  const { results: live } = await env.DB.prepare(
    "SELECT c.*, p.seen_at FROM cars c LEFT JOIN players p ON p.player = c.owner WHERE c.state = 'open' AND c.start_at IS NULL",
  ).all();
  for (const car of live) {
    if (now - car.created_at >= NOW_CAR_MS) out.cancelled += (await cancel(env, car, "expired", now)) ? 1 : 0;
    else if (!car.seen_at || now - car.seen_at >= OFFLINE_MS) out.cancelled += (await cancel(env, car, "owner_offline", now)) ? 1 : 0;
  }
  // 申请 30 分钟没处理：作废，不能再申请这辆车
  const { results: stale } = await env.DB.prepare(
    "SELECT a.id, a.player, a.car_id FROM applications a WHERE a.state = 'pending' AND a.at <= ?",
  ).bind(now - APPLY_MS).all();
  for (const a of stale) {
    const r = await env.DB.prepare("UPDATE applications SET state = 'expired' WHERE id = ? AND state = 'pending'").bind(a.id).run();
    if (r.meta.changes !== 1) continue;
    await env.DB.prepare("INSERT OR IGNORE INTO car_blocks (car_id, player, reason) VALUES (?, ?, 'expired')").bind(a.car_id, a.player).run();
    const car = await env.DB.prepare("SELECT * FROM cars WHERE id = ?").bind(a.car_id).first();
    await notify(env, [a.player], "expired", car, { application: a.id }, now);
    out.expired += 1;
  }
  // 评分截止：结算"没来"（能评的队友都点了"没来"才算鸽子）
  const { results: closing } = await env.DB.prepare(
    "SELECT * FROM cars WHERE state = 'departed' AND settled = 0 AND ended_at <= ?",
  ).bind(now - RATE_MS).all();
  for (const car of closing) {
    const r = await env.DB.prepare("UPDATE cars SET settled = 1 WHERE id = ? AND settled = 0").bind(car.id).run();
    if (r.meta.changes !== 1) continue;
    const { results: members } = await env.DB.prepare("SELECT player FROM members WHERE car_id = ?").bind(car.id).all();
    const signed = members.map((m) => m.player).filter(signedKey);
    const { results: votes } = await env.DB.prepare("SELECT rater, target, value FROM ratings WHERE car_id = ?").bind(car.id).all();
    for (const target of signed) {
      const raters = signed.filter((p) => p !== target);
      if (!raters.length) continue;
      if (raters.every((p) => votes.some((v) => v.rater === p && v.target === target && v.value === 0))) {
        await addPigeon(env, target, "no_show", car, now);
      }
    }
    out.settled += 1;
  }
  // 删旧数据：结束 30 天的车（连同车上的人、申请、评分；评分、鸽子已经汇总在 players 里）、30 天的消息、一天以前的发信记录
  const old = now - KEEP_MS;
  const { results: gone } = await env.DB.prepare("SELECT id FROM cars WHERE state != 'open' AND ended_at < ? LIMIT 200").bind(old).all();
  for (const { id } of gone) {
    await env.DB.batch([
      env.DB.prepare("DELETE FROM members WHERE car_id = ?").bind(id),
      env.DB.prepare("DELETE FROM applications WHERE car_id = ?").bind(id),
      env.DB.prepare("DELETE FROM ratings WHERE car_id = ?").bind(id),
      env.DB.prepare("DELETE FROM car_blocks WHERE car_id = ?").bind(id),
      env.DB.prepare("DELETE FROM cars WHERE id = ?").bind(id),
    ]);
  }
  await env.DB.batch([
    env.DB.prepare("DELETE FROM events WHERE at < ?").bind(old),
    env.DB.prepare("DELETE FROM mails WHERE at < ?").bind(now - DAY),
  ]);
  return out;
}

// ---------- 注销 Evo 账户 ----------

// 账户服务器注销时调（能重复调）：这个人建的车取消（不给鸽子）、上的车下来、申请撤回、评过和被评的都删，汇总跟着改
export async function deleteAccount(env, accountId, now = Date.now()) {
  if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId)) throw new Error("bad account id");
  const player = `a:${accountId}`;
  const { results: owned } = await env.DB.prepare("SELECT * FROM cars WHERE owner = ? AND state = 'open'").bind(player).all();
  for (const car of owned) await cancel(env, car, "account_deleted", now, player);
  const { results: seats } = await env.DB.prepare(
    "SELECT c.*, m.slot FROM cars c JOIN members m ON m.car_id = c.id WHERE m.player = ? AND c.state = 'open'",
  ).bind(player).all();
  for (const car of seats) {
    await env.DB.prepare("DELETE FROM members WHERE car_id = ? AND player = ?").bind(car.id, player).run();
    const { results: rest } = await env.DB.prepare("SELECT player FROM members WHERE car_id = ?").bind(car.id).all();
    await notify(env, rest.map((m) => m.player), "left", car, { slot: car.slot }, now);
  }
  const { results: given } = await env.DB.prepare("SELECT target, value FROM ratings WHERE rater = ? AND value > 0").bind(player).all();
  const fixes = given.map((g) => env.DB.prepare("UPDATE players SET rating_sum = rating_sum - ?, rating_n = rating_n - 1 WHERE player = ?")
    .bind(g.value, g.target));
  await env.DB.batch([
    ...fixes,
    env.DB.prepare("UPDATE applications SET state = 'withdrawn' WHERE player = ? AND state = 'pending'").bind(player),
    env.DB.prepare("DELETE FROM applications WHERE player = ?").bind(player),
    env.DB.prepare("DELETE FROM ratings WHERE rater = ? OR target = ?").bind(player, player),
    env.DB.prepare("DELETE FROM members WHERE player = ?").bind(player),
    env.DB.prepare("DELETE FROM car_blocks WHERE player = ?").bind(player),
    env.DB.prepare("DELETE FROM events WHERE player = ?").bind(player),
    env.DB.prepare("DELETE FROM mails WHERE player = ?").bind(player),
    env.DB.prepare("DELETE FROM players WHERE player = ?").bind(player),
  ]);
  return { ok: true, cars: owned.length };
}

// ---------- 路由 ----------

export async function handle(request, env, now = Date.now()) {
  const url = new URL(request.url);
  const { pathname } = url;
  const method = request.method;
  try {
    if (pathname === "/" && method === "GET") {
      return new Response("Evo squad server\n", { headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    if (pathname === "/v1/cars" && method === "GET") {
      const kind = ["ranked", "other"].includes(url.searchParams.get("kind")) ? url.searchParams.get("kind") : "all";
      const from = timeParam(url.searchParams.get("from"));
      const to = timeParam(url.searchParams.get("to"));
      if (from === undefined || to === undefined) return fail("bad_request");
      // 缓存的键里时间取整到分钟（页面每次传的"现在"不一样，不然缓存没用）
      const key = `/v1/cars?kind=${kind}&from=${from === null ? "" : Math.floor(from / MINUTE)}&to=${to === null ? "" : Math.floor(to / MINUTE)}`;
      return await cached(request, key, () => listCars(env, { kind, from, to }, now));
    }
    const car = /^\/v1\/cars\/(\d{1,9})\/(join|leave|kick|rate|rate\/skip)$/.exec(pathname);
    const decision = /^\/v1\/cars\/(\d{1,9})\/applications\/(\d{1,9})$/.exec(pathname);
    const back = /^\/v1\/applications\/(\d{1,9})\/withdraw$/.exec(pathname);
    const known = pathname === "/v1/me" || pathname === "/v1/cars" || car || decision || back;
    if (!known) return fail("not_found", 404);

    const who = await whoIs(env, request);
    if (who.error) return fail(who.error, who.status);
    const me = await touch(env, who, now);

    if (pathname === "/v1/me" && method === "GET") {
      const raw = url.searchParams.get("since");
      const since = raw === null ? null : timeParam(raw);
      if (since === undefined) return fail("bad_request");
      return reply(await mine(env, who, me, since, now));
    }
    if (method !== "POST") return fail("method_not_allowed", 405);
    if (await limited(env.WRITE_LIMITER, who.player)) return fail("too_fast", 429);
    // 匿名身份是玩家自己生成的（X-Evo-Squad-Key：随便生成一个 43 位串就是新玩家），只按玩家键限速的话，
    // 换一个串就能接着改——等于没限速。所以匿名的再按真实 IP 限一道（和建车的 CREATE_LIMITER 一个做法；
    // rateKey 经香港备用线路转发时取的是玩家的真实 IP，见 server/relay/client_ip.js）。
    // 登录的按账户编号限速就够了，不按 IP 再限一道：同一个 IP 后面可能坐着好几个人（宿舍、网吧）。
    if (!who.signed && await limited(env.WRITE_LIMITER, `ip:${rateKey(request, env)}`)) return fail("too_fast", 429);
    if (pathname === "/v1/cars") return await createCar(env, request, who, me, now);
    if (car) {
      const id = Number(car[1]);
      if (car[2] === "join") return await joinCar(env, request, who, me, id, now);
      if (car[2] === "leave") return await leaveCar(env, who, id, now);
      if (car[2] === "kick") return await kick(env, request, who, id, now);
      return await rate(env, request, who, id, now, car[2] === "rate/skip");
    }
    if (decision) return await decide(env, request, who, Number(decision[1]), Number(decision[2]), now);
    return await withdraw(env, who, Number(back[1]));
  } catch (e) {
    console.error(e?.stack || e);
    return fail("server_error", 500);
  }
}
