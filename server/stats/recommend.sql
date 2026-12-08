-- 推荐主播（2026-12-08，反馈版 #136）的表：在匿名统计的同一个数据库 evo-stats 里，和匿名统计的表无关（recommend.js 写，
-- Evo 后台 team.evotracker.cn 的「主播推荐」页审核，server/team/recommend.js）。
-- 不存 IP；author 是 Evo 里随机生成的"反馈编号"的 SHA-256（和反馈版同一种算法），对不上是谁。不公开，只有后台看得到。
-- 建表：wrangler d1 execute evo-stats --remote --file recommend.sql（已经有的表不动）

-- 每条推荐一行
CREATE TABLE IF NOT EXISTS streamer_recommend (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL,  -- 玩家贴的直播间地址（整理过的网址，最多 300 个字；只收斗鱼、虎牙、B站、抖音、Twitch 的网站）
  platform TEXT NOT NULL,  -- douyu / huya / bilibili / douyin / twitch（和地址对得上）
  room TEXT,  -- 从地址里认出来的房间号；短链、字母房间认不出是 NULL（赛管点开地址自己看）
  kind TEXT NOT NULL,  -- player（职业选手）/ streamer（主播）
  reason TEXT NOT NULL,  -- 推荐理由，1–100 个字
  version TEXT,  -- 推荐时的 Evo 版本号
  author TEXT NOT NULL,  -- 推荐人的反馈编号的 SHA-256（一台电脑一天最多推荐几条）
  created_at TEXT NOT NULL,  -- UTC
  status TEXT NOT NULL DEFAULT 'pending',  -- pending 待审核 / approved 通过 / rejected 不通过
  reviewed_by TEXT,  -- 审核的人在后台里的名字
  reviewed_at TEXT  -- UTC
);

CREATE INDEX IF NOT EXISTS streamer_recommend_list ON streamer_recommend (status, id);  -- 后台：待审核的、审过的
CREATE INDEX IF NOT EXISTS streamer_recommend_author ON streamer_recommend (author, created_at);  -- 一台电脑一天最多推荐几条
CREATE INDEX IF NOT EXISTS streamer_recommend_created ON streamer_recommend (created_at);  -- 一天总共最多收几条
CREATE INDEX IF NOT EXISTS streamer_recommend_room ON streamer_recommend (platform, room);  -- 后台：同一个房间几个人推荐过
