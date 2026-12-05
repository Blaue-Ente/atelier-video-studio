const state = {
  providers: [],
  imageProviders: [],
  models: [],
  imageModels: [],
  jobs: [],
  assets: [],
  characters: [],
  styles: [],
  settings: null,
  files: { first_frame: null, last_frame: null, style_refs: [], img_refs: [] },
  pendingFrame: { first: null, last: null },
  montage: { engines: [], projects: [], estimate: null, polish: null, frames: null, hooks: [], hookIndex: 0, project: null, defaults: { engine: "kokoro", voice: "am_fenrir", speed: 1.0 } },
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    const message = data?.error?.message || data?.detail || res.statusText;
    const err = new Error(message);
    err.payload = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

function showTab(name) {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.tab === name);
  });
  document.querySelectorAll(".view").forEach((view) => {
    view.classList.toggle("is-active", view.id === `view-${name}`);
  });
  if (name === "gallery") loadGallery();
  if (name === "consistency") loadConsistency();
  if (name === "montage") loadMontage();
  if (name === "projects") loadProjects();
  if (name === "series" && typeof loadSeries === "function") loadSeries();
  if (name === "clip" && typeof loadClips === "function") loadClips();
  if (name === "home" && typeof renderHome === "function") loadOverview().then(renderHome);
}

/* ---------- Projects: one folder per project, hero chosen and confirmed per project ---------- */

function styleName(id) {
  if (!id) return "";
  const style = state.styles.find((s) => s.id === id);
  return style ? style.name : id;
}

async function loadProjects() {
  const [listed] = await Promise.all([api("/api/projects"), state.styles.length ? null : loadConsistency()]);
  state.montage.projects = listed.projects || [];
  renderProjects();
  fillGalleryProjects();
}

function renderProjects() {
  const grid = $("projects-grid");
  grid.innerHTML = "";
  $("projects-empty").hidden = state.montage.projects.length > 0;
  for (const item of state.montage.projects) {
    const card = document.createElement("article");
    card.className = "project-card";
    const hero = item.hero;
    const face = hero && hero.image_urls && hero.image_urls[0]
      ? `<img class="project-face" src="${hero.image_urls[0]}" alt="" />`
      : `<div class="project-face is-empty">${hero ? "без портрет" : "няма герой"}</div>`;
    const format = item.aspect === "9:16" ? "Shorts 9:16" : "YouTube 16:9";
    card.innerHTML = `
      ${face}
      <div class="project-body">
        <h3>${escapeHtml(item.name)}</h3>
        <p class="meta">${escapeHtml(format)} · ${item.scenes} сцени · ${escapeHtml((item.updated_at || "").slice(0, 10))}</p>
        <p class="meta">${hero ? `Герой: <strong>${escapeHtml(hero.name || hero.id)}</strong>` : "Героят не е избран"}${item.style_id ? ` · <span class="badge">${escapeHtml(styleName(item.style_id))}</span>` : ""}</p>
        <div class="thumb-actions"></div>
      </div>
    `;
    const actions = card.querySelector(".thumb-actions");
    const open = actionButton("Отвори в Монтаж", () => openProject(item.name));
    open.className = "primary";
    actions.append(open);
    actions.append(actionButton(hero ? "Смени героя" : "Избери герой", () => openHeroPicker(item.name)));
    actions.append(actionButton("За публикуване", (ev) => publishProject(item.name, ev.currentTarget)));
    actions.append(actionButton("Отвори папката", () =>
      api(`/api/publish/${encodeURIComponent(item.name)}/open`, { method: "POST" }).catch((e) => alert(e.message))));
    actions.append(actionButton("Изтрий", () => deleteProject(item.name)));
    grid.appendChild(card);
  }
}

async function publishProject(name, button) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Подготвям… (вертикалното видео отнема минути)";
  try {
    const res = await api(`/api/publish/${encodeURIComponent(name)}`, { method: "POST", body: "{}" });
    button.textContent = "Готово";
    alert(`Папката е готова:
${res.folder}`);
  } catch (err) {
    alert(err.message);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function createProject(ev) {
  ev.preventDefault();
  $("pj-error").hidden = true;
  try {
    const name = $("pj_name").value.trim();
    const res = await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({ name, aspect: $("pj_aspect").value, resolution: "1080p" }),
    });
    $("project-form").reset();
    await loadProjects();
    openHeroPicker(res.project.name);
  } catch (err) {
    $("pj-error").hidden = false;
    $("pj-error").textContent = err.message;
  }
}

async function deleteProject(name) {
  if (!confirm(`Да изтрия ли проекта „${name}“ и папката му? Снимките в галерията остават.`)) return;
  await api(`/api/projects/${encodeURIComponent(name)}`, { method: "DELETE" });
  await loadProjects();
}

async function openProject(name) {
  showTab("montage");
  const data = await api(`/api/projects/${encodeURIComponent(name)}`);
  applyProject(data.project, data.hero);
}

async function openHeroPicker(projectName) {
  if (!state.characters.length) await loadConsistency();
  const picker = $("hero-picker");
  picker.hidden = false;
  picker.dataset.project = projectName;
  $("hero-picker-title").textContent = `Герой за „${projectName}“`;
  $("hero-confirm").hidden = true;
  const box = $("hero-choices");
  box.innerHTML = "";
  if (!state.characters.length) {
    box.innerHTML = `<p class="empty">Каталогът е празен. Създай герой в „Герои и стилове“.</p>`;
  }
  for (const ch of state.characters) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "hero-choice";
    const img = (ch.image_urls || [])[0];
    const styleId = (ch.profile || {}).style_id;
    card.innerHTML = `
      ${img ? `<img src="${img}" alt="" />` : `<div class="project-face is-empty">без портрет</div>`}
      <strong>${escapeHtml(ch.name)}</strong>
      <span class="meta">${styleId ? escapeHtml(styleName(styleId)) : "без стил"} · ${ch.image_count} портрета</span>
    `;
    card.addEventListener("click", () => previewHero(projectName, ch.id));
    box.appendChild(card);
  }
  picker.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function previewHero(projectName, characterId) {
  const box = $("hero-confirm");
  box.hidden = false;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(projectName)}/hero`, {
      method: "POST",
      body: JSON.stringify({ character_id: characterId }),
    });
    const hero = res.hero;
    const refs = (hero.image_urls || []).map((u) => `<img src="${u}" alt="" />`).join("");
    box.innerHTML = `
      <h3>${escapeHtml(hero.name)}</h3>
      <p class="meta">${hero.style_id ? `Стил: ${escapeHtml(styleName(hero.style_id))} (ще стане стил на проекта)` : "Без фиксиран стил"}</p>
      <p>${escapeHtml(hero.description || "")}</p>
      <div class="refs">${refs}</div>
      ${(res.warnings || []).map((w) => `<p class="warn">${escapeHtml(w)}</p>`).join("")}
      <div class="actions"></div>
    `;
    const ok = actionButton("Потвърди героя за проекта", async () => {
      await api(`/api/projects/${encodeURIComponent(projectName)}/hero`, {
        method: "POST",
        body: JSON.stringify({ character_id: characterId, confirm: true }),
      });
      $("hero-picker").hidden = true;
      await loadProjects();
    });
    ok.className = "primary";
    box.querySelector(".actions").append(ok, actionButton("Отказ", () => { box.hidden = true; }));
  } catch (err) {
    box.innerHTML = `<p class="error">${escapeHtml(err.message)}</p>`;
  }
}

function fillGalleryProjects() {
  const select = $("gal_project");
  if (!select) return;
  const previous = select.value;
  select.innerHTML = `<option value="">Всички проекти</option>`;
  for (const p of state.montage.projects) {
    const o = document.createElement("option");
    o.value = p.name;
    o.textContent = p.name;
    select.appendChild(o);
  }
  if ([...select.options].some((o) => o.value === previous)) select.value = previous;
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => showTab(btn.dataset.tab));
});

function fillSelect(select, values, { allowEmpty = false, current, emptyLabel = "Model default" } = {}) {
  const previous = current ?? select.value;
  select.innerHTML = "";
  if (allowEmpty) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = emptyLabel;
    select.appendChild(opt);
  }
  for (const value of values) {
    const opt = document.createElement("option");
    opt.value = String(value);
    opt.textContent = String(value);
    select.appendChild(opt);
  }
  if ([...select.options].some((o) => o.value === previous)) {
    select.value = previous;
  }
}

function selectedModel() {
  const id = $("model").value;
  const provider = $("provider").value;
  return state.models.find((m) => m.id === id && m.provider === provider) || state.models.find((m) => m.id === id);
}

function selectedImageModel() {
  const id = $("img_model").value;
  const provider = $("img_provider").value;
  return state.imageModels.find((m) => m.id === id && m.provider === provider) || state.imageModels.find((m) => m.id === id);
}

function applyModelCaps() {
  const model = selectedModel();
  const meta = $("model-meta");
  if (!model) {
    meta.textContent = "Refresh models after adding an API key.";
    return;
  }
  fillSelect($("duration"), model.supported_durations || [], { allowEmpty: true });
  fillSelect($("resolution"), model.supported_resolutions || [], { allowEmpty: true });
  fillSelect($("aspect_ratio"), model.supported_aspect_ratios || [], { allowEmpty: true });
  fillSelect($("size"), model.supported_sizes || [], { allowEmpty: true });
  if ((model.supported_aspect_ratios || []).includes("16:9") && !$("aspect_ratio").value) {
    $("aspect_ratio").value = "16:9";
  }
  const bits = [];
  if (model.source) bits.push(model.source);
  if (model.generate_audio) bits.push("audio capable");
  if ((model.allowed_passthrough_parameters || []).length) {
    bits.push("passthrough: " + model.allowed_passthrough_parameters.join(", "));
  }
  meta.textContent = `${model.name} · ${bits.join(" · ") || "live catalogue"}`;
  estimate();
}

function applyImageCaps() {
  const model = selectedImageModel();
  const meta = $("img-model-meta");
  if (!model) {
    meta.textContent = "Refresh image models after adding an API key.";
    return;
  }
  fillSelect($("img_aspect"), model.supported_aspect_ratios || [], { allowEmpty: true });
  fillSelect($("img_size"), model.supported_sizes || [], { allowEmpty: true });
  if ((model.supported_aspect_ratios || []).includes("1:1") && !$("img_aspect").value) {
    $("img_aspect").value = "1:1";
  }
  $("img_n").max = String(model.max_n || 8);
  const bits = [];
  if (model.input_images) bits.push("accepts reference images");
  if (model.negative_prompt) bits.push("negative prompt");
  if (model.seed) bits.push("seed");
  meta.textContent = `${model.name} · ${bits.join(" · ") || "image catalogue"}`;
  estimateImage();
}

function fillEntitySelects() {
  const pairs = [
    ["character", state.characters, "No character"],
    ["style", state.styles, "No style"],
    ["img_character", state.characters, "No character"],
    ["img_style", state.styles, "No style"],
    ["mt_character", state.characters, "No character"],
    ["mt_style", state.styles, "No style"],
    ["gen_style", state.styles, "Без стил (фотореализъм)"],
  ];
  for (const [id, items, empty] of pairs) {
    const select = $(id);
    if (!select) continue;
    const previous = select.value;
    select.innerHTML = "";
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = empty;
    select.appendChild(opt);
    for (const item of items) {
      const o = document.createElement("option");
      o.value = item.id;
      o.textContent = item.name;
      select.appendChild(o);
    }
    if ([...select.options].some((o) => o.value === previous)) select.value = previous;
  }
}

async function loadProviders() {
  const data = await api("/api/providers");
  state.providers = data.providers || [];
  state.imageProviders = data.image_providers || [];
  $("provider").innerHTML = "";
  for (const provider of state.providers) {
    const opt = document.createElement("option");
    opt.value = provider.id;
    const label = provider.unverified ? `${provider.display_name} (unverified template)` : provider.display_name;
    opt.textContent = provider.has_key === false ? `${label} — не е настроен (ключ или адрес в .env)` : label;
    $("provider").appendChild(opt);
  }
  $("img_provider").innerHTML = "";
  const imageList = state.imageProviders.length ? state.imageProviders : state.providers;
  for (const provider of imageList) {
    const opt = document.createElement("option");
    opt.value = provider.id;
    opt.textContent = provider.unverified ? `${provider.display_name} (unverified)` : provider.display_name;
    $("img_provider").appendChild(opt);
  }
  try {
    const { settings } = await api("/api/settings");
    state.defaultImage = { provider: settings.default_image_provider, model: settings.default_image_model };
    if ([...$("img_provider").options].some((o) => o.value === state.defaultImage.provider)) {
      $("img_provider").value = state.defaultImage.provider;
    }
  } catch (err) {
    state.defaultImage = null;
  }
}

async function loadModels(refresh = false) {
  const provider = $("provider").value;
  const query = new URLSearchParams();
  if (provider) query.set("provider", provider);
  if (refresh) query.set("refresh", "true");
  $("model-meta").textContent = refresh ? "Refreshing catalogue…" : "Loading models…";
  try {
    const data = await api(`/api/models?${query}`);
    state.models = data.models || [];
    $("model").innerHTML = "";
    if (!state.models.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No models yet";
      $("model").appendChild(opt);
      $("model-meta").textContent = "No models. Add an OpenRouter, fal.ai, or Novita key, then refresh.";
      return;
    }
    for (const model of state.models) {
      const opt = document.createElement("option");
      opt.value = model.id;
      opt.textContent = model.name ? `${model.name} (${model.id})` : model.id;
      $("model").appendChild(opt);
    }
    applyModelCaps();
  } catch (err) {
    $("model-meta").textContent = err.message;
  }
}

async function loadImageModels(refresh = false) {
  const provider = $("img_provider").value;
  const query = new URLSearchParams();
  if (provider) query.set("provider", provider);
  if (refresh) query.set("refresh", "true");
  $("img-model-meta").textContent = refresh ? "Refreshing image catalogue…" : "Loading image models…";
  try {
    const data = await api(`/api/image-models?${query}`);
    state.imageModels = data.models || [];
    $("img_model").innerHTML = "";
    if (!state.imageModels.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No image models yet";
      $("img_model").appendChild(opt);
      $("img-model-meta").textContent = "No image models. Add an OpenRouter key, then refresh.";
      return;
    }
    for (const model of state.imageModels) {
      const opt = document.createElement("option");
      opt.value = model.id;
      opt.textContent = model.name ? `${model.name} (${model.id})` : model.id;
      $("img_model").appendChild(opt);
    }
    const pref = state.defaultImage;
    if (pref && pref.provider === provider && state.imageModels.some((m) => m.id === pref.model)) {
      $("img_model").value = pref.model;
    }
    applyImageCaps();
  } catch (err) {
    $("img-model-meta").textContent = err.message;
  }
}

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function wireFiles() {
  $("first_frame").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    state.files.first_frame = file ? await readFile(file) : null;
    state.pendingFrame.first = null;
    $("first_frame_name").textContent = file ? file.name : "None";
  });
  $("last_frame").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    state.files.last_frame = file ? await readFile(file) : null;
    state.pendingFrame.last = null;
    $("last_frame_name").textContent = file ? file.name : "None";
  });
  $("style_refs").addEventListener("change", async (ev) => {
    const files = [...ev.target.files];
    state.files.style_refs = [];
    for (const file of files) state.files.style_refs.push(await readFile(file));
    $("style_refs_name").textContent = files.length ? `${files.length} image(s)` : "None";
  });
  $("img_refs").addEventListener("change", async (ev) => {
    const files = [...ev.target.files];
    state.files.img_refs = [];
    for (const file of files) state.files.img_refs.push(await readFile(file));
    $("img_refs_name").textContent = files.length ? `${files.length} image(s)` : "None";
  });
}

function formPayload() {
  const payload = {
    provider: $("provider").value,
    model: $("model").value,
    prompt: $("prompt").value,
    duration: $("duration").value ? Number($("duration").value) : null,
    resolution: $("resolution").value || null,
    aspect_ratio: $("aspect_ratio").value || null,
    size: $("size").value || null,
    generate_audio: $("generate_audio").checked,
    seed: $("seed").value ? Number($("seed").value) : null,
    first_frame: state.files.first_frame,
    last_frame: state.files.last_frame,
    style_references: state.files.style_refs,
    character_id: $("character").value || null,
    style_id: $("style").value || null,
    first_frame_asset_id: state.pendingFrame.first,
    last_frame_asset_id: state.pendingFrame.last,
  };
  const raw = $("provider_options").value.trim();
  if (raw) payload.provider_options = JSON.parse(raw);
  return payload;
}

function imagePayload() {
  return {
    provider: $("img_provider").value,
    model: $("img_model").value,
    prompt: $("img_prompt").value,
    negative_prompt: $("img_negative").value || null,
    n: $("img_n").value ? Number($("img_n").value) : 1,
    aspect_ratio: $("img_aspect").value || null,
    size: $("img_size").value || null,
    seed: $("img_seed").value ? Number($("img_seed").value) : null,
    character_id: $("img_character").value || null,
    style_id: $("img_style").value || null,
    input_images: state.files.img_refs,
    reference_asset_ids: state.pendingImageRefs || [],
  };
}

async function estimate() {
  const box = $("cost-box");
  if (!$("model").value || !$("prompt").value.trim()) {
    box.textContent = "Cost: —";
    return;
  }
  try {
    const data = await api("/api/estimate", { method: "POST", body: JSON.stringify(formPayload()) });
    const est = data.estimate;
    if (!est.known) {
      box.textContent = `Cost: unknown${est.reason ? " — " + est.reason : ""}`;
    } else {
      box.textContent = `Cost: ~$${Number(est.amount_usd).toFixed(4)} USD` + (est.sku_used ? ` (${est.sku_used})` : "");
    }
  } catch (err) {
    box.textContent = `Cost: cannot estimate (${err.message})`;
  }
}

async function estimateImage() {
  const box = $("img-cost-box");
  if (!$("img_model").value || !$("img_prompt").value.trim()) {
    box.textContent = "Cost: —";
    return;
  }
  try {
    const data = await api("/api/images/estimate", { method: "POST", body: JSON.stringify(imagePayload()) });
    const est = data.estimate;
    if (!est.known) {
      box.textContent = `Cost: unknown${est.reason ? " — " + est.reason : ""}`;
    } else {
      box.textContent = `Cost: ~$${Number(est.amount_usd).toFixed(4)} USD`;
    }
    if (data.reference_note) {
      box.textContent += ` · ${data.reference_note}`;
    }
  } catch (err) {
    box.textContent = `Cost: cannot estimate (${err.message})`;
  }
}

async function submitJob(ev) {
  ev.preventDefault();
  const error = $("form-error");
  error.hidden = true;
  $("submit-btn").disabled = true;
  try {
    const data = await api("/api/jobs", { method: "POST", body: JSON.stringify(formPayload()) });
    renderLiveJob(data.job);
    await loadJobs();
    showTab("queue");
  } catch (err) {
    error.hidden = false;
    const supported = err.payload?.error?.supported;
    error.textContent = supported
      ? `${err.message} Supported: ${JSON.stringify(supported)}`
      : err.message;
  } finally {
    $("submit-btn").disabled = false;
  }
}

async function submitImage(ev) {
  ev.preventDefault();
  const error = $("img-error");
  error.hidden = true;
  $("img-submit").disabled = true;
  try {
    const data = await api("/api/images", { method: "POST", body: JSON.stringify(imagePayload()) });
    const live = $("img-live");
    live.hidden = false;
    const n = (data.assets || []).length;
    const billed = data.actual_cost != null ? `billed $${Number(data.actual_cost).toFixed(4)}` : "cost unknown";
    live.innerHTML = `<p class="status completed">completed</p><p>${n} image(s) saved to Gallery · ${billed}</p>`;
    await loadGallery();
    showTab("gallery");
  } catch (err) {
    error.hidden = false;
    error.textContent = err.message;
  } finally {
    $("img-submit").disabled = false;
  }
}

function renderLiveJob(job) {
  const el = $("live-job");
  el.hidden = false;
  el.innerHTML = `<p class="status ${job.status}">${job.status}</p><p>${escapeHtml(job.prompt).slice(0, 180)}</p>`;
}

function escapeHtml(value) {
  return String(value || "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function formatCost(job) {
  if (job.actual_cost != null) return `billed $${Number(job.actual_cost).toFixed(4)}`;
  if (job.estimated_known) return `est $${Number(job.estimated_cost).toFixed(4)}`;
  return "cost unknown";
}

function renderJobs() {
  const list = $("queue-list");
  const empty = $("queue-empty");
  list.innerHTML = "";
  empty.hidden = state.jobs.length > 0;
  for (const job of state.jobs) {
    const card = document.createElement("article");
    card.className = "job";
    card.innerHTML = `
      <div>
        <div class="status ${job.status}">${job.kind || "video"} · ${job.status}</div>
        <h3>${escapeHtml(job.prompt || "(no prompt)")}</h3>
        <div class="meta">${escapeHtml(job.provider)} / ${escapeHtml(job.model)} · ${formatCost(job)} · ${escapeHtml(job.created_at)}</div>
        ${job.extra && job.extra.stage ? `<p class="progress-line">${escapeHtml(String(job.extra.progress || 0))}% · ${escapeHtml(job.extra.stage)}${["queued", "in_progress", "pending", "running"].includes(job.status) ? escapeHtml(etaText(job.id, job.extra.progress)) : ""}</p>
          ${["queued", "in_progress", "pending", "running"].includes(job.status) ? `<div class="mv-progress"><span style="width:${Number(job.extra.progress || 0)}%"></span></div>` : ""}` : ""}
        ${job.error_message ? `<p class="error">${escapeHtml(job.error_message)}</p>` : ""}
        ${job.filename ? `<p class="meta">${escapeHtml(job.filename)}</p>` : ""}
      </div>
      <div class="job-actions"></div>
    `;
    const actions = card.querySelector(".job-actions");
    if (job.has_video && job.kind !== "image") {
      actions.append(actionButton("Preview", () => openPlayer(job)));
      actions.append(Object.assign(document.createElement("a"), {
        className: "ghost", href: `/api/jobs/${job.id}/download`, textContent: "Download",
      }));
      actions.append(actionButton("Open folder", () => api(`/api/jobs/${job.id}/open-folder`, { method: "POST" }).catch((e) => alert(e.message))));
    }
    if (["queued", "pending", "in_progress"].includes(job.status)) {
      actions.append(actionButton("Cancel", () => act(`/api/jobs/${job.id}/cancel`)));
    }
    if (["failed", "cancelled", "expired", "completed"].includes(job.status) && !["image", "render", "narrate"].includes(job.kind || "video")) {
      actions.append(actionButton("Retry", () => act(`/api/jobs/${job.id}/retry`)));
    }
    list.appendChild(card);
  }
}

const etaSeen = {};

function etaText(key, pct) {
  // Time left from this job's own pace since we first saw it; nothing until the pace is clear.
  const now = Date.now();
  const p = Number(pct || 0);
  if (!etaSeen[key] || p < etaSeen[key].pct) etaSeen[key] = { t: now, pct: p };
  const done = p - etaSeen[key].pct;
  const secs = (now - etaSeen[key].t) / 1000;
  if (done < 3 || secs < 10 || p >= 100) return "";
  return `, остават ~${formatLeft(((100 - p) * secs) / done)}`;
}

function formatLeft(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} мин`;
  return `${Math.floor(s / 3600)} ч ${Math.round((s % 3600) / 60)} мин`;
}

function actionButton(label, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "ghost";
  btn.textContent = label;
  btn.addEventListener("click", onClick);
  return btn;
}

async function act(path) {
  try {
    await api(path, { method: "POST" });
    await loadJobs();
  } catch (err) {
    alert(err.message);
  }
}

function openPlayer(job) {
  $("player-title").textContent = job.filename || job.id;
  $("player").hidden = false;
  $("player-image").hidden = true;
  $("player").src = `/api/jobs/${job.id}/video`;
  $("player-modal").hidden = false;
}

function openAsset(asset) {
  $("player-title").textContent = asset.title || asset.filename || asset.id;
  if (asset.kind === "video" || asset.kind === "audio") {
    $("player").hidden = false;
    $("player-image").hidden = true;
    $("player").src = `/api/assets/${asset.id}/file`;
  } else {
    $("player").pause();
    $("player").removeAttribute("src");
    $("player").hidden = true;
    $("player-image").hidden = false;
    $("player-image").src = `/api/assets/${asset.id}/file`;
  }
  $("player-modal").hidden = false;
}

$("player-close").addEventListener("click", () => {
  $("player").pause();
  $("player").removeAttribute("src");
  $("player-image").removeAttribute("src");
  $("player-modal").hidden = true;
});

async function loadJobs() {
  const data = await api("/api/jobs");
  state.jobs = data.jobs || [];
  renderJobs();
}

async function loadGallery() {
  const query = new URLSearchParams();
  if ($("gal_kind").value) query.set("kind", $("gal_kind").value);
  const filter = $("gal_tag").value.trim();
  if ($("gal_project") && $("gal_project").value) {
    query.set("tag", `project:${$("gal_project").value}`);
    if (filter) query.set("q", filter);
  } else if (filter) {
    query.set("tag", filter);
    query.set("q", filter);
  }
  const data = await api(`/api/assets?${query}`);
  state.assets = data.assets || [];
  renderGallery();
}

function renderGallery() {
  const grid = $("gallery-grid");
  const empty = $("gallery-empty");
  grid.innerHTML = "";
  empty.hidden = state.assets.length > 0;
  for (const asset of state.assets) {
    const card = document.createElement("article");
    card.className = "thumb";
    const media = asset.kind === "video"
      ? `<video src="${asset.file_url}" muted></video>`
      : asset.kind === "audio"
        ? `<div class="meta">audio bed</div>`
        : `<img src="${asset.file_url}" alt="" />`;
    const cost = asset.cost != null ? `$${Number(asset.cost).toFixed(4)}` : "cost unknown";
    card.innerHTML = `
      ${media}
      <div class="meta">${escapeHtml(asset.title || asset.prompt || asset.id).slice(0, 80)}</div>
      <div class="meta">${escapeHtml(asset.kind)} · ${escapeHtml(asset.provider)}/${escapeHtml(asset.model)} · ${cost}</div>
      <div class="thumb-actions"></div>
    `;
    const actions = card.querySelector(".thumb-actions");
    actions.append(actionButton("Open", () => openAsset(asset)));
    actions.append(Object.assign(document.createElement("a"), {
      className: "ghost", href: asset.download_url, textContent: "Download",
    }));
    if (asset.kind === "image") {
      actions.append(actionButton("First frame", () => useAsFrame(asset, "first")));
      actions.append(actionButton("Last frame", () => useAsFrame(asset, "last")));
      actions.append(actionButton("Reference", () => useAsReference(asset)));
    }
    if (asset.kind === "image" || asset.kind === "video") {
      const place = state.joinPick.indexOf(asset.id);
      actions.append(actionButton(place >= 0 ? `✓ ${place + 1}` : "+ Съедини", () => toggleJoin(asset)));
    }
    actions.append(actionButton("Rename", () => renameAsset(asset)));
    actions.append(actionButton("Tag", () => tagAsset(asset)));
    actions.append(actionButton("Delete", () => deleteAsset(asset)));
    grid.appendChild(card);
  }
}

/* ---------- join clips and photos into one video ---------- */

state.joinPick = [];

function toggleJoin(asset) {
  const at = state.joinPick.indexOf(asset.id);
  if (at >= 0) state.joinPick.splice(at, 1);
  else state.joinPick.push(asset.id);
  renderJoinPanel();
  renderGallery();
}

function renderJoinPanel() {
  const panel = $("join-panel");
  panel.hidden = state.joinPick.length === 0;
  const byId = Object.fromEntries((state.assets || []).map((a) => [a.id, a]));
  $("join-count").textContent = `${state.joinPick.length} избрани`;
  $("join-order").innerHTML = state.joinPick
    .map((id) => `<li>${escapeHtml(byId[id]?.kind === "image" ? "🖼" : "🎞")} ${escapeHtml(byId[id]?.title || id)}</li>`)
    .join("");
  const music = $("join_music");
  const chosen = music.value;
  music.innerHTML = `<option value="">Без музика</option>` + (state.assets || [])
    .filter((a) => a.kind === "audio")
    .map((a) => `<option value="${escapeHtml(a.id)}">${escapeHtml(a.title || a.id)}</option>`)
    .join("");
  music.value = chosen;
}

async function runJoin() {
  const btn = $("join_run");
  btn.disabled = true;
  $("join-status").textContent = "Съединявам… (може да отнеме няколко минути)";
  try {
    const res = await api("/api/join", {
      method: "POST",
      body: JSON.stringify({
        items: state.joinPick.map((asset_id) => ({ asset_id })),
        aspect: $("join_aspect").value,
        fade: Number($("join_fade").value || 0),
        image_seconds: Number($("join_image_seconds").value || 4),
        keep_audio: $("join_keep_audio").checked,
        music_asset_id: $("join_music").value || null,
        title: $("join_title").value.trim(),
      }),
    });
    $("join-status").textContent = `Готово: „${res.asset.title}“ е в галерията.`;
    state.joinPick = [];
    await loadGallery();
    renderJoinPanel();
    $("join-panel").hidden = false;
  } catch (err) {
    $("join-status").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

function useAsFrame(asset, which) {
  state.pendingFrame[which] = asset.id;
  $(which === "first" ? "first_frame_name" : "last_frame_name").textContent = `Gallery: ${asset.title || asset.id}`;
  showTab("generate");
}

function useAsReference(asset) {
  state.pendingImageRefs = [...(state.pendingImageRefs || []), asset.id];
  $("img_refs_name").textContent = `${state.pendingImageRefs.length} gallery ref(s)`;
  showTab("images");
}

async function renameAsset(asset) {
  const title = prompt("Title", asset.title || "");
  if (title == null) return;
  await api(`/api/assets/${asset.id}`, { method: "PATCH", body: JSON.stringify({ title }) });
  await loadGallery();
}

async function tagAsset(asset) {
  const tags = prompt("Tags (comma-separated)", (asset.tags || []).join(", "));
  if (tags == null) return;
  await api(`/api/assets/${asset.id}`, {
    method: "PATCH",
    body: JSON.stringify({ tags: tags.split(",").map((s) => s.trim()).filter(Boolean) }),
  });
  await loadGallery();
}

async function deleteAsset(asset) {
  if (!confirm("Delete this gallery item from disk?")) return;
  await api(`/api/assets/${asset.id}`, { method: "DELETE" });
  await loadGallery();
}

async function uploadGallery(ev) {
  const files = [...ev.target.files];
  for (const file of files) {
    const data_url = await readFile(file);
    let kind = "image";
    if ((file.type || "").startsWith("video")) kind = "video";
    else if ((file.type || "").startsWith("audio")) kind = "audio";
    await api("/api/assets/upload", {
      method: "POST",
      body: JSON.stringify({ data_url, title: file.name, tags: ["upload"], kind }),
    });
  }
  ev.target.value = "";
  await loadGallery();
}

async function loadConsistency() {
  const [ch, st] = await Promise.all([api("/api/characters"), api("/api/styles")]);
  state.characters = ch.characters || [];
  state.styles = st.styles || [];
  fillEntitySelects();
  renderEntities("character-list", state.characters, "character");
  renderEntities("style-list", state.styles, "style");
}

function renderEntities(listId, items, kind) {
  const box = $(listId);
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = `<p class="empty">None yet.</p>`;
    return;
  }
  for (const item of items) {
    const card = document.createElement("article");
    card.className = "entity";
    const profile = item.profile || {};
    const tags = kind === "character" ? viewTags(item) : [];
    const refs = (item.image_urls || [])
      .map((url, index) => `<span class="ref"><img src="${url}" alt="" /><button type="button" data-remove="${index}" title="Премахни снимката">✕</button>${
        kind === "character" ? tagSelects(index, tags[index], profile) : ""
      }</span>`)
      .join("");
    const badge = kind === "character"
      ? (profile.style_id ? `<span class="badge">${escapeHtml(styleName(profile.style_id))}</span>` : `<span class="badge is-muted">без стил</span>`)
      : (profile.preset ? `<span class="badge is-muted">готов стил</span>` : "");
    const singer = kind === "character" && profile.singer === true
      ? ` <span class="badge" title="В библиотеката с певци">🎤 ${profile.voice === "male" ? "певец" : "певица"}</span>` : "";
    card.innerHTML = `
      <h3>${escapeHtml(item.name)} ${badge}${singer}</h3>
      <p class="meta">${escapeHtml(item.id)}${item.seed != null ? " · seed " + item.seed : ""}</p>
      <p>${escapeHtml(item.description || "")}</p>
      <div class="refs">${refs}</div>
      <div class="thumb-actions"></div>
      <div class="hint portrait-status"></div>
    `;
    card.querySelectorAll("[data-tag]").forEach((sel) =>
      sel.addEventListener("change", async () => {
        const row = sel.closest(".ref");
        try {
          await api(`/api/characters/${item.id}/images/${sel.dataset.tag}`, {
            method: "PATCH",
            body: JSON.stringify({
              view: row.querySelector("[data-field=view]").value,
              outfit: row.querySelector("[data-field=outfit]").value,
            }),
          });
          await loadConsistency();
        } catch (err) {
          card.querySelector(".portrait-status").textContent = `Грешка: ${err.message}`;
        }
      })
    );
    card.querySelectorAll("[data-remove]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await api(`/api/${kind}s/${item.id}/images/${btn.dataset.remove}`, { method: "DELETE" });
        await loadConsistency();
      })
    );
    if (kind === "character") card.querySelector(".refs").after(identityEditor(item));
    const actions = card.querySelector(".thumb-actions");
    if (kind === "character") {
      actions.append(actionButton("Портрети", () => generatePortraitCandidates(item.id, card.querySelector(".portrait-status"))));
      actions.append(actionButton("Направи изгледи", () => openViewMaker(item, card.querySelector(".portrait-status"))));
      actions.append(actionButton(singerButtonLabel(profile), () => cycleSinger(item)));
    }
    actions.append(actionButton("Add photo", () => addEntityImage(kind, item.id)));
    actions.append(actionButton("Delete", () => deleteEntity(kind, item.id)));
    box.appendChild(card);
  }
}

const VIEW_LABELS = {
  front: "Отпред",
  three_quarter: "Три четвърти",
  side: "Профил",
  back: "Гръб",
  closeup: "Отблизо",
  any: "Без значение",
};

// Tag of each reference image: [{view, outfit}] by index; untagged images read as any/default.
function viewTags(item) {
  const tags = (item.image_urls || []).map(() => ({ view: "any", outfit: "default" }));
  for (const v of (item.profile || {}).views || []) {
    if (tags[v.index]) tags[v.index] = { view: VIEW_LABELS[v.view] ? v.view : "any", outfit: v.outfit || "default" };
  }
  return tags;
}

function tagSelects(index, tag, profile) {
  const views = Object.entries(VIEW_LABELS)
    .map(([value, label]) => `<option value="${value}"${value === tag.view ? " selected" : ""}>${label}</option>`)
    .join("");
  const names = ["default", ...Object.keys(profile.outfits || {}).filter((n) => n !== "default")];
  if (!names.includes(tag.outfit)) names.push(tag.outfit);
  const outfits = names
    .map((n) => `<option value="${escapeHtml(n)}"${n === tag.outfit ? " selected" : ""}>${escapeHtml(n)}</option>`)
    .join("");
  return `<select data-tag="${index}" data-field="view" title="Изглед">${views}</select>`
    + `<select data-tag="${index}" data-field="outfit" title="Облекло">${outfits}</select>`;
}

// "Идентичност (EN)" and "Облекла" editor, saved through the normal character save.
function identityEditor(item) {
  const profile = item.profile || {};
  const box = document.createElement("details");
  box.className = "identity-editor";
  const rows = Object.entries(profile.outfits || {});
  box.innerHTML = `
    <summary>Идентичност и облекла</summary>
    <label><span>Идентичност (EN)</span>
      <textarea rows="3" data-identity placeholder="Fixed look in English: face, build, colours, marks…">${escapeHtml(profile.identity || "")}</textarea></label>
    <div class="outfit-rows"></div>
    <div class="thumb-actions"></div>`;
  const list = box.querySelector(".outfit-rows");
  const addRow = (name = "", text = "") => {
    const row = document.createElement("div");
    row.className = "row outfit-row";
    row.innerHTML = `<input type="text" data-outfit-name placeholder="Облекло (име)" /><input type="text" data-outfit-text placeholder="Описание (EN)" />`;
    row.querySelector("[data-outfit-name]").value = name;
    row.querySelector("[data-outfit-text]").value = text;
    list.append(row);
  };
  rows.forEach(([name, text]) => addRow(name, text));
  const actions = box.querySelector(".thumb-actions");
  actions.append(actionButton("Добави облекло", () => addRow()));
  actions.append(actionButton("Запази", async () => {
    const outfits = {};
    list.querySelectorAll(".outfit-row").forEach((row) => {
      const name = row.querySelector("[data-outfit-name]").value.trim();
      if (name) outfits[name] = row.querySelector("[data-outfit-text]").value.trim();
    });
    await api("/api/characters", {
      method: "POST",
      body: JSON.stringify({
        id: item.id, name: item.name, description: item.description, seed: item.seed,
        profile: { ...profile, identity: box.querySelector("[data-identity]").value.trim(), outfits },
      }),
    });
    await loadConsistency();
  }));
  return box;
}

// Singer library (music videos): not a singer -> female voice -> male voice -> not a singer.
function singerButtonLabel(profile) {
  if (profile.singer !== true) return "🎤 Направи певица";
  return profile.voice === "male" ? "🎤 Махни от певците" : "🎤 Смени на певец";
}

async function cycleSinger(item) {
  const profile = { ...(item.profile || {}) };
  if (profile.singer !== true) Object.assign(profile, { singer: true, voice: "female" });
  else if (profile.voice !== "male") profile.voice = "male";
  else { delete profile.singer; delete profile.voice; }
  await api("/api/characters", {
    method: "POST",
    body: JSON.stringify({ id: item.id, name: item.name, description: item.description, seed: item.seed, profile }),
  });
  await loadConsistency();
}

async function addEntityImage(kind, id) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = "image/*";
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    const data_url = await readFile(file);
    await api(`/api/${kind}s/${id}/images`, { method: "POST", body: JSON.stringify({ data_url }) });
    await loadConsistency();
  });
  input.click();
}

async function deleteEntity(kind, id) {
  if (!confirm(`Delete this ${kind}?`)) return;
  await api(`/api/${kind}s/${id}`, { method: "DELETE" });
  await loadConsistency();
}

async function saveCharacter(ev) {
  ev.preventDefault();
  const images = [];
  for (const file of [...$("ch_images").files]) images.push(await readFile(file));
  await api("/api/characters", {
    method: "POST",
    body: JSON.stringify({
      name: $("ch_name").value,
      description: $("ch_desc").value,
      seed: $("ch_seed").value ? Number($("ch_seed").value) : null,
      images,
      ...($("ch_singer").checked ? { profile: { singer: true, voice: $("ch_voice").value } } : {}),
    }),
  });
  $("character-form").reset();
  $("ch_voice_row").hidden = true;
  await loadConsistency();
}

async function saveStyle(ev) {
  ev.preventDefault();
  const images = [];
  for (const file of [...$("st_images").files]) images.push(await readFile(file));
  await api("/api/styles", {
    method: "POST",
    body: JSON.stringify({
      name: $("st_name").value,
      description: $("st_desc").value,
      seed: $("st_seed").value ? Number($("st_seed").value) : null,
      images,
    }),
  });
  $("style-form").reset();
  await loadConsistency();
}

async function generatePortraitCandidates(characterId, status) {
  status.textContent = "Генерирам портрети… (около минута на портрет)";
  try {
    const r = await api(`/api/characters/${characterId}/portraits`, {
      method: "POST",
      body: JSON.stringify({ count: 3, confirm: true }),
    });
    showPortraitChoices(characterId, r.asset_ids || [], status);
  } catch (err) {
    status.textContent = `Грешка: ${err.message}`;
  }
}

function showPortraitChoices(characterId, assetIds, status) {
  status.replaceChildren(document.createTextNode("Избери кои портрети да станат референции: "));
  const checks = [];
  for (const id of assetIds) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = true;
    box.value = id;
    const img = document.createElement("img");
    img.src = `/api/assets/${id}/file`;
    img.alt = "";
    img.width = 96;
    label.append(box, img);
    status.append(label);
    checks.push(box);
  }
  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "Запази избраните";
  save.addEventListener("click", async () => {
    const chosen = checks.filter((c) => c.checked).map((c) => c.value);
    try {
      await api(`/api/characters/${characterId}/references`, { method: "POST", body: JSON.stringify({ asset_ids: chosen }) });
      status.textContent = `Запазени: ${chosen.length}.`;
      await loadConsistency();
    } catch (err) {
      status.textContent = `Грешка: ${err.message}`;
    }
  });
  status.append(save);
}

// Views from one base image: the free local model makes candidates, the owner takes the good ones as tagged views.
function openViewMaker(item, status) {
  const count = (item.image_urls || []).length;
  if (!count) {
    status.textContent = "Първо добави поне една снимка на героя.";
    return;
  }
  const profile = item.profile || {};
  const base = document.createElement("select");
  for (let i = 0; i < count; i += 1) base.append(new Option(`Снимка ${i + 1}`, String(i)));
  const outfit = document.createElement("select");
  for (const name of ["default", ...Object.keys(profile.outfits || {}).filter((n) => n !== "default")]) outfit.append(new Option(name, name));
  const go = document.createElement("button");
  go.type = "button";
  go.textContent = "Направи";
  go.addEventListener("click", () => generateViewCandidates(item, Number(base.value), outfit.value, status));
  status.replaceChildren(document.createTextNode("Изгледи от: "), base, document.createTextNode(" облекло: "), outfit, go);
}

async function generateViewCandidates(item, baseIndex, outfit, status) {
  status.textContent = "Генерирам изгледи… (10 картинки, безплатно, локално — няколко минути)";
  try {
    const r = await api(`/api/characters/${item.id}/views/generate`, {
      method: "POST",
      body: JSON.stringify({ base_index: baseIndex, outfit, seeds: 2 }),
    });
    showViewChoices(item.id, outfit, r.views || {}, r.errors || [], status);
  } catch (err) {
    status.textContent = `Грешка: ${err.message}`;
  }
}

function showViewChoices(characterId, outfit, views, errors, status) {
  status.replaceChildren();
  for (const [view, ids] of Object.entries(views)) {
    const row = document.createElement("div");
    row.append(document.createTextNode(`${VIEW_LABELS[view] || view}: `));
    for (const id of ids) {
      const img = document.createElement("img");
      img.src = `/api/assets/${id}/file`;
      img.alt = "";
      img.width = 96;
      const take = document.createElement("button");
      take.type = "button";
      take.textContent = "Вземи";
      take.addEventListener("click", async () => {
        take.disabled = true;
        try {
          await api(`/api/characters/${characterId}/references`, {
            method: "POST",
            body: JSON.stringify({ asset_ids: [id], view, outfit }),
          });
          take.textContent = "Взето"; // the list reloads on "Готово", so the other candidates stay on screen
        } catch (err) {
          take.disabled = false;
          alert(`Грешка: ${err.message}`);
        }
      });
      row.append(img, take);
    }
    status.append(row);
  }
  const done = document.createElement("button");
  done.type = "button";
  done.textContent = "Готово";
  done.addEventListener("click", () => loadConsistency());
  status.append(done);
  if (errors.length) {
    const note = document.createElement("div");
    note.textContent = `Пропуснати: ${errors.length} (${errors[0]})`;
    status.append(note);
  }
}

function mountCharacterGenerator() {
  const form = $("character-form");
  if (!form || form.dataset.gen) return;
  form.dataset.gen = "1";
  const box = document.createElement("div");
  box.className = "panel char-gen";
  const title = document.createElement("h3");
  title.textContent = "Генерирай герой";
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.textContent = "AI предлага уникален герой. Запази го, ако ти харесва, после генерирай портрети.";
  const input = document.createElement("input");
  input.type = "text";
  input.placeholder = "По желание: роля, възраст, характер (празно = произволен)";
  const styleLabel = document.createElement("label");
  styleLabel.innerHTML = `<span>Стил на героя (фиксиран за всички видеа)</span>`;
  const styleSelect = document.createElement("select");
  styleSelect.id = "gen_style";
  styleLabel.append(styleSelect);
  const go = document.createElement("button");
  go.type = "button";
  go.className = "primary";
  go.textContent = "Генерирай герой";
  const status = document.createElement("div");
  status.className = "hint";
  box.append(title, hint, input, styleLabel, go, status);
  form.insertAdjacentElement("beforebegin", box);
  go.addEventListener("click", async () => {
    go.disabled = true;
    status.textContent = "Генерирам профил… (локалният модел може да отнеме минути)";
    try {
      const res = await api("/api/characters/generate", {
        method: "POST",
        body: JSON.stringify({ prompt: input.value, style_id: styleSelect.value || null }),
      });
      status.textContent = `Създаден герой: ${res.character.name}. `;
      const portraits = document.createElement("button");
      portraits.type = "button";
      portraits.textContent = "Генерирай 3 портрета (локално)";
      portraits.addEventListener("click", () => generatePortraitCandidates(res.character.id, status));
      status.append(portraits);
      await loadConsistency();
    } catch (err) {
      status.textContent = `Грешка: ${err.message}`;
    } finally {
      go.disabled = false;
    }
  });
}

const ASSIST_FIELDS = ["prompt", "img_prompt", "img_negative", "ch_desc", "st_desc", "mt_script"];

function mountAssistButtons() {
  for (const id of ASSIST_FIELDS) {
    const field = $(id);
    if (!field || field.dataset.assist) continue;
    field.dataset.assist = "1";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "assist-btn secondary";
    btn.textContent = "✨ Предложи";
    btn.hidden = true;
    const panel = document.createElement("div");
    panel.className = "assist-panel hint";
    panel.hidden = true;
    btn.addEventListener("click", () => requestAssist(id, btn, panel));
    field.insertAdjacentElement("afterend", btn);
    btn.insertAdjacentElement("afterend", panel);
  }
}

function applyAssistVisibility() {
  const on = !!(state.settings && state.settings.settings && state.settings.settings.ai_assist_enabled);
  document.querySelectorAll(".assist-btn").forEach((b) => {
    b.hidden = !on;
  });
}

async function requestAssist(id, btn, panel) {
  const field = $(id);
  const controller = new AbortController();
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.textContent = "Отказ";
  cancel.addEventListener("click", () => controller.abort());
  btn.disabled = true;
  panel.hidden = false;
  panel.replaceChildren(document.createTextNode("Мисли… (локалният модел може да отнеме минути). "), cancel);
  try {
    const res = await fetch("/api/assist/suggest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ field: id, text: field.value, context: {} }),
      signal: controller.signal,
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || (data.error && data.error.message) || data.message || res.statusText);
    }
    const text = document.createElement("div");
    text.textContent = data.suggestion;
    const accept = document.createElement("button");
    accept.type = "button";
    accept.textContent = "Приеми";
    const reject = document.createElement("button");
    reject.type = "button";
    reject.textContent = "Отхвърли";
    const close = () => {
      panel.hidden = true;
      panel.replaceChildren();
    };
    accept.addEventListener("click", () => {
      field.value = data.suggestion;
      close();
    });
    reject.addEventListener("click", close);
    panel.replaceChildren(text, accept, reject);
  } catch (err) {
    panel.textContent = err.name === "AbortError" ? "Отказано." : `Грешка: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

const WRITER_TIERS = ["basic", "good", "frontier", "local"];
const TIER_STATE = {
  ok: (st) => `✓ $${st.input_per_m}/$${st.output_per_m} за 1M`,
  missing: () => "⚠ няма го вече в OpenRouter — избери друг",
  local: () => "локален (Ollama)",
  unknown: () => "каталогът не е зареден",
};

function renderTierStatus(data) {
  for (const tier of WRITER_TIERS) {
    const st = (data.status || {})[tier] || { state: "unknown" };
    const el = $(`writer_tier_status_${tier}`);
    el.textContent = (TIER_STATE[st.state] || TIER_STATE.unknown)(st);
    el.className = st.state === "missing" ? "error" : "hint";
  }
  const c = data.catalog || {};
  $("catalog-info").textContent = c.fetched_at
    ? `Каталог от ${c.fetched_at.replace("T", " ").replace("Z", " UTC")}, ${c.count} модела с JSON.`
    : "Каталогът още не е зареждан.";
}

function fillCatalogList(models) {
  $("model-catalog-list").innerHTML = (models || [])
    .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.name)} · $${m.input_per_m}/$${m.output_per_m}</option>`)
    .join("");
}

async function loadTierStatus() {
  try {
    const [tiers, catalog] = await Promise.all([api("/api/writer-tiers"), api("/api/model-catalog")]);
    renderTierStatus(tiers);
    fillCatalogList(catalog.models);
  } catch {
    /* the tiers still work without the catalog */
  }
}

async function refreshCatalog() {
  const btn = $("refresh-catalog");
  btn.disabled = true;
  $("catalog-info").textContent = "Зареждам каталога на OpenRouter…";
  try {
    const data = await api("/api/model-catalog/refresh", { method: "POST", body: "{}" });
    renderTierStatus(data);
    fillCatalogList(data.models);
  } catch (err) {
    $("catalog-info").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data;
  const s = data.settings;
  $("ai_assist_enabled").checked = !!s.ai_assist_enabled;
  $("assist_model").value = s.assist_model || "";
  for (const tier of WRITER_TIERS) $(`writer_tier_${tier}`).value = (s.writer_tiers || {})[tier] || "";
  $("writer_default_tier").value = s.writer_default_tier || "good";
  $("writer_plan_boost").checked = s.writer_plan_boost !== false;
  updatePlanBoostHint();
  loadTierStatus();
  applyAssistVisibility();
  $("output_dir").value = s.output_dir || "";
  $("publish_dir").value = s.publish_dir || "";
  $("per_job_spend_cap_usd").value = s.per_job_spend_cap_usd ?? "";
  $("daily_spend_cap_usd").value = s.daily_spend_cap_usd ?? "";
  $("poll_interval_seconds").value = s.poll_interval_seconds;
  $("poll_max_interval_seconds").value = s.poll_max_interval_seconds;
  $("job_timeout_seconds").value = s.job_timeout_seconds;
  $("block_unknown_cost_when_capped").checked = !!s.block_unknown_cost_when_capped;
  renderKeys(data);
  const spend = await api("/api/spend");
  const parts = [`Today billed: $${Number(spend.today_usd || 0).toFixed(4)}`];
  if (spend.daily_cap_usd != null) parts.push(`daily cap $${spend.daily_cap_usd}`);
  if (spend.per_job_cap_usd != null) parts.push(`per-job cap $${spend.per_job_cap_usd}`);
  $("cap-summary").textContent = parts.join(" · ");
}

function renderKeys(data) {
  const box = $("keys-list");
  const present = data.keys_present || {};
  const masked = data.keys || {};
  const ids = new Set([
    ...Object.keys(present),
    ...state.providers.map((p) => p.id),
    ...state.imageProviders.map((p) => p.id),
    "openrouter",
    "fal",
    "novita",
    "elevenlabs",
    "modal-lipsync",
  ]);
  box.innerHTML = "";
  for (const id of [...ids].sort()) {
    const row = document.createElement("div");
    row.className = "key-row";
    row.innerHTML = `<span>${escapeHtml(id)}</span><span>${present[id] ? escapeHtml(masked[id] || "set") : "not set"}</span>`;
    box.appendChild(row);
  }
}

async function saveSettings(ev) {
  ev.preventDefault();
  const num = (id) => {
    const value = $(id).value;
    return value === "" ? null : Number(value);
  };
  await api("/api/settings", {
    method: "PUT",
    body: JSON.stringify({
      output_dir: $("output_dir").value,
      publish_dir: $("publish_dir").value.trim(),
      per_job_spend_cap_usd: num("per_job_spend_cap_usd"),
      daily_spend_cap_usd: num("daily_spend_cap_usd"),
      poll_interval_seconds: Number($("poll_interval_seconds").value),
      poll_max_interval_seconds: Number($("poll_max_interval_seconds").value),
      job_timeout_seconds: Number($("job_timeout_seconds").value),
      block_unknown_cost_when_capped: $("block_unknown_cost_when_capped").checked,
      ai_assist_enabled: $("ai_assist_enabled").checked,
      assist_model: $("assist_model").value.trim() || "ollama:qwen2.5:7b",
      writer_tiers: Object.fromEntries(WRITER_TIERS.map((t) => [t, $(`writer_tier_${t}`).value.trim()])),
      writer_default_tier: $("writer_default_tier").value,
      writer_plan_boost: $("writer_plan_boost").checked,
    }),
  });
  await loadSettings();
  $("settings-ok").hidden = false;
  setTimeout(() => { $("settings-ok").hidden = true; }, 1500);
  await loadSettings();
}

async function saveKey(ev) {
  ev.preventDefault();
  await api("/api/settings/keys", {
    method: "PUT",
    body: JSON.stringify({
      provider: $("key_provider").value.trim(),
      api_key: $("key_value").value,
    }),
  });
  $("key_value").value = "";
  await loadSettings();
  await loadModels(true);
  await loadImageModels(true);
}

async function addManualModel(ev) {
  ev.preventDefault();
  const split = (id) => $(id).value.split(",").map((s) => s.trim()).filter(Boolean);
  await api("/api/models/manual", {
    method: "POST",
    body: JSON.stringify({
      provider: $("mm_provider").value.trim(),
      id: $("mm_id").value.trim(),
      name: $("mm_name").value.trim() || $("mm_id").value.trim(),
      supported_durations: split("mm_durations").map(Number).filter((n) => !Number.isNaN(n)),
      supported_resolutions: split("mm_resolutions"),
      supported_aspect_ratios: split("mm_aspects"),
    }),
  });
  await loadModels(true);
  alert("Manual model saved.");
}

function sceneIdFromBeat(id) {
  return String(id || "").replace(/b\d+$/, "");
}

function collectBeats() {
  return [...document.querySelectorAll(".beat-row")].map((row) => {
    const prev = (state.montage.project?.scenes || [])
      .flatMap((s) => s.beats || [])
      .find((b) => b.id === row.dataset.id) || {};
    const chosen = row.querySelector(".beat-media")?.value || null;
    const media = chosen !== (prev.asset_id || null) ? { asset_id: chosen, reuse_of: chosen ? null : prev.reuse_of } : {};
    return {
      ...prev,
      ...media,
      id: row.dataset.id,
      text: row.querySelector(".beat-text").value,
      key_visual: row.querySelector(".beat-visual").value,
      shot_type: row.querySelector(".beat-shot").value,
      motion: row.querySelector(".beat-motion").value,
      overlay: row.querySelector(".beat-overlay").value
        ? { ...(prev.overlay || { kind: "phone_msg" }), text: row.querySelector(".beat-overlay").value }
        : prev.overlay || null,
    };
  });
}

function montagePayload() {
  const collected = collectBeats();
  const prevScenes = state.montage.project?.scenes || [];
  const scenes = [...document.querySelectorAll(".scene-card")].map((card) => {
    const old = prevScenes.find((s) => s.id === card.dataset.id) || {};
    const beats = collected.filter((b) => sceneIdFromBeat(b.id) === card.dataset.id);
    return {
      id: card.dataset.id,
      title: card.querySelector(".scene-title").value,
      text: card.querySelector(".scene-text").value,
      shot_prompt: card.querySelector(".scene-prompt").value,
      asset_ids: [...card.querySelector(".scene-asset").selectedOptions]
        .map((opt) => opt.value)
        .filter(Boolean),
      duration: old.duration,
      timestamps: old.timestamps,
      narration_path: old.narration_path,
      beats: beats.length ? beats : (old.beats || []),
    };
  });
  const extra = { ...(state.montage.project?.extra || {}) };
  extra.youtube_title = $("mt_yt_title").value || extra.youtube_title;
  extra.thumbnail = $("mt_thumbnail").value || extra.thumbnail;
  return {
    name: $("mt_name").value.trim() || "untitled",
    script: $("mt_script").value,
    scenes,
    extra,
    engine: $("mt_engine").value || (state.montage.defaults && state.montage.defaults.engine) || "kokoro",
    voice: $("mt_voice").value || (state.montage.defaults && state.montage.defaults.voice) || "am_fenrir",
    aspect: state.montage.project?.aspect || "16:9",
    resolution: state.montage.project?.resolution || "1080p",
    grade: $("mt_grade").value,
    grain: $("mt_grain").checked,
    burn_subs: $("mt_subs").checked,
    music_asset_id: $("mt_music").value || null,
    watermark: $("mt_watermark").value || null,
    intro_text: $("mt_intro").value || null,
    outro_text: $("mt_outro").value || null,
    // A confirmed hero is changed only from Projects (it is a frozen copy in the project folder).
    // It belongs to that project only: a different name typed here does not inherit it.
    character_id: state.montage.hero && state.montage.project?.name === ($("mt_name").value.trim() || "untitled")
      ? state.montage.project.character_id
      : ($("mt_character").value || null),
    style_id: $("mt_style").value || null,
    image_provider: $("img_provider").value || "openrouter",
    image_model: $("mt_image_model").value || null,
    video_provider: $("provider").value || "openrouter",
    video_model: $("mt_video_model").value || null,
    polish_model: $("mt_polish_model").value || null,
    storyboard_model: $("mt_storyboard_model").value || null,
    vision_model: $("mt_vision_model").value || null,
  };
}

function renderMontageHero(hero) {
  const box = $("mt-hero");
  state.montage.hero = hero || null;
  $("mt_character").disabled = Boolean(hero);
  if (!hero) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const img = (hero.image_urls || [])[0];
  box.innerHTML = `
    ${img ? `<img src="${img}" alt="" />` : ""}
    <div><strong>Герой на проекта: ${escapeHtml(hero.name || hero.id)}</strong>
    <span class="meta">${hero.style_id ? escapeHtml(styleName(hero.style_id)) + " · " : ""}${hero.image_count} портрета · заключено копие. Смяна от „Проекти“.</span></div>
  `;
}

async function loadMontageCast(projectName) {
  const box = $("mt-cast");
  if (!box) return;
  const base = `/api/projects/${encodeURIComponent(projectName)}/cast`;
  let data;
  try {
    data = await api(base);
  } catch (err) {
    box.hidden = true;
    return;
  }
  if (!state.characters.length) await loadConsistency();
  box.hidden = false;
  box.innerHTML = `<h3>Герои в епизода</h3>`;
  const save = async (ids) => {
    try {
      await api(base, { method: "PUT", body: JSON.stringify({ cast: ids, confirm: true }) });
    } catch (err) {
      alert(err.message);
    }
    await loadMontageCast(projectName);
  };
  const ids = data.cast.map((m) => m.id);
  if (!data.cast.length) {
    const hero = (data.effective || [])[0];
    box.insertAdjacentHTML("beforeend", `<p class="meta">${hero ? `Само водещият герой (${escapeHtml(hero)}).` : "Няма избрани герои."} Добави герои, за да се рисуват заедно.</p>`);
  }
  for (const member of data.cast) {
    const row = document.createElement("div");
    row.className = "cast-member";
    const thumbs = member.image_urls.map((url, i) => {
      const view = (member.views[i] || {}).view || "any";
      return `<figure><img src="${url}" alt="" /><figcaption>${VIEW_LABELS[view] || view}</figcaption></figure>`;
    }).join("");
    row.innerHTML = `<strong>${escapeHtml(member.name || member.id)}</strong><div class="thumbs">${thumbs}</div>`;
    row.append(actionButton("Премахни", () => save(ids.filter((id) => id !== member.id))));
    box.appendChild(row);
  }
  const free = state.characters.filter((c) => !ids.includes(c.id));
  if (free.length) {
    const add = document.createElement("div");
    add.className = "cast-add";
    const select = document.createElement("select");
    select.innerHTML = free.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join("");
    add.append(select, actionButton("Добави герой", () => save([...new Set([...(ids.length ? ids : data.effective || []), select.value])])));
    box.appendChild(add);
  }
}

function applyProject(project, hero) {
  if (!project) return;
  state.montage.project = project;
  const savedSelect = $("mt_saved");
  if ([...savedSelect.options].some((o) => o.value === project.name)) savedSelect.value = project.name;
  $("mt-current").textContent = `Отворен проект: ${project.name}`;
  $("mt-current").classList.add("is-open");
  if (hero !== undefined) renderMontageHero(hero);
  if (project.name) loadMontageCast(project.name);
  $("mt_name").value = project.name || "";
  $("mt_script").value = project.script || "";
  $("mt_engine").value = project.engine || $("mt_engine").value;
  fillVoices();
  if (project.voice) $("mt_voice").value = project.voice;
  $("mt_grade").value = project.grade || "steel_blue_night";
  $("mt_grain").checked = project.grain !== false;
  $("mt_subs").checked = project.burn_subs !== false;
  $("mt_music").value = project.music_asset_id || "";
  $("mt_watermark").value = project.watermark || "";
  $("mt_intro").value = project.intro_text || "";
  $("mt_outro").value = project.outro_text || "";
  $("mt_character").value = project.character_id || "";
  $("mt_style").value = project.style_id || "";
  $("mt_image_model").value = project.image_model || "";
  $("mt_video_model").value = project.video_model || "";
  $("mt_polish_model").value = project.polish_model || "";
  $("mt_storyboard_model").value = project.storyboard_model || $("mt_storyboard_model").value;
  $("mt_vision_model").value = project.vision_model || $("mt_vision_model").value;
  $("mt_yt_title").value = (project.extra && project.extra.youtube_title) || $("mt_yt_title").value;
  $("mt_thumbnail").value = (project.extra && project.extra.thumbnail) || $("mt_thumbnail").value;
  renderScenes(project.scenes || []);
  renderBeats((project.scenes || []).flatMap((s) => s.beats || []));
  const csv = $("mt_csv");
  if (csv && project.name) csv.href = `/api/montage/${encodeURIComponent(project.name)}/storyboard.csv`;
}

function renderScenes(scenes) {
  const box = $("mt-scenes");
  box.innerHTML = "";
  if (!scenes.length) {
    box.innerHTML = `<div class="empty">Split the script to get scenes. Each scene can take a gallery still or clip; if none is set, the renderer draws a title card.</div>`;
    return;
  }
  const assets = state.assets || [];
  for (const scene of scenes) {
    const card = document.createElement("article");
    card.className = "scene-card";
    card.dataset.id = scene.id;
    const chosen = new Set(scene.asset_ids || []);
    const options = [`<option value="">Title card (no asset)</option>`]
      .concat(assets.filter((a) => a.kind === "image" || a.kind === "video").map((a) => {
        const selected = chosen.has(a.id) ? " selected" : "";
        return `<option value="${escapeHtml(a.id)}"${selected}>${escapeHtml(a.kind)} · ${escapeHtml(a.title || a.filename || a.id)}</option>`;
      }));
    const dur = scene.duration != null ? `${Number(scene.duration).toFixed(1)}s narration` : "not narrated yet";
    card.innerHTML = `
      <header>
        <strong>${escapeHtml(scene.id)}</strong>
        <span class="meta">${escapeHtml(dur)}</span>
      </header>
      <label><span>Title</span><input class="scene-title" type="text" value="${escapeHtml(scene.title || "")}" /></label>
      <label><span>Narration</span><textarea class="scene-text" rows="3">${escapeHtml(scene.text || "")}</textarea></label>
      <div class="row">
        <label><span>Shot / image prompt</span><input class="scene-prompt" type="text" value="${escapeHtml(scene.shot_prompt || "")}" /></label>
        <label><span>Gallery assets (Ctrl/Cmd-click; duration is split across all)</span><select class="scene-asset" multiple size="4">${options.join("")}</select></label>
      </div>
    `;
    box.appendChild(card);
  }
}

// Several candidate stills per beat: a row of thumbnails, the chosen one bordered; a click picks it.
const BEAT_FLAG_NOTES = {
  refs_trimmed: "Не всички герои/фонът са подадени като снимка (лимит на модела).",
  cast_unknown: "Сценарият посочи непознат герой.",
};

function beatFlagNote(beat) {
  const notes = (beat.flags || []).map((flag) => BEAT_FLAG_NOTES[flag]).filter(Boolean);
  if (!notes.length) return null;
  const note = document.createElement("div");
  note.className = "hint beat-flag-note";
  note.textContent = notes.join(" ");
  return note;
}

function candidatePicker(beat, candidates) {
  const wrap = document.createElement("div");
  wrap.className = "beat-candidates";
  wrap.innerHTML = `<span class="meta">Избери кадър</span>`;
  const row = document.createElement("div");
  row.className = "beat-candidate-row";
  for (const id of candidates) {
    const asset = (state.assets || []).find((a) => a.id === id);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "beat-candidate" + (id === beat.asset_id ? " is-chosen" : "");
    btn.title = id === beat.asset_id ? "Избран кадър" : "Избери този кадър";
    btn.innerHTML = `<img src="${escapeHtml(asset ? asset.file_url : `/api/assets/${encodeURIComponent(id)}/file`)}" alt="" />`;
    btn.addEventListener("click", async () => {
      const name = state.montage.project && state.montage.project.name;
      if (!name || id === beat.asset_id) return;
      try {
        const data = await api(`/api/projects/${encodeURIComponent(name)}/beats/${encodeURIComponent(beat.id)}/media`, {
          method: "PUT",
          body: JSON.stringify({ asset_id: id }),
        });
        applyProject(data.project);
      } catch (err) {
        $("mt-error").hidden = false;
        $("mt-error").textContent = err.message;
      }
    });
    row.appendChild(btn);
  }
  wrap.appendChild(row);
  return wrap;
}

// One beat's still on a cloud model: pick provider/model, see the price, then confirm (a paid call).
function cloudStillPicker(beat) {
  const wrap = document.createElement("div");
  wrap.className = "beat-cloud";
  const open = document.createElement("button");
  open.type = "button";
  open.className = "btn-link beat-cloud-open";
  open.textContent = "Направи в облака";
  wrap.appendChild(open);
  const panel = document.createElement("div");
  panel.className = "beat-cloud-panel";
  panel.hidden = true;
  panel.innerHTML = `
    <select class="cloud-provider"></select>
    <select class="cloud-model"></select>
    <button type="button" class="cloud-estimate">Покажи цена</button>
    <span class="meta cloud-result"></span>
    <button type="button" class="cloud-confirm" hidden>Потвърди</button>`;
  wrap.appendChild(panel);
  const providerSel = panel.querySelector(".cloud-provider");
  const modelSel = panel.querySelector(".cloud-model");
  const result = panel.querySelector(".cloud-result");
  const confirmBtn = panel.querySelector(".cloud-confirm");
  const lastUsed = () => ((state.montage.project && state.montage.project.extra) || {}).cloud_image;
  const url = () => `/api/projects/${encodeURIComponent(state.montage.project.name)}/beats/${encodeURIComponent(beat.id)}/still`;
  const body = (confirm) => ({ provider: providerSel.value, model: modelSel.value, confirm });
  const fail = (err) => { result.textContent = err.message; confirmBtn.hidden = true; };

  async function loadModels() {
    confirmBtn.hidden = true;
    result.textContent = "";
    modelSel.innerHTML = "";
    try {
      const data = await api(`/api/image-models?provider=${encodeURIComponent(providerSel.value)}`);
      const cloud = (data.models || []).filter((m) => m.source !== "local");
      for (const model of cloud) {
        const opt = document.createElement("option");
        opt.value = model.id;
        opt.textContent = model.name ? `${model.name} (${model.id})` : model.id;
        modelSel.appendChild(opt);
      }
      if (!cloud.length) result.textContent = "Няма облачни модели при този доставчик.";
      const last = lastUsed();
      if (last && last.provider === providerSel.value && cloud.some((m) => m.id === last.model)) modelSel.value = last.model;
    } catch (err) { fail(err); }
  }

  open.addEventListener("click", async () => {
    panel.hidden = !panel.hidden;
    if (panel.hidden || providerSel.options.length) return;
    for (const provider of (state.imageProviders || []).filter((p) => p.id !== "comfyui")) {
      const opt = document.createElement("option");
      opt.value = provider.id;
      opt.textContent = provider.display_name;
      providerSel.appendChild(opt);
    }
    const last = lastUsed();
    if (last && [...providerSel.options].some((o) => o.value === last.provider)) providerSel.value = last.provider;
    await loadModels();
  });
  providerSel.addEventListener("change", loadModels);
  modelSel.addEventListener("change", () => { confirmBtn.hidden = true; result.textContent = ""; });
  panel.querySelector(".cloud-estimate").addEventListener("click", async () => {
    if (!modelSel.value) return;
    try {
      const data = await api(url(), { method: "POST", body: JSON.stringify(body(false)) });
      const est = data.estimate || {};
      result.textContent = est.known && est.amount_usd != null
        ? `Цена: ~$${Number(est.amount_usd).toFixed(3)} за кадъра`
        : "Цената не е известна за този модел.";
      confirmBtn.hidden = false;
    } catch (err) { fail(err); }
  });
  confirmBtn.addEventListener("click", async () => {
    confirmBtn.disabled = true;
    result.textContent = "Генерира се…";
    try {
      const data = await api(url(), { method: "POST", body: JSON.stringify(body(true)) });
      applyProject(data.project);
    } catch (err) { fail(err); }
    confirmBtn.disabled = false;
  });
  return wrap;
}

function renderBeats(beats) {
  const box = $("mt-beats");
  if (!box) return;
  box.innerHTML = "";
  if (!beats.length) {
    box.innerHTML = `<div class="empty">Run Storyboard after Narrate to get one shot per sentence, timed to Kokoro words.</div>`;
    return;
  }
  const table = document.createElement("table");
  table.className = "beat-table";
  table.innerHTML = `<thead><tr><th>id</th><th>t</th><th>line</th><th>key visual</th><th>shot</th><th>motion</th><th>overlay</th><th>кадър</th></tr></thead>`;
  const body = document.createElement("tbody");
  // Any gallery image or clip (generated or uploaded by you) can be a beat's shot.
  const media = (state.assets || []).filter((a) => a.kind === "image" || a.kind === "video");
  for (const beat of beats) {
    const mediaOptions = [`<option value="">${beat.reuse_of ? "повтаря " + escapeHtml(beat.reuse_of) : "генерирай / няма"}</option>`]
      .concat(media.map((a) => `<option value="${escapeHtml(a.id)}"${a.id === beat.asset_id ? " selected" : ""}>${escapeHtml(a.kind === "video" ? "🎞" : "🖼")} ${escapeHtml((a.title || a.id).slice(0, 40))}</option>`));
    if (beat.asset_id && !media.some((a) => a.id === beat.asset_id)) {
      mediaOptions.push(`<option value="${escapeHtml(beat.asset_id)}" selected>${escapeHtml(beat.asset_id)}</option>`);
    }
    const tr = document.createElement("tr");
    tr.className = "beat-row" + ((beat.flags || []).length ? " is-flag" : "");
    tr.dataset.id = beat.id;
    const overlay = (beat.overlay && beat.overlay.text) || "";
    tr.innerHTML = `
      <td>${escapeHtml(beat.id)}</td>
      <td>${Number(beat.start).toFixed(1)}–${Number(beat.end).toFixed(1)}</td>
      <td><textarea class="beat-text" rows="2">${escapeHtml(beat.text || "")}</textarea></td>
      <td><input class="beat-visual" type="text" value="${escapeHtml(beat.key_visual || "")}" /></td>
      <td><input class="beat-shot" type="text" value="${escapeHtml(beat.shot_type || "")}" /></td>
      <td><input class="beat-motion" type="text" value="${escapeHtml(beat.motion || "")}" /></td>
      <td><input class="beat-overlay" type="text" value="${escapeHtml(overlay)}" /></td>
      <td><select class="beat-media">${mediaOptions.join("")}</select></td>
    `;
    const candidates = beat.candidates || [];
    if (candidates.length > 1) tr.querySelector(".beat-media").parentElement.appendChild(candidatePicker(beat, candidates));
    tr.querySelector(".beat-media").parentElement.appendChild(cloudStillPicker(beat));
    const flagNote = beatFlagNote(beat);
    if (flagNote) tr.querySelector(".beat-media").parentElement.appendChild(flagNote);
    body.appendChild(tr);
  }
  table.appendChild(body);
  box.appendChild(table);
}

function fillEngines(engines) {
  const select = $("mt_engine");
  const previous = select.value;
  select.innerHTML = "";
  for (const engine of engines) {
    const opt = document.createElement("option");
    opt.value = engine.id;
    const mark = engine.installed && engine.has_key ? "" : " — not installed";
    const unver = engine.unverified ? " (unverified)" : "";
    opt.textContent = `${engine.display_name}${unver}${mark}`;
    select.appendChild(opt);
  }
  if ([...select.options].some((o) => o.value === previous)) select.value = previous;
  else if ([...select.options].some((o) => o.value === "kokoro")) select.value = "kokoro";
  fillVoices();
  describeEngine();
}

function fillVoices() {
  const engine = (state.montage.engines || []).find((e) => e.id === $("mt_engine").value);
  const select = $("mt_voice");
  const previous = select.value;
  select.innerHTML = "";
  const voices = (engine && engine.voices) || [];
  if (!voices.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = engine && !engine.installed ? "Engine not installed" : "Default";
    select.appendChild(opt);
    return;
  }
  for (const voice of voices) {
    const opt = document.createElement("option");
    opt.value = voice.id;
    opt.textContent = voice.name || voice.id;
    select.appendChild(opt);
  }
  if ([...select.options].some((o) => o.value === previous)) select.value = previous;
  else {
    const preferred = engine && engine.id === "kokoro"
      ? ((state.montage.defaults && state.montage.defaults.voice) || "am_fenrir")
      : engine && engine.id === "piper"
        ? "en_US-bryce-medium"
        : "";
    if (preferred && [...select.options].some((o) => o.value === preferred)) select.value = preferred;
  }
}

function describeEngine() {
  const engine = (state.montage.engines || []).find((e) => e.id === $("mt_engine").value);
  const hint = $("mt-engine-hint");
  if (!engine) {
    hint.textContent = "";
    return;
  }
  if (engine.id === "vibevoice") {
    hint.textContent = engine.license_note || "research-only license, needs GPU, max ~10 min. Optional — keep 10–12 min episodes on Kokoro, chunked per scene.";
    if (!engine.installed) {
      const install = (engine.install_hint && (engine.install_hint.linux || engine.install_hint.windows)) || "";
      hint.textContent += " Not installed. " + install;
    }
    return;
  }
  if (engine.installed && engine.has_key) {
    hint.textContent = engine.unverified
      ? "Ready, but this adapter is unverified in this build."
      : `${engine.display_name} is ready. Default voice am_fenrir at speed 1.0; fallback bm_george, then Piper en_US-bryce-medium.`;
    return;
  }
  const install = (engine.install_hint && (engine.install_hint.linux || engine.install_hint.windows)) || "See README.";
  hint.textContent = `${engine.display_name}: not installed. ${install}`;
}

function fillMusic() {
  const select = $("mt_music");
  const previous = select.value;
  select.innerHTML = "";
  const opt = document.createElement("option");
  opt.value = "";
  opt.textContent = "No music";
  select.appendChild(opt);
  for (const asset of (state.assets || []).filter((a) => a.kind === "audio" || a.kind === "video")) {
    const o = document.createElement("option");
    o.value = asset.id;
    o.textContent = `${asset.kind} · ${asset.title || asset.filename || asset.id}`;
    select.appendChild(o);
  }
  if ([...select.options].some((o) => o.value === previous)) select.value = previous;
}

function fillSavedProjects(projects) {
  const select = $("mt_saved");
  const previous = select.value;
  select.innerHTML = "";
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = projects.length ? "Choose a saved episode" : "No saved projects";
  select.appendChild(empty);
  for (const item of projects) {
    const opt = document.createElement("option");
    opt.value = item.name;
    opt.textContent = `${item.name} · ${item.scenes} scenes`;
    select.appendChild(opt);
  }
  if ([...select.options].some((o) => o.value === previous)) select.value = previous;
}

async function loadMontage() {
  try {
    const caps = await api("/api/montage");
    state.montage.engines = caps.tts || [];
    state.montage.defaults = caps.tts_defaults || { engine: "kokoro", voice: "am_fenrir", speed: 1.0 };
    const ff = caps.ffmpeg || {};
    $("montage-ffmpeg").textContent = ff.available
      ? "ffmpeg is available. Preview and final renders can run."
      : `ffmpeg is not installed. Linux: ${(ff.install_hint || {}).linux || "apt install ffmpeg"}  ·  Windows: ${(ff.install_hint || {}).windows || "winget install Gyan.FFmpeg"}`;
    fillEngines(state.montage.engines);
    const listed = await api("/api/projects");
    state.montage.projects = listed.projects || [];
    fillSavedProjects(state.montage.projects);
    fillMusic();
    fillEntitySelects();
  } catch (err) {
    $("mt-error").hidden = false;
    $("mt-error").textContent = err.message;
  }
}

async function saveMontage() {
  $("mt-error").hidden = true;
  const payload = montagePayload();
  const switched = state.montage.project && state.montage.project.name !== payload.name;
  const project = await api("/api/projects", { method: "POST", body: JSON.stringify(payload) });
  applyProject(project.project, switched ? null : undefined);
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `Запазено в data/projects/${project.project.name}/project.json`;
  setTimeout(() => { $("mt-ok").hidden = true; }, 2000);
  await loadMontage();
  return project.project;
}

function ensureMontageScript() {
  // Never invent a project or a script: a silent sample once wrote into a demo project by surprise.
  if (!$("mt_name").value.trim()) {
    throw new Error("Първо отвори проект: от „Проекти“ (Отвори в Монтаж), от „Сценарий“ (Отвори в Монтаж) или от списъка „Записани проекти“ отгоре. За нов проект напиши име.");
  }
  if (!$("mt_script").value.trim()) {
    throw new Error("Проектът няма сценарий. Постави текст в полето за сценарий или отвори епизод от „Сценарий“.");
  }
  return $("mt_script").value;
}

async function splitMontage() {
  ensureMontageScript();
  const saved = await saveMontage();
  const data = await api(`/api/projects/${encodeURIComponent(saved.name)}/split`, {
    method: "POST",
    body: JSON.stringify({ script: $("mt_script").value }),
  });
  applyProject(data.project);
  const count = (data.project.scenes || []).length;
  if (!count) {
    throw new Error("No scenes found. Use ## headings, Scene: labels, or paragraphs — a # title is not a scene.");
  }
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `${count} scene(s) ready.`;
  setTimeout(() => { $("mt-ok").hidden = true; }, 2500);
}

async function loadSavedProject() {
  const name = $("mt_saved").value;
  if (!name) return;
  const data = await api(`/api/projects/${encodeURIComponent(name)}`);
  applyProject(data.project, data.hero);
}

async function enqueueMontage(path, body) {
  $("mt-error").hidden = true;
  ensureMontageScript();
  if (!document.querySelector(".scene-card")) {
    await splitMontage();
  }
  const project = await saveMontage();
  const data = await api(`/api/projects/${encodeURIComponent(project.name)}${path}`, {
    method: "POST",
    body: JSON.stringify(body || {}),
  });
  $("mt-live").hidden = false;
  $("mt-live").innerHTML = `<p class="status queued">queued</p><p>${escapeHtml(data.job.kind)} · ${escapeHtml(data.job.id)} — watch the Queue tab for progress.</p>`;
  showTab("queue");
  await loadJobs();
}

async function estimateAutofill() {
  $("mt-error").hidden = true;
  $("mt_autofill").disabled = true;
  const project = await saveMontage();
  const data = await api(`/api/projects/${encodeURIComponent(project.name)}/autofill/estimate`, {
    method: "POST",
    body: JSON.stringify({ animate: $("mt_animate").checked }),
  });
  state.montage.estimate = data;
  const est = data.estimate || {};
  $("mt-cost-box").textContent = est.known
    ? `Auto-fill cost: $${Number(est.amount_usd).toFixed(4)} for ${data.needed} scene(s) — confirm to spend`
    : `Auto-fill cost: unknown (${data.needed} scene(s)). Confirm only if you accept an unknown bill.`;
  $("mt_autofill").disabled = false;
}

async function confirmAutofill() {
  if (!state.montage.estimate) {
    await estimateAutofill();
  }
  const project = await saveMontage();
  try {
    const data = await api(`/api/projects/${encodeURIComponent(project.name)}/autofill`, {
      method: "POST",
      body: JSON.stringify({ confirm: true, animate: $("mt_animate").checked }),
    });
    applyProject(data.project);
    $("mt-ok").hidden = false;
    $("mt-ok").textContent = `Filled ${ (data.filled || []).length } scene(s).`;
    await loadGallery();
  } catch (err) {
    $("mt-error").hidden = false;
    $("mt-error").textContent = err.message;
  }
}

async function runPolish() {
  $("mt-error").hidden = true;
  const project = await saveMontage();
  const data = await api(`/api/projects/${encodeURIComponent(project.name)}/polish`, {
    method: "POST",
    body: JSON.stringify({ model: $("mt_polish_model").value || null }),
  });
  state.montage.polish = data.suggestions;
  const s = data.suggestions || {};
  $("mt-polish").innerHTML = `<strong>${escapeHtml(s.title || "Suggestions")}</strong><p>${escapeHtml(s.description || "")}</p><p>${(s.scenes || []).length} scene(s) proposed. Apply to replace the current split.</p>`;
  $("mt_apply_polish").disabled = false;
}

async function applyPolish() {
  const name = $("mt_name").value.trim();
  const data = await api(`/api/projects/${encodeURIComponent(name)}/polish/apply`, {
    method: "POST",
    body: JSON.stringify({ suggestions: state.montage.polish }),
  });
  applyProject(data.project);
  $("mt_apply_polish").disabled = true;
}

async function runStoryboard() {
  const project = await saveMontage();
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/storyboard`, {
    method: "POST",
    body: JSON.stringify({ model: $("mt_storyboard_model").value || null, regenerate: true }),
  });
  applyProject(data.project);
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `${(data.beats || []).length} beats (${data.meta && data.meta.source})`;
}

async function runHook() {
  const project = await saveMontage();
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/hook`, {
    method: "POST",
    body: JSON.stringify({
      title: $("mt_yt_title").value || project.name,
      thumbnail: $("mt_thumbnail").value || "",
      model: $("mt_storyboard_model").value || null,
    }),
  });
  state.montage.hooks = data.variants || [];
  $("mt_apply_hook").disabled = !state.montage.hooks.length;
  const fallbackNote = data.source === "fallback"
    ? `<p class="hint">AI моделът ${escapeHtml(data.model || "")} не отговори${data.reason ? ` (${escapeHtml(data.reason)})` : ""}; показани са шаблонни варианти.</p>`
    : "";
  $("mt-hooks").innerHTML = fallbackNote + (state.montage.hooks || []).map((v, i) =>
    `<article class="hook-card"><label class="check"><input type="radio" name="hook-pick" value="${i}" ${i === 0 ? "checked" : ""}/> <strong>${escapeHtml(v.kind)}</strong> score ${v.score}/${v.max} · ${v.seconds}s</label><p>${escapeHtml(v.text || "")}</p><p class="hint">${escapeHtml(v.pivot || "")}</p></article>`
  ).join("");
}

function updatePlanBoostHint() {
  const hint = $("plan-boost-hint");
  if (!hint) return;
  const boost = { basic: "good", good: "frontier" };
  const tier = $("writer_default_tier").value;
  const target = boost[tier];
  const model = target ? $(`writer_tier_${target}`).value.trim() : "";
  hint.textContent = !$("writer_plan_boost").checked || !target
    ? "Всички стъпки ползват модела на избраното ниво."
    : `При ниво „${tier}“ библията и планът се пишат с ${model || target} (ниво „${target}“); останалото с ${$(`writer_tier_${tier}`).value.trim() || tier}.`;
}

async function applyHook() {
  const name = $("mt_name").value.trim();
  const picked = document.querySelector("input[name=hook-pick]:checked");
  const index = picked ? Number(picked.value) : 0;
  const data = await api(`/api/montage/${encodeURIComponent(name)}/hook/apply`, {
    method: "POST",
    body: JSON.stringify({ index }),
  });
  applyProject(data.project);
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `Hook variant ${index} prepended as s00-hook.`;
}

async function estimateFrames() {
  const project = await saveMontage();
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/frames/estimate`, {
    method: "POST",
    body: JSON.stringify({ animate: $("mt_animate").checked }),
  });
  state.montage.frames = data;
  $("mt_frames").disabled = false;
  const est = data.estimate || {};
  $("mt-frame-cost").textContent = est.known
    ? `Beat stills: $${est.amount_usd} for ${data.needed} unique image(s). Confirm to spend.`
    : `Beat stills: unknown SKU (${data.needed} stills). Confirm still required.`;
}

async function confirmFrames() {
  if (!state.montage.frames) {
    await estimateFrames();
  }
  const name = $("mt_name").value.trim();
  const data = await api(`/api/montage/${encodeURIComponent(name)}/frames`, {
    method: "POST",
    body: JSON.stringify({ confirm: true, animate: $("mt_animate").checked }),
  });
  applyProject(data.project);
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `Filled ${(data.filled || []).length} beat still(s).`;
}

async function runLint() {
  const project = await saveMontage();
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/review`, {
    method: "POST",
    body: JSON.stringify({ lint_only: true }),
  });
  const flags = (data.lint && data.lint.flags) || [];
  $("mt-review-cost").textContent = flags.length ? `${flags.length} lint flag(s)` : "Lint pass";
}

async function runReview() {
  const project = await saveMontage();
  const preview = await api(`/api/montage/${encodeURIComponent(project.name)}/review`, {
    method: "POST",
    body: JSON.stringify({ model: $("mt_vision_model").value || null, confirm: false }),
  });
  const est = preview.estimate || {};
  $("mt-review-cost").textContent = est.known
    ? `Match Review: $${est.amount_usd}. Confirm in the next click.`
    : "Match Review estimate unknown.";
  if (!window.confirm("Run paid vision Match Review? " + (est.known ? `About $${est.amount_usd}.` : "Cost unknown."))) {
    return;
  }
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/review`, {
    method: "POST",
    body: JSON.stringify({ model: $("mt_vision_model").value || null, confirm: true }),
  });
  applyProject(data.project);
  $("mt-ok").hidden = false;
  $("mt-ok").textContent = `${(data.reviews || []).length} beat(s) scored.`;
}

async function runPackaging() {
  const project = await saveMontage();
  const data = await api(`/api/montage/${encodeURIComponent(project.name)}/packaging`);
  const rows = (data.checks || []).map((c) => `${c.ok ? "pass" : "fail"} — ${c.label}`).join("<br>");
  $("mt-packaging").innerHTML = `<strong>${data.pass ? "Packaging pass" : "Packaging flags"}</strong><p>${rows}</p><p>Title: ${escapeHtml(data.title || "")}<br>First line: ${escapeHtml(data.first_line || "")}</p>`;
}

function wireMontage() {
  $("mt_engine").addEventListener("change", () => { fillVoices(); describeEngine(); });
  $("mt_save").addEventListener("click", () => saveMontage().catch(showMontageError));
  $("mt_split").addEventListener("click", () => splitMontage().catch(showMontageError));
  $("mt_load").addEventListener("click", () => loadSavedProject().catch(showMontageError));
  $("mt_narrate").addEventListener("click", () => enqueueMontage("/narrate").catch(showMontageError));
  $("mt_preview").addEventListener("click", () => enqueueMontage("/render", { preview: true }).catch(showMontageError));
  $("mt_final").addEventListener("click", () => enqueueMontage("/render", { preview: false }).catch(showMontageError));
  $("mt_shorts").addEventListener("click", () => enqueueMontage("/render", { shorts: true }).catch(showMontageError));
  $("mt_estimate").addEventListener("click", () => estimateAutofill().catch(showMontageError));
  $("mt_autofill").addEventListener("click", () => confirmAutofill().catch(showMontageError));
  $("mt_polish").addEventListener("click", () => runPolish().catch(showMontageError));
  $("mt_apply_polish").addEventListener("click", () => applyPolish().catch(showMontageError));
  $("mt_storyboard").addEventListener("click", () => runStoryboard().catch(showMontageError));
  $("mt_hook").addEventListener("click", () => runHook().catch(showMontageError));
  $("mt_apply_hook").addEventListener("click", () => applyHook().catch(showMontageError));
  $("mt_frames_est").addEventListener("click", () => estimateFrames().catch(showMontageError));
  $("mt_frames").addEventListener("click", () => confirmFrames().catch(showMontageError));
  $("mt_review_lint").addEventListener("click", () => runLint().catch(showMontageError));
  $("mt_review").addEventListener("click", () => runReview().catch(showMontageError));
  $("mt_packaging").addEventListener("click", () => runPackaging().catch(showMontageError));
}

function showMontageError(err) {
  $("mt-error").hidden = false;
  $("mt-error").textContent = err.message || String(err);
}

$("provider").addEventListener("change", () => loadModels(false));
$("model").addEventListener("change", applyModelCaps);
$("img_provider").addEventListener("change", () => loadImageModels(false));
$("img_model").addEventListener("change", applyImageCaps);
["duration", "resolution", "aspect_ratio", "size", "generate_audio", "prompt"].forEach((id) => {
  $(id).addEventListener("change", estimate);
  $(id).addEventListener("input", () => {
    clearTimeout(window.__est);
    window.__est = setTimeout(estimate, 400);
  });
});
["img_prompt", "img_n", "img_aspect", "img_size", "img_negative"].forEach((id) => {
  $(id).addEventListener("change", estimateImage);
  $(id).addEventListener("input", () => {
    clearTimeout(window.__estImg);
    window.__estImg = setTimeout(estimateImage, 400);
  });
});
$("refresh-models").addEventListener("click", () => loadModels(true));
$("img_refresh").addEventListener("click", () => loadImageModels(true));
$("generate-form").addEventListener("submit", submitJob);
$("image-form").addEventListener("submit", submitImage);
$("settings-form").addEventListener("submit", saveSettings);
$("refresh-catalog").addEventListener("click", refreshCatalog);
$("join_run").addEventListener("click", runJoin);
$("join_clear").addEventListener("click", () => {
  state.joinPick = [];
  renderJoinPanel();
  renderGallery();
});
$("key-form").addEventListener("submit", saveKey);
$("manual-model-form").addEventListener("submit", addManualModel);
$("character-form").addEventListener("submit", saveCharacter);
$("ch_singer").addEventListener("change", () => { $("ch_voice_row").hidden = !$("ch_singer").checked; });
$("style-form").addEventListener("submit", saveStyle);
$("gal_refresh").addEventListener("click", loadGallery);
$("gal_kind").addEventListener("change", loadGallery);
$("gal_tag").addEventListener("input", () => {
  clearTimeout(window.__gal);
  window.__gal = setTimeout(loadGallery, 300);
});
$("gal_upload").addEventListener("change", uploadGallery);
$("gal_project").addEventListener("change", loadGallery);
$("project-form").addEventListener("submit", createProject);
$("pj_refresh").addEventListener("click", () => loadProjects().catch((e) => alert(e.message)));
$("hero-picker-close").addEventListener("click", () => { $("hero-picker").hidden = true; });
wireFiles();
wireMontage();

(async function boot() {
  try {
    mountAssistButtons();
    mountCharacterGenerator();
    await loadConsistency();
    await loadProjects();  // the start page; model catalogues below can be slow
    await loadProviders();
    await loadModels(false);
    await loadImageModels(false);
    await loadSettings();
    await loadJobs();
    await loadGallery();
    await loadMontage();
  } catch (err) {
    $("form-error").hidden = false;
    $("form-error").textContent = err.message;
    $("pj-error").hidden = false;
    $("pj-error").textContent = `Грешка при зареждане: ${err.message}`;
  }
  setInterval(loadJobs, 2500);
})();

for (const id of ["writer_default_tier", "writer_plan_boost", "writer_tier_basic", "writer_tier_good", "writer_tier_frontier"]) {
  const el = document.getElementById(id);
  if (el) el.addEventListener(el.tagName === "INPUT" && el.type !== "checkbox" ? "input" : "change", updatePlanBoostHint);
}

// Modal monthly limit (shared with MeloForge): spent / limit in the top bar.
async function refreshModalMeter() {
  const chip = document.getElementById("modal_meter");
  if (!chip) return;
  try {
    const data = await (await fetch("/api/modal/budget")).json();
    chip.innerHTML = "Modal <b>$" + Number(data.spent_usd).toFixed(2) + "</b> / $" + Number(data.limit_usd).toFixed(0);
    chip.classList.toggle("over", data.remaining_usd < data.limit_usd * 0.1);
    chip.hidden = false;
  } catch (error) { /* the chip stays hidden */ }
}
refreshModalMeter();
setInterval(refreshModalMeter, 60000);
