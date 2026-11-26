/* ---------- Начало: where to continue, three doors, what waits for you; money meter and inbox in the header ---------- */
/* Uses api(), $(), escapeHtml(), showTab() from app.js; openClip() from clip.js; openSeries() from series.js. */

const home = { data: null, timer: null };
const hEsc = (v) => escapeHtml(v == null ? "" : String(v));
const usd = (v) => `$${Number(v || 0).toFixed(2)}`;
const PROVIDER_NAMES = { openrouter: "OpenRouter", fal: "fal.ai", comfyui: "ComfyUI (локално)", local: "локално" };

async function loadOverview() {
  try {
    home.data = await api("/api/overview");
  } catch (err) {
    return;
  }
  renderMeter();
  renderInboxBadge();
  if (document.getElementById("view-home").classList.contains("is-active")) renderHome();
}

async function openTarget(target) {
  if (!target) return;
  closePopovers();
  showTab(target.tab);
  if (target.tab === "clip" && target.clip && typeof openClip === "function") {
    await openClip(target.clip);
    if (target.shot && mv.data) {
      const index = (mv.data.shots || []).findIndex((s) => s.id === target.shot);
      if (index >= 0) inspectShot(mv.data, index);
    }
    $("mv-detail").scrollIntoView({ behavior: "smooth", block: "start" });
  } else if (target.tab === "series" && target.series && typeof openSeries === "function") {
    await openSeries(target.series);
  } else if (target.tab === "montage" && target.project && typeof openProject === "function") {
    await openProject(target.project);
  }
}

function inboxRows(items, { compact = false } = {}) {
  if (!items.length) return `<p class="hint">Нищо не те чака. Всичко върви само.</p>`;
  return `<ul class="inbox-list">${items.map((item, i) => `
    <li>
      <div><strong>${hEsc(item.title)}</strong><small>${hEsc(item.detail)}</small></div>
      <button type="button" class="${item.confirm ? "primary" : "ghost"}" data-inbox="${i}">${hEsc(item.action)}</button>
    </li>`).slice(0, compact ? 6 : 50).join("")}</ul>`;
}

async function runInboxItem(item, button) {
  if (item.kind === "clip_confirm" && item.confirm) {
    button.disabled = true;
    try {
      await api(`/api/musicvideo/${encodeURIComponent(item.target.clip)}/confirm`, { method: "POST" });
      button.textContent = "Започна";
      await loadOverview();
    } catch (err) {
      button.disabled = false;
      alert(err.message);
    }
    return;
  }
  await openTarget(item.target);
}

function bindInbox(container) {
  container.querySelectorAll("[data-inbox]").forEach((btn) => {
    btn.addEventListener("click", () => runInboxItem(home.data.inbox[Number(btn.dataset.inbox)], btn));
  });
}

function renderMeter() {
  const s = home.data.spend;
  const cap = s.daily_cap_usd;
  const btn = $("meter_btn");
  btn.innerHTML = `Днес <b>${usd(s.today_usd)}</b>${cap != null ? ` от ${usd(cap)}` : ""}${s.pending_usd > 0 ? `<span class="meter-pending">, чака ${usd(s.pending_usd)}</span>` : ""}`;
  btn.classList.toggle("is-near", cap != null && s.today_usd + s.pending_usd > cap * 0.8);
  const rows = Object.entries(s.by_provider).map(([p, v]) => `<li><span>${hEsc(PROVIDER_NAMES[p] || p)}</span><span>${usd(v)}</span></li>`).join("");
  const scale = Math.max(cap || 0, s.today_usd + s.pending_usd, 0.01);
  $("meter_panel").innerHTML = `
    <h3>Похарчено днес</h3>
    <ul class="money-lines">${rows || "<li><span>Още нищо</span><span>$0.00</span></li>"}</ul>
    <div class="money-bar" role="img" aria-label="Похарчено ${usd(s.today_usd)}${cap != null ? ` от ${usd(cap)}` : ""}">
      <span style="width:${Math.min(100, (s.today_usd / scale) * 100)}%"></span>
      ${s.pending_usd > 0 ? `<em style="left:${Math.min(100, ((s.today_usd + s.pending_usd) / scale) * 100)}%"></em>` : ""}
    </div>
    <p class="hint">${cap != null ? `Дневен таван ${usd(cap)}.` : "Няма дневен таван: задай го в Настройки."}
      ${s.pending_usd > 0 ? ` Чертичката показва къде ще стигнеш, ако потвърдиш чакащото (${usd(s.pending_usd)}).` : ""}</p>
    <p class="hint">Сценаристът (езиковият модел) още не се брои тук.</p>`;
}

function renderInboxBadge() {
  const count = home.data.inbox.length;
  $("inbox_count").textContent = count;
  $("inbox_count").hidden = count === 0;
  $("inbox_btn").setAttribute("aria-label", count ? `Чака теб: ${count}` : "Нищо не те чака");
  $("inbox_panel").innerHTML = `<h3>Чака теб</h3>${inboxRows(home.data.inbox, { compact: true })}`;
  bindInbox($("inbox_panel"));
}

function renderHome() {
  if (!home.data) return;
  const r = home.data.resume;
  const c = home.data.counts;
  const kindName = { clip: "клип", series: "сериал", montage: "монтаж" };
  $("home-resume").innerHTML = r ? `
    <div><span class="muted">Продължи оттук</span>
      <strong>${hEsc(r.title)}</strong><small>${hEsc(kindName[r.kind] || "")}${r.state ? `, ${hEsc(r.state)}` : ""}</small></div>
    <button type="button" class="primary" id="home_resume">Отвори</button>` : `<div><strong>Добре дошъл.</strong><small>Започни от една от вратите отдолу.</small></div>`;
  const resumeBtn = $("home_resume");
  if (resumeBtn) resumeBtn.addEventListener("click", () => openTarget(r.target));
  $("door_series_count").textContent = c.series ? `${c.series} в работа` : "още няма";
  $("door_clip_count").textContent = c.clips ? `${c.clips} клипа` : "още няма";
  $("door_montage_count").textContent = c.projects ? `${c.projects} проекта` : "още няма";
  $("home-inbox").innerHTML = inboxRows(home.data.inbox);
  bindInbox($("home-inbox"));
}

function closePopovers() {
  ["meter_panel", "inbox_panel"].forEach((id) => { $(id).hidden = true; });
  ["meter_btn", "inbox_btn"].forEach((id) => $(id).setAttribute("aria-expanded", "false"));
}

function togglePopover(btnId, panelId) {
  const panel = $(panelId);
  const open = panel.hidden;
  closePopovers();
  panel.hidden = !open;
  $(btnId).setAttribute("aria-expanded", String(open));
}

$("meter_btn").addEventListener("click", (e) => { e.stopPropagation(); togglePopover("meter_btn", "meter_panel"); });
$("inbox_btn").addEventListener("click", (e) => { e.stopPropagation(); togglePopover("inbox_btn", "inbox_panel"); });
document.addEventListener("click", (e) => { if (!e.target.closest(".status-pop")) closePopovers(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePopovers(); });
document.querySelectorAll("[data-door]").forEach((door) => door.addEventListener("click", () => showTab(door.dataset.door)));

loadOverview().then(renderHome);
home.timer = setInterval(loadOverview, 15000);
