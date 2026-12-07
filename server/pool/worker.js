// 素材池 evo-pool 的外壳：网址请求交给 pool.js 的 handle；另外开两个只能经 service binding 调的入口（不开公开的网址）：
// - AccountHooks：Evo 账户服务器注销账户时调 deleteAccount(账户编号)，这个账户贡献的全删掉（能重复调，一份都没有也算成功）。
//   账户服务器 wrangler.toml 里这样绑：[[services]] binding = "POOL", service = "evo-pool", entrypoint = "AccountHooks"，
//   调用：await env.POOL.deleteAccount(accountId)（失败会抛异常，账户服务器那边就整个注销回错，玩家可以重试）
// - Admin：给后台（server/team）用的：看覆盖表、列素材、下载、藏、删、清空 Evo 自动传的、拉黑、藏昵称、改征集清单；
//   导出（2026-12-04）：后台的下载钥匙接口调，给同步脚本 tools/pool_sync.py 批量下载去训练。
//   后台 wrangler.toml 里这样绑：[[services]] binding = "POOL", service = "evo-pool", entrypoint = "Admin"
// 逻辑和接口说明都在 pool.js；测试 node server/pool/test.mjs 直接测 pool.js（这个文件 import 了 Cloudflare 才有的模块，Node 里跑不了）。

import { WorkerEntrypoint } from "cloudflare:workers";
import * as pool from "./pool.js";

export default {
  fetch: (request, env) => pool.handle(request, env),
};

export class AccountHooks extends WorkerEntrypoint {
  async deleteAccount(accountId) {
    return pool.deleteAccount(this.env, accountId);
  }
}

export class Admin extends WorkerEntrypoint {
  overview() { return pool.overview(this.env); }
  listItems(filter) { return pool.listItems(this.env, filter); }
  itemFile(id) { return pool.itemFile(this.env, id); }
  setItemHidden(id, hidden) { return pool.setItemHidden(this.env, id, hidden); }
  deleteItem(id) { return pool.deleteItem(this.env, id); }
  purgeEvo() { return pool.purgeEvo(this.env); }  // 清空 Evo 自动传的（2026-12-07），一次删一部分，见 pool.js
  setBanned(accountId, banned) { return pool.setBanned(this.env, accountId, banned); }
  setNameHidden(accountId, hidden) { return pool.setNameHidden(this.env, accountId, hidden); }
  saveCampaign(campaign) { return pool.saveCampaign(this.env, campaign); }
  deleteCampaign(id) { return pool.deleteCampaign(this.env, id); }
  // 导出（批量下载去训练，2026-12-04）：后台的下载接口调，见 pool.js「导出」
  exportIds(options) { return pool.exportIds(this.env, options); }
  exportRows(ids) { return pool.exportRows(this.env, ids); }
  exportFile(id) { return pool.exportFile(this.env, id); }
}
