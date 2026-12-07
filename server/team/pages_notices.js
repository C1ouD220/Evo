// 后台「公告」页（2026-12-07 用户定的，只有管理员能打开）：线上现在挂着的公告（撤下）、发一条新的（先预览、再确认发布）。
// 读写 notice.json 见 notices.js；外框、颜色在 pages.js（只用现有的样式，加了几条 nt-）。
// 预览照 Evo 公告卡片里一条公告的样子画（code 那边是 panel/templates/_notice_center.html 的 nc-notice）。

import { escape, layout } from "./pages.js";
import { LEVELS, MAX_NOTICES, TEXT_MAX, TRUSTED_HOSTS, beijingDay, expired, whenText } from "./notices.js";

const OK = {
  published: "发出去了：开着\"自动检查新版本\"的 Evo 最慢约半小时内看到",
  withdrawn: "撤下了：Evo 下次读公告时（最慢约半小时）就不显示了",
};
const FIELDS = { text: "正文", link: "链接", until: "显示到哪天", versions: "只给哪些版本" };

const chars = (text) => Array.from(text).length;

// 一条公告像 Evo 卡片里那样：标签（公告 / 重要公告）、"新"、日期、正文、详情链接
function evoItem(notice, when) {
  const important = notice.level === "important";
  return `<div class="nt-item${important ? " is-important" : ""}">
    <div class="nt-top"><span class="nt-tag">${important ? "重要公告" : "公告"}</span><span class="nt-new">新</span>
      <span class="nt-date">${escape(when)}</span></div>
    <p class="nt-text">${escape(notice.text)}</p>
    ${notice.link ? '<span class="nt-link">详情 ↗</span>' : ""}
  </div>`;
}

// 链接、显示到哪天、只给哪些版本：写成几行字
function details(notice) {
  return [
    notice.link ? `链接 <a href="${escape(notice.link)}" target="_blank" rel="noopener noreferrer">${escape(notice.link)}</a>` : "",
    notice.until ? `显示到 ${escape(notice.until)}` : "一直显示到撤下",
    notice.versions ? `只给 <span class="mono">${escape(notice.versions)}</span> 的 Evo` : "所有版本",
  ].filter(Boolean);
}

function liveCard(current, now) {
  if (current.broken) {
    return `<section class="card stack"><h2>线上的公告</h2>
  <p class="note note-error" role="status">线上的 notice.json 读不懂（不是正常的格式），这里先不能发、不能撤：用 python tools/notice.py --show 看看。</p></section>`;
  }
  const rows = current.notices.map((n, i) => {
    const important = n.level === "important";
    const old = expired(n, now);
    return `<li class="row" id="n-${escape(n.id)}">
    <div class="row-main">
      <div class="row-name"><span class="badge${important ? " badge-warn" : ""}">${important ? "重要公告" : "公告"}</span>
        ${whenText(n.id) ? `<span class="row-meta">${escape(whenText(n.id))} 发的</span>` : ""}
        ${old ? '<span class="badge">过期了，Evo 不再显示</span>' : ""}
        ${i >= MAX_NOTICES ? '<span class="badge">超过 5 条，Evo 不显示</span>' : ""}</div>
      <p class="nt-text">${escape(n.text)}</p>
      <div class="row-meta">${details(n).map((x) => `<span>${x}</span>`).join("")}</div>
    </div>
    <div class="row-actions">
      <details class="act"><summary class="btn btn-danger">撤下</summary>
        <div class="panel"><p class="small">撤下以后，玩家的 Evo 下次读公告时（最慢约半小时）就不显示这一条了。撤下了不能恢复，要的话重发一条。</p>
          <form method="post" action="/notices/${escape(n.id)}/withdraw"><button class="btn btn-danger btn-wide" type="submit">确定撤下这条公告</button></form></div></details>
    </div>
  </li>`;
  }).join("");
  const hk = current.raw?.hk_first === true;
  return `<section class="card">
  <h2>线上的公告（${current.notices.length} / ${MAX_NOTICES}）</h2>
  ${rows ? `<ol class="list">${rows}</ol>` : '<p class="muted">现在没有公告。</p>'}
  <p class="small muted nt-foot">香港备用线路的远程开关：${hk ? "开" : "关"}。发公告、撤公告时照原样留着；要拨它用 <span class="mono">python tools/notice.py --hk-first on</span>（off 关）。</p>
</section>`;
}

function previewCard(notice) {
  const hidden = Object.entries(notice).map(([k, v]) => `<input type="hidden" name="${escape(k)}" value="${escape(v)}">`).join("");
  const important = notice.level === "important";
  return `<section class="card stack" id="result" aria-labelledby="preview-title">
  <h2 id="preview-title">预览：玩家在 Evo 里看到的样子</h2>
  ${evoItem(notice, "今天")}
  <ul class="hints">
    <li>${important ? "重要公告：玩家打开 Evo 窗口时弹出公告卡片（点过\"保持关闭\"也弹），关了游戏时用 Windows 通知提醒一次" : "普通公告：在公告卡片里显示，不弹 Windows 通知"}</li>
    ${details(notice).map((x) => `<li>${x}</li>`).join("")}
  </ul>
  <form class="title-row" method="post" action="/notices/publish">${hidden}
    <button class="btn btn-primary" type="submit">确认发布</button>
    <a class="btn" href="#n-text">回去改</a>
  </form>
</section>`;
}

function errorSummary(errors) {
  const items = Object.entries(errors);
  if (!items.length) return "";
  return `<div class="note note-error stack" id="result" role="alert" tabindex="-1">
  <b>还有 ${items.length} 处要改，改好再预览：</b>
  <ul class="nt-errors">${items.map(([k, text]) => `<li><a href="#n-${k}">${escape(FIELDS[k] ?? k)}</a>：${escape(text)}</li>`).join("")}</ul>
</div>`;
}

// 一格：标题、说明、输入框、这一格的错（同别的页面，标题和说明写在 label 里；错写在输入框下面，用 aria-describedby 连上）。
// control 里的 @ATTRS@ 换成 id、name 这些
function field(key, label, help, control, errors) {
  const error = errors[key];
  const attrs = `id="n-${key}" name="${key}"${error ? ` aria-invalid="true" aria-describedby="n-${key}-error"` : ""}`;
  return `<label class="field">${label}<span class="help">${help}</span>
    ${control.replace("@ATTRS@", attrs)}
    ${error ? `<span class="field-error" id="n-${key}-error">${escape(error)}</span>` : ""}</label>`;
}

function formCard(form, errors, full, now) {
  const level = Object.hasOwn(LEVELS, form.level) ? form.level : "info";
  const text = form.text ?? "";
  const option = (value, title, help) => `<label class="option"><input type="radio" name="level" value="${value}"${level === value ? " checked" : ""}>
      <div><b>${title}</b><span>${help}</span></div></label>`;
  return `<section class="card">
  <h2>发一条新公告</h2>
  ${full ? `<p class="note note-error" role="status">已经挂了 ${MAX_NOTICES} 条：先撤下一条再发。</p>` : ""}
  <form class="stack" method="post" action="/notices/preview#result" novalidate>
    <fieldset><legend>哪种公告</legend>
      ${option("info", "普通", "在 Evo 的公告卡片里显示")}
      ${option("important", "重要", "卡片里标黄、打开窗口时一定弹出来；关了游戏时再用 Windows 通知提醒一次")}
    </fieldset>
    ${field("text", "正文", `一行字，最多 ${TEXT_MAX} 个（换行、连着的空格会变成一个空格）。<span id="n-text-count">${chars(text.trim().split(/\s+/).join(" "))} / ${TEXT_MAX}</span>`,
      `<textarea class="input nt-textarea" rows="3" maxlength="${TEXT_MAX * 2}" data-count="n-text-count" data-max="${TEXT_MAX}" required @ATTRS@>${escape(text)}</textarea>`, errors)}
    ${field("link", "链接（可以不填）", `只能是 ${TRUSTED_HOSTS.join("、")} 上的 https 地址，Evo 里显示成"详情 ↗"`,
      `<input class="input" type="url" inputmode="url" autocomplete="off" value="${escape(form.link ?? "")}" @ATTRS@>`, errors)}
    ${field("until", "显示到哪天（可以不填）", "过了这天就不显示（当天还显示）；不填一直显示到撤下",
      `<input class="input" type="date" min="${beijingDay(now)}" value="${escape(form.until ?? "")}" @ATTRS@>`, errors)}
    ${field("versions", "只给哪些版本（可以不填）", '比如 <span class="mono">&lt;=0.8.3</span>（0.8.3 和更早的），几个条件用英文逗号隔开：<span class="mono">&gt;=0.8.0,&lt;0.9.0</span>；不填所有版本都显示',
      `<input class="input mono" autocomplete="off" spellcheck="false" value="${escape(form.versions ?? "")}" @ATTRS@>`, errors)}
    <div><button class="btn btn-primary" type="submit"${full ? " disabled" : ""}>预览</button></div>
  </form>
</section>`;
}

// current：notices.live() 读到的线上文件；form：上次填的（预览、出错时带回来）；preview：检查过、要发的那一条
export function noticesPage(me, { current, now, form = {}, preview = null, errors = {}, error = "", ok = "" }) {
  const full = !current.broken && current.notices.length >= MAX_NOTICES;
  const notes = (error ? `<p class="note note-error" role="alert">${escape(error)}</p>` : "")
    + (OK[ok] ? `<p class="note note-ok" role="status">${escape(OK[ok])}</p>` : "");
  return layout({ title: "公告", me, current: "notices", body: `
<h1>公告</h1>
${notes}
${preview && !full && !current.broken ? previewCard(preview) : errorSummary(errors)}
${liveCard(current, now)}
${current.broken ? "" : formCard(form, errors, full, now)}
<section class="card stack">
  <h2>怎么生效</h2>
  <ul class="hints">
    <li>开着"自动检查新版本"的 Evo 每 30 分钟读一次，打开窗口时也读：发出去、撤下以后，最慢约半小时大家都看到。</li>
    <li>0.8.4 起显示在打开窗口时弹出的公告卡片里，以前的版本显示在窗口顶部；0.5.0 及以前看不到公告。</li>
    <li>同时最多挂 ${MAX_NOTICES} 条，新的在最前面。发了不能改：要改就撤下、重发（玩家那边算新的一条，会再标"新"）。</li>
  </ul>
</section>` });
}
