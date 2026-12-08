// 训练赛积分（GET /v1/scrims，2026-12-01 用户决定）：和 B站数据区博主薄荷佬（APEX DATA TOOLBOX，https://www.bohedata.site/）合作，
// Evo 电竞页的「训练赛积分」子页展示他整理的 Eternal 职业训练赛积分（code/scrims_data.py、panel_esports.scrims）。
//
// - 数据：他网站上公开的 weekly_pulse_eternal_live.json（UPSTREAM）。他同意由 Evo 的服务器定时读、转存一份给 Evo 玩家，
//   玩家不直接连他的网站（他的服务器几乎没负担）。12-01 授权的是这个文件和"Eternal 已结算的成绩、积分"；
//   2026-12-05 用户说他全部授权了（约定以双方书面确认为准，不进仓库）
// - 12-05 起他的文件里每局每队带 3 名选手（英雄、击杀、伤害、助攻、击倒、存活时间），积分页点队伍展开看。带上以后文件大了
//   很多（80 局约 918 KB，整理后约 780 KB）：存进 D1 的一行最多约 2 MB，放不下时从最旧的一场起去掉选手明细（fit）
// - 他的另外两份文件（赛事通知、每周总结）见 scrims_extra.js，和这里同一个开关；GET /v1/scrims 的回答里顺带赛事通知
//   （积分页用它写进行中 / 已结束和"下一场"）
// - 和猎杀线一样只有定时任务去他那里：每分钟的定时任务看一眼，离上次问超过 RECHECK 才问；带上次的 ETag，
//   文件没变他回 304，不重新下载。取到的只留认识的几项（clean），存在 summary 表 name = scrims_v1 那一行：
//   body = {v: 1, cv: 哪一版 clean 整理的, feed: 整理过的文件, etag, checked: 最后一次去问的时间,
//   ok_at: 最后一次问成功（200 或 304）的时间}。取不到、格式不对时留着上一次的，只更新 checked（ok_at 不动：Evo 据此写"更新异常"）
// - 改了 clean（多留几项、换了规矩）要把 CLEAN_VERSION 加 1：存着的不是这一版整理的，下次问时不带 ETag、重新下载一次。
//   12-05 部署带选手的那一版时没有这个：他的文件没变、一直回 304，服务器就一直留着旧代码整理的那份（没有选手），要等他的文件变了才有
// - 开关：wrangler.toml 的 [vars] SCRIMS。不是 "on" 时不去他那里取，GET 回 {v: 1, off: true}，Evo 收到就删掉本机存着的、
//   页面上不再显示（合作暂停、终止或者他要求下线时：改成 "off" 再 wrangler deploy，所有玩家下次打开这一页就看不到了）
// - 他的文件里时间是 UTC 的 ISO 文字（"2026-11-30T16:42:44+00:00"），原样留着，Evo 换成电脑的时区

export const SCRIMS_PATH = "/v1/scrims";
export const UPSTREAM = "https://www.bohedata.site/data/weekly_pulse_eternal_live.json";
const NAME = "scrims_v1";
export const CLEAN_VERSION = 2;  // clean 的版本：1 是 12-01 的（只有队伍），2 是 12-05 起带选手的。改了 clean 加 1
export const RECHECK = 3 * 60;  // 秒：离上次去问超过这么久才再问（他那边一局结算后约 2 分钟更新）
const MAX_SIZE = 6 * 1024 * 1024;  // 他文件的大小上限（字符数）：12-05 带上选手后约 918 KB（两周 80 局）
export const MAX_STORED = 1_800_000;  // 存进 D1 的一行最多这么多字节（D1 上限约 2 MB，留些余量）
export const NOTICES_NAME = "scrims_notices_v1";  // 赛事通知存在 summary 表的这一行（scrims_extra.js 写，这里 GET 时顺带读）
const SCHEMA = /^apex\.weekly_pulse\.eternal_live\.v1(\.|$)/;  // 他文件的格式版本；大版本变了先不收，等对过格式再改
const LIMITS = { events: 30, games: 30, teams: 40, players: 4, text: 120 };
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

export function text(v, max = LIMITS.text) {
  return typeof v === "string" && v.trim() !== "" ? v.trim().slice(0, max) : null;
}

export function whole(v, low, high) {
  return Number.isInteger(v) && v >= low && v <= high ? v : null;
}

export function time(v) {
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

// 一名选手这一局的数据（12-05 起有）：没有名字的不要；数字不像样写 null
function player(raw) {
  if (!raw || typeof raw !== "object") return null;
  const name = text(raw.player_name, 80);
  if (name === null) return null;
  return { player_id: text(raw.player_id, 40), player_name: name, legend: text(raw.legend, 40),
           kills: whole(raw.kills, 0, 99), damage: whole(raw.damage, 0, 99999), assists: whole(raw.assists, 0, 99),
           knocks: whole(raw.knocks, 0, 99), survival_time_seconds: whole(raw.survival_time_seconds, 0, 7200) };
}

function game(raw) {
  if (!raw || typeof raw !== "object") return null;
  const number = whole(raw.game_number, 1, 99);
  if (number === null) return null;
  const results = (Array.isArray(raw.results) ? raw.results : []).slice(0, LIMITS.teams)
    .map((r) => {
      const out = team(r, { placement: [1, 99], points: [0, 999], kills: [0, 999] });
      const players = out && Array.isArray(r.players) ? r.players.slice(0, LIMITS.players).map(player).filter(Boolean) : [];
      if (players.length) out.players = players;
      return out;
    })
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

export const bytes = (v) => new TextEncoder().encode(JSON.stringify(v)).length;

// 要存的 body 放不进 D1 的一行时：从最旧的一场起去掉选手明细（积分、名次照留），直到放得下。返回放不放得下
export function fit(body) {
  const order = body.feed.events.map((e, i) => [Date.parse(e.last_game_started_at_utc ?? "") || 0, i]).sort((a, b) => a[0] - b[0]);
  for (const [, i] of order) {
    if (bytes(body) <= MAX_STORED) break;
    for (const g of body.feed.events[i].games) for (const r of g.results) delete r.players;
  }
  return bytes(body) <= MAX_STORED;
}

// 薄荷佬那几份文件（这里和 scrims_extra.js）共用的开关
export function enabled(env) {
  return env.SCRIMS === "on";
}

export async function saveRow(env, name, body, now) {
  await env.DB.prepare(
    `INSERT INTO summary (name, body, made_at, data_at) VALUES (?, ?, ?, ?)
     ON CONFLICT (name) DO UPDATE SET body = excluded.body, made_at = excluded.made_at, data_at = excluded.data_at`,
  ).bind(name, JSON.stringify(body), new Date(now * 1000).toISOString(), body.feed?.generated_at_utc ?? null).run();
}

export function stored(row) {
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
  const next = { v: 1, cv: old?.cv ?? null, feed: old?.feed ?? null, etag: old?.etag ?? null, checked: now, ok_at: old?.ok_at ?? null };
  try {
    const headers = { "User-Agent": "EvoTracker (+https://evotracker.cn)", Accept: "application/json" };
    if (next.feed && next.etag && next.cv === CLEAN_VERSION) headers["If-None-Match"] = next.etag;  // 不是这一版整理的：重新下载
    const upstream = await fetch(UPSTREAM, { headers });
    if (upstream.status === 304 && next.feed) {
      next.ok_at = now;
    } else if (upstream.ok) {
      const raw = await upstream.text();
      const feed = raw.length <= MAX_SIZE ? clean(JSON.parse(raw)) : null;
      const candidate = feed && { ...next, cv: CLEAN_VERSION, feed, etag: text(upstream.headers.get("ETag") ?? "", 200), ok_at: now };
      if (candidate && fit(candidate)) Object.assign(next, candidate);
    }
  } catch (e) {
    // 连不上、不是 JSON：留着上一次的
  }
  await saveRow(env, NAME, next, now);
  return true;
}

// 回给 Evo 的：开关关着 {v: 1, off: true}；还没取到过 503；否则 {v: 1, feed: 整理过的文件, ok_at: 服务器最后一次从他那里
// 问成功的时间, checked: 最后一次去问的时间, now: 服务器现在的时间, notices: 赛事通知 {feed, ok_at}，还没取到过是 null}
// （时间都是秒）。只读存着的，不去他那里
export async function scrims(env) {
  const headers = { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" };
  if (!enabled(env)) return new Response(JSON.stringify({ v: 1, off: true }), { headers });
  const { results } = await env.DB.prepare("SELECT name, body FROM summary WHERE name IN (?, ?)").bind(NAME, NOTICES_NAME).all();
  const find = (name) => { const row = results.find((r) => r.name === name); return row ? stored(row) : null; };
  const body = find(NAME), notices = find(NOTICES_NAME);
  if (!body?.feed) return new Response(JSON.stringify({ ok: false, error: "not ready" }), { status: 503, headers });
  return new Response(JSON.stringify({ v: 1, feed: body.feed, ok_at: body.ok_at, checked: body.checked,
                                       now: Math.floor(Date.now() / 1000),
                                       notices: notices?.feed ? { feed: notices.feed, ok_at: notices.ok_at } : null }), { headers });
}
