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
    opt.textContent = provider.unverified ? `${provider.display_name} (unverified template)` : provider.display_name;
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
      $("model-meta").textContent = "No models. Add an OpenRouter or Novita key, then refresh.";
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
    if (["failed", "cancelled", "expired", "completed"].includes(job.status) && job.kind !== "image") {
      actions.append(actionButton("Retry", () => act(`/api/jobs/${job.id}/retry`)));
    }
    list.appendChild(card);
  }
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
  if (asset.kind === "video") {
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
  if (filter) {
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
    actions.append(actionButton("Rename", () => renameAsset(asset)));
    actions.append(actionButton("Tag", () => tagAsset(asset)));
    actions.append(actionButton("Delete", () => deleteAsset(asset)));
    grid.appendChild(card);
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
    await api("/api/assets/upload", {
      method: "POST",
      body: JSON.stringify({ data_url, title: file.name, tags: ["upload"] }),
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
    const refs = (item.image_urls || []).map((url) => `<img src="${url}" alt="" />`).join("");
    card.innerHTML = `
      <h3>${escapeHtml(item.name)}</h3>
      <p class="meta">${escapeHtml(item.id)}${item.seed != null ? " · seed " + item.seed : ""}</p>
      <p>${escapeHtml(item.description || "")}</p>
      <div class="refs">${refs}</div>
      <div class="thumb-actions"></div>
    `;
    const actions = card.querySelector(".thumb-actions");
    actions.append(actionButton("Add photo", () => addEntityImage(kind, item.id)));
    actions.append(actionButton("Delete", () => deleteEntity(kind, item.id)));
    box.appendChild(card);
  }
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
    }),
  });
  $("character-form").reset();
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

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data;
  const s = data.settings;
  $("output_dir").value = s.output_dir || "";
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
    "novita",
  ]);
  box.innerHTML = "";
  for (const id of [...ids].sort()) {
    const row = document.createElement("div");
    row.className = "key-row";
    row.innerHTML = `<span>${escapeHtml(id)}</span><span>${present[id] ? escapeHtml(masked[id] or "set") : "not set"}</span>`;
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
      per_job_spend_cap_usd: num("per_job_spend_cap_usd"),
      daily_spend_cap_usd: num("daily_spend_cap_usd"),
      poll_interval_seconds: Number($("poll_interval_seconds").value),
      poll_max_interval_seconds: Number($("poll_max_interval_seconds").value),
      job_timeout_seconds: Number($("job_timeout_seconds").value),
      block_unknown_cost_when_capped: $("block_unknown_cost_when_capped").checked,
    }),
  });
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
$("key-form").addEventListener("submit", saveKey);
$("manual-model-form").addEventListener("submit", addManualModel);
$("character-form").addEventListener("submit", saveCharacter);
$("style-form").addEventListener("submit", saveStyle);
$("gal_refresh").addEventListener("click", loadGallery);
$("gal_kind").addEventListener("change", loadGallery);
$("gal_tag").addEventListener("input", () => {
  clearTimeout(window.__gal);
  window.__gal = setTimeout(loadGallery, 300);
});
$("gal_upload").addEventListener("change", uploadGallery);
wireFiles();

(async function boot() {
  try {
    await loadProviders();
    await loadConsistency();
    await loadModels(false);
    await loadImageModels(false);
    await loadSettings();
    await loadJobs();
    await loadGallery();
  } catch (err) {
    $("form-error").hidden = false;
    $("form-error").textContent = err.message;
  }
  setInterval(loadJobs, 2500);
})();
