// Sync the latest revision of each match. A null record carries a deletion.
const PAGE = 100;
const MAX_MATCHES = 40000;
export const MAX_SYNC_BODY = 512 * 1024;
const TIME = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/;
const TEXT = {
  started_at: 19, ended_at: 19, player_name: 128, mode: 32, map: 80, legend: 80,
  rp_source: 64, rank_tier: 32, rank_division: 16, review_note: 256,
};
const INTEGERS = [
  "placement", "squad_kills", "kills", "assists", "knockdowns", "participation",
  "damage", "survival_time", "revives", "respawns", "rp_delta", "rank_progress", "needs_review",
];

function normalize(record, id) {
  if (!record || typeof record !== "object" || Array.isArray(record) || !TIME.test(record.ended_at ?? "")) {
    return undefined;
  }
  const clean = { match_id: id };
  for (const [key, limit] of Object.entries(TEXT)) {
    const value = record[key];
    if (value != null && (typeof value !== "string" || value.length > limit)) return undefined;
    clean[key] = value ?? null;
  }
  for (const key of INTEGERS) {
    const value = record[key];
    if (value != null && !Number.isSafeInteger(value)) return undefined;
    clean[key] = value ?? null;
  }
  return clean;
}

export async function writeMatches(db, me, payload) {
  const changes = payload?.changes;
  const generation = payload?.generation;
  if (!Number.isSafeInteger(generation) || generation < 1 ||
      !Array.isArray(changes) || changes.length < 1 || changes.length > PAGE) return { error: "bad_request" };
  const rows = new Map();
  for (const item of changes) {
    if (!Number.isSafeInteger(item?.id) || item.id < 1 || rows.has(item.id)) return { error: "bad_request" };
    const clean = item.record === null ? null : normalize(item.record, item.id);
    if (clean === undefined) return { error: "bad_request" };
    rows.set(item.id, clean === null ? null : JSON.stringify(clean));
  }
  const account = me.account.id;
  const { device, h } = me.session;
  const data = JSON.stringify([...rows].map(([id, record]) => ({ id, record })));
  const roomSql = `(SELECT COUNT(*) FROM match_sync WHERE account_id = ?1) +
    (SELECT COUNT(*) FROM json_each(?3) j WHERE NOT EXISTS (
      SELECT 1 FROM match_sync m WHERE m.account_id = ?1 AND m.device = ?2
        AND m.match_id = json_extract(j.value, '$.id')
    )) <= ?5`;
  const [permission, saved] = await db.batch([
    db.prepare(`SELECT EXISTS(SELECT 1 FROM sessions WHERE h = ?4 AND account_id = ?1) AS active,
      ${roomSql} AS room`).bind(account, device, data, h, MAX_MATCHES),
    db.prepare(`INSERT OR REPLACE INTO match_sync (account_id, device, match_id, generation, record)
      SELECT ?1, ?2, json_extract(j.value, '$.id'), ?6, json_extract(j.value, '$.record')
      FROM json_each(?3) j LEFT JOIN match_sync m ON m.account_id = ?1 AND m.device = ?2
        AND m.match_id = json_extract(j.value, '$.id')
      WHERE EXISTS (SELECT 1 FROM sessions WHERE h = ?4 AND account_id = ?1)
        AND (m.generation IS NULL OR m.generation < ?6)
        AND (${roomSql})`).bind(account, device, data, h, MAX_MATCHES, generation),
  ]);
  const { active, room } = permission.results[0];
  if (!active) return { error: "signed_out", status: 401 };
  if (!room) return { error: "match_sync_full", status: 413 };
  return { ok: true, saved: saved.meta.changes };
}

export async function readMatches(db, account, cursor) {
  if (!/^\d{1,16}$/.test(cursor) || !Number.isSafeInteger(Number(cursor))) return { error: "bad_request" };
  const { results } = await db.prepare(`SELECT revision, device, match_id, record FROM match_sync
    WHERE account_id = ? AND revision > ? ORDER BY revision LIMIT ?`).bind(account, Number(cursor), PAGE + 1).all();
  const changes = results.slice(0, PAGE);
  return {
    ok: true, cursor: changes.at(-1)?.revision ?? Number(cursor), more: results.length > PAGE,
    changes: changes.map(({ device, match_id, record }) => ({ device, id: match_id, record: record === null ? null : JSON.parse(record) })),
  };
}
