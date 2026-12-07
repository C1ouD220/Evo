// 后台「素材」页（2026-12-04，只有管理员能打开）：素材池现在有多少、征集（网站征集清单最上面那几条）和清空 Evo 自动传的（2026-12-07）、
// 给协作者批量下载素材去训练用的下载钥匙（生成、撤销）、对方怎么用同步脚本。钥匙和下载接口见 poolkeys.js，外框、颜色在 pages.js（只用现有的样式）。

import { ago, escape, layout } from "./pages.js";

const OK = {
  revoked: "撤销了：这把钥匙马上就用不了了",
  campaign_added: "加上了：素材池网站征集清单的最上面会显示这一条（网站最多晚 2 分钟）",
  campaign_on: "开了：网站上又会显示这一条",
  campaign_off: "停了：网站上不再显示这一条",
  campaign_deleted: "删掉了这一条征集",
};
// 征集能选的比例、语言、事件（和 server/pool/pool.js 的 ASPECTS、EVENTS，网站 app.js 的名字一致）
const CAMPAIGN_ASPECTS = [["16:9", "16:9"], ["16:10", "16:10"], ["16:11", "16:11"], ["4:3-stretch", "4:3 拉伸"], ["4:3-bars", "4:3 带黑边"]];
const CAMPAIGN_LANGS = [["zh-CN", "简体中文"], ["zh-TW", "繁體中文"], ["en", "English"]];
const CAMPAIGN_EVENTS = [["summary", "总结页"], ["xp", "经验值页"], ["lobby", "大厅"], ["match_start", "开局画面"], ["hud_top", "右上角数字"],
  ["knock", "击倒提示"], ["assist_knock", "助攻击倒提示"], ["kill", "击杀提示"], ["eliminated", "淘汰画面"], ["champion", "捍卫者横幅"],
  ["spectate", "观战"], ["pack_open", "开箱界面"], ["pack_multi", "开箱结束（开多个）"], ["in_match", "对局中任意画面"]];
const labelOf = (list, value) => list.find(([v]) => v === value)?.[1] ?? value;

function number(n) {
  return Number.isFinite(n) ? n.toLocaleString("zh-CN") : "—";
}

function createdCard(created) {
  if (!created) return "";
  return `<section class="card stack note-info" aria-live="polite">
  <h2>把这把钥匙发给「${escape(created.key.name)}」</h2>
  <div class="copy-row"><input class="input mono" id="pool-key" value="${escape(created.token)}" readonly aria-label="下载钥匙">
    <button class="btn btn-primary" type="button" data-copy="pool-key">复制</button></div>
  <ul class="hints">
    <li>钥匙只显示这一次。没发出去就关掉了的话，在下面撤销它，再生成一把。</li>
    <li>拿着钥匙就能下载素材池里全部的素材（玩家的截图里有别的玩家的游戏名，不打码），只发给要训练识别的人本人。</li>
    <li>对方怎么用见页面最下面"对方怎么下载"。</li>
  </ul>
</section>`;
}

// 清空 Evo 自动传的（2026-12-07 用户定的）：删了几份、还剩几份
function purgedText({ deleted, left } = {}) {
  if (!Number.isFinite(deleted) || !Number.isFinite(left)) return "";
  return left > 0 ? `删掉了 ${number(deleted)} 份，Evo 自动传的还剩 ${number(left)} 份：再点一次「删掉」接着删。`
    : `删完了：这次删掉 ${number(deleted)} 份，Evo 自动传的一份不剩。`;
}

// 征集（2026-12-07，第一条是 16:11）：素材池网站征集清单最上面显示开着的。加一条、停用 / 开启、删掉
function campaignCard(overview) {
  if (!overview) return "";
  const campaigns = overview.campaigns ?? [];
  const options = (list, empty) => `<option value="">${empty}</option>${list.map(([v, label]) => `<option value="${escape(v)}">${escape(label)}</option>`).join("")}`;
  const rows = campaigns.map((c) => {
    const tags = [c.aspect && labelOf(CAMPAIGN_ASPECTS, c.aspect), c.lang && labelOf(CAMPAIGN_LANGS, c.lang), c.event && labelOf(CAMPAIGN_EVENTS, c.event)]
      .filter(Boolean).map((t) => `<span>${escape(t)}</span>`).join("");
    return `<li class="row">
    <div class="row-main">
      <div class="row-name">${escape(c.title)}${c.active ? "" : ' <span class="badge">停了</span>'}</div>
      <div class="row-meta">${tags || "<span>不限比例、语言、事件</span>"}</div>
      ${c.note ? `<p class="small muted">${escape(c.note)}</p>` : ""}
    </div>
    <div class="row-actions">
      <form method="post" action="/pool/campaigns/${c.id}/${c.active ? "off" : "on"}"><button class="btn" type="submit">${c.active ? "停用" : "开启"}</button></form>
      <details class="act"><summary class="btn btn-danger">删掉</summary>
        <div class="panel"><p class="small">删掉以后网站上不再显示，也不能再开。只是暂时不要的话点「停用」。</p>
          <form method="post" action="/pool/campaigns/${c.id}/delete"><button class="btn btn-danger btn-wide" type="submit">确定删掉「${escape(c.title)}」</button></form></div></details>
    </div>
  </li>`;
  }).join("");
  return `<section class="card stack" id="campaigns">
  <h2>征集（${campaigns.length}）</h2>
  ${campaigns.length ? `<ul class="list">${rows}</ul>` : '<p class="muted">还没有。</p>'}
  <form class="stack" method="post" action="/pool/campaigns">
    <h3>加一条</h3>
    <label class="field">标题<span class="help">网站上显示的大字，最多 60 个字，比如"征集 16:11 的截图"</span>
      <input class="input" name="title" maxlength="60" required autocomplete="off"></label>
    <label class="field">说明<span class="help">要什么画面、怎么截，最多 300 个字。可以不写</span>
      <textarea class="input" name="note" rows="3" maxlength="300"></textarea></label>
    <label class="field">画面比例<select class="input" name="aspect">${options(CAMPAIGN_ASPECTS, "不限")}</select></label>
    <label class="field">游戏语言<select class="input" name="lang">${options(CAMPAIGN_LANGS, "不限")}</select></label>
    <label class="field">事件<span class="help">选了事件，玩家点了直接上传这一类；不选，网站换成上面的比例和语言，列出这种配置缺的画面</span>
      <select class="input" name="event">${options(CAMPAIGN_EVENTS, "不限")}</select></label>
    <div><button class="btn btn-primary" type="submit">加上</button></div>
  </form>
</section>`;
}

// Evo 自动传的还有的时候才显示（藏起来的也算）；一次删一部分，没删完再点
function purgeCard(overview) {
  if (!(overview?.evo > 0)) return "";
  return `<section class="card">
  <h2>清空 Evo 自动传的</h2>
  <ul class="list"><li class="row">
    <div class="row-main">
      <div class="row-name">还有 ${number(overview.evo)} 份</div>
      <div class="row-meta"><span>Evo「帮 Evo 变得更准」自动传的，藏起来的也算</span><span>网站上手动传的不动</span></div>
    </div>
    <div class="row-actions">
      <details class="act"><summary class="btn btn-danger">删掉</summary>
        <div class="panel"><p class="small">文件和记录一起删，找不回来。一次删一部分，删完回到这一页说还剩几份，没删完再点。
          自动上传要一直停着（素材池 wrangler.toml 的 EVO_UPLOAD_PAUSED 是 "1"），不然删了又会传上来。</p>
          <form method="post" action="/pool/purge-evo"><button class="btn btn-danger btn-wide" type="submit">确定删掉 Evo 自动传的素材</button></form></div></details>
    </div>
  </li></ul>
</section>`;
}

// overview：素材池的 overview()（没接上素材池时是 null）；keys：pool_keys.json 里的钥匙；purged：刚删完的 {deleted, left}
export function poolPage(me, { overview, keys, now, created = null, error = "", ok = "", purged = null }) {
  const okText = ok === "purged" ? purgedText(purged) : OK[ok];
  const notes = (error ? `<p class="note note-error" role="alert">${escape(error)}</p>` : "")
    + (okText ? `<p class="note note-ok" role="status">${escape(okText)}</p>` : "");
  const totals = overview?.totals;
  const summary = totals
    ? `<p>算数的素材 <b>${number(totals.items)}</b> 份（截图 ${number(totals.images)}、录像片段 ${number(totals.clips)}），
        在网站上传过的玩家 ${number(totals.contributors)} 位。藏起来的、拉黑的人传的不算，也下载不到。</p>`
    : `<p class="note note-error" role="status">现在问不到素材池（本机试的时候没接上素材池，或者素材池出错了）。</p>`;
  const rows = keys.map((k) => `<li class="row">
    <div class="row-main">
      <div class="row-name">${escape(k.name)}</div>
      <div class="row-meta"><span>${escape(k.createdBy)} ${escape(ago(k.created, now))}生成的</span>
        <span>${k.used ? `上次用：${escape(ago(k.used, now))}` : "还没用过"}</span></div>
    </div>
    <div class="row-actions">
      <details class="act"><summary class="btn btn-danger">撤销</summary>
        <div class="panel"><p class="small">撤销以后「${escape(k.name)}」马上就下载不了了，他电脑上已经下载的不会自动删（请他自己删）。</p>
          <form method="post" action="/pool/keys/${escape(k.id)}/revoke"><button class="btn btn-danger btn-wide" type="submit">确定撤销「${escape(k.name)}」的钥匙</button></form></div></details>
    </div>
  </li>`).join("");
  return layout({ title: "素材", me, current: "pool", body: `
<h1>素材</h1>
${notes}
${createdCard(created)}
<section class="card stack">
  <h2>素材池</h2>
  ${summary}
  <p class="small">玩家在 Evo「帮 Evo 变得更准」和网站 pool.evotracker.cn 贡献的截图、录像片段。这里只发下载钥匙，给训练识别的人批量下载用。</p>
</section>
${campaignCard(overview)}
${purgeCard(overview)}
<section class="card">
  <h2>生成下载钥匙</h2>
  <form class="stack" method="post" action="/pool/keys">
    <label class="field">给谁用<span class="help">页面上显示的名字，最多 20 个字。一个人一把，不用了就撤销</span>
      <input class="input" name="name" maxlength="20" required autocomplete="off"></label>
    <div><button class="btn btn-primary" type="submit">生成钥匙</button></div>
  </form>
</section>
<section class="card">
  <h2>下载钥匙（${keys.length}）</h2>
  ${keys.length ? `<ul class="list">${rows}</ul>` : '<p class="muted">还没有。</p>'}
</section>
<section class="card stack">
  <h2>对方怎么下载</h2>
  <ul class="hints">
    <li>把钥匙存成一个文件：Windows 上是 <span class="mono">%USERPROFILE%\\.evo_pool_key</span>（只放钥匙这一行）。也可以设环境变量 <span class="mono">EVO_POOL_KEY</span>。</li>
    <li>在 Evo 的源码文件夹里运行 <span class="mono">python tools/pool_sync.py --dest D:\\evo-pool</span>（只要 Python 3，不用装别的包）。第一次全部下载，以后只下新的。</li>
    <li>默认只下截图；要录像片段加 <span class="mono">--kind all</span>。答案在 <span class="mono">labels.jsonl</span>，每行一份。</li>
    <li>服务器上没有了的（玩家注销、删了、藏了），下一次同步时他电脑上也删掉：每次训练前先同步一次。</li>
    <li>说好的规矩：只用来训练 Evo 的识别；不外传，不传到网盘或公开数据集；不合作了就全部删掉。</li>
  </ul>
</section>` });
}
