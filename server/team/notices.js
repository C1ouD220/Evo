// 开发者公告（2026-12-07 用户定的：在后台发，比命令行 tools/notice.py 简单）。页面在 pages_notices.js，只有管理员能用。
//
// 写的是公开存储桶 evotracker 里的 notice.json（https://dl.evotracker.cn/notice.json），Evo 开着"自动检查新版本"时
// 每 30 分钟读一次，显示在窗口的公告卡片里（code/notice_check.py、notice_center.py）。格式见 notice_check.py 开头：
//   {"notices": [{"id": "20261207-1530", "level": "important", "text": "……", "link": "https://evotracker.cn/……",
//                 "until": "2026-12-10", "versions": "<=0.8.3"}], "hk_first": true}
// 用户定的：可以同时挂几条（最多 MAX_NOTICES 条，同 notice_check.MAX_NOTICES，Evo 只显示前几条），新的放最前面；
// 发了不改，要改就撤下重发（玩家那边算新的一条，会再标"新"）。
// - 检查和 Evo 的 notice_check.clean 一样（不对的 Evo 会悄悄去掉或改掉，所以这里直接不让发）：正文一行、最多 200 个字
//   （连着的空格、换行并成一个空格，预览里就是玩家看到的样子）；链接只能是自己网站的 https 地址；日期写成 2026-12-10；
//   版本写成 <=0.8.3、>=0.8.0,<0.9.0。tests/test_notice.py 拿同一批例子对照两边（test.mjs --check-notices）
// - id 是发布时间（北京时间，"20261207-1530"），Evo 的卡片上显示成"12-07"；同一分钟发两条时后面加 -2
// - 文件里别的东西照原样留着（"hk_first"：香港备用线路的远程开关，tools/notice.py --hk-first 拨），公告也只动要撤的那一条
// - 写完马上读回来，和要写的一字不差才算发好；两个人同时发时后写的那个失败（etag），刷新再来
// - 改动记录写"公告：……"（publish.js 算"有改动还没发布"时不算它）
// 这个 Worker 能写整个公开存储桶（R2 的绑定不能只给一个文件），这里只写 notice.json。

import { Refuse } from "./store.js";
import { writeLog } from "./data.js";

export const FILE = "notice.json";
export const MAX_NOTICES = 5;     // 同 code/notice_check.py 的 MAX_NOTICES
export const TEXT_MAX = 200;      // 同 notice_check.TEXT_MAX
export const TRUSTED_HOSTS = ["evotracker.cn", "www.evotracker.cn", "dl.evotracker.cn"];  // 同 code/update_check.py 的 TRUSTED_HOSTS
export const LEVELS = { info: "普通", important: "重要" };
const ID = /^[A-Za-z0-9_-]{1,40}$/;  // 同 notice_check.ID_PATTERN
const VERSION_PART = /^\s*(<=|>=|<|>|==|=)?\s*(\d+\.\d+\.\d+(?:b\d*)?)\s*$/;  // 同 notice_check.versions_ok
const BEIJING = 8 * 3600 * 1000;

const chars = (text) => Array.from(text).length;  // 按字数算（同 Python 的 len），表情不算两个

export function beijingDay(ms) {
  return new Date(ms + BEIJING).toISOString().slice(0, 10);
}

// 真有这一天：2026-12-10（表单里只收这种）；读线上的文件时也认 20261210（Evo 的 date.fromisoformat 也认，tools/notice.py 可能写出来）
function dayOf(text, compact = false) {
  const m = (compact ? /^(\d{4})-?(\d{2})-?(\d{2})$/ : /^(\d{4})-(\d{2})-(\d{2})$/).exec(text);
  if (!m || (compact && text.length !== 10 && text.length !== 8)) return null;
  const day = `${m[1]}-${m[2]}-${m[3]}`;
  const d = new Date(`${day}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === day ? day : null;
}

// 过了 until 那一天（北京时间；Evo 按玩家电脑上的日期）：Evo 不再显示
export function expired(notice, now) {
  const day = notice.until === null ? null : dayOf(notice.until, true);
  return day !== null && day < beijingDay(now);
}

// 自己网站上的 https 地址（同 notice_check.safe_link：https://，主机在 TRUSTED_HOSTS 里）
export function safeLink(text) {
  if (!/^https:\/\//i.test(text)) return false;
  try {
    return TRUSTED_HOSTS.includes(new URL(text).hostname);
  } catch {
    return false;
  }
}

export function versionsOk(rule) {
  return String(rule).split(",").every((part) => VERSION_PART.test(part));
}

// 一条公告像 Evo 那样检查（code/notice_check.clean）：不对返回 null，对的返回 Evo 读到的样子（没写的项是 null）
export function clean(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const { id, text } = raw;
  const level = Object.hasOwn(raw, "level") ? raw.level : "info";  // 写了 "level": null 也不对（同 Python 的 raw.get("level", "info")）
  if (typeof id !== "string" || !ID.test(id)) return null;
  if (!Object.hasOwn(LEVELS, level) || typeof text !== "string" || !text.trim()) return null;
  const until = raw.until ?? null;
  if (until !== null && dayOf(String(until), true) === null) return null;
  const versions = raw.versions ?? null;
  if (versions !== null && !versionsOk(versions)) return null;
  return {
    id, level, text: Array.from(text.trim().split(/\s+/).join(" ")).slice(0, TEXT_MAX).join(""),
    link: raw.link && safeLink(String(raw.link)) ? String(raw.link) : null,
    until: until === null ? null : String(until), versions: versions === null ? null : String(versions),
  };
}

// 表单 → 要发的那一条（不带 id）和每一格的错（{格子名: 一句话}，没错是空的）
export function fromForm(form, now) {
  const errors = {};
  const level = Object.hasOwn(LEVELS, form.level) ? form.level : "info";
  const text = (form.text ?? "").trim().split(/\s+/).join(" ");
  if (!text) errors.text = "正文不能空着";
  else if (chars(text) > TEXT_MAX) errors.text = `正文最多 ${TEXT_MAX} 个字，现在 ${chars(text)} 个：改短一些`;
  const link = (form.link ?? "").trim();
  if (link && (!safeLink(link) || /[\s\\]/.test(link))) errors.link = `链接只能是自己网站上的 https 地址（${TRUSTED_HOSTS.join("、")}）`;
  const until = (form.until ?? "").trim();
  if (until && dayOf(until) === null) errors.until = "日期写成 2026-12-10 这样";
  else if (until && until < beijingDay(now)) errors.until = "这一天已经过了（当天还显示）";
  const versions = (form.versions ?? "").trim();
  if (versions && !versionsOk(versions)) errors.versions = "写成 <=0.8.3 这样；几个条件用英文逗号隔开，如 >=0.8.0,<0.9.0";
  const notice = { level, text };
  if (link) notice.link = link;
  if (until) notice.until = until;
  if (versions) notice.versions = versions;
  return { notice, errors };
}

// 线上现在的文件：{raw: 原样的内容, notices: Evo 读到的那几条（每条带 raw）, etag, broken: 读不懂}
export async function live(publicBucket) {
  const object = await publicBucket.get(FILE);
  if (!object) return { raw: null, notices: [], etag: null, broken: false };
  let raw;
  try {
    raw = JSON.parse(await object.text());
  } catch {
    return { raw: null, notices: [], etag: object.etag, broken: true };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return { raw: null, notices: [], etag: object.etag, broken: true };
  const seen = new Set();
  const notices = [];
  for (const item of Array.isArray(raw.notices) ? raw.notices : []) {
    const notice = clean(item);
    if (notice && !seen.has(notice.id)) {
      seen.add(notice.id);
      notices.push(notice);
    }
  }
  return { raw, notices, etag: object.etag, broken: false };
}

// 发布时间（北京时间）当 id："20261207-1530"；这一分钟已经有了就加 -2、-3
export function newId(now, taken) {
  const t = new Date(now + BEIJING).toISOString();
  const base = `${t.slice(0, 4)}${t.slice(5, 7)}${t.slice(8, 10)}-${t.slice(11, 13)}${t.slice(14, 16)}`;
  let id = base;
  for (let n = 2; taken.has(id); n++) id = `${base}-${n}`;
  return id;
}

// 公告 id 是发布时间时写成"12-07 15:30"，别的写法不写
export function whenText(id) {
  const m = /^\d{4}(\d\d)(\d\d)-(\d\d)(\d\d)/.exec(id);
  return m ? `${m[1]}-${m[2]} ${m[3]}:${m[4]}` : "";
}

async function write(publicBucket, current, data) {
  const body = JSON.stringify(data, null, 1);
  const options = { httpMetadata: { contentType: "application/json; charset=utf-8", cacheControl: "no-cache" } };
  if (current.etag) options.onlyIf = { etagMatches: current.etag };
  const written = await publicBucket.put(FILE, body, options);
  if (!written) throw new Refuse("刚才有人同时在改公告，这次没发出去：刷新页面看看线上现在是什么，再来一次");
  const back = await publicBucket.get(FILE);
  if (!back || (await back.text()) !== body) throw new Refuse(`${FILE} 写进去以后读回来不一样，请再发一次；还不行告诉 Claude`);
}

function brief(text) {
  return chars(text) > 30 ? `${Array.from(text).slice(0, 30).join("")}…` : text;
}

// 发一条：检查过的表单（fromForm 没有错）放到最前面
export async function publishNotice(env, by, form, now) {
  const { notice, errors } = fromForm(form, now);
  if (Object.keys(errors).length) throw new Refuse(Object.values(errors).join("；"));
  const current = await live(env.PUBLIC);
  if (current.broken) throw new Refuse(`线上的 ${FILE} 读不懂（不是正常的格式），没有发：先用 python tools/notice.py --show 看看`);
  if (current.notices.length >= MAX_NOTICES) throw new Refuse(`最多同时挂 ${MAX_NOTICES} 条：先撤下一条`);
  const item = { id: newId(now, new Set(current.notices.map((n) => n.id))), ...notice };
  const rawList = Array.isArray(current.raw?.notices) ? current.raw.notices : [];
  await write(env.PUBLIC, current, { ...(current.raw ?? {}), notices: [item, ...rawList] });
  await writeLog(env.DATA, by, now, `公告：发了一条${notice.level === "important" ? "重要公告" : "公告"}「${brief(notice.text)}」`);
  return item;
}

// 撤下一条：文件里 id 是它的那几条去掉，别的原样
export async function withdrawNotice(env, by, id, now) {
  const current = await live(env.PUBLIC);
  const gone = current.notices.find((n) => n.id === id);
  if (current.broken || !gone) throw new Refuse("线上没有这条公告了（可能刚被别人撤下了）");
  const rawList = current.raw.notices.filter((n) => !(n && typeof n === "object" && n.id === id));
  await write(env.PUBLIC, current, { ...current.raw, notices: rawList });
  await writeLog(env.DATA, by, now, `公告：撤下「${brief(gone.text)}」`);
  return gone;
}
