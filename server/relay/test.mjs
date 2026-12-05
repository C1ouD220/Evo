// 测 client_ip.js（香港备用线路：Worker 什么时候认香港转过来的玩家 IP）。运行：node server/relay/test.mjs
import { clientIp, ipKey, rateKey, viaRelay } from "./client_ip.js";
import { readCappedText } from "./body.js";

let passed = 0;
let failed = 0;
function check(name, got, want) {
  if (got === want) { passed += 1; return; }
  failed += 1;
  console.log(`✗ ${name}：得到 ${JSON.stringify(got)}，应该是 ${JSON.stringify(want)}`);
}

const SECRET = "a".repeat(64);
const env = { RELAY_SECRET: SECRET };
const req = (headers) => new Request("https://account.evotracker.cn/v1/code", { headers });
const HK = "47.242.57.106";

// 直连：只看 CF-Connecting-IP
check("直连", clientIp(req({ "CF-Connecting-IP": "1.2.3.4" }), env), "1.2.3.4");
check("直连、自己带了玩家 IP 但没口令", clientIp(req({ "CF-Connecting-IP": "1.2.3.4", "X-Evo-Client-IP": "9.9.9.9" }), env), "1.2.3.4");
check("口令不对", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "9.9.9.9", "X-Evo-Relay": "b".repeat(64) }), env), HK);
check("口令短一截", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "9.9.9.9", "X-Evo-Relay": SECRET.slice(1) }), env), HK);
check("口令是空的", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "9.9.9.9", "X-Evo-Relay": "" }), env), HK);

// 经香港：口令对上才认
check("经香港 IPv4", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "36.112.3.4", "X-Evo-Relay": SECRET }), env), "36.112.3.4");
check("经香港 IPv6", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "240e:3a1:4c2::1", "X-Evo-Relay": SECRET }), env), "240e:3a1:4c2::1");
check("经香港、IP 前后有空格", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": " 36.112.3.4 ", "X-Evo-Relay": SECRET }), env), "36.112.3.4");
check("经香港、IP 格式不对就用香港的", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "1.2.3.4, 5.6.7.8", "X-Evo-Relay": SECRET }), env), HK);
check("经香港、没带 IP", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Relay": SECRET }), env), HK);
check("经香港、IP 是一串字母", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "unknown", "X-Evo-Relay": SECRET }), env), HK);

// 没设口令（测试、本机运行）：和以前一样
check("没设口令", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "9.9.9.9", "X-Evo-Relay": SECRET }), {}), HK);
check("口令设成空字符串", clientIp(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "9.9.9.9", "X-Evo-Relay": "" }), { RELAY_SECRET: "" }), HK);
check("env 是 undefined", clientIp(req({ "CF-Connecting-IP": "1.2.3.4" }), undefined), "1.2.3.4");

// 没有 CF-Connecting-IP 时的默认值
check("默认 unknown", clientIp(req({}), env), "unknown");
check("自己给默认值", clientIp(req({}), env, ""), "");

check("viaRelay 对", viaRelay(req({ "X-Evo-Relay": SECRET }), env), true);
check("viaRelay 不对", viaRelay(req({ "X-Evo-Relay": "x" }), env), false);
check("viaRelay 没口令", viaRelay(req({ "X-Evo-Relay": SECRET }), {}), false);

// 限速的键：IPv4 整个地址，IPv6 前 64 位（同一户人家换地址也算同一个）
check("键 IPv4", ipKey("36.112.3.4"), "36.112.3.4");
check("键 IPv6 缩写", ipKey("240e:3a1:4c2::1"), "240e:3a1:4c2:0::/64");
check("键 IPv6 同一段换地址", ipKey("240e:3a1:4c2:0:aaaa:bbbb:cccc:dddd"), "240e:3a1:4c2:0::/64");
check("键 IPv6 大写、前导零", ipKey("2408:8207:0001:0002:ABCD::1"), "2408:8207:1:2::/64");
check("键 IPv6 另一段不一样", ipKey("2408:8207:1:3::1"), "2408:8207:1:3::/64");
check("键 IPv6 网卡后缀", ipKey("fe80::1%eth0"), "fe80:0:0:0::/64");
check("键 ::1", ipKey("::1"), "0:0:0:0::/64");
check("键 ::", ipKey("::"), "0:0:0:0::/64");
check("键 IPv4 映射", ipKey("::ffff:1.2.3.4"), "1.2.3.4");
check("键 IPv4 映射（写成十六进制）", ipKey("::ffff:0102:0304"), "1.2.3.4");
check("键 结尾写成 IPv4 的 IPv6", ipKey("64:ff9b::1.2.3.4"), "64:ff9b:0:0::/64");
check("键 两个 ::", ipKey("1::2::3"), "1::2::3");
check("键 段太多", ipKey("1:2:3:4:5:6:7:8:9"), "1:2:3:4:5:6:7:8:9");
check("键 IPv4 段超过 255", ipKey("::ffff:1.2.3.400"), "::ffff:1.2.3.400");
check("键 空的", ipKey(""), "unknown");
check("键 unknown", ipKey("unknown"), "unknown");
check("键 undefined", ipKey(undefined), "unknown");
check("rateKey 直连 IPv6", rateKey(req({ "CF-Connecting-IP": "2408:8207:1:2::99" }), env), "2408:8207:1:2::/64");
check("rateKey 经香港 IPv6", rateKey(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "240e:3a1:4c2:9::1", "X-Evo-Relay": SECRET }), env), "240e:3a1:4c2:9::/64");
check("rateKey 经香港 IPv4", rateKey(req({ "CF-Connecting-IP": HK, "X-Evo-Client-IP": "36.112.3.4", "X-Evo-Relay": SECRET }), env), "36.112.3.4");
check("rateKey 没有 IP", rateKey(req({}), env), "unknown");

// ---------- 请求体：带上限地流式读（body.js，2026-12-06）----------
// 以前各 Worker 是 `await request.text()` 再比长度：100 MB 的 body 会先整个读进内存（上限 128 MB）才被拒
const post = (body) => new Request("https://account.evotracker.cn/v1/login", { method: "POST", body });
check("请求体没超上限：原样读出来", await readCappedText(post('{"a":1}'), 4096), '{"a":1}');
check("请求体超过上限：返回 null", await readCappedText(post("a".repeat(5000)), 4096), null);
check("没有请求体：空字符串", await readCappedText(new Request("https://x/", { method: "POST" }), 4096), "");
// 没有 Content-Length（chunked）时也要边读边数，不能退回"先读再说"
const chunked = (chunks) => new ReadableStream({
  start(c) { for (let i = 0; i < chunks; i += 1) c.enqueue(new Uint8Array(100)); c.close(); },
});
const overStream = new Request("https://x/", { method: "POST", body: chunked(100), duplex: "half" });
check("没有 Content-Length、超过上限：也是 null", await readCappedText(overStream, 4096), null);
const underStream = new Request("https://x/", { method: "POST", body: chunked(10), duplex: "half" });
check("没有 Content-Length、没超：读得出来", (await readCappedText(underStream, 4096)).length, 1000);

console.log(`client_ip：${passed} 项通过，${failed} 项没过`);
if (failed) process.exit(1);
