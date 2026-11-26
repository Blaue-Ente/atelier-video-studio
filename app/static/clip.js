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
const MV_MODE = { stills: "А. кадри", mixed: "Б. смесено", video: "В. видео" };
const MV_KIND = { intro: "интро", verse: "куплет", prechorus: "преди припев", chorus: "припев", bridge: "бридж",
  outro: "финал", instrumental: "инструментал" };
const mvEsc = (value) => escapeHtml(value == null ? "" : String(value));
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

async function loadClips() {
  loadLipsyncModels();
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
      <span>${mvEsc(MV_STATUS[c.status] || c.status)} · ${mvEsc(MV_MODE[(c.options || {}).mode_used] || "")}
      · $${mvEsc((c.estimate || {}).amount_usd ?? "?")}</span></button>`)
    .join("");
  if (mv.current) await openClip(mv.current);
}

async function openClip(name) {
  mv.current = name;
  mv.data = await api(`/api/musicvideo/${encodeURIComponent(name)}`);
  renderClip();
  clearTimeout(mv.poll);
  if (mv.data.status === "running") mv.poll = setTimeout(() => openClip(name), 3000);
}

function renderClip() {
  const d = mv.data;
  if (!d) return;
  const est = d.estimate || {};
  const parts = (est.breakdown || [])
    .map((b) => `<li>${mvEsc(b.item)}: $${mvEsc(b.usd)}${b.count != null ? ` · ${mvEsc(b.count)}` : ""}${b.model ? ` · <code>${mvEsc(b.model)}</code>` : ""}</li>`)
    .join("");
  const sections = (d.sections || [])
    .map((s) => `<tr><td>${mvTime(s.start)}–${mvTime(s.end)}</td><td>${mvEsc(MV_KIND[s.kind] || s.kind)}</td>
      <td>${Math.round((s.energy || 0) * 100)}%</td><td>${(s.lines || []).map((l) => mvEsc(l.text)).join("<br>")}</td></tr>`)
    .join("");
  const shots = (d.shots || [])
    .map((s) => `<tr><td>${mvEsc(s.id)}</td><td>${mvTime(s.start)}</td><td>${(s.end - s.start).toFixed(1)} s</td>
      <td>${s.motion === "video" ? "видео" : "кадър"}</td><td>${mvEsc(s.prompt || "сценаристът ще го напише")}${s.error ? `<br><span class="error">${mvEsc(s.error)}</span>` : ""}</td></tr>`)
    .join("");
  const rep = d.sync_report;
  const video = d.status === "done" && (d.outputs || {}).video
    ? `<video controls preload="metadata" style="width:100%;max-height:420px" src="/api/musicvideo/${encodeURIComponent(d.project)}/video"></video>
       <p class="hint">${mvEsc(d.outputs.video)}</p>`
    : "";
  $("mv-detail").innerHTML = `
    <h3>${mvEsc(d.title)}</h3>
    <p class="hint">${mvEsc(MV_STATUS[d.status] || d.status)} · ${mvEsc(d.stage || "")} ${d.status === "running" ? `· ${d.pct || 0}%` : ""}</p>
    ${d.error ? `<p class="error">${mvEsc(d.error)}</p>` : ""}
    ${(d.warnings || []).map((w) => `<p class="hint">⚠ ${mvEsc(w)}</p>`).join("")}
    ${video}
    ${d.status === "done" ? `<p><button type="button" id="mv_open" class="ghost">Отвори папката</button>
      <button type="button" id="mv_publish" class="ghost">Подготви отново за публикуване</button></p>
      ${(d.outputs || {}).publish_folder ? `<p class="hint">${mvEsc(d.outputs.publish_folder)}</p>` : ""}` : ""}
    <p><strong>Оценка: $${mvEsc(est.amount_usd ?? "?")}</strong>${est.budget_usd != null ? ` при бюджет $${mvEsc(est.budget_usd)}` : ""} · похарчено $${mvEsc(d.spent_usd || 0)}</p>
    <ul>${parts}</ul>
    ${(est.downgraded_to_stills || []).length ? `<p class="hint">Заради бюджета остават кадри вместо видео: ${mvEsc(est.downgraded_to_stills.join(", "))}</p>` : ""}
    ${["needs_confirm", "interrupted", "failed"].includes(d.status) && est.fits_budget !== false
      ? `<button type="button" id="mv_confirm">${d.status === "needs_confirm" ? "Потвърди и направи клипа" : "Продължи"}</button>` : ""}
    ${rep ? `<p class="hint">Синхрон: ${rep.cuts} смени, най-голямо отместване ${rep.max_cut_offset_ms} ms, разминаване ${rep.drift_ms} ms. Текст: ${mvEsc(rep.lyric_source)} (${rep.lines_heard}/${rep.lines} чути).</p>` : ""}
    ${d.script && d.script.concept ? `<p><strong>Идея:</strong> ${mvEsc(d.script.concept)}</p><p class="hint">${mvEsc(d.script.look || "")}</p>` : ""}
    <details><summary>Части на песента</summary><table class="mv-table"><tr><th>време</th><th>част</th><th>сила</th><th>текст</th></tr>${sections}</table></details>
    <details><summary>Кадри (${(d.shots || []).length})</summary><table class="mv-table"><tr><th></th><th>от</th><th>дълж.</th><th>вид</th><th>картина</th></tr>${shots}</table></details>`;
  const open = $("mv_open");
  if (open) open.addEventListener("click", () =>
    api(`/api/musicvideo/${encodeURIComponent(d.project)}/open`, { method: "POST" }).catch((e) => alert(e.message)));
  const pub = $("mv_publish");
  if (pub) pub.addEventListener("click", async () => {
    pub.disabled = true;
    try {
      await api(`/api/musicvideo/${encodeURIComponent(d.project)}/publish`, { method: "POST" });
      await openClip(d.project);
    } catch (e) { alert(e.message); pub.disabled = false; }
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
