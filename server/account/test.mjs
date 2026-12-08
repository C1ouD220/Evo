// 账户服务器（worker.js）的测试：node server/account/test.mjs（不用 wrangler、不联网）。
// 假的 D1（node:sqlite 内存数据库，表照 schema.sql）、假的 R2、假的限速、假的发信：
// 发验证码和限频、登录（新建账户、输错、过期、作废）、登录钥匙、改昵称、换邮箱、退出、云备份（上传、只留 7 天、列出、下载、别人拿不到）、
// 注销、定时清理；Cloudflare 额度用完时换腾讯云邮件推送（假的 fetch）、腾讯云签名（拿官方文档的示例核对）。
// 2026-12-04 安全修复加的：同时来的请求猜验证码、兑现同一个验证码，24 小时输错锁定，所有邮箱的发信上限，IPv6 按 /64 限速，
// 换邮箱不泄露邮箱注册过没有，撞上 UNIQUE(email)，备份只能传登录的那台电脑、所有电脑加起来的上限。

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker, { NICK_WAIT_MS, beijingTime, squadMail, squadMailBody, FAILS_PER_DAY, GLOBAL_PER_DAY, GLOBAL_PER_HOUR, KEEP_DAYS, MAX_BACKUP_TOTAL, MAX_TRIES, SENDS_PER_HOUR, cleanEmail,
  cleanText, newCode, newToken, oneEditApart, sha256, tc3Sign } from "./worker.js";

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
        if (/\bRETURNING\b/i.test(sql)) {
          const results = stmt.all(...args).map((r) => ({ ...r }));
          return { results, meta: { changes: results.length } };
        }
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

class FakeR2 {
  constructor() { this.objects = new Map(); }
  async put(key, body, options = {}) {
    this.objects.set(key, { body: new Uint8Array(body), customMetadata: options.customMetadata || {} });
    return { key };
  }
  async get(key) {
    const o = this.objects.get(key);
    return o ? { body: o.body, size: o.body.length, customMetadata: o.customMetadata } : null;
  }
  async delete(keys) { for (const k of [].concat(keys)) this.objects.delete(k); }
  async list({ prefix = "", cursor } = {}) {
    const keys = [...this.objects.keys()].filter((k) => k.startsWith(prefix)).sort();
    const start = cursor ? Number(cursor) : 0;
    const page = keys.slice(start, start + 3);  // 一页 3 个：顺便测翻页
    const sizeOf = (o) => o.fakeSize ?? o.body.length;  // fakeSize：测总数上限时假装很大，不真占内存
    return {
      objects: page.map((key) => ({ key, size: sizeOf(this.objects.get(key)), customMetadata: this.objects.get(key).customMetadata })),
      truncated: start + 3 < keys.length, cursor: String(start + 3),
    };
  }
}

class FakeLimiter {
  constructor(limit) { this.limit_ = limit; this.counts = new Map(); }
  async limit({ key }) {
    const n = (this.counts.get(key) ?? 0) + 1;
    this.counts.set(key, n);
    return { success: n <= this.limit_ };
  }
}

class FakeEmail {
  constructor() { this.sent = []; this.error = null; }
  async send(message) {
    if (this.error) {
      const e = new Error("fail");
      e.code = this.error;
      throw e;
    }
    this.sent.push(message);
    return { messageId: String(this.sent.length) };
  }
  lastCode(to) {
    const m = [...this.sent].reverse().find((x) => x.to === to);
    return m ? /(\d{6})/.exec(m.subject)[1] : null;
  }
}

let failed = 0;
function check(ok, what) {
  console.log(`${ok ? "✓" : "✗"} ${what}`);
  if (!ok) failed += 1;
}

function newEnv() {
  return { DB: new FakeD1(), SYNC: new FakeR2(), EMAIL: new FakeEmail(), CODE_LIMITER: new FakeLimiter(100),
           LOGIN_LIMITER: new FakeLimiter(100), API_LIMITER: new FakeLimiter(1000) };
}

let ipCounter = 0;
async function call(env, method, path, { body, token, headers = {}, raw = false } = {}) {
  ipCounter += 1;
  const init = { method, headers: { "CF-Connecting-IP": `198.51.100.${ipCounter % 250}`, ...headers } };
  if (token) init.headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) {
    init.body = body instanceof Uint8Array ? body : JSON.stringify(body);
    if (!(body instanceof Uint8Array)) init.headers["Content-Type"] = "application/json";
  }
  const res = await worker.fetch(new Request(`https://account.test${path}`, init), env);
  if (raw) return res;
  return [res.status, JSON.parse(await res.text())];
}

const DEVICE_A = "a".repeat(32);
const DEVICE_B = "b".repeat(32);

async function signIn(env, email, device = DEVICE_A, extra = {}) {
  await call(env, "POST", "/v1/code", { body: { email } });
  const code = env.EMAIL.lastCode(cleanEmail(email));
  return call(env, "POST", "/v1/login", { body: { email, code, device, label: "台式机", ...extra } });
}

function gzipBytes(size = 200) {
  const out = new Uint8Array(size);
  out.set([0x1f, 0x8b, 0x08, 0x00]);
  for (let i = 4; i < size; i += 1) out[i] = (i * 13) % 256;
  return out;
}

// ---------- 小工具 ----------
check(/^\d{6}$/.test(newCode()), "验证码是 6 位数字");
check(/^[A-Za-z0-9_-]{43}$/.test(newToken()), "登录钥匙 43 个字母数字");
check(cleanEmail("  Foo.Bar@QQ.com ") === "foo.bar@qq.com", "邮箱去空格、转小写");
check(cleanEmail("foo@bar") === null && cleanEmail("没有艾特") === null && cleanEmail(42) === null, "格式不对的邮箱不收");
check(["1234@qq.cpm", "1234@qq.coom", "1234@qq.cim", "a@icoud.com", "a@gamil.com", "a@gmai.com", "a@163.con", "a@126.co",
       "a@qq.cm", "a@outlok.com", "a@hotmial.com", "a@foxmail.con"].every((e) => cleanEmail(e) === null),
      "常用邮箱的后缀写错一个字（上线第一天退信里的 qq.cpm、qq.coom、qq.cim、icoud.com 等）：不收");
check(["1234@qq.com'", "a b@qq.com", "\"a\"@qq.com", ".a@qq.com", "a.@qq.com", "a..b@qq.com", "a@qq..com", "a@-qq.com",
       "a@qq.c0m"].every((e) => cleanEmail(e) === null), "带引号、空格，点的位置不对，后缀里有数字：不收");
check(["12345@qq.com", "a.b_c-d+e@gmail.com", "x%y@outlook.com", "a@vip.qq.com", "a@vip.163.com", "a@foxmail.com", "a@sina.cn",
       "a@sina.com", "a@live.cn", "a@hotmail.co.uk", "a@yahoo.co.jp", "a@mail.com", "a@email.com", "a@ymail.com", "a@188.com",
       "a@zhuxiaole.org", "a@2980.com", "a@88.com", "a@stu.pku.edu.cn", "a@example.xn--fiqs8s", "a@b.com"]
        .every((e) => cleanEmail(e) === e), "真的邮箱照收（大学、别家邮箱、和常用邮箱差一个字的 mail.com 等）");
check(oneEditApart("qq.cpm", "qq.com") && oneEditApart("qq.coom", "qq.com") && oneEditApart("gamil.com", "gmail.com")
      && oneEditApart("icoud.com", "icloud.com") && !oneEditApart("qq.com", "qq.com") && !oneEditApart("126.com", "163.com"),
      "差一个字：错、多、少、颠倒都算，一样的不算，差两个不算");
check(cleanText("  黄​指\n导  ", 16) === "黄指 导", "去掉看不见的字符、空白合成一个");
check(cleanText("一二三四五六七八九十一二三四五六七", 16).length === 16, "太长截到 16 个字");

// ---------- 发验证码 ----------
{
  const env = newEnv();
  const [s1, r1] = await call(env, "POST", "/v1/code", { body: { email: "Player@QQ.com" } });
  check(s1 === 200 && r1.ok && r1.wait === 60, "发验证码：回 ok 和 60 秒");
  const mail = env.EMAIL.sent[0];
  check(mail.to === "player@qq.com" && mail.from.email === "noreply@evotracker.cn" && /\d{6}/.test(mail.text), "信发给小写的邮箱、带验证码");
  check(mail.text.includes("APEX 爱好家") && mail.html.includes("APEX 爱好家") && mail.subject.startsWith("Evo 登录验证码："),
        "信里有口号\"APEX 爱好家\"（纯文字和网页两种都有），标题不变");
  const row = env.DB.rows("SELECT * FROM codes")[0];
  check(row && row.purpose === "login" && row.h.length === 64 && !row.h.includes(env.EMAIL.lastCode("player@qq.com")), "只存验证码的 SHA-256");
  const [s2, r2] = await call(env, "POST", "/v1/code", { body: { email: "player@qq.com" } });
  check(s2 === 429 && r2.error === "too_often" && r2.wait > 0 && r2.wait <= 60, "1 分钟内再要：too_often，告诉还要等几秒");
  const [s3, r3] = await call(env, "POST", "/v1/code", { body: { email: "不对" } });
  check(s3 === 400 && r3.error === "bad_email", "邮箱格式不对：bad_email");
  const sentBefore = env.EMAIL.sent.length;
  const [s3b, r3b] = await call(env, "POST", "/v1/code", { body: { email: "12345@qq.cpm" } });
  check(s3b === 400 && r3b.error === "bad_email" && env.EMAIL.sent.length === sentBefore
        && env.DB.rows("SELECT * FROM code_sends WHERE email = '12345@qq.cpm'").length === 0,
        "后缀写错（qq.cpm）：bad_email，不发信、不记发信记录");
  // 1 小时最多 SENDS_PER_HOUR 次：把上一次发送挪到 2 分钟前，模拟隔一会儿再要
  for (let i = 1; i < SENDS_PER_HOUR; i += 1) {
    env.DB.db.prepare("UPDATE codes SET sent_at = sent_at - 120000").run();
    await call(env, "POST", "/v1/code", { body: { email: "player@qq.com" } });
  }
  env.DB.db.prepare("UPDATE codes SET sent_at = sent_at - 120000").run();
  const [s4, r4] = await call(env, "POST", "/v1/code", { body: { email: "player@qq.com" } });
  check(s4 === 429 && r4.error === "too_often" && r4.wait > 60, `1 小时第 ${SENDS_PER_HOUR + 1} 次：too_often（等 ${r4.wait} 秒）`);
  check(env.EMAIL.sent.length === SENDS_PER_HOUR, `一共只发了 ${SENDS_PER_HOUR} 封`);

  env.EMAIL.error = "E_DELIVERY_FAILED";
  const [s5, r5] = await call(env, "POST", "/v1/code", { body: { email: "other@163.com" } });
  check(s5 === 503 && r5.error === "send_failed" && env.DB.rows("SELECT * FROM codes WHERE email = 'other@163.com'").length === 0,
        "发信失败：send_failed，不存验证码");
  check(env.DB.rows("SELECT * FROM code_sends WHERE email = 'other@163.com'").length === 1, "发信失败也记一次发信记录");
  env.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
  const [, r6] = await call(env, "POST", "/v1/code", { body: { email: "third@163.com" } });
  check(r6.error === "busy", "发信额度用完：busy");
  env.EMAIL.error = null;
  const [s7, r7] = await call(env, "POST", "/v1/code", { body: { email: "x@y.com" }, headers: {} });
  check(s7 === 200 && r7.ok, "换一个邮箱照样能发");

  const limitedEnv = { ...newEnv(), CODE_LIMITER: new FakeLimiter(0) };
  const [s8, r8] = await call(limitedEnv, "POST", "/v1/code", { body: { email: "a@b.com" } });
  check(s8 === 429 && r8.error === "too_often" && limitedEnv.EMAIL.sent.length === 0, "同一个 IP 发得太多：too_often，不发信");
  const noMail = { ...newEnv(), EMAIL: undefined };
  const [s9, r9] = await call(noMail, "POST", "/v1/code", { body: { email: "a@b.com" } });
  check(s9 === 503 && r9.error === "send_failed", "没有发信绑定：send_failed");
}

// ---------- 腾讯云签名：拿官方文档（https://cloud.tencent.com/document/api/213/30654）的示例核对 ----------
// 示例的密钥文档里打了码，最后的签名对不了；正文的哈希、规范请求串的哈希、待签名字符串和密钥无关，都能对
{
  const payload = '{"Limit": 1, "Filters": [{"Values": ["\\u672a\\u547d\\u540d"], "Name": "instance-name"}]}';
  const signed = await tc3Sign({ secretId: "AKIDEXAMPLE", secretKey: "secret", service: "cvm", host: "cvm.tencentcloudapi.com",
                                 action: "DescribeInstances", timestamp: 1551113065, payload });
  check(await sha256(payload) === "35e9c5b0e3ae67532d3c9f17ead6c90222632e5b1ff7f6e89887f1398934f064", "腾讯云签名：正文的哈希和官方示例一样");
  check(await sha256(signed.canonical) === "7019a55be8395899b900fb5564e4200d984910f34794a27cb3fb7d10ff6a1e84",
        "腾讯云签名：规范请求串的哈希和官方示例一样");
  check(signed.stringToSign === "TC3-HMAC-SHA256\n1551113065\n2019-02-25/cvm/tc3_request\n"
        + "7019a55be8395899b900fb5564e4200d984910f34794a27cb3fb7d10ff6a1e84",
        "腾讯云签名：待签名字符串一样（日期按 UTC 算：北京时间已经是 2019-02-26 凌晨）");
  check(/^TC3-HMAC-SHA256 Credential=AKIDEXAMPLE\/2019-02-25\/cvm\/tc3_request, SignedHeaders=content-type;host;x-tc-action, Signature=[0-9a-f]{64}$/
        .test(signed.authorization), "腾讯云签名：Authorization 头的格式对");
}

// ---------- Cloudflare 额度用完：换腾讯云邮件推送（假的 fetch） ----------
{
  const realFetch = globalThis.fetch;
  const calls = [];
  let answer = () => Response.json({ Response: { MessageId: "qcloudses-1", RequestId: "r1" } });
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init, body: JSON.parse(init.body) });
    return answer();
  };
  const tencentEnv = () => ({ ...newEnv(), TENCENT_SECRET_ID: "AKIDtest", TENCENT_SECRET_KEY: "key", TENCENT_SES_REGION: "ap-guangzhou",
                              TENCENT_SES_FROM: "Evo <noreply@mail.evotracker.cn>", TENCENT_SES_TEMPLATE: "12345" });
  try {
    const env = tencentEnv();
    const [s0] = await call(env, "POST", "/v1/code", { body: { email: "fine@qq.com" } });
    check(s0 === 200 && env.EMAIL.sent.length === 1 && calls.length === 0, "Cloudflare 发得出去：不碰腾讯云");

    env.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
    const [s1, r1] = await call(env, "POST", "/v1/code", { body: { email: "Late@QQ.com" } });
    const c = calls[0];
    check(s1 === 200 && r1.ok && calls.length === 1, "Cloudflare 回 E_DAILY_LIMIT_EXCEEDED：换腾讯云发出去，回 ok");
    check(c.url === "https://ses.tencentcloudapi.com/" && c.init.method === "POST" && c.init.headers["X-TC-Action"] === "SendEmail"
          && c.init.headers["X-TC-Version"] === "2020-10-02" && c.init.headers["X-TC-Region"] === "ap-guangzhou"
          && c.init.headers.Authorization.startsWith("TC3-HMAC-SHA256 Credential=AKIDtest/"), "腾讯云的请求：地址、接口、版本、地域、签名头都对");
    const sentCode = JSON.parse(c.body.Template.TemplateData).code;
    check(c.body.Destination.join() === "late@qq.com" && c.body.FromEmailAddress === "Evo <noreply@mail.evotracker.cn>"
          && c.body.Template.TemplateID === 12345 && /^\d{6}$/.test(sentCode) && Object.keys(JSON.parse(c.body.Template.TemplateData)).join() === "code"
          && c.body.Subject === `Evo 登录验证码：${sentCode}` && c.body.TriggerType === 1,
          "发给小写的邮箱、用模板 12345，模板变量只有验证码，标题和 Cloudflare 那封一样，触发类");
    check(env.DB.rows("SELECT * FROM code_sends WHERE email = 'late@qq.com'").length === 1, "换腾讯云重发：发信记录只记一次（不多吃 1 小时的名额）");
    const [sLogin, rLogin] = await call(env, "POST", "/v1/login", { body: { email: "late@qq.com", code: sentCode, device: DEVICE_A } });
    check(sLogin === 200 && rLogin.ok && rLogin.account.email === "late@qq.com", "腾讯云发的验证码能登录");

    env.EMAIL.error = "E_RATE_LIMIT_EXCEEDED";
    const [s2] = await call(env, "POST", "/v1/code", { body: { email: "rate@163.com" } });
    check(s2 === 200 && calls.length === 2, "Cloudflare 回 E_RATE_LIMIT_EXCEEDED：也换腾讯云");

    answer = () => Response.json({ Response: { Error: { Code: "FailedOperation.ExceedSendLimit", Message: "超过每日额度" }, RequestId: "r2" } });
    env.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
    const [s3, r3] = await call(env, "POST", "/v1/code", { body: { email: "both@qq.com" } });
    check(s3 === 503 && r3.error === "busy" && env.DB.rows("SELECT * FROM codes WHERE email = 'both@qq.com'").length === 0
          && env.DB.rows("SELECT * FROM code_sends WHERE email = 'both@qq.com'").length === 1,
          "两边都发不出去（腾讯云回错误）：busy，不存验证码，发信记录一条");
    answer = () => { throw new TypeError("network"); };
    const [, r4] = await call(env, "POST", "/v1/code", { body: { email: "net@qq.com" } });
    check(r4.error === "busy", "连不上腾讯云（超时、网络出错）：busy");
    answer = () => new Response("bad gateway", { status: 502 });
    const [, r5] = await call(env, "POST", "/v1/code", { body: { email: "gw@qq.com" } });
    check(r5.error === "busy", "腾讯云回的不是 JSON（502）：busy");

    answer = () => Response.json({ Response: { MessageId: "x", RequestId: "r3" } });
    const before = calls.length;
    env.EMAIL.error = "E_RECIPIENT_SUPPRESSED";
    const [s6, r6] = await call(env, "POST", "/v1/code", { body: { email: "gone@qq.com" } });
    check(s6 === 503 && r6.error === "send_failed" && calls.length === before, "Cloudflare 别的错误（地址被退过信）：send_failed，不换腾讯云");

    const notSet = { ...tencentEnv(), TENCENT_SES_TEMPLATE: "0" };
    notSet.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
    const [, r7] = await call(notSet, "POST", "/v1/code", { body: { email: "a@qq.com" } });
    const noKey = { ...tencentEnv(), TENCENT_SECRET_KEY: undefined };
    noKey.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
    const [, r8] = await call(noKey, "POST", "/v1/code", { body: { email: "a@qq.com" } });
    check(r7.error === "busy" && r8.error === "busy" && calls.length === before, "模板编号还是 0、没填密钥：当没有这条通道，busy");

    // 测试邮箱（TENCENT_TEST_EMAILS）：不管 Cloudflare 额度，直接走腾讯云
    const testEnv = { ...tencentEnv(), TENCENT_TEST_EMAILS: "Dev@QQ.com， other@163.com  again@qq.com" };
    const n0 = calls.length;
    const [t1, tr1] = await call(testEnv, "POST", "/v1/code", { body: { email: "dev@qq.com" } });
    check(t1 === 200 && tr1.ok && calls.length === n0 + 1 && testEnv.EMAIL.sent.length === 0
          && calls.at(-1).body.Destination.join() === "dev@qq.com",
          "测试邮箱：Cloudflare 好好的也直接走腾讯云（不区分大小写，中文逗号也认）");
    const testCode = JSON.parse(calls.at(-1).body.Template.TemplateData).code;
    const [t2, tr2] = await call(testEnv, "POST", "/v1/login", { body: { email: "dev@qq.com", code: testCode, device: DEVICE_A } });
    check(t2 === 200 && tr2.ok, "测试邮箱：腾讯云发的验证码能登录");
    const [t3] = await call(testEnv, "POST", "/v1/code", { body: { email: "player@qq.com" } });
    check(t3 === 200 && testEnv.EMAIL.sent.length === 1 && calls.length === n0 + 1, "别的邮箱照旧走 Cloudflare");
    answer = () => Response.json({ Response: { Error: { Code: "AuthFailure.SecretIdNotFound", Message: "密钥不存在" }, RequestId: "r4" } });
    const [t4, tr4] = await call(testEnv, "POST", "/v1/code", { body: { email: "other@163.com" } });
    check(t4 === 503 && tr4.error === "send_failed" && testEnv.EMAIL.sent.length === 1
          && env.DB.rows("SELECT * FROM codes WHERE email = 'other@163.com'").length === 0,
          "测试邮箱、腾讯云出错（比如密钥粘错了）：send_failed，不退回 Cloudflare（这样才看得出腾讯云坏了）");
    const offEnv = { ...tencentEnv(), TENCENT_SECRET_KEY: undefined, TENCENT_TEST_EMAILS: "dev@qq.com" };
    const [t5, tr5] = await call(offEnv, "POST", "/v1/code", { body: { email: "dev@qq.com" } });
    const [t6] = await call(offEnv, "POST", "/v1/code", { body: { email: "player@qq.com" } });
    check(t5 === 503 && tr5.error === "send_failed" && t6 === 200 && offEnv.EMAIL.sent.length === 1
          && offEnv.EMAIL.sent[0].to === "player@qq.com",
          "密钥被删了：测试邮箱回 send_failed（不悄悄改走 Cloudflare），别的邮箱照旧");
    answer = () => Response.json({ Response: { MessageId: "y", RequestId: "r5" } });
    const [t7] = await call(testEnv, "POST", "/v1/code", { body: { email: "again@qq.com" } });
    const [t8, tr8] = await call(testEnv, "POST", "/v1/code", { body: { email: "again@qq.com" } });
    check(t7 === 200 && t8 === 429 && tr8.error === "too_often"
          && env.DB.rows("SELECT * FROM code_sends WHERE email = 'again@qq.com'").length === 0
          && testEnv.DB.rows("SELECT * FROM code_sends WHERE email = 'again@qq.com'").length === 1,
          "测试邮箱也照常限速（1 分钟 1 次）、发信记录一次一条，不能拿来刷信");
  } finally {
    globalThis.fetch = realFetch;
  }
}

// ---------- 登录 ----------
{
  const env = newEnv();
  await call(env, "POST", "/v1/code", { body: { email: "me@qq.com" } });
  const right = env.EMAIL.lastCode("me@qq.com");
  const wrongCode = right === "000000" ? "111111" : "000000";
  const [s1, r1] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: wrongCode, device: DEVICE_A } });
  check(s1 === 400 && r1.error === "bad_code" && r1.left === MAX_TRIES - 1, `验证码不对：bad_code，还能试 ${MAX_TRIES - 1} 次`);
  for (let i = 2; i < MAX_TRIES; i += 1) {
    await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: wrongCode, device: DEVICE_A } });
  }
  const [, r2] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: wrongCode, device: DEVICE_A } });
  check(r2.error === "too_many_tries", `输错 ${MAX_TRIES} 次：too_many_tries`);
  const [, r3] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: right, device: DEVICE_A } });
  check(r3.error === "no_code", "作废以后对的验证码也不行：no_code");

  env.DB.db.prepare("UPDATE codes SET sent_at = 0").run();
  await call(env, "POST", "/v1/code", { body: { email: "me@qq.com" } });
  env.DB.db.prepare("UPDATE codes SET expires_at = 1").run();
  const [, r4] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: env.EMAIL.lastCode("me@qq.com"), device: DEVICE_A } });
  check(r4.error === "expired", "过期的验证码：expired");

  const [s5, r5] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: "123456" } });
  check(s5 === 400 && r5.error === "bad_request", "没带设备编号：bad_request");

  env.DB.db.prepare("DELETE FROM codes").run();
  env.DB.db.prepare("DELETE FROM code_sends").run();
  const [s6, r6] = await signIn(env, "Me@QQ.com", DEVICE_A, { nickname: "  EvoPlayer  " });
  check(s6 === 200 && r6.ok && /^[A-Za-z0-9_-]{43}$/.test(r6.token), "验证码对了：回登录钥匙");
  check(r6.account.email === "me@qq.com" && r6.account.nickname === "EvoPlayer" && /^[0-9a-f]{32}$/.test(r6.account.id),
        "第一次登录就是注册：昵称用 Evo 建议的");
  const session = env.DB.rows("SELECT * FROM sessions")[0];
  check(session.h.length === 64 && session.h !== r6.token && session.label === "台式机", "只存钥匙的 SHA-256，记下电脑的名字");
  const [, r7] = await call(env, "POST", "/v1/login", { body: { email: "me@qq.com", code: "123456", device: DEVICE_A } });
  check(r7.error === "no_code", "验证码只能用一次");

  const [, me] = await call(env, "GET", "/v1/me", { token: r6.token });
  check(me.ok && me.account.id === r6.account.id && me.account.nickname === "EvoPlayer", "带钥匙看账户信息");
  const [s8, r8] = await call(env, "GET", "/v1/me");
  check(s8 === 401 && r8.error === "signed_out", "没带钥匙：signed_out");
  const [s9] = await call(env, "GET", "/v1/me", { token: newToken() });
  check(s9 === 401, "别的钥匙：signed_out");
  const [s10] = await call(env, "GET", "/v1/me", { token: "short" });
  check(s10 === 401, "格式不对的钥匙：signed_out");

  // 同一个邮箱在另一台电脑登录：同一个账户；同一台电脑重新登录：旧钥匙作废
  const [, onB] = await signIn(env, "me@qq.com", DEVICE_B);
  check(onB.account.id === r6.account.id, "另一台电脑登录：同一个账户");
  env.DB.db.prepare("UPDATE codes SET sent_at = 0").run();
  env.DB.db.prepare("DELETE FROM code_sends").run();
  const [, again] = await signIn(env, "me@qq.com", DEVICE_A);
  const [sOld] = await call(env, "GET", "/v1/me", { token: r6.token });
  const [sNew] = await call(env, "GET", "/v1/me", { token: again.token });
  const [sB] = await call(env, "GET", "/v1/me", { token: onB.token });
  check(sOld === 401 && sNew === 200 && sB === 200, "同一台电脑重新登录：旧钥匙作废，别的电脑不受影响");

  const [, other] = await signIn(env, "someone@163.com");
  check(other.account.nickname === "someone" && other.account.id !== r6.account.id, "没给昵称：用邮箱 @ 前面那段");

  // 改昵称
  const [s11, r11] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: " 黄指导 " } });
  check(s11 === 200 && r11.account.nickname === "黄指导", "改昵称");
  const [, r12] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: "一二三四五六七八九十一二三四五六七" } });
  check(r12.error === "nickname_too_long", "昵称超过 16 个字：nickname_too_long");
  const [, r13] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: " ​ " } });
  check(r13.error === "bad_nickname", "空昵称：bad_nickname");
  const [, r14] = await call(env, "GET", "/v1/me", { token: onB.token });
  check(r14.account.nickname === "黄指导", "另一台电脑上看到的也是新昵称");
  // 昵称 30 天只能改一次（2026-12-05 用户定的，组队大厅会公开昵称）
  check(r11.account.nick_next > Date.now() + NICK_WAIT_MS - 60000 && r14.account.nick_next === r11.account.nick_next,
        "改过昵称：告诉 Evo 下次能改的时刻");
  const [sW, rW] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: "黄教练" } });
  check(sW === 409 && rW.error === "nickname_wait" && rW.until === r11.account.nick_next, "30 天内再改：409 nickname_wait，带上能改的时刻");
  const [sSame, rSame] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: "黄指导" } });
  check(sSame === 200 && rSame.ok, "改成和现在一样的：不算一次，照样成功");
  env.DB.db.prepare("UPDATE nick_changes SET at = ?").run(Date.now() - NICK_WAIT_MS - 1000);
  const [, rAfter] = await call(env, "GET", "/v1/me", { token: again.token });
  check(rAfter.account.nick_next === null, "过了 30 天：nick_next 是 null");
  const [sOk, rOk] = await call(env, "POST", "/v1/me", { token: again.token, body: { nickname: "黄指导" } });
  check(sOk === 200 && rOk.account.nick_next === null, "改成一样的：不重新计时");
  const [, rNew] = await call(env, "GET", "/v1/me", { token: other.token });
  check(rNew.account.nick_next === null, "没改过昵称（注册时那个不算）：nick_next 是 null");

  // 换邮箱：别人用着的邮箱也照常发验证码、回答和平常一样（不然能一个一个试出哪些邮箱注册过），核对验证码以后才说被占用
  const sentBefore = env.EMAIL.sent.length;
  const [s1e, e1] = await call(env, "POST", "/v1/email/code", { token: again.token, body: { email: "someone@163.com" } });
  check(s1e === 200 && e1.ok && e1.wait === 60 && Object.keys(e1).sort().join() === "ok,wait"
        && env.EMAIL.sent.length === sentBefore + 1 && env.EMAIL.sent.at(-1).to === "someone@163.com",
        "换成别人用着的邮箱：照常发验证码，回答和平常一模一样");
  const [, e1b] = await call(env, "POST", "/v1/email", { token: again.token, body: { email: "someone@163.com", code: env.EMAIL.lastCode("someone@163.com") } });
  check(e1b.error === "email_taken", "收得到那个邮箱、核对了验证码：才回 email_taken");
  const [, e1c] = await call(env, "GET", "/v1/me", { token: again.token });
  check(e1c.account.email === "me@qq.com", "邮箱没换");
  const [, e2] = await call(env, "POST", "/v1/email/code", { token: again.token, body: { email: "ME@qq.com" } });
  check(e2.error === "same_email", "换成同一个邮箱：same_email");
  const [, e3] = await call(env, "POST", "/v1/email/code", { token: again.token, body: { email: "new@outlook.com" } });
  check(e3.ok && env.EMAIL.sent.at(-1).to === "new@outlook.com" && /换绑邮箱/.test(env.EMAIL.sent.at(-1).subject), "给新邮箱发换绑验证码");
  const [, e4] = await call(env, "POST", "/v1/email", { token: other.token, body: { email: "new@outlook.com", code: env.EMAIL.lastCode("new@outlook.com") } });
  check(e4.error === "no_code", "别的账户拿这个验证码换不了");
  const [, e5] = await call(env, "POST", "/v1/email", { token: again.token, body: { email: "new@outlook.com", code: env.EMAIL.lastCode("new@outlook.com") } });
  check(e5.ok && e5.account.email === "new@outlook.com", "换邮箱成功");
  const [, e6] = await call(env, "GET", "/v1/me", { token: onB.token });
  check(e6.account.email === "new@outlook.com", "别的电脑上也是新邮箱");

  // 退出
  const [, out] = await call(env, "POST", "/v1/logout", { token: onB.token });
  const [sOut] = await call(env, "GET", "/v1/me", { token: onB.token });
  const [sStill] = await call(env, "GET", "/v1/me", { token: again.token });
  check(out.ok && sOut === 401 && sStill === 200, "退出：只有这把钥匙作废");

  const [s404] = await call(env, "GET", "/v1/nothing", { token: again.token });
  check(s404 === 404, "不认识的地址：404");
}

// ---------- 并发：一个验证码最多猜 MAX_TRIES 次、只能兑现一次（2026-12-04 安全修复） ----------
// 假的 D1 每句是一下子做完的（和真的 D1 一样），但两次 await 之间别的请求能插进来：原来"先读输错几次、比完再加一"，
// 几十个请求同时来，都读到 0 次，一个验证码能猜几十次
{
  const env = newEnv();
  await call(env, "POST", "/v1/code", { body: { email: "race@qq.com" } });
  const right = env.EMAIL.lastCode("race@qq.com");
  const guesses = [];
  for (let n = 0; guesses.length < 60; n += 1) {
    const g = String(n).padStart(6, "0");
    if (g !== right) guesses.push(g);
  }
  guesses.splice(30, 0, right);  // 对的那个混在第 31 个
  const results = await Promise.allSettled(guesses.map((code) =>
    call(env, "POST", "/v1/login", { body: { email: "race@qq.com", code, device: DEVICE_A } })));
  const answers = results.map((x) => (x.status === "fulfilled" ? x.value[1] : { error: "crash" }));
  const bad = answers.filter((r) => r.error === "bad_code").length;
  check(bad <= MAX_TRIES - 1, `同时猜 61 次：最多 ${MAX_TRIES - 1} 次回"不对、还能再试"（实际 ${bad} 次）`);
  check(!answers.some((r) => r.ok), "同时猜 61 次：混在第 31 个的对的验证码也不让登录（前面已经用完 5 次）");
  check(!answers.some((r) => r.error === "crash"), "同时猜：没有一个请求出错崩掉");
  const [, after] = await call(env, "POST", "/v1/login", { body: { email: "race@qq.com", code: right, device: DEVICE_A } });
  check(!after.ok, "猜完以后对的验证码也不行了");
}
{
  const env = newEnv();
  await call(env, "POST", "/v1/code", { body: { email: "twice@qq.com" } });
  const right = env.EMAIL.lastCode("twice@qq.com");
  const devices = Array.from({ length: 20 }, (_, i) => i.toString(16).padStart(32, "0"));
  const results = await Promise.allSettled(devices.map((device) =>
    call(env, "POST", "/v1/login", { body: { email: "twice@qq.com", code: right, device } })));
  const wins = results.filter((x) => x.status === "fulfilled" && x.value[1].ok).length;
  check(wins === 1, `同一个对的验证码同时用 20 次：只有 1 次登录成功（实际 ${wins} 次）`);
  check(results.every((x) => x.status === "fulfilled"), "同时用：没有一个请求出错崩掉（同一个邮箱同时注册不报 500）");
  check(env.DB.rows("SELECT * FROM sessions").length === 1 && env.DB.rows("SELECT * FROM accounts").length === 1,
        "只建了一个账户、一把登录钥匙");
}

// ---------- 一个邮箱 24 小时里一共输错 FAILS_PER_DAY 次：先锁着，重发新验证码不清零 ----------
{
  const env = newEnv();
  const email = "lock@qq.com";
  const wrongFor = (right) => (right === "000000" ? "111111" : "000000");
  const resend = async () => {
    env.DB.db.prepare("UPDATE codes SET sent_at = 0").run();
    env.DB.db.prepare("DELETE FROM code_sends").run();
    return call(env, "POST", "/v1/code", { body: { email } });
  };
  const rounds = FAILS_PER_DAY / MAX_TRIES;
  let last;
  for (let round = 1; round <= rounds; round += 1) {
    await resend();
    const right = env.EMAIL.lastCode(email);
    for (let i = 0; i < MAX_TRIES; i += 1) {
      [, last] = await call(env, "POST", "/v1/login", { body: { email, code: wrongFor(right), device: DEVICE_A } });
    }
    if (round === rounds - 1) check(last.error === "too_many_tries", `锁之前（一共输错 ${round * MAX_TRIES} 次）：照常是 too_many_tries，能重发`);
  }
  check(last.error === "too_often" && last.wait > 23 * 3600 && last.wait <= 24 * 3600,
        `24 小时里一共输错 ${FAILS_PER_DAY} 次（重发了 ${rounds} 次验证码也不清零）：锁着，too_often，约 24 小时以后（${last.wait} 秒）`);
  const sent = env.EMAIL.sent.length;
  const [s1, r1] = await resend();
  check(s1 === 429 && r1.error === "too_often" && r1.wait > 23 * 3600 && env.EMAIL.sent.length === sent, "锁着时再要验证码：too_often，不发信");
  env.DB.db.prepare("INSERT INTO codes (email, purpose, h, expires_at, tries, sent_at) VALUES (?, 'login', ?, ?, 0, 0)")
    .run(email, await sha256(`${email}|login|123456`), Date.now() + 600000);
  const [, r2] = await call(env, "POST", "/v1/login", { body: { email, code: "123456", device: DEVICE_A } });
  check(r2.error === "too_often", "锁着时连对的验证码也不让登录");
  const [s3] = await call(env, "POST", "/v1/code", { body: { email: "free@qq.com" } });
  check(s3 === 200, "别的邮箱不受影响");
  env.DB.db.prepare("UPDATE code_fails SET at = at - 86400000").run();  // 过了 24 小时
  const [s4] = await resend();
  const [s5, r5] = await call(env, "POST", "/v1/login", { body: { email, code: env.EMAIL.lastCode(email), device: DEVICE_A } });
  check(s4 === 200 && s5 === 200 && r5.ok, "满 24 小时以后：能发、能登录");
}

// ---------- 所有邮箱加起来的发信上限（/v1/code 公开，挡住拿它刷额度） ----------
{
  const env = newEnv();
  const now = Date.now();
  const insert = env.DB.db.prepare("INSERT INTO code_sends (email, at) VALUES (?, ?)");
  for (let i = 0; i < GLOBAL_PER_HOUR; i += 1) insert.run(`p${i}@qq.com`, now - 1000 * (i + 1));
  const [s1, r1] = await call(env, "POST", "/v1/code", { body: { email: "hour@qq.com" } });
  check(s1 === 429 && r1.error === "too_often" && r1.wait > 3000 && r1.wait <= 3600 && env.EMAIL.sent.length === 0,
        `1 小时里所有邮箱一共发了 ${GLOBAL_PER_HOUR} 封：too_often（等最早那封满 1 小时，${r1.wait} 秒），不发信`);
  env.DB.db.prepare("UPDATE code_sends SET at = at - 7200000").run();
  const [s2] = await call(env, "POST", "/v1/code", { body: { email: "hour@qq.com" } });
  check(s2 === 200 && env.EMAIL.sent.length === 1, "过了 1 小时：照常发");
  env.DB.db.prepare("DELETE FROM code_sends").run();
  for (let i = 0; i < GLOBAL_PER_DAY; i += 1) insert.run(`d${i}@qq.com`, now - 7200000 - i * 1000);
  const [s3, r3] = await call(env, "POST", "/v1/code", { body: { email: "day@qq.com" } });
  check(s3 === 503 && r3.error === "busy" && env.EMAIL.sent.length === 1, `24 小时里一共发了 ${GLOBAL_PER_DAY} 封：busy（今天的名额用完了），不发信`);
  env.DB.db.prepare("UPDATE code_sends SET at = at - 86400000").run();
  const [s4] = await call(env, "POST", "/v1/code", { body: { email: "day@qq.com" } });
  check(s4 === 200, "满 24 小时以后：照常发");
}

// ---------- 按 IP 限速：IPv6 按 /64 算 ----------
{
  const env = { ...newEnv(), CODE_LIMITER: new FakeLimiter(5) };
  const statuses = [];
  for (let i = 1; i <= 6; i += 1) {
    const [s] = await call(env, "POST", "/v1/code", { body: { email: `v6_${i}@qq.com` },
                                                      headers: { "CF-Connecting-IP": `2408:8207:1:2::${i.toString(16)}` } });
    statuses.push(s);
  }
  check(statuses.slice(0, 5).every((s) => s === 200) && statuses[5] === 429, "同一段 IPv6（/64）里换着地址发：算同一个 IP，第 6 次 too_often");
  const [sOther] = await call(env, "POST", "/v1/code", { body: { email: "v6_x@qq.com" }, headers: { "CF-Connecting-IP": "2408:8207:1:3::1" } });
  check(sOther === 200, "另一段 /64：不受影响");
}

// ---------- 同一个邮箱同时建账户、换邮箱撞上 UNIQUE(email)：不报 500 ----------
{
  const env = newEnv();
  await call(env, "POST", "/v1/code", { body: { email: "dup@qq.com" } });
  const code = env.EMAIL.lastCode("dup@qq.com");
  const realPrepare = env.DB.prepare.bind(env.DB);
  const FIRST = "c".repeat(32);
  let raced = false;
  env.DB.prepare = (sql) => {  // 正要建账户的时候，别处先用这个邮箱建好了一个
    if (!raced && /^INSERT INTO accounts/.test(sql)) {
      raced = true;
      env.DB.db.prepare("INSERT INTO accounts (id, email, nickname, created_at, seen_at) VALUES (?, 'dup@qq.com', '先到的', 1, 1)").run(FIRST);
    }
    return realPrepare(sql);
  };
  const [s1, r1] = await call(env, "POST", "/v1/login", { body: { email: "dup@qq.com", code, device: DEVICE_A } });
  check(raced && s1 === 200 && r1.ok && r1.account.id === FIRST && env.DB.rows("SELECT * FROM accounts").length === 1,
        "建账户时邮箱刚被占：登进先建好的那个账户，不报 500");

  env.DB.prepare = realPrepare;
  const [, other] = await signIn(env, "mover@qq.com");
  await call(env, "POST", "/v1/email/code", { token: other.token, body: { email: "target@qq.com" } });
  const changeCode = env.EMAIL.lastCode("target@qq.com");
  raced = false;
  env.DB.prepare = (sql) => {  // 核对完、正要换的时候，有人用这个邮箱注册了
    if (!raced && /^UPDATE accounts SET email/.test(sql)) {
      raced = true;
      env.DB.db.prepare("INSERT INTO accounts (id, email, nickname, created_at, seen_at) VALUES (?, 'target@qq.com', '抢先的', 1, 1)").run("d".repeat(32));
    }
    return realPrepare(sql);
  };
  const [s2, r2] = await call(env, "POST", "/v1/email", { token: other.token, body: { email: "target@qq.com", code: changeCode } });
  check(raced && s2 === 400 && r2.error === "email_taken", "换邮箱时邮箱刚被占：email_taken，不报 500");
  env.DB.prepare = realPrepare;
}

// ---------- 云备份 ----------
{
  const env = newEnv();
  const [, a] = await signIn(env, "a@qq.com", DEVICE_A);
  const [, b] = await signIn(env, "b@qq.com", DEVICE_B);
  const headers = { "X-Evo-Device": DEVICE_A, "X-Evo-Label": encodeURIComponent("黄的台式机"), "X-Evo-Matches": "212",
                    "X-Evo-Last": "2026-11-30 22:10", "X-Evo-Version": "0.7.8", "X-Evo-Schema": "9" };
  const body = gzipBytes(5000);
  const [s1, r1] = await call(env, "PUT", "/v1/backup", { token: a.token, body, headers });
  check(s1 === 200 && r1.ok && /^\d{4}-\d{2}-\d{2}$/.test(r1.day) && r1.size === 5000, "上传备份");
  const key = `b/${a.account.id}/${DEVICE_A}/${r1.day}.gz`;
  const stored = env.SYNC.objects.get(key);
  check(stored && stored.customMetadata.label === "黄的台式机" && stored.customMetadata.matches === "212"
        && stored.customMetadata.schema === "9", "存在 b/账户/电脑/日期.gz，带上电脑名字、局数、表结构版本");
  const [s2, r2] = await call(env, "PUT", "/v1/backup", { token: a.token, body: new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]), headers });
  check(s2 === 400 && r2.error === "bad_request", "不是 gzip：不收");
  const [s3] = await call(env, "PUT", "/v1/backup", { token: a.token, body, headers: { ...headers, "X-Evo-Device": "nope" } });
  check(s3 === 400, "设备编号不对：不收");
  const [s4] = await call(env, "PUT", "/v1/backup", { body, headers });
  check(s4 === 401, "没登录：不收");
  const [s4b, r4b] = await call(env, "PUT", "/v1/backup", { token: a.token, body, headers: { ...headers, "X-Evo-Device": DEVICE_B } });
  check(s4b === 401 && r4b.error === "device_mismatch" && env.SYNC.objects.size === 1,
        "写的不是登录的那台电脑（随便编一个设备编号多占 7 份）：不收，回 device_mismatch（和\"钥匙失效\"分开，"
        + "2026-12-06：以前回 signed_out，客户端会把这个还好的钥匙删掉）");

  // 同一天再传：盖掉；只留最近 KEEP_DAYS 天
  await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(6000), headers });
  check(env.SYNC.objects.get(key).body.length === 6000 && env.SYNC.objects.size === 1, "同一天再传：盖掉");
  for (let d = 1; d <= KEEP_DAYS + 2; d += 1) {
    await env.SYNC.put(`b/${a.account.id}/${DEVICE_A}/2026-10-${String(d).padStart(2, "0")}.gz`, gzipBytes(100), { customMetadata: { at: String(d) } });
  }
  await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(7000), headers });
  const kept = [...env.SYNC.objects.keys()].filter((k) => k.includes(DEVICE_A)).sort();
  check(kept.length === KEEP_DAYS && kept.at(-1) === key && kept[0].endsWith(`2026-10-${String(KEEP_DAYS + 2 - (KEEP_DAYS - 2)).padStart(2, "0")}.gz`),
        `只留最近 ${KEEP_DAYS} 份（${kept[0].slice(-13)} 到 ${kept.at(-1).slice(-13)}）`);

  await call(env, "PUT", "/v1/backup", { token: b.token, body: gzipBytes(300), headers: { ...headers, "X-Evo-Device": DEVICE_B } });
  const [, list] = await call(env, "GET", "/v1/backups", { token: a.token });
  check(list.ok && list.backups.length === KEEP_DAYS && list.backups.every((x) => x.device === DEVICE_A), "列出：只有自己账户的备份");
  check(list.backups[0].day === r1.day && list.backups[0].matches === 212 && list.backups[0].label === "黄的台式机"
        && list.backups[0].mine === true && list.backups[0].size === 7000, "新的在前，带局数、电脑名字、是不是这台电脑");

  const res = await call(env, "GET", `/v1/backup?device=${DEVICE_A}&day=${r1.day}`, { token: a.token, raw: true });
  const bytes = new Uint8Array(await res.arrayBuffer());
  check(res.status === 200 && res.headers.get("Content-Type") === "application/gzip" && bytes.length === 7000 && bytes[0] === 0x1f,
        "下载：原样的 gzip");
  const [s5, r5] = await call(env, "GET", `/v1/backup?device=${DEVICE_A}&day=${r1.day}`, { token: b.token });
  check(s5 === 404 && r5.error === "not_found", "别的账户拿不到这份备份");
  const [s6] = await call(env, "GET", `/v1/backup?device=${DEVICE_A}&day=../x`, { token: a.token });
  check(s6 === 400, "日期格式不对：bad_request");

  // 注销：账户、钥匙、备份都删掉
  const [, del] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(del.ok && del.backups === KEEP_DAYS, `注销：删了 ${del.backups} 份备份`);
  check(![...env.SYNC.objects.keys()].some((k) => k.includes(a.account.id)), "云端没有这个账户的备份了");
  check(env.DB.rows("SELECT * FROM accounts WHERE id = ?", a.account.id).length === 0
        && env.DB.rows("SELECT * FROM sessions WHERE account_id = ?", a.account.id).length === 0, "账户和登录钥匙都删了");
  const [sGone] = await call(env, "GET", "/v1/me", { token: a.token });
  check(sGone === 401, "注销以后钥匙不能用");
  const [sB] = await call(env, "GET", "/v1/backups", { token: b.token });
  check(sB === 200 && env.SYNC.objects.size === 1, "别的账户不受影响");
}

// ---------- 云备份：一个账户所有电脑加起来最多 MAX_BACKUP_TOTAL ----------
{
  const env = newEnv();
  const [, a] = await signIn(env, "quota@qq.com", DEVICE_A);
  const headers = { "X-Evo-Device": DEVICE_A };
  const fake = (device, day, size) => env.SYNC.objects.set(`b/${a.account.id}/${device}/${day}.gz`,
                                                           { body: gzipBytes(20), customMetadata: {}, fakeSize: size });
  fake(DEVICE_B, "2026-11-01", MAX_BACKUP_TOTAL - 3000);  // 以前那台电脑的备份占得快满了
  const [s1, r1] = await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(5000), headers });
  check(s1 === 413 && r1.error === "too_big" && env.SYNC.objects.size === 1, "所有电脑加起来超过 1 GB：too_big，不存");
  const [s2] = await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(2000), headers });
  check(s2 === 200 && env.SYNC.objects.size === 2, "没超：照存");
  const [s3] = await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(2900), headers });
  check(s3 === 200, "同一天再传：要盖掉的那份不重复算");
  env.SYNC.objects.clear();
  for (let d = 1; d <= KEEP_DAYS; d += 1) fake(DEVICE_A, `2026-10-0${d}`, Math.floor(MAX_BACKUP_TOTAL / KEEP_DAYS));
  const [s4] = await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(5000), headers });
  check(s4 === 200 && env.SYNC.objects.size === KEEP_DAYS && !env.SYNC.objects.has(`b/${a.account.id}/${DEVICE_A}/2026-10-01.gz`),
        "这台电脑已经有 7 份：传完要删掉的最旧那份不算进去，照存，最旧的删掉");
}

// ---------- 注销时先删素材池（server/pool 的 AccountHooks.deleteAccount，经 service binding） ----------
{
  const env = newEnv();
  const calls = [];
  let broken = true;
  env.POOL = {
    async deleteAccount(id) {
      calls.push({ id, accountStillThere: env.DB.rows("SELECT id FROM accounts WHERE id = ?", id).length === 1 });
      if (broken) throw new Error("素材池出错");
      return { ok: true, deleted: 3 };
    },
  };
  const [, a] = await signIn(env, "pool@qq.com");
  const headers = { "X-Evo-Device": DEVICE_A, "X-Evo-Matches": "5", "X-Evo-Version": "0.8.0", "X-Evo-Schema": "10" };
  await call(env, "PUT", "/v1/backup", { token: a.token, body: gzipBytes(500), headers });
  const left = () => [env.DB.rows("SELECT * FROM accounts WHERE id = ?", a.account.id).length,
                      env.DB.rows("SELECT * FROM sessions WHERE account_id = ?", a.account.id).length, env.SYNC.objects.size];
  const [s1, r1] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(s1 === 503 && r1.error === "cleanup_failed" && left().join() === "1,1,1",
        "素材池没删掉：整个注销回 503 cleanup_failed，账户、钥匙、备份都原样（玩家可以重试）");
  broken = false;
  const [s2, r2] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(s2 === 200 && r2.ok && r2.contributions === 3 && r2.backups === 1 && left().join() === "0,0,0",
        "重试：素材池删了 3 份，账户、钥匙、备份也删了");
  check(calls.length === 2 && calls.every((c) => c.id === a.account.id && c.accountStillThere),
        "先删素材池、再删账户，传过去的是账户编号");
  const [, b] = await signIn(env, "nopool@qq.com");
  delete env.POOL;
  const [s3, r3] = await call(env, "POST", "/v1/delete", { token: b.token });
  check(s3 === 200 && r3.ok && r3.contributions === 0, "没有素材池绑定（测试、本机）：照常注销");
}

// ---------- 注销时也删方案分享（server/community 的 AccountHooks.deleteAccount） ----------
{
  const env = newEnv();
  const order = [];
  let broken = true;
  env.POOL = { async deleteAccount(id) { order.push(`pool:${id}`); return { ok: true, deleted: 2 }; } };
  env.COMMUNITY = {
    async deleteAccount(id) {
      order.push(`community:${id}`);
      if (broken) throw new Error("方案分享出错");
      return { ok: true, presets: 4, votes: 9 };
    },
  };
  const [, a] = await signIn(env, "share@qq.com");
  const exists = () => env.DB.rows("SELECT id FROM accounts WHERE id = ?", a.account.id).length;
  const [s1, r1] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(s1 === 503 && r1.error === "cleanup_failed" && exists() === 1,
        "方案分享没删掉：整个注销回 503 cleanup_failed，账户原样（素材池那边已经删了也没事，重试再删一次）");
  broken = false;
  const [s2, r2] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(s2 === 200 && r2.ok && r2.contributions === 2 && r2.presets === 4 && exists() === 0,
        "重试：素材池删了 2 份、方案删了 4 份，账户也删了");
  const id = a.account.id;
  check(order.join() === [`pool:${id}`, `community:${id}`, `pool:${id}`, `community:${id}`].join(),
        "两边都调了，传的都是账户编号");
}

// ---------- 组队邮件（组队服务器经 entry.js 的 SquadHooks 调 squadMail，2026-12-05） ----------
{
  const env = newEnv();
  const [, a] = await signIn(env, "squad@qq.com");
  const sent0 = env.EMAIL.sent.length;
  const start = Date.UTC(2026, 11, 6, 13, 0, 0);  // 北京时间 21:00
  check(beijingTime(start) === "12月6日 21:00", "北京时间");
  check(await squadMail(env, a.account.id, "soon", { mode: "排位", server: "港服", start, missing: 1 }) === true, "发一封组队邮件");
  const m = env.EMAIL.sent.at(-1);
  check(env.EMAIL.sent.length === sent0 + 1 && m.to === "squad@qq.com" && m.subject === "Evo 组队：15 分钟后开打"
        && m.text.includes("12月6日 21:00 的排位车（港服）15 分钟后开打，还差 1 个人") && m.html.includes("还差 1 个人"),
        "开打前 15 分钟：发到这个账户的邮箱，写清哪辆车、还差几个人");
  const d = squadMailBody("departed", { mode: "匹配", server: "日服", start: null });
  check(d.subject === "Evo 组队：发车了" && d.text.includes("现在就打的匹配车（日服）人齐了"), "发车：现在就打的车");
  const multi = squadMailBody("departed", { mode: "匹配", server: ["港服", "新加坡服", "<b>火星服</b>"], start: null });
  check(multi.text.includes("现在就打的匹配车（港服、新加坡服）人齐了") && !multi.html.includes("火星服"),
        "一辆车选了几个服务器（2026-12-05）：都写上，认不得的名字不放进邮件");
  const ap = squadMailBody("applied", { mode: "双人赛", server: "欧服", start, pending: 2 });
  check(ap.text.includes("（现在有 2 个在等）") && ap.text.includes("30 分钟"), "有人申请：几个在等、30 分钟作废");
  check(squadMailBody("spam", {}) === null && await squadMail(env, a.account.id, "spam", {}) === false, "认不得的种类：不发");
  check(squadMailBody("soon", { mode: "<script>alert(1)</script>".repeat(3), server: "港服", start }).html.includes("<script>") === false,
        "认不得的模式名（不是组队服务器传的）：换成\"组队\"，不把它放进邮件");
  check(await squadMail(env, "f".repeat(32), "soon", { mode: "排位" }) === false, "账户不在了：不发");
  check(await squadMail(env, "bad", "soon", { mode: "排位" }) === false, "账户编号格式不对：不发");
  env.EMAIL.error = "E_DAILY_LIMIT_EXCEEDED";
  check(await squadMail(env, a.account.id, "departed", { mode: "排位" }) === false, "发不出去：回 false（不走腾讯云）");
}

// ---------- 注销时也删组队大厅的（server/squad 的 AccountHooks.deleteAccount，2026-12-05） ----------
{
  const env = newEnv();
  const calls = [];
  env.SQUAD = { async deleteAccount(id) { calls.push(id); return { ok: true, cars: 2 }; } };
  const [, a] = await signIn(env, "squaddel@qq.com");
  await call(env, "POST", "/v1/me", { token: a.token, body: { nickname: "新名字" } });
  const [s1, r1] = await call(env, "POST", "/v1/delete", { token: a.token });
  check(s1 === 200 && r1.squad_cars === 2 && calls.join() === a.account.id, "注销：调了组队大厅，回删了几辆车");
  check(env.DB.rows("SELECT * FROM nick_changes").length === 0, "注销：改昵称的记录也删了");
}

// ---------- 定时清理 ----------
{
  const env = newEnv();
  env.DB.db.prepare("INSERT INTO code_sends (email, at) VALUES ('old@a.com', 1), ('new@a.com', ?)").run(Date.now());
  env.DB.db.prepare("INSERT INTO codes (email, purpose, h, expires_at, sent_at) VALUES ('old@a.com', 'login', 'x', 1, 1), ('new@a.com', 'login', 'y', ?, 1)").run(Date.now() + 60000);
  env.DB.db.prepare("INSERT INTO code_fails (email, at) VALUES ('old@a.com', 1), ('new@a.com', ?)").run(Date.now());
  await worker.scheduled({}, env);
  check(env.DB.rows("SELECT email FROM code_sends").map((r) => r.email).join() === "new@a.com", "定时清理：删掉一天以前的发信记录");
  check(env.DB.rows("SELECT email FROM code_fails").map((r) => r.email).join() === "new@a.com", "定时清理：删掉一天以前的输错记录");
  check(env.DB.rows("SELECT email FROM codes").map((r) => r.email).join() === "new@a.com", "定时清理：删掉过期的验证码");
}

// ---------- 首页 ----------
{
  const res = await worker.fetch(new Request("https://account.test/"), newEnv());
  check(res.status === 200 && (await res.text()).startsWith("Evo account server"), "首页：一行字");
}

// ---------- 手机战绩增量同步 ----------
{
  const env = newEnv();
  const [, desktop] = await signIn(env, "match-sync@example.com");
  // A new OTP for a different device of the same account.
  env.DB.db.prepare("DELETE FROM code_sends").run();
  const [, mobile] = await signIn(env, "match-sync@example.com", DEVICE_B, { scope: "android" });
  const [, other] = await signIn(env, "other-matches@example.com");
  const pull = (token, after = 0) => call(env, "GET", `/v1/matches?after=${after}`, { token });
  let generation = 0;
  const put = (token, changes, epoch = ++generation) =>
    call(env, "PUT", "/v1/matches", { token, body: { changes, generation: epoch } });
  const record = { ended_at: "2026-12-06 21:05:11", player_name: "Fixture", mode: "ranked", kills: 1 };
  const first = Array.from({ length: 100 }, (_, i) => ({ id: i + 1, record }));
  check(mobile.scope === "android" && mobile.account.id === desktop.account.id, "手机使用同一 Evo 账户，登录钥匙有专用权限");
  check((await pull(undefined))[0] === 401 && (await put(mobile.token, first))[0] === 403 &&
        (await call(env, "GET", "/v1/backups", { token: mobile.token }))[0] === 403 &&
        (await call(env, "GET", "/v1/me", { token: mobile.token }))[0] === 403, "未登录不能下载，手机钥匙只能拉战绩和退出");
  check((await put(desktop.token, [...first, first[0]]))[0] === 400 &&
        (await put(desktop.token, [{ id: 1, record: { ...record, kills: "1" } }]))[0] === 400, "非法增量批次整批拒绝");
  const [, saved] = await put(desktop.token, first);
  const firstGeneration = generation;
  const [, duplicate] = await put(desktop.token, first, firstGeneration);
  await put(desktop.token, [{ id: 101, record: { ...record, evidence_path: "local-only" } }]);
  const [, page1] = await pull(mobile.token);
  const [, page2] = await pull(mobile.token, page1.cursor);
  check(saved.saved === 100 && duplicate.saved === 0 && page1.more && page1.changes.length === 100 &&
        !page2.more && page2.changes.length === 1 && page2.changes[0].record.evidence_path === undefined,
        "增量重试幂等，游标分页不漏局，只返回允许的字段");
  check((await pull(other.token))[1].changes.length === 0, "不同 Evo 账户互不可见");
  await put(desktop.token, [{ id: 1, record: { ...record, kills: 9 } }, { id: 101, record: null }]);
  const [, stale] = await put(desktop.token, first, firstGeneration);
  const [, updated] = await pull(mobile.token, page2.cursor);
  check(stale.saved === 0 && updated.changes.length === 2 &&
        updated.changes[0].record.kills === 9 && updated.changes[1].record === null,
        "读到旧局修改和删除，迟到的重试不会覆盖更新");
  await call(env, "POST", "/v1/delete", { token: desktop.token });
  check((await pull(mobile.token))[0] === 401 &&
        env.DB.rows("SELECT * FROM match_sync").length === 0, "注销同步清掉战绩和手机会话");
}

console.log(failed ? `\n${failed} 项没通过` : "\n全部通过");
process.exit(failed ? 1 : 0);
