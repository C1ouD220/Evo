// 后台「主播名单」「主播推荐」两页（2026-12-08，反馈版 #136）。数据见 streamers.js、recommend.js；外框、颜色在 pages.js。
// 主播名单：不是职业选手的主播，一行一位，能加、改、删（只读的人只能看）。
// 主播推荐：玩家在 Evo 里推荐的直播间，一条一行：编号、选手还是主播、审到哪了、地址、理由。
// 能改的人每条多几个按钮："通过，加进名单"（展开一张填好平台和房间号的表单，补名字，加进选手库还要填战队）、
// "已经有了，标成通过"（这个房间已经在选手库 / 主播名单里）、"不通过"。
// 玩家写的字（地址、理由）一律转义后显示；地址只在新窗口打开，不带来源（noreferrer）。

import { can } from "./auth.js";
import { PLATFORMS, platformName, roomUrl } from "./esports.js";
import { teamsOf } from "./data.js";
import { DOUYIN_MAX, STREAMERS_MAX } from "./streamers.js";
import { KIND_NAMES, VIEWS, alreadyListed } from "./recommend.js";
import { ago, escape, layout } from "./pages.js";

function notes({ error = "", ok = "" }) {
  return (error ? `<div class="note note-error" role="alert">${escape(error).replace(/\n/g, "<br>")}</div>` : "")
    + (ok ? `<p class="note note-ok" role="status">${escape(ok)}</p>` : "");
}

function platformOptions(selected) {
  return (selected ? "" : '<option value="" selected>请选平台</option>')
    + Object.entries(PLATFORMS).map(([key, p]) => `<option value="${key}"${key === selected ? " selected" : ""}>${p.name}</option>`).join("");
}

function roomFields(platform, room) {
  return `<div class="two">
      <label class="field">平台<select class="input" name="platform" required>${platformOptions(platform)}</select></label>
      <label class="field">房间号<span class="help">直播间地址最后那一段：一般是数字；抖音也可以是抖音号，Twitch 写登录名</span>
        <input class="input" name="room" value="${escape(room)}" maxlength="25" required autocomplete="off" autocapitalize="off" spellcheck="false"></label>
    </div>`;
}

function streamLink(platform, room) {
  return `<a href="${escape(roomUrl(platform, room))}" target="_blank" rel="noopener noreferrer">${escape(platformName(platform))} ${escape(room)}</a>`;
}

// ---------- 主播名单 ----------

function streamerForm(action, s, submit) {
  return `<form class="stack" method="post" action="${action}">
    ${s.rev ? `<input type="hidden" name="rev" value="${s.rev}">` : ""}
    <label class="field">主播<span class="help">直播间里的名字</span>
      <input class="input" name="name" value="${escape(s.name)}" maxlength="40" required autocomplete="off"></label>
    ${roomFields(s.platform, s.room)}
    <div><button class="btn btn-primary" type="submit">${submit}</button></div>
  </form>`;
}

export function streamersPage(me, items, { now, error = "", ok = "", draft = null, banner = "" }) {
  const editable = can(me, "edit");
  const douyin = items.filter((s) => s.platform === "douyin").length;
  const blank = { name: "", platform: "douyu", room: "" };
  const full = items.length >= STREAMERS_MAX;
  const add = editable ? `<details class="card fold"${!items.length || draft ? " open" : ""}><summary class="fold-head"><span>添加主播</span>
      <span class="muted small">${full ? `满了（最多 ${STREAMERS_MAX} 位）` : "一个一个加"}</span></summary>
    ${streamerForm("/streamers/add", draft ? { ...blank, ...draft, rev: undefined } : blank, "添加")}</details>` : "";
  const rows = items.map((s) => `<li class="row" id="s-${s.id}">
      <div class="row-main">
        <div class="row-name">${escape(s.name)}</div>
        <div class="row-meta">${streamLink(s.platform, s.room)}
          <span>${escape(s.updatedBy ?? s.createdBy ?? "")} ${escape(ago(s.updated ?? s.created, now))}改的</span></div>
      </div>
      ${editable ? `<div class="row-actions">
        <details class="act"><summary class="btn">改</summary><div class="panel">${streamerForm(`/streamers/${s.id}/save`, s, "保存")}</div></details>
        <details class="act"><summary class="btn btn-danger">删除</summary>
          <div class="panel"><p class="small">从主播名单里删掉「${escape(s.name)}」？要的话得重新添加。</p>
            <form method="post" action="/streamers/${s.id}/delete"><button class="btn btn-danger btn-wide" type="submit">确定删除</button></form></div></details>
      </div>` : ""}
    </li>`).join("");
  return layout({ title: "主播名单", me, current: "streamers", banner, body: `
<div class="stack"><h1>主播名单</h1>
  <p class="muted">不是职业选手的主播（没有战队）。Evo 电竞页「主播」一块先列选手库里开直播的选手，后面接这份名单。
    ${items.length} / ${STREAMERS_MAX} 位，其中抖音 ${douyin} / ${DOUYIN_MAX} 位。改了以后要发布，玩家才看得到。</p>
  <p class="links"><a href="/recommend">玩家推荐的主播 ›</a></p></div>
${notes({ error, ok })}
${add}
${items.length ? `<section class="card"><ul class="list">${rows}</ul></section>` : '<p class="muted">还没有主播。</p>'}` });
}

// ---------- 主播推荐 ----------

const STATUS = { pending: ["待审核", "fb-warn"], approved: ["通过了", "fb-done"], rejected: ["没通过", "fb-quiet"] };
const OK = {
  have: "标成通过了（没有再加）", rejected: "标成不通过了",
  player: "加进选手库了，这条标成通过。发布以后玩家才看得到", streamer: "加进主播名单了，这条标成通过。发布以后玩家才看得到",
};

export function recommendOk(params) {
  const text = OK[params.get("ok")] ?? "";
  const more = (Number.parseInt(params.get("n"), 10) || 0) - 1;
  return text && more > 0 ? `${text}（同一个房间还有 ${more} 条推荐，一起标了）` : text;
}

function badge(text, cls = "") {
  return `<span class="badge${cls ? ` ${cls}` : ""}">${escape(text)}</span>`;
}

function button(action, text, back, cls = "btn-quiet") {
  return `<form method="post" action="${action}">${back}<button class="btn ${cls}" type="submit">${escape(text)}</button></form>`;
}

// 通过的表单：平台、房间号照玩家贴的地址填好；加进哪里默认照玩家选的（选手 → 选手库，主播 → 主播名单）
function approveForm(row, back, draft) {
  const v = draft ?? {};
  const target = v.target ?? (row.kind === "player" ? "player" : "streamer");
  const option = (value, title, text) => `<label class="option option-inline"><input type="radio" name="target" value="${value}"${target === value ? " checked" : ""} required>
      <div><b>${title}</b><span>${text}</span></div></label>`;
  return `<form class="stack" method="post" action="/recommend/${row.id}/approve">${back}
    ${v.error ? `<div class="note note-error" role="alert">${escape(v.error)}</div>` : ""}
    <fieldset><legend>加进哪里</legend>
      ${option("streamer", "主播名单", "没有战队的主播")}
      ${option("player", "选手库", "职业选手，要填战队")}
    </fieldset>
    <label class="field">名字<span class="help">直播间里的名字</span>
      <input class="input" name="name" value="${escape(v.name ?? "")}" maxlength="40" required autocomplete="off"></label>
    <label class="field">战队<span class="help">加进选手库才填：从下拉里选已有的队，或者写新队名</span>
      <input class="input" name="team" value="${escape(v.team ?? "")}" maxlength="40" list="team-names" autocomplete="off"></label>
    ${roomFields(v.platform ?? row.platform, v.room ?? row.room ?? "")}
    ${row.room ? "" : '<p class="small muted">这个地址认不出房间号（短链接或者字母房间）：先点上面的地址打开直播间，把房间号填上。</p>'}
    <div><button class="btn btn-primary" type="submit">通过，加进去</button></div>
  </form>`;
}

function item(row, me, now, view, listed, draft) {
  const editor = can(me, "edit");
  const back = `<input type="hidden" name="back" value="${escape(view)}">`;
  const flags = [
    badge(KIND_NAMES[row.kind] ?? row.kind),
    STATUS[row.status] ? badge(...STATUS[row.status]) : "",
    row.same > 1 ? badge(`${row.same} 人推荐了这个房间`) : "",
    listed ? badge(listed.kind === "player" ? `选手库里有：${listed.name}（${listed.team}）` : `主播名单里有：${listed.name}`, "fb-done") : "",
  ].join("");
  const where = row.room ? `${streamLink(row.platform, row.room)}` : `${escape(platformName(row.platform))} · 房间号没认出来`;
  const reviewed = row.reviewed_at ? ` · ${escape(row.reviewed_by ?? "")} ${escape(ago(Date.parse(row.reviewed_at), now))}审的` : "";
  const r = `/recommend/${row.id}`;
  const open = draft !== null;
  const actions = editor && row.status !== "approved" ? `<div class="fb-actions">
      ${listed ? button(`${r}/have`, "已经有了，标成通过", back, "btn-primary")
        : `<details class="act"${open ? " open" : ""}><summary class="btn btn-primary">通过，加进名单</summary>
          <div class="panel panel-wide">${approveForm(row, back, draft)}</div></details>`}
      ${row.status === "pending" ? button(`${r}/reject`, "不通过", back) : ""}
    </div>` : "";
  return `<li class="row fb-item" id="r${row.id}"><div class="row-main">
      <div class="row-name"><span class="mono muted">#${row.id}</span>${flags}</div>
      <p class="fb-title">${where}</p>
      <p class="small"><a class="mono" href="${escape(row.url)}" target="_blank" rel="noopener noreferrer nofollow">${escape(row.url)}</a></p>
      <p class="fb-text">${escape(row.reason)}</p>
      <p class="small muted">${escape(row.version ? `Evo ${row.version} · ` : "")}${escape(ago(Date.parse(row.created_at), now))}${reviewed}</p>
      ${actions}
    </div></li>`;
}

// rows：recommendList 的结果；roster：选手库；extra：主播名单；draft：通过时出错，{n, ...表单}，照它把那一条的表单填回去、展开
export function recommendPage(me, { rows, counts, view, now, roster = [], extra = [], ok = "", error = "", draft = null, banner = "" }) {
  const tab = (key) => `<a href="/recommend?view=${key}"${key === view ? ' aria-current="page"' : ""}>${VIEWS[key]} ${counts[key] ?? ""}</a>`;
  const empty = { pending: "没有等审核的推荐。", approved: "还没有通过的。", rejected: "没有没通过的。", all: "还没有人推荐。" }[view];
  const datalist = `<datalist id="team-names">${[...teamsOf(roster).keys()].map((t) => `<option value="${escape(t)}">`).join("")}</datalist>`;
  const formOf = (row, listed) => (draft && Number(draft.n) === row.id && can(me, "edit") && row.status !== "approved" && !listed ? draft : null);
  const list = rows.map((row) => {
    const listed = alreadyListed(row, roster, extra);
    return item(row, me, now, view, listed, formOf(row, listed));
  }).join("");
  const inForm = rows.some((row) => formOf(row, alreadyListed(row, roster, extra)));  // 出错的话写在那一条的表单里，不在最上面再写一遍
  return layout({ title: "主播推荐", me, current: "recommend", banner, body: `
<section class="card stack">
  <div class="title-row"><h1>主播推荐</h1></div>
  <p class="muted small">玩家在 Evo 电竞页推荐的直播间（不用登录，同一台电脑一天最多 5 条）。先点地址看一眼，再决定：
    "通过"会把他加进选手库或主播名单，同一个房间别人的推荐一起标成通过；加进去以后要发布，玩家才看得到。
    玩家那边看不到审核结果。${can(me, "edit") ? "" : "只读的身份只能看。"}</p>
  <p class="links"><a href="/streamers">主播名单 ›</a><a href="/players">选手库 ›</a></p>
  ${notes({ error: inForm ? "" : error, ok })}
  <nav class="tabs" aria-label="分页">${Object.keys(VIEWS).map(tab).join("")}</nav>
  ${rows.length ? `${datalist}<ul class="list">${list}</ul>` : `<p class="muted">${escape(empty)}</p>`}
</section>` });
}
