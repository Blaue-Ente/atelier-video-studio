const state = {
  providers: [],
  models: [],
  jobs: [],
  settings: null,
  files: { first_frame: null, last_frame: null, style_refs: [] },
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
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => showTab(btn.dataset.tab));
});

function fillSelect(select, values, { allowEmpty = false, current } = {}) {
  const previous = current ?? select.value;
  select.innerHTML = "";
  if (allowEmpty) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "Model default";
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

async function loadProviders() {
  const data = await api("/api/providers");
  state.providers = data.providers || [];
  fillSelect($("provider"), state.providers.map((p) => p.id));
  $("provider").innerHTML = "";
  for (const provider of state.providers) {
    const opt = document.createElement("option");
    opt.value = provider.id;
    opt.textContent = provider.unverified ? `${provider.display_name} (unverified template)` : provider.display_name;
    $("provider").appendChild(opt);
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
      $("model-meta").textContent = "No models. Add an OpenRouter key, then refresh.";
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
    $("first_frame_name").textContent = file ? file.name : "None";
  });
  $("last_frame").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    state.files.last_frame = file ? await readFile(file) : null;
    $("last_frame_name").textContent = file ? file.name : "None";
  });
  $("style_refs").addEventListener("change", async (ev) => {
    const files = [...ev.target.files];
    state.files.style_refs = [];
    for (const file of files) state.files.style_refs.push(await readFile(file));
    $("style_refs_name").textContent = files.length ? `${files.length} image(s)` : "None";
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
  };
  const raw = $("provider_options").value.trim();
  if (raw) payload.provider_options = JSON.parse(raw);
  return payload;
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
        <div class="status ${job.status}">${job.status}</div>
        <h3>${escapeHtml(job.prompt || "(no prompt)")}</h3>
        <div class="meta">${escapeHtml(job.provider)} / ${escapeHtml(job.model)} · ${formatCost(job)} · ${escapeHtml(job.created_at)}</div>
        ${job.error_message ? `<p class="error">${escapeHtml(job.error_message)}</p>` : ""}
        ${job.filename ? `<p class="meta">${escapeHtml(job.filename)}</p>` : ""}
      </div>
      <div class="job-actions"></div>
    `;
    const actions = card.querySelector(".job-actions");
    if (job.has_video) {
      actions.append(actionButton("Preview", () => openPlayer(job)));
      actions.append(Object.assign(document.createElement("a"), {
        className: "ghost", href: `/api/jobs/${job.id}/download`, textContent: "Download",
      }));
      actions.append(actionButton("Open folder", () => api(`/api/jobs/${job.id}/open-folder`, { method: "POST" }).catch((e) => alert(e.message))));
    }
    if (["queued", "pending", "in_progress"].includes(job.status)) {
      actions.append(actionButton("Cancel", () => act(`/api/jobs/${job.id}/cancel`)));
    }
    if (["failed", "cancelled", "expired", "completed"].includes(job.status)) {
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
  $("player").src = `/api/jobs/${job.id}/video`;
  $("player-modal").hidden = false;
}
$("player-close").addEventListener("click", () => {
  $("player").pause();
  $("player").removeAttribute("src");
  $("player-modal").hidden = true;
});

async function loadJobs() {
  const data = await api("/api/jobs");
  state.jobs = data.jobs || [];
  renderJobs();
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
  const ids = new Set([...Object.keys(present), ...state.providers.map((p) => p.id), "openrouter"]);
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
["duration", "resolution", "aspect_ratio", "size", "generate_audio", "prompt"].forEach((id) => {
  $(id).addEventListener("change", estimate);
  $(id).addEventListener("input", () => {
    clearTimeout(window.__est);
    window.__est = setTimeout(estimate, 400);
  });
});
$("refresh-models").addEventListener("click", () => loadModels(true));
$("generate-form").addEventListener("submit", submitJob);
$("settings-form").addEventListener("submit", saveSettings);
$("key-form").addEventListener("submit", saveKey);
$("manual-model-form").addEventListener("submit", addManualModel);
wireFiles();

(async function boot() {
  try {
    await loadProviders();
    await loadModels(false);
    await loadSettings();
    await loadJobs();
  } catch (err) {
    $("form-error").hidden = false;
    $("form-error").textContent = err.message;
  }
  setInterval(loadJobs, 2500);
})();
