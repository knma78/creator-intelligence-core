(() => {
  "use strict";
  const api = "/api/downloads/bilibili";
  const restart = "当前后台不支持独立下载。请等运行中的任务结束，在控制台选择「3. 重启并打开工作台」，然后刷新本页。";
  const el = (id) => document.getElementById(id);
  const active = (job) => job.status === "queued" || job.status === "running";
  let ready = false, submitting = false, picking = false;
  let jobs = [], selected = null, timer = null, revision = 0;

  function controls() {
    el("submit").disabled = !ready || submitting || picking;
    el("pick").disabled = !ready || picking || submitting;
  }
  function message(text = "") {
    el("error").textContent = text;
    el("error").hidden = !text;
  }
  async function request(url, body) {
    const options = body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    };
    const response = await fetch(url, {cache: "no-store", ...options});
    if (response.status === 404 && url === api) throw new Error(restart);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "下载服务请求失败。");
    return data;
  }
  function label(job) {
    if (job.cancel_requested && active(job)) return "正在取消";
    return job.status === "queued" ? "排队中" : job.stage;
  }
  function render() {
    const job = jobs.find((item) => item.id === selected);
    const history = el("history");
    history.replaceChildren();
    if (!jobs.length) history.textContent = "暂无下载记录。";
    for (const item of [...jobs].reverse()) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "history-item";
      button.textContent = label(item) + " · " + item.payload.source;
      button.setAttribute("aria-pressed", String(item.id === selected));
      button.onclick = () => { selected = item.id; render(); };
      history.append(button);
    }
    if (!job) return;
    el("status").textContent = label(job);
    el("progress").value = job.progress || 0;
    const detail = job.progress_detail;
    const mb = (n) => (n / 1048576).toFixed(1) + " MB";
    el("transfer").textContent = detail?.type === "download"
      ? "当前媒体流：" + mb(detail.downloaded_bytes) + (detail.total_bytes ? " / " + mb(detail.total_bytes) : "")
        + (detail.speed_bytes_per_second ? " · " + mb(detail.speed_bytes_per_second) + "/s" : "")
      : "";
    el("target").textContent = "保存位置：" + (job.result?.destination || job.payload.directory);
    el("cancel").hidden = !active(job);
    el("cancel").disabled = Boolean(job.cancel_requested);
    const rows = [];
    if (job.result) {
      const {downloaded, skipped, failures} = job.result;
      rows.push("新增 " + downloaded.length + " · 已存在 " + skipped.length + " · 失败 " + failures.length);
      rows.push(...downloaded.map((path) => "已下载：" + path), ...skipped.map((path) => "已存在：" + path),
                ...failures.map((item) => "失败：" + item.source + " — " + item.error));
    } else {
      rows.push(job.error || job.logs?.at(-1) || label(job));
    }
    el("files").replaceChildren(...rows.map((text) => {
      const li = document.createElement("li"); li.textContent = text; return li;
    }));
  }
  async function refresh() {
    clearTimeout(timer);
    const generation = ++revision;
    try {
      const data = await request(api);
      if (generation !== revision) return;
      if (data.service !== "bilibili-media-export-v1" || !Array.isArray(data.jobs)) throw new Error(restart);
      if (!ready) message();
      ready = true; jobs = data.jobs;
      if (!jobs.some((job) => job.id === selected)) selected = jobs.at(-1)?.id || null;
      el("connection").textContent = "独立下载服务已就绪";
      render();
      if (jobs.some(active)) timer = setTimeout(refresh, 1000);
    } catch (error) {
      if (generation !== revision) return;
      ready = false;
      el("connection").textContent = "下载服务未连接";
      message(error.message);
      if (jobs.some(active)) timer = setTimeout(refresh, 3000);
    } finally { controls(); }
  }
  el("downloadForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!ready || submitting || picking) return;
    submitting = true; controls(); message();
    try {
      const job = await request(api, {
        source: el("source").value.trim(), directory: el("directory").value.trim(),
        quality: el("quality").value, limit: el("limit").valueAsNumber, use_saved_login: el("useLogin").checked,
      });
      selected = job.id; el("useLogin").checked = false;
      try {
        localStorage.setItem("biliExportDirectory", job.payload.directory);
        localStorage.setItem("biliExportQuality", job.payload.quality);
      } catch { /* Private browsing still supports downloads. */ }
      await refresh();
    } catch (error) { message(error.message); }
    finally { submitting = false; controls(); }
  });
  el("pick").onclick = async () => {
    picking = true; controls(); message();
    try {
      const data = await request(api + "/folder", {});
      if (data.directory) el("directory").value = data.directory;
    } catch (error) { message(error.message); }
    finally { picking = false; controls(); }
  };
  el("cancel").onclick = async () => {
    el("cancel").disabled = true;
    try { await request(api + "/" + selected + "/cancel", {}); await refresh(); }
    catch (error) { message(error.message); el("cancel").disabled = false; }
  };
  el("login").onclick = async () => {
    el("login").disabled = true;
    try {
      const data = await request("/api/platform-auth/login", {platform: "bilibili"});
      el("authMessage").textContent = data.message || "请在登录窗口完成验证，再勾选本次使用登录。";
    } catch (error) { el("authMessage").textContent = error.message; }
    finally { el("login").disabled = false; }
  };
  try {
    el("directory").value = localStorage.getItem("biliExportDirectory") || "";
    const quality = localStorage.getItem("biliExportQuality");
    if ([...el("quality").options].some((option) => option.value === quality)) el("quality").value = quality;
  } catch { /* Storage is optional. */ }
  el("useLogin").checked = false;
  el("refresh").onclick = refresh;
  refresh();
})();
