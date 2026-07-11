let state = null;
let computed = null;
let isAdmin = false;
let raceStarted = false;
let currentView = "setup";
let tours = [];
let albo = { editions: [], medal_table: [], links: [] };
let latestStartedStage = null;
let activeStage = null;
let preferredTeamId = localStorage.getItem("fantacycling.team") || "";
const expandedTeams = new Set();
const expandedFormationStages = new Set();
const expandedStageTeams = new Set();
const GENERAL_CLASSIFICATIONS_STAGE_ID = "22";
let hydratedTourId = "";
let userPickedScoringStage = false;
let shouldScrollFormation = true;
let currentAlboView = "podi";
let editionLoading = false;
const TEAM_COLOR_PALETTE = ["#3D85C6", "#F1C232", "#6AA84F", "#CC4125", "#674EA7", "#E69138", "#45818E", "#A64D79", "#76A5AF", "#990000"];

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2600);
}

function normalizeName(value) {
  return String(value || "").trim().toUpperCase().replace(/\s+/g, " ");
}

function points(value) {
  return Number(value || 0).toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function riderNameWithColor(name, color) {
  return `<span class="rider-name-mark" style="--team-color:${color || "#3D85C6"}">${name}</span>`;
}

function nextTeamColor() {
  const used = new Set((state?.teams || []).map((team) => String(team.color || "").toLowerCase()));
  return TEAM_COLOR_PALETTE.find((color) => !used.has(color.toLowerCase())) || TEAM_COLOR_PALETTE[state.teams.length % TEAM_COLOR_PALETTE.length];
}

function cleanState(payload) {
  computed = payload.computed || { teams: [], riders: [] };
  isAdmin = Boolean(payload.admin?.enabled);
  raceStarted = Boolean(payload.race_started);
  latestStartedStage = payload.latest_started_stage || null;
  activeStage = payload.active_stage || latestStartedStage;
  tours = payload.tours || [];
  delete payload.computed;
  delete payload.admin;
  delete payload.race_started;
  delete payload.latest_started_stage;
  delete payload.active_stage;
  delete payload.tours;
  state = payload;
  state.result_comments ||= {};
  state.scoring_order ||= {};
  state.scoring_source_order ||= {};
  if (state.meta?.tour_id !== hydratedTourId) {
    userPickedScoringStage = false;
    shouldScrollFormation = true;
    expandedTeams.clear();
    expandedFormationStages.clear();
    expandedStageTeams.clear();
    hydratedTourId = state.meta?.tour_id || "";
  }
}

function payloadForSave() {
  return JSON.parse(JSON.stringify(state));
}

function allRiders() {
  return state.teams.flatMap((team) =>
    team.riders.map((rider) => ({ ...rider, teamId: team.id, teamName: team.name, teamColor: team.color })),
  );
}

function computedRider(riderName) {
  const key = normalizeName(riderName);
  return computed.riders.find((rider) => normalizeName(rider.rider) === key);
}

function teamById(id) {
  return state.teams.find((team) => team.id === id);
}

function raceTitle(slug) {
  return { "tour-de-france": "FantaTour", "giro-d-italia": "FantaGiro", "vuelta-a-espana": "FantaVuelta" }[slug] || "FantaTour";
}

function latestStageId() {
  return String(activeStage || latestStartedStage || state.stages[0]?.id || 1);
}

function activePlayableStageId() {
  const stage = state.stages.find((item) => String(item.id) === latestStageId() && !isGeneralClassificationsStage(item.id));
  if (stage) return String(stage.id);
  const playable = state.stages.filter((item) => !isGeneralClassificationsStage(item.id));
  return String(playable.find((item) => String(item.id) === String(latestStartedStage))?.id || playable[0]?.id || 1);
}

function activeFormationTeam() {
  return teamById(preferredTeamId) || state.teams[0] || null;
}

function selectedScoringStage() {
  return String($("#scoring-stage").value || latestStageId());
}

function pcsStageUrl(stage) {
  const race = state?.meta?.race_slug || "tour-de-france";
  const year = Number(state?.meta?.year || new Date().getFullYear());
  return `https://www.procyclingstats.com/race/${race}/${year}/stage-${stage}`;
}

function canEditAuction() {
  return isAdmin || !raceStarted;
}

async function loadState() {
  const response = await fetch("/api/state");
  cleanState(await response.json());
  hydrateControls();
  render();
  loadAlbo();
}

async function loadAlbo() {
  const response = await fetch("/api/albo");
  if (response.ok) {
    albo = await response.json();
    renderAlbo();
  }
}

async function saveState() {
  const response = await fetch("/api/state", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payloadForSave()),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Salvataggio fallito");
    return false;
  }
  cleanState(payload);
  hydrateControls();
  render();
  toast("Salvato");
  return true;
}

function hydrateControls() {
  $("#app-title").textContent = raceTitle(state.meta.race_slug);
  fillEditionSelect();
  $("#budget-input").value = state.settings.team_budget ?? 250;
  $("#starters-input").value = state.settings.starters_per_stage ?? 9;
  $("#roster-target-input").value = state.settings.target_riders_per_team ?? 14;
  $("#captain-limit-input").value = state.settings.captain_limit ?? 3;
  fillStageSelects();
  fillTeamSelects();
  updateAdminUi();
}

function updateAdminUi() {
  document.body.classList.toggle("admin-on", isAdmin);
  $("#admin-toggle").textContent = isAdmin ? "Admin attivo" : "Admin";
  $$("[data-admin-control]").forEach((el) => (el.disabled = !isAdmin));
  $$("[data-admin-only]").forEach((el) => {
    el.disabled = !isAdmin;
    el.hidden = !isAdmin;
  });
  $(".admin-panel").hidden = !isAdmin;
}

function fillEditionSelect() {
  const el = $("#edition-select");
  const active = state.meta.tour_id;
  el.innerHTML = tours
    .map((tour) => `<option value="${tour.id}">${tour.label}</option>`)
    .join("");
  el.value = tours.some((tour) => tour.id === active) ? active : tours[0]?.id || "";
  el.disabled = editionLoading;
}

function fillStageSelects() {
  ["#scoring-stage", "#stage-summary-stage"].forEach((selector) => {
    const el = $(selector);
    if (!el) return;
    const existing = el.value;
    el.innerHTML = state.stages
      .map((stage) => `<option value="${stage.id}">${stage.name || `Tappa ${stage.id}`}</option>`)
      .join("");
    const validExisting = existing && state.stages.some((stage) => String(stage.id) === String(existing));
    const preserveExisting = validExisting && !isGeneralClassificationsStage(existing) && (selector !== "#scoring-stage" || userPickedScoringStage);
    el.value = preserveExisting ? existing : activePlayableStageId();
  });
}

function fillTeamSelects() {
  const el = $("#formation-team");
  const existing = preferredTeamId || el.value;
  el.innerHTML = state.teams.map((team) => `<option value="${team.id}">${team.name}</option>`).join("");
  el.value = existing && state.teams.some((team) => team.id === existing) ? existing : state.teams[0]?.id || "";
  preferredTeamId = el.value;
  if (preferredTeamId) localStorage.setItem("fantacycling.team", preferredTeamId);
}

function render() {
  renderSummary();
  renderStages();
  renderPointsEditor();
  renderPointSchemeSummary();
  renderAuction();
  renderRiderDatalist();
  renderFormationBoard();
  renderScoringEditor();
  renderStageSummary();
  renderStandings();
  renderAlbo();
}

function renderSummary() {
  const riderCount = state.teams.reduce((sum, team) => sum + team.riders.length, 0);
  const leader = computed.teams[0];
  const nextStage = state.stages.find((stage) => parseDate(stage.start_time) && parseDate(stage.start_time) > new Date()) || state.stages[0];
  const cards = [
    ["Squadre", state.teams.length],
    ["Corridori", riderCount],
    ["Leader", leader ? leader.name : "-"],
    ["Prossima partenza", nextStage?.start_time ? formatDate(nextStage.start_time) : "-"],
  ];
  $("#summary-grid").innerHTML = cards
    .map(
      ([label, value], index) =>
        `<div class="metric" style="border-top-color:${["#3D85C6", "#F1C232", "#6AA84F", "#CC4125"][index]}"><span>${label}</span><strong>${value}</strong></div>`,
    )
    .join("");
}

function parseDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? null : date;
}

function formatDate(value) {
  const date = parseDate(value);
  return date ? date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : String(value || "");
}

function formatDuration(ms) {
  const abs = Math.abs(ms);
  const minutes = Math.floor(abs / 60000) % 60;
  const hours = Math.floor(abs / 3600000) % 24;
  const days = Math.floor(abs / 86400000);
  const parts = [];
  if (days) parts.push(`${days}g`);
  if (hours) parts.push(`${hours}h`);
  parts.push(`${minutes}m`);
  return parts.join(" ");
}

function inputDateValue(value) {
  const date = parseDate(value);
  if (!date) return "";
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

function renderStages() {
  $("#stage-editor").innerHTML = state.stages
    .map(
      (stage, index) => `
      <tr data-index="${index}">
        <td>${stage.id}</td>
        <td><input data-field="name" value="${stage.name || ""}" ${isAdmin ? "" : "disabled"} /></td>
        <td><input data-field="start_time" type="datetime-local" value="${inputDateValue(stage.start_time)}" ${isAdmin ? "" : "disabled"} /></td>
        <td>${stage.source_url ? `<a href="${stage.source_url}" target="_blank" rel="noreferrer">PCS</a>` : ""}</td>
      </tr>`,
    )
    .join("");
}

function renderPointsEditor() {
  $("#points-editor").innerHTML = state.point_rules
    .map(
      (rule, index) => `
      <tr data-index="${index}">
        <td><input data-field="code" value="${rule.code}" ${isAdmin ? "" : "disabled"} /></td>
        <td><input data-field="points" type="number" step="0.01" value="${rule.points}" ${isAdmin ? "" : "disabled"} /></td>
        <td><button type="button" class="delete" data-action="delete-rule" ${isAdmin ? "" : "disabled"}>Elimina</button></td>
      </tr>`,
    )
    .join("");
}

function renderPointSchemeSummary() {
  const body = $("#point-scheme-body");
  if (!body) return;
  body.innerHTML = state.point_rules.length
    ? state.point_rules
        .map((rule) => `<tr><td>${rule.code}</td><td class="number">${points(rule.points)}</td></tr>`)
        .join("")
    : `<tr><td colspan="2">Schema punti non disponibile.</td></tr>`;
}

function renderAuction() {
  const editable = canEditAuction();
  const targetCount = Number(state.settings.target_riders_per_team || 14);
  $("#add-team").disabled = !editable;
  $("#auction-lock-note").textContent = editable
    ? state.teams.length
      ? ""
      : "L'asta è vuota. Aggiungi squadre e corridori manualmente."
    : "La corsa è già iniziata. Solo admin può cambiare le rose.";
  $("#auction-board").innerHTML = state.teams.length
    ? state.teams
        .map((team) => {
          while (team.riders.length < targetCount) {
            const isLast = team.riders.length === targetCount - 1;
            team.riders.push({ id: `${team.id}-${crypto.randomUUID()}`, name: "", price: isLast ? 0 : 1 });
          }
          const spent = team.riders.reduce((sum, rider) => sum + Number(rider.price || 0), 0);
          const budget = Number(team.budget || state.settings.team_budget || 250);
          return `
        <article class="team-editor" style="border-top-color:${team.color}" data-team="${team.id}">
          <div class="team-editor-head">
            <input data-field="name" type="text" value="${team.name}" aria-label="Team name" ${editable ? "" : "disabled"} />
            <input data-field="color" type="color" value="${team.color}" aria-label="Team color" ${editable ? "" : "disabled"} />
            <button type="button" class="delete" data-action="delete-team" ${editable ? "" : "disabled"}>Elimina</button>
          </div>
          <div class="team-editor-budget">
            <label>Crediti totali <input data-field="budget" type="number" min="0" value="${team.budget || state.settings.team_budget || 250}" aria-label="Budget" ${editable ? "" : "disabled"} /></label>
            <strong class="budget-counter">Crediti residui: ${points(budget - spent)}</strong>
          </div>
          <div class="rider-edit-table">
            <div class="rider-edit-head"><span>Corridore</span><span>Prezzo</span></div>
            ${team.riders
            .map(
              (rider) => `
            <div class="rider-edit-row" data-rider="${rider.id}">
              <input data-field="rider-name" type="text" value="${rider.name}" aria-label="Rider name" ${editable ? "" : "disabled"} />
              <input data-field="rider-price" type="number" min="0" step="1" value="${rider.price || 0}" aria-label="Price" ${editable ? "" : "disabled"} />
            </div>`,
            )
            .join("")}
          </div>
        </article>`;
        })
        .join("")
    : `<div class="empty-state">Asta pronta.</div>`;
}

function lineupStatus(teamId, stage, rider) {
  return state.lineups?.[teamId]?.[String(stage)]?.[normalizeName(rider)] || "";
}

function setLineupStatus(teamId, stage, rider, value) {
  state.lineups[teamId] ||= {};
  state.lineups[teamId][String(stage)] ||= {};
  const key = normalizeName(rider);
  if (value) state.lineups[teamId][String(stage)][key] = value;
  else delete state.lineups[teamId][String(stage)][key];
}

function captainCount(teamId, rider, exceptStage = null) {
  const key = normalizeName(rider);
  const stages = state.lineups?.[teamId] || {};
  return Object.entries(stages).reduce((sum, [stage, lineup]) => {
    if (exceptStage !== null && String(stage) === String(exceptStage)) return sum;
    return sum + (String(lineup?.[key] || "").toUpperCase() === "C" ? 1 : 0);
  }, 0);
}

function stageIsFilled(teamId, stageId) {
  const lineup = state.lineups?.[teamId]?.[String(stageId)] || {};
  const values = Object.values(lineup).map((value) => String(value).toUpperCase());
  const selected = values.filter((value) => value === "X" || value === "C").length;
  const hasCaptain = values.includes("C");
  return selected >= Number(state.settings.starters_per_stage || 9) && hasCaptain;
}

function formationScrollTarget(teamId) {
  return activePlayableStageId();
}

function renderFormationBoard() {
  const team = teamById($("#formation-team").value) || activeFormationTeam();
  $("#formation-team").disabled = false;
  if (!team) {
    $("#formation-timing").textContent = "";
    $("#formation-board").innerHTML = `<div class="empty-state">Prima completa l'asta.</div>`;
    return;
  }
  renderFormationTiming(activePlayableStageId());
  const options = ["X", "C", "1", "2", "3", "4", "5"];
  const captainLimit = Number(state.settings.captain_limit || 3);
  const target = formationScrollTarget(team.id);
  $("#formation-board").innerHTML = state.stages.filter((stage) => !isGeneralClassificationsStage(stage.id))
    .map((stage) => {
      const filled = stageIsFilled(team.id, stage.id);
      const isCurrent = String(stage.id) === String(target);
      const expanded = isCurrent || expandedFormationStages.has(String(stage.id));
      const start = parseDate(stage.start_time);
      const stageStarted = start && Date.now() >= start.getTime();
      const stageEditable = isAdmin || !stageStarted;
      const rows = !expanded
        ? ""
        : team.riders
        .map((rider) => {
          const status = lineupStatus(team.id, stage.id, rider.name);
          const out = String(status).trim() === "-";
          const captainUses = captainCount(team.id, rider.name, stage.id) + (status === "C" ? 1 : 0);
          return `
          <div class="formation-row ${out ? "blocked" : ""}">
            <strong>${riderNameWithColor(rider.name, team.color)}</strong>
            <span class="number">${out ? "Fuori gara" : `C: ${captainUses}/${captainLimit}`}</span>
            <div class="status-buttons" data-team="${team.id}" data-stage="${stage.id}" data-rider="${rider.name}">
              ${options
                .map((option) => {
                  const label = option;
                  const cls = option === "C" ? "captain" : option === "X" ? "starter" : "";
                  const captainBlocked = option === "C" && status !== "C" && captainCount(team.id, rider.name) >= captainLimit;
                  return `<button type="button" class="${cls} ${status === option ? "active" : ""}" data-status="${option}" ${
                    out || captainBlocked || !stageEditable ? "disabled" : ""
                  }>${label}</button>`;
                })
                .join("")}
            </div>
          </div>`;
        })
        .join("");
      return `
      <section class="formation-stage ${String(stage.id) === String(target) ? "scroll-target" : ""} ${expanded ? "expanded" : "collapsed"}" style="--team-color:${team.color}" data-stage="${stage.id}">
        <div class="formation-stage-head">
          <h3>${stage.name || `Tappa ${stage.id}`}</h3>
          <div class="formation-stage-actions">
            <span>${isCurrent ? (stageEditable ? "Tappa corrente" : "Tappa iniziata") : filled ? "Completa" : "Da completare"}</span>
            ${isCurrent ? "" : `<button type="button" data-action="toggle-formation-stage" data-stage="${stage.id}">${expanded ? "Comprimi" : "Espandi"}</button>`}
          </div>
        </div>
        <div class="formation-stage-body">${rows}</div>
      </section>`;
    })
    .join("");
  if (shouldScrollFormation) {
    if (currentView === "formation") {
      requestAnimationFrame(() => {
        $("#formation-board .scroll-target")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      shouldScrollFormation = false;
    }
  }
}

function renderFormationTiming(stageId) {
  const stage = state.stages.find((item) => String(item.id) === String(stageId));
  const start = parseDate(stage?.start_time);
  const nextStage = state.stages
    .map((item) => ({ ...item, start: parseDate(item.start_time) }))
    .filter((item) => item.start && item.start > new Date())
    .sort((a, b) => a.start - b.start)[0];
  const nextText =
    nextStage && String(nextStage.id) !== String(stageId) ? ` Prossima tappa tra ${formatDuration(nextStage.start.getTime() - Date.now())}.` : "";
  if (!start) {
    $("#formation-timing").textContent = `Partenza tappa attiva non impostata.${nextText}`;
    return;
  }
  const diffMs = Date.now() - start.getTime();
  $("#formation-timing").textContent =
    (diffMs >= 0 ? `Tappa attiva iniziata da ${formatDuration(diffMs)}.` : `Tappa attiva tra ${formatDuration(diffMs)}.`) +
    nextText;
}

function resultCodes(stage, rider) {
  const value = state.results?.[String(stage)]?.[normalizeName(rider)] || [];
  return Array.isArray(value) ? value.join(", ") : String(value || "");
}

function resultComments(stage, rider) {
  return state.result_comments?.[String(stage)]?.[normalizeName(rider)] || "";
}

function pointRuleMap() {
  return Object.fromEntries(state.point_rules.map((rule) => [String(rule.code).toUpperCase(), Number(rule.points || 0)]));
}

function scoringCodes(stage, rider) {
  return resultCodes(stage, rider)
    .split(",")
    .map((code) => code.trim().toUpperCase())
    .filter(Boolean);
}

function isClassificationCode(stage, code) {
  const normalized = String(code || "").toUpperCase();
  return (
    isGeneralClassificationsStage(stage) ||
    ["G", "GN", "B", "BN", "P", "PN", "V", "VN", "COMB", "R", "RN", "A", "AN", "C", "CN"].includes(normalized) ||
    isGeneralClassificationCode(normalized)
  );
}

function isGeneralClassificationsStage(stage) {
  return [GENERAL_CLASSIFICATIONS_STAGE_ID, "GEN"].includes(String(stage).toUpperCase());
}

function isGeneralClassificationCode(code) {
  const normalized = String(code || "").toUpperCase();
  return (
    normalized.startsWith("GEN") ||
    normalized.startsWith("BI") ||
    normalized.startsWith("PO") ||
    normalized.startsWith("VE") ||
    normalized.startsWith("AZ") ||
    normalized.startsWith("CI")
  );
}

function isAssignedPointsCode(code) {
  return String(code || "").toUpperCase().startsWith("PTS");
}

function codeBasePoints(code) {
  return pointRuleMap()[code] || 0;
}

function stageBasePoints(stage, rider) {
  return scoringCodes(stage, rider).reduce((sum, code) => sum + codeBasePoints(code), 0);
}

function scoringMultiplier(teamId, stage, rider, codes) {
  if (!codes.length) return "";
  if (codes.every((code) => code === "RIT" || isGeneralClassificationsStage(stage) || isAssignedPointsCode(code))) return 1;
  const status = lineupStatus(teamId, stage, rider);
  if (String(status).toUpperCase() === "C") return 2;
  if (String(status).toUpperCase() === "X") return 1;
  return 0;
}

function calculatedStagePoints(teamId, stage, rider) {
  const codes = scoringCodes(stage, rider);
  return codes.reduce((sum, code) => {
    const multiplier = code === "RIT" || isGeneralClassificationsStage(stage) || isAssignedPointsCode(code) ? 1 : scoringMultiplier(teamId, stage, rider, [code]) || 0;
    return sum + codeBasePoints(code) * multiplier;
  }, 0);
}

function riderHasJerseyCode(stage, rider) {
  return scoringCodes(stage, rider).some((code) => isClassificationCode(stage, code));
}

function orderedScoringRiders(stage) {
  const riders = allRiders();
  const byName = new Map(riders.map((rider) => [normalizeName(rider.name), rider]));
  const order = (state.scoring_order?.[String(stage)] || []).map(normalizeName);
  const ordered = [];
  order.forEach((name) => {
    if (byName.has(name)) {
      ordered.push(byName.get(name));
      byName.delete(name);
    }
  });
  const remaining = Array.from(byName.values()).sort((a, b) => normalizeName(a.name).localeCompare(normalizeName(b.name)));
  const jerseys = remaining.filter((rider) => riderHasJerseyCode(stage, rider.name));
  const rest = remaining.filter((rider) => !riderHasJerseyCode(stage, rider.name));
  return [...ordered, ...jerseys, ...rest];
}

function renderRiderDatalist() {
  const query = normalizeName($("#scoring-rider-input")?.value || "");
  if (!query) {
    $("#rider-suggestions").innerHTML = "";
    return;
  }
  $("#rider-suggestions").innerHTML = allRiders()
    .filter((rider) => normalizeName(rider.name).includes(query))
    .map((rider) => `<option value="${rider.name}"></option>`)
    .join("");
}

function splitCommentParts(comment) {
  return String(comment || "")
    .split(";")
    .map((part) => part.trim())
    .filter(Boolean);
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function commentForScoringEntry(stage, rider, code, index) {
  const parts = splitCommentParts(resultComments(stage, rider));
  const codePrefix = new RegExp(`^PCS\\s+${escapeRegExp(code)}\\s*:`, "i");
  const pcsComment = parts.find((part) => codePrefix.test(part));
  if (pcsComment) return pcsComment;
  const generic = parts.filter((part) => !/^PCS\s+\S+\s*:/i.test(part));
  return index === 0 ? generic.join("; ") : "";
}

function formationCommentForEntry(teamId, stage, rider, code) {
  const normalizedCode = String(code || "").toUpperCase();
  if (normalizedCode === "RIT" || isGeneralClassificationsStage(stage) || isAssignedPointsCode(normalizedCode)) return "";
  const status = String(lineupStatus(teamId, stage, rider) || "").toUpperCase();
  if (status === "C") return "Capitano";
  if (status !== "X") return "Non Schierato";
  return "";
}

function displayCommentForScoringEntry(stage, rider, code, index, teamId) {
  return formationCommentForEntry(teamId, stage, rider, code);
}

function setCommentForScoringEntry(stage, rider, code, index, value) {
  state.result_comments ||= {};
  state.result_comments[stage] ||= {};
  const parts = splitCommentParts(resultComments(stage, rider));
  const codePrefix = new RegExp(`^PCS\\s+${escapeRegExp(code)}\\s*:`, "i");
  const next = parts.filter((part) => !codePrefix.test(part));
  if (index === 0) {
    next.splice(0, next.length, ...next.filter((part) => /^PCS\s+\S+\s*:/i.test(part)));
  }
  if (value.trim()) next.push(value.trim());
  if (next.length) state.result_comments[stage][rider] = next.join("; ");
  else delete state.result_comments[stage][rider];
}

function scoringEntryPoints(teamId, stage, rider, code) {
  const multiplier = code === "RIT" || isGeneralClassificationsStage(stage) || isAssignedPointsCode(code) ? 1 : scoringMultiplier(teamId, stage, rider, [code]) || 0;
  return codeBasePoints(code) * multiplier;
}

const scoringSourceTypeOrder = { complementary: 0, stage: 1, jersey: 2, comb: 3, rit: 4, manual: 5 };
const jerseyCodes = new Set(["G", "GN", "B", "BN", "P", "PN", "V", "VN", "R", "RN", "A", "AN", "C", "CN"]);
const jerseyCodeOrder = ["GN", "BN", "PN", "VN", "G", "B", "P", "V", "RN", "AN", "CN", "R", "A", "C"];

function sourceOrderMap(stage) {
  const map = new Map();
  (state.scoring_source_order?.[String(stage)] || []).forEach((item, order) => {
    const key = `${normalizeName(item.rider)}|${String(item.code || "").toUpperCase()}`;
    if (!map.has(key)) map.set(key, { ...item, order });
  });
  return map;
}

function scoringSourceType(stage, code, comment = "") {
  const normalized = String(code || "").toUpperCase();
  const text = String(comment || "").toLowerCase();
  if (normalized === "RIT") return "rit";
  if (normalized === "COMB") return "comb";
  if (/^(C|CS)\d+$/.test(normalized) || text.includes("stage classification") || text.includes("team time trial")) return "stage";
  if (
    String(stage).toUpperCase() === "GEN" ||
    jerseyCodes.has(normalized) ||
    normalized.startsWith("GEN") ||
    normalized.startsWith("BI") ||
    normalized.startsWith("PO") ||
    normalized.startsWith("VE") ||
    normalized.startsWith("AZ") ||
    normalized.startsWith("CI")
  ) {
    return "jersey";
  }
  return "complementary";
}

function scoringCodeRank(code) {
  const match = String(code || "").match(/(\d+)$/);
  return match ? Number(match[1]) : 999;
}

function fallbackSourceOrder(entry) {
  if (entry.sourceType === "stage") return scoringCodeRank(entry.code);
  if (entry.sourceType === "jersey") {
    const jerseyIndex = jerseyCodeOrder.indexOf(String(entry.code || "").toUpperCase());
    return jerseyIndex === -1 ? 999 : jerseyIndex;
  }
  if (entry.sourceType === "complementary") {
    const code = String(entry.code || "").toUpperCase();
    let section = 90;
    if (code.startsWith("GPM1")) section = 0;
    else if (code.startsWith("HC")) section = 1;
    else if (code.startsWith("GPM2")) section = 2;
    else if (code.startsWith("GPM3")) section = 3;
    else if (code.startsWith("GPM4")) section = 4;
    else if (code.startsWith("TV")) section = 5;
    else if (code.startsWith("AB")) section = 6;
    return section * 1000 + scoringCodeRank(code);
  }
  return entry.riderOrder * 100 + entry.index;
}

function scoringEntries(stage) {
  const storedOrder = sourceOrderMap(stage);
  const riderOrder = new Map((state.scoring_order?.[String(stage)] || []).map((rider, index) => [normalizeName(rider), index]));
  return orderedScoringRiders(stage).flatMap((rider) =>
    scoringCodes(stage, rider.name).map((code, index) => ({
      rider,
      index,
      code,
      points: scoringEntryPoints(rider.teamId, stage, rider.name, code),
      comment: displayCommentForScoringEntry(stage, rider.name, code, index, rider.teamId),
      baseComment: commentForScoringEntry(stage, rider.name, code, index),
      captain: formationCommentForEntry(rider.teamId, stage, rider.name, code) === "Capitano",
    })),
  ).map((entry) => {
    const stored = storedOrder.get(`${normalizeName(entry.rider.name)}|${entry.code}`);
    const sourceType = stored?.source_type || scoringSourceType(stage, entry.code, entry.baseComment);
    return {
      ...entry,
      sourceType,
      sourceOrder: stored?.order ?? null,
      riderOrder: riderOrder.get(normalizeName(entry.rider.name)) ?? 9999,
    };
  }).sort(
    (a, b) =>
      (scoringSourceTypeOrder[a.sourceType] ?? 99) - (scoringSourceTypeOrder[b.sourceType] ?? 99) ||
      (a.sourceOrder ?? fallbackSourceOrder(a)) - (b.sourceOrder ?? fallbackSourceOrder(b)) ||
      a.riderOrder - b.riderOrder ||
      normalizeName(a.rider.name).localeCompare(normalizeName(b.rider.name)),
  );
}

function renderScoringEditor() {
  const stage = selectedScoringStage();
  renderPcsScoringLinks(stage);
  const entries = scoringEntries(stage);
  if (!allRiders().length) {
    $("#scoring-editor").innerHTML = `<tr><td colspan="5">Prima completa l'asta.</td></tr>`;
    return;
  }
  if (!entries.length) {
    $("#scoring-editor").innerHTML = `<tr><td colspan="5">Nessun punteggio per questa tappa.</td></tr>`;
    return;
  }
  $("#scoring-editor").innerHTML = entries
    .map(
      (entry) => `
      <tr data-rider="${entry.rider.name}" data-index="${entry.index}" data-code="${entry.code}">
        <td class="rider-cell">${riderNameWithColor(entry.rider.name, entry.rider.teamColor)}</td>
        <td class="number">${stage}</td>
        <td class="number ${entry.captain ? "captain-points" : ""}">${points(entry.points)}</td>
        <td><input data-field="code" value="${entry.code}" aria-label="Risultato" /></td>
        <td><input data-field="comments" value="${entry.comment}" aria-label="Commenti" /></td>
      </tr>`,
    )
    .join("");
}

function renderPcsScoringLinks(stage) {
  const el = $("#pcs-scoring-links");
  if (!el) return;
  if (isGeneralClassificationsStage(stage)) {
    el.innerHTML = "";
    return;
  }
  const classificationUrl = pcsStageUrl(stage);
  const complementaryUrl = `${classificationUrl}/info/complementary-results`;
  el.innerHTML = `
    <a href="${classificationUrl}" target="_blank" rel="noopener">PCS classifica</a>
    <a href="${complementaryUrl}" target="_blank" rel="noopener">PCS complementari</a>
  `;
}

function renderStandings() {
  const body = $("#standings-body");
  const toggle = $("#toggle-standings-teams");
  if (toggle) {
    const allOpen = computed.teams.length > 0 && computed.teams.every((team) => expandedTeams.has(team.id));
    toggle.textContent = allOpen ? "Comprimi Squadre" : "Espandi Squadre";
  }
  body.innerHTML = computed.teams.length
    ? computed.teams
        .map((team, index) => {
          const open = expandedTeams.has(team.id);
          const riders = computed.riders
            .filter((rider) => rider.team_id === team.id)
            .sort((a, b) => b.points - a.points || a.rider.localeCompare(b.rider));
          return `
        <article class="team-stage-card standings-team-card ${open ? "expanded" : ""}" style="--team-color:${team.color}" data-team="${team.id}">
          <button type="button" class="team-stage-head standings-team-summary" data-action="toggle-team-points" data-team="${team.id}" aria-label="${open ? "Comprimi" : "Espandi"} ${team.name}">
            <span class="number">${index + 1}</span>
            <span class="standings-team-name">
              <span class="team-stage-toggle" aria-hidden="true">${open ? "-" : "+"}</span>
              <span>${team.name}</span>
            </span>
            <span class="number standings-total">${points(team.points)}</span>
          </button>
          ${
            open
              ? `<div class="table-wrap compact standings-detail">
                  <table class="inner-table team-detail-table">
                    <thead><tr><th>Corridore</th><th class="number">Punti</th></tr></thead>
                    <tbody>
                      ${riders
                        .map(
                          (rider) =>
                            `<tr><td>${riderNameWithColor(rider.rider, rider.team_color)}</td><td class="number">${points(rider.points)}</td></tr>`,
                        )
                        .join("")}
                    </tbody>
                  </table>
                </div>`
              : ""
          }
        </article>`;
        })
        .join("")
    : `<div class="empty-state">Nessuna squadra d'asta.</div>`;
}

function selectedStageSummaryStage() {
  return String($("#stage-summary-stage")?.value || latestStageId());
}

function riderStagePoints(teamId, stage, rider) {
  return scoringCodes(stage, rider).reduce((sum, code) => sum + scoringEntryPoints(teamId, stage, rider, code), 0);
}

function renderStageSummary() {
  const board = $("#stage-summary-board");
  if (!board) return;
  const stage = selectedStageSummaryStage();
  const toggle = $("#toggle-stage-teams");
  if (toggle) {
    const allOpen = state.teams.length > 0 && state.teams.every((team) => expandedStageTeams.has(team.id));
    toggle.textContent = allOpen ? "Comprimi squadre" : "Espandi squadre";
  }
  if (!state.teams.length) {
    board.innerHTML = `<div class="empty-state">Prima completa l'asta.</div>`;
    return;
  }
  board.innerHTML = state.teams
    .map((team) => {
      const open = expandedStageTeams.has(team.id);
      const riderRows = team.riders
        .map((rider) => ({ rider: rider.name, points: riderStagePoints(team.id, stage, rider.name) }))
        .sort((a, b) => b.points - a.points || a.rider.localeCompare(b.rider));
      const total = riderRows.reduce((sum, rider) => sum + rider.points, 0);
      return `
        <article class="team-stage-card" style="--team-color:${team.color}" data-team="${team.id}">
          <button type="button" class="team-stage-head" data-action="toggle-stage-team" data-team="${team.id}">
            <span class="team-stage-title"><span class="team-stage-toggle" aria-hidden="true">${open ? "-" : "+"}</span>${team.name}</span>
            <strong>${points(total)}</strong>
          </button>
          ${
            open
              ? `<div class="table-wrap compact">
                  <table class="inner-table">
                    <thead><tr><th>Corridore</th><th class="number">Punti</th></tr></thead>
                    <tbody>
                      ${riderRows
                        .map((rider) => `<tr><td>${riderNameWithColor(rider.rider, team.color)}</td><td class="number">${points(rider.points)}</td></tr>`)
                        .join("")}
                    </tbody>
                  </table>
                </div>`
              : ""
          }
        </article>`;
    })
    .join("");
}

function renderAlbo() {
  $$("[data-albo-view]").forEach((button) => button.classList.toggle("active", button.dataset.alboView === currentAlboView));
  $$(".albo-pane").forEach((pane) => pane.classList.toggle("active", pane.id === `albo-${currentAlboView}`));
  $("#albo-editions").innerHTML = albo.editions.length
    ? [...albo.editions]
        .sort((a, b) => Number(b.year || 0) - Number(a.year || 0) || raceTitle(b.race_slug).localeCompare(raceTitle(a.race_slug)))
        .map((edition) => {
          const top = [1, 2, 3].map((rank) => (edition.standings.find((row) => row.rank === rank)?.team || "").toLowerCase());
          return `<tr><td>${edition.label}</td><td>${top[0]}</td><td>${top[1]}</td><td>${top[2]}</td></tr>`;
        })
        .join("")
    : `<tr><td colspan="4">Albo d'oro non disponibile.</td></tr>`;
  $("#albo-medals").innerHTML = albo.medal_table.length
    ? albo.medal_table
        .map(
          (row) =>
            `<tr><td>${String(row.name || "").toLowerCase()}</td><td class="number">${row.played}</td><td class="number">${row.first}</td><td class="number">${row.second}</td><td class="number">${row.third}</td></tr>`,
        )
        .join("")
    : `<tr><td colspan="5">Riepilogo non disponibile.</td></tr>`;
}

function attachEvents() {
  $$(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      currentView = tab.dataset.view;
      if (currentView === "formation") shouldScrollFormation = true;
      $$(".tab").forEach((item) => item.classList.toggle("active", item === tab));
      $$(".view").forEach((view) => view.classList.toggle("active", view.id === currentView));
      render();
    });
  });

  $("#save-state").addEventListener("click", saveState);
  $("#formation-team").addEventListener("change", (event) => {
    preferredTeamId = event.target.value;
    localStorage.setItem("fantacycling.team", preferredTeamId);
    shouldScrollFormation = true;
    renderFormationBoard();
  });
  $("#scoring-stage").addEventListener("change", () => {
    userPickedScoringStage = true;
    renderScoringEditor();
  });
  $("#stage-summary-stage").addEventListener("change", renderStageSummary);
  $("#toggle-stage-teams").addEventListener("click", () => {
    const allOpen = state.teams.length > 0 && state.teams.every((team) => expandedStageTeams.has(team.id));
    if (allOpen) expandedStageTeams.clear();
    else state.teams.forEach((team) => expandedStageTeams.add(team.id));
    renderStageSummary();
  });
  $("#toggle-standings-teams").addEventListener("click", () => {
    const allOpen = computed.teams.length > 0 && computed.teams.every((team) => expandedTeams.has(team.id));
    if (allOpen) expandedTeams.clear();
    else computed.teams.forEach((team) => expandedTeams.add(team.id));
    renderStandings();
  });
  $("#fetch-pcs-scoring").addEventListener("click", fetchPcsScoring);
  $("#add-scoring-code").addEventListener("click", addScoringCode);
  $("#scoring-rider-input").addEventListener("input", renderRiderDatalist);
  $("#check-startlist").addEventListener("click", checkStartlistAmbiguities);

  $("#edition-select").addEventListener("change", selectEdition);
  $("#budget-input").addEventListener("change", (event) => {
    state.settings.team_budget = Number(event.target.value);
    state.teams.forEach((team) => (team.budget ||= state.settings.team_budget));
    render();
  });
  $("#starters-input").addEventListener("change", (event) => {
    state.settings.starters_per_stage = Number(event.target.value);
  });
  $("#roster-target-input").addEventListener("change", (event) => {
    state.settings.target_riders_per_team = Number(event.target.value);
    renderStandings();
  });
  $("#captain-limit-input").addEventListener("change", (event) => {
    state.settings.captain_limit = Number(event.target.value);
    renderFormationBoard();
  });

  $("#stage-editor").addEventListener("input", (event) => {
    if (!isAdmin) return;
    const row = event.target.closest("tr");
    const stage = state.stages[Number(row.dataset.index)];
    stage[event.target.dataset.field] = event.target.value;
  });

  $("#points-editor").addEventListener("input", (event) => {
    if (!isAdmin) return;
    const row = event.target.closest("tr");
    const rule = state.point_rules[Number(row.dataset.index)];
    if (event.target.dataset.field === "code") rule.code = event.target.value.toUpperCase();
    if (event.target.dataset.field === "points") rule.points = Number(event.target.value);
  });

  $("#points-editor").addEventListener("click", (event) => {
    if (!isAdmin || event.target.dataset.action !== "delete-rule") return;
    const row = event.target.closest("tr");
    state.point_rules.splice(Number(row.dataset.index), 1);
    renderPointsEditor();
  });

  $("#add-rule").addEventListener("click", () => {
    if (!isAdmin) return;
    state.point_rules.push({ code: "NEW", points: 0 });
    renderPointsEditor();
  });

  $("#auction-board").addEventListener("input", (event) => {
    if (!canEditAuction()) return;
    const wrapper = event.target.closest(".team-editor");
    if (!wrapper) return;
    const team = teamById(wrapper.dataset.team);
    if (!team) return;
    if (event.target.dataset.field === "name") team.name = event.target.value;
    if (event.target.dataset.field === "color") team.color = event.target.value;
    if (event.target.dataset.field === "budget") team.budget = Number(event.target.value);
    const riderRow = event.target.closest(".rider-edit-row");
    if (riderRow) {
      const rider = team.riders.find((item) => item.id === riderRow.dataset.rider);
      if (event.target.dataset.field === "rider-name") rider.name = normalizeName(event.target.value);
      if (event.target.dataset.field === "rider-price") rider.price = Number(event.target.value);
    }
    const spent = team.riders.reduce((sum, rider) => sum + Number(rider.price || 0), 0);
    const budget = Number(team.budget || state.settings.team_budget || 250);
    wrapper.querySelector(".budget-counter").textContent = `Crediti residui: ${points(budget - spent)}`;
  });

  $("#auction-board").addEventListener("click", (event) => {
    const action = event.target.dataset.action;
    if (!action || !canEditAuction()) return;
    const wrapper = event.target.closest(".team-editor");
    const team = teamById(wrapper.dataset.team);
    if (action === "add-rider") {
      team.riders.push({ id: `${team.id}-${crypto.randomUUID()}`, name: "NUOVO CORRIDORE", price: 0 });
    }
    if (action === "delete-rider") {
      const riderRow = event.target.closest(".rider-edit-row");
      team.riders = team.riders.filter((rider) => rider.id !== riderRow.dataset.rider);
    }
    if (action === "delete-team") {
      state.teams = state.teams.filter((item) => item.id !== team.id);
      delete state.lineups[team.id];
    }
    hydrateControls();
    render();
  });

  $("#add-team").addEventListener("click", () => {
    if (!canEditAuction()) return;
    const id = `team-${crypto.randomUUID().slice(0, 8)}`;
    state.teams.push({ id, name: "nuova squadra", color: nextTeamColor(), budget: state.settings.team_budget || 250, riders: [] });
    hydrateControls();
    render();
  });

  $("#formation-board").addEventListener("click", (event) => {
    const toggle = event.target.closest("button[data-action='toggle-formation-stage']");
    if (toggle) {
      const stageId = String(toggle.dataset.stage);
      if (expandedFormationStages.has(stageId)) expandedFormationStages.delete(stageId);
      else expandedFormationStages.add(stageId);
      shouldScrollFormation = false;
      renderFormationBoard();
      return;
    }
    const button = event.target.closest("button[data-status]");
    if (!button) return;
    if (button.disabled) return;
    const group = button.closest(".status-buttons");
    const current = lineupStatus(group.dataset.team, group.dataset.stage, group.dataset.rider);
    setLineupStatus(group.dataset.team, group.dataset.stage, group.dataset.rider, current === button.dataset.status ? "" : button.dataset.status);
    renderFormationBoard();
  });

  $("#scoring-editor").addEventListener("input", (event) => {
    if (!["code", "comments"].includes(event.target.dataset.field)) return;
    const stage = selectedScoringStage();
    const row = event.target.closest("tr");
    const rider = normalizeName(row.dataset.rider);
    const index = Number(row.dataset.index || 0);
    state.results[stage] ||= {};
    const codes = Array.isArray(state.results[stage]?.[rider]) ? state.results[stage][rider] : [];
    const oldCode = String(row.dataset.code || codes[index] || "").toUpperCase();
    if (event.target.dataset.field === "code") {
      const code = event.target.value.trim().toUpperCase();
      if (code) codes[index] = code;
      else codes.splice(index, 1);
      if (codes.length) state.results[stage][rider] = codes;
      else delete state.results[stage][rider];
      row.dataset.code = code || oldCode;
    }
    if (event.target.dataset.field === "comments") {
      const savedComment = event.target.value
        .split(";")
        .map((part) => part.trim())
        .filter((part) => part && !["Capitano", "Non Schierato"].includes(part))
        .join("; ");
      setCommentForScoringEntry(stage, rider, oldCode, index, savedComment);
    }
  });

  $("#standings-body").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action='toggle-team-points']");
    if (!button) return;
    if (expandedTeams.has(button.dataset.team)) expandedTeams.delete(button.dataset.team);
    else expandedTeams.add(button.dataset.team);
    renderStandings();
  });

  $("#stage-summary-board").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action='toggle-stage-team']");
    if (!button) return;
    if (expandedStageTeams.has(button.dataset.team)) expandedStageTeams.delete(button.dataset.team);
    else expandedStageTeams.add(button.dataset.team);
    renderStageSummary();
  });

  $$("[data-albo-view]").forEach((button) => {
    button.addEventListener("click", () => {
      currentAlboView = button.dataset.alboView;
      renderAlbo();
    });
  });
  $("#reset-workbook").addEventListener("click", async () => {
    const response = await fetch("/api/import-workbook", { method: "POST" });
    const payload = await response.json();
    if (!response.ok) {
      toast(payload.error || "Importazione fallita");
      return;
    }
    cleanState(payload);
    hydrateControls();
    render();
    toast("Excel ripristinato");
  });

  $("#download-stage-times").addEventListener("click", downloadStageTimes);
  $("#new-tour").addEventListener("click", openNewTourDialog);
  $("#delete-tour").addEventListener("click", deleteCurrentTour);
  $("#import-history").addEventListener("click", importHistory);
  $("#new-tour-cancel").addEventListener("click", () => $("#new-tour-dialog").close());
  $("#new-tour-create").addEventListener("click", createNewTour);
  $("#admin-toggle").addEventListener("click", openAdminDialog);
  $("#admin-cancel").addEventListener("click", () => $("#admin-dialog").close());
  $("#admin-login").addEventListener("click", adminLogin);
  $("#admin-logout").addEventListener("click", adminLogout);
}

async function importHistory() {
  if (!isAdmin) return;
  toast("Importo edizioni storiche...");
  const response = await fetch("/api/admin/import-history", { method: "POST" });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Import storico fallito");
    return;
  }
  tours = payload.tours || tours;
  fillEditionSelect();
  toast(`Edizioni storiche importate: ${payload.count}`);
}

async function downloadStageTimes() {
  if (!isAdmin) return;
  toast("Scarico date PCS per tutte le tappe...");
  const response = await fetch("/api/pcs/stages", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ race: state.meta.race_slug, year: Number(state.meta.year) }),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Download PCS fallito");
    return;
  }
  cleanState(payload.state);
  hydrateControls();
  render();
  const errors = payload.errors?.length || 0;
  toast(`Date PCS scaricate: ${payload.downloaded.length}${errors ? `, errori: ${errors}` : ""}`);
}

async function fetchPcsScoring() {
  const stage = selectedScoringStage();
  toast("Scarico punteggi PCS...");
  const response = await fetch("/api/pcs/scoring", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ race: state.meta.race_slug, year: Number(state.meta.year), stage: Number(stage) }),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Download punteggi PCS fallito");
    return;
  }
  cleanState(payload.state);
  hydrateControls();
  $("#scoring-stage").value = stage;
  render();
  const unmatched = payload.unmatched?.length || 0;
  const skipped = payload.skipped?.length || 0;
  toast(`Aggiunti ${payload.applied.length} codici PCS${unmatched ? `; ${unmatched} non trovati` : ""}${skipped ? `; ${skipped} gia presenti` : ""}`);
}

async function checkStartlistAmbiguities() {
  if (!isAdmin) return;
  const note = $("#startlist-check-note");
  note.textContent = "Controllo startlist PCS in corso...";
  const response = await fetch("/api/pcs/startlist-check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ race: state.meta.race_slug, year: Number(state.meta.year) }),
  });
  const payload = await response.json();
  if (!response.ok) {
    note.textContent = payload.error || "Controllo startlist fallito";
    toast("Controllo startlist fallito");
    return;
  }
  const warnings = payload.warnings || [];
  const unmatched = payload.unmatched || [];
  if (!warnings.length && !unmatched.length) {
    note.textContent = `Startlist PCS controllata: ${payload.startlist_count} corridori, nessuna ambiguità.`;
    toast("Startlist senza ambiguità");
    return;
  }
  note.innerHTML = `
    <strong>Avvisi startlist PCS</strong>
    <ul>
      ${[...warnings, ...unmatched].map((item) => `<li>${item.rider}: ${item.message}</li>`).join("")}
    </ul>`;
  toast(`Avvisi startlist: ${warnings.length + unmatched.length}`);
}

async function selectEdition(event) {
  const tourId = event?.target?.value || $("#edition-select").value;
  if (!tourId || tourId === state.meta.tour_id) return;
  editionLoading = true;
  $("#edition-select").disabled = true;
  let response;
  let payload;
  try {
    response = await fetch("/api/tours/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tour_id: tourId }),
    });
    payload = await response.json();
  } catch {
    editionLoading = false;
    hydrateControls();
    toast("Cambio edizione fallito");
    return;
  }
  editionLoading = false;
  if (!response.ok) {
    toast(payload.error || "Edizione non trovata");
    hydrateControls();
    return;
  }
  cleanState(payload);
  hydrateControls();
  render();
  toast("Edizione caricata");
}

async function deleteCurrentTour() {
  if (!isAdmin) return;
  const response = await fetch("/api/admin/delete-tour", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tour_id: state.meta.tour_id }),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Eliminazione fallita");
    return;
  }
  cleanState(payload);
  hydrateControls();
  render();
  toast("Fanta-giro eliminato");
}

function addScoringCode() {
  const rider = normalizeName($("#scoring-rider-input").value);
  const code = normalizeName($("#scoring-code-input").value);
  const known = allRiders().find((item) => normalizeName(item.name) === rider);
  if (!known || !code) {
    toast("Scegli corridore e codice");
    return;
  }
  const stage = selectedScoringStage();
  state.results[stage] ||= {};
  const codes = code
    .split(",")
    .map((item) => item.trim().toUpperCase())
    .filter(Boolean);
  state.results[stage][normalizeName(known.name)] ||= [];
  codes.forEach((item) => {
    if (!state.results[stage][normalizeName(known.name)].includes(item)) state.results[stage][normalizeName(known.name)].push(item);
  });
  $("#scoring-rider-input").value = "";
  $("#scoring-code-input").value = "";
  renderScoringEditor();
  toast("Codice aggiunto");
}

function openNewTourDialog() {
  if (!isAdmin) return;
  const race = state.meta.race_slug || "tour-de-france";
  const year = Number(state.meta.year || new Date().getFullYear());
  $("#new-tour-race").value = race;
  $("#new-tour-year").value = year;
  $("#new-tour-stages").value = state.stages.length || 21;
  $("#new-tour-dialog").showModal();
}

async function createNewTour() {
  if (!isAdmin) return;
  const response = await fetch("/api/admin/new-tour", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      race_slug: $("#new-tour-race").value,
      year: Number($("#new-tour-year").value),
      stage_count: Number($("#new-tour-stages").value),
      team_budget: Number($("#budget-input").value || 250),
      target_riders_per_team: Number($("#roster-target-input").value || 14),
      starters_per_stage: Number($("#starters-input").value || 9),
      captain_limit: Number($("#captain-limit-input").value || 3),
    }),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Creazione fallita");
    return;
  }
  cleanState(payload);
  $("#new-tour-dialog").close();
  hydrateControls();
  render();
  toast("Nuovo fanta-giro creato");
}

function openAdminDialog() {
  $("#admin-password").value = "";
  $("#admin-status-text").textContent = isAdmin ? "Admin attivo." : "Inserisci la password admin.";
  $("#admin-logout").hidden = !isAdmin;
  $("#admin-password").hidden = isAdmin;
  $("#admin-login").hidden = isAdmin;
  $("#admin-dialog").showModal();
}

async function adminLogin() {
  const response = await fetch("/api/admin/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: $("#admin-password").value }),
  });
  const payload = await response.json();
  if (!response.ok) {
    toast(payload.error || "Login admin fallito");
    return;
  }
  isAdmin = Boolean(payload.enabled);
  $("#admin-dialog").close();
  await loadState();
  toast("Admin attivo");
}

async function adminLogout() {
  await fetch("/api/admin/logout", { method: "POST" });
  isAdmin = false;
  $("#admin-dialog").close();
  await loadState();
  toast("Admin spento");
}

attachEvents();
loadState();
