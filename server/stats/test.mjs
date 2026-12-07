// 统计服务器"全体玩家"汇总的测试（2026-11-19 改成按天增量算）：node server/stats/test.mjs（不用 wrangler、不联网）。
// 用 Node 自带的 SQLite 当 D1（建表用 schema.sql），数据经 POST /v1/report 写进去，假装时间一小时一小时过去跑定时任务，
// 每一步都和"同一份数据从头建"的结果比（去掉 made_at 后 JSON 一字不差）：第一次分几个小时重建；重发改过的局、原样重发、新局、
// 新的日子、没有日期的局；/v1/delete 只重建那几天、中间结果里不留这个编号；核对发现某天不对会换掉；名单外的传奇、组合、段位不列。
// 和原来的 SQL 算法逐项一样，是 2026-11-19 用线上数据的副本另外核对的（见 docs/底座.md"匿名统计"），这里不再比

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

// 假的时间：worker.js 里 new Date()、Date.now() 都用它
const RealDate = Date;
let fakeNow = RealDate.parse("2026-11-18T23:07:00Z");
globalThis.Date = class extends RealDate {
  constructor(...args) { super(...(args.length ? args : [fakeNow])); }
  static now() { return fakeNow; }
};
const worker = (await import("./worker.js")).default;
const schema = readFileSync(new URL("./schema.sql", import.meta.url), "utf-8");

// D1 的样子：prepare().bind().all() / first() / run()、batch()（一个事务）
class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(schema);
  }
  prepare(sql) {
    const db = this.db;
    const make = (args) => ({
      bind: (...more) => make(more),
      exec() {
        const stmt = db.prepare(sql);
        if (/^\s*(INSERT|UPDATE|DELETE)/i.test(sql)) return { results: [], meta: { changes: Number(stmt.run(...args).changes) } };
        return { results: stmt.all(...args).map((r) => ({ ...r })), meta: {} };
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
  rows(sql, ...args) { return this.db.prepare(sql).all(...args).map((r) => ({ ...r })); }
}

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

// ---------- 造数据 ----------
let seed = 7;
const rand = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const pick = (list) => list[Math.floor(rand() * list.length)];
const hex = (n) => Array.from({ length: n }, () => "0123456789abcdef"[Math.floor(rand() * 16)]).join("");
// 传奇、段位都用名单里的（Evo 的 config/legends.json、worker.js 的 TIER_ORDER）：名单外的汇总里不列，见"名单外的传奇、组合、段位"那一节
const LEGENDS = ["寻血猎犬", "直布罗陀", "命脉", "恶灵", "班加罗尔", "动力小子", "探路者", "沃特森", "侵蚀", "幻象", "罗芭", null];
const TIERS = ["菜鸟", "白银", "黄金", "白金", "钻石", "大师", "Apex 猎杀者", "青铜", null];
const DAYS = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-08", "2026-11-12", "2026-11-13", "2026-11-17", "2026-11-18", null];
const WEAPONS = ["r301", "flatline", "car", "nemesis", "wingman"];
const ids = Array.from({ length: 14 }, () => hex(32));
const games = new Map();  // "编号 k" → [编号, 发给服务器的一局]

function randomGame(day = pick(DAYS)) {
  const num = (list) => pick(list);
  const w = rand();
  return {
    k: hex(20), day, version: "0.6.1", mode: pick(["ranked", "ranked", "pubs", null, "other", "wildcard", "tdm"]), map: null,
    legend: pick(LEGENDS), mates: [pick(LEGENDS), pick(LEGENDS)],
    mate_stats: [0, 1].map(() => ({ kills: num([null, 0, 2, 5]), assists: num([null, 1]), knockdowns: null, damage: num([null, 300, 1500]) })),
    placement: num([null, 1, 1, 2, 4, 5, 6, 13, 20]), kills: num([null, 0, 1, 3, 9]), assists: num([null, 0, 2]),
    knockdowns: null, damage: num([null, 0, 420, 2100]), rp_delta: null, tier: pick(TIERS), rp_source: null,
    review: rand() < 0.15, edited: [],
    weapons: w < 0.2 ? null : w < 0.3 ? {} : Object.fromEntries([pick(WEAPONS), pick(WEAPONS)].map((k) => [k, 1 + Math.floor(rand() * 600)])),
  };
}

async function send(env, id, list) {
  for (let i = 0; i < list.length; i += 100) {
    const res = await worker.fetch(new Request("https://stats.test/v1/report", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, version: "0.6.1", matches: list.slice(i, i + 100) }),
    }), env, {});
    if (!res.ok) throw new Error(await res.text());
  }
  for (const g of list) games.set(`${id} ${g.k}`, [id, g]);
}

async function cron(env) {
  const waits = [];
  await worker.scheduled({ cron: "7 * * * *" }, env, { waitUntil: (p) => waits.push(p) });
  await Promise.all(waits);
}

const state = (db) => JSON.parse(db.rows("SELECT body FROM summary WHERE name = 'v1_days'")[0]?.body ?? "null");
const summaryOf = (db) => {
  const row = db.rows("SELECT body FROM summary WHERE name = 'v1'")[0];
  return row ? JSON.stringify({ ...JSON.parse(row.body), made_at: null }) : null;
};

// 同一份数据从头建：新的库，把所有局原样发一遍，GET /v1/summary（还没算过就现算，一次建完）
async function reference() {
  const env = { DB: new FakeD1() };
  const byId = {};
  for (const [id, g] of games.values()) (byId[id] ??= []).push(g);
  for (const [id, list] of Object.entries(byId)) await send(env, id, list);
  const res = await worker.fetch(new Request("https://stats.test/v1/summary"), env, {});
  return JSON.stringify({ ...JSON.parse(await res.text()), made_at: null });
}

// ---------- 第一次：分几个小时重建，建完的下一个小时出汇总 ----------
const env = { DB: new FakeD1() };
const db = env.DB;
for (const id of ids) await send(env, id, Array.from({ length: 25 + Math.floor(rand() * 30) }, () => randomGame()));
// 先放一份"昨天"出的汇总（线上部署时就是这样）：建完以前不换
db.db.prepare("INSERT INTO summary (name, body, made_at) VALUES ('v1', '{\"old\":true}', '2026-11-18T00:07:00.000Z')").run();
fakeNow = RealDate.parse("2026-11-19T00:07:00Z");
let runs = 0;
while ((state(db)?.todo.length ?? 1) > 0 && runs < 20) {
  await cron(env);
  runs += 1;
  if (state(db).todo.length) check(JSON.parse(db.rows("SELECT body FROM summary WHERE name = 'v1'")[0].body).old, `重建第 ${runs} 次：还有 ${state(db).todo.length} 天没建，汇总照旧是原来的`);
  fakeNow += 3600 * 1000;
}
check(runs === Math.ceil(DAYS.length / 4), `一共 ${DAYS.length} 天（含没有日期的），每小时建 4 天，${runs} 次建完`);
await cron(env);
check(summaryOf(db) === (await reference()), "建完的下一个小时出汇总：和从头建的一字不差");
const madeAt = db.rows("SELECT made_at FROM summary WHERE name = 'v1'")[0].made_at;
await cron(env);
check(db.rows("SELECT made_at FROM summary WHERE name = 'v1'")[0].made_at === madeAt, "同一天再运行不再出汇总");

// ---------- 重发：改过的局、原样重发的局、新局（新的日子、没有日期） ----------
const all = [...games.values()];
for (let i = 0; i < 60; i++) {
  const [id, g] = pick(all);
  const changed = { ...g, ...[{ placement: pick([1, 3, 18, null]) }, { legend: pick(LEGENDS) }, { tier: pick(TIERS) },
    { mode: pick(["ranked", "pubs", null]) }, { review: !g.review }, { weapons: null }, { mates: [g.legend, pick(LEGENDS)] }][i % 7] };
  await send(env, id, [changed]);
}
for (let i = 0; i < 20; i++) {  // 原样重发
  const [id, g] = pick(all);
  await send(env, id, [g]);
}
for (let i = 0; i < 30; i++) await send(env, pick(ids), [randomGame(pick([...DAYS, "2026-11-19"]))]);
await send(env, hex(32), [randomGame(null), randomGame("2026-11-19")]);  // 新玩家
fakeNow = RealDate.parse("2026-11-20T00:07:00Z");
await cron(env);
check(summaryOf(db) === (await reference()), "第二天 0 点：增量更新以后出的汇总和从头建的一字不差");
check(!db.rows("SELECT 1 FROM summary_days WHERE day NOT IN (SELECT DISTINCT coalesce(day, '') FROM matches)").length,
      "没有对不上 matches 的日子");

// ---------- 模式：排位、匹配、外卡照原样，其余的（没认出的 null、other、不认识的值）都算"其他"（2026-11-28 用户定的）----------
const modeBody = JSON.parse(await (await worker.fetch(new Request("https://stats.test/v1/summary"), env, {})).text());
const bySlice = modeBody.slices;
const groupOf = (g) => (["ranked", "pubs", "wildcard"].includes(g.mode) ? g.mode : "other");
const allGames = [...games.values()];
for (const m of ["ranked", "pubs", "wildcard", "other"]) {
  const want = allGames.filter(([, g]) => groupOf(g) === m).length;
  check(want > 0 && bySlice[`all.${m}.all`]?.matches === want, `${m} 那一份的局数对（${bySlice[`all.${m}.all`]?.matches} / ${want}）`);
}
const nullGames = allGames.filter(([, g]) => g.mode === null || g.mode === undefined).length;
const otherGames = allGames.filter(([, g]) => g.mode === "other").length;
check(nullGames > 0 && otherGames > 0, `造的局里有没认出模式的（${nullGames} 局）和 other（${otherGames} 局），都算进"其他"`);
check(["ranked", "pubs", "wildcard", "other"].reduce((n, m) => n + bySlice[`all.${m}.all`].matches, 0) === allGames.length,
      "四份加起来等于总局数（没认出模式的局不再算进匹配）");
check(!("all.wildcard.diamond" in bySlice) && !("all.other.low" in bySlice) && !("all.pubs.master" in bySlice),
      "只有排位分段位");
check(!Object.keys(bySlice).some((key) => ["all", "br", "unknown"].includes(key.split(".")[1])), "没有全部模式、大逃杀、未知这几份");
check(Object.keys(bySlice).length === 21, `一共 21 份（3 个范围 × (排位 4 档 + 匹配、外卡、其他)）：${Object.keys(bySlice).length}`);
const since = (from) => allGames.filter(([, g]) => Boolean(g.day) && g.day >= from && groupOf(g) === "wildcard").length;
check(bySlice["7d.wildcard.all"]?.matches === since(modeBody.recent_from)
      && bySlice["season.wildcard.all"]?.matches === since(modeBody.season_from), "近 7 天、本赛季也按各自的起始日期分出外卡");

// ---------- /v1/delete：只重建这个编号打过的那几天，中间结果里不留它 ----------
const gone = ids[3];
const goneDays = db.rows("SELECT DISTINCT day FROM summary_pairs WHERE id = ?", gone).length;
await worker.fetch(new Request("https://stats.test/v1/delete", { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ id: gone }) }), env, {});
for (const key of [...games.keys()]) if (key.startsWith(gone)) games.delete(key);
check(!db.rows("SELECT 1 FROM summary_pairs WHERE id = ?", gone).length, "删除时马上从 summary_pairs 删掉这个编号");
fakeNow = RealDate.parse("2026-11-20T01:07:00Z");
runs = 0;
do {
  await cron(env);
  runs += 1;
  fakeNow += 3600 * 1000;
} while (state(db).todo.length && runs < 10);
check(runs === Math.ceil(goneDays / 4), `只重建这个编号打过的 ${goneDays} 天（${runs} 次）`);
check(!db.rows("SELECT 1 FROM summary_days WHERE instr(body, ?) > 0", gone).length && !db.rows("SELECT 1 FROM summary WHERE name = 'v1_dirty'").length,
      "各天的部分和里也没有这个编号了，删除标记清掉了");
db.db.prepare("DELETE FROM summary WHERE name = 'v1'").run();  // 让下一次 GET 现出一次
const after = JSON.stringify({ ...JSON.parse(await (await worker.fetch(new Request("https://stats.test/v1/summary"), env, {})).text()), made_at: null });
check(after === (await reference()), "删除以后的汇总和从头建的一字不差");

// ---------- 核对：某天的部分和被改错，UTC 12 点以后那一次发现并换掉 ----------
const day = "2026-11-12";
const body = JSON.parse(db.rows("SELECT body FROM summary_days WHERE day = ?", day)[0].body);
const someone = Object.keys(body.p)[0];
Object.values(body.p[someone])[0].s[1] += 2;
db.db.prepare("UPDATE summary_days SET body = ? WHERE day = ?").run(JSON.stringify(body), day);
const s = state(db);
db.db.prepare("UPDATE summary SET body = ? WHERE name = 'v1_days'").run(JSON.stringify({ ...s, checked: "2026-11-08", verified: "" }));
fakeNow = RealDate.parse("2026-11-20T11:07:00Z");
await cron(env);
check(state(db).fixed === 0, "UTC 12 点以前不核对");
fakeNow = RealDate.parse("2026-11-20T12:07:00Z");
await cron(env);
check(state(db).fixed === 1 && state(db).checked === day, `12 点以后核对了 ${day}，发现不对、换掉了（fixed = 1）`);
await cron(env);
check(state(db).checked === day, "同一天只核对一次");
db.db.prepare("DELETE FROM summary WHERE name = 'v1'").run();
const fixed = JSON.stringify({ ...JSON.parse(await (await worker.fetch(new Request("https://stats.test/v1/summary"), env, {})).text()), made_at: null });
check(fixed === (await reference()), "换掉以后的汇总和从头建的一字不差");

// ---------- 名单外的传奇、组合、段位不列（2026-12-07 用户定的）----------
// 上报不用登录、编号谁都能编：原来谁发一局假的传奇名（比如一句广告），它就出现在每个玩家「全体玩家」的传奇表里，段位分布同理。
// 现在照样存，汇总里只列名单里的；全是假名字、假段位的局不改动真传奇、组合、段位分布的任何一个数（选用率、选取率的分母也不算它们）
{
  const KNOWN = new Set(Object.values(JSON.parse(readFileSync(new URL("../../config/legends.json", import.meta.url), "utf-8")).legends)
    .map((l) => l.zh));
  const REAL_TIERS = ["菜鸟", "青铜", "白银", "黄金", "白金", "钻石", "大师", "Apex 猎杀者"];
  check(LEGENDS.every((n) => n === null || KNOWN.has(n)) && TIERS.every((t) => t === null || REAL_TIERS.includes(t)),
        "上面造的数据里传奇、段位都在名单里");
  const listed = (body) => Object.values(body.slices).every((s) => s.legends.every((l) => KNOWN.has(l.name))
    && s.combos.every((c) => c.legends.every((n) => KNOWN.has(n))))
    && Object.values(body.tiers).every((t) => Object.keys(t.counts).every((x) => REAL_TIERS.includes(x)));
  // 传奇表、组合（21 份）和段位分布（3 个范围）
  const parts = (body) => JSON.stringify([Object.entries(body.slices).map(([key, s]) => [key, s.legends, s.combos]), body.tiers]);
  const before = JSON.parse(await reference());
  check(Object.values(before.slices).some((s) => s.combos.length) && Object.keys(before.tiers.all.counts).length > 3,
        "加假数据以前：有组合、有好几个段位（下面比的不是空的）");
  const FAKE = ["加QQ群123456领免费外挂", "<img src=x onerror=alert(1)>", "wraith", "1", "寻血犬", "命脉二号"];
  const fakeGame = (legend, mates, tier) => ({ ...randomGame(pick(DAYS.slice(4))), mode: pick(["ranked", "ranked", "pubs", "wildcard"]),
                                               legend, mates, tier });
  const liar = hex(32);
  await send(env, liar, Array.from({ length: 40 }, (_, i) =>
    fakeGame(FAKE[i % 6], [FAKE[(i + 1) % 6], FAKE[(i + 2) % 6]], pick(["diamond", "加群看直播", null]))));
  const stored = db.rows(`SELECT COUNT(*) AS n FROM matches WHERE id = ? AND legend IN (${FAKE.map(() => "?").join(", ")})`,
                         liar, ...FAKE)[0].n;
  check(stored === 40, `假名字的局照样收下、原样存着（${stored} 局）`);
  const faked = JSON.parse(await reference());
  check(listed(faked), "传奇表、组合里没有名单外的名字，段位分布里没有名单外的段位（21 份汇总、3 个范围都看了）");
  check(parts(faked) === parts(before), "全是假名字、假段位的局：真传奇、组合（连选用率、选取率）和段位分布一个数都不变");
  // 一真两假：真传奇照算（服务器分不出谁是乱发的），两个假的和这个组合不列
  await send(env, hex(32), [{ ...fakeGame("罗芭", ["wraith", "加QQ群123456领免费外挂"], "钻石"), mode: "ranked", day: "2026-11-18" }]);
  const mixed = JSON.parse(await reference());
  const games1 = (body) => body.slices["all.ranked.all"].legends.find((l) => l.name === "罗芭")?.n ?? 0;
  check(listed(mixed) && games1(mixed) === games1(faked) + 1,
        `一真两假：罗芭照算（出场 ${games1(faked)} → ${games1(mixed)}），两个假的和这个组合不列`);
}

// ---------- 日活里的画面比例：设置页能选的（Evo 的 game_aspect.CHOICES）都收，不认识的整份回 400 ----------
// 2026-11-30：0.7.6 起设置页能选 5:4、下一版加 21:9，以前服务器只认 auto / 16:9 / 16:10 / 4:3，选了的玩家整份被拒
async function pingWith(aspect) {
  return (await worker.fetch(new Request("https://stats.test/v1/report", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: ids[0], version: "0.7.7", ping: { day: "2026-11-30", aspect } }),
  }), { DB: new FakeD1() }, {})).status;
}
const aspects = {};
for (const a of ["auto", "16:9", "16:10", "4:3", "5:4", "21:9", "32:9"]) aspects[a] = await pingWith(a);
check(Object.entries(aspects).every(([a, code]) => (a === "32:9" ? code === 400 : code === 200)),
      `日活里设置页的画面比例：5:4、21:9 也收，不认识的（32:9）回 400（${JSON.stringify(aspects)}）`);

// ---------- 玩家上报的字符串里有控制字符：2026-12-06 起存进去之前就剥掉 ----------
// 这些字段最后会被 tools/stats_report.py 打到维护者的终端里：一个 ESC 序列就能清屏、改标题，
// 甚至用 OSC52 往剪贴板里写东西；双向控制符还能把表格里的字反过来显示
{
  const env3 = { DB: new FakeD1() };
  const id = hex(32);
  const EVIL = "\x1b[2J\x1b]0;PWNED\x07\u202e";
  const res = await worker.fetch(new Request("https://stats.test/v1/report", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, version: "0.7.7", matches: [{
      k: hex(20), ended_at: "2026-12-06 10:00:00", mode: `${EVIL}ranked`, legend: `${EVIL}恶灵`, tier: `${EVIL}钻石`,
    }] }),
  }), env3, {});
  const row = env3.DB.rows("SELECT legend, tier, mode FROM matches WHERE id = ?", id)[0];
  check(res.status === 200 && row && row.legend === "恶灵" && row.tier === "钻石" && row.mode === "ranked",
        `玩家上报的字符串里的控制字符（ESC、OSC、双向）存之前就剥掉了（${JSON.stringify(row)}）`);
}

// 剥的字符和反馈版同一份清单（feedback.js 的 INVISIBLE，2026-12-07）：C1 控制符（U+009B 是单字节的终端控制码开头）、
// U+2060–U+2064、U+061C（也是改方向的）、字中间的 U+FEFF 也去掉；正常的传奇名、地图、版本号原样存
{
  const env4 = { DB: new FakeD1() };
  const id = hex(32);
  const [k1, k2] = [hex(20), hex(20)];
  const res = await worker.fetch(new Request("https://stats.test/v1/report", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, version: "0.8.4b", matches: [
      { k: k1, day: "2026-12-07", version: "0.8\u009b.4b", mode: "\u061cranked", map: "世界\ufeff尽头",
        legend: "恶\u009b\u0085灵", tier: "钻\u2060\u2061\u2062\u2063\u2064石", mates: ["探\u00ad路者", "\u009d幻象"] },
      { k: k2, day: "2026-12-07", version: "0.8.4b", mode: "ranked", map: "World's Edge", legend: "Mad Maggie",
        tier: "Apex 猎杀者", rp_source: "段位核对", mates: ["探路者", "恶灵"] },
    ] }),
  }), env4, {});
  const got = (k) => env4.DB.rows("SELECT version, mode, map, legend, tier, rp_source, mate1, mate2 FROM matches WHERE k = ?", k)[0];
  const [bad, good] = [got(k1), got(k2)];
  check(res.status === 200 && bad && bad.version === "0.8.4b" && bad.mode === "ranked" && bad.map === "世界尽头"
        && bad.legend === "恶灵" && bad.tier === "钻石" && bad.mate1 === "探路者" && bad.mate2 === "幻象",
        `C1 控制符、U+2060–U+2064、U+061C、字中间的 U+FEFF、软连字符也剥掉了（${JSON.stringify(bad)}）`);
  check(good && good.version === "0.8.4b" && good.mode === "ranked" && good.map === "World's Edge" && good.legend === "Mad Maggie"
        && good.tier === "Apex 猎杀者" && good.rp_source === "段位核对" && good.mate1 === "探路者" && good.mate2 === "恶灵",
        `正常的传奇名、段位、地图、版本号原样存（${JSON.stringify(good)}）`);
}

// ---------- 每天的电脑和使用情况（profile、daily，2026-11-30）：daily 表一人一天一行，各改各的列，不影响汇总 ----------
{
  const env2 = { DB: new FakeD1() };
  const id = hex(32);
  const post = async (body) => {
    const res = await worker.fetch(new Request("https://stats.test/v1/report", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, version: "0.7.7", matches: [], ...body }) }), env2, {});
    return [res.status, await res.json()];
  };
  const row = (day) => env2.DB.rows("SELECT * FROM daily WHERE id = ? AND day = ?", id, day)[0];
  const prof = { gpu: "NVIDIA GeForce RTX 4060", cpu: "AMD Ryzen 7 7800X3D", ram_gb: 32, refresh: 165, laptop: false, lang: "zh-CN",
                 tz: 480, recording: true, rec_strategy: "evo", paiquan: null, autostart: true, source: "bilibili" };
  const ping = { day: "2026-11-30", screen: "2560x1440", game_res: "2560x1440", game_mode: "fullscreen", aspect: "auto" };
  let [status, got] = await post({ ping, profile: prof });
  let r = row("2026-11-30");
  check(status === 200 && got.daily === 0 && r && r.gpu === prof.gpu && r.ram_gb === 32 && r.laptop === 0 && r.recording === 1
        && r.paiquan === null && r.source === "bilibili" && r.pages === null && r.profile_at,
        "日活带 profile：写进 daily 那一天的一行（布尔存 0 / 1，没有的是空的）");
  [status, got] = await post({ ping: { ...ping, day: "2026-12-01" }, profile: { ...prof, refresh: 240 }, daily: [
    { day: "2026-11-30", pages: { overview: [600, 3], esports_watch: [1200, 1] }, live: { douyu: 900, bilibili: 300 },
      jump: { huya: 2 }, hours: { 21: 3, 22: 1 } },
    { day: "2026-11-29", pages: {}, live: {}, jump: {}, hours: { 9: 1 } }] });
  r = row("2026-11-30");
  check(status === 200 && got.daily === 2 && got.rejected === 0, `第二天：收下 2 天的使用情况，回答里写着 daily（${JSON.stringify(got)}）`);
  check(r.gpu === prof.gpu && r.refresh === 165 && JSON.parse(r.pages).overview[0] === 600 && JSON.parse(r.live).douyu === 900
        && JSON.parse(r.hours)["21"] === 3 && JSON.parse(r.jump).huya === 2,
        "使用情况写进那一天的那一行，只改那几列（那天的 profile 不变）");
  check(row("2026-11-29").pages === null && row("2026-11-29").gpu === null && JSON.parse(row("2026-11-29").hours)["9"] === 1,
        "那天没有日活的行也建起来，空的项存空");
  check(row("2026-12-01").refresh === 240, "新的一天的 profile 另起一行");
  await post({ ping: { ...ping, day: "2026-11-30" }, profile: { ...prof, source: null } });
  check(row("2026-11-30").pages !== null && row("2026-11-30").source === null, "同一天再发 profile：只改 profile 那几列，使用情况还在");
  [status, got] = await post({ ping: { ...ping, day: "2026-12-02" }, profile: { ...prof, ram_gb: "32", source: "微博" },
    daily: [{ day: "2026-12-01", pages: { "Bad Page": [1, 1] } }, { day: "2026-12-01x" }, { day: "2026-11-28", live: { douyu: 99999 } },
            { day: "2026-11-27", pages: { stats: [10] } }, { day: "2026-11-26", hours: { 24: 1 } }, { day: "2026-11-25", live: { twitch: 60 } }] });
  check(status === 200 && got.daily === 1 && got.rejected === 6 && !row("2026-12-02")?.gpu
        && env2.DB.rows("SELECT 1 FROM pings WHERE id = ? AND day = '2026-12-02'", id).length === 1,
        `格式不对的 profile、每一天各自不存，日活和对的那天照收（${JSON.stringify(got)}）`);
  [status, got] = await post({ ping: { ...ping, day: "2026-11-21" }, daily: [
    { day: "2026-11-20", pages: { overview: [60, 1] }, promo: { acc_2612: [40, 2, 12, 1, 1] } },
    { day: "2026-11-24", promo: { "Bad-Id": [1, 0, 0, 0, 0] } }, { day: "2026-11-23", promo: { acc: [1, 0, 0] } },
    { day: "2026-11-22", promo: { acc: [-1, 0, 0, 0, 0] } }] });
  check(status === 200 && got.daily === 1 && got.rejected === 3 && JSON.parse(row("2026-11-20").promo).acc_2612[0] === 40
        && JSON.parse(row("2026-11-20").promo).acc_2612[4] === 1 && row("2026-11-30").promo === null,
        `赞助位的计数（promo，2026-12-03）：写进那天的 promo 列；编号、个数、负数不对的那天不存（${JSON.stringify(got)}）`);
  [status, got] = await post({ daily: Array.from({ length: 32 }, (_, i) => ({ day: `2026-10-${String(i % 28 + 1).padStart(2, "0")}` })) });
  check(status === 400, "一次超过 31 天：整份格式不对（400）");
  [status] = await post({ profile: prof });
  check(status === 200 && !row("2026-12-03"), "没有日活只有 profile：不存（不知道算哪一天）");
  [status, got] = await post({ ping: { ...ping, day: "2026-12-03" } });
  check(status === 200 && got.daily === 0 && !row("2026-12-03"), "老版本的 Evo（没有 profile、daily）照旧收下，不建 daily 的行");
  await worker.fetch(new Request("https://stats.test/v1/delete", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id }) }), env2, {});
  check(!env2.DB.rows("SELECT 1 FROM daily WHERE id = ?", id).length, "/v1/delete 也删掉 daily 里这个编号的");
}

// ---------- /v1/report、/v1/delete 按 IP 限速（REPORT_LIMITER，2026-12-04 安全修复）：IPv6 按 /64 算 ----------
{
  const counts = new Map();
  const limiter = { async limit({ key }) { counts.set(key, (counts.get(key) ?? 0) + 1); return { success: counts.get(key) <= 30 }; } };
  const env3 = { DB: new FakeD1(), REPORT_LIMITER: limiter };
  const hit = (path, ip, id = "c".repeat(32)) => worker.fetch(new Request(`https://stats.test${path}`, {
    method: "POST", headers: { "Content-Type": "application/json", "CF-Connecting-IP": ip },
    body: JSON.stringify({ id, version: "0.8.1", matches: [] }) }), env3, {});
  const statuses = [];
  for (let i = 1; i <= 30; i += 1) {
    statuses.push((await hit("/v1/report", `2408:8207:1:2::${i.toString(16)}`, i.toString(16).padStart(32, "0"))).status);
  }
  const over = await hit("/v1/report", "2408:8207:1:2:ffff::1");
  check(statuses.every((s) => s === 200) && over.status === 429 && (await over.json()).error === "too many",
        "同一段 IPv6（/64）换着地址、换着编号发：一分钟第 31 次 429（换编号绕不过去）");
  check((await hit("/v1/delete", "2408:8207:1:2::99")).status === 429, "/v1/delete 也算在里面");
  check((await hit("/v1/report", "2408:8207:1:3::1")).status === 200 && (await hit("/v1/report", "36.112.3.4")).status === 200,
        "另一段 /64、别的 IPv4：不受影响");
}

console.log(failed ? `\n${failed} 项不通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
