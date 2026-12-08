// 后台「主播推荐」页的数据（2026-12-08，反馈版 #136，用户定的）：玩家在 Evo 里推荐的直播间（地址、选手还是主播、平台、理由），
// 存在统计服务器的数据库 evo-stats 的 streamer_recommend 表里（表见 server/stats/recommend.sql，玩家推荐在 server/stats/recommend.js）。
// 这里用后台已有的绑定 STATS 直接读写（同 feedback.js）。
// 谁能做什么：登录了都能看；管理员和编辑能审核（同「反馈」页）。
// - "通过"（用户定的：打开填好的表单）：每条推荐下面一张表单，平台和房间号照玩家贴的地址填好，赛管补名字（加进选手库还要填战队），
//   点了就加进选手库或主播名单（streamers.js），再把这条标成通过。同一个房间别人还没审的推荐一起标成通过
// - "已经有了"：这个房间已经在选手库 / 主播名单里，只标成通过，不再加
// - "不通过"：只标成不通过（同一个房间别人还没审的一起）
// 玩家在 Evo 里看不到审核结果（用户定的），这里改了玩家那边什么都不变；加进名单以后照旧要「发布」玩家才看得到。

import { Refuse } from "./store.js";
import { normalRoom } from "./esports.js";

export const VIEWS = { pending: "待审核", approved: "通过了的", rejected: "没通过的", all: "全部" };
export const KIND_NAMES = { player: "选手", streamer: "主播" };
const PAGE = 200;

function db(env) {
  if (!env.STATS) throw new Refuse("后台没有连上统计服务器的数据库（wrangler.toml 的 STATS）");
  return env.STATS;
}

// 各分页有几条（标签上的数）
export async function recommendCounts(env) {
  const { results } = await db(env).prepare("SELECT status, COUNT(*) AS n FROM streamer_recommend GROUP BY status").all();
  const counts = { pending: 0, approved: 0, rejected: 0, all: 0 };
  for (const r of results) {
    counts.all += r.n;
    if (Object.hasOwn(counts, r.status)) counts[r.status] += r.n;
  }
  return counts;
}

// 一个分页的推荐：待审核的从旧到新（先来先审），别的从新到旧。每条带上 same：同一个房间一共几条推荐（认得出房间号的才数）
export async function recommendList(env, view = "pending") {
  const where = view === "all" ? "" : "WHERE r.status = ?";
  const order = view === "pending" ? "r.id ASC" : "coalesce(r.reviewed_at, r.created_at) DESC, r.id DESC";
  const stmt = db(env).prepare(
    `SELECT r.*, (SELECT COUNT(*) FROM streamer_recommend o WHERE r.room IS NOT NULL AND o.platform = r.platform AND o.room = r.room) AS same
     FROM streamer_recommend r ${where} ORDER BY ${order} LIMIT ${PAGE}`,
  );
  return (await (view === "all" ? stmt : stmt.bind(view)).all()).results;
}

export async function recommendRow(env, n) {
  const row = await db(env).prepare("SELECT * FROM streamer_recommend WHERE id = ?").bind(n).first();
  if (!row) throw new Refuse(`没有第 ${n} 条推荐（可能刚被删了）`);
  return row;
}

// 标成通过 / 不通过：这一条，加上同一个房间别人还没审的（房间号认得出才一起）。回改了几条。
// also：通过时赛管实际加进去的 {platform, room}（玩家贴的是短链接、认不出房间号时，赛管自己填的），同一个房间的也一起标
export async function setRecommend(env, me, n, status, now = Date.now(), also = null) {
  if (!["approved", "rejected"].includes(status)) throw new Refuse("状态不认识");
  const row = await recommendRow(env, n);
  const at = new Date(now).toISOString();
  const statements = [db(env).prepare("UPDATE streamer_recommend SET status = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?")
    .bind(status, me.name, at, n)];
  const rooms = [row.room ? { platform: row.platform, room: row.room } : null, also?.room ? also : null].filter(Boolean)
    .filter((x, i, all) => all.findIndex((y) => y.platform === x.platform && y.room === x.room) === i);
  for (const { platform, room } of rooms) {
    statements.push(db(env).prepare(`UPDATE streamer_recommend SET status = ?, reviewed_by = ?, reviewed_at = ?
                                     WHERE status = 'pending' AND platform = ? AND room = ? AND id <> ?`)
      .bind(status, me.name, at, platform, normalRoom(platform, room), n));
  }
  const results = await db(env).batch(statements);
  return results.reduce((sum, r) => sum + (r.meta?.changes ?? 0), 0);
}

// 这个房间已经在选手库、主播名单里了吗：{kind: "player" | "streamer", name, team} 或 null
export function alreadyListed(row, roster, extra) {
  if (!row.room) return null;
  const room = normalRoom(row.platform, row.room);
  const player = roster.find((p) => p.platform === row.platform && normalRoom(p.platform, p.room) === room);
  if (player) return { kind: "player", name: player.name, team: player.team };
  const streamer = extra.find((s) => s.platform === row.platform && normalRoom(s.platform, s.room) === room);
  return streamer ? { kind: "streamer", name: streamer.name } : null;
}
