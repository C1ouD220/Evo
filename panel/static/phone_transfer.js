(() => {
  const dialog = document.getElementById("phone-transfer-dialog");
  const open = document.getElementById("phone-transfer-open");
  if (!dialog || !open) return;
  const status = document.getElementById("phone-transfer-status");
  const qr = document.getElementById("phone-transfer-qr");
  const image = qr.querySelector("img");
  const retry = document.getElementById("phone-transfer-retry");
  const adapter = document.getElementById("phone-transfer-adapter");
  const ip = document.getElementById("phone-transfer-ip");
  let session;
  let timer;

  function params(action, id) {
    return new URLSearchParams({ action, session: id, token: dialog.dataset.token, ip: ip.value });
  }
  async function send(action, id) {
    const response = await fetch(dialog.dataset.url, { method: "POST", body: params(action, id) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "连接中断，请重试。");
    return data;
  }
  function finish(message, again) {
    clearTimeout(timer);
    qr.hidden = true;
    image.removeAttribute("src");
    status.textContent = message;
    retry.hidden = !again;
  }
  function cancel() {
    if (session) navigator.sendBeacon(dialog.dataset.url, params("cancel", session));
    session = undefined;
    clearTimeout(timer);
  }
  async function poll(id, deadline) {
    if (id !== session) return;
    try {
      const data = await send("state", id);
      if (id !== session) return;
      if (data.state === "sent") {
        finish("已发送，请在手机上查看导入结果。", true);
        return;
      }
      const remaining = Math.ceil((deadline - Date.now()) / 1000);
      if (data.state !== "waiting" || remaining <= 0) {
        finish("二维码已失效，请重新生成。手机扫了却连不上的话，看看手机和电脑是不是连着同一个 Wi-Fi，或者 Windows 防火墙有没有拦住 Evo。", true);
        return;
      }
      timer = setTimeout(() => poll(id, deadline), 1000);
    } catch {
      if (id === session) finish("连接中断，请重新生成二维码。", true);
    }
  }
  async function start(loadAdapters = false) {
    cancel();
    const id = crypto.randomUUID();
    session = id;
    finish("正在生成二维码…", false);
    ip.disabled = true;
    try {
      if (loadAdapters) {
        const { interfaces } = await send("interfaces", id);
        if (id !== session) return;
        ip.replaceChildren(...interfaces.map(({ ip, name }) => new Option(name + " · " + ip, ip)));
        adapter.hidden = interfaces.length <= 1;
      }
      const { image: source, seconds } = await send("start", id);
      if (id !== session) {
        navigator.sendBeacon(dialog.dataset.url, params("cancel", id));
        return;
      }
      image.src = source;
      qr.hidden = false;
      status.textContent = "等待手机扫码 · 二维码 " + (seconds / 60) + " 分钟内有效";
      poll(id, Date.now() + seconds * 1000);
    } catch (error) {
      if (id === session) finish(error.message, true);
    } finally {
      if (id === session) ip.disabled = false;
    }
  }
  open.onclick = () => {
    dialog.showModal();
    adapter.hidden = true;
    start(true);
  };
  retry.onclick = () => start(ip.options.length === 0);
  ip.onchange = () => start();
  dialog.addEventListener("close", cancel);
  window.addEventListener("pagehide", cancel);
})();
