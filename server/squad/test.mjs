// 组队大厅（squad.js）的测试：node server/squad/test.mjs（不用 wrangler、不联网）。
// 假环境见 fakes.mjs（Node 自带的 SQLite 当 D1、假的限速、缓存、账户服务器和发信）：
// 认人（登录 / 匿名钥匙）、建车的格式（模式、服务器、时间、段位、号位、Oopz ID、卡片）、公开列表不带 Oopz ID、
// 自由加入（现在就打的车人齐马上发车）、申请制（同意、拒绝、作废、撤回、不能再申请）、踢人、撞车和上限、
// 下车和解散的鸽子、定时任务（15 分钟提醒、到点发车 / 取消、车主掉线、挂满 1 小时、申请作废、评分截止结算"没来"、删旧数据）、
// 评分（汇总、改、满 3 次才显示、匿名的不能评）、鸽子率、消息（since）、邮件（只发勾了的、登录的、一天上限）、注销、拉黑。

import { FakeAccount, FakeCache, FakeD1, FakeLimiter, FakeMail, hex, newKey } from "./fakes.mjs";

const cache = new FakeCache();
globalThis.caches = { default: cache };

const s = await import("./squad.js");

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

const MIN = 60 * 1000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;
let now = Date.UTC(2026, 11, 6, 10, 0, 0);  // 北京时间 12 月 6 日 18:00
const DB = new FakeD1();
const ACCOUNT = new FakeAccount();
const MAIL = new FakeMail();
const env = { DB, ACCOUNT, MAIL, WRITE_LIMITER: new FakeLimiter(10000), CREATE_LIMITER: new FakeLimiter(10000) };

async function call(path, who, { method = "GET", body, headers = {} } = {}) {
  const auth = who ? (who.signed ? { Authorization: `Bearer ${who.token}` } : { "X-Evo-Squad-Key": who.key }) : {};
  const res = await s.handle(new Request("https://squad.test" + path, {
    method, body: body === undefined ? undefined : JSON.stringify(body),
    headers: { ...auth, "CF-Connecting-IP": "203.0.113.9", ...headers },
  }), env, now);
  return { status: res.status, json: await res.json() };
}
const post = (path, who, body = {}) => call(path, who, { method: "POST", body });
const me = async (who, since = 0) => (await call(`/v1/me?since=${since}`, who)).json;
const list = async (query = "") => { cache.clear(); return (await call(`/v1/cars${query}`, null)).json; };
const tick = () => s.tick(env, now);
const anon = () => ({ key: newKey(), signed: false });
const seat = (oopz, extra = {}) => ({ oopz, ...extra });
const card = { rank: { tier: 5, division: "II" }, kd: 1.234, dmg: 812, legends: ["wraith", "octane", "bangalore"], games: 46 };
const slotIn = (ms) => Math.ceil((now + ms) / (15 * MIN)) * 15 * MIN;  // 从现在起 ms 以后的第一个 15 分钟整
const playerKey = (who) => (who.signed ? `a:${who.id}` : null);
const row = (who) => DB.one("SELECT * FROM players WHERE player = ?", playerKey(who));

const alice = ACCOUNT.add("alice@example.com", "爱丽丝");
const bob = ACCOUNT.add("bob@example.com", "鲍勃");
const carol = ACCOUNT.add("carol@example.com", "卡萝");
const dave = ACCOUNT.add("88888888@qq.com", "88888888");  // 昵称就是 QQ 号：不能公开
const eve = anon();
const frank = anon();

// ---------- 认人 ----------
check((await call("/v1/me", null)).status === 401, "什么都没带：401");
check((await call("/v1/me", { key: "short", signed: false })).status === 401, "匿名钥匙格式不对：401");
check((await call("/v1/me", { token: "notarealtokenatall", signed: true })).status === 401, "登录钥匙不对：401（不当成匿名）");
ACCOUNT.down = true;
check((await call("/v1/me", alice)).status === 503, "账户服务器出错：503");
ACCOUNT.down = false;
const m0 = await call("/v1/me", alice);
check(m0.status === 200 && m0.json.me.signed && m0.json.me.name === "爱丽丝" && m0.json.events.length === 0
  && typeof m0.json.last_event === "number" && m0.json.active === false, "登录的：看得到自己（不带 since 不回以前的消息）");
const e0 = await call("/v1/me", eve);
check(e0.status === 200 && !e0.json.me.signed && e0.json.me.name === null && e0.json.me.rating === null, "匿名的：没有名字、评分");
check(!JSON.stringify(DB.all("SELECT * FROM players")).includes(eve.key), "不存匿名钥匙原文");
check(!JSON.stringify(DB.all("SELECT * FROM players")).includes("example.com"), "不存邮箱");
const dv = await me(dave);
check(dv.me.name === null && dv.me.name_block === "email_prefix", "昵称是 QQ 号：不公开，告诉 Evo 原因");
check((await call("/v1/nothing", alice)).status === 404, "没有的路径：404");
check((await call("/v1/cars", alice, { method: "PUT" })).status === 405, "不支持的方法：405");

// ---------- 建车的格式 ----------
const base = { mode: "pubs", servers: ["hk"], join: "open", start: null, seat: seat("512638703") };
check((await post("/v1/cars", alice, { ...base, mode: "solo" })).json.error === "bad_request", "认不得的模式：不收");
check((await post("/v1/cars", alice, { ...base, servers: ["cn"] })).json.error === "bad_request", "认不得的服务器：不收");
check((await post("/v1/cars", alice, { ...base, servers: [] })).json.error === "bad_request"
  && (await post("/v1/cars", alice, { ...base, servers: undefined })).json.error === "bad_request", "一个服务器都没选：不收");
check((await post("/v1/cars", alice, { ...base, servers: ["hk", "hk"] })).json.error === "bad_request"
  && (await post("/v1/cars", alice, { ...base, servers: "hk" })).json.error === "bad_request", "服务器重复、不是列表：不收");
check((await post("/v1/cars", alice, { ...base, join: "maybe" })).json.error === "bad_request", "认不得的加入方式：不收");
check((await post("/v1/cars", alice, { ...base, seat: seat("abc123") })).json.error === "bad_oopz", "Oopz ID 不是纯数字：不收");
check((await post("/v1/cars", alice, { ...base, seat: seat("1234") })).json.error === "bad_oopz", "Oopz ID 太短：不收");
check((await post("/v1/cars", alice, { ...base, seat: seat("1234567890123") })).json.error === "bad_oopz", "Oopz ID 太长：不收");
check((await post("/v1/cars", alice, { ...base, start: now + 10 * MIN })).json.error === "bad_time", "开打时间不是 15 分钟整：不收");
check((await post("/v1/cars", alice, { ...base, start: now })).json.error === "too_soon", "开打时间不在现在以后：不收");
check((await post("/v1/cars", alice, { ...base, start: now + 7 * DAY + 15 * MIN })).json.error === "too_far", "超过 7 天：不收");
check((await post("/v1/cars", alice, { ...base, mode: "ranked", rank: [5, 3] })).json.error === "bad_request", "段位范围倒过来：不收");
check((await post("/v1/cars", alice, { ...base, mode: "ranked", need: [4] })).json.error === "bad_request", "没有的号位：不收");
check((await post("/v1/cars", alice, { ...base, mode: "ranked", seat: seat("512638703", { identities: ["boss"] }) })).json.error
  === "bad_request", "没有的身份：不收");
check((await post("/v1/cars", alice, { ...base, seat: seat("512638703", { card: { ...card, legends: ["<b>"] } }) })).json.error
  === "bad_card", "卡片里认不得的传奇：不收");
check((await post("/v1/cars", alice, { ...base, seat: seat("512638703", { card: { ...card, kd: "1.2" } }) })).json.error
  === "bad_card", "卡片里 KD 不是数字：不收");
check(s.cleanCard({ ...card, rank: { tier: 6, division: "II" } }).rank.division === null, "大师不分段：段数不要");
check(s.cleanCard({ ...card, rank: { tier: 5, division: "V" } }) === undefined, "钻石的段数不对：不收");
check(s.cleanCard({ games: 0 }).kd === null && s.cleanCard(null) === null, "没有数据：照样能展示局数 / 不展示");
check(s.pickSet([3, 1], s.POSITIONS).join() === "1,3" && s.pickSet([1, 1], s.POSITIONS) === null, "号位：按顺序排、不能重复");
check(DB.one("SELECT COUNT(*) AS n FROM cars").n === 0, "格式不对的一辆都没建");

// ---------- 现在就打、自由加入 ----------
const c1 = await post("/v1/cars", alice, { ...base, seat: seat("512638703", { card, mail: true }) });
check(c1.status === 200 && c1.json.car.mode === "pubs" && c1.json.car.size === 3 && c1.json.car.start === null
  && c1.json.car.count === 1 && c1.json.car.members[0].owner && c1.json.car.members[0].oopz === "512638703", "建了一辆现在就打的匹配车，自己是车主");
const car1 = c1.json.car.id;
check(c1.json.car.members[0].card.kd === 1.23 && c1.json.car.members[0].card.legends.length === 3, "卡片：KD 留两位小数，常用传奇");
const pub = await list();
check(pub.cars.length === 1 && pub.cars[0].id === car1 && !JSON.stringify(pub).includes("512638703"), "公开的列表看得到这辆车，没有 Oopz ID");
check(pub.cars[0].members[0].name === "爱丽丝" && pub.cars[0].members[0].you === undefined, "公开的列表：昵称、卡片");
check((await list("?kind=ranked")).cars.length === 0 && (await list("?kind=other")).cars.length === 1, "排位 / 其他分开");
check((await post("/v1/cars", alice, base)).json.error === "conflict", "已经在一辆现在就打的车上：再建一辆撞车");

const anonCard = await post(`/v1/cars/${car1}/join`, eve, { seat: seat("10001", { card, mail: true }) });
check(anonCard.status === 200 && anonCard.json.slot === 2 && !anonCard.json.departed, "匿名玩家上车：第 2 个位置");
const eveRow = DB.one("SELECT * FROM members WHERE car_id = ? AND slot = 2", car1);
check(eveRow.card === null && eveRow.mail === 0, "匿名的：不收卡片、不发邮件");
check((await post(`/v1/cars/${car1}/join`, eve, { seat: seat("10001") })).json.error === "already_in", "已经在车上：不能再上");
const aMe = await me(alice);
check(aMe.events.some((e) => e.kind === "joined" && e.slot === 2), "车主收到\"有人上车\"");
check(aMe.cars[0].members.find((m) => m.slot === 2).oopz === "10001" && aMe.cars[0].members.find((m) => m.slot === 2).anon,
  "同车的人看得到 Oopz ID；匿名的标出来");
check(aMe.active === true && aMe.cars[0].you_own && aMe.cars[0].leave_pigeon === true, "车主：在车上（active），现在解散会得鸽子");
const eMe = await me(eve);
check(eMe.cars[0].leave_pigeon === false, "现在就打的车，上车的人下车不算鸽子");

MAIL.sent = [];
const j3 = await post(`/v1/cars/${car1}/join`, bob, { seat: seat("20002", { mail: true }) });
check(j3.status === 200 && j3.json.slot === 3 && j3.json.departed === true, "第 3 个人上车：现在就打的车马上发车");
check(DB.one("SELECT state FROM cars WHERE id = ?", car1).state === "departed", "车的状态：发车了");
check(MAIL.sent.length === 2 && MAIL.sent.every((m) => m.kind === "departed") && MAIL.sent.some((m) => m.accountId === alice.id)
  && MAIL.sent.some((m) => m.accountId === bob.id) && MAIL.sent[0].info.mode === "匹配" && MAIL.sent[0].info.server.join() === "港服",
  "发车邮件：只发给勾了的、登录的（匿名的勾了也不发）");
check((await me(eve)).events.some((e) => e.kind === "departed"), "匿名的也收到\"发车了\"的消息");
const eDone = await me(eve);
check(eDone.departed.length === 1 && eDone.departed[0].id === car1 && eDone.departed[0].members.every((m) => /^\d+$/.test(m.oopz))
  && eDone.cars.length === 0, "刚发车的车：匿名的也看得到大家的 Oopz ID（去 Oopz 找人）");
now += 7 * HOUR;
check((await me(eve)).departed.length === 0, "发车 6 小时以后：不在\"刚发车\"里");
now -= 7 * HOUR;
check(row(alice).cars_n === 1 && row(bob).cars_n === 1, "发车：登录的人\"参加过的车\"加一");
check((await post(`/v1/cars/${car1}/join`, carol, { seat: seat("30003") })).json.error === "closed", "发了的车：不能再上");
check((await list()).cars.length === 0, "发了的车不在列表里");

// ---------- 评分 ----------
const aRate = await me(alice);
check(aRate.rate.length === 1 && aRate.rate[0].id === car1 && Object.keys(aRate.rate[0].ratings).join() === "3"
  && aRate.rate[0].members.length === 3, "能评分的车：只能评登录的队友（匿名的那个不在评分里）");
check((await post(`/v1/cars/${car1}/rate`, eve, { slot: 1, value: 5 })).json.error === "need_login", "匿名的不能评分");
check((await post(`/v1/cars/${car1}/rate`, alice, { slot: 2, value: 5 })).json.error === "bad_target", "不能评匿名的");
check((await post(`/v1/cars/${car1}/rate`, alice, { slot: 1, value: 5 })).json.error === "bad_target", "不能评自己");
check((await post(`/v1/cars/${car1}/rate`, alice, { slot: 3, value: 6 })).json.error === "bad_request", "没有 6 这个颜色");
check((await post(`/v1/cars/${car1}/rate`, alice, { slot: 3, value: 4 })).json.ok, "爱丽丝给鲍勃评金");
check(row(bob).rating_sum === 4 && row(bob).rating_n === 1, "汇总：鲍勃 1 次、合计 4");
await post(`/v1/cars/${car1}/rate`, alice, { slot: 3, value: 5 });
check(row(bob).rating_sum === 5 && row(bob).rating_n === 1, "改成红：汇总跟着改，不算两次");
await post(`/v1/cars/${car1}/rate`, alice, { slot: 3, value: 0 });
check(row(bob).rating_sum === 0 && row(bob).rating_n === 0, "改成\"没来\"：不算进平均");
await post(`/v1/cars/${car1}/rate`, alice, { slot: 3, value: 5 });
await post(`/v1/cars/${car1}/rate`, bob, { slot: 1, value: 2 });
check((await me(alice)).rate[0].rated_all === true, "评完了：rated_all");
check((await post(`/v1/cars/${car1}/rate/skip`, bob)).json.ok && (await me(bob)).rate[0].skipped, "不评了：记下");
check(s.ratingOf(row(bob)) === null, "被评不满 3 次：不显示平均");

// ---------- 申请制、预约 ----------
const t1 = now + 3 * HOUR;  // 21:00
const c2 = await post("/v1/cars", carol, { mode: "ranked", servers: ["sg", "hk"], join: "apply", start: t1, rank: [4, 6], need: [2, 3],
  seat: seat("30003", { positions: [1], identities: ["lead", "gun"], card, mail: true }) });
check(c2.status === 200 && c2.json.car.rank.join() === "4,6" && c2.json.car.need.join() === "2,3"
  && c2.json.car.members[0].positions.join() === "1" && c2.json.car.members[0].identities.join() === "lead,gun", "预约的排位车：段位范围、缺的号位、号位和身份");
check(c2.json.car.servers.join() === "hk,sg", "服务器可以多选：按港服、新加坡服……的顺序排");
const car2 = c2.json.car.id;
const c3 = await post("/v1/cars", alice, { mode: "duos", servers: ["jp"], join: "open", start: t1 + 30 * MIN, seat: seat("512638703") });
check(c3.status === 200, "爱丽丝建了一辆 21:30 的双人赛");
const car3 = c3.json.car.id;
check(c3.json.car.size === 2 && c3.json.car.rank === null && c3.json.car.need.length === 0, "双人赛：2 个人一车，没有段位范围、号位");
check((await post("/v1/cars", alice, { ...base, start: t1 + 15 * MIN })).json.error === "conflict", "21:15 再建一辆：和 21:30 的撞车");
check((await post("/v1/cars", alice, { ...base, start: t1 + 90 * MIN })).json.ok, "22:30 的：不撞（相差 1 小时）");

MAIL.sent = [];
const ap = await post(`/v1/cars/${car2}/join`, dave, { seat: seat("40004", { positions: [2], identities: ["gun"], card, mail: true }) });
check(ap.status === 200 && ap.json.applied === true && ap.json.application.state === "pending", "申请制：提交申请");
check((await post(`/v1/cars/${car2}/join`, dave, { seat: seat("40004") })).json.error === "already_applied", "已经申请过：不能再申请");
const cMe = await me(carol);
const pendingApp = cMe.cars[0].applications[0];
check(cMe.events.some((e) => e.kind === "applied" && e.pending === 1) && pendingApp && pendingApp.positions.join() === "2"
  && pendingApp.card.legends.length === 3 && pendingApp.name === null && pendingApp.oopz === undefined, "车主看得到申请（卡片、号位；昵称不能公开的不写名字；没有 Oopz ID）");
check(MAIL.sent.length === 1 && MAIL.sent[0].kind === "applied" && MAIL.sent[0].accountId === carol.id, "有人申请：给车主发邮件");
check((await me(dave)).active === true, "有申请在等：active");
check((await post(`/v1/cars/${car2}/applications/${pendingApp.id}`, dave, { accept: true })).json.error === "not_owner", "不是车主：不能同意");
const ok1 = await post(`/v1/cars/${car2}/applications/${pendingApp.id}`, carol, { accept: true });
check(ok1.json.ok && ok1.json.slot === 2 && !ok1.json.departed, "车主同意：上车（预约的车不马上发车）");
check((await me(dave)).events.some((e) => e.kind === "accepted"), "申请的人收到\"同意了\"");
check((await post(`/v1/cars/${car2}/applications/${pendingApp.id}`, carol, { accept: true })).json.error === "not_pending", "已经处理过：不能再处理");

// 2026-12-06：原子认下申请并占座。占座没成的时候申请保持 pending，不能卡在 accepted、也不能重复占座
DB.run("INSERT INTO applications (car_id, player, at, state, oopz) VALUES (?, ?, ?, 'pending', '70007')",
  car2, playerKey(dave), now);
const dupApp = DB.one("SELECT id FROM applications WHERE car_id = ? AND player = ? AND state = 'pending'", car2, playerKey(dave));
const dup = await post(`/v1/cars/${car2}/applications/${dupApp.id}`, carol, { accept: true });
check(dup.status === 409 && dup.json.error === "full"
  && DB.one("SELECT state FROM applications WHERE id = ?", dupApp.id).state === "pending"
  && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ? AND player = ?", car2, playerKey(dave)).n === 1,
  "占座没成（这个人已经在这辆车上）：409，申请保持 pending，不卡在 accepted、不重复占座");
DB.run("UPDATE applications SET state = 'closed' WHERE id = ?", dupApp.id);  // 收尾：别让它算进后面的"作废"计数

const ap2 = await post(`/v1/cars/${car2}/join`, frank, { seat: seat("60006") });
const rej = await post(`/v1/cars/${car2}/applications/${ap2.json.application.id}`, carol, { accept: false });
check(rej.json.ok && (await me(frank)).events.some((e) => e.kind === "rejected"), "车主拒绝：申请的人收到");
check((await post(`/v1/cars/${car2}/join`, frank, { seat: seat("60006") })).json.error === "blocked_car", "被拒绝过：不能再申请这辆车");
check(DB.one("SELECT card FROM applications WHERE id = ?", ap2.json.application.id).card === null, "匿名的申请：没有卡片");

const g = ACCOUNT.add("gina@example.com", "吉娜");
const ap3 = await post(`/v1/cars/${car2}/join`, g, { seat: seat("70007") });
check((await post(`/v1/applications/${ap3.json.application.id}/withdraw`, carol)).json.error === "not_pending", "别人的申请：不能撤回");
check((await post(`/v1/applications/${ap3.json.application.id}/withdraw`, g)).json.ok, "撤回自己的申请");
check((await post(`/v1/cars/${car2}/join`, g, { seat: seat("70007") })).json.applied, "撤回以后能再申请");
const gApp = DB.one("SELECT id FROM applications WHERE player = ? AND state = 'pending'", playerKey(g)).id;
now += 31 * MIN;  // 18:31
const tk1 = await tick();
check(tk1.expired === 1 && DB.one("SELECT state FROM applications WHERE id = ?", gApp).state === "expired", "30 分钟没处理：作废");
check((await me(g)).events.some((e) => e.kind === "expired"), "申请的人收到\"作废了\"");
check((await post(`/v1/cars/${car2}/join`, g, { seat: seat("70007") })).json.error === "blocked_car", "作废过：不能再申请这辆车");

// 踢人
const h = ACCOUNT.add("hank@example.com", "汉克");
await post(`/v1/cars/${car3}/join`, h, { seat: seat("80008") });
check((await post(`/v1/cars/${car3}/kick`, h, { slot: 1 })).json.error === "not_owner", "不是车主：不能踢人");
check((await post(`/v1/cars/${car3}/kick`, alice, { slot: 1 })).json.error === "bad_target", "不能踢自己");
check((await post(`/v1/cars/${car3}/kick`, alice, { slot: 2 })).json.ok, "车主踢人");
check((await me(h)).events.some((e) => e.kind === "kicked") && (await me(h)).cars.length === 0, "被踢的人收到消息、不在车上了");
check((await post(`/v1/cars/${car3}/join`, h, { seat: seat("80008") })).json.error === "blocked_car", "被踢过：不能再上这辆车");
check(row(h).pigeons === 0, "被踢不算鸽子");

// ---------- 鸽子：下车、解散 ----------
// 车主在离开打还有 2 小时以上时解散（车上有人）：不算鸽子
const i = ACCOUNT.add("ivy@example.com", "艾薇");
const c4 = await post("/v1/cars", i, { mode: "fun", servers: ["eu"], join: "open", start: now + 3 * HOUR + 14 * MIN, seat: seat("90009") });
await post(`/v1/cars/${c4.json.car.id}/join`, h, { seat: seat("80008") });
const d4 = await post(`/v1/cars/${c4.json.car.id}/leave`, i);
check(d4.json.ok && d4.json.dissolved && d4.json.pigeon === false && row(i).pigeons === 0, "离开打 2 小时以上解散：不算鸽子");
check((await me(h)).events.some((e) => e.kind === "cancelled" && e.reason === "dissolved"), "车上的人收到\"车主解散了\"");
check(!(await me(i)).events.some((e) => e.kind === "cancelled"), "解散的车主自己不收\"车取消了\"");
// 车主一个人时取消：不算
const c5 = await post("/v1/cars", i, { mode: "fun", servers: ["eu"], join: "open", start: slotIn(HOUR), seat: seat("90009") });
const d5 = await post(`/v1/cars/${c5.json.car.id}/leave`, i);
check(d5.json.pigeon === false && DB.one("SELECT end_reason FROM cars WHERE id = ?", c5.json.car.id).end_reason === "owner_cancel",
  "车主一个人时取消：不算鸽子");
// 离开打不到 2 小时、车上有人：算
const c6 = await post("/v1/cars", i, { mode: "fun", servers: ["eu"], join: "open", start: now + 89 * MIN, seat: seat("90009") });
await post(`/v1/cars/${c6.json.car.id}/join`, h, { seat: seat("80008") });
check((await me(i)).cars[0].leave_pigeon === true, "页面先知道：现在解散会得鸽子");
const d6 = await post(`/v1/cars/${c6.json.car.id}/leave`, i);
check(d6.json.pigeon === true && row(i).pigeons === 1 && row(i).cars_n === 1, "离开打不到 2 小时解散：一只鸽子，也算参加过一辆");
check((await me(i)).events.some((e) => e.kind === "pigeon" && e.why === "dissolved"), "得鸽子的人收到消息");
// 上车的人：开打前 15 分钟以内下车算，之前不算
const c7 = await post("/v1/cars", i, { mode: "fun", servers: ["eu"], join: "open", start: now + 44 * MIN, seat: seat("90009") });
await post(`/v1/cars/${c7.json.car.id}/join`, h, { seat: seat("80008") });
check((await me(h)).cars[0].leave_pigeon === false, "离开打还有 44 分钟：下车不算鸽子");
const l7 = await post(`/v1/cars/${c7.json.car.id}/leave`, h);
check(l7.json.pigeon === false && row(h).pigeons === 0, "下车：不算鸽子");
check((await me(i)).events.some((e) => e.kind === "left" && e.slot === 2), "车主收到\"有人下车\"");
await post(`/v1/cars/${c7.json.car.id}/join`, h, { seat: seat("80008") });
now += 30 * MIN;  // 19:01，离开打 14 分钟
check((await me(h)).cars[0].leave_pigeon === true, "离开打 14 分钟：下车会得鸽子");
const l7b = await post(`/v1/cars/${c7.json.car.id}/leave`, h);
check(l7b.json.pigeon === true && row(h).pigeons === 1, "开打前 15 分钟以内下车：一只鸽子");
const anonLeave = await post("/v1/cars", eve, { mode: "fun", servers: ["eu"], join: "open", start: slotIn(15 * MIN), seat: seat("10001") });
check(anonLeave.json.ok, "匿名玩家建一辆 15 分钟后的车");
await post(`/v1/cars/${anonLeave.json.car.id}/join`, frank, { seat: seat("60006") });
check((await post(`/v1/cars/${anonLeave.json.car.id}/leave`, eve)).json.pigeon === false, "匿名的解散：不记鸽子");

// ---------- 定时任务：提醒、到点 ----------
// car2：21:00 的排位车，卡萝 + 戴夫，还差 1 人
now = t1 - 16 * MIN;
await tick();
check(DB.one("SELECT reminded FROM cars WHERE id = ?", car2).reminded === 0, "开打前 16 分钟：还没提醒");
MAIL.sent = [];
now = t1 - 15 * MIN;
const tk2 = await tick();
check(tk2.reminded >= 1 && (await me(carol)).events.some((e) => e.kind === "soon" && e.missing === 1), "开打前 15 分钟：提醒，写上还差 1 人");
check(MAIL.sent.some((m) => m.kind === "soon" && m.accountId === carol.id && m.info.missing === 1)
  && !MAIL.sent.some((m) => m.accountId === dave.id && m.kind === "soon") === false, "提醒邮件：勾了的人都收到");
const tk2b = await tick();
check(tk2b.reminded === 0, "提醒只发一次");
now = t1;
const tk3 = await tick();
check(tk3.cancelled >= 1 && DB.one("SELECT end_reason FROM cars WHERE id = ?", car2).end_reason === "not_full", "到点人不齐：自动取消");
check((await me(dave)).events.some((e) => e.kind === "cancelled" && e.reason === "not_full"), "车上的人收到\"人不齐取消了\"");
check(row(carol).pigeons === 0 && row(dave).pigeons === 0, "自动取消：不给鸽子");
// car3：21:30 的双人赛，凑齐了，到点发车
const j = ACCOUNT.add("jack@example.com", "杰克");
check((await post(`/v1/cars/${car3}/join`, j, { seat: seat("11011") })).json.departed === false, "预约的车人齐了：先不发车");
now = t1 + 30 * MIN;
const tk4 = await tick();
check(tk4.departed >= 1 && DB.one("SELECT state FROM cars WHERE id = ?", car3).state === "departed", "到点、人齐：发车");
check((await me(j)).events.some((e) => e.kind === "departed"), "车上的人收到\"发车了\"");
check(!(await me(j)).events.some((e) => e.kind === "soon"), "离开打不到 15 分钟才上车的：照样没有重复提醒");

// 现在就打：车主掉线、挂满 1 小时
const k = ACCOUNT.add("kim@example.com", "金");
const c8 = await post("/v1/cars", k, { ...base, seat: seat("12012") });
now += 4 * MIN;
await me(k);  // 车主的 Evo 还在问
now += 4 * MIN;
await tick();
check(DB.one("SELECT state FROM cars WHERE id = ?", c8.json.car.id).state === "open", "车主一直在问：不取消");
now += 5 * MIN;
const tk5 = await tick();
check(tk5.cancelled >= 1 && DB.one("SELECT end_reason FROM cars WHERE id = ?", c8.json.car.id).end_reason === "owner_offline",
  "车主 5 分钟没联系服务器：取消现在就打的车");
const c9 = await post("/v1/cars", k, { ...base, seat: seat("12012") });
for (let n = 0; n < 12; n += 1) { now += 5 * MIN; await me(k); await tick(); }
check(DB.one("SELECT end_reason FROM cars WHERE id = ?", c9.json.car.id).end_reason === "expired", "挂满 1 小时：自动取消");

// ---------- 评分截止、"没来" ----------
// 三人车：两个登录的队友都点"没来"才算；双人赛一个就够；有匿名队友时只看能评的
const l = ACCOUNT.add("lin@example.com", "林");
const m = ACCOUNT.add("mo@example.com", "莫");
const n = ACCOUNT.add("ned@example.com", "奈德");
const c10 = await post("/v1/cars", l, { ...base, mode: "wildcard", seat: seat("13013") });
await post(`/v1/cars/${c10.json.car.id}/join`, m, { seat: seat("14014") });
await post(`/v1/cars/${c10.json.car.id}/join`, n, { seat: seat("15015") });
await post(`/v1/cars/${c10.json.car.id}/rate`, l, { slot: 3, value: 0 });   // 林说奈德没来
await post(`/v1/cars/${c10.json.car.id}/rate`, l, { slot: 2, value: 0 });   // 林说莫没来
await post(`/v1/cars/${c10.json.car.id}/rate`, n, { slot: 2, value: 0 });   // 奈德也说莫没来
const c11 = await post("/v1/cars", l, { ...base, mode: "duos", seat: seat("13013") });
check(c11.status === 200, "林又建了一辆双人赛（上一辆已经发车）");
await post(`/v1/cars/${c11.json.car.id}/join`, n, { seat: seat("15015") });
await post(`/v1/cars/${c11.json.car.id}/rate`, l, { slot: 2, value: 0 });   // 双人赛：林说奈德没来
now += 3 * DAY + MIN;
const tk6 = await tick();
check(tk6.settled >= 2, "评分截止：结算");
check(row(m).pigeons === 1, "两个队友都说没来：一只鸽子");
check(row(n).pigeons === 1, "只有一个队友说没来（三人车）：不算；双人赛那个算：一共一只");
check((await me(m)).events.some((e) => e.kind === "pigeon" && e.why === "no_show"), "得鸽子的人收到消息");
check((await post(`/v1/cars/${c10.json.car.id}/rate`, l, { slot: 2, value: 5 })).json.error === "rate_closed", "评分截止以后：不能再评");
check((await me(l)).rate.length === 0, "过了 3 天：不在能评分的车里");
check(s.pigeonOf(row(n)) === null && row(n).cars_n === 2, "参加不满 3 辆：不显示鸽子率");

// 被评满 3 次、参加满 3 辆：显示
const raters = [ACCOUNT.add("r1@example.com", "评一"), ACCOUNT.add("r2@example.com", "评二")];
for (const r of raters) {
  const cx = await post("/v1/cars", r, { ...base, mode: "duos", seat: seat("16016") });
  await post(`/v1/cars/${cx.json.car.id}/join`, n, { seat: seat("15015") });
  await post(`/v1/cars/${cx.json.car.id}/rate`, r, { slot: 2, value: 3 });
}
await post(`/v1/cars/${c10.json.car.id}/rate`, n, { slot: 1, value: 4 }).catch(() => {});
const nRow = row(n);
check(nRow.cars_n === 4 && s.pigeonOf(nRow).rate === 0.25 && s.pigeonOf(nRow).pigeons === 1, "参加满 3 辆：鸽子率 1 ÷ 4 = 25%");
const r3 = ACCOUNT.add("r3@example.com", "评三");
const cy = await post("/v1/cars", r3, { ...base, mode: "duos", seat: seat("17017") });
await post(`/v1/cars/${cy.json.car.id}/join`, n, { seat: seat("15015") });
await post(`/v1/cars/${cy.json.car.id}/rate`, r3, { slot: 2, value: 5 });
const rate3 = s.ratingOf(row(n));
check(rate3 && rate3.n === 3 && rate3.color === 4 && rate3.avg === 3.67, "被评满 3 次：平均 3.67，显示成金");
const cz = await post("/v1/cars", n, { ...base, seat: seat("15015") });
const pubN = (await list()).cars.find((c) => c.id === cz.json.car.id).members[0];
check(pubN.rating.color === 4 && pubN.rating.n === 3 && pubN.pigeon.rate === 0.2, "公开的列表里带评分颜色和鸽子率");
check(!JSON.stringify(await list()).includes("评三"), "公开的列表不露出谁评了谁");
await post(`/v1/cars/${cz.json.car.id}/leave`, n);

// ---------- 消息 since、上限 ----------
const evs = await me(alice, 0);
const last = evs.last_event;
check(evs.events.length > 0 && evs.events.every((e) => e.id <= last) && (await me(alice, last)).events.length === 0, "since：只回以后的消息");
const p = ACCOUNT.add("pat@example.com", "帕特");
for (let x = 0; x < s.MAX_OWNED; x += 1) {
  await post("/v1/cars", p, { ...base, start: now + (x + 2) * 2 * HOUR - (now % (15 * MIN)), seat: seat("18018") });
}
check((await post("/v1/cars", p, { ...base, start: now + 20 * HOUR - (now % (15 * MIN)), seat: seat("18018") })).json.error
  === "too_many_owned", `自己建的车最多 ${s.MAX_OWNED} 辆`);

// 邮件：一天上限、发不出去不影响
MAIL.sent = [];
DB.run("DELETE FROM mails");
const p2 = ACCOUNT.add("pia@example.com", "皮娅");
for (let x = 0; x < s.MAIL_PER_DAY; x += 1) DB.run("INSERT INTO mails (player, at) VALUES (?, ?)", `a:${p2.id}`, now);
const q = ACCOUNT.add("quinn@example.com", "奎因");
const cq = await post("/v1/cars", p2, { ...base, mode: "duos", join: "apply", start: now + 30 * HOUR - (now % (15 * MIN)),
  seat: seat("18018", { mail: true }) });
await post(`/v1/cars/${cq.json.car.id}/join`, q, { seat: seat("19019") });
check(cq.json.ok && !MAIL.sent.some((x) => x.accountId === p2.id), `一天已经发了 ${s.MAIL_PER_DAY} 封：不再发`);
MAIL.broken = true;
const quiet = console.error;
console.error = () => {};  // 发信出错时 squad.js 会写一行错误，这里是故意的
DB.run("DELETE FROM mails");
const cqApp = DB.one("SELECT id FROM applications WHERE player = ? AND state = 'pending'", `a:${q.id}`).id;
await post(`/v1/applications/${cqApp}/withdraw`, q);
check((await post(`/v1/cars/${cq.json.car.id}/join`, q, { seat: seat("19019") })).json.applied, "发信出错：申请照样成功");

// 2026-12-06：一辆车上同时挂着的申请有上限（以前只限"每个人挂几个"——换一把 43 位随机钥匙就是新玩家，
// 1000 个钥匙各申请一次就能把车主的 /v1/me 灌成 187 KB，还会把"发车了"的通知挤到后面）
{
  const flooder = ACCOUNT.add("flood@example.com", "车主");
  const made = await post("/v1/cars", flooder, { ...base, mode: "duos", join: "apply",
    start: now + 40 * HOUR - (now % (15 * MIN)), seat: seat("70707") });
  const carId = made.json.car.id;
  let accepted = 0;
  let refused = null;
  for (let i = 0; i < s.MAX_PENDING_PER_CAR + 5; i += 1) {
    const r = await post(`/v1/cars/${carId}/join`, anon(), { seat: seat(`8${String(i).padStart(4, "0")}`) });
    if (r.json.ok) accepted += 1;
    else if (refused === null) refused = r;
  }
  const listed = (await me(flooder)).cars.find((c) => c.id === carId);
  check(accepted === s.MAX_PENDING_PER_CAR && refused?.status === 429 && refused?.json.error === "too_many_pending"
    && listed.applications.length === s.MAX_PENDING_PER_CAR,
    `一辆车上挂着的申请有上限：收了 ${accepted} 条，第 ${accepted + 1} 条被拒（车主看得到 ${listed.applications.length} 条）`);
}
MAIL.broken = false;
console.error = quiet;

// ---------- 拉黑 ----------
DB.run("UPDATE players SET banned = 1 WHERE player = ?", `a:${q.id}`);
check((await post("/v1/cars", q, base)).json.error === "banned", "被拉黑：不能建车");
check((await post(`/v1/cars/${cz.json.car.id}/join`, q, { seat: seat("19019") })).json.error === "banned", "被拉黑：不能上车");
check((await me(q)).me.banned === true, "被拉黑：Evo 知道");

// ---------- 注销 ----------
const r = ACCOUNT.add("rae@example.com", "瑞");
const cr = await post("/v1/cars", r, { ...base, mode: "duos", seat: seat("21021") });
await post(`/v1/cars/${cr.json.car.id}/join`, l, { seat: seat("13013") });   // 发车了
await post(`/v1/cars/${cr.json.car.id}/rate`, r, { slot: 2, value: 5 });
const lBefore = row(l).rating_n;
const cr2 = await post("/v1/cars", r, { ...base, start: now + 4 * HOUR - (now % (15 * MIN)), seat: seat("21021") });
await post(`/v1/cars/${cr2.json.car.id}/join`, m, { seat: seat("14014") });
const del = await s.deleteAccount(env, r.id, now);
check(del.ok && del.cars === 1, "注销：建的车取消");
check(DB.one("SELECT end_reason FROM cars WHERE id = ?", cr2.json.car.id).end_reason === "account_deleted"
  && (await me(m)).events.some((e) => e.kind === "cancelled" && e.reason === "account_deleted"), "车上的人收到\"车取消了\"");
check(row(l).rating_n === lBefore - 1, "注销：给别人的评分从汇总里去掉");
check(!DB.one("SELECT 1 AS x FROM players WHERE player = ?", `a:${r.id}`) && !DB.one("SELECT 1 AS x FROM members WHERE player = ?", `a:${r.id}`)
  && !DB.one("SELECT 1 AS x FROM ratings WHERE rater = ?", `a:${r.id}`), "注销：这个人的东西都删了");
check((await s.deleteAccount(env, r.id, now)).ok, "注销能重复调");
let threw = false;
try { await s.deleteAccount(env, "not-an-id", now); } catch { threw = true; }
check(threw, "账户编号格式不对：报错");

// ---------- 删旧数据 ----------
now += 31 * DAY;
await tick();
check(DB.one("SELECT COUNT(*) AS n FROM cars WHERE id = ?", car1).n === 0 && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ?", car1).n === 0
  && DB.one("SELECT COUNT(*) AS n FROM events WHERE at < ?", now - 30 * DAY).n === 0, "30 天以前结束的车、消息：删掉");
check(row(bob).rating_n === 1 && row(alice).cars_n >= 1, "汇总还在");

// ---------- 限速、缓存 ----------
const slow = { ...env, WRITE_LIMITER: new FakeLimiter(0) };
const res = await s.handle(new Request("https://squad.test/v1/cars", { method: "POST", body: "{}", headers: { Authorization: `Bearer ${alice.token}` } }), slow, now);
check(res.status === 429, "改得太快：429");

// 匿名身份是玩家自己生成的（X-Evo-Squad-Key）：换一个串就是新玩家，不能靠换串绕过限速（2026-12-06）
const perIp = { ...env, WRITE_LIMITER: new FakeLimiter(1) };
const rawPost = (headers, bound) => s.handle(new Request("https://squad.test/v1/cars", {
  method: "POST", body: "{}", headers: { "CF-Connecting-IP": "203.0.113.9", ...headers },
}), bound, now);
const firstAnon = (await rawPost({ "X-Evo-Squad-Key": anon().key }, perIp)).status;
const secondAnon = (await rawPost({ "X-Evo-Squad-Key": anon().key }, perIp)).status;
check(firstAnon !== 429 && secondAnon === 429, "匿名的换个钥匙也按真实 IP 限速（换串绕不过去）");
const signedBound = { ...env, WRITE_LIMITER: new FakeLimiter(1) };
await rawPost({ Authorization: `Bearer ${ACCOUNT.add("ipcheck1@example.com", "甲").token}` }, signedBound);
await rawPost({ Authorization: `Bearer ${ACCOUNT.add("ipcheck2@example.com", "乙").token}` }, signedBound);
check([...signedBound.WRITE_LIMITER.counts.keys()].every((k) => !k.startsWith("ip:")),
  "登录的只按账户编号限速，不按 IP（同一个 IP 后面可能坐着好几个人）");
cache.clear();
await call("/v1/cars", null);
const n1 = DB.one("SELECT COUNT(*) AS n FROM cars WHERE state = 'open'").n;
await post("/v1/cars", ACCOUNT.add("z@example.com", "Z"), { ...base, start: now + 2 * HOUR - (now % (15 * MIN)), seat: seat("99099") });
const cachedList = (await call("/v1/cars", null)).json;
check(cachedList.cars.length === n1, `公开的列表缓存 ${s.CACHE_SECONDS} 秒`);
check((await call("/v1/cars?from=abc", null)).status === 400, "时间参数不对：400");
cache.clear();
const cal = (await call(`/v1/cars?from=${now}&to=${now + 3 * HOUR}`, null)).json;
check(cal.cars.length >= 1 && cal.cars.every((c) => c.start !== null && c.start >= now && c.start < now + 3 * HOUR), "日历：只给这段时间里的预约车");

// ---------- 同意申请的边界、并发与异常 ----------
async function postWithEnv(path, who, body, customEnv) {
  const auth = who.signed ? { Authorization: `Bearer ${who.token}` } : { "X-Evo-Squad-Key": who.key };
  const res = await s.handle(new Request("https://squad.test" + path, {
    method: "POST", body: JSON.stringify(body),
    headers: { ...auth, "CF-Connecting-IP": "203.0.113.9" },
  }), customEnv, now);
  return { status: res.status, json: await res.json() };
}
function withBeforeBatch(fn) {
  let armed = true;
  return {
    ...env,
    DB: {
      prepare: (sql) => DB.prepare(sql),
      async batch(list) {
        if (armed) { armed = false; await fn(); }
        return DB.batch(list);
      },
    },
  };
}

// 1) 车已满员（预约双人车人齐后仍 open）：同意另一份申请回 409 full，申请保持 pending、不超员
const ownFull = ACCOUNT.add("own-full@example.com", "满车车主");
const appFull1 = ACCOUNT.add("app-full1@example.com", "满车甲");
const appFull2 = ACCOUNT.add("app-full2@example.com", "满车乙");
const carFull = (await post("/v1/cars", ownFull, {
  ...base, mode: "duos", join: "apply", start: slotIn(5 * HOUR), seat: seat("31001"),
})).json.car.id;
const af1 = (await post(`/v1/cars/${carFull}/join`, appFull1, { seat: seat("31002") })).json.application.id;
const af2 = (await post(`/v1/cars/${carFull}/join`, appFull2, { seat: seat("31003") })).json.application.id;
const okFull1 = await post(`/v1/cars/${carFull}/applications/${af1}`, ownFull, { accept: true });
const rejFull2 = await post(`/v1/cars/${carFull}/applications/${af2}`, ownFull, { accept: true });
check(okFull1.status === 200 && okFull1.json.slot === 2 && !okFull1.json.departed
  && rejFull2.status === 409 && rejFull2.json.error === "full"
  && DB.one("SELECT state FROM applications WHERE id = ?", af2).state === "pending"
  && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ?", carFull).n === 2,
"车已满员时同意申请：409 full，保持 pending、不超员");

// 2) 车已解散后同意申请：回 409 closed，死车上不留 pending/accepted
const ownClosed = ACCOUNT.add("own-closed@example.com", "解散车主");
const appClosed = ACCOUNT.add("app-closed@example.com", "解散申请");
const carClosed = (await post("/v1/cars", ownClosed, {
  ...base, mode: "duos", join: "apply", start: slotIn(6 * HOUR), seat: seat("32001"),
})).json.car.id;
const acId = (await post(`/v1/cars/${carClosed}/join`, appClosed, { seat: seat("32002") })).json.application.id;
await post(`/v1/cars/${carClosed}/leave`, ownClosed);
const accClosed = await post(`/v1/cars/${carClosed}/applications/${acId}`, ownClosed, { accept: true });
check(accClosed.status === 409 && accClosed.json.error === "closed" && accClosed.json.state === "cancelled"
  && DB.one("SELECT state FROM applications WHERE id = ?", acId).state === "closed"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carClosed, playerKey(appClosed)),
"车已解散后同意申请：409 closed，保持 closed、不留幽灵 pending/accepted");

// 3) 并发解散交错（已过 openCar/pending 检查、事务前整车被解散）：回 409 closed，不覆盖为 accepted 也不留幽灵 pending
const ownRace1 = ACCOUNT.add("own-race1@example.com", "并发解散车主");
const appRace1 = ACCOUNT.add("app-race1@example.com", "并发解散申请");
const carRace1 = (await post("/v1/cars", ownRace1, {
  ...base, mode: "duos", join: "apply", start: slotIn(7 * HOUR), seat: seat("33001"),
})).json.car.id;
const ar1Id = (await post(`/v1/cars/${carRace1}/join`, appRace1, { seat: seat("33002") })).json.application.id;
const raceDissolve = await postWithEnv(
  `/v1/cars/${carRace1}/applications/${ar1Id}`, ownRace1, { accept: true },
  withBeforeBatch(() => post(`/v1/cars/${carRace1}/leave`, ownRace1)),
);
check(raceDissolve.status === 409 && raceDissolve.json.error === "closed" && raceDissolve.json.state === "cancelled"
  && DB.one("SELECT state FROM applications WHERE id = ?", ar1Id).state === "closed"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carRace1, playerKey(appRace1)),
"并发解散交错（含 closeApplications）：409 closed，不改回 accepted 也不留幽灵 pending");

// 4) 并发关车中途交错（cancel 刚把 cars.state 改为 cancelled，尚未执行 closeApplications）：
//    decide 事务不把申请临时改 accepted，回 409 closed，随后 closeApplications 能正常关闭且 busy 不误拦
const ownRace2 = ACCOUNT.add("own-race2@example.com", "半关车主");
const appRace2 = ACCOUNT.add("app-race2@example.com", "半关申请");
const carRace2 = (await post("/v1/cars", ownRace2, {
  ...base, mode: "duos", join: "apply", start: slotIn(8 * HOUR), seat: seat("34001"),
})).json.car.id;
const ar2Id = (await post(`/v1/cars/${carRace2}/join`, appRace2, { seat: seat("34002") })).json.application.id;
const raceMidCancel = await postWithEnv(
  `/v1/cars/${carRace2}/applications/${ar2Id}`, ownRace2, { accept: true },
  withBeforeBatch(() => {
    DB.run("UPDATE cars SET state = 'cancelled', end_reason = 'dissolved', ended_at = ? WHERE id = ?", now, carRace2);
  }),
);
const canCreateOther = await post("/v1/cars", appRace2, { ...base, start: slotIn(8 * HOUR), seat: seat("34002") });
const closeHit = DB.prepare("UPDATE applications SET state = 'closed' WHERE car_id = ? AND state = 'pending'").bind(carRace2);
const closedAfter = await closeHit.run();
check(raceMidCancel.status === 409 && raceMidCancel.json.error === "closed" && raceMidCancel.json.state === "cancelled"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carRace2, playerKey(appRace2))
  && canCreateOther.status === 200
  && closedAfter.meta.changes === 1
  && DB.one("SELECT state FROM applications WHERE id = ?", ar2Id).state === "closed",
"并发关车中途交错（closeApplications 前）：409 closed、不漏关、也不阻塞申请人同时段建车");

// 5) 并发满员发车交错（现在就打的双人车同时同意两个申请，先者满员发车并关闭其余申请）：后者回 409 closed 且不留幽灵 pending
const ownDep = ACCOUNT.add("own-dep@example.com", "发车车主");
const appDep1 = ACCOUNT.add("app-dep1@example.com", "发车甲");
const appDep2 = ACCOUNT.add("app-dep2@example.com", "发车乙");
const carDep = (await post("/v1/cars", ownDep, {
  ...base, mode: "duos", join: "apply", start: null, seat: seat("35001"),
})).json.car.id;
const ad1 = (await post(`/v1/cars/${carDep}/join`, appDep1, { seat: seat("35002") })).json.application.id;
const ad2 = (await post(`/v1/cars/${carDep}/join`, appDep2, { seat: seat("35003") })).json.application.id;
const raceDepart = await postWithEnv(
  `/v1/cars/${carDep}/applications/${ad2}`, ownDep, { accept: true },
  withBeforeBatch(() => post(`/v1/cars/${carDep}/applications/${ad1}`, ownDep, { accept: true })),
);
check(raceDepart.status === 409 && raceDepart.json.error === "closed" && raceDepart.json.state === "departed"
  && DB.one("SELECT state FROM cars WHERE id = ?", carDep).state === "departed"
  && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ?", carDep).n === 2
  && DB.one("SELECT state FROM applications WHERE id = ?", ad1).state === "accepted"
  && DB.one("SELECT state FROM applications WHERE id = ?", ad2).state === "closed"
  && (await me(appDep2)).events.some((e) => e.kind === "app_closed" && e.application === ad2),
"并发满员发车交错：后者 409 closed，不超员、申请保持 closed 并收到 app_closed");

// 6) 申请已撤回（同步 & 并发交错）：回 409 not_pending，不改回 accepted 也不占座
const ownWd = ACCOUNT.add("own-wd@example.com", "撤回车主");
const appWd1 = ACCOUNT.add("app-wd1@example.com", "撤回甲");
const appWd2 = ACCOUNT.add("app-wd2@example.com", "撤回乙");
const carWd = (await post("/v1/cars", ownWd, {
  ...base, join: "apply", start: slotIn(9 * HOUR), seat: seat("36001"),
})).json.car.id;
const aw1 = (await post(`/v1/cars/${carWd}/join`, appWd1, { seat: seat("36002") })).json.application.id;
await post(`/v1/applications/${aw1}/withdraw`, appWd1);
const accWd1 = await post(`/v1/cars/${carWd}/applications/${aw1}`, ownWd, { accept: true });
check(accWd1.status === 409 && accWd1.json.error === "not_pending" && accWd1.json.state === "withdrawn"
  && DB.one("SELECT state FROM applications WHERE id = ?", aw1).state === "withdrawn",
"申请已撤回后同意：409 not_pending，不改回 accepted");

const aw2 = (await post(`/v1/cars/${carWd}/join`, appWd2, { seat: seat("36003") })).json.application.id;
const raceWd = await postWithEnv(
  `/v1/cars/${carWd}/applications/${aw2}`, ownWd, { accept: true },
  withBeforeBatch(() => post(`/v1/applications/${aw2}/withdraw`, appWd2)),
);
check(raceWd.status === 409 && raceWd.json.error === "not_pending" && raceWd.json.state === "withdrawn"
  && DB.one("SELECT state FROM applications WHERE id = ?", aw2).state === "withdrawn"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carWd, playerKey(appWd2)),
"并发撤回交错（查完 pending 后撤回）：409 not_pending，不改回 accepted 也不占座");

// 7) 并发双击同意且申请人随后下车：第二个请求看到已是 accepted，不得错误重新占座
const ownRe = ACCOUNT.add("own-re@example.com", "重占车主");
const appRe = ACCOUNT.add("app-re@example.com", "重占申请");
const carRe = (await post("/v1/cars", ownRe, {
  ...base, join: "apply", start: slotIn(10 * HOUR), seat: seat("37001"),
})).json.car.id;
const areId = (await post(`/v1/cars/${carRe}/join`, appRe, { seat: seat("37002") })).json.application.id;
const raceReSeat = await postWithEnv(
  `/v1/cars/${carRe}/applications/${areId}`, ownRe, { accept: true },
  withBeforeBatch(async () => {
    await post(`/v1/cars/${carRe}/applications/${areId}`, ownRe, { accept: true });
    await post(`/v1/cars/${carRe}/leave`, appRe);
  }),
);
check(raceReSeat.status === 409 && raceReSeat.json.error === "not_pending" && raceReSeat.json.state === "accepted"
  && DB.one("SELECT state FROM applications WHERE id = ?", areId).state === "accepted"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carRe, playerKey(appRe))
  && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ?", carRe).n === 1,
"并发双击同意且申请人已下车：409 not_pending，不错误重新占座");

// 8) 占座阶段 D1 抛异常：整批事务回滚，申请保持 pending（不卡死在 accepted/accepting），重试可成功
const ownErr = ACCOUNT.add("own-err@example.com", "异常车主");
const appErr = ACCOUNT.add("app-err@example.com", "异常申请");
const carErr = (await post("/v1/cars", ownErr, {
  ...base, join: "apply", start: slotIn(11 * HOUR), seat: seat("38001"),
})).json.car.id;
const aerrId = (await post(`/v1/cars/${carErr}/join`, appErr, { seat: seat("38002") })).json.application.id;
const failSeatEnv = {
  ...env,
  DB: {
    prepare: (sql) => DB.prepare(sql),
    batch: (list) => DB.batch(list.map((st, idx) => (
      idx === 1 ? { exec() { throw new Error("D1_ERROR: simulated seat failure"); } } : st
    ))),
  },
};
const quietErr = console.error;
console.error = () => {};
let errRes;
try {
  errRes = await postWithEnv(`/v1/cars/${carErr}/applications/${aerrId}`, ownErr, { accept: true }, failSeatEnv);
} finally {
  console.error = quietErr;
}
check(errRes.status === 500 && errRes.json.error === "server_error"
  && DB.one("SELECT state FROM applications WHERE id = ?", aerrId).state === "pending"
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carErr, playerKey(appErr)),
"占座阶段 D1 抛异常：500，事务整批回滚，申请保持 pending（不卡死在 accepted/accepting）");
const retryOk = await post(`/v1/cars/${carErr}/applications/${aerrId}`, ownErr, { accept: true });
check(retryOk.status === 200 && retryOk.json.ok && retryOk.json.slot === 2
  && DB.one("SELECT state FROM applications WHERE id = ?", aerrId).state === "accepted",
"D1 异常回滚后重试同意：正常占座并落定 accepted");

// 9) seatInto 改用 INSERT ... RETURNING slot 后，并发自由加入撞满员正常回 409 full（不因空行抛 TypeError）
const ownJoin = ACCOUNT.add("own-join@example.com", "自由车主");
const jRace1 = ACCOUNT.add("jrace1@example.com", "自由甲");
const jRace2 = ACCOUNT.add("jrace2@example.com", "自由乙");
const carJoin = (await post("/v1/cars", ownJoin, {
  ...base, mode: "duos", join: "open", start: slotIn(12 * HOUR), seat: seat("39001"),
})).json.car.id;
let armedJoin = true;
const raceJoinEnv = {
  ...env,
  DB: {
    prepare(sql) {
      const st = DB.prepare(sql);
      if (armedJoin && /INSERT INTO members/i.test(sql)) {
        const wrap = (inner) => ({
          bind: (...a) => wrap(inner.bind(...a)),
          async first() {
            if (armedJoin) {
              armedJoin = false;
              await post(`/v1/cars/${carJoin}/join`, jRace1, { seat: seat("39002") });
            }
            return inner.first();
          },
        });
        return wrap(st);
      }
      return st;
    },
    batch: (list) => DB.batch(list),
  },
};
const raceJoin = await postWithEnv(`/v1/cars/${carJoin}/join`, jRace2, { seat: seat("39003") }, raceJoinEnv);
check(raceJoin.status === 409 && raceJoin.json.error === "full"
  && DB.one("SELECT COUNT(*) AS n FROM members WHERE car_id = ?", carJoin).n === 2
  && !DB.one("SELECT 1 AS x FROM members WHERE car_id = ? AND player = ?", carJoin, playerKey(jRace2)),
"seatInto 并发占座失败（RETURNING slot 空结果）：409 full、无空值异常、不超员");

check(DB.one("SELECT COUNT(*) AS n FROM applications WHERE state = 'accepting'").n === 0,
  "所有场景结束后不残留临时状态 accepting");

console.log(failed ? `\n${failed} 项没通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
