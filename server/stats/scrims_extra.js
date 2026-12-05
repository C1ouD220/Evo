// 薄荷佬（APEX DATA TOOLBOX）的另外两份文件（2026-12-05 用户决定做；用户说他全部授权了），和训练赛积分（scrims.js）
// 同一个开关 SCRIMS、同样的取法：每分钟的定时任务看一眼，离上次问超过 recheck 才去他网站问，带上次的 ETag（没变他回 304）；
// 只留认识的几项（clean），存进 summary 表各自一行，body = {v: 1, cv, feed, etag, checked, ok_at}，和 scrims_v1 一样；
// 取不到、格式不对留着上一次的，只更新 checked。改了哪个 clean 就把 KINDS 里它的 version 加 1（存着的不是这一版整理的，
// 下次不带 ETag、重新下载一次，见 scrims.js 的 CLEAN_VERSION）
//
// - notices：event_notices.json，赛事通知：Eternal 训练赛每一场的状态（即将开始 / 进行中 / 已结束；他的规则是两小时没有
//   新比分算结束）、接下来两周的训练赛赛程，ALGS 正赛的赛程。不单独给 Evo：GET /v1/scrims 的回答里顺带（scrims.js），
//   积分页用它写进行中 / 已结束和"下一场"
// - weekly：weekly_summary_eternal.json，Eternal 职业训练赛每周总结（北京时间周一到周日，最近两周）：队伍、选手、英雄三张榜，
//   分全部地图和每张图。GET /v1/scrims/weekly，Evo 电竞页「每周总结」子页用
// 两份都约 12 KB / 325 KB（12-05），离 D1 一行约 2 MB 远；放不下（MAX_STORED）就不收，留着上一次的

import { MAX_STORED, NOTICES_NAME, bytes, enabled, saveRow, stored, text, time, whole } from "./scrims.js";

export const WEEKLY_PATH = "/v1/scrims/weekly";
export const UPSTREAMS = {
  notices: "https://www.bohedata.site/data/event_notices.json",
  weekly: "https://www.bohedata.site/data/weekly_summary_eternal.json",
};
const MAX_SIZE = 4 * 1024 * 1024;  // 他文件的大小上限（字符数）
const DAY = /^\d{4}-\d{2}-\d{2}$/;

const oneOf = (v, choices) => (choices.includes(v) ? v : null);
const list = (v, max) => (Array.isArray(v) ? v.slice(0, max) : []);
const day = (v) => (typeof v === "string" && DAY.test(v) && Number.isFinite(Date.parse(`${v}T00:00:00Z`)) ? v : null);
// 小数（场均、比率）：不是数、负数、太大写 null
const decimal = (v, high) => (typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= high ? Math.round(v * 10000) / 10000 : null);

// 来源网址只要 https 的、不带账号密码（Evo 不一定显示它；显示时也只用浏览器打开）
function link(v) {
  try {
    const url = new URL(v);
    return url.protocol === "https:" && !url.username && !url.password ? url.href.slice(0, 300) : null;
  } catch (e) {
    return null;
  }
}

// ---------- 赛事通知 ----------
const NOTICES_SCHEMA = /^apex\.event_notices\.v1(\.|$)/;

function notice(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = text(raw.id, 100), name = text(raw.name), start = time(raw.scheduled_at_utc);
  const status = oneOf(raw.status, ["upcoming", "live", "ended", "unverified"]);
  if (id === null || name === null || start === null || status === null) return null;
  return { id, name, type: oneOf(raw.type, ["official", "scrim"]), region: text(raw.region, 40), source: text(raw.source, 40),
           source_url: link(raw.source_url), scheduled_at_utc: start, last_score_change_at_utc: time(raw.last_score_change_at_utc),
           game_count: whole(raw.game_count, 0, 99), status, status_note: text(raw.status_note, 160) };
}

export function cleanNotices(raw) {
  if (!raw || typeof raw !== "object" || typeof raw.schema_version !== "string" || !NOTICES_SCHEMA.test(raw.schema_version)) return null;
  if (!Array.isArray(raw.events)) return null;
  const seen = new Set();
  const events = list(raw.events, 200).map(notice).filter((e) => e && !seen.has(e.id) && seen.add(e.id));
  return { schema_version: raw.schema_version.slice(0, 80), generated_at_utc: time(raw.generated_at_utc), events };
}

// ---------- 每周总结 ----------
const WEEKLY_SCHEMA = /^apex\.weekly_summary\.eternal\.v1(\.|$)/;
const COUNT = 1_000_000;  // 次数、总数的上限
const TEAM_FIELDS = { games: COUNT, total_points: COUNT, total_kills: COUNT, top10_count: COUNT, top5_count: COUNT, top3_count: COUNT,
                      wins_count: COUNT, avg_points: 999, avg_kills: 999, avg_placement: 99,
                      top10_rate: 1, top5_rate: 1, top3_rate: 1, wins_rate: 1 };
const PLAYER_FIELDS = { teams_played: 99, games: COUNT, total_damage: 100 * COUNT, total_kills: COUNT, total_assists: COUNT,
                        total_knocks: COUNT, avg_damage: 99999, avg_kills: 99, avg_assists: 99, avg_knocks: 99 };
const LEGEND_FIELDS = { picks: COUNT, pick_rate: 1, player_count: COUNT, team_count: COUNT };

function numbers(raw, fields) {
  const out = {};
  for (const [key, high] of Object.entries(fields)) out[key] = decimal(raw[key], high);
  return out;
}

function row(raw, idKey, nameKey, fields, extra = {}) {
  if (!raw || typeof raw !== "object") return null;
  const name = text(raw[nameKey], 80);
  if (name === null) return null;
  const out = { [nameKey]: name, ...numbers(raw, fields) };
  if (idKey) out[idKey] = text(String(raw[idKey] ?? ""), 60);
  for (const [key, max] of Object.entries(extra)) out[key] = text(raw[key], max);
  return out;
}

function scope(raw) {
  if (!raw || typeof raw !== "object") return null;
  const map = text(raw.map, 40);
  if (map === null) return null;
  return {
    map, game_count: whole(raw.game_count, 0, 9999), eligible_legend_team_games: whole(raw.eligible_legend_team_games, 0, COUNT),
    teams: list(raw.teams, 100).map((r) => row(r, "team_id", "name", TEAM_FIELDS)).filter(Boolean),
    players: list(raw.players, 400).map((r) => row(r, "player_id", "name", PLAYER_FIELDS, { team_name: 80 })).filter(Boolean),
    legends: list(raw.legends, 60).map((r) => row(r, null, "legend", LEGEND_FIELDS)).filter(Boolean),
  };
}

function week(raw) {
  if (!raw || typeof raw !== "object") return null;
  const start = day(raw.week_start);
  if (start === null) return null;
  const regions = list(raw.regions, 8).map((r) => {
    const name = r && typeof r === "object" ? text(r.region, 40) : null;
    const scopes = name === null ? [] : list(r.scopes, 12).map(scope).filter(Boolean);
    return scopes.length ? { region: name, scopes } : null;
  }).filter(Boolean);
  if (!regions.length) return null;
  return { week_start: start, week_end_exclusive: day(raw.week_end_exclusive),
           status: oneOf(raw.status, ["in_progress", "complete"]), regions };
}

export function cleanWeekly(raw) {
  if (!raw || typeof raw !== "object" || typeof raw.schema_version !== "string" || !WEEKLY_SCHEMA.test(raw.schema_version)) return null;
  const weeks = list(raw.weeks, 4).map(week).filter(Boolean);
  if (!weeks.length) return null;
  const minimum = raw.minimum_games && typeof raw.minimum_games === "object" ? raw.minimum_games : {};
  return { schema_version: raw.schema_version.slice(0, 80), generated_at_utc: time(raw.generated_at_utc),
           timezone: text(raw.timezone, 40), source: text(raw.source, 40), match_type: text(raw.match_type, 20),
           minimum_games: { all: whole(minimum.all, 0, 99), map: whole(minimum.map, 0, 99) }, weeks };
}

// ---------- 取、存、回答 ----------
export const KINDS = {
  notices: { name: NOTICES_NAME, recheck: 3 * 60, clean: cleanNotices, version: 1 },  // 他那边约 2 分钟更新一次比分
  weekly: { name: "scrims_weekly_v1", recheck: 5 * 60, clean: cleanWeekly, version: 1 },
};

// 定时任务每分钟一次（和训练赛积分一起）：开关开着、离上次去问超过 recheck 才去问。返回这次有没有去问
export async function refreshExtra(env, kind, now = Math.floor(Date.now() / 1000)) {
  const cfg = KINDS[kind];
  if (!cfg || !enabled(env)) return false;
  const row = await env.DB.prepare("SELECT body FROM summary WHERE name = ?").bind(cfg.name).first();
  const old = row ? stored(row) : null;
  if (old && Number.isFinite(old.checked) && now - old.checked >= 0 && now - old.checked < cfg.recheck) return false;
  const next = { v: 1, cv: old?.cv ?? null, feed: old?.feed ?? null, etag: old?.etag ?? null, checked: now, ok_at: old?.ok_at ?? null };
  try {
    const headers = { "User-Agent": "EvoTracker (+https://evotracker.cn)", Accept: "application/json" };
    if (next.feed && next.etag && next.cv === cfg.version) headers["If-None-Match"] = next.etag;
    const upstream = await fetch(UPSTREAMS[kind], { headers });
    if (upstream.status === 304 && next.feed) {
      next.ok_at = now;
    } else if (upstream.ok) {
      const raw = await upstream.text();
      const feed = raw.length <= MAX_SIZE ? cfg.clean(JSON.parse(raw)) : null;
      const candidate = feed && { ...next, cv: cfg.version, feed, etag: text(upstream.headers.get("ETag") ?? "", 200), ok_at: now };
      if (candidate && bytes(candidate) <= MAX_STORED) Object.assign(next, candidate);
    }
  } catch (e) {
    // 连不上、不是 JSON：留着上一次的
  }
  await saveRow(env, cfg.name, next, now);
  return true;
}

// GET /v1/scrims/weekly：开关关着 {v: 1, off: true}；还没取到过 503；否则 {v: 1, feed, ok_at, checked, now}（和 /v1/scrims 一样）
export async function weekly(env) {
  const headers = { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" };
  if (!enabled(env)) return new Response(JSON.stringify({ v: 1, off: true }), { headers });
  const row = await env.DB.prepare("SELECT body FROM summary WHERE name = ?").bind(KINDS.weekly.name).first();
  const body = row ? stored(row) : null;
  if (!body?.feed) return new Response(JSON.stringify({ ok: false, error: "not ready" }), { status: 503, headers });
  return new Response(JSON.stringify({ v: 1, feed: body.feed, ok_at: body.ok_at, checked: body.checked,
                                       now: Math.floor(Date.now() / 1000) }), { headers });
}
