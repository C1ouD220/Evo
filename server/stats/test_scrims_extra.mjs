// 薄荷佬的赛事通知、每周总结（scrims_extra.js）的测试：node server/stats/test_scrims_extra.mjs（不用 wrangler、不联网）。
// 只留认识的几项、坏的一行不连累整份；和训练赛积分同一个开关；各自隔多久才再问、带 ETag、取不到留上一次的；
// GET /v1/scrims 顺带赛事通知，GET /v1/scrims/weekly 回每周总结；每分钟的定时任务两份都看。

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker from "./worker.js";
import { UPSTREAM } from "./scrims.js";
import { KINDS, UPSTREAMS, cleanNotices, cleanWeekly, refreshExtra } from "./scrims_extra.js";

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

// 假的网站：按网址回答
const sites = new Map();
const calls = [];
globalThis.fetch = async (url, init = {}) => {
  const where = String(url).split("?")[0];
  calls.push({ where, etag: new Headers(init.headers || {}).get("If-None-Match") });
  const r = sites.get(where) ?? { status: 500, body: "" };
  if (r.throws) throw new Error("连不上");
  return new Response(r.status === 304 ? null : r.body, { status: r.status, headers: r.etag ? { ETag: r.etag } : {} });
};
const callsTo = (url) => calls.filter((c) => c.where === url);

// 和他网站上的文件同样的格式（2026-12-05 线上的样子，缩短了）
const notices = (extra = {}) => ({
  schema_version: "apex.event_notices.v1", generated_at_utc: "2026-12-04T20:25:13+00:00", sources: ["https://eternalesports.club/pro/calendar"],
  events: [
    { id: "eternal-lobby-ETERNAL_301_cb8203", name: "INTL LAN cb8203", type: "scrim", region: "Global", source: "eternalesports",
      source_url: "https://eternalesports.club/lobbies/301/cb8203?tab=scores", scheduled_at_utc: "2026-11-30T15:04:09+00:00",
      last_score_change_at_utc: "2026-11-30T16:56:26+00:00", game_count: 6, status: "ended", status_note: "连续两小时无新比分",
      secret_field: "不该留下" },
    { id: "eternal-calendar-1354", name: "AvB (+CvD)", type: "scrim", region: "Global", source: "eternalesports",
      source_url: "https://eternalesports.club/pro/calendar", scheduled_at_utc: "2026-12-07T15:00:00+00:00",
      last_score_change_at_utc: null, game_count: 0, status: "upcoming", status_note: "赛程已公布，等待比赛比分" },
    { id: "algs-y6-championship-day-1", name: "ALGS Y6 冠军赛 · 第 1 天", type: "official", region: "Global", source: "algs",
      source_url: "javascript:alert(1)", scheduled_at_utc: "2027-01-28T04:00:00+00:00", last_score_change_at_utc: null,
      game_count: 0, status: "upcoming", status_note: "官方赛程，尚未接入实时比分" },
    { id: "bad-status", name: "坏状态", scheduled_at_utc: "2026-12-07T15:00:00+00:00", status: "maybe" },
    { id: "eternal-calendar-1354", name: "重复的编号", scheduled_at_utc: "2026-12-07T15:00:00+00:00", status: "upcoming" },
  ],
  ...extra,
});

const scope = (map, extra = {}) => ({
  map, game_count: 56, team_game_count: 1111, player_game_count: 3328, expected_player_games: 3333, eligible_legend_team_games: 1106,
  teams: [
    { team_id: "2529", name: "Team Liquid", games: 44, total_points: 434, avg_points: 9.86, total_kills: 259, avg_kills: 5.89,
      avg_placement: 8.09, top10_count: 27, top5_count: 17, top3_count: 12, wins_count: 5, top10_rate: 0.6136, top5_rate: 0.3864,
      top3_rate: 0.2727, wins_rate: 0.1136, secret_field: "不该留下" },
    { team_id: "1", name: "", games: 3 },
  ],
  players: [{ player_id: "p_89e0cc25b4990c", name: "kaydnw1", team_name: "5STAR", teams_played: 1, games: 55, total_damage: 70526,
              total_kills: 58, total_assists: 34, total_knocks: 98, avg_damage: 1282.29, avg_kills: 1.05, avg_assists: 0.62, avg_knocks: 1.78 }],
  legends: [{ legend: "pathfinder", picks: 589, pick_rate: 0.5325, player_count: 66, team_count: 31 },
            { legend: "wattson", picks: 431, pick_rate: 7, player_count: 51, team_count: 31 }],
  ...extra,
});
const weekly = (extra = {}) => ({
  schema_version: "apex.weekly_summary.eternal.v1", generated_at_utc: "2026-12-04T18:20:17+00:00", timezone: "Asia/Shanghai",
  source: "eternalesports", match_type: "scrim", minimum_games: { all: 6, map: 3 },
  weeks: [
    { week_start: "2026-11-30", week_end_exclusive: "2026-12-07", status: "in_progress",
      regions: [{ region: "Global", scopes: [scope("all"), scope("E-District", { game_count: 17 })] }] },
    { week_start: "2026-11-23", week_end_exclusive: "2026-11-30", status: "complete",
      regions: [{ region: "Global", scopes: [scope("all", { game_count: 24 })] }] },
    { week_start: "上周", regions: [] },
  ],
  ...extra,
});

// ---------- 赛事通知：只留认识的 ----------
const n = cleanNotices(notices());
check(n && n.events.length === 3 && n.generated_at_utc === "2026-12-04T20:25:13+00:00", "赛事通知读得出；状态不认识、编号重复的那条不要");
check(n.events[0].status === "ended" && n.events[0].game_count === 6 && n.events[1].status === "upcoming"
      && n.events[1].scheduled_at_utc === "2026-12-07T15:00:00+00:00", "状态、局数、开始时间照原样");
check(!JSON.stringify(n).includes("不该留下") && n.events[2].source_url === null && n.events[0].source_url.startsWith("https://"),
      "不认识的项不留；来源网址只要 https 的");
check(cleanNotices(notices({ schema_version: "apex.event_notices.v2" })) === null && cleanNotices(null) === null
      && cleanNotices(notices({ events: "x" })) === null, "格式大版本变了、不是对象、events 不是列表：不收");

// ---------- 每周总结：只留认识的 ----------
const w = cleanWeekly(weekly());
check(w && w.weeks.length === 2 && w.minimum_games.all === 6 && w.minimum_games.map === 3 && w.timezone === "Asia/Shanghai",
      "每周总结读得出两周（不像样的那周不要）、上榜要几局");
const all = w.weeks[0].regions[0].scopes[0];
check(w.weeks[0].status === "in_progress" && w.weeks[0].regions[0].scopes.length === 2 && all.map === "all" && all.game_count === 56,
      "周的状态、每张图一份、统计了几局");
check(all.teams.length === 1 && all.teams[0].name === "Team Liquid" && all.teams[0].avg_points === 9.86
      && all.teams[0].wins_rate === 0.1136 && all.teams[0].avg_placement === 8.09, "队伍：没名字的不要，场均、比率照原样");
check(all.players[0].team_name === "5STAR" && all.players[0].avg_damage === 1282.29 && all.legends[0].pick_rate === 0.5325,
      "选手的队伍、场均伤害，英雄出场率照原样");
check(all.legends[1].pick_rate === null && !JSON.stringify(w).includes("不该留下"), "比率大于 1 写 null；不认识的项不留");
check(cleanWeekly(weekly({ schema_version: "apex.weekly_summary.eternal.v2" })) === null
      && cleanWeekly(weekly({ weeks: [] })) === null, "格式大版本变了、一周都没有：不收");

// ---------- 开关、取、存、回答 ----------
const env = { DB: new FakeD1(), SCRIMS: "on" };
const T0 = Date.parse("2026-12-05T10:00:00Z") / 1000;
const getJson = async (path, e = env) => {
  const r = await worker.fetch(new Request(`https://stats.evotracker.cn${path}`), e, {});
  return { status: r.status, body: await r.json(), cache: r.headers.get("Cache-Control") };
};
check(await refreshExtra({ DB: env.DB, SCRIMS: "off" }, "notices", T0) === false
      && await refreshExtra({ DB: env.DB }, "weekly", T0) === false && calls.length === 0, "开关关着：两份都不去取");
check((await getJson("/v1/scrims/weekly", { DB: env.DB })).body.off === true, "开关关着：每周总结回 off");
check((await getJson("/v1/scrims/weekly")).status === 503, "开着、还没取到过：每周总结回 503");

sites.set(UPSTREAMS.notices, { status: 200, body: JSON.stringify(notices()), etag: '"n1"' });
sites.set(UPSTREAMS.weekly, { status: 200, body: JSON.stringify(weekly()), etag: '"w1"' });
check(await refreshExtra(env, "notices", T0) === true && await refreshExtra(env, "weekly", T0) === true
      && callsTo(UPSTREAMS.notices).length === 1 && callsTo(UPSTREAMS.weekly).length === 1, "第一次：两份各取一次");
let got = await getJson("/v1/scrims/weekly");
check(got.status === 200 && got.cache === "no-store" && got.body.feed.weeks.length === 2 && got.body.ok_at === T0
      && Number.isInteger(got.body.now), "每周总结：回整理过的、最后一次问成功的时间，不缓存");

// 积分还没取到过：GET /v1/scrims 照旧 503；取到了，回答里顺带赛事通知
check((await getJson("/v1/scrims")).status === 503, "训练赛积分还没取到过：/v1/scrims 照旧 503（有赛事通知也一样）");
sites.set(UPSTREAM, { status: 200, body: JSON.stringify({ schema_version: "apex.weekly_pulse.eternal_live.v1", events: [{
  event_id: "ETERNAL_301_cb8203", event_name: "INTL LAN cb8203", standings: [{ team_id: "1", team_name: "A", rank: 1 }], games: [] }] }) });
const { refreshScrims } = await import("./scrims.js");
await refreshScrims(env, T0);
got = await getJson("/v1/scrims");
check(got.body.feed.events.length === 1 && got.body.notices.feed.events.length === 3 && got.body.notices.ok_at === T0,
      "/v1/scrims 的回答里顺带赛事通知和它最后一次问成功的时间");
const env2 = { DB: new FakeD1(), SCRIMS: "on" };
await refreshScrims(env2, T0);
check((await getJson("/v1/scrims", env2)).body.notices === null, "赛事通知还没取到过：notices 是 null，积分照常");

check(await refreshExtra(env, "notices", T0 + KINDS.notices.recheck - 10) === false
      && await refreshExtra(env, "weekly", T0 + KINDS.weekly.recheck - 10) === false, "没到时间：不再问（赛事通知 3 分钟、每周总结 5 分钟）");
sites.set(UPSTREAMS.weekly, { status: 304, etag: '"w1"' });
check(await refreshExtra(env, "weekly", T0 + KINDS.weekly.recheck) === true && callsTo(UPSTREAMS.weekly).at(-1).etag === '"w1"',
      "到了时间：带上次的 ETag 再问");
got = await getJson("/v1/scrims/weekly");
check(got.body.ok_at === T0 + KINDS.weekly.recheck && got.body.feed.weeks.length === 2, "回 304：留着原来的，记下问成功了");

const before = JSON.stringify((await getJson("/v1/scrims")).body.notices.feed);
let t = T0 + KINDS.notices.recheck;
for (const [what, reply] of [["回 500", { status: 500, body: "" }], ["不是 JSON", { status: 200, body: "<html>" }],
                              ["格式版本不对", { status: 200, body: JSON.stringify(notices({ schema_version: "other" })) }],
                              ["连不上", { throws: true }]]) {
  sites.set(UPSTREAMS.notices, reply);
  await refreshExtra(env, "notices", t);
  got = await getJson("/v1/scrims");
  check(JSON.stringify(got.body.notices.feed) === before && got.body.notices.ok_at === T0, `赛事通知${what}：留着上一次的`);
  t += KINDS.notices.recheck;
}

// ---------- 定时任务 ----------
calls.length = 0;
const env3 = { DB: new FakeD1(), SCRIMS: "on", ALS_API_KEY: "test-key" };
sites.set(UPSTREAMS.notices, { status: 200, body: JSON.stringify(notices()) });
sites.set(UPSTREAMS.weekly, { status: 200, body: JSON.stringify(weekly()) });
const waits = [];
await worker.scheduled({ cron: "* * * * *" }, env3, { waitUntil: (p) => waits.push(p) });
await Promise.all(waits);
check(callsTo(UPSTREAMS.notices).length === 1 && callsTo(UPSTREAMS.weekly).length === 1 && callsTo(UPSTREAM).length === 1,
      "每分钟的定时任务：训练赛积分、赛事通知、每周总结都看了");
check((await getJson("/v1/scrims/weekly", env3)).body.feed?.weeks?.length === 2, "别的上游出错：不耽误每周总结");

console.log(failed ? `\n${failed} 项没通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
