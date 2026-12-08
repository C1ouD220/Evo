// 推荐主播（recommend.js）的测试：node server/stats/test_recommend.mjs（不用 wrangler、不联网）。
// 用 Node 自带的 SQLite 当 D1（建表用 recommend.sql）、假的限速绑定，经 worker.js 走一遍：
// 认地址（五个平台的直播间网址、手机分享的短链、别的网站、写坏的）、从地址里认房间号、平台对不上、理由（长度、空的、敏感词、网址；
// 长数字不挡）、存了什么（编号的 SHA-256、不存 IP）、重复点、一台电脑一天几条、全站一天几条、同一个 IP 一分钟几次、格式不对的请求。

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

const worker = (await import("./worker.js")).default;
const rc = await import("./recommend.js");

class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(readFileSync(new URL("./recommend.sql", import.meta.url), "utf-8"));
  }
  prepare(sql) {
    const d1 = this;
    const make = (args) => ({
      bind: (...more) => make(more),
      exec() {
        const stmt = d1.db.prepare(sql);
        if (/^\s*(INSERT|UPDATE|DELETE)/i.test(sql) && !/RETURNING/i.test(sql)) {
          const r = stmt.run(...args);
          return { results: [], meta: { changes: Number(r.changes) } };
        }
        return { results: stmt.all(...args).map((row) => ({ ...row })), meta: {} };
      },
      async all() { return this.exec(); },
      async run() { return this.exec(); },
      async first() { return this.exec().results[0] ?? null; },
    });
    return make([]);
  }
  async batch(list) { return list.map((s) => s.exec()); }
  rows(sql, ...args) { return this.db.prepare(sql).all(...args).map((r) => ({ ...r })); }
  run(sql, ...args) { this.db.prepare(sql).run(...args); }
}

class FakeLimiter {
  constructor(limit) { this.limit_ = limit; this.counts = new Map(); }
  async limit({ key }) {
    const n = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, n);
    return { success: n <= this.limit_ };
  }
  reset() { this.counts.clear(); }
}

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

// ---------- 认地址、认房间号（不经服务器）----------
const rooms = [
  ["https://www.douyu.com/9999", "douyu", "9999"],
  ["https://m.douyu.com/9999?from=share", "douyu", "9999"],
  ["https://www.douyu.com/room/share/52", "douyu", "52"],
  ["https://www.douyu.com/topic/apex?rid=3487376", "douyu", "3487376"],
  ["https://www.douyu.com/lpl", "douyu", null],
  ["https://www.huya.com/660000", "huya", "660000"],
  ["https://m.huya.com/660000", "huya", "660000"],
  ["https://www.huya.com/lpl", "huya", null],
  ["https://live.bilibili.com/7734200?spm_id_from=333", "bilibili", "7734200"],
  ["https://live.bilibili.com/h5/7734200", "bilibili", "7734200"],
  ["https://live.bilibili.com/blanc/07734200", "bilibili", "7734200"],
  ["https://www.bilibili.com/7734200", "bilibili", "7734200"],
  ["https://b23.tv/AbCdEf", "bilibili", null],
  ["https://space.bilibili.com/12345", null, null],
  ["https://live.douyin.com/21306770991", "douyin", "21306770991"],
  ["https://live.douyin.com/XXFPS", "douyin", "xxfps"],
  ["https://live.douyin.com/webcast/room/1", "douyin", null],
  ["https://v.douyin.com/iRNBho6u/", "douyin", null],
  ["https://www.douyin.com/user/MS4wLjAB", "douyin", null],
  ["https://www.twitch.tv/ImperialHal__", "twitch", "imperialhal__"],
  ["https://m.twitch.tv/genburten/home", "twitch", "genburten"],
  ["https://www.twitch.tv/popout/genburten/chat", "twitch", "genburten"],
  ["https://player.twitch.tv/?channel=Genburten&parent=x", "twitch", "genburten"],
  ["https://www.twitch.tv/directory/category/apex-legends", "twitch", null],
  ["https://www.youtube.com/@apex", null, null],
  ["https://douyu.com.evil.cn/9999", null, null],
];
for (const [link, platform, room] of rooms) {
  const got = rc.roomFromLink(rc.cleanLink(link));
  check(platform === null ? got === null : got?.platform === platform && got.room === room,
        `${link} → ${platform ? `${platform} ${room ?? "（认不出房间号）"}` : "不是这几个平台"}`);
}
check(rc.cleanLink("ftp://www.douyu.com/1") === null, "不是 http / https 的不收");
check(rc.cleanLink("https://user:pw@www.douyu.com/1") === null, "带账号密码的不收");
check(rc.cleanLink("https://www.douyu.com:8443/1") === null, "带端口的不收");
check(rc.cleanLink("https://www.douyu.com/ 1") === null && rc.cleanLink("https://www.douyu.com/1\n") === "https://www.douyu.com/1",
      "中间有空格的不收，两头的空白去掉");
check(rc.cleanLink(`https://www.douyu.com/1?x=${"a".repeat(300)}`) === null, `超过 ${rc.URL_MAX} 个字的不收`);

// ---------- 经服务器收推荐 ----------
const db = new FakeD1();
const limiter = new FakeLimiter(5);
const env = { DB: db, RECOMMEND_LIMITER: limiter };
const dev = (n) => n.toString(16).padStart(32, "a");  // 第 n 台电脑的反馈编号
let ipN = 0;
const nextIp = () => `203.0.113.${(ipN += 1) % 250}`;

async function call(body, { ip = nextIp(), method = "POST", type = "application/json", path = "/v1/recommend" } = {}) {
  const res = await worker.fetch(new Request(`https://stats.test${path}`, {
    method, headers: { "Content-Type": type, "CF-Connecting-IP": ip }, body: method === "POST" ? JSON.stringify(body) : undefined,
  }), env, {});
  return [res.status, JSON.parse(await res.text())];
}
const send = (body, opts) => call({ id: dev(1), url: "https://www.douyu.com/9999", platform: "douyu", kind: "streamer",
                                    reason: "  每天晚上都播 Apex，\n技术很好  ", version: "0.8.5", ...body }, opts);

let [status, reply] = await send({});
check(status === 200 && reply.ok && reply.n === 1, "推荐了一条，编号 1");
let row = db.rows("SELECT * FROM streamer_recommend WHERE id = 1")[0];
check(row.url === "https://www.douyu.com/9999" && row.platform === "douyu" && row.room === "9999" && row.kind === "streamer",
      "存了地址、平台、认出来的房间号、是主播");
check(row.reason === "每天晚上都播 Apex， 技术很好", "理由去掉两头空白，换行换成空格");
check(row.status === "pending" && row.version === "0.8.5" && row.reviewed_by === null, "状态是待审核，记了版本号");
check(row.author !== dev(1) && /^[0-9a-f]{64}$/.test(row.author), "存的是反馈编号的 SHA-256，不是编号本身");
check(!JSON.stringify(db.rows("SELECT * FROM streamer_recommend")).includes("203.0.113"), "没有存 IP 地址");

[status, reply] = await send({});
check(status === 200 && reply.ok && reply.n === 1 && reply.again === true, "同一台电脑一天内再推荐同一个地址：回原来那条，不多记");
check(db.rows("SELECT COUNT(*) AS n FROM streamer_recommend")[0].n === 1, "数据库里还是一条");

[status, reply] = await send({ id: dev(2), url: "https://b23.tv/AbCdEf", platform: "bilibili", kind: "player" });
row = db.rows("SELECT * FROM streamer_recommend WHERE id = ?", reply.n)[0];
check(status === 200 && row.platform === "bilibili" && row.room === null && row.kind === "player", "短链：收下，房间号空着，是选手");

// 地址、平台
[status, reply] = await send({ id: dev(3), url: "https://www.youtube.com/@apex", platform: "douyu" });
check(status === 400 && reply.error === "bad_url", "别的网站：bad_url");
[status, reply] = await send({ id: dev(3), url: "去看看 douyu 9999", platform: "douyu" });
check(status === 400 && reply.error === "bad_url", "不是网址：bad_url");
[status, reply] = await send({ id: dev(3), url: "https://www.douyu.com/9999", platform: "huya" });
check(status === 400 && reply.error === "platform_mismatch" && reply.platform === "douyu", "平台选的虎牙、地址是斗鱼：platform_mismatch，告诉 Evo 地址是哪个平台的");

// 理由
[status, reply] = await send({ id: dev(3), reason: "   " });
check(status === 400 && reply.error === "reason_empty", "理由空着：reason_empty");
[status, reply] = await send({ id: dev(3), reason: "字".repeat(101) });
check(status === 400 && reply.error === "reason_long", "理由超过 100 个字：reason_long");
[status, reply] = await send({ id: dev(3), url: "https://www.huya.com/1", platform: "huya", reason: "😀".repeat(100) });
check(status === 200, "表情符号按一个字算（100 个能发）");
[status, reply] = await send({ id: dev(4), reason: "傻 * 逼才不看" });
check(status === 422 && reply.error === "blocked" && reply.reason === "words", "敏感词：blocked / words");
[status, reply] = await send({ id: dev(4), reason: "他的切片在 www.example.com" });
check(status === 422 && reply.error === "blocked" && reply.reason === "link", "理由里带网址：blocked / link");
[status, reply] = await send({ id: dev(4), reason: "房间号 3487376，QQ群 12345678 也有通知" });
check(status === 200 && reply.ok, "理由里的长数字、联系方式不挡（只有赛管看得到）");

// 格式不对
for (const [body, what] of [[{ id: "not-an-id" }, "反馈编号不对"], [{ kind: "fan" }, "选手 / 主播以外的"],
                            [{ platform: "youtube" }, "不认识的平台"], [{ url: 12345 }, "地址不是文字"]]) {
  [status, reply] = await send({ id: dev(5), ...body });
  check(status === 400 && (reply.error === "bad_request" || reply.error === "bad_url"), `${what}：400`);
}
[status] = await call(null, { method: "GET" });
check(status === 405, "GET：405");
[status] = await call({ id: dev(5) }, { type: "text/plain" });
check(status === 400, "不是 JSON：400");
const res = await worker.fetch(new Request("https://stats.test/v1/recommend", {
  method: "POST", headers: { "Content-Type": "application/json" }, body: "{not json",
}), env, {});
check(res.status === 400, "JSON 写坏了：400");

// 一台电脑一天几条
db.run("DELETE FROM streamer_recommend");
for (let i = 1; i <= rc.DAILY_PER_DEVICE; i += 1) {
  [status] = await send({ id: dev(6), url: `https://www.douyu.com/${i}` });
  check(status === 200, `一台电脑今天第 ${i} 条：收下`);
}
[status, reply] = await send({ id: dev(6), url: "https://www.douyu.com/100" });
check(status === 429 && reply.error === "daily", `第 ${rc.DAILY_PER_DEVICE + 1} 条：daily`);

// 同一个 IP 一分钟几次
limiter.reset();
let last;
for (let i = 0; i < 6; i += 1) last = await send({ id: dev(10 + i), url: `https://www.huya.com/${i + 1}`, platform: "huya" }, { ip: "198.51.100.7" });
check(last[0] === 429 && last[1].error === "too_many", "同一个 IP 一分钟第 6 次：too_many");
const before = db.rows("SELECT COUNT(*) AS n FROM streamer_recommend")[0].n;
await send({ id: dev(20), url: "https://www.huya.com/77", platform: "huya" }, { ip: "198.51.100.7" });
check(db.rows("SELECT COUNT(*) AS n FROM streamer_recommend")[0].n === before, "被限速的那次没记下来");

// 全站一天几条
db.run("DELETE FROM streamer_recommend");
for (let i = 0; i < rc.DAILY_TOTAL; i += 1) {
  db.run("INSERT INTO streamer_recommend (url, platform, kind, reason, author, created_at) VALUES (?, 'douyu', 'streamer', 'x', ?, ?)",
         `https://www.douyu.com/${i + 1}`, `a${i}`, new Date().toISOString());
}
limiter.reset();
[status, reply] = await send({ id: dev(30), url: "https://www.douyu.com/99999" });
check(status === 429 && reply.error === "busy", `一天第 ${rc.DAILY_TOTAL + 1} 条：busy`);

console.log(failed ? `\n${failed} 项没通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
