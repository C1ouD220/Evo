#!/bin/bash
# 在杭州那台上只对本机试 server/relay-cn/Caddyfile（备案号下来以前不能对外开，阿里云会拦）。
# 另起一个只听 127.0.0.1:8443 的 Caddy（自己签的证书、文件都在 /tmp/evo-cn-test），用 curl --resolve 发几个请求，
# 看转得对不对、多快，试完关掉、删掉。不动正式的 Caddy（/etc/caddy、systemd 那个）。
#
# 用法（在服务器上，root；文件先传到 /tmp/evo-cn-test，见 README.md「上线前在服务器本机试」）：
#   bash /tmp/evo-cn-test/try_local.sh                  先转 Cloudflare（平时）；最后验 Worker 认的是玩家的 IP
#   bash /tmp/evo-cn-test/try_local.sh --no-cloudflare  把 Cloudflare 的地址换成连不上的，看是不是改转香港
# 只读：发的都是查询，和空的登录（不会发信、不会存东西）。
set -u
DIR=/tmp/evo-cn-test
PORT=8443
MODE=${1:-}

cd "$DIR" || { echo "没有 $DIR"; exit 2; }
[ -f Caddyfile.src ] || { echo "没有 $DIR/Caddyfile.src（server/relay-cn/Caddyfile 传上来改的名）"; exit 2; }

# 试用的配置：只听本机、换端口、自己签证书、不开管理接口；首页换成试用的一页
tr -d '\r' < Caddyfile.src | awk -v port="$PORT" '
	!done && /^[{]$/ { print; print "\tdefault_bind 127.0.0.1"; print "\thttp_port 8080"; print "\thttps_port " port;
	                  print "\tlocal_certs"; print "\tskip_install_trust"; print "\tadmin off"; done = 1; next }
	{ print }' | sed "s#/var/www/evonote#$DIR/www#" > Caddyfile
if [ "$MODE" = "--no-cloudflare" ]; then
	sed -i 's#https://\([a-z]*\)\.evotracker\.cn#https://\1.evotracker.invalid#g' Caddyfile
	echo "== Cloudflare 的地址换成了连不上的：下面的请求都应该经香港 =="
fi
mkdir -p www
echo '<!doctype html><title>test</title>evonote test page' > www/index.html

export XDG_CONFIG_HOME=$DIR/config XDG_DATA_HOME=$DIR/data
caddy validate --config Caddyfile --adapter caddyfile > validate.log 2>&1 || { cat validate.log; exit 1; }
echo "配置检查：通过"

( set -a; . /etc/caddy/relay.env; set +a; exec caddy run --config Caddyfile --adapter caddyfile ) > caddy.log 2>&1 &
PID=$!
cleanup() {
	kill "$PID" 2>/dev/null
	wait "$PID" 2>/dev/null
	if grep -q '"level":"error"' caddy.log; then
		echo "== Caddy 的出错记录（最后 5 条） =="
		grep '"level":"error"' caddy.log | tail -5 | cut -c1-400
	fi
	cd / && rm -rf "$DIR"
	echo "试用的 Caddy 关了，$DIR 删了"
}
trap cleanup EXIT

for _ in $(seq 40); do
	ss -ltn | grep -q "127.0.0.1:$PORT " && break
	sleep 0.25
done
ss -ltn | grep -q "127.0.0.1:$PORT " || { echo "试用的 Caddy 没起来"; cat caddy.log; exit 1; }
sleep 1  # 等它把自己签的证书弄好

FAIL=0
# check 说明 期望的状态码 方法 子域名（空的是 evonote.cn） 路径 [curl 的别的参数…]
check() {
	local title=$1 want=$2 method=$3 sub=$4 path=$5
	shift 5
	local host=${sub:+$sub.}evonote.cn
	local out
	out=$(curl -sk --max-time 30 --resolve "$host:$PORT:127.0.0.1" -X "$method" -D head.txt -o body.txt \
		-w '%{http_code} %{time_total}' "$@" "https://$host:$PORT$path")
	local code=${out%% *} secs=${out##* }
	local enc
	enc=$(tr -d '\r' < head.txt 2>/dev/null | sed -n 's/^content-encoding: *//Ip' | head -1)
	local body="（压缩过）"
	[ -n "$enc" ] || body=$(head -c 70 body.txt 2>/dev/null | tr -d '\r\n')
	local mark="✓"
	[ "$code" = "$want" ] || { mark="✗"; FAIL=1; }
	printf '%s %-34s %s（要 %s） %5.2f 秒  %s%s\n' "$mark" "$title" "$code" "$want" "$secs" "${enc:+[$enc] }" "$body"
	rm -f head.txt body.txt
}

echo "== 该转的 =="
check "dl 公告 notice.json" 200 GET dl /notice.json
check "dl 检查更新 latest.json" 200 GET dl /latest.json
check "dl 赛程 esports.json" 200 GET dl /esports.json
check "account 没登录查自己" 401 GET account /v1/me
check "pool 要哪些素材" 200 GET pool /v1/needs
check "stats 全体玩家" 200 GET stats /v1/summary
check "stats 地图轮换" 200 GET stats /v1/maps
check "stats 训练赛积分（gzip 原样转）" 200 GET stats /v1/scrims/weekly -H 'Accept-Encoding: gzip'
echo "== 不该转的 =="
check "dl 安装包" 404 GET dl /Evo-0.8.3-win64.zip
check "account 改昵称" 404 POST account /v1/me -H 'Content-Type: application/json' -d '{}'
check "stats 反馈版列表" 404 GET stats /v1/feedback
check "stats 反馈版顶一下" 404 POST stats /v1/feedback/vote -H 'Content-Type: application/json' -d '{}'
check "组队大厅（没有这个子域名）" 000 GET squad /v1/cars
check "方案分享（没有这个子域名）" 000 GET community /v1/presets
echo "== 首页 =="
check "evonote.cn 首页" 200 GET "" /
check "www 跳到 evonote.cn" 301 GET www /

if [ "$MODE" != "--no-cloudflare" ]; then
	# 和 server/relay/README.md「怎么确认 Worker 认的是玩家的 IP」一样：经这里的"玩家"是 127.0.0.1，
	# 在一条连接里连发 40 次空的登录，后面的回 429；这台服务器自己直连（Cloudflare 看到的是这台的 IP）照样回 400；
	# 再经这里发（换了一条连接）还是 429。口令没对上的话三次都是这台的 IP，直连那次也会是 429
	echo "== Worker 认的是不是玩家的 IP =="
	host=account.evonote.cn
	urls=$(for _ in $(seq 40); do printf 'https://%s:%s/v1/login ' "$host" "$PORT"; done)
	# 数回复里的 error（-o 只管第一个网址，所以不看状态码）：bad_email 是 400，too_often 是 429
	# shellcheck disable=SC2086
	codes=$(curl -sk --resolve "$host:$PORT:127.0.0.1" -X POST -H 'Content-Type: application/json' -d '{}' $urls \
		| grep -o '"error":"[a-z_]*"' | sort | uniq -c | tr -s ' \n' ' ')
	echo "  经这里连发 40 次：$codes"
	direct=$(curl -s -X POST -H 'Content-Type: application/json' -d '{}' -o /dev/null -w '%{http_code}' \
		https://account.evotracker.cn/v1/login)
	again=$(curl -sk --resolve "$host:$PORT:127.0.0.1" -X POST -H 'Content-Type: application/json' -d '{}' \
		-o /dev/null -w '%{http_code}' "https://$host:$PORT/v1/login")
	echo "  这台直连：$direct（要 400）  再经这里：$again（要 429）"
	if [[ "$codes" == *too_often* && "$direct" = 400 && "$again" = 429 ]]; then
		echo "✓ 认的是玩家的 IP（口令对上了）"
	else
		echo "✗ 看不出来：口令可能没对上，或者限速换了 Cloudflare 的机器，隔一分钟再试"
		FAIL=1
	fi
fi

[ "$FAIL" = 0 ] && echo "全部对" || echo "有不对的（✗）"
exit "$FAIL"
