// 素材池（pool.js）的测试：node server/pool/test.mjs（不用 wrangler、不联网）。
// 用 Node 自带的 SQLite 当 D1（建表用 schema.sql）、假的 R2、假的限速、假的 Cloudflare 缓存、假的账户服务器：
// 认人（Evo 的钥匙、网站的 Cookie、钥匙作废）、上传（格式、大小、SHA-256、重复、覆盖表、份数、截图时刻和局）、征集清单、贡献榜（只算网站上传的、默认匿名、
// 自己选显示、邮箱前缀和词表不能显示、后台藏昵称、拉黑）、我的（列、下载、删、不能动别人的）、网站登录（钥匙马上作废、
// Cookie、防跨站伪造、Turnstile）、注销时全删（能重复调、注销那一刻正好在传的不留）、后台（藏、删、征集清单）、
// 导出（2026-12-04：批量下载去训练，只给没藏的、不带账户编号）、
// 配额（2026-12-04：一共、24 小时的字节和份数，新账户每天少一些，超了回 429 quota）、
// 暂停 Evo 自动上传（2026-12-07：EVO_UPLOAD_PAUSED 是 "1" 时 Evo 查重、上传回 503 paused，网站上传照常）。

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

class FakeCache {
  constructor() { this.store = new Map(); }
  async match(req) { const r = this.store.get(req.url); return r ? new Response(r.body, { headers: r.headers }) : undefined; }
  async put(req, res) { this.store.set(req.url, { body: await res.text(), headers: Object.fromEntries(res.headers) }); }
  clear() { this.store.clear(); }
}
const cache = new FakeCache();
globalThis.caches = { default: cache };

const pool = await import("./pool.js");

class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(readFileSync(new URL("./schema.sql", import.meta.url), "utf-8"));
  }
  prepare(sql) {
    const d1 = this;
    const make = (args) => ({
      bind: (...more) => make(more),
      exec() {
        // D1 每条语句最多绑定 100 个参数，SQLite 本身允许更多。
        if (args.length > 100) throw new Error(`D1 参数超过上限：${args.length} > 100`);
        const stmt = d1.db.prepare(sql);
        if (/^\s*(INSERT|UPDATE|DELETE)/i.test(sql) && !/RETURNING/i.test(sql)) {
          const r = stmt.run(...args);
          return { results: [], meta: { changes: Number(r.changes), last_row_id: Number(r.lastInsertRowid) } };
        }
        return { results: stmt.all(...args).map((row) => ({ ...row })), meta: {} };
      },
      async all() { return this.exec(); },
      async run() { return this.exec(); },
      async first() { return this.exec().results[0] ?? null; },
    });
    return make([]);
  }
  async batch(list) {
    this.db.exec("BEGIN");
    try {
      const out = list.map((s) => s.exec());
      this.db.exec("COMMIT");
      return out;
    } catch (e) {
      this.db.exec("ROLLBACK");
      throw e;
    }
  }
  one(sql, ...args) { return this.db.prepare(sql).get(...args); }
  run(sql, ...args) { this.db.prepare(sql).run(...args); }
}

async function hex(bytes) {
  const h = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

class FakeR2 {
  constructor() { this.objects = new Map(); this.failWith = null; }
  async put(key, value, options = {}) {
    const bytes = value instanceof Uint8Array ? value : new Uint8Array(await new Response(value).arrayBuffer());
    if (this.failWith) throw this.failWith;  // 2026-12-06：模拟 R2 自己出事（超时、5xx、网络）
    if (options.sha256 && (await hex(bytes)) !== options.sha256) throw new Error("put: The provided digest does not match the uploaded content. (10037)");
    this.objects.set(key, { bytes, options });
    return { key };
  }
  async get(key) {
    const o = this.objects.get(key);
    return o ? { body: new Response(o.bytes).body, size: o.bytes.length } : null;
  }
  async delete(keys) { for (const k of [].concat(keys)) this.objects.delete(k); }
}

class FakeLimiter {
  constructor(limit) { this.limit_ = limit; this.counts = new Map(); }
  async limit({ key }) {
    const n = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, n);
    return { success: n <= this.limit_ };
  }
}

// 假的账户服务器：钥匙 → 账户；记下收到的 IP、登录用的 device / label、作废了哪些钥匙
class FakeAccount {
  constructor() { this.tokens = new Map(); this.accounts = new Map(); this.ips = []; this.logins = []; this.logouts = []; this.codes = []; }
  add(email, nickname) {
    const id = pool.randomHex(16);
    this.accounts.set(email, { id, email, nickname });
    return id;
  }
  token(email) {
    const t = pool.randomHex(20);
    this.tokens.set(t, email);
    return t;
  }
  async fetch(request) {
    const url = new URL(request.url);
    this.ips.push(request.headers.get("CF-Connecting-IP"));
    const auth = /^Bearer (\S+)$/.exec(request.headers.get("Authorization") || "");
    const json = (b, s = 200) => new Response(JSON.stringify(b), { status: s });
    if (url.pathname === "/v1/me") {
      const email = auth && this.tokens.get(auth[1]);
      return email ? json({ ok: true, account: { ...this.accounts.get(email), created: 1 } }) : json({ ok: false, error: "signed_out" }, 401);
    }
    const body = await request.json();
    if (url.pathname === "/v1/code") { this.codes.push(body.email); return json({ ok: true, wait: 60 }); }
    if (url.pathname === "/v1/login") {
      this.logins.push(body);
      if (body.code !== "123456") return json({ ok: false, error: "bad_code" }, 400);
      if (!this.accounts.has(body.email)) this.add(body.email, body.email.split("@")[0]);
      const t = this.token(body.email);
      return json({ ok: true, token: t, account: this.accounts.get(body.email) });
    }
    if (url.pathname === "/v1/logout") { this.logouts.push(auth[1]); this.tokens.delete(auth[1]); return json({ ok: true }); }
    return json({ ok: false }, 404);
  }
}

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

const DB = new FakeD1();
const FILES = new FakeR2();
const ACCOUNT = new FakeAccount();
const env = { DB, FILES, ACCOUNT, UPLOAD_LIMITER: new FakeLimiter(1000) };

const BASE = "https://pool.test";
async function call(path, { method = "GET", headers = {}, body, environment = env } = {}) {
  const res = await pool.handle(new Request(BASE + path, { method, headers, body, duplex: "half" }), environment);
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* 文件 */ }
  return { status: res.status, json, text, headers: res.headers };
}

function jpeg(n = 2000, seed = 1) {
  const b = new Uint8Array(n);
  b.set([0xff, 0xd8, 0xff, 0xe0]);
  for (let i = 4; i < n; i += 1) b[i] = (i * 31 + seed * 17) % 256;
  return b;
}
function mp4(n = 5000, seed = 1) {
  const b = new Uint8Array(n);
  b.set([0, 0, 0, 0x20, 0x66, 0x74, 0x79, 0x70]);  // ....ftyp
  for (let i = 8; i < n; i += 1) b[i] = (i * 13 + seed) % 256;
  return b;
}
const meta = (m) => encodeURIComponent(JSON.stringify(m));

async function put(token, bytes, { type = "image/jpeg", m = {}, sha, length, extra = {}, environment } = {}) {
  return call("/v1/items", {
    method: "POST", environment,
    headers: {
      "Content-Type": type, "Content-Length": String(length ?? bytes.length), "X-Content-SHA256": sha ?? (await hex(bytes)),
      "X-Pool-Meta": meta(m), "X-Evo-Version": "0.8.1", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...extra,
    },
    body: bytes,
  });
}

// ---------- 认人 ----------
const aliceId = ACCOUNT.add("alice@example.com", "爱丽丝");
const alice = ACCOUNT.token("alice@example.com");
const r0 = await call("/v1/me", { headers: { Authorization: `Bearer ${alice}`, "CF-Connecting-IP": "203.0.113.5" } });
check(r0.status === 200 && r0.json.account.nickname === "爱丽丝" && r0.json.items === 0 && r0.json.rank === null, "Evo 的钥匙认得出人，还没传过");
check(ACCOUNT.ips.at(-1) === "203.0.113.5", "问账户服务器时带上了玩家的 IP");
check(DB.one("SELECT nickname FROM contributors WHERE account_id = ?", aliceId)?.nickname === "爱丽丝", "建了贡献者那一行（存昵称）");
check(!JSON.stringify(DB.db.prepare("SELECT * FROM contributors").all()).includes("example.com"), "不存邮箱");
check((await call("/v1/me", { headers: { Authorization: "Bearer notarealtokenatall" } })).status === 401, "钥匙不对：401");
check((await call("/v1/me")).status === 401, "什么都没带：401");
check((await call("/v1/nothing")).status === 404, "没有的路径：404");

// ---------- 上传 ----------
const img = jpeg(3000, 1);
const shotAt = Date.now() - 3 * 3600 * 1000;
const u1 = await put(alice, img, { m: { screen: "summary", aspect: "16:10", lang: "zh-CN", reason: "pending", width: 2560, height: 1600,
  videoconfig: { w: 2560 }, captured_at: shotAt, match: "0123456789abcdef" } });
check(u1.status === 200 && u1.json.ok && /^[0-9a-z]{17}$/.test(u1.json.id), `传了一张截图 ${u1.json?.id}`);
const item1 = DB.one("SELECT * FROM items WHERE id = ?", u1.json.id);
check(item1 && item1.kind === "image" && item1.source === "evo" && item1.screen === "summary" && item1.aspect === "16:10"
  && item1.width === 2560 && item1.evo_version === "0.8.1", "记下了类型、来源、画面、比例、大小、版本");
check(JSON.parse(item1.meta).videoconfig.w === 2560, "别的信息原样存进 meta");
check(item1.captured_at === shotAt && item1.match_key === "0123456789abcdef" && item1.created_at > shotAt,
  "能溯源：记下截图的时刻、哪一局，和传上来的时刻分开");
const stored = FILES.objects.get(item1.r2_key);
check(stored && stored.bytes.length === img.length && stored.bytes.every((b, i) => b === img[i]), "R2 里的文件一字不差");
check(item1.r2_key.startsWith("image/") && item1.r2_key.endsWith(".jpg"), "存的位置按类型、月份");
check(DB.one("SELECT n FROM coverage WHERE kind='image' AND aspect='16:10' AND lang='zh-CN' AND event='summary'")?.n === 1, "覆盖表加一（按事件：总结页）");
check(DB.one("SELECT items, images, clips, bytes FROM contributors WHERE account_id = ?", aliceId).items === 1, "份数加一");

const u2 = await put(alice, img, { m: { screen: "summary" } });
check(u2.status === 200 && u2.json.duplicate === true && u2.json.id === u1.json.id, "同一个文件再传：回原来的编号，不算两次");
check(DB.one("SELECT items FROM contributors WHERE account_id = ?", aliceId).items === 1 && FILES.objects.size === 1, "重复的没多存");
const ex = await call(`/v1/items/check?sha256=${await hex(img)}`, { headers: { Authorization: `Bearer ${alice}` } });
check(ex.json.exists === true && ex.json.id === u1.json.id, "传之前能先问传过没有");
const ex2 = await call(`/v1/items/check?sha256=${"0".repeat(64)}`, { headers: { Authorization: `Bearer ${alice}` } });
check(ex2.json.exists === false, "没传过的：exists false");

const clip = mp4(8000, 2);
const u3 = await put(alice, clip, { type: "video/mp4", m: { event: "knock", aspect: "16:10", lang: "zh-CN", screen: "in_match", reason: "event" } });
check(u3.status === 200 && DB.one("SELECT kind, event FROM items WHERE id = ?", u3.json.id)?.event === "knock", "传了一段片段，记下事件");
check(DB.one("SELECT clips FROM contributors WHERE account_id = ?", aliceId).clips === 1, "片段数加一");

// 不收的
const notJpeg = new TextEncoder().encode("this is plainly not a jpeg file, sorry");
check((await put(alice, notJpeg)).json.error === "bad_file", "不是 JPEG：bad_file");
const other = jpeg(1500, 9);
check((await put(alice, other, { sha: "a".repeat(64) })).json.error === "bad_sha256", "SHA-256 对不上：不收");
check((await put(alice, other, { sha: "xyz" })).json.error === "bad_sha256", "SHA-256 格式不对：不收");
check((await put(alice, other, { type: "image/gif" })).status === 415, "类型不收：415");
check((await put(alice, other, { length: 21 * 1024 * 1024 })).status === 413, "Content-Length 超过上限：413");
const bigClaim = await put(alice, other, { length: other.length - 10 });
check(bigClaim.status >= 400 && bigClaim.json.ok === false, "实际比 Content-Length 多：不收");
check((await put(alice, other, { extra: { "X-Pool-Meta": "%E0%A4%A" } })).json.error === "bad_meta", "X-Pool-Meta 解不开：bad_meta");
check((await put(alice, other, { extra: { "X-Pool-Meta": meta([1, 2]) } })).json.error === "bad_meta", "X-Pool-Meta 不是对象：bad_meta");
check(FILES.objects.size === 2 && DB.one("SELECT COUNT(*) AS n FROM items").n === 2, "上面这些都没存");
// 2026-12-06：R2 自己出问题（超时、5xx、网络）时不能回 400——Evo 0.8.x 把 400 当成"这一份永久不收"，
// 文件直接扔掉，素材就没了。认不出是校验和问题就回 503（Evo 收到 5xx 是"这一轮先停、过一会儿再传"）
FILES.failWith = new Error("put: hash service unavailable. (10043)");
const r2Down = await put(alice, jpeg(1600, 21), { m: { screen: "summary" } });
FILES.failWith = null;
check(r2Down.status === 503 && r2Down.json.error === "busy", `R2 自己出错（不是校验和）：回 503 让 Evo 重传，不丢素材（实际 ${r2Down.status} ${r2Down.json.error}）`);
check(FILES.objects.size === 2 && DB.one("SELECT COUNT(*) AS n FROM items").n === 2, "R2 出错那一次：没存东西、也没记账");
const weird = await put(alice, jpeg(1200, 4), { m: { screen: "Summary Page!", aspect: "wide", lang: "中文", width: -5,
  captured_at: Date.now() + 5 * 86400 * 1000, match: "not-a-match" } });
const weirdRow = DB.one("SELECT screen, aspect, lang, width, captured_at, match_key FROM items WHERE id = ?", weird.json.id);
check(weird.status === 200 && weirdRow.screen === "" && weirdRow.captured_at === null && weirdRow.match_key === "",
  "格式不对的字段存成空（截图时刻在好几天以后、局的编号不对也是），文件照收");

// 事件：给了 EVENTS 里的就用它；Evo 对局中存的按原因（击倒、击杀数变了）；别的按画面；都不是是空
check(pool.eventOf("in_match", "knock") === "knock" && pool.eventOf("in_match", "assist_knock") === "assist_knock"
  && pool.eventOf("in_match", "kill_change") === "kill" && pool.eventOf("in_match", "random") === "in_match"
  && pool.eventOf("summary", "match") === "summary" && pool.eventOf("other", "web", "spectate") === "spectate"
  && pool.eventOf("other", "web", "nonsense") === "" && pool.eventOf("", "", "") === ""
  && pool.eventOf("", "web", "pack_open") === "pack_open" && pool.eventOf("", "web", "pack_multi") === "pack_multi"
  && pool.eventOf("", "web", "pack_rewards") === "", "事件的算法（含开箱的两种画面）");
check(pool.aspectOf("4:3", null) === "4:3-stretch" && pool.aspectOf("4:3", [0, 0.1, 0, 0.1]) === "4:3-bars"
  && pool.aspectOf("4:3-bars") === "4:3-bars" && pool.aspectOf("other") === "other" && pool.aspectOf("5:4") === "5:4"
  && pool.aspectOf("wide") === "" && pool.aspectOf(5) === "", "画面比例的写法：4:3 按黑边分拉伸、带黑边，其他照收");
const knockShot = await put(alice, jpeg(1300, 31), { m: { screen: "in_match", reason: "assist_knock", aspect: "4:3", lang: "en" } });
check(DB.one("SELECT event FROM items WHERE id = ?", knockShot.json.id).event === "assist_knock"
  && DB.one("SELECT n FROM coverage WHERE aspect='4:3-stretch' AND lang='en' AND event='assist_knock'")?.n === 1,
  "Evo 对局中存的助攻击倒：记成助攻击倒（和击倒分开），覆盖表按事件加一");
check(await pool.deleteItem(env, knockShot.json.id) && DB.one("SELECT n FROM coverage WHERE aspect='4:3-stretch' AND lang='en' AND event='assist_knock'").n === 0,
  "删掉它：覆盖表按事件减回去（后面的份数不受影响）");

// 限速
const slow = { ...env, UPLOAD_LIMITER: new FakeLimiter(1) };
await put(alice, jpeg(1100, 5), { environment: slow });
check((await put(alice, jpeg(1100, 6), { environment: slow })).status === 429, "一分钟传太多：429");

// ---------- 配额（2026-12-04 安全修复）：一共、24 小时的字节和份数，新账户每天少一些；超了回 429 quota，不存 ----------
{
  const qenv = { DB: new FakeD1(), FILES: new FakeR2(), ACCOUNT, UPLOAD_LIMITER: new FakeLimiter(100000) };
  const now = Date.now();
  let seq = 0;
  const fakeItem = (accountId, at, bytes) => {  // 直接往 items 里放一行（假装以前传过、很大），不真占内存
    seq += 1;
    qenv.DB.run("INSERT INTO items (id, account_id, kind, source, content_type, bytes, sha256, r2_key, created_at) "
      + "VALUES (?, ?, 'image', 'evo', 'image/jpeg', ?, ?, 'x', ?)", pool.newId(at), accountId, bytes, seq.toString(16).padStart(64, "0"), at);
  };
  const quotaPut = (token, n, seed) => put(token, jpeg(n, seed), { environment: qenv });
  const stored = () => qenv.FILES.objects.size;

  // 新账户（第一次传起 7 天内）：每天 QUOTA_DAY_NEW
  const newId = ACCOUNT.add("newbie@example.com", "新人");
  const newbie = ACCOUNT.token("newbie@example.com");
  check((await quotaPut(newbie, 2000, 1)).status === 200, "新账户第一份：照收");
  fakeItem(newId, now - 3600 * 1000, pool.QUOTA_DAY_NEW - 3000);
  const before = stored();
  const q1 = await quotaPut(newbie, 2000, 2);
  check(q1.status === 429 && q1.json.error === "quota" && q1.json.which === "day" && q1.json.max === pool.QUOTA_DAY_NEW && stored() === before,
    "新账户 24 小时里快传满 200 MB：429 quota（Evo 这一轮先停、过会儿再传，不会当成不收丢掉），文件不存");
  const again = await put(newbie, jpeg(2000, 1), { environment: qenv });
  check(again.status === 200 && again.json.duplicate === true, "超了配额时，传过的文件照样回\"传过了\"（不算新的一份）");

  // 老账户（第一次传是 8 天以前）：每天 QUOTA_DAY
  const oldId = ACCOUNT.add("veteran@example.com", "老玩家");
  const veteran = ACCOUNT.token("veteran@example.com");
  fakeItem(oldId, now - 8 * 86400 * 1000, 1000);
  fakeItem(oldId, now - 25 * 3600 * 1000, pool.QUOTA_DAY - 1000);  // 25 小时以前的不算今天
  fakeItem(oldId, now - 3600 * 1000, pool.QUOTA_DAY_NEW + 10 * pool.MB);
  check((await quotaPut(veteran, 2000, 3)).status === 200, "老账户今天传了 210 MB（超过新账户的量、没到 1 GB），25 小时以前的不算：照收");
  fakeItem(oldId, now - 1800 * 1000, pool.QUOTA_DAY - pool.QUOTA_DAY_NEW - 10 * pool.MB - 3000);
  const q2 = await quotaPut(veteran, 4000, 4);
  check(q2.status === 429 && q2.json.which === "day" && q2.json.max === pool.QUOTA_DAY, "老账户 24 小时里快传满 1 GB：429 quota");

  // 24 小时最多 QUOTA_DAY_ITEMS 份
  const manyId = ACCOUNT.add("many@example.com", "很多");
  const many = ACCOUNT.token("many@example.com");
  fakeItem(manyId, now - 9 * 86400 * 1000, 10);
  for (let i = 0; i < pool.QUOTA_DAY_ITEMS; i += 1) fakeItem(manyId, now - 3600 * 1000 + i, 10);
  const q3 = await quotaPut(many, 1500, 5);
  check(q3.status === 429 && q3.json.which === "day_items" && q3.json.max === pool.QUOTA_DAY_ITEMS, `24 小时里传了 ${pool.QUOTA_DAY_ITEMS} 份：429 quota`);

  // 一共最多 QUOTA_TOTAL（按算数的 contributors.bytes）
  qenv.DB.run("UPDATE contributors SET bytes = ? WHERE account_id = ?", pool.QUOTA_TOTAL - 1000, oldId);
  qenv.DB.run("DELETE FROM items WHERE account_id = ? AND created_at > ?", oldId, now - 86400 * 1000);  // 今天的清掉，只看一共的
  const q4 = await quotaPut(veteran, 2000, 6);
  check(q4.status === 429 && q4.json.which === "total" && q4.json.max === pool.QUOTA_TOTAL, "一共快到 20 GB：429 quota");
  qenv.DB.run("UPDATE contributors SET bytes = ? WHERE account_id = ?", pool.QUOTA_TOTAL - 3000, oldId);
  check((await quotaPut(veteran, 2000, 7)).status === 200, "删掉一些以后（一共没到）：照收");
}

// ---------- 暂停 Evo 自动上传（2026-12-07）：EVO_UPLOAD_PAUSED 是 "1" 时，Evo 带钥匙来查重、上传回 503 paused，
// 不存、不为它问账户服务器；网站上传、我的照常 ----------
{
  const penv = { DB: new FakeD1(), FILES: new FakeR2(), ACCOUNT, UPLOAD_LIMITER: new FakeLimiter(100000), EVO_UPLOAD_PAUSED: "1" };
  ACCOUNT.add("pause@example.com", "暂停");
  const tok = ACCOUNT.token("pause@example.com");
  const asks = ACCOUNT.ips.length;
  const shot = jpeg(1500, 61);
  const p1 = await put(tok, shot, { m: { screen: "summary" }, environment: penv });
  check(p1.status === 503 && p1.json.ok === false && p1.json.error === "paused",
    "暂停时 Evo 上传：503 paused（Evo 0.8.1 起当成这一轮先停、过一会儿再传，截图留着；不能回 400 一类，Evo 会删掉）");
  const p2 = await call(`/v1/items/check?sha256=${await hex(shot)}`, { headers: { Authorization: `Bearer ${tok}` }, environment: penv });
  check(p2.status === 503 && p2.json.error === "paused", "暂停时 Evo 传之前查重：也是 503 paused（Evo 每份先查重，查不了就不传）");
  check(penv.FILES.objects.size === 0 && penv.DB.one("SELECT COUNT(*) AS n FROM items").n === 0, "暂停时什么都没存");
  check(ACCOUNT.ips.length === asks, "暂停时挡在认人之前：没为它问账户服务器");
  const me = await call("/v1/me", { headers: { Authorization: `Bearer ${tok}` }, environment: penv });
  check(me.status === 200 && me.json.ok, "暂停时 Evo 侧边栏卡片问我的份数：照常");
  const login = await call("/v1/web/login", { method: "POST", body: JSON.stringify({ email: "pause@example.com", code: "123456" }), environment: penv });
  const web = { Cookie: login.headers.get("Set-Cookie").split(";")[0], "X-Pool": "1" };
  check((await put(null, jpeg(1500, 62), { m: { screen: "summary" }, extra: web, environment: penv })).status === 200,
    "暂停时网站上手动传的：照收");
  check((await put(tok, shot, { m: { screen: "summary" }, environment: { ...penv, EVO_UPLOAD_PAUSED: "0" } })).status === 200,
    "改回 \"0\"：Evo 自动传的照收");
  check(/^\s*EVO_UPLOAD_PAUSED\s*=\s*"[01]"/m.test(readFileSync(new URL("./wrangler.toml", import.meta.url), "utf-8")),
    "wrangler.toml 里有这个开关（名字和这里一样，值是 \"0\" 或 \"1\"）");
}

// ---------- 收够了（2026-12-05）：一格满 ENOUGH 份以后不收 Evo 自动传的；网站上传的、改过的、待确认的照收 ----------
{
  const fenv = { DB: new FakeD1(), FILES: new FakeR2(), ACCOUNT, UPLOAD_LIMITER: new FakeLimiter(100000) };
  ACCOUNT.add("full@example.com", "满了");
  const full = ACCOUNT.token("full@example.com");
  const setN = (aspect, lang, event, n) => fenv.DB.run(
    "INSERT INTO coverage (kind, aspect, lang, event, n) VALUES ('image', ?, ?, ?, ?) "
    + "ON CONFLICT (kind, aspect, lang, event) DO UPDATE SET n = excluded.n", aspect, lang, event, n);
  const cellN = (aspect, lang, event) => fenv.DB.one(
    "SELECT n FROM coverage WHERE kind = 'image' AND aspect = ? AND lang = ? AND event = ?", aspect, lang, event)?.n;
  const count = () => fenv.DB.one("SELECT COUNT(*) AS n FROM items").n;
  const fput = (token, seed, m, extra = {}) => put(token, jpeg(1500, seed), { m, extra, environment: fenv });
  const kill = { screen: "in_match", reason: "kill_change", aspect: "16:9", lang: "zh-CN" };  // 算成击杀

  setN("16:9", "zh-CN", "kill", pool.ENOUGH - 1);
  const k1 = await fput(full, 41, kill);
  check(k1.status === 200 && cellN("16:9", "zh-CN", "kill") === pool.ENOUGH, `差一份满 ${pool.ENOUGH}：照收（收下以后正好满）`);
  const files = fenv.FILES.objects.size;
  const items = count();
  const k2 = await fput(full, 42, kill);
  check(k2.status === 400 && k2.json.error === "enough" && fenv.FILES.objects.size === files && count() === items
    && cellN("16:9", "zh-CN", "kill") === pool.ENOUGH,
    "满了：400 enough（Evo 0.8.x 当成这一份不收、跳过），文件不存、份数不变");
  const raw = new Request(BASE + "/v1/items", {
    method: "POST", duplex: "half", body: jpeg(1500, 43),
    headers: { "Content-Type": "image/jpeg", "Content-Length": "1500", "X-Content-SHA256": await hex(jpeg(1500, 43)),
      "X-Pool-Meta": meta(kill), Authorization: `Bearer ${full}` },
  });
  const rawRes = await pool.handle(raw, fenv);
  check(rawRes.status === 400 && raw.bodyUsed, "回 400 之前把文件读完了（Evo 不会因为连接被断当成连不上、一直重传这一份）");
  check((await fput(full, 41, kill)).json.duplicate === true, "满了以后，传过的文件照样回\"传过了\"");
  check((await fput(full, 44, { ...kill, lang: "en" })).status === 200, "同样是击杀、换一种语言（另一格）：照收");
  check((await fput(full, 45, { ...kill, reason: "knock" })).status === 200, "同一个比例和语言、换一种事件（击倒）：照收");

  setN("16:9", "zh-CN", "summary", pool.ENOUGH + 100);
  const sum = { screen: "summary", aspect: "16:9", lang: "zh-CN" };
  check((await fput(full, 46, { ...sum, reason: "match" })).json.error === "enough", "总结页满了：普通的局不收");
  check((await fput(full, 47, { ...sum, reason: "corrected" })).status === 200, "总结页满了：玩家改过的局（Evo 认错了）照收");
  check((await fput(full, 48, { ...sum, reason: "pending" })).status === 200, "总结页满了：待确认的局照收");

  const login = await call("/v1/web/login", { method: "POST", body: JSON.stringify({ email: "full@example.com", code: "123456" }), environment: fenv });
  const web = { Cookie: login.headers.get("Set-Cookie").split(";")[0], "X-Pool": "1" };
  check((await fput(null, 49, kill, web)).status === 200, "网站上手动传的：满了也照收");

  setN("16:9", "zh-CN", "kill", pool.ENOUGH - 1);
  check((await fput(full, 42, kill)).status === 200, "藏、删以后降到不满：又收了");
}

// ---------- 贡献榜：只算网站上传的，默认匿名，自己选显示 ----------
async function webLogin(email) {  // 网站登录，回 Cookie 和防跨站伪造的头
  const r = await call("/v1/web/login", { method: "POST", body: JSON.stringify({ email, code: "123456" }) });
  return { Cookie: r.headers.get("Set-Cookie").split(";")[0], "X-Pool": "1" };
}
const bobId = ACCOUNT.add("bob@example.com", "鲍勃");
const bob = ACCOUNT.token("bob@example.com");
const bobWeb = await webLogin("bob@example.com");
for (let i = 0; i < 5; i += 1) await put(null, jpeg(1000 + i, 20 + i), { extra: bobWeb, m: { aspect: "21:9", lang: "en", screen: "lobby" } });
cache.clear();
let b = await call("/v1/board");
check(b.json.board.length === 1 && b.json.board[0].items === 5 && b.json.board[0].name === null,
  "榜只算网站上传的：只在 Evo 里自动传的不上榜；默认匿名");
const aliceMe = (await call("/v1/me", { headers: { Authorization: `Bearer ${alice}` } })).json;
check(aliceMe.items === 4 && aliceMe.web_items === 0 && aliceMe.rank === null, "Evo 自动传的照样算进我的份数，但没有名次");
check(!b.text.includes(bobId) && !b.text.includes(aliceId), "榜上没有账户编号");
check(b.json.totals.items === 9 && b.json.totals.contributors === 1, "总数对：份数算全部，贡献的玩家只数网站上主动传过的（只在 Evo 里自动传的不算）");
const s1 = await call("/v1/me", { method: "POST", headers: { Authorization: `Bearer ${bob}` }, body: JSON.stringify({ show_name: true }) });
check(s1.status === 200 && s1.json.account.show_name === true, "自己打开显示昵称");
b = await call("/v1/board");
check(b.json.board[0].name === null, "榜缓存着，没马上变");
cache.clear();
b = await call("/v1/board");
check(b.json.board[0].name === "鲍勃", "缓存过了以后显示昵称");
check(s1.json.rank === 1 && s1.json.web_items === 5, "我的名次（按网站上传的）");

const qqId = ACCOUNT.add("123456789@qq.com", "123456789");
const qq = ACCOUNT.token("123456789@qq.com");
const s2 = await call("/v1/me", { method: "POST", headers: { Authorization: `Bearer ${qq}` }, body: JSON.stringify({ show_name: true }) });
check(s2.status === 422 && s2.json.reason === "email_prefix", "昵称就是邮箱前缀（QQ 号）：不能显示");
ACCOUNT.add("carol@example.com", "约炮加群");
const bad = ACCOUNT.token("carol@example.com");
const s3 = await call("/v1/me", { method: "POST", headers: { Authorization: `Bearer ${bad}` }, body: JSON.stringify({ show_name: true }) });
check(s3.status === 422 && s3.json.reason === "words", "昵称过不了词表：不能显示");
ACCOUNT.accounts.get("123456789@qq.com").nickname = "小鱼";
const s4 = await call("/v1/me", { method: "POST", headers: { Authorization: `Bearer ${qq}` }, body: JSON.stringify({ show_name: true }) });
check(s4.status === 200 && DB.one("SELECT nickname FROM contributors WHERE account_id = ?", qqId).nickname === "小鱼",
  "在 Evo 里改了昵称：跟着更新，就能显示了");
check((await call("/v1/me", { method: "POST", headers: { Authorization: `Bearer ${qq}` }, body: "{}" })).status === 400, "show_name 不是真假：400");

check(await pool.setNameHidden(env, bobId, true), "后台把昵称藏起来");
cache.clear();
check((await call("/v1/board")).json.board[0].name === null, "藏了昵称：照样上榜，显示匿名");
await pool.setNameHidden(env, bobId, false);

// ---------- 征集清单 ----------
const cid = await pool.saveCampaign(env, { title: "21:9 英文大厅", kind: "image", aspect: "21:9", lang: "en", event: "lobby", note: "带鱼屏" });
await pool.saveCampaign(env, { title: "所有片段", kind: "clip" });
await pool.saveCampaign(env, { title: "停用的", active: false });
check(cid > 0 && (await pool.saveCampaign(env, { title: "" })) === null, "后台加征集，没标题的不收");
cache.clear();
const n1 = await call("/v1/needs");
const c21 = n1.json.campaigns.find((c) => c.title === "21:9 英文大厅");
check(c21?.have === 5 && n1.json.campaigns.find((c) => c.title === "所有片段")?.have === 1, "每条征集显示已有累计几份");
check(!n1.json.campaigns.some((c) => c.title === "停用的"), "停用的不显示");
check(n1.json.coverage.some((r) => r.aspect === "21:9" && r.lang === "en" && r.n === 5), "按比例 × 语言的覆盖表");
check(n1.headers.get("Cache-Control").includes("max-age"), "清单可以缓存");
check(n1.json.cube.some((r) => r.aspect === "21:9" && r.lang === "en" && r.event === "lobby" && r.n === 5)
  && Array.isArray(n1.json.levels) && n1.json.events.includes("knock") && n1.json.aspects.includes("16:10")
  && !n1.json.aspects.includes("21:9") && !n1.json.aspects.includes("32:9"),
  "清单带三维的数（比例 × 语言 × 事件）、急缺的分界、事件和比例的列表（21:9、32:9 不在主流里，传上来的照样记）");
await pool.saveCampaign(env, { id: cid, title: "21:9 英文大厅（改）", aspect: "21:9" });
cache.clear();
check((await call("/v1/needs")).json.campaigns.some((c) => c.title === "21:9 英文大厅（改）" && c.have === 5), "改征集条件以后照新的数");

// ---------- 我的：列、下载、删，不能动别人的 ----------
const mine = await call("/v1/my/items", { headers: { Authorization: `Bearer ${alice}` } });
check(mine.json.items.length === 4 && mine.json.items[0].id > mine.json.items[1].id, "列出我传的，新的在前");
check(!mine.text.includes("r2_key") && !mine.text.includes(aliceId), "列表里没有存储位置、账户编号");
check(mine.json.items.find((r) => r.id === u1.json.id)?.captured_at === shotAt, "列表里有截图的时刻");
const byMatch = await pool.listItems(env, { match: "0123456789abcdef" });
check(byMatch.length === 1 && byMatch[0].id === u1.json.id && (await pool.listItems(env, { match: "bad" })).length > 1,
  "后台按局列（局的编号不对就不按局筛）");
const f = await call(`/v1/my/items/${u1.json.id}/file`, { headers: { Authorization: `Bearer ${alice}` } });
check(f.status === 200 && f.headers.get("Content-Type") === "image/jpeg" && f.text.length > 0, "下载我传的");
check((await call(`/v1/my/items/${u1.json.id}/file`, { headers: { Authorization: `Bearer ${bob}` } })).status === 404, "别人传的下载不了");
check((await call(`/v1/my/items/${u1.json.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${bob}` } })).status === 404, "别人传的删不了");
const del = await call(`/v1/my/items/${u1.json.id}`, { method: "DELETE", headers: { Authorization: `Bearer ${alice}` } });
check(del.status === 200 && !FILES.objects.has(item1.r2_key) && !DB.one("SELECT 1 AS x FROM items WHERE id = ?", u1.json.id), "删掉自己的：文件和记录都没了");
check(DB.one("SELECT n FROM coverage WHERE kind='image' AND aspect='16:10' AND lang='zh-CN' AND event='summary'").n === 0
  && DB.one("SELECT items FROM contributors WHERE account_id = ?", aliceId).items === 3, "覆盖表、份数跟着减");

// ---------- 后台：藏、拉黑 ----------
const bobItems = DB.db.prepare("SELECT id FROM items WHERE account_id = ? ORDER BY id").all(bobId).map((r) => r.id);
await pool.setItemHidden(env, bobItems[0], true);
check(DB.one("SELECT items FROM contributors WHERE account_id = ?", bobId).items === 4
  && DB.one("SELECT web_items FROM contributors WHERE account_id = ?", bobId).web_items === 4
  && DB.one("SELECT n FROM coverage WHERE aspect='21:9' AND lang='en'").n === 4, "藏一份：不算数（榜上的份数也减）");
await pool.setItemHidden(env, bobItems[0], true);
check(DB.one("SELECT n FROM coverage WHERE aspect='21:9' AND lang='en'").n === 4, "再藏一次不会多减");
await pool.setItemHidden(env, bobItems[0], false);
check(DB.one("SELECT items, web_items FROM contributors WHERE account_id = ?", bobId).web_items === 5, "放出来：又算数");
check(await pool.setBanned(env, bobId, true), "拉黑");
cache.clear();
const b2 = await call("/v1/board");
check(b2.json.board.length === 0 && DB.one("SELECT n FROM coverage WHERE aspect='21:9' AND lang='en'").n === 0, "拉黑：下榜，他传的都不算数");
check((await put(bob, jpeg(1000, 99))).json.error === "banned", "拉黑了不收他传的");
const list = await pool.listItems(env, { account: bobId });
check(list.length === 5 && list.every((r) => r.hidden === 1) && list[0].nickname === "鲍勃" && list[0].account_id === bobId
  && list[0].source === "web" && list[0].created_at > 0, "后台按人列素材，每份带着谁、从哪、什么时候传的");
const file = await pool.itemFile(env, bobItems[1]);
check(file && file.contentType === "image/jpeg", "后台能下载");
await pool.setBanned(env, bobId, false);
check(DB.one("SELECT banned, items FROM contributors WHERE account_id = ?", bobId).items === 0, "取消拉黑：藏起来的不会自动放出来");
check(await pool.deleteItem(env, bobItems[2]) && !(await pool.deleteItem(env, bobItems[2])), "后台删一份；删过的再删回 false");

// ---------- 导出：批量下载去训练（后台的下载钥匙经 Admin 调，2026-12-04） ----------
const visible = DB.db.prepare("SELECT id, sha256 FROM items WHERE hidden = 0 ORDER BY id").all().map((r) => [r.id, r.sha256]);
const hiddenIds = DB.db.prepare("SELECT id FROM items WHERE hidden = 1").all().map((r) => r.id);
const exported = await pool.exportIds(env);
check(visible.length >= 2 && hiddenIds.length > 0 && JSON.stringify(exported.items) === JSON.stringify(visible) && exported.next === null,
  "导出：列出全部没藏的（编号和 SHA-256，从旧到新），藏了的（含拉黑的人传的）不列");
const paged = [];
for (let after, guard = 0; guard < 100; guard++) {
  const page = await pool.exportIds(env, { after, limit: 1 });
  paged.push(...page.items);
  if (!page.next) break;
  after = page.next;
}
check(JSON.stringify(paged) === JSON.stringify(visible), "导出：一页一份也能一页页接着列完");
check((await pool.exportIds(env, { after: "乱写", limit: 1 })).items[0]?.[0] === visible[0][0], "导出：编号乱写就从头列");
const exRows = await pool.exportRows(env, [visible[0][0], hiddenIds[0], "bad", visible[0][0]]);
check(exRows.length === 1 && exRows[0].id === visible[0][0] && exRows[0].sha256 === visible[0][1] && typeof exRows[0].meta === "object"
  && exRows[0].content_type && exRows[0].bytes > 0, "导出详情：藏了的、编号不对的不回，重复的只回一份，meta 解开成对象");
const exText = JSON.stringify(await pool.exportRows(env, visible.map((v) => v[0])));
check(!exText.includes("account_id") && !exText.includes("r2_key") && !exText.includes("nickname") && !exText.includes(aliceId)
  && !exText.includes(bobId) && !exText.includes("hidden"), "导出详情：没有账户编号、昵称、存储位置");
const fakeIds = Array.from({ length: pool.EXPORT_ROWS_MAX }, (_, i) => "zzzzzzzzzzzzzz" + String(i).padStart(3, "0"));
check((await pool.exportRows(env, [...fakeIds, visible[0][0]])).length === 0 && (await pool.exportRows(env, "x")).length === 0,
  "导出详情：一次最多 100 份（多的不看），不是列表回空的");
const exFile = await pool.exportFile(env, visible[0][0]);
const exBytes = new Uint8Array(await new Response(exFile.body).arrayBuffer());
check(exFile.sha256 === visible[0][1] && exFile.bytes === exBytes.length && (await hex(exBytes)) === visible[0][1] && exFile.contentType,
  "导出下载：文件、大小、SHA-256 对得上");
check((await pool.exportFile(env, hiddenIds[0])) === null && (await pool.exportFile(env, "bad")) === null, "导出下载：藏了的、编号不对的回 null");

// ---------- 网站登录 ----------
const ip = { "CF-Connecting-IP": "198.51.100.7" };
const logoutsBefore = ACCOUNT.logouts.length;
const code = await call("/v1/web/code", { method: "POST", headers: ip, body: JSON.stringify({ email: "dave@example.com" }) });
check(code.status === 200 && ACCOUNT.codes.at(-1) === "dave@example.com" && ACCOUNT.ips.at(-1) === "198.51.100.7", "发验证码转给账户服务器，带着玩家的 IP");
const wrong = await call("/v1/web/login", { method: "POST", headers: ip, body: JSON.stringify({ email: "dave@example.com", code: "000000" }) });
check(wrong.status === 400 && wrong.json.error === "bad_code" && !wrong.headers.get("Set-Cookie"), "验证码不对：原样回账户服务器的错，不发 Cookie");
const login = await call("/v1/web/login", { method: "POST", headers: ip, body: JSON.stringify({ email: "dave@example.com", code: "123456" }) });
const cookie = login.headers.get("Set-Cookie") || "";
check(login.status === 200 && /^pool_s=[A-Za-z0-9]{43};/.test(cookie) && cookie.includes("HttpOnly") && cookie.includes("Secure")
  && cookie.includes("SameSite=Lax"), "登录成功：发 HttpOnly 的 Cookie");
const lastLogin = ACCOUNT.logins.at(-1);
check(/^[0-9a-f]{32}$/.test(lastLogin.device) && lastLogin.label === "素材池网站", "替玩家登录账户时带了设备编号和名字");
check(ACCOUNT.logouts.length === logoutsBefore + 1 && ACCOUNT.tokens.size === Object.keys(Object.fromEntries(ACCOUNT.tokens)).length
  && ![...ACCOUNT.tokens.values()].includes("dave@example.com"), "拿到的账户钥匙马上作废了");
check(!login.text.includes(ACCOUNT.logouts.at(-1)), "账户钥匙没回给浏览器");
const jar = { Cookie: cookie.split(";")[0] };
const wme = await call("/v1/me", { headers: jar });
check(wme.status === 200 && wme.json.account.nickname === "dave" && wme.json.account.name_block === "email_prefix",
  "用 Cookie 认得出人；新账户的昵称是邮箱前缀，不能上榜");
const csrf = await put(null, jpeg(1000, 50), { extra: jar });
check(csrf.status === 403, "Cookie 登录的上传不带 X-Pool 头：403（防跨站伪造）");
const web = await put(null, jpeg(1000, 51), { extra: { ...jar, "X-Pool": "1" }, m: { aspect: "16:9", note: "网站上传的说明" } });
check(web.status === 200 && DB.one("SELECT source FROM items WHERE id = ?", web.json.id).source === "web", "网站上传：来源记成 web，进同一个池子");
const out = await call("/v1/web/logout", { method: "POST", headers: jar });
check(out.headers.get("Set-Cookie").includes("Max-Age=0") && (await call("/v1/me", { headers: jar })).status === 401, "退出以后 Cookie 不能用了");
DB.run("UPDATE web_sessions SET expires_at = 0");
check((await call("/v1/me", { headers: { Cookie: "pool_s=nonsense" } })).status === 401, "乱写的 Cookie：401");

const ts = { ...env, TURNSTILE_SECRET: "secret" };
const realFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  const token = init.body.get("response");
  return new Response(JSON.stringify({ success: token === "good" }));
};
check((await call("/v1/web/code", { method: "POST", environment: ts, body: JSON.stringify({ email: "e@example.com" }) })).json.error === "turnstile",
  "设了 Turnstile：没有人机验证不发码");
check((await call("/v1/web/code", { method: "POST", environment: ts, body: JSON.stringify({ email: "e@example.com", turnstile: "bad" }) })).status === 403,
  "人机验证没过：不发码");
check((await call("/v1/web/code", { method: "POST", environment: ts, body: JSON.stringify({ email: "e@example.com", turnstile: "good" }) })).status === 200,
  "人机验证过了：发码");
globalThis.fetch = realFetch;

// ---------- 注销：全删 ----------
const aliceKeys = DB.db.prepare("SELECT r2_key FROM items WHERE account_id = ?").all(aliceId).map((r) => r.r2_key);
const gone1 = await pool.deleteAccount(env, aliceId);
check(gone1.ok && gone1.deleted === 3 && aliceKeys.every((k) => !FILES.objects.has(k)), "注销：文件全删");
check(!DB.one("SELECT 1 AS x FROM items WHERE account_id = ?", aliceId) && !DB.one("SELECT 1 AS x FROM contributors WHERE account_id = ?", aliceId),
  "注销：记录、贡献者那一行都删了");
check(DB.one("SELECT COALESCE(SUM(n), 0) AS n FROM coverage WHERE kind='clip'").n === 0, "注销：覆盖表跟着减");
check((await pool.deleteAccount(env, aliceId)).ok, "再调一次也成功（能重复调）");
check((await pool.deleteAccount(env, pool.randomHex(16))).deleted === 0, "一份都没有的账户也成功");
let threw = false;
try { await pool.deleteAccount(env, "not-an-id"); } catch { threw = true; }
check(threw, "账户编号格式不对：抛异常");
// 注销那一刻钥匙还没作废（账户服务器后删账户）：这时传上来的不收
const late = await put(alice, jpeg(1000, 77));
check(late.status === 401 && !DB.one("SELECT 1 AS x FROM items WHERE account_id = ?", aliceId), "注销以后马上传来的：不收");
DB.run("UPDATE gone SET at = 0 WHERE account_id = ?", aliceId);
check((await put(alice, jpeg(1000, 78))).status === 200, "过了一小时还能认人（账户其实没删掉）：照收");
await pool.deleteAccount(env, aliceId);

// 注销的素材数可以超过 D1 的参数上限，也可以跨过素材清理的 500 条一批。
for (const count of [100, 101, 501]) {
  const DB = new FakeD1();
  const FILES = new FakeR2();
  const account = "a".repeat(32), other = "b".repeat(32);
  const now = Date.now();
  const addItem = (owner, i, hidden) => {
    const id = pool.newId(now + i);
    DB.run("INSERT INTO items (id, account_id, kind, source, content_type, bytes, sha256, r2_key, event, hidden, created_at) "
      + "VALUES (?, ?, 'image', 'web', 'image/jpeg', 1, ?, ?, 'summary', ?, ?)",
    id, owner, i.toString(16).padStart(64, "0"), id, hidden, now + i);
    FILES.objects.set(id, { bytes: new Uint8Array(1) });
    return id;
  };
  const otherKey = addItem(other, 0, 0);
  for (let i = 1; i <= count; i++) addItem(account, i, i === count ? 1 : 0);
  if (count === 501) {
    // 旧版注销失败时，上一轮可能已经删掉 R2 对象，但 D1 还留着这一批记录。
    const { r2_key } = DB.one("SELECT r2_key FROM items WHERE account_id = ? ORDER BY id LIMIT 1", account);
    await FILES.delete(r2_key);
  }
  DB.run("INSERT INTO coverage (kind, aspect, lang, event, n) VALUES ('image', '', '', 'summary', ?)", count);
  DB.run("INSERT INTO contributors (account_id, first_at, last_at) VALUES (?, ?, ?)", account, now, now);
  DB.run("INSERT INTO web_sessions (h, account_id, created_at, seen_at, expires_at) VALUES (?, ?, ?, ?, ?)",
    "test-session", account, now, now, now + 60000);

  const cleanupEnv = { DB, FILES };
  let result;
  try {
    result = await pool.deleteAccount(cleanupEnv, account);
  } catch (e) {
    check(false, `注销 ${count} 份素材：${e.message}；D1 剩 ${DB.one("SELECT COUNT(*) AS n FROM items WHERE account_id = ?", account).n} 条，R2 剩 ${FILES.objects.size - 1} 份`);
    continue;
  }
  check(result.ok && result.deleted === count, `注销 ${count} 份素材：返回实际清理份数`);
  check(!DB.one("SELECT 1 FROM items WHERE account_id = ?", account)
    && !DB.one("SELECT 1 FROM contributors WHERE account_id = ?", account)
    && !DB.one("SELECT 1 FROM web_sessions WHERE account_id = ?", account),
  `注销 ${count} 份素材：清掉素材索引、贡献者和网站会话`);
  const retry = await pool.deleteAccount(cleanupEnv, account);
  check(retry.ok && retry.deleted === 0 && DB.one("SELECT id FROM items WHERE account_id = ?", other)?.id === otherKey
    && FILES.objects.size === 1 && FILES.objects.has(otherKey) && DB.one("SELECT n FROM coverage").n === 1,
  `注销 ${count} 份素材：重复调用成功，保留其他人的文件、索引和覆盖计数`);
}

// 网站登录的人注销：Cookie 也作废
const login2 = await call("/v1/web/login", { method: "POST", body: JSON.stringify({ email: "dave@example.com", code: "123456" }) });
const jar2 = { Cookie: login2.headers.get("Set-Cookie").split(";")[0] };
await pool.deleteAccount(env, ACCOUNT.accounts.get("dave@example.com").id);
check((await call("/v1/me", { headers: jar2 })).status === 401, "注销以后网站的登录也作废");

// ---------- 清空 Evo 自动传的（2026-12-07）----------
{
  const DB = new FakeD1();
  const FILES = new FakeR2();
  const a = "a".repeat(32), b = "b".repeat(32);
  const now = Date.now();
  let i = 0;
  const addItem = (owner, source, hidden = 0, bytes = 10) => {
    const id = pool.newId(now + ++i);
    DB.run("INSERT INTO items (id, account_id, kind, source, content_type, bytes, sha256, r2_key, aspect, lang, event, hidden, created_at) "
      + "VALUES (?, ?, 'image', ?, 'image/jpeg', ?, ?, ?, '16:9', 'zh-CN', ?, ?, ?)",
    id, owner, source, bytes, i.toString(16).padStart(64, "0"), id, source === "web" ? "lobby" : "kill", hidden, now + i);
    FILES.objects.set(id, { bytes: new Uint8Array(1) });
    return id;
  };
  const webIds = [addItem(a, "web", 0, 7), addItem(b, "web", 0, 7), addItem(b, "web", 1, 7)];
  for (let k = 0; k < 1100; k++) addItem(k % 2 ? a : b, "evo");
  addItem(a, "evo", 1);  // 藏起来的也删
  DB.run("INSERT INTO coverage (kind, aspect, lang, event, n) VALUES ('image', '16:9', 'zh-CN', 'kill', 1100), ('image', '16:9', 'zh-CN', 'lobby', 2)");
  for (const who of [a, b]) DB.run("INSERT INTO contributors (account_id, items, images, bytes, first_at, last_at) VALUES (?, 999, 999, 9999, ?, ?)", who, now, now);
  const e2 = { DB, FILES };

  check((await pool.overview(e2)).evo === 1101, "后台总览带着 Evo 自动传的还有几份（藏了的也算）");
  const first = await pool.purgeEvo(e2, 1);
  check(first.deleted === pool.PURGE_BATCH && first.left === 1101 - pool.PURGE_BATCH, "清空 Evo 自动传的：一次只删几批，回删了几份、还剩几份");
  const rest = await pool.purgeEvo(e2);
  check(rest.deleted === 1101 - pool.PURGE_BATCH && rest.left === 0, "再点一次删完");
  check(!DB.one("SELECT 1 FROM items WHERE source = 'evo'") && FILES.objects.size === 3 && webIds.every((id) => FILES.objects.has(id))
    && DB.one("SELECT COUNT(*) AS n FROM items").n === 3, "清空 Evo 自动传的：文件和记录都删了，网站上传的（藏了的也）一份不动");
  check(DB.one("SELECT n FROM coverage WHERE event = 'kill'").n === 0 && DB.one("SELECT n FROM coverage WHERE event = 'lobby'").n === 2,
    "覆盖表只减掉删的（藏起来的本来就不算）");
  const ca = DB.one("SELECT * FROM contributors WHERE account_id = ?", a), cb = DB.one("SELECT * FROM contributors WHERE account_id = ?", b);
  check(ca.items === 1 && ca.images === 1 && ca.bytes === 7 && ca.web_items === 1 && cb.items === 1 && cb.web_items === 1 && cb.bytes === 7,
    "贡献者的份数按剩下的重数");
  check((await pool.purgeEvo(e2)).deleted === 0 && (await pool.overview(e2)).evo === 0, "没有了再点：删 0 份");
}
check(pool.aspectOf("16:11") === "16:11" && pool.ASPECTS.includes("16:11") && pool.aspectOf("29:20") === "29:20",
  "16:11 单独一种比例；Evo 记的 29:20 照原样存，不算进 16:11");

// ---------- 后台总览 ----------
const ov = await pool.overview(env);
check(Array.isArray(ov.coverage) && ov.campaigns.length === 3 && typeof ov.totals.items === "number", "后台总览：覆盖表、征集清单、总数");
check(await pool.deleteCampaign(env, cid) && !(await pool.deleteCampaign(env, cid)), "删征集");

console.log(failed ? `\n${failed} 项没过` : "\n全部通过");
process.exit(failed ? 1 : 0);
