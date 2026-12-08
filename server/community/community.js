// 启动项方案分享（2026-12-02 用户定的）：登录了 Evo 账户的玩家把自己在工具页「启动项」里配好的方案分享出来，
// 别的玩家一键抄作业、点赞、点踩。Cloudflare Worker evo-community，地址 https://community.evotracker.cn
// （worker.js 只是外壳，逻辑都在这里，测试直接 import 这个文件；以后别的社区类功能也放这个服务器）。
//
// 用户定的：
// - 方案只能由清单里的启动项组成（options.js，从 Evo 的 code/launch_options.py 生成），认不得的一律不收；「自己加」的不传
// - 玩家能写的字只有方案名（NAME_MAX 个字以内，过反馈版那套词表），而且先审后发：方案一传上来就能被抄，
//   名字先显示成自动起的（署名的"昵称 的方案"，匿名的"方案 #编号"），后台点了通过才显示玩家写的
//   （国内对公开的用户发言要求后台实名、审核，我们只有邮箱登录；一条违规内容可能连累 evotracker.cn 被封）
// - 每份可以选署名（显示 Evo 账户的昵称）或匿名；昵称是邮箱 @ 前面那段（QQ 号）、过不了词表时不能署名（同素材池的 nameBlock），
//   后台能藏某个人的昵称、能拉黑
// - 看和抄不用登录；分享、赞、踩要登录。每人每份只算一票，能改、能取消，不能投自己的。每人最多分享 MAX_PER_ACCOUNT 份
// - 踩比赞多 HIDE_MARGIN 个就自动藏起来（作者自己还看得到），后台能放出来
// - 注销 Evo 账户时这个人的方案、赞踩一起删（账户服务器经 service binding 调 worker.js 的 AccountHooks.deleteAccount）
//
// 认人：Evo 带账户的登录钥匙（Authorization: Bearer），这里经 service binding（ACCOUNT）问账户服务器 GET /v1/me，不缓存。
// 数据在 D1 evo-community（绑定 DB，表见 schema.sql）。不存邮箱、不存 IP、不写日志（wrangler.toml 关了 observability）。
// 没有网站，不回 CORS 头、不发 Cookie（只有 Evo 调）。
//
// 接口（都回 JSON，出错 {ok: false, error: 代号}）：
// - GET  /v1/presets?sort=hot|new：公开的方案，最多 LIST_SIZE 份，缓存 CACHE_SECONDS 秒
//   {ok, presets: [{id, title, author（匿名是 null）, items: [{id, values, args}], command, up, down, created}]}。
//   最热按 赞 − 踩，一样的赞多的在前、再新的在前；最新按分享的时间
// - GET  /v1/my：{ok, account: {nickname, name_block, banned}, presets: 我分享的（含藏起来的、名字审核到哪了）, votes: {方案编号: 1 / -1},
//   limits: {per_account, name_max}}
// - POST /v1/presets {name, signed, items: [{id, values}]}：分享一份，回 {ok, preset}
// - DELETE /v1/presets/编号：删掉自己分享的
// - POST /v1/presets/编号/vote {value: 1 赞 / -1 踩 / 0 取消}：回 {ok, up, down, value}
//
// 「非官方」：网友启动项（2026-12-04 用户定的；表 tips、tip_votes，见 schema.sql）。正式清单里没有、没核实过的启动项，
// 网友投稿（启动项 + 效果说明），大家点赞点踩：
// - 先审后发：投稿的启动项、效果说明都是玩家写的字，后台点了通过才公开（之前只有投稿的人自己看得到"审核中"）
// - 看不用登录；投稿、赞、踩要登录（同方案）。每人最多 TIPS_PER_ACCOUNT 条；不署名，公开的列表里没有作者
// - 踩比赞多 HIDE_MARGIN 个自动藏（同方案）；后台手动"转正"（开发者核实过、加进了正式清单，随新版 Evo 发）：
//   转正的照样在列表里（review: "promoted"），Evo 收起来、不再投票
// - 启动项只能有英文字母、数字和 + - _ . =（ARGS_CHARS），以 + 或 - 开头；和正式清单里的某一项一样的不收（official），
//   和别人投过的一样的不收（duplicate，没通过的不算）
// - GET  /v1/tips：公开的（通过的、转正的），缓存 CACHE_SECONDS 秒。{ok, tips: [{id, args, effect, up, down, created, review}]}，
//   按 赞 − 踩 排（同最热）
// - POST /v1/tips {args, effect}：投一条，回 {ok, tip}
// - DELETE /v1/tips/编号：删掉自己投的
// - POST /v1/tips/编号/vote {value}：同方案，只能投通过了的（没转正的）
// - GET /v1/my 多回 tips（我投的，含审核到哪了）、tip_votes、limits.tips_per_account / args_max / effect_max
//
// 测试：node server/community/test.mjs（不用 wrangler、不联网）

import { clientIp } from "../relay/client_ip.js";
import { readCappedText } from "../relay/body.js";  // 请求体带上限地流式读（2026-12-06）
import { blocked, cleanText } from "../stats/feedback.js";
import { OPTIONS } from "./options.js";

export const NAME_MAX = 12;
export const MAX_PER_ACCOUNT = 5;
export const LIST_SIZE = 100;
export const CACHE_SECONDS = 60;
export const HIDE_MARGIN = 10;      // 踩比赞多这么多就自动藏起来（用户定的）
export const ADMIN_PAGE = 200;
export const TIPS_PER_ACCOUNT = 20; // 每人最多投几条网友启动项（用户 12-04 定的；删了能再投）
export const ARGS_MAX = 60;         // 网友启动项：启动项最多几个字
export const EFFECT_MAX = 40;       // 效果说明最多几个字
export const EFFECT_MIN = 2;
export const REVIEWS = ["pending", "approved", "rejected", "promoted"];
const ARGS_CHARS = /^[+-][A-Za-z0-9_.=+\- ]*[A-Za-z0-9_]$/;
const TIPS_URL = "/v1/tips";
const MAX_JSON = 4096;
const MAX_VOTES = 5000;             // "我的"里最多回几条自己投过的
const ACCOUNT_URL = "https://account.internal";  // service binding 不看域名，随便写一个
const ACCOUNT_ID = /^[0-9a-f]{32}$/;
const VERSION = /^[0-9A-Za-z.\-]{1,20}$/;
const STATES = ["none", "pending", "approved", "rejected"];

const BY_ID = new Map(OPTIONS.map((o, i) => [o.id, { ...o, order: i }]));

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
  try {
    const body = JSON.parse(text);
    return body && typeof body === "object" && !Array.isArray(body) ? body : null;
  } catch {
    return null;
  }
}

// 玩家的 IP：经香港备用线路来的认它带来的真实 IP（口令对上才认，server/relay/client_ip.js）
const ipOf = (request, env) => clientIp(request, env, "");

// 昵称能不能公开（同素材池）：空 = 能；email_prefix 就是邮箱 @ 前面那段（QQ 邮箱就是 QQ 号）；别的是词表的理由
export function nameBlock(nickname, email) {
  if (!nickname) return "empty";
  const prefix = typeof email === "string" ? email.split("@")[0].toLowerCase() : "";
  if (prefix && nickname.trim().toLowerCase() === prefix) return "email_prefix";
  return blocked(nickname) || "";
}

// ---------- 方案：按白名单整理 ----------

// 玩家传的 items 整理成 [{id, values}]（按页面上的顺序）；有一点不对就回 null：认不得的项、重复、"选一个"的组选了两个、
// 数字不是整数或超出范围、多给或少给了数字
export function parseItems(items) {
  if (!Array.isArray(items) || !items.length || items.length > OPTIONS.length) return null;
  const seen = new Set();
  const sets = new Set();
  const out = [];
  for (const item of items) {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    const o = BY_ID.get(item.id);
    if (!o || seen.has(o.id)) return null;
    if (o.set) {
      if (sets.has(o.set)) return null;
      sets.add(o.set);
    }
    seen.add(o.id);
    const given = item.values ?? {};
    if (!given || typeof given !== "object" || Array.isArray(given) || Object.keys(given).length !== o.fields.length) return null;
    const values = {};
    for (const f of o.fields) {
      const v = given[f.key];
      if (!Number.isInteger(v) || v < f.min || v > f.max) return null;
      values[f.key] = v;
    }
    out.push({ id: o.id, values, order: o.order });
  }
  out.sort((a, b) => a.order - b.order);
  return out.map(({ id, values }) => ({ id, values, args: argsOf(id, values) }));
}

export function argsOf(id, values) {
  return BY_ID.get(id).args.replace(/\{(\w+)\}/g, (_, key) => String(values[key]));
}

// 给大家看的样子。署名、昵称能公开、后台没藏昵称才写作者；名字审核通过了才用玩家写的
function author(row) {
  return row.signed && !row.name_block && !row.name_hidden && row.nickname ? row.nickname : null;
}

export function titleOf(row) {
  if (row.name_state === "approved" && row.name) return row.name;
  const who = author(row);
  return who ? `${who} 的方案` : `方案 #${row.id}`;
}

function publicView(row) {
  return { id: row.id, title: titleOf(row), author: author(row), items: JSON.parse(row.items), command: row.command,
    up: row.up, down: row.down, created: row.created_at };
}

const buried = (row) => !row.shown && row.down - row.up >= HIDE_MARGIN;

// 作者自己看的：多了自己写的名字、审核到哪了、为什么不在列表里（hidden 后台藏了 / buried 踩太多 / banned 被拉黑）
function myView(row) {
  const state = row.banned ? "banned" : row.hidden ? "hidden" : buried(row) ? "buried" : "";
  return { ...publicView(row), name: row.name, name_state: row.name_state, signed: !!row.signed, state };
}

const SELECT = "SELECT p.*, a.nickname, a.name_block, a.name_hidden, a.banned FROM presets p "
  + "LEFT JOIN authors a ON a.account_id = p.account_id";
const VISIBLE = `p.hidden = 0 AND (p.shown = 1 OR p.down - p.up < ${HIDE_MARGIN}) AND COALESCE(a.banned, 0) = 0`;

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

async function whoIs(env, request) {
  const bearer = /^Bearer (\S{10,100})$/.exec(request.headers.get("Authorization") || "");
  if (!bearer) return { error: "signed_out", status: 401 };
  return accountMe(env, request, bearer[1]);
}

// 作者那一行：没有就建，昵称变了跟着改；回 {banned, name_hidden}
async function touchAuthor(env, who, now = Date.now()) {
  await env.DB.prepare(
    "INSERT INTO authors (account_id, nickname, name_block, first_at, last_at) VALUES (?, ?, ?, ?, ?) "
    + "ON CONFLICT (account_id) DO UPDATE SET nickname = excluded.nickname, name_block = excluded.name_block, last_at = excluded.last_at",
  ).bind(who.id, who.nickname, who.name_block, now, now).run();
  return env.DB.prepare("SELECT banned, name_hidden FROM authors WHERE account_id = ?").bind(who.id).first();
}

async function limited(env, who) {
  if (!env.WRITE_LIMITER) return false;
  const { success } = await env.WRITE_LIMITER.limit({ key: who.id });
  return !success;
}

// ---------- 公开的列表 ----------

export async function listPresets(env, sort = "hot") {
  const order = sort === "new" ? "p.created_at DESC, p.id DESC" : "(p.up - p.down) DESC, p.up DESC, p.created_at DESC, p.id DESC";
  const { results } = await env.DB.prepare(`${SELECT} WHERE ${VISIBLE} ORDER BY ${order} LIMIT ?`).bind(LIST_SIZE).all();
  return { ok: true, presets: results.map(publicView) };
}

// 公开的列表在 Cloudflare 的缓存里存 CACHE_SECONDS 秒；path 是缓存的键（方案按排法分开存，网友启动项只有一份）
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

// ---------- 我的 ----------

async function mine(env, who) {
  const me = await touchAuthor(env, who);
  const { results } = await env.DB.prepare(`${SELECT} WHERE p.account_id = ? ORDER BY p.created_at DESC`).bind(who.id).all();
  const votes = (await env.DB.prepare("SELECT preset_id, value FROM votes WHERE account_id = ? ORDER BY at DESC LIMIT ?")
    .bind(who.id, MAX_VOTES).all()).results;
  const tips = (await env.DB.prepare(`${TIP_SELECT} WHERE t.account_id = ? ORDER BY t.created_at DESC`).bind(who.id).all()).results;
  const tipVotes = (await env.DB.prepare("SELECT tip_id, value FROM tip_votes WHERE account_id = ? ORDER BY at DESC LIMIT ?")
    .bind(who.id, MAX_VOTES).all()).results;
  return {
    ok: true,
    account: { nickname: who.nickname, name_block: who.name_block, banned: !!me?.banned },
    presets: results.map(myView),
    votes: Object.fromEntries(votes.map((v) => [v.preset_id, v.value])),
    tips: tips.map(myTipView),
    tip_votes: Object.fromEntries(tipVotes.map((v) => [v.tip_id, v.value])),
    limits: { per_account: MAX_PER_ACCOUNT, name_max: NAME_MAX, tips_per_account: TIPS_PER_ACCOUNT, args_max: ARGS_MAX,
      effect_max: EFFECT_MAX },
  };
}

async function share(env, request, who) {
  const body = await readJson(request);
  if (!body) return fail("bad_request");
  const items = parseItems(body.items);
  if (!items) return fail("bad_items");
  const name = cleanText(body.name ?? "", NAME_MAX);
  if (name === null) return fail("name_long");
  const why = name ? blocked(name) : null;
  if (why) return fail("blocked", 422, { reason: why });
  const signed = body.signed === true;
  if (signed && who.name_block) return fail("name_not_allowed", 422, { reason: who.name_block });
  const me = await touchAuthor(env, who);
  if (me?.banned) return fail("banned", 403);
  if (await limited(env, who)) return fail("too_fast", 429);
  const command = items.map((i) => i.args).join(" ");
  const have = (await env.DB.prepare("SELECT command FROM presets WHERE account_id = ?").bind(who.id).all()).results;
  if (have.some((r) => r.command === command)) return fail("duplicate", 409);
  if (have.length >= MAX_PER_ACCOUNT) return fail("too_many", 409, { max: MAX_PER_ACCOUNT });
  const version = request.headers.get("X-Evo-Version") || "";
  const now = Date.now();
  const res = await env.DB.prepare(
    "INSERT INTO presets (account_id, signed, name, name_state, items, command, evo_version, created_at, updated_at) "
    + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
  ).bind(who.id, signed ? 1 : 0, name, name ? "pending" : "none", JSON.stringify(items), command,
    VERSION.test(version) ? version : "", now, now).run();
  const row = await env.DB.prepare(`${SELECT} WHERE p.id = ?`).bind(res.meta.last_row_id).first();
  return reply({ ok: true, preset: myView(row) });
}

async function removeMine(env, who, id) {
  const row = await env.DB.prepare("SELECT account_id FROM presets WHERE id = ?").bind(id).first();
  if (!row) return fail("not_found", 404);
  if (row.account_id !== who.id) return fail("not_yours", 403);
  await deletePreset(env, id);
  return reply({ ok: true });
}

function recount(env, ids) {
  const marks = ids.map(() => "?").join(",");
  return env.DB.prepare(
    "UPDATE presets SET up = (SELECT COUNT(*) FROM votes v WHERE v.preset_id = presets.id AND v.value = 1), "
    + `down = (SELECT COUNT(*) FROM votes v WHERE v.preset_id = presets.id AND v.value = -1) WHERE id IN (${marks})`,
  ).bind(...ids);
}

async function vote(env, request, who, id) {
  const body = await readJson(request);
  const value = body?.value;
  if (![1, -1, 0].includes(value)) return fail("bad_request");
  const row = await env.DB.prepare(`${SELECT} WHERE p.id = ?`).bind(id).first();
  if (!row || row.hidden || row.banned) return fail("not_found", 404);
  if (row.account_id === who.id) return fail("own", 403);
  if (await limited(env, who)) return fail("too_fast", 429);
  await env.DB.batch([
    value === 0
      ? env.DB.prepare("DELETE FROM votes WHERE preset_id = ? AND account_id = ?").bind(id, who.id)
      : env.DB.prepare("INSERT INTO votes (preset_id, account_id, value, at) VALUES (?, ?, ?, ?) "
        + "ON CONFLICT (preset_id, account_id) DO UPDATE SET value = excluded.value, at = excluded.at").bind(id, who.id, value, Date.now()),
    recount(env, [id]),
  ]);
  const now = await env.DB.prepare("SELECT up, down FROM presets WHERE id = ?").bind(id).first();
  return reply({ ok: true, up: now.up, down: now.down, value });
}

// ---------- 非官方：网友启动项 ----------

// 启动项整理成一行（多余的空格合并）；格式不对回 null：只能有英文字母、数字和 + - _ . =，以 + 或 - 开头
export function cleanArgs(value) {
  if (typeof value !== "string") return null;
  const s = value.normalize("NFKC").trim().replace(/\s+/g, " ");
  return s && ARGS_CHARS.test(s) ? s : null;
}

// 和正式清单里的某一项一样（要填数字的那几项，数字随便填都算）：大小写不管
const OFFICIAL = OPTIONS.map((o) => new RegExp(`^${o.args.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\\?\{\w+\\?\}/g, "-?\\d+(?:\\.\\d+)?")}$`, "i"));
export const isOfficial = (args) => OFFICIAL.some((re) => re.test(args));

// 公开的样子：没有作者
function publicTip(row) {
  return { id: row.id, args: row.args, effect: row.effect, up: row.up, down: row.down, created: row.created_at, review: row.review };
}
const tipBuried = (row) => row.review === "approved" && !row.shown && row.down - row.up >= HIDE_MARGIN;

// 投稿的人自己看的：多了为什么不在列表里（同方案的 state：hidden / buried / banned）
function myTipView(row) {
  const state = row.banned ? "banned" : row.hidden ? "hidden" : tipBuried(row) ? "buried" : "";
  return { ...publicTip(row), state };
}

const TIP_SELECT = "SELECT t.*, a.banned FROM tips t LEFT JOIN authors a ON a.account_id = t.account_id";
const TIP_VISIBLE = `t.hidden = 0 AND COALESCE(a.banned, 0) = 0 AND (t.review = 'promoted' `
  + `OR (t.review = 'approved' AND (t.shown = 1 OR t.down - t.up < ${HIDE_MARGIN})))`;

export async function listTips(env) {
  const { results } = await env.DB.prepare(
    `${TIP_SELECT} WHERE ${TIP_VISIBLE} ORDER BY (t.up - t.down) DESC, t.up DESC, t.created_at DESC, t.id DESC LIMIT ?`,
  ).bind(LIST_SIZE).all();
  return { ok: true, tips: results.map(publicTip) };
}

async function submitTip(env, request, who) {
  const body = await readJson(request);
  if (!body) return fail("bad_request");
  if (typeof body.args === "string" && [...body.args.trim()].length > ARGS_MAX) return fail("args_long");
  const args = cleanArgs(body.args);
  if (!args) return fail("args_bad");
  if (args.length > ARGS_MAX) return fail("args_long");
  const effect = cleanText(body.effect ?? "", EFFECT_MAX);
  if (effect === null) return fail("effect_long");
  if ([...effect].length < EFFECT_MIN) return fail("effect_short");
  const why = blocked(args) || blocked(effect);
  if (why) return fail("blocked", 422, { reason: why });
  if (isOfficial(args)) return fail("official", 409);
  const me = await touchAuthor(env, who);
  if (me?.banned) return fail("banned", 403);
  if (await limited(env, who)) return fail("too_fast", 429);
  const same = await env.DB.prepare("SELECT id FROM tips WHERE lower(args) = lower(?) AND review != 'rejected'").bind(args).first();
  if (same) return fail("duplicate", 409);
  const have = await env.DB.prepare("SELECT COUNT(*) AS n FROM tips WHERE account_id = ?").bind(who.id).first();
  if (have.n >= TIPS_PER_ACCOUNT) return fail("too_many", 409, { max: TIPS_PER_ACCOUNT });
  const version = request.headers.get("X-Evo-Version") || "";
  const now = Date.now();
  const res = await env.DB.prepare(
    "INSERT INTO tips (account_id, args, effect, review, evo_version, created_at, updated_at) VALUES (?, ?, ?, 'pending', ?, ?, ?)",
  ).bind(who.id, args, effect, VERSION.test(version) ? version : "", now, now).run();
  const row = await env.DB.prepare(`${TIP_SELECT} WHERE t.id = ?`).bind(res.meta.last_row_id).first();
  return reply({ ok: true, tip: myTipView(row) });
}

async function removeMyTip(env, who, id) {
  const row = await env.DB.prepare("SELECT account_id FROM tips WHERE id = ?").bind(id).first();
  if (!row) return fail("not_found", 404);
  if (row.account_id !== who.id) return fail("not_yours", 403);
  await deleteTip(env, id);
  return reply({ ok: true });
}

function recountTips(env, ids) {
  const marks = ids.map(() => "?").join(",");
  return env.DB.prepare(
    "UPDATE tips SET up = (SELECT COUNT(*) FROM tip_votes v WHERE v.tip_id = tips.id AND v.value = 1), "
    + `down = (SELECT COUNT(*) FROM tip_votes v WHERE v.tip_id = tips.id AND v.value = -1) WHERE id IN (${marks})`,
  ).bind(...ids);
}

async function voteTip(env, request, who, id) {
  const body = await readJson(request);
  const value = body?.value;
  if (![1, -1, 0].includes(value)) return fail("bad_request");
  const row = await env.DB.prepare(`${TIP_SELECT} WHERE t.id = ?`).bind(id).first();
  if (!row || row.hidden || row.banned || row.review === "pending" || row.review === "rejected") return fail("not_found", 404);
  if (row.review === "promoted") return fail("promoted", 409);
  if (row.account_id === who.id) return fail("own", 403);
  if (await limited(env, who)) return fail("too_fast", 429);
  await env.DB.batch([
    value === 0
      ? env.DB.prepare("DELETE FROM tip_votes WHERE tip_id = ? AND account_id = ?").bind(id, who.id)
      : env.DB.prepare("INSERT INTO tip_votes (tip_id, account_id, value, at) VALUES (?, ?, ?, ?) "
        + "ON CONFLICT (tip_id, account_id) DO UPDATE SET value = excluded.value, at = excluded.at").bind(id, who.id, value, Date.now()),
    recountTips(env, [id]),
  ]);
  const now = await env.DB.prepare("SELECT up, down FROM tips WHERE id = ?").bind(id).first();
  return reply({ ok: true, up: now.up, down: now.down, value });
}

export async function deleteTip(env, id) {
  const res = await env.DB.batch([
    env.DB.prepare("DELETE FROM tip_votes WHERE tip_id = ?").bind(id),
    env.DB.prepare("DELETE FROM tips WHERE id = ?").bind(id),
  ]);
  return res[1].meta.changes > 0;
}

// ---------- 删除、注销 ----------

export async function deletePreset(env, id) {
  const res = await env.DB.batch([
    env.DB.prepare("DELETE FROM votes WHERE preset_id = ?").bind(id),
    env.DB.prepare("DELETE FROM presets WHERE id = ?").bind(id),
  ]);
  return res[1].meta.changes > 0;
}

// 注销 Evo 账户：这个人分享的方案、投稿的网友启动项（连同别人给它们的赞踩）、他给别人投的赞踩（那几份重新数）、作者那一行都删掉。
// 能重复调，一份都没有也算成功；出错抛异常（账户服务器那边整个注销回错，玩家可以重试）
export async function deleteAccount(env, accountId) {
  if (typeof accountId !== "string" || !ACCOUNT_ID.test(accountId)) throw new Error("bad account id");
  const voted = (await env.DB.prepare("SELECT preset_id FROM votes WHERE account_id = ?").bind(accountId).all()).results
    .map((r) => r.preset_id);
  const owned = (await env.DB.prepare("SELECT id FROM presets WHERE account_id = ?").bind(accountId).all()).results.map((r) => r.id);
  const tipVoted = (await env.DB.prepare("SELECT tip_id FROM tip_votes WHERE account_id = ?").bind(accountId).all()).results
    .map((r) => r.tip_id);
  const tipOwned = (await env.DB.prepare("SELECT id FROM tips WHERE account_id = ?").bind(accountId).all()).results.map((r) => r.id);
  const statements = [
    env.DB.prepare("DELETE FROM votes WHERE account_id = ?").bind(accountId),
    env.DB.prepare("DELETE FROM votes WHERE preset_id IN (SELECT id FROM presets WHERE account_id = ?)").bind(accountId),
    env.DB.prepare("DELETE FROM presets WHERE account_id = ?").bind(accountId),
    env.DB.prepare("DELETE FROM tip_votes WHERE account_id = ?").bind(accountId),
    env.DB.prepare("DELETE FROM tip_votes WHERE tip_id IN (SELECT id FROM tips WHERE account_id = ?)").bind(accountId),
    env.DB.prepare("DELETE FROM tips WHERE account_id = ?").bind(accountId),
    env.DB.prepare("DELETE FROM authors WHERE account_id = ?").bind(accountId),
  ];
  const others = voted.filter((id) => !owned.includes(id));
  for (let i = 0; i < others.length; i += 50) statements.push(recount(env, others.slice(i, i + 50)));
  const otherTips = tipVoted.filter((id) => !tipOwned.includes(id));
  for (let i = 0; i < otherTips.length; i += 50) statements.push(recountTips(env, otherTips.slice(i, i + 50)));
  await env.DB.batch(statements);
  return { ok: true, presets: owned.length, votes: voted.length, tips: tipOwned.length, tip_votes: tipVoted.length };
}

// ---------- 后台（server/team 直接用这个文件，env.DB 换成后台绑的 evo-community）----------

// 各分页几份：pending 名字等审核、buried 踩太多自动藏的、hidden 后台藏的、all 全部；banned 拉黑了几个人、banned_presets 他们分享的几份
export async function adminCounts(env) {
  const row = await env.DB.prepare(
    "SELECT COUNT(*) AS all_, "
    + "COALESCE(SUM(CASE WHEN name_state = 'pending' THEN 1 ELSE 0 END), 0) AS pending, "
    + "COALESCE(SUM(hidden), 0) AS hidden, "
    + `COALESCE(SUM(CASE WHEN hidden = 0 AND shown = 0 AND down - up >= ${HIDE_MARGIN} THEN 1 ELSE 0 END), 0) AS buried FROM presets`,
  ).first();
  const banned = await env.DB.prepare("SELECT COUNT(*) AS n FROM authors WHERE banned = 1").first();
  const bannedPresets = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM presets p JOIN authors a ON a.account_id = p.account_id WHERE a.banned = 1").first();
  return { all: row.all_, pending: row.pending, hidden: row.hidden, buried: row.buried, banned: banned.n, banned_presets: bannedPresets.n };
}

export async function adminList(env, view = "pending") {
  const where = {
    pending: "p.name_state = 'pending'",
    buried: `p.hidden = 0 AND p.shown = 0 AND p.down - p.up >= ${HIDE_MARGIN}`,
    hidden: "p.hidden = 1",
    banned: "COALESCE(a.banned, 0) = 1",
    all: "1 = 1",
  }[view] ?? "p.name_state = 'pending'";
  const { results } = await env.DB.prepare(`${SELECT} WHERE ${where} ORDER BY p.created_at DESC LIMIT ?`).bind(ADMIN_PAGE).all();
  return results.map((r) => ({ ...myView(r), account_id: r.account_id, nickname: r.nickname ?? "", name_block: r.name_block ?? "",
    name_hidden: !!r.name_hidden, banned: !!r.banned, hidden: !!r.hidden, shown: !!r.shown, evo_version: r.evo_version }));
}

async function setColumn(env, id, sql, ...args) {
  const res = await env.DB.prepare(sql).bind(...args, Date.now(), id).run();
  return res.meta.changes > 0;
}

export const setNameState = (env, id, state) => {
  if (!["approved", "rejected", "pending"].includes(state)) throw new Error("bad state");
  return setColumn(env, id, "UPDATE presets SET name_state = ?, updated_at = ? WHERE id = ? AND name != ''", state);
};
export const setHidden = (env, id, hidden) => setColumn(env, id, "UPDATE presets SET hidden = ?, updated_at = ? WHERE id = ?", hidden ? 1 : 0);
export const setShown = (env, id, shown) => setColumn(env, id, "UPDATE presets SET shown = ?, updated_at = ? WHERE id = ?", shown ? 1 : 0);

async function setAuthor(env, accountId, column, on) {
  if (!ACCOUNT_ID.test(accountId)) throw new Error("bad account id");
  const res = await env.DB.prepare(`UPDATE authors SET ${column} = ? WHERE account_id = ?`).bind(on ? 1 : 0, accountId).run();
  return res.meta.changes > 0;
}
export const setBanned = (env, accountId, banned) => setAuthor(env, accountId, "banned", banned);
// 拉黑对方案和网友启动项都算（authors 是同一张表）
export const setNameHidden = (env, accountId, hidden) => setAuthor(env, accountId, "name_hidden", hidden);
export { STATES };

// 网友启动项的后台：各分页几条（pending 待审、approved 公开的、buried 踩太多自动藏的、hidden 后台藏的、promoted 转正了的、
// rejected 没通过的、all 全部）
export async function adminTipCounts(env) {
  const row = await env.DB.prepare(
    "SELECT COUNT(*) AS all_, "
    + REVIEWS.map((r) => `COALESCE(SUM(CASE WHEN review = '${r}' THEN 1 ELSE 0 END), 0) AS ${r}`).join(", ") + ", "
    + "COALESCE(SUM(hidden), 0) AS hidden, "
    + `COALESCE(SUM(CASE WHEN review = 'approved' AND hidden = 0 AND shown = 0 AND down - up >= ${HIDE_MARGIN} THEN 1 ELSE 0 END), 0) AS buried `
    + "FROM tips",
  ).first();
  return { all: row.all_, pending: row.pending, approved: row.approved, rejected: row.rejected, promoted: row.promoted,
    hidden: row.hidden, buried: row.buried };
}

export async function adminTipList(env, view = "pending") {
  const where = {
    pending: "t.review = 'pending'",
    approved: "t.review = 'approved'",
    buried: `t.review = 'approved' AND t.hidden = 0 AND t.shown = 0 AND t.down - t.up >= ${HIDE_MARGIN}`,
    hidden: "t.hidden = 1",
    promoted: "t.review = 'promoted'",
    rejected: "t.review = 'rejected'",
    all: "1 = 1",
  }[view] ?? "t.review = 'pending'";
  const order = view === "approved" ? "(t.up - t.down) DESC, t.created_at DESC" : "t.created_at DESC";
  const { results } = await env.DB.prepare(
    `SELECT t.*, a.banned, a.nickname FROM tips t LEFT JOIN authors a ON a.account_id = t.account_id WHERE ${where} ORDER BY ${order} LIMIT ?`,
  ).bind(ADMIN_PAGE).all();
  return results.map((r) => ({ ...myTipView(r), account_id: r.account_id, nickname: r.nickname ?? "", banned: !!r.banned,
    hidden: !!r.hidden, shown: !!r.shown, evo_version: r.evo_version }));
}

async function setTipColumn(env, id, sql, ...args) {
  const res = await env.DB.prepare(sql).bind(...args, Date.now(), id).run();
  return res.meta.changes > 0;
}
// approved 通过（公开）、rejected 不通过、pending 退回待审、promoted 转正
export const setTipReview = (env, id, review) => {
  if (!REVIEWS.includes(review)) throw new Error("bad review");
  return setTipColumn(env, id, "UPDATE tips SET review = ?, updated_at = ? WHERE id = ?", review);
};
export const setTipHidden = (env, id, hidden) => setTipColumn(env, id, "UPDATE tips SET hidden = ?, updated_at = ? WHERE id = ?", hidden ? 1 : 0);
export const setTipShown = (env, id, shown) => setTipColumn(env, id, "UPDATE tips SET shown = ?, updated_at = ? WHERE id = ?", shown ? 1 : 0);

// ---------- 网址 ----------

export async function handle(request, env) {
  const url = new URL(request.url);
  const { pathname } = url;
  const method = request.method;
  try {
    if (pathname === "/v1/presets" && method === "GET") {
      const sort = url.searchParams.get("sort") === "new" ? "new" : "hot";
      return await cached(request, `/v1/presets?sort=${sort}`, () => listPresets(env, sort));
    }
    if (pathname === TIPS_URL && method === "GET") return await cached(request, TIPS_URL, () => listTips(env));
    const one = /^\/v1\/presets\/(\d{1,9})(\/vote)?$/.exec(pathname);
    const tip = /^\/v1\/tips\/(\d{1,9})(\/vote)?$/.exec(pathname);
    const known = pathname === "/v1/my" || pathname === "/v1/presets" || pathname === TIPS_URL || one || tip;
    if (!known) return fail("not_found", 404);

    const who = await whoIs(env, request);
    if (who.error) return fail(who.error, who.status);

    if (pathname === "/v1/my" && method === "GET") return reply(await mine(env, who));
    if (pathname === "/v1/presets" && method === "POST") return await share(env, request, who);
    if (one && !one[2] && method === "DELETE") return await removeMine(env, who, Number(one[1]));
    if (one && one[2] && method === "POST") return await vote(env, request, who, Number(one[1]));
    if (pathname === TIPS_URL && method === "POST") return await submitTip(env, request, who);
    if (tip && !tip[2] && method === "DELETE") return await removeMyTip(env, who, Number(tip[1]));
    if (tip && tip[2] && method === "POST") return await voteTip(env, request, who, Number(tip[1]));
    return fail("method_not_allowed", 405);
  } catch (e) {
    console.error(e?.stack || e);
    return fail("server_error", 500);
  }
}
