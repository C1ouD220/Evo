// 反馈版（2026-11-30 用户决定）：玩家在 Evo 的「反馈」页发反馈、顶、举报，公开给所有 Evo 玩家看（code/feedback.py）；
// 开发者在 Evo 后台 team.evotracker.cn 的「反馈」页回复、改状态、删帖（server/team/feedback.js，同一个数据库）。
// 表在 feedback.sql（和匿名统计在同一个 D1 数据库 evo-stats 里，和匿名统计无关；没开匿名统计的玩家也能用）。
//
// - GET  /v1/feedback：列表 {v: 1, posts: [...]}：没藏起来的，没解决的（待处理、处理中）最多 MAX_OPEN 条、其余最近的 MAX_CLOSED 条。
//   每条 {n 编号, kind, title, body, version, at 发的时间, status, dup 和第几条重复, votes, reply, reply_by, replied_at}。
//   没有发帖人的编号、日志短码、QQ 号。存进 Cloudflare 的缓存 CACHE_SECONDS 秒（每个机房一份），这期间不查数据库；
//   这个机房里有人发帖、顶、举报、删帖时清掉。"我顶过哪几条""哪几条是我发的"记在玩家自己的电脑上，所以列表大家都一样
// - POST /v1/feedback：发一条 {id 反馈编号, kind, title, body, version, log 日志短码（可以没有）, contact QQ 号（选填）}
//   → {ok, post: 编号, log: 带上了日志没有}。QQ 号（2026-11-30 用户要的）和日志短码一样不公开，只有后台看得到
// - POST /v1/feedback/vote：{id, post, on}：顶 / 取消 → {ok, votes, on}
// - POST /v1/feedback/report：{id, post}：举报 → {ok}。只记下来，进后台「被举报的」等人看，不自动藏（2026-12-04 改的：
//   原来 3 台电脑举报就藏，反馈编号是 Evo 自己随机生成的，一个人换几个编号就能把别人的帖子藏掉）
// - POST /v1/feedback/delete：{id, post}：删掉自己发的 → {ok}
//
// 反馈编号（id）是 Evo 第一次打开反馈页时随机生成的 32 位十六进制，不是匿名统计的编号（那样公开的帖子能和统计数据对上）。
// 这里只存它的 SHA-256：一台电脑一条一票、一台电脑一天最多发 DAILY_PER_DEVICE 条、只能删自己发的。
// 不存 IP 地址：同一个 IP（IPv6 按 /64 算）发帖一分钟最多 2 次、顶和举报一分钟最多 30 次（Cloudflare 的限速绑定，只在那边短时间计数，同 logs.js）。
// 发帖前查长度、敏感词、网址和联系方式（blocked），不合格的不收、告诉 Evo 是哪一种。
// 回答里的 error 是代号，Evo 换成给玩家看的话（code/feedback.py 的 ERRORS）。
// 测试：node server/stats/test_feedback.mjs

import { rateKey } from "../relay/client_ip.js";
import { CODE } from "./logs.js";

export const FEEDBACK_PATH = "/v1/feedback";
export const KINDS = ["bug", "idea", "other"];
export const STATUSES = ["open", "doing", "done", "wontfix", "duplicate"];
export const OPEN_STATUSES = ["open", "doing"];
export const TITLE_MIN = 4;
export const TITLE_MAX = 40;
export const BODY_MAX = 1000;
export const REPLY_MAX = 1000;
export const MAX_OPEN = 300;
export const MAX_CLOSED = 100;
export const DAILY_PER_DEVICE = 5;
export const DAILY_TOTAL = 300;  // 一天所有人加起来最多收几条（有人换着编号刷屏时兜底）
export const CACHE_SECONDS = 120;
const MAX_BODY = 16 * 1024;
const FID = /^[0-9a-f]{32}$/;
const VERSION = /^[0-9A-Za-z.\-]{1,20}$/;
export const QQ = /^[1-9][0-9]{4,11}$/;  // QQ 号：5–12 位数字，不以 0 开头
const COLUMNS = "id, kind, title, body, version, created_at, status, dup_of, votes, reply, reply_by, replied_at";

class Bad extends Error {}

function answer(body, status = 200) {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

// ---------- 文字 ----------

// 看不见的字符、控制字符（含 C1 控制符 U+0080–U+009F）、改文字方向的字符（可以把别的字倒过来显示）都去掉。
// 统计服务器的 text()（worker.js，玩家上报的传奇、段位、版本号……）引用的也是这一份；tools/stats_report.py 打印前照抄了一份，
// 改了这里那边跟着改（2026-12-07）。U+061C（阿拉伯字母标记，也是改方向的，和 U+200E、U+200F 同类）是 12-07 加的
export const INVISIBLE = /[\u0000-\u0009\u000B-\u001F\u007F-\u009F\u00AD\u061C\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u206F\uFEFF]/g;

// 整理玩家写的字：换行统一成 \n、去掉看不见的字符、每行去掉行尾空格、连着的空行最多留一行；单行的把换行换成空格。
// 太长返回 null（按字数算，一个汉字、一个字母都是一个）
export function cleanText(value, max, multiline) {
  if (typeof value !== "string") return null;
  let s = value.normalize("NFC").replace(/\r\n?/g, "\n").replace(INVISIBLE, "");
  s = multiline ? s.split("\n").map((line) => line.trimEnd()).join("\n").replace(/\n{3,}/g, "\n\n")
    : s.replace(/\s+/g, " ");
  s = s.trim();
  return [...s].length > max ? null : s;
}

// 敏感词：比之前先统一写法（全角半角、大小写），再去掉字和字之间的空格、符号（"傻 逼""傻*逼"也算）。
// 只放明显的脏话、色情赌博广告、政治，别的照常发（误挡了正常的反馈更糟）；有词误挡了在这里删
const WORDS = [
  "傻逼", "傻b", "煞笔", "沙比", "傻屌", "操你", "草你妈", "艹你", "你妈", "妈逼", "狗日的", "婊子", "贱人", "鸡巴", "杂种",
  "cnm", "nmsl", "wcnm", "fuck",
  "约炮", "裸聊", "色情", "黄色网站", "博彩", "赌博", "菠菜", "时时彩", "六合彩", "百家乐", "代开发票", "刷单", "兼职日结",
  "卖挂", "出挂", "售挂",
  "习近平", "共产党", "共匪", "法轮", "六四", "天安门事件", "台独", "藏独", "疆独", "港独", "反共", "胡锦涛", "江泽民",
];
// 网址（自己的网站、GitHub 可以写）、联系方式（QQ、微信、手机号这类：留了就会被加、被骚扰，也常是广告）
const LINK = /(https?:\/\/|www\.|\b[a-z0-9-]+\.(com|cn|net|org|top|xyz|io|cc|me|vip|shop|site|club|info|link|tk|ru)\b)/i;
const OWN_SITES = /\b(evotracker\.cn|github\.com)\b/gi;
const CONTACT = /(qq|扣扣|q群|企鹅|vx|v信|微信|weixin|wechat|wx|加群|群号|手机号|电话)[^\n\d]{0,6}\d{5,}/i;
const LONG_NUMBER = /\d{7,}/;

// 发不发得出去：null 可以；"words" 有敏感词、"link" 有网址、"contact" 有联系方式
export function blocked(text) {
  const plain = text.normalize("NFKC").toLowerCase();
  const squeezed = plain.replace(/[^\p{L}\p{N}]/gu, "");
  if (WORDS.some((w) => squeezed.includes(w))) return "words";
  if (LINK.test(plain.replace(OWN_SITES, ""))) return "link";
  if (CONTACT.test(plain) || LONG_NUMBER.test(plain)) return "contact";
  return null;
}

// ---------- 小工具 ----------

export async function digest(fid) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`evo-feedback:${fid}`));
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function fidOf(body) {
  if (typeof body.id !== "string" || !FID.test(body.id)) throw new Bad();
  return body.id;
}

function postOf(body) {
  if (!Number.isInteger(body.post) || body.post < 1) throw new Bad();
  return body.post;
}

// 按玩家的 IP 限速：经香港备用线路来的认它带来的真实 IP（口令对上才认），IPv6 按 /64 算（server/relay/client_ip.js 的 rateKey）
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

// 一条反馈 → 公开的样子（没有发帖人、日志短码、QQ 号、举报）
export function publicPost(row) {
  return { n: row.id, kind: row.kind, title: row.title, body: row.body, version: row.version, at: row.created_at,
           status: row.status, dup: row.status === "duplicate" ? row.dup_of : null, votes: row.votes,
           reply: row.reply, reply_by: row.reply ? row.reply_by : null, replied_at: row.reply ? row.replied_at : null };
}

// ---------- 列表和缓存 ----------

function cacheKey(request) {
  return new Request(`${new URL(request.url).origin}${FEEDBACK_PATH}?list=1`);
}

async function forget(request) {
  const cache = globalThis.caches?.default;
  if (cache) await cache.delete(cacheKey(request));
}

async function list(request, env, ctx) {
  const cache = globalThis.caches?.default;
  const key = cacheKey(request);
  if (cache) {
    const hit = await cache.match(key);
    if (hit) return answer(await hit.text());
  }
  const [open, closed] = await env.DB.batch([
    env.DB.prepare(`SELECT ${COLUMNS} FROM feedback WHERE hidden = 0 AND status IN ('open', 'doing') ORDER BY id DESC LIMIT ?`)
      .bind(MAX_OPEN),
    env.DB.prepare(`SELECT ${COLUMNS} FROM feedback WHERE hidden = 0 AND status NOT IN ('open', 'doing') ORDER BY id DESC LIMIT ?`)
      .bind(MAX_CLOSED),
  ]);
  const posts = [...open.results, ...closed.results].sort((a, b) => b.id - a.id).map(publicPost);
  const body = JSON.stringify({ v: 1, posts });
  if (cache) {
    const put = cache.put(key, new Response(body, {
      headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": `public, max-age=${CACHE_SECONDS}` },
    }));
    if (ctx?.waitUntil) ctx.waitUntil(put); else await put;
  }
  return answer(body);
}

// ---------- 发帖、顶、举报、删 ----------

async function create(body, request, env) {
  const fid = fidOf(body);
  if (!KINDS.includes(body.kind)) throw new Bad();
  const title = cleanText(body.title, TITLE_MAX, false);
  if (title === null) return answer({ ok: false, error: "title_long" }, 400);
  if ([...title].length < TITLE_MIN) return answer({ ok: false, error: "title_short" }, 400);
  const content = cleanText(body.body ?? "", BODY_MAX, true);
  if (content === null) return answer({ ok: false, error: "body_long" }, 400);
  const reason = blocked(`${title}\n${content}`);
  if (reason) return answer({ ok: false, error: "blocked", reason }, 422);
  const log = body.log ?? null;
  if (log !== null && (typeof log !== "string" || !CODE.test(log))) throw new Bad();
  const contact = typeof body.contact === "string" ? body.contact.trim() : body.contact ?? "";
  if (contact !== "" && (typeof contact !== "string" || !QQ.test(contact))) return answer({ ok: false, error: "contact_bad" }, 400);
  if (await limited(env.FEEDBACK_POST_LIMITER, request, env)) return answer({ ok: false, error: "too_many" }, 429);

  const author = await digest(fid);
  const now = new Date();
  const since = new Date(now.getTime() - 24 * 3600 * 1000).toISOString();
  const [same, mine, all] = await env.DB.batch([
    // 同一台电脑一天内发过一样的标题（Evo 重试、手快点了两次）：不再发一条，回原来那条
    env.DB.prepare("SELECT id FROM feedback WHERE author = ? AND created_at > ? AND title = ? LIMIT 1").bind(author, since, title),
    env.DB.prepare("SELECT COUNT(*) AS n FROM feedback WHERE author = ? AND created_at > ?").bind(author, since),
    env.DB.prepare("SELECT COUNT(*) AS n FROM feedback WHERE created_at > ?").bind(since),
  ]);
  if (same.results.length) return answer({ ok: true, post: same.results[0].id, log: false, again: true });
  if (mine.results[0].n >= DAILY_PER_DEVICE) return answer({ ok: false, error: "daily" }, 429);
  if (all.results[0].n >= DAILY_TOTAL) return answer({ ok: false, error: "busy" }, 429);
  // 日志短码要真有这个文件（刚发的）；没有就不带，帖子照发
  const logCode = log && env.LOGS && (await env.LOGS.head(`${log}.zip`)) ? log : null;
  const raw = typeof body.version === "string" ? body.version : "";
  const at = now.toISOString();
  const row = await env.DB.prepare(
    `INSERT INTO feedback (kind, title, body, version, author, created_at, votes, log_code, contact)
     VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) RETURNING id`,
  ).bind(body.kind, title, content, VERSION.test(raw) ? raw : null, author, at, logCode, contact || null).first();
  await env.DB.prepare("INSERT OR IGNORE INTO feedback_votes (post, voter, created_at) VALUES (?, ?, ?)").bind(row.id, author, at).run();
  await forget(request);
  return answer({ ok: true, post: row.id, log: logCode !== null });
}

async function vote(body, request, env) {
  const voter = await digest(fidOf(body));
  const post = postOf(body);
  if (body.on !== undefined && typeof body.on !== "boolean") throw new Bad();
  const on = body.on !== false;
  if (await limited(env.FEEDBACK_VOTE_LIMITER, request, env)) return answer({ ok: false, error: "too_many" }, 429);
  const at = new Date().toISOString();
  // 票数每次照 feedback_votes 重新数（原来顶过再顶、没顶过取消都不会算错）；藏起来的不能顶
  const [, updated] = await env.DB.batch([
    on ? env.DB.prepare(`INSERT OR IGNORE INTO feedback_votes (post, voter, created_at)
                         SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM feedback WHERE id = ? AND hidden = 0)`).bind(post, voter, at, post)
      : env.DB.prepare("DELETE FROM feedback_votes WHERE post = ? AND voter = ?").bind(post, voter),
    env.DB.prepare(`UPDATE feedback SET votes = (SELECT COUNT(*) FROM feedback_votes WHERE post = ?)
                    WHERE id = ?${on ? " AND hidden = 0" : ""} RETURNING votes`).bind(post, post),
  ]);
  if (!updated.results.length) return answer({ ok: false, error: "gone" }, 404);
  await forget(request);
  return answer({ ok: true, votes: updated.results[0].votes, on });
}

async function report(body, request, env) {
  const reporter = await digest(fidOf(body));
  const post = postOf(body);
  if (await limited(env.FEEDBACK_VOTE_LIMITER, request, env)) return answer({ ok: false, error: "too_many" }, 429);
  const [, counted] = await env.DB.batch([
    env.DB.prepare(`INSERT OR IGNORE INTO feedback_reports (post, reporter, created_at)
                    SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM feedback WHERE id = ?)`).bind(post, reporter, new Date().toISOString(), post),
    env.DB.prepare(`UPDATE feedback SET reports = (SELECT COUNT(*) FROM feedback_reports WHERE post = ?)
                    WHERE id = ? RETURNING reports`).bind(post, post),
  ]);
  if (!counted.results[0]) return answer({ ok: false, error: "gone" }, 404);
  return answer({ ok: true });  // 不自动藏：后台「被举报的」里有人看过再决定（server/team/feedback.js）
}

async function remove(body, request, env) {
  const author = await digest(fidOf(body));
  const post = postOf(body);
  const row = await env.DB.prepare("SELECT author FROM feedback WHERE id = ?").bind(post).first();
  if (!row) return answer({ ok: true });  // 已经没有了（自己删过、后台删了）
  if (row.author !== author) return answer({ ok: false, error: "not_yours" }, 403);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM feedback_votes WHERE post = ?").bind(post),
    env.DB.prepare("DELETE FROM feedback_reports WHERE post = ?").bind(post),
    env.DB.prepare("DELETE FROM feedback WHERE id = ?").bind(post),
  ]);
  await forget(request);
  return answer({ ok: true });
}

const ACTIONS = { [FEEDBACK_PATH]: create, [`${FEEDBACK_PATH}/vote`]: vote, [`${FEEDBACK_PATH}/report`]: report,
                  [`${FEEDBACK_PATH}/delete`]: remove };

export function isFeedbackPath(pathname) {
  return pathname === FEEDBACK_PATH || pathname.startsWith(`${FEEDBACK_PATH}/`);
}

export async function handleFeedback(request, env, ctx) {
  const { pathname } = new URL(request.url);
  if (pathname === FEEDBACK_PATH && request.method === "GET") return list(request, env, ctx);
  const action = ACTIONS[pathname];
  if (!action) return answer({ ok: false, error: "not_found" }, 404);
  if (request.method !== "POST") return answer({ ok: false, error: "method_not_allowed" }, 405);
  try {
    return await action(await readJson(request), request, env);
  } catch (e) {
    if (e instanceof Bad || e instanceof SyntaxError) return answer({ ok: false, error: "bad_request" }, 400);
    throw e;
  }
}
