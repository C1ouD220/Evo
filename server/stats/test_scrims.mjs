// 统计服务器训练赛积分（GET /v1/scrims，scrims.js）的测试：node server/stats/test_scrims.mjs（不用 wrangler、不联网）。
// 用 Node 自带的 SQLite 当 D1（建表用 schema.sql），假的薄荷佬网站：开关关着不取、回 off；第一次取到只留认识的几项；
// 3 分钟内不再问；再问时带上次的 ETag，回 304 只记"问成功了"；回 500、不是 JSON、格式版本不对、连不上时留着上一次的、
// 只更新 checked；还没取到过回 503；每分钟的定时任务同时看地图轮换、猎杀线、训练赛积分（一个出错不耽误别的）。
// 12-05 起：每局每队的选手留着；放不进 D1 一行时从最旧的一场起去掉选手明细；存着的是旧版 clean 整理的（没有 cv 或不是
// CLEAN_VERSION）时不带 ETag、重新下载。赛事通知、每周总结见 test_scrims_extra.mjs

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.js";
import { CLEAN_VERSION, MAX_STORED, RECHECK, UPSTREAM, bytes, clean, refreshScrims } from "./scrims.js";

const schema = readFileSync(new URL("./schema.sql", import.meta.url), "utf-8");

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
}

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

// 假的网站：按网址回答；calls 记下去过哪些地址和带的 If-None-Match
let site = { status: 200, body: "", etag: null };
let otherReply = { status: 500, body: "" };
const calls = [];
globalThis.fetch = async (url, init = {}) => {
  const where = String(url).split("?")[0];
  const headers = new Headers(init.headers || {});
  calls.push({ where, etag: headers.get("If-None-Match"), agent: headers.get("User-Agent") });
  const r = where === UPSTREAM ? site : otherReply;
  if (r.throws) throw new Error("连不上");
  return new Response(r.status === 304 ? null : r.body, { status: r.status, headers: r.etag ? { ETag: r.etag } : {} });
};
const scrimCalls = () => calls.filter((c) => c.where === UPSTREAM);

// 和他网站上的文件同样的格式（2026-12-01 共享仓库里的样子，缩短了）
const feed = (extra = {}) => ({
  schema_version: "apex.weekly_pulse.eternal_live.v1",
  generated_at_utc: "2026-11-30T16:42:44+00:00",
  source_listing_url: "https://eternalesports.club/pro",
  team_id_namespace: "eternalesports",
  event_count: 1,
  game_count: 2,
  secret_field: "不该留下",
  events: [{
    event_id: "ETERNAL_301_cb8203", event_name: "INTL LAN cb8203", source: "eternalesports",
    source_url: "https://eternalesports.club/lobbies/301/cb8203?tab=scores", region: "PLAYOFFS", game_count: 2,
    last_game_started_at_utc: "2026-11-30T15:40:00+00:00",
    standings: [
      { team_id: "6468", team_name: "White Grim Reaper", rank: 1, total_points: 30, total_kills: 15, games: 2, extra: 1 },
      { team_id: "77", team_name: "Team Liquid", rank: 2, total_points: 22, total_kills: 11, games: 2 },
    ],
    games: [
      { game_id: "g1", game_number: 1, started_at_utc: "2026-11-30T15:07:58+00:00", map: "World's Edge", team_count: 20,
        results: [{ team_id: "6468", team_name: "White Grim Reaper", placement: 1, points: 25, kills: 13 },
                  { team_id: "77", team_name: "Team Liquid", placement: 6, points: 9, kills: 4 }] },
      { game_id: "g2", game_number: 2, started_at_utc: "2026-11-30T15:40:00+00:00", map: "E-District", team_count: 20,
        results: [{ team_id: "6468", team_name: "White Grim Reaper", placement: 9, points: 5, kills: 2 },
                  { team_id: "77", team_name: "Team Liquid", placement: 1, points: 13, kills: 7 }] },
    ],
  }],
  ...extra,
});

// ---------- 只留认识的几项 ----------
const c = clean(feed());
check(c && c.events.length === 1 && c.events[0].standings.length === 2 && c.events[0].games.length === 2, "他的文件读得出赛事、积分榜、每一局");
check(c.schema_version === "apex.weekly_pulse.eternal_live.v1" && c.generated_at_utc === "2026-11-30T16:42:44+00:00"
      && c.source_listing_url === "https://eternalesports.club/pro", "格式版本、生成时间、来源照他的要求留着");
check(!JSON.stringify(c).includes("不该留下") && !("extra" in c.events[0].standings[0]) && !("game_id" in c.events[0].games[0]),
      "不认识的项不留");
check(c.events[0].games[1].results[1].placement === 1 && c.events[0].games[1].map === "E-District", "每一局的名次、地图照原样");
const withPlayers = feed();
withPlayers.events[0].games[0].results[0].players = [
  { player_id: "p_1", player_name: "Player A", legend: "wraith", kills: 5, damage: 1200, assists: 2, knocks: 6,
    survival_time_seconds: 1083, secret_field: "不该留下" },
  { player_id: "p_2", player_name: "", legend: "lifeline", kills: 1 },
  { player_id: "p_3", player_name: "Player C", legend: "x".repeat(99), kills: "很多", damage: -5 },
];
const cp = clean(withPlayers);
const ps = cp.events[0].games[0].results[0].players;
check(ps.length === 2 && ps[0].legend === "wraith" && ps[0].kills === 5 && ps[0].damage === 1200 && ps[0].assists === 2
      && ps[0].knocks === 6 && ps[0].survival_time_seconds === 1083, "每局的选手：英雄、击杀、伤害、助攻、击倒、存活时间都留着");
check(!JSON.stringify(cp).includes("不该留下") && ps[1].kills === null && ps[1].damage === null && ps[1].legend.length === 40,
      "选手：没名字的不要、数字不像样写 null、太长截短、不认识的项不留");
check(!("players" in cp.events[0].games[0].results[1]), "没有选手的队：没有 players 这一项");
check(clean(feed({ schema_version: "apex.weekly_pulse.eternal_live.v2" })) === null, "格式大版本变了：先不收");
check(clean(feed({ events: [] })) === null && clean(null) === null && clean("x") === null, "没有赛事、不是对象：不收");
const weird = feed();
weird.events[0].standings[0].total_points = "很多";
weird.events[0].standings[1].team_name = "x".repeat(500);
weird.events[0].games[0].started_at_utc = "昨天";
const w = clean(weird);
check(w.events[0].standings[0].total_points === null && w.events[0].standings[1].team_name.length === 80
      && w.events[0].games[0].started_at_utc === null, "数字不是数字写 null、名字太长截短、时间不像样写 null");

// ---------- 开关 ----------
const env = { DB: new FakeD1(), SCRIMS: "on" };
const T0 = Date.parse("2026-12-01T10:00:00Z") / 1000;
const get = async (e = env) => {
  const r = await worker.fetch(new Request("https://stats.evotracker.cn/v1/scrims"), e, {});
  return { status: r.status, body: await r.json(), cache: r.headers.get("Cache-Control") };
};
check(await refreshScrims({ DB: env.DB, SCRIMS: "off" }, T0) === false && calls.length === 0, "开关关着：不去他那里");
let got = await get({ DB: env.DB });
check(got.status === 200 && got.body.off === true && !("feed" in got.body), "开关没开（没设、off）：GET 回 off，不给数据");

// ---------- 取和存 ----------
check((await get()).status === 503, "开着、还没取到过：GET 回 503");
site = { status: 200, body: JSON.stringify(feed()), etag: '"abc"' };
check(await refreshScrims(env, T0) === true && scrimCalls().length === 1, "第一次：去他那里取");
check(scrimCalls()[0].etag === null && scrimCalls()[0].agent.startsWith("EvoTracker"), "第一次不带 ETag；User-Agent 写的是 Evo，不带别的");
got = await get();
check(got.status === 200 && got.cache === "no-store" && got.body.v === 1, "GET 回 200、不缓存");
check(got.body.feed.events[0].event_id === "ETERNAL_301_cb8203" && !JSON.stringify(got.body).includes("不该留下"), "回的是整理过的文件");
check(got.body.ok_at === T0 && got.body.checked === T0 && Number.isInteger(got.body.now), "回答里有最后一次问成功、最后一次去问的时间");

check(await refreshScrims(env, T0 + RECHECK - 10) === false && scrimCalls().length === 1, "3 分钟内：不再问");
site = { status: 304, etag: '"abc"' };
check(await refreshScrims(env, T0 + RECHECK) === true && scrimCalls().at(-1).etag === '"abc"', "到了 3 分钟：带上次的 ETag 再问");
got = await get();
check(got.body.ok_at === T0 + RECHECK && got.body.feed.events.length === 1, "回 304：留着原来的，记下问成功了");

const newer = feed({ generated_at_utc: "2026-11-30T17:10:00+00:00" });
newer.events[0].standings[0].total_points = 41;
site = { status: 200, body: JSON.stringify(newer), etag: '"def"' };
await refreshScrims(env, T0 + RECHECK * 2);
got = await get();
check(got.body.feed.generated_at_utc === "2026-11-30T17:10:00+00:00" && got.body.feed.events[0].standings[0].total_points === 41,
      "文件变了：换成新的");
site = { status: 304, etag: '"def"' };
await refreshScrims(env, T0 + RECHECK * 3);
check(scrimCalls().at(-1).etag === '"def"', "下次问带的是新的 ETag");

const before = JSON.stringify((await get()).body.feed);
let t = T0 + RECHECK * 4;
for (const [what, reply] of [["回 500", { status: 500, body: "" }], ["不是 JSON", { status: 200, body: "<html>" }],
                              ["格式版本不对", { status: 200, body: JSON.stringify(feed({ schema_version: "other" })) }],
                              ["连不上", { throws: true }]]) {
  site = reply;
  const n = scrimCalls().length;
  check(await refreshScrims(env, t) === true && scrimCalls().length === n + 1, `${what}：去问了`);
  got = await get();
  check(JSON.stringify(got.body.feed) === before && got.body.ok_at === T0 + RECHECK * 3 && got.body.checked === t,
        `${what}：留着上一次的，"问成功"的时间不动（Evo 据此写更新异常）`);
  t += RECHECK;
}

// ---------- 放不进 D1 的一行 ----------
// 两场，每场 30 局 × 40 队 × 4 人、名字都是最长的：一场约 1.4 MB，两场放不下，去掉旧那场的选手就放得下
const longPlayer = (i) => ({ player_id: `p_${i}`.padEnd(40, "x"), player_name: `N${i}`.padEnd(80, "n"), legend: "l".repeat(40),
                             kills: 9, damage: 9999, assists: 9, knocks: 9, survival_time_seconds: 1000 });
const bigEvent = (id, last) => ({
  event_id: id, event_name: id, last_game_started_at_utc: last,
  standings: [{ team_id: "1", team_name: "A", rank: 1, total_points: 1, total_kills: 1, games: 30 }],
  games: Array.from({ length: 30 }, (_, g) => ({ game_number: g + 1, map: "E-District", results: Array.from({ length: 40 }, (_, k) => (
    { team_id: String(k), team_name: `T${k}`, placement: k + 1, points: 1, kills: 1, players: [1, 2, 3, 4].map(longPlayer) })) })),
});
const big = feed({ events: [bigEvent("NEW", "2026-12-01T15:00:00+00:00"), bigEvent("OLD", "2026-11-20T15:00:00+00:00")] });
check(bytes(clean(big)) > MAX_STORED, "（准备）两场整理后放不进 D1 的一行");
const envBig = { DB: new FakeD1(), SCRIMS: "on" };
site = { status: 200, body: JSON.stringify(big), etag: '"big"' };
await refreshScrims(envBig, T0);
got = await get(envBig);
const hasPlayers = (e) => e.games.every((g) => g.results.every((r) => Array.isArray(r.players) && r.players.length === 4));
const [newEvent, oldEvent] = got.body.feed.events;
check(newEvent.event_id === "NEW" && hasPlayers(newEvent), "放不下：最新的一场选手明细照留");
check(oldEvent.event_id === "OLD" && oldEvent.games.every((g) => g.results.every((r) => !("players" in r) && r.placement !== null)),
      "放不下：最旧的一场去掉选手明细，名次、积分照留");

// ---------- 旧版 clean 整理的 ----------
// 12-05 部署时遇到的：存着的是旧代码整理的（没有 cv、没有选手），他的文件没变（ETag 一样）。不带 ETag 重新下载，换成带选手的
const envOld = { DB: new FakeD1(), SCRIMS: "on" };
const oldFeed = clean(feed());
for (const e of oldFeed.events) for (const g of e.games) for (const r of g.results) delete r.players;
await envOld.DB.prepare("INSERT INTO summary (name, body, made_at, data_at) VALUES (?, ?, ?, ?)")
  .bind("scrims_v1", JSON.stringify({ v: 1, feed: oldFeed, etag: '"same"', checked: T0 - 3600, ok_at: T0 - 3600 }), "x", null).run();
site = { status: 200, body: JSON.stringify(withPlayers), etag: '"same"' };
const nOld = scrimCalls().length;
await refreshScrims(envOld, T0);
got = await get(envOld);
const players = got.body.feed.events[0].games.flatMap((g) => g.results).filter((r) => r.players?.length).length;
check(scrimCalls().length === nOld + 1 && scrimCalls().at(-1).etag === null && players > 0,
      "存着的是旧版整理的（没有 cv）：不带 ETag 重新下载，换成带选手的");
const saved = JSON.parse((await envOld.DB.prepare("SELECT body FROM summary WHERE name = ?").bind("scrims_v1").first()).body);
check(saved.cv === CLEAN_VERSION && saved.etag === '"same"', "存的时候记下是哪一版整理的");
site = { status: 304, etag: '"same"' };
await refreshScrims(envOld, T0 + RECHECK);
check(scrimCalls().at(-1).etag === '"same"' && (await get(envOld)).body.feed.events.length === 1, "是这一版整理的：照常带 ETag");
site = { status: 500, body: "" };
const envFail = { DB: new FakeD1(), SCRIMS: "on" };
await envFail.DB.prepare("INSERT INTO summary (name, body, made_at, data_at) VALUES (?, ?, ?, ?)")
  .bind("scrims_v1", JSON.stringify({ v: 1, feed: oldFeed, etag: '"same"', checked: T0 - 3600, ok_at: T0 - 3600 }), "x", null).run();
await refreshScrims(envFail, T0);
const failSaved = JSON.parse((await envFail.DB.prepare("SELECT body FROM summary WHERE name = ?").bind("scrims_v1").first()).body);
check(failSaved.cv === null && failSaved.feed.events.length === 1, "重新下载没成功：留着旧的，也不记成这一版（下次再试）");

// ---------- 定时任务 ----------
calls.length = 0;
site = { status: 200, body: JSON.stringify(feed()), etag: '"abc"' };
const env2 = { DB: new FakeD1(), SCRIMS: "on", ALS_API_KEY: "test-key" };  // 地图轮换、猎杀线的上游都回 500
const waits = [];
await worker.scheduled({ cron: "* * * * *" }, env2, { waitUntil: (p) => waits.push(p) });
await Promise.all(waits);
check(scrimCalls().length === 1 && calls.length >= 3, "每分钟的定时任务：地图轮换、猎杀线、训练赛积分都看了");
check((await get(env2)).body.feed?.events?.length === 1, "地图轮换、猎杀线出错：不耽误训练赛积分");
calls.length = 0;
waits.length = 0;
await worker.scheduled({ cron: "7 * * * *" }, { ...env2, SCRIMS: "on" }, { waitUntil: (p) => waits.push(p.catch(() => null)) });
await Promise.all(waits);
check(scrimCalls().length === 0, "整点第 7 分钟的汇总任务：不去问训练赛积分");

console.log(failed ? `\n${failed} 项没通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
