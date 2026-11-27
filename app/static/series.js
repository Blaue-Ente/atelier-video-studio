/* ---------- Сценарий: whole series written from one idea (bible → outline → pilot → episodes → Montage) ---------- */
/* Uses api(), $(), escapeHtml(), openProject() from app.js. */

const sr = {
  formats: [],
  characters: [],
  styles: [],
  list: [],
  current: null, // slug
  data: null, // GET /api/series/{slug}
  step: "bible",
  poll: null,
  editing: {}, // which blocks are in edit mode
};

const SR_STEPS = [
  ["refs", "0 Референции"],
  ["bible", "1 Библия"],
  ["outline", "2 План"],
  ["pilot", "3 Пилот"],
  ["episodes", "4 Епизоди"],
  ["montage", "5 Към монтаж"],
];

const SR_MODES = { serial: "сериал", episodic: "отделни случки" };
const SR_TIERS = { basic: "Базов", good: "Добър", frontier: "Фронтиър", local: "Локален", custom: "Свой модел" };
const SR_PILOT = { none: "няма", pending: "чака одобрение", approved: "одобрен", rejected: "върнат с бележки" };
const SR_CHECKS = {
  length_ok: "дължината е извън ±20% от целта",
  no_greeting: "има поздрав в началото",
  no_empty_scene: "има празна сцена",
  has_ending: "липсва кука в края",
};

const srEsc = (value) => escapeHtml(value == null ? "" : String(value));

async function loadSeries() {
  try {
    const [formats, list, chars, styles] = await Promise.all([
      api("/api/writing-formats"),
      api("/api/series"),
      api("/api/characters"),
      api("/api/styles"),
    ]);
    sr.formats = formats.formats || [];
    sr.list = list.series || [];
    sr.characters = chars.characters || [];
    sr.styles = styles.styles || [];
  } catch (err) {
    $("sr-error").textContent = err.message;
    $("sr-error").hidden = false;
    return;
  }
  fillSeriesForm();
  renderSeriesList();
  if (sr.current) await openSeries(sr.current, { keepStep: true });
}

function fillSeriesForm() {
  const select = $("sr_format");
  const chosen = select.value;
  select.innerHTML = sr.formats
    .map((f) => `<option value="${srEsc(f.id)}">${srEsc(f.name)}</option>`)
    .join("");
  if (chosen && sr.formats.some((f) => f.id === chosen)) select.value = chosen;
  else if (sr.formats.length) applyFormatDefaults();
  describeFormat();
  const style = $("sr_style");
  const chosenStyle = style.value;
  style.innerHTML =
    `<option value="">Без фиксиран стил</option>` +
    sr.styles.map((s) => `<option value="${srEsc(s.id)}">${srEsc(s.name)}</option>`).join("");
  style.value = chosenStyle;
  const cast = $("sr_cast");
  const ticked = new Set([...cast.querySelectorAll("input:checked")].map((i) => i.value));
  cast.innerHTML = sr.characters.length
    ? sr.characters
        .map(
          (c) => `<label class="check sr-cast-item"><input type="checkbox" value="${srEsc(c.id)}" ${
            ticked.has(c.id) ? "checked" : ""
          } /><span>${srEsc(c.name)}</span></label>`
        )
        .join("")
    : `<p class="hint">Няма герои в каталога. Опиши героите в полето по-долу или ги създай в „Герои и стилове“.</p>`;
  const settings = state.settings?.settings || {};
  const tierSelect = $("sr_tier");
  if (!tierSelect.dataset.touched) tierSelect.value = settings.writer_default_tier || "good";
  for (const option of tierSelect.options) {
    const model = (settings.writer_tiers || {})[option.value];
    option.textContent = model ? `${SR_TIERS[option.value]} — ${model}` : SR_TIERS[option.value];
  }
  applyTierChoice();
}

function applyTierChoice() {
  $("sr_model_wrap").hidden = $("sr_tier").value !== "custom";
}

function currentFormat() {
  return sr.formats.find((f) => f.id === $("sr_format").value);
}

function describeFormat() {
  const f = currentFormat();
  $("sr_format_desc").textContent = f
    ? `${f.description} Обикновено ${f.minutes.min}–${f.minutes.max} мин, ${SR_MODES[f.default_mode]}.`
    : "";
}

function applyFormatDefaults() {
  const f = currentFormat();
  if (!f) return;
  $("sr_mode").value = f.default_mode;
  $("sr_minutes").value = f.minutes.default;
}

function renderSeriesList() {
  const box = $("series-list");
  $("series-empty").hidden = sr.list.length > 0;
  box.innerHTML = sr.list
    .map((s) => {
      const state = s.progress?.state || "idle";
      const badge = state === "running" ? "пише се…" : state === "error" ? "грешка" : state === "interrupted" ? "прекъснато" : "";
      return `<button type="button" class="series-item ${s.slug === sr.current ? "is-active" : ""}" data-slug="${srEsc(s.slug)}">
        <strong>${srEsc(s.title)}</strong>
        <span class="meta">${srEsc(SR_MODES[s.mode] || s.mode)} · ${s.episode_count} × ${s.episode_minutes} мин${badge ? " · " + badge : ""}</span>
      </button>`;
    })
    .join("");
  box.querySelectorAll(".series-item").forEach((btn) =>
    btn.addEventListener("click", () => openSeries(btn.dataset.slug))
  );
}

async function createSeries(ev) {
  ev.preventDefault();
  $("sr-error").hidden = true;
  const payload = {
    title: $("sr_title").value.trim(),
    idea: $("sr_idea").value.trim(),
    format_id: $("sr_format").value,
    mode: $("sr_mode").value,
    episode_count: Number($("sr_episodes").value || 6),
    episode_minutes: Number($("sr_minutes").value || 5),
    language: $("sr_language").value.trim() || "English",
    cast: [...$("sr_cast").querySelectorAll("input:checked")].map((i) => i.value),
    extra_cast: $("sr_extra_cast").value.trim(),
    style_id: $("sr_style").value || null,
    aspect: $("sr_aspect").value,
    writer_tier: $("sr_tier").value,
  };
  if (payload.writer_tier === "custom") {
    payload.writer_model = $("sr_model").value.trim();
    if (!payload.writer_model) {
      $("sr-error").textContent = "Въведи модел или избери ниво.";
      $("sr-error").hidden = false;
      return;
    }
  }
  try {
    const res = await api("/api/series", { method: "POST", body: JSON.stringify(payload) });
    sr.current = res.series.slug;
    sr.step = "bible";
    $("series-form").reset();
    await loadSeries();
  } catch (err) {
    $("sr-error").textContent = err.message;
    $("sr-error").hidden = false;
  }
}

async function openSeries(slug, { keepStep = false } = {}) {
  if (slug !== sr.current) sr.editing = {};
  sr.current = slug;
  if (!keepStep) sr.step = "bible";
  try {
    sr.data = await api(`/api/series/${encodeURIComponent(slug)}`);
  } catch (err) {
    if (err.status === 404) {
      sr.current = null;
      sr.data = null;
      $("series-detail").hidden = true;
      return;
    }
    throw err;
  }
  renderSeriesList();
  renderSeriesDetail();
  schedulePoll();
}

function schedulePoll() {
  const running = sr.data?.series?.progress?.state === "running";
  if (running && !sr.poll) {
    sr.poll = setInterval(async () => {
      if (!sr.current) return;
      try {
        sr.data = await api(`/api/series/${encodeURIComponent(sr.current)}`);
      } catch {
        return;
      }
      const finished = sr.data.series.progress.state !== "running";
      if (finished) {
        clearInterval(sr.poll);
        sr.poll = null;
        const list = await api("/api/series");
        sr.list = list.series || [];
        renderSeriesList();
      }
      // Never rebuild the panel under the user's hands: a long local run is when they read and edit.
      if (detailBusy()) {
        renderProgressSlot(finished);
        sr.stale = true;
      } else {
        renderSeriesDetail();
      }
    }, 2000);
  }
  if (!running && sr.poll) {
    clearInterval(sr.poll);
    sr.poll = null;
  }
}

function isRunning() {
  return sr.data?.series?.progress?.state === "running";
}

/** True while the user is typing in the detail panel or has unsaved text there. */
function detailBusy() {
  const box = $("series-detail");
  if (!box || box.hidden) return false;
  const fields = [...box.querySelectorAll("textarea, input[type=text], input:not([type])")];
  return fields.some((el) => el === document.activeElement || el.value !== el.defaultValue);
}

function srProgressHtml(p, { finishedWhileEditing = false } = {}) {
  if (finishedWhileEditing) {
    return `<p class="warn">${srEsc(p.message || "Готово")}. Новите части се показват след <button type="button" class="ghost" data-act="refresh">Опресни</button> (незапазеният текст ще се изгуби).</p>`;
  }
  if (p.state === "running") {
    const pct = p.total ? Math.round((100 * p.done) / p.total) : 0;
    const left = p.total && p.done ? etaText(`series-${sr.current}-${p.stage || ""}`, pct) : "";
    return `<div class="sr-progress"><div class="sr-bar"><i style="width:${p.total ? pct : 8}%"></i></div><span>${srEsc(p.message || "Пиша…")}${p.total ? ` (${p.done} от ${p.total}${srEsc(left)})` : ""}</span></div>`;
  }
  if (p.state === "error") {
    return `<p class="error">Спря с грешка: ${srEsc(p.message)} Готовите части са запазени. Ако моделът е слаб, смени го от „Настройки“. <button type="button" class="ghost" data-act="resume">Продължи</button></p>`;
  }
  if (p.state === "interrupted") {
    return `<p class="warn">${srEsc(p.message)} <button type="button" class="ghost" data-act="resume">Продължи</button></p>`;
  }
  return "";
}

function bindProgressSlot(slot) {
  // Resume re-sends the request that stopped; the server skips what is already written.
  slot.querySelectorAll('[data-act="resume"]').forEach((btn) =>
    btn.addEventListener("click", () => generate("all", { resume: true }))
  );
  slot.querySelector('[data-act="refresh"]')?.addEventListener("click", () => {
    sr.stale = false;
    renderSeriesDetail();
  });
}

function renderProgressSlot(finished) {
  const slot = $("sr-progress-slot");
  if (!slot) return;
  slot.innerHTML = srProgressHtml(sr.data.series.progress || {}, { finishedWhileEditing: finished });
  bindProgressSlot(slot);
}

async function generate(stage, extra = {}) {
  try {
    await api(`/api/series/${encodeURIComponent(sr.current)}/generate`, {
      method: "POST",
      body: JSON.stringify({ stage, ...extra }),
    });
  } catch (err) {
    alert(err.message);
  }
  await openSeries(sr.current, { keepStep: true });
}

async function srPut(path, body) {
  try {
    sr.data = await api(`/api/series/${encodeURIComponent(sr.current)}${path}`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
    return true;
  } catch (err) {
    alert(err.message);
    return false;
  }
}

async function recreateInMontage(body, label) {
  if (!confirm(`Да създам ли „${label}“ наново в Монтаж от сценария?\n\nСегашният проект се изтрива: сториборд, кадри, глас и монтаж. Това не може да се върне.`)) return null;
  const url = `/api/series/${encodeURIComponent(sr.current)}/export`;
  try {
    const res = await api(url, { method: "POST", body: JSON.stringify({ ...body, overwrite: true }) });
    return res.project;
  } catch (err) {
    alert(err.message);
    return null;
  }
}

async function exportToMontage(body) {
  const url = `/api/series/${encodeURIComponent(sr.current)}/export`;
  try {
    const res = await api(url, { method: "POST", body: JSON.stringify(body) });
    return res.project;
  } catch (err) {
    if (err.status === 409) {
      // The episode is already in Montage: open that project, never replace it silently.
      const name = body.target === "pilot" ? `${sr.current}-pilot` : `${sr.current}-e${String(body.number).padStart(2, "0")}`;
      return name;
    }
    if (err.status !== 409) alert(err.message);
    return null;
  }
}

/* ---------- detail rendering ---------- */

function renderSeriesDetail() {
  const box = $("series-detail");
  const d = sr.data;
  if (!d) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const s = d.series;
  const p = s.progress || {};
  const fmt = sr.formats.find((f) => f.id === s.format_id);
  const done = {
    bible: !!d.bible,
    outline: !!d.outline,
    pilot: !!d.pilot?.script,
    episodes: d.episodes.length > 0 && d.episodes.every((e) => e.written),
    montage: false,
  };
  sr.stale = false;
  box.innerHTML = `
    <div class="queue-head">
      <div>
        <h2>${srEsc(s.title)}</h2>
        <p class="meta">${srEsc(SR_MODES[s.mode])} · ${srEsc(fmt ? fmt.name : s.format_id)} · ${s.episode_count} × ${s.episode_minutes} мин · ${srEsc(s.language)} · ${srEsc(SR_TIERS[s.writer_tier] || s.writer_tier)} <code>${srEsc(d.models?.write || s.writer_model)}</code>${
          d.models && d.models.plan !== d.models.write ? ` (библия и план: <code>${srEsc(d.models.plan)}</code>)` : ""
        }</p>
      </div>
      <div class="inline">
        <button type="button" class="primary" data-act="all" ${isRunning() ? "disabled" : ""}>Напиши всичко</button>
        <button type="button" class="ghost" data-act="settings" ${isRunning() ? "disabled" : ""}>Настройки</button>
        <button type="button" class="ghost" data-act="delete" ${isRunning() ? "disabled" : ""}>Изтрий</button>
      </div>
    </div>
    ${sr.settingsOpen && !isRunning() ? seriesSettingsHtml(s) : ""}
    <div id="sr-progress-slot">${srProgressHtml(p)}</div>
    <nav class="sr-steps">${SR_STEPS.map(
      ([id, label]) =>
        `<button type="button" class="sr-step ${sr.step === id ? "is-active" : ""} ${done[id] ? "is-done" : ""}" data-step="${id}">${label}${done[id] ? " ✓" : ""}</button>`
    ).join("")}</nav>
    <div id="sr-step-body"></div>`;
  box.querySelectorAll("[data-step]").forEach((btn) =>
    btn.addEventListener("click", () => {
      sr.step = btn.dataset.step;
      renderSeriesDetail();
    })
  );
  box.querySelector('[data-act="all"]')?.addEventListener("click", () => generate("all"));
  bindProgressSlot($("sr-progress-slot"));
  box.querySelector('[data-act="settings"]')?.addEventListener("click", () => {
    sr.settingsOpen = !sr.settingsOpen;
    renderSeriesDetail();
  });
  if (sr.settingsOpen && !isRunning()) bindSeriesSettings(box, s);
  box.querySelector('[data-act="delete"]')?.addEventListener("click", deleteSeries);
  const body = $("sr-step-body");
  ({ refs: renderReferences, bible: renderBible, outline: renderOutline, pilot: renderPilot, episodes: renderEpisodes, montage: renderMontageStep })[sr.step](body);
}

function seriesSettingsHtml(s) {
  const notes = (s.feedback || [])
    .map(
      (note, i) => `<li><span>${srEsc(note)}</span> <button type="button" class="ghost" data-note="${i}" title="Махни бележката">✕</button></li>`
    )
    .join("");
  return `<div class="panel sr-settings">
    <div class="row">
      <label>Ниво
        <select id="sr-set-tier">${Object.entries(SR_TIERS)
          .map(([id, name]) => `<option value="${id}" ${s.writer_tier === id ? "selected" : ""}>${srEsc(name)}</option>`)
          .join("")}</select>
      </label>
      <label id="sr-set-model-wrap" ${s.writer_tier === "custom" ? "" : "hidden"}>Модел <input type="text" id="sr-set-model" list="model-catalog-list" value="${srEsc(s.writer_model)}" placeholder="vendor/model или ollama:модел" /></label>
      <label>Език <input type="text" id="sr-set-language" value="${srEsc(s.language)}" /></label>
      <label>Кадър
        <select id="sr-set-aspect">
          <option value="16:9" ${s.aspect === "16:9" ? "selected" : ""}>16:9 (YouTube)</option>
          <option value="9:16" ${s.aspect === "9:16" ? "selected" : ""}>9:16 (Shorts)</option>
        </select>
      </label>
    </div>
    <p class="meta">Бележки към сценариста (важат за всеки следващ текст):</p>
    ${notes ? `<ul class="sr-notes">${notes}</ul>` : `<p class="hint">Няма бележки.</p>`}
    <div class="inline">
      <button type="button" class="primary" data-act="settings-save">Запази</button>
      <button type="button" class="ghost" data-act="settings-cancel">Откажи</button>
    </div>
  </div>`;
}

function bindSeriesSettings(box, s) {
  let feedback = [...(s.feedback || [])];
  box.querySelectorAll("[data-note]").forEach((btn) =>
    btn.addEventListener("click", () => {
      feedback = feedback.filter((_, i) => i !== Number(btn.dataset.note));
      btn.closest("li").remove();
    })
  );
  box.querySelector('[data-act="settings-cancel"]')?.addEventListener("click", () => {
    sr.settingsOpen = false;
    renderSeriesDetail();
  });
  $("sr-set-tier")?.addEventListener("change", () => {
    $("sr-set-model-wrap").hidden = $("sr-set-tier").value !== "custom";
  });
  box.querySelector('[data-act="settings-save"]')?.addEventListener("click", async () => {
    const tier = $("sr-set-tier").value;
    const model = $("sr-set-model").value.trim();
    if (tier === "custom" && !model) {
      alert("Въведи модел.");
      return;
    }
    const ok = await srPut("", {
      writer_tier: tier,
      ...(tier === "custom" ? { writer_model: model } : {}),
      language: $("sr-set-language").value.trim() || "English",
      aspect: $("sr-set-aspect").value,
      feedback,
    });
    if (ok) {
      sr.settingsOpen = false;
      renderSeriesDetail();
    }
  });
}

async function deleteSeries() {
  if (!confirm(`Да изтрия ли серията „${sr.data.series.title}“ със всички сценарии? Проектите в Монтаж остават.`)) return;
  try {
    await api(`/api/series/${encodeURIComponent(sr.current)}`, { method: "DELETE" });
  } catch (err) {
    alert(err.message);
    return;
  }
  sr.current = null;
  sr.data = null;
  $("series-detail").hidden = true;
  await loadSeries();
}

function list(items) {
  return items && items.length ? `<ul>${items.map((i) => `<li>${srEsc(i)}</li>`).join("")}</ul>` : "";
}

/* A stage shown as text, with a JSON/YAML editor behind "Редактирай". */
function stageBlock(body, key, value, readable, regenerateLabel) {
  const editing = !!sr.editing[key];
  const running = isRunning();
  if (!value) {
    body.innerHTML = `<p class="hint">${key === "bible" ? "Библията описва света, тона и героите. Всичко по-нататък стъпва на нея." : "Планът разпределя историята по епизоди."}</p>
      <button type="button" class="primary" data-act="gen" ${running ? "disabled" : ""}>${regenerateLabel}</button>`;
    body.querySelector('[data-act="gen"]').addEventListener("click", () => generate(key));
    return;
  }
  body.innerHTML = `
    <div class="inline sr-actions">
      <button type="button" class="ghost" data-act="gen" ${running ? "disabled" : ""}>Генерирай отново</button>
      <button type="button" class="ghost" data-act="edit">${editing ? "Откажи" : "Редактирай"}</button>
    </div>
    ${
      editing
        ? `<p class="hint">Редактирай като JSON или YAML. При грешка нищо не се записва.</p>
           <textarea id="sr-edit-${key}" rows="22" class="mono">${srEsc(JSON.stringify(value, null, 2))}</textarea>
           <button type="button" class="primary" data-act="save">Запази</button>`
        : readable
    }`;
  body.querySelector('[data-act="gen"]').addEventListener("click", () => {
    if (confirm("Да генерирам ли отново? Сегашният текст на този етап ще бъде заменен.")) generate(key);
  });
  body.querySelector('[data-act="edit"]').addEventListener("click", () => {
    sr.editing[key] = !editing;
    renderSeriesDetail();
  });
  body.querySelector('[data-act="save"]')?.addEventListener("click", async () => {
    if (await srPut("", { [key]: $(`sr-edit-${key}`).value })) {
      sr.editing[key] = false;
      renderSeriesDetail();
    }
  });
}

function renderBible(body) {
  const b = sr.data.bible;
  const readable = b
    ? `<div class="sr-read">
        <p><strong>${srEsc(b.logline)}</strong></p>
        ${b.world ? `<p><em>Свят:</em> ${srEsc(b.world)}</p>` : ""}
        ${b.tone ? `<p><em>Тон:</em> ${srEsc(b.tone)}</p>` : ""}
        ${b.rules?.length ? `<p><em>Никога не се случва:</em></p>${list(b.rules)}` : ""}
        <h3>Герои</h3>
        ${(b.characters || [])
          .map(
            (c) => `<div class="sr-char"><strong>${srEsc(c.name)}</strong>${c.character_id ? ' <span class="status">от каталога</span>' : ""} — ${srEsc(c.role)}
              <p class="meta">${[c.want && "иска: " + c.want, c.need && "нужда: " + c.need, c.flaw && "недостатък: " + c.flaw].filter(Boolean).map(srEsc).join(" · ")}</p>
              ${c.voice ? `<p class="meta">говори: ${srEsc(c.voice)}</p>` : ""}
              ${c.never?.length ? `<p class="meta">никога: ${c.never.map(srEsc).join("; ")}</p>` : ""}</div>`
          )
          .join("")}
        ${b.running_gags?.length ? `<h3>Повтарящи се шеги</h3>${list(b.running_gags)}` : ""}
      </div>`
    : "";
  stageBlock(body, "bible", b, readable, "Напиши библията");
}

function renderOutline(body) {
  const o = sr.data.outline;
  const readable = o
    ? `<div class="sr-read">
        ${o.season_arc ? `<p><em>Арка на сезона:</em> ${srEsc(o.season_arc)}</p>` : ""}
        ${(o.episodes || [])
          .map(
            (e) => `<div class="sr-ep"><strong>${e.number}. ${srEsc(e.title)}</strong>${e.act ? ` <span class="status">${srEsc(e.act)}</span>` : ""}
              <p>${srEsc(e.logline)}</p>
              ${e.ending ? `<p class="meta">край: ${srEsc(e.ending)}</p>` : ""}</div>`
          )
          .join("")}
      </div>`
    : "";
  if (!sr.data.bible) {
    body.innerHTML = `<p class="hint">Първо напиши библията.</p>`;
    return;
  }
  stageBlock(body, "outline", o, readable, "Напиши плана на сезона");
}

function renderPilot(body) {
  const d = sr.data;
  const pilot = d.pilot || {};
  const running = isRunning();
  if (!d.outline) {
    body.innerHTML = `<p class="hint">Първо напиши библията и плана.</p>`;
    return;
  }
  const feedback = d.series.feedback || [];
  body.innerHTML = `
    <p class="hint">Едноминутен спот за проба на стила. Направи го в Монтаж, виж го и го одобри или го върни с бележки. Бележките влизат във всичко, което се пише след това.</p>
    <p>Статус: <span class="status">${srEsc(SR_PILOT[pilot.status] || pilot.status)}</span>${pilot.notes ? ` · ${srEsc(pilot.notes)}` : ""}</p>
    ${
      pilot.script
        ? `<textarea id="sr-pilot" rows="14">${srEsc(pilot.script)}</textarea>
           <div class="inline sr-actions">
             <button type="button" class="ghost" data-act="save">Запази текста</button>
             <button type="button" class="ghost" data-act="gen" ${running ? "disabled" : ""}>Генерирай отново</button>
             <button type="button" class="primary" data-act="export">${d.pilot?.project ? "Отвори пилота в Монтаж" : "Пилот към Монтаж"}</button>
           </div>
           <div class="sr-review">
             <button type="button" class="primary" data-act="approve">Одобри</button>
             <textarea id="sr-notes" rows="2" placeholder="Какво да се промени: тон, темпо, герои, шеги…"></textarea>
             <button type="button" class="ghost" data-act="reject">Върни с бележки</button>
           </div>`
        : `<button type="button" class="primary" data-act="gen" ${running ? "disabled" : ""}>Напиши пилота</button>`
    }
    ${feedback.length ? `<h3>Бележки на продуцента</h3>${list(feedback)}` : ""}`;
  body.querySelector('[data-act="gen"]')?.addEventListener("click", () => generate("pilot"));
  body.querySelector('[data-act="save"]')?.addEventListener("click", async () => {
    if (await srPut("/pilot", { script: $("sr-pilot").value })) renderSeriesDetail();
  });
  body.querySelector('[data-act="export"]')?.addEventListener("click", async () => {
    const project = d.pilot?.project || (await exportToMontage({ target: "pilot" }));
    if (project) openProject(project);
  });
  const review = async (approved) => {
    const notes = $("sr-notes").value.trim();
    if (!approved && !notes) {
      alert("Напиши какво да се промени.");
      return;
    }
    await api(`/api/series/${encodeURIComponent(sr.current)}/pilot/review`, {
      method: "POST",
      body: JSON.stringify({ approved, notes }),
    });
    await openSeries(sr.current, { keepStep: true });
  };
  body.querySelector('[data-act="approve"]')?.addEventListener("click", () => review(true));
  body.querySelector('[data-act="reject"]')?.addEventListener("click", () => review(false));
}

function checkWarnings(checks) {
  return Object.entries(SR_CHECKS)
    .filter(([key]) => checks && checks[key] === false)
    .map(([, label]) => label);
}

function renderEpisodes(body) {
  const d = sr.data;
  const running = isRunning();
  if (!d.outline) {
    body.innerHTML = `<p class="hint">Първо напиши библията и плана.</p>`;
    return;
  }
  const pilotWarn =
    d.pilot?.status !== "approved"
      ? `<p class="warn">Пилотът още не е одобрен. Можеш да продължиш, но е по-евтино първо да одобриш стила.</p>`
      : "";
  body.innerHTML = `${pilotWarn}
    <div class="inline sr-actions">
      <button type="button" class="primary" data-act="all-eps" ${running ? "disabled" : ""}>Напиши липсващите епизоди</button>
    </div>
    <div class="sr-episodes">${d.episodes
      .map((e) => {
        const warnings = checkWarnings(e.checks);
        const open = !!sr.editing["ep" + e.number];
        return `<div class="sr-episode" data-n="${e.number}">
          <div class="queue-head">
            <div><strong>e${String(e.number).padStart(2, "0")} · ${srEsc(e.title)}</strong>
              <span class="meta">${e.written ? `${e.words} думи · ~${Math.round(e.seconds || 0)} s` : "не е написан"}${e.edited ? " · редактиран на ръка" : ""}</span>
              ${warnings.length ? `<p class="warn">${warnings.map(srEsc).join(" · ")}</p>` : ""}
            </div>
            <div class="inline">
              ${e.written ? `<button type="button" class="ghost" data-act="open">${open ? "Скрий" : "Отвори"}</button>` : ""}
              <button type="button" class="ghost" data-act="regen" ${running ? "disabled" : ""}>${e.written ? "Генерирай отново" : "Напиши"}</button>
              ${e.written && e.project ? `<button type="button" class="primary" data-act="open-project">Отвори в Монтаж</button>
                <button type="button" class="ghost" data-act="recreate" title="Изтрива сегашния проект">Създай наново</button>` : ""}
              ${e.written && !e.project ? `<button type="button" class="ghost" data-act="export">Създай проект в Монтаж</button>` : ""}
            </div>
          </div>
          ${
            open
              ? `<textarea rows="18" data-role="script">${srEsc(e.script)}</textarea>
                 <button type="button" class="primary" data-act="save">Запази</button>`
              : ""
          }
        </div>`;
      })
      .join("")}</div>`;
  body.querySelector('[data-act="all-eps"]').addEventListener("click", () => generate("episodes"));
  body.querySelectorAll(".sr-episode").forEach((row) => {
    const n = Number(row.dataset.n);
    const episode = d.episodes.find((e) => e.number === n);
    row.querySelector('[data-act="open"]')?.addEventListener("click", () => {
      sr.editing["ep" + n] = !sr.editing["ep" + n];
      renderSeriesDetail();
    });
    row.querySelector('[data-act="regen"]').addEventListener("click", () => {
      if (episode.written && !confirm(episode.edited ? "Епизодът е редактиран на ръка. Да го напиша ли отново и да загубя промените?" : "Да напиша ли епизода отново?")) return;
      generate("episodes", { episodes: [n], regenerate: episode.written });
    });
    row.querySelector('[data-act="save"]')?.addEventListener("click", async () => {
      if (await srPut(`/episodes/${n}`, { script: row.querySelector('[data-role="script"]').value })) renderSeriesDetail();
    });
    row.querySelector('[data-act="export"]')?.addEventListener("click", async () => {
      const project = await exportToMontage({ target: "episode", number: n });
      if (project) openProject(project);
    });
    row.querySelector('[data-act="open-project"]')?.addEventListener("click", () => openProject(episode.project));
    row.querySelector('[data-act="recreate"]')?.addEventListener("click", async () => {
      const project = await recreateInMontage({ target: "episode", number: n }, `e${String(n).padStart(2, "0")} · ${episode.title}`);
      if (project) openProject(project);
    });
  });
}

function renderMontageStep(body) {
  const d = sr.data;
  const written = d.episodes.filter((e) => e.written);
  body.innerHTML = `
    <p class="hint">Всеки епизод става проект в Монтаж със сцените, стила на серията и заключения главен герой. Там продължаваш както досега: сториборд, кадри, глас, рендер. Кадрите и видеото винаги искат потвърждение за разхода.</p>
    ${
      written.length
        ? `<div class="sr-episodes">${written
            .map(
              (e) => `<div class="queue-head sr-episode"><span>e${String(e.number).padStart(2, "0")} · ${srEsc(e.title)}
                ${e.project ? `<small class="meta">вече е в Монтаж</small>` : ""}</span>
                <button type="button" class="${e.project ? "primary" : "ghost"}" data-n="${e.number}">${e.project ? "Отвори в Монтаж" : "Създай проект и отвори"}</button></div>`
            )
            .join("")}</div>`
        : `<p class="hint">Още няма написани епизоди.</p>`
    }`;
  body.querySelectorAll("button[data-n]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const episode = d.episodes.find((e) => e.number === Number(btn.dataset.n));
      const project = episode && episode.project ? episode.project
        : await exportToMontage({ target: "episode", number: Number(btn.dataset.n) });
      if (project) openProject(project);
    })
  );
}

async function renderReferences(body) {
  body.innerHTML = `<p class="hint">Зареждам…</p>`;
  let r;
  try {
    r = await api(`/api/series/${encodeURIComponent(sr.current)}/references`);
  } catch (err) {
    body.innerHTML = `<p class="error">${srEsc(err.message)}</p>`;
    return;
  }
  const missing = Object.entries(r.tools || {}).filter(([, ok]) => !ok).map(([name]) => name);
  const s = r.style;
  body.innerHTML = `
    <p class="hint">Видеа или канали, на които сериалът да прилича. Копира се стилът (кука, структура, темпо, глас), не съдържанието. Пусни видео файлове в папката или добави линк, после „Анализирай“.</p>
    <p class="meta">Папка: <code>${srEsc(r.folder)}</code></p>
    ${missing.length ? `<p class="warn">Липсва: ${missing.map(srEsc).join(", ")}. Без yt-dlp линковете не се четат, без faster-whisper видеата нямат текст.</p>` : ""}
    <div class="inline sr-ref-add">
      <input type="text" id="sr-ref-source" placeholder="https://www.youtube.com/@канал или линк към видео" />
      <input type="text" id="sr-ref-notes" placeholder="Какво ти харесва (по желание)" />
      <button type="button" class="ghost" data-act="ref-add">Добави</button>
    </div>
    ${r.items.length
      ? `<div class="sr-episodes">${r.items
          .map((i) => {
            const m = i.analysis?.metrics || {};
            const facts = i.analysis
              ? [i.analysis.title, m.duration_seconds && `${m.duration_seconds} s`, m.words_per_minute && `${m.words_per_minute} думи/мин`, m.avg_shot_seconds && `кадър ~${m.avg_shot_seconds} s`]
                  .filter(Boolean).map(srEsc).join(" · ")
              : "още не е анализирано";
            const warn = (i.analysis?.warnings || []).map((w) => `<p class="warn">${srEsc(w)}</p>`).join("");
            return `<div class="sr-episode"><div class="queue-head"><span>${i.kind === "link" ? "🔗" : "🎞"} ${srEsc(i.source)}</span>
              <button type="button" class="ghost" data-ref-del="${srEsc(i.id)}">Махни</button></div>
              <p class="meta">${facts}</p>${warn}
              <input type="text" data-ref-notes="${srEsc(i.id)}" value="${srEsc(i.notes)}" placeholder="Какво ти харесва" /></div>`;
          })
          .join("")}</div>`
      : `<p class="hint">Още няма референции.</p>`}
    <div class="inline">
      <button type="button" class="primary" data-act="ref-analyze" ${!r.items.length || isRunning() ? "disabled" : ""}>Анализирай</button>
    </div>
    ${s ? `<div class="sr-read"><h3>Стил, който сценаристът следва</h3><p>${srEsc(s.summary)}</p>
      ${[["Кука", s.hook], ["Структура", s.structure], ["Темпо", s.pacing], ["Глас", s.voice], ["Картина", s.visuals]]
        .filter(([, v]) => v).map(([k, v]) => `<p><em>${k}:</em> ${srEsc(v)}</p>`).join("")}
      ${s.do?.length ? `<p><em>Да:</em></p>${list(s.do)}` : ""}${s.dont?.length ? `<p><em>Не:</em></p>${list(s.dont)}` : ""}</div>` : ""}`;
  const base = `/api/series/${encodeURIComponent(sr.current)}/references`;
  body.querySelector('[data-act="ref-add"]').addEventListener("click", async () => {
    const source = $("sr-ref-source").value.trim();
    if (!source) return;
    try {
      await api(base, { method: "POST", body: JSON.stringify({ source, notes: $("sr-ref-notes").value.trim() }) });
    } catch (err) {
      alert(err.message);
    }
    renderReferences(body);
  });
  body.querySelectorAll("[data-ref-del]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      await api(`${base}/${encodeURIComponent(btn.dataset.refDel)}`, { method: "DELETE" }).catch((err) => alert(err.message));
      renderReferences(body);
    })
  );
  body.querySelectorAll("[data-ref-notes]").forEach((input) =>
    input.addEventListener("change", () =>
      api(`${base}/${encodeURIComponent(input.dataset.refNotes)}`, { method: "PUT", body: JSON.stringify({ notes: input.value.trim() }) })
        .then(() => { input.defaultValue = input.value; })
        .catch((err) => alert(err.message))
    )
  );
  body.querySelector('[data-act="ref-analyze"]').addEventListener("click", () => generate("references"));
}

/* ---------- wiring ---------- */

$("series-form").addEventListener("submit", createSeries);
$("sr_tier").addEventListener("change", () => {
  $("sr_tier").dataset.touched = "1";
  applyTierChoice();
});
$("sr_format").addEventListener("change", () => {
  applyFormatDefaults();
  describeFormat();
});
$("sr_refresh").addEventListener("click", loadSeries);
