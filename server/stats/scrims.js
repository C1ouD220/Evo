// 训练赛积分（GET /v1/scrims，2026-12-01 用户决定）：和 B站数据区博主薄荷佬（APEX DATA TOOLBOX，https://www.bohedata.site/）合作，
// Evo 电竞页的「训练赛积分」子页展示他整理的 Eternal 职业训练赛积分（code/scrims_data.py、panel_esports.scrims）。
//
// - 数据：他网站上公开的 weekly_pulse_eternal_live.json（UPSTREAM）。他同意由 Evo 的服务器定时读、转存一份给 Evo 玩家，
//   玩家不直接连他的网站（他的服务器几乎没负担）。授权只包括这个文件和"Eternal 已结算的成绩、积分"这个用途，
//   别的文件、别的用途不在里面（双方书面确认为准，约定不进仓库）
// - 和猎杀线一样只有定时任务去他那里：每分钟的定时任务看一眼，离上次问超过 RECHECK 才问；带上次的 ETag，
//   文件没变他回 304，不重新下载。取到的只留认识的几项（clean），存在 summary 表 name = scrims_v1 那一行：
//   body = {v: 1, feed: 整理过的文件, etag, checked: 最后一次去问的时间, ok_at: 最后一次问成功（200 或 304）的时间}。
//   取不到、格式不对时留着上一次的，只更新 checked（ok_at 不动：Evo 据此写"更新异常"）
// - 开关：wrangler.toml 的 [vars] SCRIMS。不是 "on" 时不去他那里取，GET 回 {v: 1, off: true}，Evo 收到就删掉本机存着的、
//   页面上不再显示（合作暂停、终止或者他要求下线时：改成 "off" 再 wrangler deploy，所有玩家下次打开这一页就看不到了）
// - 他的文件里时间是 UTC 的 ISO 文字（"2026-11-30T16:42:44+00:00"），原样留着，Evo 换成电脑的时区

export const SCRIMS_PATH = "/v1/scrims";
export const UPSTREAM = "https://www.bohedata.site/data/weekly_pulse_eternal_live.json";
const NAME = "scrims_v1";
export const RECHECK = 3 * 60;  // 秒：离上次去问超过这么久才再问（他那边一局结算后约 2 分钟更新）
const MAX_SIZE = 2 * 1024 * 1024;  // 现在约 130 KB；D1 一行最多约 2 MB
const SCHEMA = /^apex\.weekly_pulse\.eternal_live\.v1(\.|$)/;  // 他文件的格式版本；大版本变了先不收，等对过格式再改
const LIMITS = { events: 30, games: 30, teams: 40, text: 120 };
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

function text(v, max = LIMITS.text) {
  return typeof v === "string" && v.trim() !== "" ? v.trim().slice(0, max) : null;
}

function whole(v, low, high) {
  return Number.isInteger(v) && v >= low && v <= high ? v : null;
}

function time(v) {
  return typeof v === "string" && ISO.test(v) && Number.isFinite(Date.parse(v)) ? v : null;
}

function team(raw, extra) {
  if (!raw || typeof raw !== "object") return null;
  const name = text(raw.team_name, 80);
  if (name === null) return null;
  const out = { team_id: text(String(raw.team_id ?? ""), 40), team_name: name };
  for (const [key, [low, high]] of Object.entries(extra)) out[key] = whole(raw[key], low, high);
  return out;
}

function game(raw) {
  if (!raw || typeof raw !== "object") return null;
  const number = whole(raw.game_number, 1, 99);
  if (number === null) return null;
  const results = (Array.isArray(raw.results) ? raw.results : []).slice(0, LIMITS.teams)
    .map((r) => team(r, { placement: [1, 99], points: [0, 999], kills: [0, 999] }))
    .filter((r) => r && r.placement !== null);
  return { game_number: number, started_at_utc: time(raw.started_at_utc), map: text(raw.map, 40),
           team_count: whole(raw.team_count, 1, 99), results };
}

function event(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = text(raw.event_id, 80);
  const name = text(raw.event_name);
  if (id === null || name === null) return null;
  const standings = (Array.isArray(raw.standings) ? raw.standings : []).slice(0, LIMITS.teams)
    .map((s) => team(s, { rank: [1, 99], total_points: [0, 9999], total_kills: [0, 9999], games: [0, 99] }))
    .filter((s) => s && s.rank !== null);
  const games = (Array.isArray(raw.games) ? raw.games : []).slice(0, LIMITS.games).map(game).filter(Boolean);
  if (standings.length === 0) return null;
  return { event_id: id, event_name: name, source_url: text(raw.source_url, 300), region: text(raw.region, 40),
           game_count: whole(raw.game_count, 0, 99) ?? games.length, last_game_started_at_utc: time(raw.last_game_started_at_utc),
           standings, games };
}

// 他的文件 → 只留认识的几项（名字、数字查过类型和范围，文字截短）；格式版本不对、没有一场像样的赛事返回 null。
// 元数据（格式版本、生成时间、来源）照他的要求留着
export function clean(raw) {
  if (!raw || typeof raw !== "object" || typeof raw.schema_version !== "string" || !SCHEMA.test(raw.schema_version)) return null;
  const events = (Array.isArray(raw.events) ? raw.events : []).slice(0, LIMITS.events).map(event).filter(Boolean);
  if (events.length === 0) return null;
  return { schema_version: raw.schema_version.slice(0, 80), generated_at_utc: time(raw.generated_at_utc),
           source_listing_url: text(raw.source_listing_url, 300), team_id_namespace: text(raw.team_id_namespace, 40), events };
}

export function enabled(env) {
  return env.SCRIMS === "on";
}

async function save(env, body, now) {
  await env.DB.prepare(
    `INSERT INTO summary (name, body, made_at, data_at) VALUES (?, ?, ?, ?)
     ON CONFLICT (name) DO UPDATE SET body = excluded.body, made_at = excluded.made_at, data_at = excluded.data_at`,
  ).bind(NAME, JSON.stringify(body), new Date(now * 1000).toISOString(), body.feed?.generated_at_utc ?? null).run();
}

function stored(row) {
  try {
    const body = JSON.parse(row.body);
    return body && typeof body === "object" ? body : null;
  } catch (e) {
    return null;
  }
}

// 定时任务每分钟一次（和地图轮换、猎杀线同一个 "* * * * *"）：开关开着、离上次去问超过 RECHECK 才去他那里问。
// 返回这次有没有去问（不管问没问成功）
export async function refreshScrims(env, now = Math.floor(Date.now() / 1000)) {
  if (!enabled(env)) return false;
  const row = await env.DB.prepare("SELECT body FROM summary WHERE name = ?").bind(NAME).first();
  const old = row ? stored(row) : null;
  if (old && Number.isFinite(old.checked) && now - old.checked >= 0 && now - old.checked < RECHECK) return false;
  const next = { v: 1, feed: old?.feed ?? null, etag: old?.etag ?? null, checked: now, ok_at: old?.ok_at ?? null };
  try {
    const headers = { "User-Agent": "EvoTracker (+https://evotracker.cn)", Accept: "application/json" };
    if (next.feed && next.etag) headers["If-None-Match"] = next.etag;
    const upstream = await fetch(UPSTREAM, { headers });
    if (upstream.status === 304 && next.feed) {
      next.ok_at = now;
    } else if (upstream.ok) {
      const raw = await upstream.text();
      const feed = raw.length <= MAX_SIZE ? clean(JSON.parse(raw)) : null;
      if (feed) {
        next.feed = feed;
        next.etag = text(upstream.headers.get("ETag") ?? "", 200);
        next.ok_at = now;
      }
    }
  } catch (e) {
    // 连不上、不是 JSON：留着上一次的
  }
  await save(env, next, now);
  return true;
}

// 回给 Evo 的：开关关着 {v: 1, off: true}；还没取到过 503；否则 {v: 1, feed: 整理过的文件, ok_at: 服务器最后一次从他那里
// 问成功的时间, checked: 最后一次去问的时间, now: 服务器现在的时间}（时间都是秒）。只读存着的，不去他那里
export async function scrims(env) {
  const headers = { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" };
  if (!enabled(env)) return new Response(JSON.stringify({ v: 1, off: true }), { headers });
  const row = await env.DB.prepare("SELECT body FROM summary WHERE name = ?").bind(NAME).first();
  const body = row ? stored(row) : null;
  if (!body?.feed) return new Response(JSON.stringify({ ok: false, error: "not ready" }), { status: 503, headers });
  return new Response(JSON.stringify({ v: 1, feed: body.feed, ok_at: body.ok_at, checked: body.checked,
                                       now: Math.floor(Date.now() / 1000) }), { headers });
}
