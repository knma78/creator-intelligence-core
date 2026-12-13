/* Optional AI authoring panel. Keys are only sent to the local settings API. */
(() => {
  const el = (id) => document.getElementById(id);
  const useDefault = el("videoAiUseDefault"), custom = el("videoAiCustom");
  const url = el("videoAiUrl"), model = el("videoAiModel"), key = el("videoAiKey");
  const clearKey = el("videoAiClear"), brief = el("videoAiBrief"), seconds = el("videoAiSeconds");
  const notes = el("videoAiNotes"), knowledge = el("videoAiKnowledge");
  const save = el("videoAiSave"), test = el("videoAiTest"), draftButton = el("videoAiDraft");
  const produce = el("videoAiProduce"), status = el("videoAiStatus"), configStatus = el("videoAiConfigStatus");
  const review = el("videoAiReview");
  let config = null, draft = null, busy = false, loaded = false, dirty = false;
  const applied = new Set();

  async function request(path, body) {
    const response = await fetch(`/api/production/ai/${path}`, body === undefined
      ? { cache: "no-store" }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "AI 接口请求失败。");
    return data;
  }

  function sync(active = Boolean(productionJobId)) {
    const locked = active || busy;
    for (const input of [useDefault, url, model, key, clearKey, brief, seconds, notes, knowledge, save]) {
      input.disabled = locked;
    }
    test.disabled = locked || dirty || !config?.configured;
    const valid = brief.value.trim().length >= 5 && Number(seconds.value) >= 30 && Number(seconds.value) <= 600;
    draftButton.disabled = locked || dirty || !valid || !config?.configured;
    produce.disabled = draftButton.disabled || !productionRuntimeReady();
    custom.hidden = useDefault.checked;
  }

  function showConfig(data) {
    config = data; dirty = false;
    useDefault.checked = data.use_default;
    url.value = data.base_url || "";
    model.value = data.model || "";
    key.value = "";
    clearKey.checked = false;
    el("videoAiBadge").textContent = data.configured ? `已配置 · ${data.model}` : "需要配置 API";
    configStatus.textContent = data.key_storage === "windows_dpapi"
      ? "自定义密钥使用 Windows 本机账户加密保存。留空保留旧 Key；测试和生成可能计费。"
      : "自定义 Key 仅在本次服务运行中保留，重启需重填。测试和生成可能计费。";
    if (!data.configured) el("videoAiSettings").open = true;
    sync();
  }

  async function load() {
    if (loaded) return;
    try { showConfig(await request("settings")); loaded = true; }
    catch (error) { configStatus.textContent = error.message; }
  }

  save.addEventListener("click", async () => {
    busy = true; sync();
    try {
      showConfig(await request("settings", { use_default: useDefault.checked,
        base_url: url.value.trim(), model: model.value.trim(), api_key: key.value.trim(), clear_key: clearKey.checked }));
      status.textContent = "接口设置已保存。可以测试连接或生成文稿。";
    } catch (error) { configStatus.textContent = error.message; }
    finally { key.value = ""; busy = false; sync(); }
  });

  async function start(operation, renderAfter = false) {
    if (productionJobId || busy) return;
    busy = true; sync();
    try {
      const body = operation === "test" ? {} : {
        brief: brief.value.trim(), notes: notes.value.trim(), target_seconds: Number(seconds.value),
        use_knowledge: knowledge.checked, render_after: renderAfter,
        output_mode: productionOutputSelect.value, title: productionTitleInput.value.trim(),
        platform: productionPlatformSelect.value, fps: Number(productionFpsSelect.value),
        voice: productionVoiceSelect.value, tts_rate: productionRateSelect.value,
      };
      const job = await request(operation, body);
      productionJobId = job.id;
      resetProductionFiles("AI 任务已排队，进度与取消按钮见制作任务区。");
      status.textContent = operation === "test" ? "正在测试模型连接…" : "正在生成，下面的制作进度会持续更新。";
      updateProductionSourceState();
      watchJob(job.id);
    } catch (error) { status.textContent = error.message; }
    finally { busy = false; sync(); }
  }

  function onJob(job) {
    if (job.payload?.mode !== "ai_video") return;
    if (job.status === "failed" || job.status === "cancelled") {
      status.textContent = job.error || "AI 任务已取消。";
    }
    if (job.status === "done" && job.result?.connected) {
      status.textContent = `连接成功，${job.result.model} 已返回文本。`;
    }
    const value = job.result?.ai_draft;
    if (!value || applied.has(job.id)) return;
    applied.add(job.id); draft = value;
    const novel = (value.content_mode || job.payload.content_mode) === "novel";
    if (productionModeSelect.value !== (novel ? "novel" : "script")) {
      productionModeSelect.value = novel ? "novel" : "script";
      updateProductionMode();
    }
    productionTitleInput.value = value.title || "";
    productionScriptInput.value = value.script;
    review.hidden = false;
    review.innerHTML = `<strong>AI 已生成 ${value.scenes.length} 段文稿与镜头指引</strong>
      <p>目标 ${value.target_seconds}s；实际按配音时长。画面使用本地静帧匹配，屏幕文字仅为建议。事实尚未联网核实。</p>
      ${(value.fact_checks || []).length ? `<strong>待核实</strong><ul>${value.fact_checks.map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : ""}
      <details><summary>查看 AI 画面指引</summary>${value.scenes.map(item => `<p><strong>${escapeHtml(item.on_screen_text || "镜头")}</strong> · ${escapeHtml(item.visual_goal)}<br>${escapeHtml((item.keywords || []).join(" / "))}</p>`).join("")}</details>`;
    status.textContent = novel ? "小说正文已回填，可直接制作口播 MP4；你也可以先修改正文。" : "文稿已回填。保留原文时使用 AI 镜头锚点与素材关键词；改写后自动切换到常规分镜。";
    if (job.result.plan) renderProductionPlan(job.result.plan);
  }

  for (const input of [brief, seconds]) input.addEventListener("input", () => sync());
  for (const input of [useDefault, url, model, key, clearKey]) input.addEventListener("input", () => {
    dirty = true; status.textContent = "接口设置已变更，请先保存后再调用。"; sync();
  });
  productionScriptInput.addEventListener("input", () => {
    if (draft && productionScriptInput.value.trim() !== draft.script) {
      status.textContent = "文稿已改动，旧 AI 镜头锚点不再使用；预览和制作将重新计算常规分镜。";
    }
  });
  test.addEventListener("click", () => start("test"));
  draftButton.addEventListener("click", () => start("generate"));
  produce.addEventListener("click", () => start("generate", true));
  window.productionAI = { load, sync, onJob,
    storyboard: () => draft && productionScriptInput.value.trim() === draft.script
      && ((draft.content_mode === "novel") === (productionModeSelect.value === "novel")) ? draft : null };
  const options = document.querySelector(".production-ai");
  options.addEventListener("toggle", () => {
    if (options.open) load();
  });
})();
