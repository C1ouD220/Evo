// 后台「素材」页和下载钥匙接口的测试（2026-12-04）。由 test.mjs 运行。素材池用假的（照 server/pool/worker.js 的 Admin 回答）。
// 只有管理员能打开、导航里才有；生成钥匙（只显示一次、只存 SHA-256、名字不能空、最多 20 把）、撤销；
// 接口只认钥匙不认 Cookie、只能 GET；列编号、要详情（最多 100 份）、下载文件原样转过去；一天只记一次"上次用"；
// 没接上素材池时回 503、页面照样能管钥匙；别的网站提交的不收；清空 Evo 自动传的（只有管理员、一次删一部分、说还剩几份，12-07）。

import { handle } from "./worker.js";
import { hash, newToken, update } from "./auth.js";
import { KEYS_FILE } from "./poolkeys.js";
import { DAY, FakeBucket, ORIGIN, check, makeBrowser } from "./testkit.mjs";

const enc = (text) => new TextEncoder().encode(text);

// 假的素材池：三份没藏的素材，exportIds 一页两份（真的是 5000），好测翻页
class FakePool {
  constructor() {
    this.items = [
      { id: "000000000000000a1", sha256: "a".repeat(64), kind: "image", content_type: "image/jpeg", file: enc("jpeg-1") },
      { id: "000000000000000b2", sha256: "b".repeat(64), kind: "image", content_type: "image/png", file: enc("png-2") },
      { id: "000000000000000c3", sha256: "c".repeat(64), kind: "clip", content_type: "video/mp4", file: enc("mp4-3") },
    ];
    this.rowCalls = [];
    this.broken = false;
    this.evo = 12345;
    this.purges = 0;
    this.campaigns = [];
  }
  async overview() {
    if (this.broken) throw new Error("pool down");
    return { totals: { items: 3, images: 2, clips: 1, contributors: 1 }, coverage: [], campaigns: this.campaigns.map((c) => ({ ...c })), evo: this.evo };
  }
  // 征集：照 pool.js 的 saveCampaign（标题空着回 null；active 存成 0 / 1）、deleteCampaign
  async saveCampaign(c) {
    const title = String(c?.title ?? "").trim();
    if (!title) return null;
    const row = { title, note: c.note ?? "", kind: c.kind ?? "", aspect: c.aspect ?? "", lang: c.lang ?? "", event: c.event ?? "",
      active: c.active === false ? 0 : 1, sort: c.sort ?? 0 };
    if (Number.isInteger(c.id)) {
      Object.assign(this.campaigns.find((x) => x.id === c.id), row);
      return c.id;
    }
    this.campaigns.push({ id: this.campaigns.length + 1, ...row });
    return this.campaigns.length;
  }
  async deleteCampaign(id) {
    const before = this.campaigns.length;
    this.campaigns = this.campaigns.filter((c) => c.id !== id);
    return this.campaigns.length < before;
  }
  // 清空 Evo 自动传的：一次删 10000 份（真的是 20 批 × 500）
  async purgeEvo() {
    const deleted = Math.min(this.evo, 10000);
    this.evo -= deleted;
    this.purges += 1;
    return { deleted, left: this.evo };
  }
  async exportIds({ after } = {}) {
    const rest = this.items.filter((i) => i.id > (after ?? ""));
    const page = rest.slice(0, 2);
    return { items: page.map((i) => [i.id, i.sha256]), next: rest.length > 2 ? page.at(-1).id : null };
  }
  async exportRows(ids) {
    this.rowCalls.push(ids);
    return this.items.filter((i) => ids.includes(i.id)).map(({ file, ...row }) => ({ ...row, bytes: file.length, meta: { answers: { place: 1 } } }));
  }
  async exportFile(id) {
    const i = this.items.find((x) => x.id === id);
    return i ? { contentType: i.content_type, bytes: i.file.length, sha256: i.sha256, body: new Response(i.file).body } : null;
  }
}

const pool = new FakePool();
const env = { DATA: new FakeBucket(), PUBLIC: new FakeBucket(), POOL: pool };
let now = Date.UTC(2026, 11, 4, 4, 0);  // 北京时间 12:00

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

// 拿钥匙调接口（不带 Cookie），withEnv：换一个 env（测没接上素材池）
async function api(path, key, { method = "GET", cookie = "", withEnv = env } = {}) {
  const headers = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  if (cookie) headers.Cookie = cookie;
  const response = await handle(new Request(ORIGIN + path, { method, headers }), withEnv, now);
  const bytes = new Uint8Array(await response.arrayBuffer());
  let json = null;
  try { json = JSON.parse(new TextDecoder().decode(bytes)); } catch { /* 文件 */ }
  return { status: response.status, headers: response.headers, bytes, json };
}

const keysDoc = () => env.DATA.json(KEYS_FILE, '{"keys":[]}');

const admin = await join("August", "admin");
const editor = await join("小编", "editor");
const viewer = await join("看看", "viewer");

// ---------- 谁能打开 ----------
let r = await admin.get("/pool");
check("管理员能打开素材页，导航里有「素材」", r.status === 200 && r.text.includes('href="/pool" aria-current="page"'));
check("素材页显示素材池的总数", r.text.includes("算数的素材 <b>3</b> 份") && r.text.includes("录像片段 1"));
check("还没有钥匙", r.text.includes("下载钥匙（0）") && r.text.includes("还没有。"));
r = await editor.get("/pool");
check("编辑打不开素材页（403）", r.status === 403 && r.text.includes("只有管理员"));
check("编辑的导航里没有「素材」", !r.text.includes('href="/pool"'));
r = await viewer.get("/pool");
check("只读的打不开素材页", r.status === 403);
r = await editor.post("/pool/keys", { name: "偷偷" });
check("编辑不能生成钥匙", r.status === 403 && keysDoc().keys.length === 0);

// ---------- 生成钥匙 ----------
r = await admin.post("/pool/keys", { name: "  " });
check("名字空着不行", r.status === 400 && r.text.includes("名字不能空着") && keysDoc().keys.length === 0);
r = await admin.post("/pool/keys", { name: "zx" }, { origin: "https://evil.example" });
check("别的网站提交的不收", r.status === 403 && keysDoc().keys.length === 0);
r = await admin.post("/pool/keys", { name: "zx" });
const key = r.text.match(/id="pool-key" value="([A-Za-z0-9_-]{32})"/)?.[1];
check("生成了：钥匙显示在页面上，带复制按钮", r.status === 200 && key && r.text.includes('data-copy="pool-key"') && r.text.includes("发给「zx」"));
const stored = keysDoc().keys;
check("存下来的是 SHA-256，不是钥匙原文", stored.length === 1 && stored[0].h === (await hash(key)) && !JSON.stringify(stored).includes(key)
  && stored[0].name === "zx" && stored[0].createdBy === "August" && stored[0].used === null);
r = await admin.get("/pool");
check("再打开页面就不显示钥匙了", !r.text.includes(key) && r.text.includes("下载钥匙（1）") && r.text.includes("还没用过"));

// ---------- 接口：认钥匙 ----------
r = await api("/api/pool/ids");
check("没带钥匙 → 401 bad_key", r.status === 401 && r.json.error === "bad_key");
r = await api("/api/pool/ids", newToken());
check("钥匙不对 → 401", r.status === 401);
r = await api("/api/pool/ids", null, { cookie: admin.jar.cookie });
check("只带管理员登录的 Cookie 也不行（接口只认钥匙）", r.status === 401);
r = await api("/api/pool/ids", "short");
check("钥匙格式不对 → 401", r.status === 401);
r = await api("/api/pool/ids", key, { method: "POST" });
check("只能 GET", r.status === 405);

// ---------- 接口：列编号、详情、文件 ----------
const putsBefore = env.DATA.puts;
r = await api("/api/pool/ids", key);
check("列编号：第一页两份，next 接着列", r.status === 200 && r.json.ok && r.json.items.length === 2 && r.json.next === "000000000000000b2"
  && r.headers.get("Cache-Control") === "no-store");
check("今天第一次用：记下上次用的时刻", keysDoc().keys[0].used === now && env.DATA.puts === putsBefore + 1);
r = await api(`/api/pool/ids?after=${r.json.next}`, key);
check("列编号：第二页一份，列完了", r.json.items.length === 1 && r.json.items[0][0] === "000000000000000c3" && r.json.next === null);
r = await api("/api/pool/ids?after=../../x", key);
check("after 乱写就从头列", r.json.items[0][0] === "000000000000000a1");
check("同一天再用不再写文件", env.DATA.puts === putsBefore + 1);
r = await api("/api/pool/rows?ids=000000000000000a1,bad,000000000000000c3", key);
check("要详情：编号不对的不转给素材池，详情原样回", r.status === 200 && r.json.items.length === 2 && r.json.items[0].meta.answers.place === 1
  && JSON.stringify(pool.rowCalls.at(-1)) === JSON.stringify(["000000000000000a1", "000000000000000c3"]));
const callsBefore = pool.rowCalls.length;
r = await api("/api/pool/rows?ids=", key);
check("没给编号：回空的，不问素材池", r.json.items.length === 0 && pool.rowCalls.length === callsBefore);
const many = Array.from({ length: 101 }, (_, i) => "zzzzzzzzzzzzzz" + String(i).padStart(3, "0")).join(",");
r = await api(`/api/pool/rows?ids=${many}`, key);
check("一次超过 100 份 → 400", r.status === 400 && r.json.error === "too_many");
r = await api("/api/pool/file/000000000000000b2", key);
check("下载文件：原样转过来，带类型和 SHA-256", r.status === 200 && new TextDecoder().decode(r.bytes) === "png-2"
  && r.headers.get("Content-Type") === "image/png" && r.headers.get("X-Content-SHA256") === "b".repeat(64));
r = await api("/api/pool/file/zzzzzzzzzzzzzzzzz", key);
check("素材池里没有的（删了、藏了）→ 404", r.status === 404 && r.json.error === "not_found");
r = await api("/api/pool/file/../members.json", key);
check("编号格式不对 → 404，不问素材池", r.status === 404);
r = await api("/api/pool/nothing", key);
check("没有的接口 → 404", r.status === 404);

now += DAY;
await api("/api/pool/ids", key);
check("第二天第一次用：再记一次", keysDoc().keys[0].used === now);
r = await admin.get("/pool");
check("页面上显示上次用的时间", r.text.includes("上次用：刚刚"));

// ---------- 没接上素材池 ----------
r = await api("/api/pool/ids", key, { withEnv: { ...env, POOL: undefined } });
check("没接上素材池 → 503 no_pool", r.status === 503 && r.json.error === "no_pool");
pool.broken = true;
r = await admin.get("/pool");
check("素材池出错：页面照样打开，说问不到", r.status === 200 && r.text.includes("现在问不到素材池") && r.text.includes("下载钥匙（1）"));
pool.broken = false;

// ---------- 撤销 ----------
const id = keysDoc().keys[0].id;
r = await editor.post(`/pool/keys/${id}/revoke`);
check("编辑不能撤销", r.status === 403 && keysDoc().keys.length === 1);
r = await admin.post("/pool/keys/xyz/revoke");
check("编号不对：说清楚", r.status === 400 && r.text.includes("没有这把钥匙"));
r = await admin.post(`/pool/keys/${id}/revoke`);
check("撤销：回到素材页、说撤销了", r.status === 303 && r.location === "/pool?ok=revoked" && keysDoc().keys.length === 0);
r = await api("/api/pool/ids", key);
check("撤销以后钥匙马上用不了", r.status === 401);
r = await admin.get("/pool?ok=revoked");
check("撤销以后的提示", r.text.includes("撤销了：这把钥匙马上就用不了了"));

// ---------- 清空 Evo 自动传的（2026-12-07）----------
r = await admin.get("/pool");
check("还有 Evo 自动传的：显示几份和「删掉」按钮（要再点一次确定）", r.text.includes("清空 Evo 自动传的") && r.text.includes("还有 12,345 份")
  && r.text.includes('action="/pool/purge-evo"') && r.text.includes("确定删掉 Evo 自动传的素材"));
r = await editor.post("/pool/purge-evo");
check("编辑不能删", r.status === 403 && pool.purges === 0);
r = await admin.post("/pool/purge-evo", {}, { origin: "https://evil.example" });
check("别的网站提交的删除不收", r.status === 403 && pool.purges === 0);
r = await admin.post("/pool/purge-evo");
check("删一部分：回到素材页，带着删了几份、还剩几份", r.status === 303 && r.location === "/pool?ok=purged&deleted=10000&left=2345" && pool.purges === 1);
r = await admin.get(r.location);
check("没删完：说还剩几份、再点一次", r.text.includes("删掉了 10,000 份，Evo 自动传的还剩 2,345 份") && r.text.includes("还有 2,345 份"));
r = await admin.post("/pool/purge-evo");
r = await admin.get(r.location);
check("删完了：说一份不剩，「删掉」按钮不再显示", r.text.includes("删完了：这次删掉 2,345 份") && !r.text.includes('action="/pool/purge-evo"'));
r = await admin.get("/pool?ok=purged&deleted=abc");
check("地址里的数乱写：不显示提示", r.status === 200 && !r.text.includes("删完了") && !r.text.includes("删掉了"));
env.POOL = undefined;
r = await admin.post("/pool/purge-evo");
check("没接上素材池：说没删", r.status === 400 && r.text.includes("现在问不到素材池，没有改"));
env.POOL = pool;

// ---------- 征集（2026-12-07）----------
r = await admin.get("/pool");
check("征集：还没有，有加一条的表单（比例里有 16:11）", r.text.includes("征集（0）") && r.text.includes('action="/pool/campaigns"')
  && r.text.includes('<option value="16:11">16:11</option>') && r.text.includes('<option value="lobby">大厅</option>'));
r = await editor.post("/pool/campaigns", { title: "偷偷开" });
check("编辑不能加征集", r.status === 403 && pool.campaigns.length === 0);
r = await admin.post("/pool/campaigns", { title: "  ", aspect: "16:11" });
check("标题空着不行", r.status === 400 && r.text.includes("标题不能空着") && pool.campaigns.length === 0);
r = await admin.post("/pool/campaigns", { title: "征集 16:11 的截图", note: "大厅、经验值页都缺 <b>", aspect: "16:11", lang: "", event: "" });
check("加一条：回到素材页的征集那一块", r.status === 303 && r.location === "/pool?ok=campaign_added#campaigns"
  && pool.campaigns.length === 1 && pool.campaigns[0].aspect === "16:11" && pool.campaigns[0].active === 1 && pool.campaigns[0].lang === "");
r = await admin.get("/pool?ok=campaign_added");
check("列出来：标题、比例、说明（转义）、停用和删掉", r.text.includes("加上了") && r.text.includes("征集（1）") && r.text.includes("征集 16:11 的截图")
  && r.text.includes("<span>16:11</span>") && r.text.includes("大厅、经验值页都缺 &lt;b&gt;") && r.text.includes('action="/pool/campaigns/1/off"')
  && r.text.includes('action="/pool/campaigns/1/delete"'));
r = await admin.post("/pool/campaigns/1/off");
check("停用：网站上不再显示", r.status === 303 && pool.campaigns[0].active === 0 && pool.campaigns[0].title === "征集 16:11 的截图");
r = await admin.get("/pool");
check("停了的标出来，按钮变成开启", r.text.includes("停了</span>") && r.text.includes('action="/pool/campaigns/1/on"'));
r = await admin.post("/pool/campaigns/1/on");
check("开启", r.status === 303 && pool.campaigns[0].active === 1 && pool.campaigns[0].aspect === "16:11");
r = await admin.post("/pool/campaigns/9/off");
check("没有的征集：说清楚", r.status === 400 && r.text.includes("没有这条征集"));
r = await editor.post("/pool/campaigns/1/delete");
check("编辑不能删征集", r.status === 403 && pool.campaigns.length === 1);
r = await admin.post("/pool/campaigns/1/delete", {}, { origin: "https://evil.example" });
check("别的网站提交的删征集不收", r.status === 403 && pool.campaigns.length === 1);
r = await admin.post("/pool/campaigns/1/delete");
check("删掉", r.status === 303 && r.location === "/pool?ok=campaign_deleted#campaigns" && pool.campaigns.length === 0);
r = await admin.post("/pool/campaigns/1/delete");
check("删过的再删：说没有", r.status === 400 && r.text.includes("没有这条征集"));

// ---------- 最多 20 把 ----------
for (let i = 0; i < 20; i++) await admin.post("/pool/keys", { name: `人${i}` });
r = await admin.post("/pool/keys", { name: "第21个" });
check("最多 20 把", keysDoc().keys.length === 20 && r.status === 400 && r.text.includes("最多 20 把"));
