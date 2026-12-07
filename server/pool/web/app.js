// 素材池网站的脚本（server/pool/web，2026-12-02）。
// - 征集清单（用户选的方案 B）：先定你的游戏语言和画面比例（记在这个浏览器里；比例按屏幕的形状先猜），三维就只剩"事件"一维：
//   每张卡片一种事件，按缺的程度排，点卡片弹出"交这一类"，语言、比例、事件已经填好
// - 成果展示（方案 C）：每种语言一张小热力图（行是事件、列是画面比例），越多越蓝，点一格也能补这一格
// - 自由上传、贡献榜、我的贡献、邮箱验证码登录（服务器替你登录 Evo 账户，浏览器只拿到素材池自己的 Cookie）
// 只用浏览器自带的功能，不加载任何外部脚本。接口见 pool.js 开头；用 Cookie 时会改东西的请求要带 X-Pool: 1。
"use strict";

const TYPES = {
  "image/jpeg": { kind: "image", max: 20 * 1024 * 1024 },
  "image/png": { kind: "image", max: 20 * 1024 * 1024 },
  "image/webp": { kind: "image", max: 20 * 1024 * 1024 },
  "video/mp4": { kind: "clip", max: 95 * 1024 * 1024 },
};
// 事件：名字、一句话说明、示意小图上标哪儿（[左, 上, 宽, 高] 按画面的百分比）、对应 Evo 里的哪种画面
const EVENTS = {
  summary: { label: "总结页", what: "一局结束后显示你和队友名次、击杀、伤害的那一页", boxes: [[5, 28, 28, 52], [36, 28, 28, 52], [67, 28, 28, 52]], screen: "summary" },
  xp: { label: "经验值页", what: "结算时经验值、RP 明细的那一页", boxes: [[54, 20, 40, 62]], screen: "xp" },
  lobby: { label: "大厅", what: "能看到段位和分数的大厅（左上角的组队列表）", boxes: [[3, 5, 26, 22]], screen: "lobby" },
  match_start: { label: "开局画面", what: "跳伞前显示模式、地图的横幅", boxes: [[25, 8, 50, 14]], screen: "match_start" },
  hud_top: { label: "右上角数字", what: "对局中右上角：剩余小队、击杀、伤害那几格", boxes: [[73, 4, 24, 15]], screen: "hud_top" },
  knock: { label: "击倒提示", what: "画面中间\"击倒 名字 +150\"那一行（你自己击倒的）", boxes: [[30, 56, 40, 8]], screen: "in_match" },
  assist_knock: { label: "助攻击倒提示", what: "画面中间\"助攻，击倒 名字 +100\"那一行（队友击倒、你打过伤害的）", boxes: [[26, 56, 48, 8]], screen: "in_match" },
  kill: { label: "击杀提示", what: "击杀对手那一刻：中间的提示，右上角击杀数变了", boxes: [[30, 56, 40, 8], [73, 4, 24, 15]], screen: "in_match" },
  eliminated: { label: "淘汰画面", what: "小队被淘汰时显示排名第几的画面", boxes: [[24, 30, 52, 30]], screen: "eliminated" },
  champion: { label: "捍卫者横幅", what: "拿到第一名时顶上那条写着\"捍卫者\"的横幅", boxes: [[18, 12, 64, 26]], screen: "champion" },
  spectate: { label: "观战", what: "成盒以后观战队友或对手（顶上写着\"观战\"）", boxes: [[38, 4, 24, 9]], screen: "in_match" },
  // 开箱（2026-12-02 用户要的）：示意小图照用户给的两张截图标的位置
  pack_open: { label: "开箱界面", what: "开启组合包的那一页：左上角\"开启组合包\"和你有几个、中间的组合包、下面\"开启 1 个\"那一排按钮",
    boxes: [[4, 8, 17, 7], [4, 19, 20, 10], [33, 84, 52, 9], [76, 7, 20, 34]], screen: "pack" },
  pack_multi: { label: "开箱结束（开多个）", what: "一次开好几个组合包（\"开启 5 个\"、\"最高\"），开完的\"组合包奖励\"页：左上角拿到的几样东西，右下角是这一样的名字和品质。只开一个时没有这一页",
    boxes: [[3, 8, 17, 7], [3, 18, 28, 20], [4, 40, 28, 6], [82, 82, 15, 11]], screen: "pack" },
  in_match: { label: "对局中任意画面", what: "跑图、开箱、打架、看地图都行", boxes: [[2, 3, 96, 94, "soft"]], screen: "in_match" },
};
// 游戏语言只放这三种（2026-12-02 用户定的；Evo 也只认这三种）
const LANGS = [["zh-CN", "简体中文"], ["zh-TW", "繁體中文"], ["en", "English"]];
// 征集清单的示例图（2026-12-02 用户要的：换成素材库里的真实截图）：img/ex/<事件>.webp，都是开发者自己的截图和录像（16:9 简体），
// 别的玩家的名字、ID 和开发者自己的游戏名都打了码（做图的脚本见 docs/底座.md"素材池"）。MARKS：示例图上要看的地方，画蓝框
const HUD_BOX = [79, 2, 16, 9.5];  // 右上角剩余小队、击杀那几格
const MARKS = { hud_top: [HUD_BOX], kill: [HUD_BOX], knock: [[39, 66.5, 25, 5]], assist_knock: [[40, 67.5, 27, 4.5]] };
const LANG = Object.fromEntries(LANGS);
// 画面比例（2026-12-02 用户定的）：4:3 分拉伸和带黑边，其他的让玩家填游戏的长和宽
const ASPECT_LABEL = { "4:3-stretch": "4:3 拉伸", "4:3-bars": "4:3 带黑边", other: "其他" };
const ASPECT_HINT = {
  "16:11": "16:11：游戏是 16:11 的分辨率（如 1920×1320），比 16:9 高一些。",
  "4:3-stretch": "4:3 拉伸：游戏是 4:3 的分辨率（如 1440×1080），拉满了 16:9 的屏幕，人物看起来变宽，没有黑边。",
  "4:3-bars": "4:3 带黑边：游戏画面的上下或左右有黑边（4:3 的显示器、没加去黑边的启动项时常见）。",
  other: "其他：填你在游戏里设的分辨率，长是横着的像素、宽是竖着的像素。",
};
const aspectName = (a) => ASPECT_LABEL[a] || a || "其他";
const ERRORS = {
  bad_email: "邮箱格式不对", too_often: "太频繁了，过一会儿再试", send_failed: "验证码没发出去，过一会儿再试",
  busy: "今天发的验证码太多了，晚点再试", no_code: "先点\"发送验证码\"", expired: "验证码过期了，重新发一个", bad_code: "验证码不对",
  too_many_tries: "输错太多次，这个验证码作废了，重新发一个", turnstile: "人机验证没过，刷新页面再试", account_unavailable: "账户服务器暂时连不上，过一会儿再试",
  signed_out: "登录已失效，请重新登录", banned: "这个账户不能再上传", too_many: "传得太快了，歇一分钟再传", bad_type: "这种文件不收",
  too_large: "文件太大", bad_file: "文件内容和格式对不上", bad_sha256: "文件传的时候坏了，再传一次", bad_meta: "说明写得太长了",
  name_not_allowed: "这个昵称不能显示在榜上（像邮箱、QQ 号，或者有不合适的词），先在 Evo 账户页改个昵称", not_found: "已经没有了",
};
const LEVEL_TEXT = ["急缺", "还要", "有一些", "够多了"];
const STORE = "evo-pool-setup";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const state = { me: null, before: null, needs: null, cube: new Map(), levels: [5, 30, 200], events: Object.keys(EVENTS),
  aspects: ["16:9", "16:10", "16:11", "4:3-stretch", "4:3-bars"], setup: { lang: "zh-CN", aspect: "16:9", w: "", h: "" }, guessed: null, sheet: null, after: null };

// ---------- 小工具 ----------

function errorText(reply, status) {
  const code = reply && reply.error;
  if (code === "too_often" && reply.wait) return `太频繁了，${Math.ceil(reply.wait)} 秒后再试`;
  if (code === "bad_code" && reply.left != null) return `验证码不对，还能再试 ${reply.left} 次`;
  return ERRORS[code] || (status ? `服务器出错了（${status}），过一会儿再试` : "连不上服务器，检查一下网络");
}

async function api(path, { method = "GET", body } = {}) {
  const init = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
  if (method !== "GET") init.headers["X-Pool"] = "1";
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers["Content-Type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    return { ok: false, status: 0, data: null, text: errorText(null, 0) };
  }
  const data = await res.json().catch(() => null);
  return { ok: res.ok && data && data.ok, status: res.status, data, text: res.ok ? "" : errorText(data, res.status) };
}

const fmt = (n) => (typeof n === "number" ? n.toLocaleString("zh-CN") : "—");
function el(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "style") Object.assign(node.style, v);  // 用脚本设（_headers 的 CSP 不许写 style="…"，2026-12-02 线上才发现）
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) node.append(kid);
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "ico");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}
function when(ts) {
  const d = new Date(ts);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function store(value) {
  try {
    if (value === undefined) return JSON.parse(localStorage.getItem(STORE) || "null");
    localStorage.setItem(STORE, JSON.stringify(value));
  } catch { /* 隐私模式等存不了：照样能用，只是下次要重新选 */ }
  return null;
}
function shot(event, extra = "") {
  const box = el("div", { class: `shot ${extra}`.trim() });
  if (EVENTS[event]) {  // 真实截图 + 要看的地方的蓝框
    box.classList.add("real");
    box.append(el("img", { src: `img/ex/${event}.webp`, alt: `示例：${EVENTS[event].label}`, loading: "lazy", decoding: "async", width: "640", height: "360" }));
    for (const [x, y, w, h] of MARKS[event] || []) {
      box.append(el("span", { class: "mark", "aria-hidden": "true", style: { left: `${x}%`, top: `${y}%`, width: `${w}%`, height: `${h}%` } }));
    }
    return box;
  }
  box.setAttribute("aria-hidden", "true");  // 没有示例图（不知道是什么画面）：画一块深色的示意
  for (const [x, y, w, h, soft] of EVENTS.in_match.boxes) {
    box.append(el("span", { class: `r${soft ? " soft" : ""}`, style: { left: `${x}%`, top: `${y}%`, width: `${w}%`, height: `${h}%` } }));
  }
  return box;
}
const levelOf = (n) => state.levels.findIndex((t) => n < t) === -1 ? 3 : state.levels.findIndex((t) => n < t);
const have = (lang, aspect, event) => (aspect === "other" || aspect === ""
  ? [...state.cube.entries()].filter(([k]) => { const [l, a, e] = k.split("|"); return l === lang && e === event && !state.aspects.includes(a); })
    .reduce((sum, [, n]) => sum + n, 0)
  : state.cube.get(`${lang}|${aspect}|${event}`) || 0);
const customRes = (st) => (st.aspect === "other" && st.w && st.h ? `${st.w}×${st.h}` : "");
const eventLabel = (e) => (EVENTS[e] ? EVENTS[e].label : e ? e : "都行");

// ---------- 你的配置 ----------

function guessAspect() {
  const w = Math.max(screen.width, screen.height), h = Math.min(screen.width, screen.height);
  const ratio = w / h;
  const table = { "16:9": 16 / 9, "16:10": 16 / 10, "4:3-bars": 4 / 3 };  // 4:3 的显示器多半带黑边
  const pw = Math.round(w * devicePixelRatio), ph = Math.round(h * devicePixelRatio);
  let best = null;
  for (const [name, v] of Object.entries(table)) if (Math.abs(v - ratio) < 0.04 && state.aspects.includes(name)) best = name;
  // 带鱼屏这些不在主流里的：先猜"其他"，长和宽填屏幕的分辨率
  return best ? { aspect: best, size: `${pw}×${ph}` } : { aspect: "other", size: `${pw}×${ph}`, w: String(pw), h: String(ph) };
}
function guessLang() {
  const l = (navigator.language || "zh-CN").toLowerCase();
  if (l.startsWith("zh")) return /tw|hk|mo|hant/.test(l) ? "zh-TW" : "zh-CN";
  return "en";  // 浏览器不是中文的，多半玩英文
}
function loadSetup() {
  const saved = store();
  state.guessed = guessAspect();
  state.setup = {
    lang: saved && LANG[saved.lang] ? saved.lang : guessLang(),
    aspect: saved && (state.aspects.includes(saved.aspect) || saved.aspect === "other") ? saved.aspect
      : (state.guessed ? state.guessed.aspect : "16:9"),
    w: saved && saved.w ? String(saved.w) : (!saved && state.guessed.w) || "",
    h: saved && saved.h ? String(saved.h) : (!saved && state.guessed.h) || "",
  };
  state.chosen = !!saved;
}
function renderSetup() {
  const pick = (box, items, current, key) => {
    box.replaceChildren(...items.map(([value, label]) => el("button", {
      type: "button", role: "radio", class: `pill${key === "aspect" ? " latin" : ""}`, "aria-checked": String(value === current), text: label,
      onclick: () => { state.setup[key] = value; state.chosen = true; store(state.setup); renderSetup(); renderCards(); },
    })));
  };
  pick($("#pick-lang"), LANGS, state.setup.lang, "lang");
  pick($("#pick-aspect"), [...state.aspects, "other"].map((a) => [a, aspectName(a)]), state.setup.aspect, "aspect");
  $("#custom-res").hidden = state.setup.aspect !== "other";
  $("#res-w").value = state.setup.w;
  $("#res-h").value = state.setup.h;
  const base = state.chosen ? "记在这个浏览器里了，下次打开还是这个配置。"
    : state.guessed ? `按你的屏幕（${state.guessed.size}）猜的是 ${aspectName(state.guessed.aspect)}，玩的时候不是这个比例就改一下。`
      : "选一下你玩的时候的游戏语言和画面比例。";
  $("#setup-hint").textContent = ASPECT_HINT[state.setup.aspect] ? `${ASPECT_HINT[state.setup.aspect]} ${base}` : base;
}

function wireCustom() {  // 画面比例选"其他"：长、宽两个框，填了就记住
  const ok = (v) => /^\d{3,5}$/.test(v) && +v >= 320 && +v <= 10000;
  const save = () => {
    const w = $("#res-w").value.trim(), h = $("#res-h").value.trim();
    state.setup.w = ok(w) ? w : "";
    state.setup.h = ok(h) ? h : "";
    $("#res-msg").textContent = (w && !ok(w)) || (h && !ok(h)) ? "填 320 到 10000 之间的数字，比如 2560 和 1080" : "";
    state.chosen = true;
    store(state.setup);
  };
  ["#res-w", "#res-h"].forEach((id) => $(id).addEventListener("input", save));
}

// ---------- 征集清单的卡片 ----------

function renderCards() {
  const list = $("#cards");
  list.removeAttribute("aria-busy");
  const { lang, aspect } = state.setup;
  const order = state.events.filter((e) => EVENTS[e]);
  const rows = order.map((event, i) => ({ event, i, n: have(lang, aspect, event) })).sort((a, b) => (a.n - b.n) || (a.i - b.i));
  list.replaceChildren(...rows.map(({ event, n }) => {
    const lv = levelOf(n);
    const info = EVENTS[event];
    return el("li", {}, el("button", {
      type: "button", class: `ecard lv${lv}${lv <= 1 ? " need" : ""}`, onclick: () => openSheet({ lang, aspect, event, res: customRes(state.setup) }),
      "aria-label": `${info.label}，已有 ${n} 份，${LEVEL_TEXT[lv]}，点了交这一类`,
    },
    el("span", { class: "ecard-top" }, el("span", { class: "badge", text: LEVEL_TEXT[lv] })),
    el("h3", { text: info.label }),
    shot(event),
    el("p", { class: "ecard-what", text: info.what }),
    el("div", { class: "meter", "aria-hidden": "true" }, el("span", { style: { width: `${Math.min(100, (n / state.levels[2]) * 100)}%` } })),
    el("span", { class: "ecard-foot" }, el("span", {}, "已有 ", el("b", { text: fmt(n) }), " 份"), el("span", { class: "ecard-go" }, "交这一类", icon("arrow")))));
  }));
}  // 卡片下面原来有一行"急缺（0–4 份）……"的图例，用户 12-02 说不要

// ---------- 正在征集（2026-12-07，第一条是 16:11）----------
// 后台写的征集（/v1/needs 的 campaigns，只有开着的）显示在征集清单最上面。指定了事件的点了直接交这一类；
// 只指定了语言、比例的点了把上面的配置换成它，下面的卡片就是这种配置缺的画面
function pickCampaign(c) {
  if (c.lang && LANG[c.lang]) state.setup.lang = c.lang;
  if (c.aspect) state.setup.aspect = state.aspects.includes(c.aspect) ? c.aspect : "other";
  state.chosen = true;
  store(state.setup);
  renderSetup();
  renderCards();
  $("#setup").scrollIntoView({ block: "start" });
}

function renderCampaigns() {
  const list = $("#campaigns");
  const items = (state.needs && Array.isArray(state.needs.campaigns)) ? state.needs.campaigns : [];
  list.hidden = !items.length;
  list.replaceChildren(...items.map((c) => {
    const target = { lang: c.lang, aspect: c.aspect, event: c.event, title: c.title, note: c.note };
    const tags = [c.lang && (LANG[c.lang] || c.lang), c.aspect && aspectName(c.aspect), c.event && eventLabel(c.event)].filter(Boolean);
    const go = c.event ? { text: "交这一类", onclick: () => openSheet(target) }
      : c.aspect ? { text: `我玩的是 ${aspectName(c.aspect)}`, onclick: () => pickCampaign(c) }
        : { text: "去上传", onclick: () => openSheet(target) };
    return el("li", { class: "need" },
      el("h3", { class: "need-title", text: c.title }),
      c.note ? el("p", { class: "need-note", text: c.note }) : null,
      tags.length ? el("div", { class: "need-tags" }, ...tags.map((t) => el("span", { class: "tag latin", text: t }))) : null,
      el("div", { class: "need-foot" },
        el("span", { class: "need-have" }, "已有 ", el("b", { class: "num", text: fmt(c.have || 0) }), " 份"),
        el("button", { type: "button", class: "btn btn-primary btn-sm", onclick: go.onclick }, go.text, icon("arrow"))));
  }));
}

// ---------- 成果展示 ----------

function renderShowcase() {
  const box = $("#smalls");
  box.removeAttribute("aria-busy");
  const langsHere = LANGS.map(([code]) => code);  // 只展示这三种语言
  const aspects = [...state.aspects, ""];
  const events = state.events.filter((e) => EVENTS[e]);
  const cell = (lang, aspect, event) => aspect ? have(lang, aspect, event)
    : [...state.cube.entries()].filter(([k]) => { const [l, a, e] = k.split("|"); return l === lang && e === event && !state.aspects.includes(a); })
      .reduce((s, [, n]) => s + n, 0);
  box.replaceChildren(...[...langsHere].map((lang) => {
    let total = 0;
    const body = events.map((event) => el("tr", {}, el("th", { class: "ev", scope: "row", text: EVENTS[event].label }), ...aspects.map((aspect) => {
      const n = cell(lang, aspect, event);
      total += n;
      const sh = n === 0 ? 0 : n < 30 ? 1 : n < 200 ? 2 : 3;
      return el("td", {}, el("button", {
        type: "button", class: `sq sh${sh}`, text: n ? fmt(n) : "·",
        title: `${LANG[lang] || lang} · ${aspect ? aspectName(aspect) : "其他比例"} · ${EVENTS[event].label}：${n} 份`,
        "aria-label": `${LANG[lang] || lang}，${aspect ? aspectName(aspect) : "其他比例"}，${EVENTS[event].label}，${n} 份`,
        onclick: () => openSheet({ lang, aspect: aspect || "other", event }),
      }));
    })));
    return el("div", { class: "small" },
      el("h3", {}, LANG[lang] || lang, el("span", { text: `${fmt(total)} 份` })),
      el("table", { class: "sm" },
        el("thead", {}, el("tr", {}, el("th", { class: "ev" }), ...aspects.map((a) => el("th", { scope: "col", text: a ? aspectName(a).replace(" ", "\n") : "其他" })))),
        el("tbody", {}, body)));
  }));
}

// ---------- 交这一类 ----------

function openSheet(target) {
  if (!state.me) { state.after = () => openSheet(target); openLogin(); return; }
  state.sheet = target;
  const { lang, aspect, event } = target;
  $("#h-sheet").textContent = target.title || `交这一类：${eventLabel(event)}`;
  $("#sheet-chips").replaceChildren(
    el("span", { class: "chip" }, el("small", { text: "语言" }), LANG[lang] || lang || "都行"),
    el("span", { class: "chip" }, el("small", { text: "比例" }), aspect ? `${aspectName(aspect)}${target.res ? `（${target.res}）` : ""}` : "都行"),
    el("span", { class: "chip" }, el("small", { text: "事件" }), eventLabel(event)));
  $("#sheet-shot").replaceWith(Object.assign(shot(event || "in_match", "shot-lg"), { id: "sheet-shot" }));
  $("#sheet-what").textContent = target.note || (EVENTS[event] ? `要的是：${EVENTS[event].what}。截图、录像片段都行。` : "什么画面都行。");
  $("#sheet-have").textContent = event ? `这一格现在有 ${fmt(have(lang, aspect, event))} 份。` : "";
  $("#sheet .queue").replaceChildren();
  $$('#sheet input[type="text"]').forEach((input) => { input.value = ""; });
  $("#sheet").showModal();
}

// ---------- 登录 ----------

function renderAccount() {
  const box = $("#account");
  box.replaceChildren();
  const me = state.me;
  $$("[data-when]").forEach((n) => { n.hidden = (n.dataset.when === "in") !== !!me; });
  if (!me) {
    box.append(el("button", { type: "button", class: "btn btn-primary btn-sm", text: "登录", onclick: openLogin }));
    return;
  }
  box.append(el("span", { class: "who" }, icon("user"), el("span", { class: "who-name", text: me.account.nickname || "玩家" })),
    el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "退出", onclick: logout }));
  $$("[data-show]").forEach((b) => b.setAttribute("aria-checked", String((b.dataset.show === "1") === !!me.account.show_name)));
  $("#mine-count").replaceChildren("一共", el("span", { class: "num", text: ` ${fmt(me.items)} ` }), "份",
    me.web_items ? `（网站上传 ${fmt(me.web_items)} 份）` : "");
}

function openLogin() {
  $("#login-msg").textContent = "";
  $("#login").showModal();
  $("#l-email").focus();
}

async function sendCode() {
  const email = $("#l-email").value.trim();
  const msg = $("#login-msg");
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
    msg.className = "form-msg bad";
    msg.textContent = "邮箱格式不对";
    return;
  }
  const btn = $("#l-send");
  btn.disabled = true;
  msg.className = "form-msg";
  msg.textContent = "正在发…";
  const r = await api("/v1/web/code", { method: "POST", body: { email } });
  if (!r.ok) {
    btn.disabled = false;
    msg.className = "form-msg bad";
    msg.textContent = r.text;
    return;
  }
  msg.textContent = `验证码发到了 ${email}，收不到看看垃圾邮件。`;
  $("#code-row").hidden = false;
  $("#l-go").hidden = false;
  $("#l-code").focus();
  let wait = Math.ceil((r.data && r.data.wait) || 60);
  const tick = setInterval(() => {
    wait -= 1;
    btn.textContent = wait > 0 ? `重新发（${wait}）` : "重新发";
    if (wait <= 0) { clearInterval(tick); btn.disabled = false; }
  }, 1000);
}

async function login(e) {
  e.preventDefault();
  if ($("#code-row").hidden) { sendCode(); return; }
  const email = $("#l-email").value.trim();
  const code = $("#l-code").value.trim();
  const msg = $("#login-msg");
  if (!/^\d{6}$/.test(code)) {
    msg.className = "form-msg bad";
    msg.textContent = "验证码是 6 位数字";
    return;
  }
  const btn = $("#l-go");
  btn.disabled = true;
  msg.className = "form-msg";
  msg.textContent = "正在登录…";
  const r = await api("/v1/web/login", { method: "POST", body: { email, code } });
  btn.disabled = false;
  if (!r.ok) {
    msg.className = "form-msg bad";
    msg.textContent = r.text;
    return;
  }
  state.me = r.data;
  $("#login").close();
  $("#l-code").value = "";
  renderAccount();
  renderMeRank();
  loadMine(true);
  const after = state.after;
  state.after = null;
  if (after) after();
}

async function logout() {
  await api("/v1/web/logout", { method: "POST" });
  state.me = null;
  renderAccount();
  renderMeRank();
  $("#mine-grid").replaceChildren();
}

// ---------- 上传（征集清单的弹窗和自由上传共用） ----------

async function sha256(buffer) {
  const hash = await crypto.subtle.digest("SHA-256", buffer);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function aspectOf(w, h) {
  if (!w || !h) return "";
  const r = w / h;
  const table = [["16:9", 16 / 9], ["16:10", 16 / 10], ["4:3", 4 / 3], ["5:4", 5 / 4], ["21:9", 21 / 9], ["32:9", 32 / 9]];
  const hit = table.find(([, v]) => Math.abs(v - r) < 0.02);
  return hit ? hit[0] : "";
}

async function imageSize(file) {
  try {
    const bmp = await createImageBitmap(file);
    const size = [bmp.width, bmp.height];
    bmp.close();
    return size;
  } catch {
    return [null, null];
  }
}

function send(file, sha, meta, onProgress) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/v1/items");
    xhr.withCredentials = true;
    xhr.setRequestHeader("Content-Type", file.type);
    xhr.setRequestHeader("X-Content-SHA256", sha);
    xhr.setRequestHeader("X-Pool-Meta", encodeURIComponent(JSON.stringify(meta)));
    xhr.setRequestHeader("X-Pool", "1");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* 不是 JSON */ }
      resolve({ ok: xhr.status === 200 && data && data.ok, data, text: errorText(data, xhr.status), status: xhr.status });
    };
    xhr.onerror = () => resolve({ ok: false, text: errorText(null, 0) });
    xhr.send(file);
  });
}

const jobs = [];
let running = false;

function addFiles(files, target, queue) {
  if (!state.me) { openLogin(); return; }
  for (const file of files) {
    const spec = TYPES[file.type];
    const thumb = spec && spec.kind === "image" ? el("img", { class: "job-thumb", alt: "", src: URL.createObjectURL(file) }) : el("span", { class: "job-thumb" }, icon("video"));
    const stateEl = el("span", { class: "job-state", text: "等着传" });
    const bar = el("span");
    queue.prepend(el("li", { class: "job" }, thumb, el("span", { class: "job-name", text: file.name }), stateEl, el("div", { class: "job-bar" }, bar)));
    if (!spec) { stateEl.textContent = "这种文件不收"; stateEl.classList.add("bad"); continue; }
    if (file.size > spec.max) { stateEl.textContent = `太大了（最大 ${spec.max / 1024 / 1024} MB）`; stateEl.classList.add("bad"); continue; }
    jobs.push({ file, spec, stateEl, bar, target: { ...target } });
  }
  run();
}

async function run() {
  if (running) return;
  running = true;
  while (jobs.length) {
    const job = jobs.shift();
    const { file, stateEl, bar, target } = job;
    stateEl.textContent = "准备中…";
    const sha = await sha256(await file.arrayBuffer());
    const check = await api(`/v1/items/check?sha256=${sha}`);
    if (check.ok && check.data.exists) {
      bar.style.width = "100%";
      stateEl.textContent = "传过了";
      stateEl.classList.add("ok");
      continue;
    }
    const [width, height] = job.spec.kind === "image" ? await imageSize(file) : [null, null];
    const meta = { reason: "web" };
    if (target.event) Object.assign(meta, { event: target.event, screen: EVENTS[target.event] ? EVENTS[target.event].screen : "" });
    if (target.lang) meta.lang = target.lang;
    if (target.aspect) meta.aspect = target.aspect;
    if (target.aspect === "other" && target.res) {
      const [gw, gh] = target.res.split("×").map(Number);
      Object.assign(meta, { game_width: gw, game_height: gh });
    }
    if (target.note) meta.note = target.note;
    if (target.evo_answer) meta.evo_answer = target.evo_answer;  // Evo 当时给的答案（没识别到是"无"）
    if (target.correct_answer) meta.correct_answer = target.correct_answer;  // 玩家认为正确的答案
    if (width) {
      Object.assign(meta, { width, height, image_aspect: aspectOf(width, height) });
      if (!meta.aspect) meta.aspect = meta.image_aspect;
    }
    stateEl.textContent = "正在传 0%";
    const r = await send(file, sha, meta, (p) => { bar.style.width = `${Math.round(p * 100)}%`; stateEl.textContent = `正在传 ${Math.round(p * 100)}%`; });
    if (r.ok) {
      bar.style.width = "100%";
      stateEl.textContent = r.data.duplicate ? "传过了" : "传好了，谢谢！";
      stateEl.classList.add("ok");
      if (!r.data.duplicate) refreshAfterUpload();
    } else {
      stateEl.textContent = r.text;
      stateEl.classList.add("bad");
      if (r.status === 401) { state.me = null; renderAccount(); openLogin(); jobs.length = 0; }
      if (r.status === 429) { jobs.unshift(job); stateEl.textContent = "传得太快了，一分钟后接着传"; await new Promise((ok) => setTimeout(ok, 60000)); }
    }
  }
  running = false;
}

let refreshTimer = null;
function refreshAfterUpload() {  // 传完一批再刷新一次数字和"我的贡献"（征集清单服务器缓存 2 分钟，数字会晚一点变）
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    const me = await api("/v1/me");
    if (me.ok) { state.me = me.data; renderAccount(); renderMeRank(); }
    loadMine(true);
  }, 1500);
}

function wireUploader(form, target) {
  const input = $("input[type=file]", form), drop = $("[data-drop]", form), queue = $(".queue", form);
  input.addEventListener("change", () => { addFiles([...input.files], target(), queue); input.value = ""; });
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); addFiles([...e.dataTransfer.files], target(), queue); });
  form.addEventListener("submit", (e) => e.preventDefault());  // 说明框里按回车不整页提交
}

function fillFreeForm() {
  const form = $("#free-form");
  const opts = (select, items, current) => select.replaceChildren(...items.map(([v, label]) => el("option", { value: v, text: label, selected: v === current })));
  opts($('[data-f="event"]', form), [["", "不知道 / 好几种"], ...state.events.filter((e) => EVENTS[e]).map((e) => [e, EVENTS[e].label])], "");
  opts($('[data-f="lang"]', form), [["", "不知道"], ...LANGS], state.setup.lang);
  opts($('[data-f="aspect"]', form), [["", "不知道"], ...state.aspects.map((a) => [a, aspectName(a)]), ["other", "其他（填长和宽）"]], state.setup.aspect);
  const sel = $('[data-f="aspect"]', form), box = $("[data-free-res]", form);
  const sync = () => { box.hidden = sel.value !== "other"; };
  sel.addEventListener("change", sync);
  $('[data-f="w"]', form).value = state.setup.w;
  $('[data-f="h"]', form).value = state.setup.h;
  sync();
}

// ---------- 贡献榜 ----------

function renderTotals(totals) {
  if (!totals) return;
  $$("[data-total]").forEach((n) => { n.textContent = fmt(totals[n.dataset.total]); });
}

function renderBoard(data) {
  const list = $("#board-list");
  list.removeAttribute("aria-busy");
  list.replaceChildren();
  const rows = (data && data.board) || [];
  if (!rows.length) {
    list.replaceWith(el("p", { class: "board-empty", id: "board-list", text: "还没有人上榜。在征集清单里点一张卡片交第一份，你就是第 1 名。" }));
    return;
  }
  for (const r of rows) {
    list.append(el("li", { class: `row${r.rank <= 3 ? " top3" : ""}${r.rank === 1 ? " top1" : ""}` },
      el("span", { class: "rank", text: String(r.rank).padStart(2, "0") }),
      el("span", { class: `player${r.name ? "" : " anon"}`, text: r.name || "匿名玩家" }),
      el("span", { class: "count" }, el("span", { class: "num", text: fmt(r.items) }), "份")));
  }
}

function renderMeRank() {
  const box = $("#me-rank");
  const me = state.me;
  if (!me) { box.hidden = true; return; }
  box.replaceChildren();
  if (me.rank) {
    box.append("你现在是", el("strong", { text: `第 ${me.rank} 名` }), `网站上传 ${fmt(me.web_items)} 份`,
      el("span", { class: "muted", text: me.account.show_name ? "榜上显示你的昵称" : "榜上显示成匿名" }));
  } else {
    box.append(el("span", { text: "你还没在网站上传过，交一份就能上榜。" }),
      me.items ? el("span", { class: "muted", text: `Evo 自动传的 ${fmt(me.items)} 份不算进榜。` }) : null);
  }
  box.hidden = false;
}

// ---------- 我的贡献 ----------

async function loadMine(reset) {
  if (!state.me) return;
  if (reset) state.before = null;
  const grid = $("#mine-grid");
  const r = await api(`/v1/my/items${state.before ? `?before=${state.before}` : ""}`);
  if (!r.ok) return;
  if (reset) grid.replaceChildren();
  for (const item of r.data.items) grid.append(tile(item));
  state.before = r.data.items.length ? r.data.items[r.data.items.length - 1].id : state.before;
  $("#mine-more").hidden = !r.data.more;
  $("#mine-empty").hidden = grid.children.length > 0;
}

function describe(item) {
  const what = EVENTS[item.event] ? EVENTS[item.event].label : "";
  return [what, item.aspect ? aspectName(item.aspect) : "", LANG[item.lang], item.width ? `${item.width}×${item.height}` : ""].filter(Boolean).join(" · ")
    || "没写是什么画面";
}

function tile(item) {
  const file = `/v1/my/items/${item.id}/file`;
  const media = item.kind === "image"
    ? el("img", { src: file, alt: describe(item), loading: "lazy", decoding: "async" })
    : el("span", { class: "tile-video" }, icon("video"));
  const node = el("li", { class: "tile" },
    el("button", { type: "button", class: "tile-open", "aria-label": `查看：${describe(item)}`, onclick: () => view(item) }, media,
      el("span", { class: "tile-src", text: item.source === "web" ? "网站上传" : "Evo 自动" })),
    el("div", { class: "tile-info" }, el("span", { text: `${describe(item)} · ${when(item.captured_at || item.created_at)}` }),
      el("button", { type: "button", class: "icon-btn", "aria-label": "删掉这一份", title: "删掉", onclick: () => remove(item, node) }, icon("trash"))));
  return node;
}

function view(item) {
  const file = `/v1/my/items/${item.id}/file`;
  $("#viewer-media").replaceChildren(item.kind === "image" ? el("img", { src: file, alt: describe(item) }) : el("video", { src: file, controls: true, autoplay: true }));
  $("#viewer-meta").textContent = `${describe(item)} · ${item.source === "web" ? "网站上传" : "Evo 自动传的"} · 传上来：${when(item.created_at)}`;
  $("#viewer").showModal();
}

async function remove(item, node) {
  if (!confirm("删掉这一份？服务器上也会删掉，不能恢复。")) return;
  node.classList.add("gone");
  const r = await api(`/v1/my/items/${item.id}`, { method: "DELETE" });
  if (!r.ok && r.status !== 404) { node.classList.remove("gone"); alert(r.text); return; }
  node.remove();
  state.me.items = Math.max(0, (state.me.items || 1) - 1);
  if (item.source === "web") state.me.web_items = Math.max(0, (state.me.web_items || 1) - 1);
  renderAccount();
  $("#mine-empty").hidden = $("#mine-grid").children.length > 0;
}

async function setShowName(show) {
  const note = $("#show-note");
  const r = await api("/v1/me", { method: "POST", body: { show_name: show } });
  if (!r.ok) { note.textContent = r.text; note.hidden = false; return; }
  note.hidden = true;
  state.me = r.data;
  renderAccount();
  renderMeRank();
}

// ---------- 开始 ----------

function wire() {
  $$("[data-login]").forEach((b) => b.addEventListener("click", openLogin));
  $$("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
  $("#login").addEventListener("close", () => { if (!state.me) state.after = null; });
  $("#viewer").addEventListener("close", () => $("#viewer-media").replaceChildren());
  $("#viewer").addEventListener("click", (e) => { if (e.target.id === "viewer") e.target.close(); });
  $("#l-send").addEventListener("click", sendCode);
  $("#login-form").addEventListener("submit", login);
  wireUploader($("#sheet-form"), () => ({
    ...state.sheet, note: $('#sheet [data-f="note"]').value.trim() || (state.sheet && state.sheet.title) || "",
    evo_answer: $('#sheet [data-f="evo_answer"]').value.trim(), correct_answer: $('#sheet [data-f="correct_answer"]').value.trim(),
  }));
  const free = $("#free-form");
  wireUploader(free, () => {
    const aspect = $('[data-f="aspect"]', free).value;
    const w = $('[data-f="w"]', free).value.trim(), h = $('[data-f="h"]', free).value.trim();
    const res = aspect === "other" && /^\d{3,5}$/.test(w) && /^\d{3,5}$/.test(h) ? `${w}×${h}` : "";
    return { event: $('[data-f="event"]', free).value, lang: $('[data-f="lang"]', free).value, aspect, res,
      note: $('[data-f="note"]', free).value.trim() };
  });
  wireCustom();
  $$("[data-show]").forEach((b) => b.addEventListener("click", () => { if (b.getAttribute("aria-checked") !== "true") setShowName(b.dataset.show === "1"); }));
  $("#mine-more").addEventListener("click", () => loadMine(false));
}

async function start() {
  wire();
  const [needs, board, me] = await Promise.all([api("/v1/needs"), api("/v1/board"), api("/v1/me")]);
  if (needs.ok) {
    state.needs = needs.data;
    if (Array.isArray(needs.data.levels) && needs.data.levels.length === 3) state.levels = needs.data.levels;
    if (Array.isArray(needs.data.events)) state.events = needs.data.events;
    if (Array.isArray(needs.data.aspects)) state.aspects = needs.data.aspects;
    for (const r of needs.data.cube || []) state.cube.set(`${r.lang}|${r.aspect}|${r.event}`, (state.cube.get(`${r.lang}|${r.aspect}|${r.event}`) || 0) + r.n);
  }
  loadSetup();
  renderSetup();
  renderCampaigns();
  renderCards();
  renderShowcase();
  fillFreeForm();
  renderTotals((needs.data && needs.data.totals) || (board.data && board.data.totals));
  renderBoard(board.ok ? board.data : null);
  state.me = me.ok ? me.data : null;
  renderAccount();
  renderMeRank();
  loadMine(true);
}

start();
