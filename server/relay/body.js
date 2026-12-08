// 请求体的读取（2026-12-06）：一边读一边数，超过上限就停，不先把整个请求读进内存。
//
// 以前各 Worker 的 `readJson` 是 `await request.text()` 再比长度：body 可以是 100 MB（Cloudflare 允许的上限），
// isolate 会把 100 MB 读进内存（上限 128 MB）才去比那 4 KB 的上限。未登录的人反复发这种请求，就能把
// CPU 和内存耗在这个服务上——登录、云备份、素材池、组队一起变慢或失败。
//
// readCappedBytes(request, max)：把请求体读成原始字节（Uint8Array）。超过 max（按字节）返回 null，
// 空 body 返回空的 Uint8Array。云备份是 gzip 字节，不能当文本解，所以要这个按字节的版本。
// readCappedText(request, max)：同一个读法，读成字符串。超过 max（按字节）返回 null，空 body 返回 ""。
// 先看 Content-Length：有值且超了就直接拒，连读都不读。没有 Content-Length（chunked）也照样边读边数。

export async function readCappedBytes(request, max) {
  if (!request.body) return new Uint8Array(0);
  const length = Number(request.headers.get("Content-Length"));
  if (Number.isFinite(length) && length > max) {
    await request.body.cancel().catch(() => {});
    return null;
  }
  const reader = request.body.getReader();
  const parts = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      await reader.cancel().catch(() => {});
      return null;
    }
    parts.push(value);
  }
  const out = new Uint8Array(size);
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.byteLength;
  }
  return out;
}

export async function readCappedText(request, max) {
  const bytes = await readCappedBytes(request, max);
  return bytes === null ? null : new TextDecoder().decode(bytes);
}