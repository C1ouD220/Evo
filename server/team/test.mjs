// 协作网页的测试：node server/team/test.mjs（只要 Node.js，不用 wrangler、不用联网）。
// 用内存里的假存储桶把 worker.js 的每条路走一遍：
//   test_members.mjs   成员、邀请链接、登录（第 1 步）
//   test_esports.mjs   选手库、赛程、从表格导入、发布、平台开关、改动记录（第 2 步）
//   test_lp.mjs        Liquipedia 定时抓取、待确认（第 3 步）
//   test_pros.mjs      资料页、选手页、战队页、手动修正（第 4 步）
//   test_logos.mjs     队徽（队标库、挑选、上传、发布时带上）
//   test_main.mjs      主舞台（赛事表单、导入第 7 列、发布时带上）
//   test_nostream.mjs  不直播的选手
//   test_lpimport.mjs  从 Liquipedia 一键加进选手库
//   test_tidy.mjs      2026-11-19 的优化：结束的赛事不挡发布、提示收起来、还没发布的提醒、改动记录写清楚、复制赛事、
//                      换队并队、批量填直播间、一键配队徽
//   test_manualpros.mjs  Liquipedia 上没有页面的选手：手动建资料
//   test_stats.mjs     「数据」页：从匿名统计的数据库增量算数（Node 自带的 SQLite 当 D1）、页面
//   test_observers.mjs 发布全部选手；主舞台 24 路、记下的直播间（观战 11-21 并进了主舞台）
//   test_teams.mjs     分赛区、战队页、整队删、批量修改（名字、战队）、勾选几位一起删、改完回到原来的地方（11-21）
//   test_feedback.mjs  「反馈」页：玩家在 Evo 反馈版发的反馈，回复、改状态、藏、删、下载日志（11-30）
//   test_presets.mjs   「方案」页：玩家在 Evo 工具页「启动项」分享的方案，审名字、藏、删、拉黑（12-02）
//   test_tips.mjs      「网友启动项」页：启动项页「非官方」栏的投稿，审核、转正、藏、删、拉黑（12-04）
//   test_pool.mjs      「素材」页：素材池的下载钥匙（只有管理员）、钥匙接口列素材和下载文件（12-04）、清空 Evo 自动传的（12-07）
//   test_notices.mjs   「公告」页：发、撤 Evo 的开发者公告（notice.json，只有管理员；12-07）
//   test_streamers.mjs 「主播名单」「主播推荐」页：加改删主播、发布时写进 streamers；审玩家推荐的直播间（12-08，反馈版 #136）
//
// 另外几个用法（tests/test_team_publish.py 用，和 tools/esports.py 对照）：
//   --build 输入.json          输入 {"players", "events", "switches", "now", "teams", "streamers"}，打印生成的 esports.json 和检查结果
//   --check-players 输入.json  一组选手过一遍保存时的检查和整张表的检查（房间号的写法、重复）
//   --check-main 输入.json     几格「主舞台」的写法 → 拆出来的主舞台或报错
//   --platforms                打印平台名单（和 config/watch.json 比）
//   --check-notices 输入.json  一组公告（notice.json 里的写法）→ 每条 Evo 读到的样子（不对是 null），tests/test_notice.py 和
//                              code/notice_check.clean 对照

import { readFileSync } from "node:fs";
import { PLATFORMS, build, checkPlayers, cleanPlayerFields, parseMainText } from "./esports.js";
import { clean as cleanNotice } from "./notices.js";
import { summary } from "./testkit.mjs";

const args = process.argv.slice(2);
if (args[0] === "--build") {
  // 选手先过一遍保存时的检查（平台写中文名也认、抖音房间号转小写），和网页上存下来的一样
  const input = JSON.parse(readFileSync(args[1], "utf-8"));
  const players = input.players.map((p, i) => ({ id: `p${i}`, ...p, ...cleanPlayerFields(p) }));
  // 赛事的 mainText 是表格第 7 列「主舞台」的写法，先拆成主舞台
  const events = input.events.map((e) => ({ ...e, ...(e.mainText !== undefined ? { main: parseMainText(e.mainText) } : {}) }));
  console.log(JSON.stringify(build(players, events, input.switches, input.now, input.teams ?? {}, input.streamers ?? [])));
} else if (args[0] === "--check-main") {
  // 几格「主舞台」的写法 → 每格 {main} 或 {error}
  console.log(JSON.stringify(JSON.parse(readFileSync(args[1], "utf-8")).map((text) => {
    try {
      return { main: parseMainText(text) };
    } catch (error) {
      return { error: error.message };
    }
  })));
} else if (args[0] === "--check-players") {
  // 一组选手：每个人保存时的检查 + 整张表的检查 → {errors: [...], rooms: [存下来的房间号]}
  const errors = [];
  const kept = [];
  for (const p of JSON.parse(readFileSync(args[1], "utf-8"))) {
    try {
      kept.push({ ...p, ...cleanPlayerFields(p) });
    } catch (error) {
      errors.push(error.message);
    }
  }
  errors.push(...checkPlayers(kept).errors.filter((e) => e.includes("房间")));
  console.log(JSON.stringify({ errors, rooms: kept.map((p) => p.room) }));
} else if (args[0] === "--check-notices") {
  console.log(JSON.stringify(JSON.parse(readFileSync(args[1], "utf-8")).map((raw) => cleanNotice(raw))));
} else if (args[0] === "--platforms") {
  console.log(JSON.stringify(Object.entries(PLATFORMS).map(([key, p]) => [key, p.name, p.room, p.pattern ?? null])));
} else {
  console.log("成员、邀请、登录");
  await import("./test_members.mjs");
  console.log("\n选手库、赛程、发布");
  await import("./test_esports.mjs");
  console.log("\nLiquipedia 定时抓取");
  await import("./test_lp.mjs");
  console.log("\n资料页、手动修正");
  await import("./test_pros.mjs");
  console.log("\n队徽");
  await import("./test_logos.mjs");
  console.log("\n主舞台");
  await import("./test_main.mjs");
  console.log("\n不直播的选手");
  await import("./test_nostream.mjs");
  console.log("\n从 Liquipedia 加进选手库");
  await import("./test_lpimport.mjs");
  console.log("\n发布这一块的优化（11-19）");
  await import("./test_tidy.mjs");
  console.log("\n手动建的选手资料");
  await import("./test_manualpros.mjs");
  console.log("\n数据页");
  await import("./test_stats.mjs");
  console.log(String.fromCharCode(10) + "发布全部选手、主舞台的直播间记忆");
  await import("./test_observers.mjs");
  console.log(String.fromCharCode(10) + "分赛区、战队页、批量修改和删除（11-21）");
  await import("./test_teams.mjs");
  console.log(String.fromCharCode(10) + "反馈（11-30）");
  await import("./test_feedback.mjs");
  console.log(String.fromCharCode(10) + "方案（12-02）");
  await import("./test_presets.mjs");
  console.log(String.fromCharCode(10) + "网友启动项（12-04）");
  await import("./test_tips.mjs");
  console.log(String.fromCharCode(10) + "素材下载钥匙（12-04）");
  await import("./test_pool.mjs");
  console.log(String.fromCharCode(10) + "公告（12-07）");
  await import("./test_notices.mjs");
  console.log(String.fromCharCode(10) + "主播名单、主播推荐（12-08）");
  await import("./test_streamers.mjs");
  console.log(String.fromCharCode(10) + "Signed Hub API");
  await import("./test_hub_api.mjs");
  process.exit(summary());
}
