-- Evo 账户服务器的表（D1 数据库 evo-account，说明见 worker.js）。时间都是毫秒（Date.now()）。
-- 第一次：wrangler d1 execute evo-account --remote --file schema.sql

-- 账户：一个邮箱一个账户。昵称现在只有自己看得到
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY,               -- 32 位十六进制，随机
  email TEXT NOT NULL UNIQUE,        -- 小写
  nickname TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  seen_at INTEGER NOT NULL           -- 最后一次用登录钥匙的时间（最多 12 小时记一次）
);

-- 登录钥匙：每台电脑登录一次一把。只存钥匙的 SHA-256（h），钥匙原文只在 Evo 那边（用 Windows 加密存着）
CREATE TABLE IF NOT EXISTS sessions (
  h TEXT PRIMARY KEY,
  account_id TEXT NOT NULL,
  device TEXT NOT NULL,              -- Evo 的设备编号（32 位十六进制，Evo 第一次登录时随机生成）
  label TEXT NOT NULL,               -- 电脑的名字（Windows 里的计算机名），恢复备份时分清是哪台电脑
  scope TEXT NOT NULL DEFAULT 'desktop',
  created_at INTEGER NOT NULL,
  seen_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_account ON sessions (account_id);

-- 验证码：同一个邮箱、同一种用途只留最新的一个。只存 SHA-256（邮箱|用途|验证码）
-- purpose：login 登录；change 换邮箱（account_id 是要换邮箱的账户）
CREATE TABLE IF NOT EXISTS codes (
  email TEXT NOT NULL,
  purpose TEXT NOT NULL,
  h TEXT NOT NULL,
  account_id TEXT,
  expires_at INTEGER NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0,  -- 输错几次了，到 MAX_TRIES 作废
  sent_at INTEGER NOT NULL,
  PRIMARY KEY (email, purpose)
);

-- 发过验证码的记录：一个邮箱 1 小时最多几次（发信失败的也算，免得被拿来一直试）。一天以前的定时删掉
CREATE TABLE IF NOT EXISTS code_sends (
  email TEXT NOT NULL,
  at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS code_sends_email ON code_sends (email, at);
CREATE INDEX IF NOT EXISTS code_sends_at ON code_sends (at);  -- 所有邮箱加起来 1 小时、一天发了几封（2026-12-04，migrations/001）

-- 输错验证码的记录：一个邮箱 24 小时里一共输错 FAILS_PER_DAY 次就先锁着（重发新验证码不清零）。一天以前的定时删掉
-- （2026-12-04 加的，见 migrations/001_security.sql）
CREATE TABLE IF NOT EXISTS code_fails (
  email TEXT NOT NULL,
  at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS code_fails_email ON code_fails (email, at);

-- 上次改昵称的时刻：昵称 30 天只能改一次（2026-12-05 用户定的，组队大厅会公开昵称；见 migrations/002_nickname.sql）
CREATE TABLE IF NOT EXISTS nick_changes (
  account_id TEXT PRIMARY KEY,
  at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS match_sync (
  revision INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  device TEXT NOT NULL,
  match_id INTEGER NOT NULL,
  generation INTEGER NOT NULL,
  record TEXT,
  UNIQUE (account_id, device, match_id)
);
CREATE INDEX IF NOT EXISTS match_sync_read ON match_sync (account_id, revision);
