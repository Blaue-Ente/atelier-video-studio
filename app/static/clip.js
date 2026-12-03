/* ---------- Клип: music video from a song (MeloForge package or a song folder) ---------- */
/* Uses api(), $(), escapeHtml() from app.js. */

const mv = { list: [], current: null, data: null, poll: null };
const MV_STATUS = {
  needs_confirm: "чака потвърждение",
  running: "работи",
  done: "готов",
  failed: "грешка",
  interrupted: "прекъснат",
};
const MV_MODE = { stills: "А. кадри", mixed: "Б. смесено", video: "В. видео", lyrics: "Г. текстов" };
const MV_KIND = { intro: "интро", verse: "куплет", prechorus: "преди припев", chorus: "припев", bridge: "бридж",
  outro: "финал", instrumental: "инструментал" };
const mvEsc = (value) => escapeHtml(value == null ? "" : String(value));
const mvWhen = (iso) => {
  const d = iso ? new Date(iso) : null;
  return d && !isNaN(d) ? d.toLocaleString("bg-BG", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
};
const mvTime = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;

async function loadLipsyncModels() {
  const select = $("mv_lipsync");
  if (select.dataset.loaded) return;
  try {
    const data = await api("/api/lipsync/models?refresh=true");
    for (const m of data.models) {
      const opt = document.createElement("option");
      opt.value = m.id;
      opt.disabled = !m.available;
      opt.textContent = `${m.name} · 5 s ≈ $${m.example_5s_usd} · ${m.quality}${m.available ? "" : " — " + m.why_not}`;
      select.append(opt);
    }
    select.dataset.loaded = "1";
    $("mv_lipsync_hint").textContent = `Подредени от най-евтиния. Видеокарта: ${data.gpu_gb || "?"} GB. ` +
      "Пеещите кадри са близък план на един герой, който пее реда от отделения глас.";
  } catch (err) {
    $("mv_lipsync_hint").textContent = err.message;
  }
}

// Singers from the library ("Герои" marked as singer): one face in every singing shot.
async function loadSingers() {
  const select = $("mv_singer");
  const chosen = select.value;
  try {
    const data = await api("/api/singers");
    select.querySelectorAll("option[value]:not([value=''])").forEach((o) => o.remove());
    for (const s of data.singers) {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = `${s.name} · ${s.voice === "male" ? "мъжки глас" : "женски глас"}${s.has_refs ? "" : " · без портрети"}`;
      select.append(opt);
    }
    if ([...select.options].some((o) => o.value === chosen)) select.value = chosen;
  } catch (err) {
    $("mv_lipsync_hint").textContent = err.message;
  }
}

function mvSingSync() {
  $("mv_lipsync_max_row").hidden = $("mv_sing_mode").value !== "mixed";
}

// Image-to-video models this Atelier can use for a clip (key present, takes a first frame).
async function loadVideoModels() {
  const select = $("mv_video");
  if (select.dataset.loaded) return;
  try {
    const data = await api("/api/musicvideo/video-models");
    const models = data.models || [];
    select.innerHTML = models.length ? "" : '<option value="">Няма видео модел с ключ</option>';
    for (const m of models) {
      const opt = document.createElement("option");
      opt.value = `${m.provider}|${m.model}`;
      opt.selected = Boolean(m.default);
      opt.dataset.note = m.note || "";
      const price = m.usd_per_second == null ? "цена неизвестна" : `~$${(m.usd_per_second * 5).toFixed(2)} за 5 s`;
      opt.textContent = `${m.label} · ${price}`;
      select.append(opt);
    }
    select.dataset.loaded = "1";
    mvVideoNote();
  } catch (err) {
    $("mv_video_hint").textContent = err.message;
  }
}

function mvVideoNote() {
  const opt = $("mv_video").selectedOptions[0];
  $("mv_video_hint").textContent = $("mv_video_row").hidden ? "" : (opt && opt.dataset.note) || "";
}

// The video model only matters when some shots are AI video.
function mvVideoRowSync() {
  const mode = $("mv_mode").value;
  $("mv_video_row").hidden = mode === "stills" || mode === "lyrics" || $("mv_local").checked;
  mvVideoNote();
}

function mvVideoChoice() {
  const value = $("mv_video").value;
  if ($("mv_video_row").hidden || !value.includes("|")) return {};
  const [video_provider, video_model] = value.split("|");
  return { video_provider, video_model };
}

async function loadClips() {
  loadLipsyncModels();
  loadSingers();
  mvSingSync();
  loadVideoModels();
  mvVideoRowSync();
  try {
    const data = await api("/api/musicvideo");
    mv.list = data.clips || [];
  } catch (err) {
    $("mv_status").textContent = err.message;
    return;
  }
  $("mv-empty").hidden = mv.list.length > 0;
  $("mv-list").innerHTML = mv.list
    .map((c) => `<button type="button" class="series-item${c.project === mv.current ? " is-active" : ""}" data-clip="${mvEsc(c.project)}">
      <strong>${mvEsc(c.title)}</strong>
      <span>${mvEsc(mvWhen(c.created_at))}, ${mvEsc(MV_MODE[(c.options || {}).mode_used] || "")}${(c.options || {}).still_motion === "parallax" ? ", 2.5D" : ""},
      ${mvEsc(MV_STATUS[c.status] || c.status)}, $${Number(c.status === "done" ? c.spent_usd || 0 : (c.estimate || {}).amount_usd || 0).toFixed(2)}</span></button>`)
    .join("");
  if (mv.current) await openClip(mv.current);
}

async function openClip(name) {
  if (mv.current !== name) { mv.deskKey = null; mv.selected = null; }
  mv.current = name;
  mv.data = await api(`/api/musicvideo/${encodeURIComponent(name)}`);
  renderClip();
  clearTimeout(mv.poll);
  if (mv.data.status === "running") mv.poll = setTimeout(() => openClip(name), 3000);
}

const MV_PX = 28; // pixels per second on the editing desk
const MV_MOTION = { still: "неподвижен", video: "видео", parallax: "2.5D", sing: "пее" };

function mvShotKind(s) {
  if (s.sing) return "sing";
  if (s.motion === "video") return "video";
  if (s.still_motion === "parallax") return "parallax";
  return "still";
}

function mvDeskKey(d) {
  return JSON.stringify([d.project, d.status === "done", (d.shots || []).map((s) => [s.id, s.asset_id, s.sing, s.motion, s.still_motion])]);
}

function renderClip() {
  const d = mv.data;
  if (!d) return;
  $("mv-detail").hidden = false;
  const est = d.estimate || {};
  const song = d.song || {};
  const tl = d.timeline || {};
  const facts = [
    tl.bpm ? `${Math.round(tl.bpm)} удара в минута` : "",
    song.keyscale || "",
    tl.duration ? mvTime(tl.duration) : "",
    tl.lyric_source === "whisper-vocals" || tl.lyric_source === "package" ? "текстът е чут от гласа" : "текстът е разпределен приблизително",
  ].filter(Boolean);
  const canConfirm = ["needs_confirm", "interrupted", "failed"].includes(d.status) && est.fits_budget !== false;
  const parts = (est.breakdown || []).filter((b) => b.usd > 0 || b.count)
    .map((b) => `<li><span>${mvEsc(MV_BREAKDOWN[b.item] || b.item)}${b.count != null ? ` × ${mvEsc(b.count)}` : ""}</span><span>$${Number(b.usd || 0).toFixed(2)}</span></li>`)
    .join("");
  const rep = d.sync_report;
  $("mv-head").innerHTML = `
    <div class="mv-heading">
      <h3 class="mv-title">${mvEsc(d.title)}</h3>
      <p class="mv-facts">${facts.map(mvEsc).join(", ")}</p>
      <p class="mv-state mv-state-${mvEsc(d.status)}">${mvEsc(MV_STATUS[d.status] || d.status)}${d.status === "running" ? `: ${mvEsc(d.stage || "")}, ${d.pct || 0}%${d.eta_seconds != null ? `, остават ~${mvEsc(formatLeft(d.eta_seconds))}` : ""}` : ""}</p>
      ${d.status === "running" ? `<div class="mv-progress" role="progressbar" aria-valuenow="${d.pct || 0}" aria-valuemin="0" aria-valuemax="100"><span style="width:${d.pct || 0}%"></span></div>` : ""}
    </div>
    <aside class="mv-bill" aria-label="Цена">
      <p class="mv-bill-total"><span>${d.status === "done" ? "Похарчено" : "Оценка"}</span><strong>$${Number((d.status === "done" ? d.spent_usd : est.amount_usd) || 0).toFixed(2)}</strong></p>
      ${est.budget_usd != null ? `<p class="mv-bill-budget">бюджет $${Number(est.budget_usd).toFixed(2)}</p>` : ""}
      <ul class="mv-bill-lines">${parts}</ul>
      ${canConfirm ? `<button type="button" id="mv_confirm" class="primary">${d.status === "needs_confirm" ? "Направи клипа" : "Продължи"}</button>` : ""}
      ${est.fits_budget === false ? `<p class="error">${mvEsc(est.reason || "Не се побира в бюджета.")}</p>` : ""}
      ${d.status !== "running" ? `<button type="button" id="mv_delete" class="ghost danger">Изтрий клипа</button>` : ""}
    </aside>`;
  $("mv-notes").innerHTML = `
    ${d.error ? `<p class="error">${mvEsc(d.error)}</p>` : ""}
    ${(d.warnings || []).map((w) => `<p class="hint mv-warn">${mvEsc(w)}</p>`).join("")}
    ${(est.downgraded_to_stills || []).length ? `<p class="hint">Заради бюджета ${est.downgraded_to_stills.length} кадъра остават неподвижни вместо видео.</p>` : ""}
    ${d.needs_render ? `<div class="render-banner"><span>Смени картина. Монтажът трябва да се направи наново (безплатно, на процесора).</span>
      <button type="button" class="primary" id="mv_rerender">Обнови монтажа</button></div>` : ""}
    ${d.script && d.script.concept ? `<p class="mv-concept">${mvEsc(d.script.concept)}</p>` : ""}
    ${rep ? `<p class="hint">Синхрон: ${rep.cuts} смени на кадъра, най-много ${rep.max_cut_offset_ms} ms от такта, разминаване накрая ${rep.drift_ms} ms. Чути редове: ${rep.lines_heard} от ${rep.lines}.</p>` : ""}`;
  const key = mvDeskKey(d);
  if (mv.deskKey !== key) {
    mv.deskKey = key;
    renderDesk(d);
  }
  const done = d.status === "done" && (d.outputs || {}).video;
  $("mv-result").innerHTML = done ? `
    <video controls preload="metadata" src="/api/musicvideo/${encodeURIComponent(d.project)}/video"></video>
    <p class="mv-result-actions">
      <button type="button" id="mv_open" class="primary">Отвори папката</button>
      <button type="button" id="mv_publish" class="ghost" title="Клипът 16:9 и 9:16, 2–3 Shorts и видео за TikTok, с готови текстове">Подготви отново за публикуване</button>
    </p>
    ${(d.outputs || {}).publish_folder ? `<p class="hint">${mvEsc(d.outputs.publish_folder)}</p>` : ""}
    ${mvFixes(d)}` : "";
  bindClipActions(d);
}

// Free fixes of a finished clip: text timing and a new voice. Nothing is generated again.
function mvFixes(d) {
  const shift = d.lyric_shift || { all: 0, lines: {} };
  const rows = (d.sections || []).flatMap((s) => (s.lines || []).map((l, i) => {
    const key = `${s.id}:${i}`;
    const value = (shift.lines || {})[key] || 0;
    return `<li><span class="mv-fix-time">${mvTime(l.start)}</span><span class="mv-fix-line">${mvEsc(l.text)}</span>
      <input type="number" step="0.1" min="-5" max="5" value="${value}" data-line="${mvEsc(key)}" aria-label="Измести реда в секунди"></li>`;
  })).join("");
  return `
    <details class="mv-fix" ${shift.all || Object.keys(shift.lines || {}).length ? "open" : ""}>
      <summary>Текстът не съвпада с пеенето</summary>
      <label>Целият текст <input type="number" id="mv_shift_all" step="0.1" min="-10" max="10" value="${shift.all || 0}"> s
        <span class="hint">минус: по-рано, плюс: по-късно</span></label>
      ${rows ? `<details><summary>Само един ред</summary><ol class="mv-fix-lines">${rows}</ol></details>` : ""}
      <button type="button" id="mv_shift_apply" class="primary">Приложи и обнови монтажа (безплатно)</button>
      <p class="hint">Картините и видеото остават същите; монтажът се прави наново на процесора.</p>
    </details>
    <details class="mv-fix">
      <summary>Смени гласа</summary>
      <p class="hint">Същата песен с друг глас (Voice Swap в MeloForge). Сменя се само звукът; картините и текстът остават.
        Песента трябва да е със същата дължина.</p>
      <label>Папка на песента <input type="text" id="mv_audio_dir" placeholder="папката със song.json" value="${mvEsc((d.song || {}).folder || "")}"></label>
      <button type="button" id="mv_audio_apply" class="ghost">Смени звука (безплатно)</button>
    </details>`;
}

// Publishing takes minutes (Shorts, TikTok on the CPU): run it as a background job and show its progress.
async function mvPublishJob(d, button) {
  const label = button.textContent;
  button.disabled = true;
  try {
    let job = await api("/api/publish/jobs", { method: "POST", body: JSON.stringify({ project: d.project }) });
    while (job.status === "running") {
      button.textContent = `Подготвям… ${job.pct || 0}% · ${job.stage || ""}`;
      await new Promise((resolve) => setTimeout(resolve, 1500));
      job = await api(`/api/publish/jobs/${encodeURIComponent(job.id)}`);
    }
    if (job.status === "failed") throw new Error(job.error || "Подготовката не стана.");
    await openClip(d.project);
  } catch (e) { alert(e.message); button.disabled = false; button.textContent = label; }
}

const MV_BREAKDOWN = { writer: "Сценарист", stills: "Кадри", "video clips": "Видео кадри", "lip-sync": "Пеещи кадри" };

function renderDesk(d) {
  const tl = d.timeline || {};
  const duration = tl.duration || ((d.shots || []).slice(-1)[0] || {}).end || 1;
  const width = Math.ceil(duration * MV_PX);
  const bars = tl.bars || [];
  const energy = tl.bar_energy || [];
  const ticks = bars.map((t, i) => {
    const major = i % 4 === 0;
    return `<span class="desk-tick${major ? " is-major" : ""}" style="left:${(t * MV_PX).toFixed(1)}px">${major ? `<b>${mvTime(t)}</b>` : ""}</span>`;
  }).join("");
  const points = bars.map((t, i) => `${(t * MV_PX).toFixed(1)},${(36 - (energy[i] || 0) * 32).toFixed(1)}`);
  const area = points.length ? `M0,36 L${points.join(" L")} L${width},${points[points.length - 1].split(",")[1]} L${width},36 Z` : "";
  const sections = (d.sections || []).map((s) => `<div class="desk-part part-${mvEsc(s.kind)}" style="left:${s.start * MV_PX}px;width:${(s.end - s.start) * MV_PX}px" title="${mvEsc(MV_KIND[s.kind] || s.kind)}">${mvEsc(MV_KIND[s.kind] || s.tag)}</div>`).join("");
  const shots = (d.shots || []).map((s, i) => {
    const kind = mvShotKind(s);
    const thumb = s.asset_id ? `<img src="/api/assets/${encodeURIComponent(s.asset_id)}/file" alt="" loading="lazy" />` : "";
    return `<button type="button" class="desk-shot shot-${kind}${s.error ? " has-error" : ""}" data-shot="${i}" style="left:${s.start * MV_PX}px;width:${Math.max(6, (s.end - s.start) * MV_PX - 2)}px" aria-label="Кадър ${i + 1}, ${mvTime(s.start)}, ${MV_MOTION[kind]}">${thumb}<span class="desk-badge">${kind === "sing" ? "♪" : kind === "video" ? "▶" : kind === "parallax" ? "2.5D" : ""}</span></button>`;
  }).join("");
  const lines = (d.sections || []).flatMap((s) => s.lines || []).map((l) => `<span class="desk-line" style="left:${l.start * MV_PX}px;max-width:${Math.max(40, (l.end - l.start) * MV_PX)}px" title="${mvEsc(l.text)}">${mvEsc(l.text)}</span>`).join("");
  $("mv-desk").innerHTML = `
    <div class="desk-tools">
      <button type="button" id="desk_play" class="primary" aria-pressed="false">Пусни песента</button>
      <span class="desk-clock" id="desk_clock">0:00 / ${mvTime(duration)}</span>
      <span class="desk-legend"><i class="lg lg-still"></i>неподвижен <i class="lg lg-parallax"></i>2.5D <i class="lg lg-video"></i>видео <i class="lg lg-sing"></i>пее</span>
      <audio id="desk_audio" preload="none" src="/api/musicvideo/${encodeURIComponent(d.project)}/audio"></audio>
    </div>
    <div class="desk-scroll" id="desk_scroll" tabindex="0" aria-label="Монтажна маса: песента отляво надясно">
      <div class="desk-track" style="width:${width}px">
        <div class="desk-ruler">${ticks}</div>
        <svg class="desk-energy" width="${width}" height="36" viewBox="0 0 ${width} 36" preserveAspectRatio="none" aria-hidden="true"><path d="${area}"/></svg>
        <div class="desk-parts">${sections}</div>
        <div class="desk-shots">${shots}</div>
        <div class="desk-lines">${lines}</div>
        <div class="desk-head" id="desk_head" hidden></div>
      </div>
    </div>
    <div class="desk-inspect" id="desk_inspect"><p class="hint">Избери кадър на масата, за да видиш картината и описанието му. Стрелките ← → минават през кадрите.</p></div>`;
  bindDesk(d, duration);
}

function inspectShot(d, index) {
  const shots = d.shots || [];
  const s = shots[index];
  if (!s) return;
  mv.selected = index;
  document.querySelectorAll(".desk-shot").forEach((b) => b.classList.toggle("is-selected", Number(b.dataset.shot) === index));
  const kind = mvShotKind(s);
  const part = (d.sections || []).find((x) => x.id === s.section_id);
  $("desk_inspect").innerHTML = `
    <figure class="inspect-pic">${s.asset_id ? `<img src="/api/assets/${encodeURIComponent(s.asset_id)}/file" alt="" />` : `<div class="inspect-empty">Картината се прави след потвърждение.</div>`}</figure>
    <div class="inspect-text">
      <h4>Кадър ${index + 1} от ${shots.length}</h4>
      <p class="mv-facts">${mvTime(s.start)}–${mvTime(s.end)} (${(s.end - s.start).toFixed(1)} s), ${mvEsc(MV_KIND[part ? part.kind : s.kind] || s.kind)}, ${mvEsc(MV_MOTION[kind])}</p>
      ${(s.lyrics || []).length ? `<blockquote>${s.lyrics.map(mvEsc).join("<br>")}</blockquote>` : ""}
      ${s.prompt && ["done", "failed", "interrupted"].includes(d.status)
        ? `<label class="inspect-edit"><span>Описание на картината (можеш да го промениш)</span>
             <textarea id="shot_prompt" rows="4">${mvEsc(s.prompt)}</textarea></label>`
        : `<p>${mvEsc(s.prompt || "Сценаристът ще напише картината след потвърждение.")}</p>`}
      ${s.error ? `<p class="error">${mvEsc(s.error)}</p>` : ""}
      ${(s.alternatives || []).length > 1 ? `
        <p class="hint">Избери едната от двете картини (клавиши 1 и 2). Монтажът се обновява безплатно.</p>
        <div class="inspect-alts">${s.alternatives.map((id, k) => `
          <button type="button" data-alt="${mvEsc(id)}" class="${id === s.asset_id ? "is-chosen" : ""}" aria-pressed="${id === s.asset_id}">
            <img src="/api/assets/${encodeURIComponent(id)}/file" alt="Картина ${k + 1}" /><kbd>${k + 1}</kbd></button>`).join("")}
        </div>` : ""}
      ${d.status === "done" || d.status === "failed" || d.status === "interrupted" ? `
        <div class="inspect-actions">
          <input type="text" id="redo_note" placeholder="Бележка, напр. по-отблизо, без тълпа" aria-label="Бележка за новата картина" />
          <button type="button" class="ghost" id="redo_btn">Нова картина</button>
        </div>
        <p class="hint" id="redo_hint">Клавиш N. Плаща се само този кадър, после монтажът се прави наново сам.</p>` : ""}
    </div>`;
  bindInspector(d, index);
}

function promptValue() {
  const box = $("shot_prompt");
  return box ? box.value : null;
}

function bindInspector(d, index) {
  const s = (d.shots || [])[index];
  document.querySelectorAll("[data-alt]").forEach((btn) => btn.addEventListener("click", () => pickAlt(d, s, btn.dataset.alt)));
  const redo = $("redo_btn");
  if (!redo) return;
  let estimate = null;
  redo.addEventListener("click", async () => {
    const note = $("redo_note").value.trim();
    redo.disabled = true;
    try {
      if (!estimate) {
        estimate = await api(`/api/musicvideo/${encodeURIComponent(d.project)}/shots/${encodeURIComponent(s.id)}/redo`,
          { method: "POST", body: JSON.stringify({ note, prompt: promptValue() }) });
        redo.textContent = `Направи за $${Number(estimate.amount_usd).toFixed(2)}`;
        redo.className = "primary";
        $("redo_hint").textContent = estimate.note;
      } else {
        await api(`/api/musicvideo/${encodeURIComponent(d.project)}/shots/${encodeURIComponent(s.id)}/redo`,
          { method: "POST", body: JSON.stringify({ note, confirm: true, prompt: promptValue() }) });
        $("redo_hint").textContent = "Новата картина се прави. Масата ще се обнови, когато е готово.";
        mv.deskKey = null;
        await openClip(d.project);
      }
    } catch (err) {
      $("redo_hint").textContent = err.message;
    } finally {
      redo.disabled = false;
    }
  });
}

async function pickAlt(d, s, assetId) {
  if (!s || assetId === s.asset_id) return;
  try {
    mv.data = await api(`/api/musicvideo/${encodeURIComponent(d.project)}/shots/${encodeURIComponent(s.id)}/pick`,
      { method: "POST", body: JSON.stringify({ asset_id: assetId }) });
    mv.deskKey = null;
    renderClip();
    inspectShot(mv.data, mv.selected);
  } catch (err) {
    alert(err.message);
  }
}

function bindDesk(d, duration) {
  const audio = $("desk_audio");
  const play = $("desk_play");
  const head = $("desk_head");
  const scroll = $("desk_scroll");
  const shots = d.shots || [];
  let frame = null;
  const tick = () => {
    const t = audio.currentTime || 0;
    head.hidden = false;
    head.style.left = `${t * MV_PX}px`;
    $("desk_clock").textContent = `${mvTime(t)} / ${mvTime(duration)}`;
    const current = shots.findIndex((s) => t >= s.start && t < s.end);
    if (current >= 0 && current !== mv.playing) {
      mv.playing = current;
      document.querySelectorAll(".desk-shot").forEach((b) => b.classList.toggle("is-playing", Number(b.dataset.shot) === current));
    }
    const x = t * MV_PX;
    if (x < scroll.scrollLeft + 80 || x > scroll.scrollLeft + scroll.clientWidth - 160) scroll.scrollLeft = x - 120;
    if (!audio.paused) frame = requestAnimationFrame(tick);
  };
  play.addEventListener("click", () => {
    if (audio.paused) audio.play(); else audio.pause();
  });
  audio.addEventListener("play", () => { play.textContent = "Пауза"; play.setAttribute("aria-pressed", "true"); tick(); });
  audio.addEventListener("pause", () => { play.textContent = "Пусни песента"; play.setAttribute("aria-pressed", "false"); cancelAnimationFrame(frame); });
  audio.addEventListener("error", () => { play.disabled = true; play.textContent = "Песента липсва"; });
  scroll.querySelector(".desk-track").addEventListener("click", (event) => {
    const shot = event.target.closest("[data-shot]");
    if (shot) {
      const index = Number(shot.dataset.shot);
      inspectShot(d, index);
      audio.currentTime = shots[index].start;
      tick();
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    audio.currentTime = Math.max(0, (event.clientX - rect.left) / MV_PX);
    tick();
  });
  scroll.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      const next = Math.min(shots.length - 1, Math.max(0, (mv.selected ?? -1) + (event.key === "ArrowRight" ? 1 : -1)));
      inspectShot(d, next);
      const btn = scroll.querySelector(`[data-shot="${next}"]`);
      if (btn) btn.scrollIntoView({ block: "nearest", inline: "center" });
    } else if (event.key === " ") {
      event.preventDefault();
      play.click();
    } else if ((event.key === "1" || event.key === "2") && mv.selected != null) {
      const s = shots[mv.selected];
      const alt = (s.alternatives || [])[Number(event.key) - 1];
      if (alt) pickAlt(d, s, alt);
    } else if ((event.key === "n" || event.key === "N") && $("redo_note")) {
      event.preventDefault();
      $("redo_note").focus();
    }
  });
}

function bindClipActions(d) {
  const del = $("mv_delete");
  if (del) del.addEventListener("click", async () => {
    const keep = (d.outputs || {}).publish_folder;
    const ok = confirm(`Да изтрия ли клипа „${d.title}“ (${mvWhen(d.created_at)})?\n\n` +
      "Изтриват се данните на клипа и видеото му в папката на Atelier. Това не може да се върне." +
      (keep ? `\n\nГотовата папка за публикуване остава:\n${keep}` : ""));
    if (!ok) return;
    del.disabled = true;
    try {
      await api(`/api/musicvideo/${encodeURIComponent(d.project)}`, { method: "DELETE" });
      mv.current = null;
      mv.data = null;
      mv.deskKey = null;
      $("mv-detail").hidden = true;
      $("mv_status").textContent = `Клипът „${d.title}“ е изтрит.`;
      await loadClips();
      if (typeof loadOverview === "function") loadOverview();
    } catch (e) { alert(e.message); del.disabled = false; }
  });
  const rerender = $("mv_rerender");
  if (rerender) rerender.addEventListener("click", async () => {
    rerender.disabled = true;
    try {
      await api(`/api/musicvideo/${encodeURIComponent(d.project)}/rerender`, { method: "POST" });
      await openClip(d.project);
    } catch (e) { alert(e.message); rerender.disabled = false; }
  });
  const open = $("mv_open");
  if (open) open.addEventListener("click", () =>
    api(`/api/musicvideo/${encodeURIComponent(d.project)}/open`, { method: "POST" }).catch((e) => alert(e.message)));
  const pub = $("mv_publish");
  if (pub) pub.addEventListener("click", () => mvPublishJob(d, pub));
  const shiftApply = $("mv_shift_apply");
  if (shiftApply) shiftApply.addEventListener("click", async () => {
    const lines = {};
    document.querySelectorAll("#mv-result [data-line]").forEach((input) => {
      const value = Number(input.value);
      if (value) lines[input.dataset.line] = value;
    });
    shiftApply.disabled = true;
    try {
      await api(`/api/musicvideo/${encodeURIComponent(d.project)}/lyric-shift`, { method: "POST",
        body: JSON.stringify({ all: Number($("mv_shift_all").value) || 0, lines, rerender: true }) });
      await openClip(d.project);
    } catch (e) { alert(e.message); shiftApply.disabled = false; }
  });
  const audioApply = $("mv_audio_apply");
  if (audioApply) audioApply.addEventListener("click", async () => {
    const folder = $("mv_audio_dir").value.trim();
    if (!folder) return;
    audioApply.disabled = true;
    audioApply.textContent = "Сменям звука…";
    try {
      await api(`/api/musicvideo/${encodeURIComponent(d.project)}/audio`, { method: "POST", body: JSON.stringify({ song_dir: folder }) });
      await openClip(d.project);
    } catch (e) { alert(e.message); audioApply.disabled = false; audioApply.textContent = "Смени звука (безплатно)"; }
  });
  const btn = $("mv_confirm");
  if (btn) {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api(`/api/musicvideo/${encodeURIComponent(d.project)}/confirm`, { method: "POST" });
      } catch (err) {
        btn.disabled = false;
        $("mv_status").textContent = err.message;
        return;
      }
      await openClip(d.project);
    });
  }
}

$("mv-list").addEventListener("click", (event) => {
  const item = event.target.closest("[data-clip]");
  if (item) openClip(item.dataset.clip).then(loadClips);
});
$("mv_refresh").addEventListener("click", loadClips);
$("mv_mode").addEventListener("change", mvVideoRowSync);
$("mv_local").addEventListener("change", mvVideoRowSync);
$("mv_video").addEventListener("change", mvVideoNote);
$("mv_sing_mode").addEventListener("change", mvSingSync);

// Link form http://127.0.0.1:8765/#clip=<project> (MeloForge's "Отвори в Atelier") opens that clip.
async function mvOpenFromHash() {
  const match = /^#clip=(.+)$/.exec(window.location.hash);
  if (!match) return;
  const name = decodeURIComponent(match[1]);
  showTab("clip");
  try {
    await api(`/api/musicvideo/${encodeURIComponent(name)}`);  // check first: loadClips must never chase a missing clip
  } catch {
    $("mv_status").textContent = `Клипът ${name} не е намерен.`;
    return;
  }
  await openClip(name);
  await loadClips();
}
window.addEventListener("hashchange", mvOpenFromHash);
window.addEventListener("load", mvOpenFromHash);
$("mv-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("mv_create");
  button.disabled = true;
  $("mv_status").textContent = "Слушам песента… (с отделен глас Whisper отнема 1–3 минути)";
  const budget = $("mv_budget").value.trim();
  try {
    const data = await api("/api/musicvideo", {
      method: "POST",
      body: JSON.stringify({
        song_dir: $("mv_dir").value.trim(),
        mode: $("mv_mode").value,
        aspect: $("mv_aspect").value,
        local_only: $("mv_local").checked,
        lyrics_on_screen: $("mv_lyrics").checked,
        budget_usd: budget === "" ? null : Number(budget),
        notes: $("mv_notes").value,
        lipsync_model: $("mv_lipsync").value,
        still_motion: $("mv_still_motion").value,
        lipsync_max: Number($("mv_lipsync_max").value || 6),
        sing_mode: $("mv_sing_mode").value,
        singer_id: $("mv_singer").value,
        ...mvVideoChoice(),
      }),
    });
    $("mv_status").textContent = "Готово. Провери оценката и потвърди.";
    mv.current = data.project;
    await loadClips();
  } catch (err) {
    $("mv_status").textContent = err.message;
  } finally {
    button.disabled = false;
  }
});
