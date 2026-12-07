// 后台「公告」页的测试（2026-12-07）。由 test.mjs 运行。
// 只有管理员能打开、导航里才有；预览不写文件、每一格的错写在那一格下面、填的原样带回来；确认发布写 notice.json
// （北京时间当 id、正文并成一行、新的在最前面、别的公告和 hk_first 原样留着、读回来核对、记改动记录）；同一分钟两条加 -2；
// 最多 5 条；格式不对的不让发（和 Evo 的 notice_check.clean 一样，对照见 tests/test_notice.py）；撤下只去掉那一条；
// 线上的文件读不懂时不能发、不能撤；两个人同时改时后写的失败；别的网站提交的不收；编辑、只读的不能发。

import { hash, newToken, update } from "./auth.js";
import { FILE, clean, expired, newId, whenText } from "./notices.js";
import { DAY, FakeBucket, check, makeBrowser } from "./testkit.mjs";

const env = { DATA: new FakeBucket(), PUBLIC: new FakeBucket() };
let now = Date.UTC(2026, 11, 7, 7, 30);  // 北京时间 2026-12-07 15:30

async function join(name, role) {
  const token = newToken();
  const h = await hash(token);
  await update(env.DATA, (data) => {
    data.invites.push({ id: Math.random().toString(16).slice(2, 10).padEnd(8, "0"), h, name, role, publish: role === "admin", created: now,
                        createdBy: "命令行", expires: now + 7 * DAY });
  });
  const b = makeBrowser(env, () => now);
  await b.post(`/join/${token}`);
  return b;
}

const doc = () => env.PUBLIC.json(FILE, "null");
const logTexts = () => env.DATA.json("log.json", '{"items":[]}').items.map((x) => x.text);
const good = { level: "info", text: "周末  服务器维护\n期间 <b>登录</b> 可能失败", link: "https://evotracker.cn/news", until: "2026-12-10", versions: ">=0.8.0,<0.9.0" };

const admin = await join("August", "admin");
const editor = await join("小编", "editor");
const viewer = await join("看看", "viewer");

// ---------- 谁能打开 ----------
let r = await admin.get("/notices");
check("管理员能打开公告页，导航里有「公告」", r.status === 200 && r.text.includes('href="/notices" aria-current="page"'));
check("没有公告时：写着（0 / 5）、现在没有公告", r.text.includes("线上的公告（0 / 5）") && r.text.includes("现在没有公告"));
check("远程开关照线上写（没有文件时是关）", r.text.includes("香港备用线路的远程开关：关"));
r = await editor.get("/notices");
check("编辑打不开公告页（403），导航里也没有", r.status === 403 && !(await editor.get("/")).text.includes('href="/notices"'));
check("只读的打不开公告页", (await viewer.get("/notices")).status === 403);
r = await editor.post("/notices/publish", good);
check("编辑直接提交发布也不行，文件没写", r.status === 403 && doc() === null);

// ---------- 预览 ----------
r = await admin.post("/notices/preview", { level: "important", text: "   ", link: "http://evotracker.cn/x", until: "2026-12-06", versions: "0.8" });
check("预览：有错时回 400，上面列出 4 处、每处能点到那一格", r.status === 400 && r.text.includes("还有 4 处要改")
  && ["text", "link", "until", "versions"].every((k) => r.text.includes(`href="#n-${k}"`)));
check("每一格的错写在那一格下面，输入框标了 aria-invalid、连着这句错", r.text.includes('id="n-text" name="text" aria-invalid="true" aria-describedby="n-text-error"')
  && r.text.includes('id="n-text-error">正文不能空着') && r.text.includes("这一天已经过了") && r.text.includes("写成 &lt;=0.8.3 这样"));
check("填的原样带回来（选的重要、链接）", r.text.includes('value="important" checked') && r.text.includes('value="http://evotracker.cn/x"'));
check("有错时没有\"确认发布\"", !r.text.includes("确认发布"));
const putsBefore = env.PUBLIC.puts;
r = await admin.post("/notices/preview", good);
check("预览：像 Evo 卡片里那样画出来（正文并成一行、HTML 原样显示）", r.status === 200 && r.text.includes('<div class="nt-item">')
  && r.text.includes("周末 服务器维护 期间 &lt;b&gt;登录&lt;/b&gt; 可能失败") && !r.text.includes("<b>登录</b>"));
check("预览：写着显示到哪天、只给哪些版本，下面是\"确认发布\"", r.text.includes("显示到 2026-12-10") && r.text.includes("只给 <span class=\"mono\">&gt;=0.8.0,&lt;0.9.0</span>")
  && r.text.includes('action="/notices/publish"') && r.text.includes("确认发布"));
check("预览不写文件", env.PUBLIC.puts === putsBefore && doc() === null);

// ---------- 发布 ----------
r = await admin.post("/notices/publish", good);
let data = doc();
check("确认发布：写 notice.json，回到公告页说发出去了", r.status === 303 && r.location === "/notices?ok=published"
  && (await admin.get(r.location)).text.includes("发出去了"));
check("id 是北京时间的发布时间，正文并成一行，链接、日期、版本照填的", JSON.stringify(data) === JSON.stringify({ notices: [
  { id: "20261207-1530", level: "info", text: "周末 服务器维护 期间 <b>登录</b> 可能失败", link: "https://evotracker.cn/news", until: "2026-12-10", versions: ">=0.8.0,<0.9.0" }] }));
const stored = env.PUBLIC.objects.get(FILE);
check("文件是 JSON、不缓存（同 tools/notice.py 传的）", stored.options.httpMetadata.contentType === "application/json; charset=utf-8"
  && stored.options.httpMetadata.cacheControl === "no-cache");
check("Evo 读得懂：每一条都过得了 clean", data.notices.every((n) => clean(n) !== null));
check("改动记录写了发了哪条", logTexts()[0] === "公告：发了一条公告「周末 服务器维护 期间 <b>登录</b> 可能失败」");
r = await admin.get("/notices");
check("页面上列出线上这一条（1 / 5）、写着几点发的", r.text.includes("线上的公告（1 / 5）") && r.text.includes("12-07 15:30 发的")
  && r.text.includes("周末 服务器维护"));

r = await admin.post("/notices/publish", { level: "important", text: "新赛季识别不准，请更新" });
data = doc();
check("同一分钟再发一条：id 加 -2、放在最前面，原来那条原样", data.notices.length === 2 && data.notices[0].id === "20261207-1530-2"
  && data.notices[0].level === "important" && data.notices[1].id === "20261207-1530" && !("link" in data.notices[0]));
check("改动记录写的是重要公告", logTexts()[0] === "公告：发了一条重要公告「新赛季识别不准，请更新」");

// ---------- 文件里别的东西原样留着 ----------
await env.PUBLIC.put(FILE, JSON.stringify({ notices: [{ id: "old-1", level: "info", text: "旧的", extra: "留着" }, { id: "坏的 id", text: "x" }],
                                           hk_first: true, other: 1 }));
r = await admin.get("/notices");
check("线上的远程开关开着：页面写开；格式不对的那条不列出来（Evo 也不显示）", r.text.includes("香港备用线路的远程开关：开")
  && r.text.includes("线上的公告（1 / 5）") && !r.text.includes("坏的 id"));
now += 60 * 1000;
await admin.post("/notices/publish", { level: "info", text: "第二条" });
data = doc();
check("发公告：hk_first 和别的项原样留着，原来的几条（连 Evo 不认的）一字不差", data.hk_first === true && data.other === 1
  && data.notices.length === 3 && data.notices[0].id === "20261207-1531" && JSON.stringify(data.notices.slice(1))
  === JSON.stringify([{ id: "old-1", level: "info", text: "旧的", extra: "留着" }, { id: "坏的 id", text: "x" }]));

// ---------- 撤下 ----------
r = await admin.post("/notices/old-1/withdraw");
data = doc();
check("撤下：只去掉那一条，别的和 hk_first 原样，回到页面说撤下了", r.status === 303 && r.location === "/notices?ok=withdrawn"
  && data.notices.map((n) => n.id).join(",") === "20261207-1531,坏的 id" && data.hk_first === true);
check("改动记录写了撤下哪条", logTexts()[0] === "公告：撤下「旧的」");
r = await admin.post("/notices/old-1/withdraw");
check("再撤一次（刚被别人撤了）：说线上没有这条了", r.status === 400 && r.text.includes("线上没有这条公告了"));
r = await admin.post("/notices/old-1/withdraw", null, { origin: "https://evil.example.com" });
check("别的网站提交的不收", r.status === 403);

// ---------- 最多 5 条 ----------
for (let i = 0; i < 4; i++) {
  now += 60 * 1000;
  await admin.post("/notices/publish", { level: "info", text: `第 ${i + 3} 条` });
}
check("挂到 5 条（Evo 认得的）", (await admin.get("/notices")).text.includes("线上的公告（5 / 5）"));
r = await admin.get("/notices");
check("5 条时：说先撤下一条，预览按钮点不了", r.text.includes("已经挂了 5 条：先撤下一条再发") && /type="submit" disabled>预览/.test(r.text));
r = await admin.post("/notices/publish", { level: "info", text: "第 6 条" });
check("5 条时直接提交发布：不让发、文件不变", r.status === 400 && r.text.includes("最多同时挂 5 条") && doc().notices.length === 6);

// ---------- 格式检查（和 Evo 一样） ----------
const formErrors = async (form) => {
  const res = await admin.post("/notices/preview", { level: "info", text: "x", ...form });
  return [...res.text.matchAll(/class="field-error" id="n-(\w+)-error">([^<]*)/g)].map((m) => `${m[1]}:${m[2]}`);
};
check("正文超过 200 个字不让发（表情算一个字）", (await formErrors({ text: "字".repeat(201) })).some((e) => e.startsWith("text:正文最多 200 个字"))
  && (await formErrors({ text: "😀".repeat(200) })).length === 0);
check("链接：不是 https、不是自己网站的、带空格或反斜杠的都不行", (await formErrors({ link: "http://evotracker.cn/" })).length === 1
  && (await formErrors({ link: "https://evil.example.com/" })).length === 1 && (await formErrors({ link: "https://evotracker.cn/a b" })).length === 1
  && (await formErrors({ link: "https://evotracker.cn\\@evil.example.com/" })).length === 1
  && (await formErrors({ link: "https://dl.evotracker.cn/x" })).length === 0);
check("日期：没有这一天、写法不对的不行，今天可以", (await formErrors({ until: "2026-02-30" })).length === 1
  && (await formErrors({ until: "20261210" })).length === 1 && (await formErrors({ until: "2026-12-07" })).length === 0);
check("版本：<=0.8.3、0.8.4b1、>=0.8.0,<0.9.0 可以，0.8、~0.8.0 不行", (await formErrors({ versions: "<=0.8.3" })).length === 0
  && (await formErrors({ versions: "0.8.4b1" })).length === 0 && (await formErrors({ versions: "0.8" })).length === 1
  && (await formErrors({ versions: "~0.8.0" })).length === 1);
check("改过的提交（绕过预览）一样不让发", (await admin.post("/notices/publish", { level: "info", text: "x", link: "https://evil.example.com" })).status === 400);

// ---------- 读不懂的文件、同时改 ----------
await env.PUBLIC.put(FILE, "{不是 JSON");
r = await admin.get("/notices");
check("线上的文件读不懂：说用 tools/notice.py --show 看，没有发公告的表单", r.text.includes("读不懂") && !r.text.includes("发一条新公告"));
r = await admin.post("/notices/publish", { level: "info", text: "x" });
check("读不懂时不能发，文件原样", r.status === 400 && env.PUBLIC.objects.get(FILE).body === "{不是 JSON");
await env.PUBLIC.put(FILE, JSON.stringify({ notices: [] }));
const realPut = env.PUBLIC.put.bind(env.PUBLIC);
env.PUBLIC.put = async (key, body, options) => {  // 读了以后、写之前别人写过（etag 对不上）
  if (key === FILE && options?.onlyIf) await realPut(key, JSON.stringify({ notices: [{ id: "别人", text: "y" }] }));
  return realPut(key, body, options);
};
r = await admin.post("/notices/publish", { level: "info", text: "同时发" });
env.PUBLIC.put = realPut;
check("两个人同时改：后写的没发出去、说刷新再来，不盖掉别人的", r.status === 400 && r.text.includes("刚才有人同时在改公告")
  && !JSON.stringify(doc()).includes("同时发"));

// ---------- 小工具 ----------
check("id：北京时间、同一分钟依次加 -2、-3", newId(Date.UTC(2026, 0, 1, 16, 5), new Set()) === "20260102-0005"
  && newId(now, new Set([newId(now, new Set()), `${newId(now, new Set())}-2`])) === `${newId(now, new Set())}-3`);
check("发布时间写成 12-07 15:30，别的 id 不写", whenText("20261207-1530-2") === "12-07 15:30" && whenText("n1") === "");
check("过期：过了 until 那天（北京时间）才算，当天不算；20261206 这种写法也认", expired({ until: "2026-12-06" }, now)
  && !expired({ until: "2026-12-07" }, now) && expired({ until: "20261206" }, now) && !expired({ until: null }, now));
await env.PUBLIC.put(FILE, JSON.stringify({ notices: [{ id: "x1", level: "info", text: "过期的", until: "2026-12-01" }] }));
check("过期的公告：页面上标出来（Evo 不再显示），照样能撤", (await admin.get("/notices")).text.includes("过期了，Evo 不再显示"));
