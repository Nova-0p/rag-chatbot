/* The report workspace: loads the report, polls while it is running, and draws every panel. */
(() => {
  const { animate, stagger } = window.Motion || {};
  const calm = !animate || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const WORK = document.getElementById("work");
  const ID = WORK.dataset.report;
  const BASE = WORK.dataset.api || "/api/research/" + ID;
  const READ_ONLY = WORK.dataset.readonly === "yes";  // an example report (app/examples.py): nothing can change
  const BUSY = ["planning", "researching", "revising"];
  const STATUS = {
    planning: "Planning", awaiting_outline: "Needs your review", researching: "Researching", revising: "Revising",
    ready: "Ready", failed: "Failed", blocked: "Blocked", interrupted: "Paused",
  };
  const DOING = { search: "searching", read: "reading", write: "writing", verify: "checking" };
  const STAGE = { plan: 0, search: 2, read: 3, write: 4, verify: 5, done: 5, assemble: 6 };

  const state = {
    report: null,
    cursor: 0,        // progress events already received
    log: [],
    live: {},         // section id -> the step it is on now (search, read, write, verify)
    stage: 0,         // which box of the waiting diagram is lit
    tab: "outline",
    drawn: "",
    draft: null,      // outline being edited
    fresh: [],        // sections changed by the last run
    wasBusy: false,
    chatFor: null,
    quiet: false,     // redraw the report without the entrance animation (conflict highlights changed)
    collapsed: new Set(),  // report sections folded shut
    ins: { toneFilter: "all", analysing: false, error: "", openSource: null },
    cf: {             // the Conflicts tab
      pick: {},       // conflict id -> the source the user picked (a claim id, or "both")
      running: false,
      busy: {},       // conflict id -> "apply" | "find" | "dismiss" while a request runs
      error: "",
      autoKey: "",    // the report version + scope the last automatic run was for (never loop on a failure)
      showDismissed: false,
    },
  };

  const $ = (selector, root = document) => root.querySelector(selector);
  const sheet = $("#sheet");
  const side = $("#side");
  const pop = $("#pop");
  const composer = $("#composer");

  function esc(text) {
    const div = document.createElement("div");
    div.textContent = text ?? "";
    return div.innerHTML;
  }

  // what the renderers in insights.js need from this file (function declarations are hoisted)
  const helpers = { esc, citeLabel: (n) => citeLabel(n), plainTitle: (t) => plainTitle(t), when: (iso) => when(iso),
    scale: (a, b) => scale(a, b), toneClass: (l) => toneClass(l) };

  async function api(path, options = {}) {
    if (options.body) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(options.body);
    }
    if (READ_ONLY && (options.method || "GET") !== "GET") {
      throw new Error("This is an example report. Start your own report to try this.");
    }
    const response = await fetch(BASE + path, options);
    if (response.status === 401) { location.href = "/auth"; return {}; }
    const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Request failed");
    return data;
  }

  function enter(items) {
    if (calm || !items.length) return;
    animate(items, { opacity: [0, 1], y: [8, 0] }, { delay: stagger(0.04), duration: 0.32 });
  }

  // ---------------------------------------------------------------- loading and polling
  // One poll at a time: a click that calls load() while a request is out waits for it, then polls once more.
  let pollTimer = null;
  let loading = false;
  let loadAgain = false;

  async function load() {
    clearTimeout(pollTimer);
    if (loading) { loadAgain = true; return; }
    loading = true;
    let report;
    try {
      report = await api("?after=" + state.cursor);
    } catch (error) {
      loading = false;
      // A dropped request must not end a running report's page: keep what is shown and try again.
      if (state.report) pollTimer = setTimeout(load, 3000);
      else sheet.innerHTML = `<p class="notice bad">${esc(error.message)}</p>`;
      return;
    }
    loading = false;
    for (const event of report.events) {
      state.log.push(event);
      if (event.stage in STAGE) state.stage = STAGE[event.stage];
      if (event.section) {
        if (event.stage === "done") delete state.live[event.section];
        else state.live[event.section] = event.stage;
      }
    }
    state.cursor += report.events.length;

    const busy = BUSY.includes(report.status);
    if (!busy) state.live = {};
    if (report.status === "planning") state.stage = 0;
    if (state.wasBusy && report.status === "ready") {
      // A revision points at what it changed. A first draft does not: its sections appeared one by one.
      const last = report.history[report.history.length - 1];
      state.fresh = last && last.kind === "revision" ? last.changed.map((change) => change.id) : [];
    }
    state.wasBusy = busy;
    state.report = report;
    draw();
    if (loadAgain) { loadAgain = false; load(); }
    else if (busy) pollTimer = setTimeout(load, 1000);
    else if ((report.post || {}).state === "running") pollTimer = setTimeout(load, 2000);  // analysing in the background
  }

  function draw() {
    const report = state.report;
    drawHeader();
    drawWait();
    if (state.tab === "outline" || state.tab === "activity") drawSide();
    const key = [report.status, report.updated_at, JSON.stringify(state.live), report.analysis?.created_at, report.session_id, conflictKey(),
      JSON.stringify(report.post || {}), [...state.collapsed].join()].join("|");
    if (key === state.drawn) return;
    state.drawn = key;
    drawSheet();
    drawSide();
    composer.hidden = READ_ONLY || report.status !== "ready";
    autoCheckConflicts();
  }

  function drawHeader() {
    const report = state.report;
    const pill = $("#r-status");
    pill.textContent = STATUS[report.status] || report.status;
    pill.className = "pill " + ({ ready: "ok", failed: "bad", blocked: "bad" }[report.status] || "live");
    const sources = Object.keys(report.numbers).length;
    $("#r-meta").innerHTML = [
      report.outline.length ? `<span class="pill">${report.outline.length} sections</span>` : "",
      sources ? `<span class="pill">${sources} sources</span>` : "",
      report.trust ? `<span class="pill ok" title="Supported claims, source quality and source variety">trust ${Math.round(report.trust * 100)}%</span>` : "",
    ].join("");
  }

  // ---------------------------------------------------------------- waiting card
  let factTimer = null;
  let factIndex = Math.floor(Math.random() * 1000);

  function nextFact() {
    const facts = window.PILOT_FACTS || [];
    if (!facts.length) return;
    const box = $("#wait-fact");
    factIndex = (factIndex + 1) % facts.length;
    box.textContent = facts[factIndex];
    if (!calm) animate(box, { opacity: [0, 1], y: [6, 0] }, { duration: 0.4 });
  }

  function drawWait() {
    const report = state.report;
    const card = $("#wait");
    const busy = BUSY.includes(report.status);
    card.hidden = !busy;
    if (!busy) {
      clearInterval(factTimer);
      factTimer = null;
      return;
    }
    if (!factTimer) {
      nextFact();
      factTimer = setInterval(nextFact, 7000);
    }
    // Sections run in parallel and their events interleave: show the step the slowest one is on, so the
    // diagram moves forward instead of jumping between steps.
    const steps = Object.values(state.live).map((step) => STAGE[step]).filter((step) => step !== undefined);
    const stage = steps.length ? Math.min(...steps) : state.stage;
    for (const node of card.querySelectorAll(".w-node")) {
      const index = Number(node.dataset.stage);
      node.classList.toggle("on", index === stage);
      node.classList.toggle("was", index < stage);
    }
    const packet = $("#w-packet");
    const x = 50 + stage * 100;
    if (calm) packet.setAttribute("cx", x);
    else animate(packet, { cx: x }, { duration: 0.6, easing: [0.22, 1, 0.36, 1] });

    const last = state.log[state.log.length - 1];
    const done = Object.values(report.sections).filter((s) => !state.live[s.id]).length;
    const total = report.outline.length;
    const progress = total && report.status === "researching" ? ` · ${Math.min(done, total)} of ${total} sections written` : "";
    $("#wait-status").innerHTML = `<b>${STATUS[report.status]}</b> ${esc(last ? last.message : "Starting")}${progress}`;
  }

  // ---------------------------------------------------------------- the report itself
  function drawSheet() {
    const report = state.report;
    let html = "";
    if (report.status === "blocked") html += `<p class="notice bad">${esc(report.error)}</p>`;
    if (report.status === "failed") html += `<p class="notice bad">The run failed: ${esc(report.error)}</p>`;
    if (report.status === "ready" && report.error) html += `<p class="notice">The last run stopped early: ${esc(report.error)}</p>`;
    if (report.status === "interrupted") {
      html += `<p class="notice">This run was cut off, probably by a server restart. The work so far is saved.
        <button class="btn small" data-resume>Resume from checkpoint</button></p>`;
    }
    if (report.status === "awaiting_outline") html += outlineEditor();
    else html += reportBody();

    const arrived = patchSheet(html);
    watchSections();
    if (state.fresh.length) {
      for (const id of state.fresh) $("#sec-" + id)?.classList.add("fresh");
      $("#sec-" + state.fresh[0])?.scrollIntoView({ block: "start" });
      state.fresh = [];
    } else if (arrived) {
      enter(arrived);
    } else if (!BUSY.includes(report.status) && !state.quiet) {
      enter(sheet.querySelectorAll(".sec, .outline-item"));
    }
    state.quiet = false;
  }

  // Swap in only the blocks whose HTML changed, so a finished section stays put (scroll position, text
  // selection, no flicker) while the others are still being written. Returns the sections that just got their
  // text, or null when the page had to be redrawn whole (its blocks were added, removed or reordered).
  const drawnHtml = new WeakMap();
  function patchSheet(html) {
    const box = document.createElement("div");
    box.innerHTML = html;
    const next = [...box.children];
    const now = [...sheet.children];
    for (const block of next) drawnHtml.set(block, block.outerHTML);
    if (next.length !== now.length || !next.every((block, i) => block.id && block.id === now[i].id)) {
      sheet.replaceChildren(...next);
      return null;
    }
    const arrived = [];
    next.forEach((block, i) => {
      if (drawnHtml.get(now[i]) === drawnHtml.get(block)) return;
      if (now[i].querySelector(".skel") && !block.querySelector(".skel")) arrived.push(block);
      now[i].replaceWith(block);
    });
    return arrived;
  }

  // Highlight the section being read in the Outline tab.
  let spy = null;
  function markHere() {
    for (const link of side.querySelectorAll(".toc-link")) link.classList.toggle("here", link.getAttribute("href") === "#" + state.here);
  }
  function watchSections() {
    spy?.disconnect();
    if (!("IntersectionObserver" in window)) return;
    spy = new IntersectionObserver((entries) => {
      for (const entry of entries) if (entry.isIntersecting) state.here = entry.target.id;
      markHere();
    }, { root: $("#scroll"), rootMargin: "-8% 0px -72% 0px" });
    for (const section of sheet.querySelectorAll(".sec")) spy.observe(section);
  }

  // Executive Summary, the researched sections, then the sections built from the conflict check and the analysis,
  // then the Conclusion and the references.
  function reportBody() {
    const report = state.report;
    const closing = report.outline.filter((item) => item.role === "conclusion");
    const main = report.outline.filter((item) => !closing.includes(item));
    let n = main.length;
    const derived = window.Insights ? window.Insights.derivedSections(report, helpers).map((part) => {
      n += 1;
      return foldable(part.id, `${n}. ${part.title}`, `<div class="sec-body">${part.body}</div>`,
        '<span class="pill" title="Built from the conflict check and the analysis, not written separately">from analysis</span>');
    }).join("") : "";
    return main.map((item, i) => sectionHtml(item, i)).join("") + derived
      + closing.map((item) => sectionHtml(item, n++)).join("") + references();
  }

  function foldable(id, title, body, badges, extraClass = "") {
    const shut = state.collapsed.has(id);
    return `<section class="sec ${extraClass} ${shut ? "shut" : ""}" id="sec-${id}">
      <div class="sec-head">
        <button type="button" class="fold" data-fold="${id}" aria-expanded="${!shut}" aria-controls="body-${id}" title="${shut ? "Expand" : "Collapse"} section">
          <svg class="icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button>
        <h2>${esc(title)}</h2>${badges}
      </div><div id="body-${id}" ${shut ? "hidden" : ""}>${body}</div></section>`;
  }

  // "searching", "reading" ... for a section that is being worked on, else undefined.
  function doingNow(id) {
    const step = state.live[id];
    return step && (DOING[step] || step);
  }

  function skeleton() {
    return '<div class="sec-body">' + '<div class="skel"></div>'.repeat(4) + "</div>";
  }

  function sectionHtml(item, index) {
    const report = state.report;
    const section = report.sections[item.id];
    const doing = doingNow(item.id);
    const waiting = !section && BUSY.includes(report.status);
    let body = skeleton();
    if (section) body = `<div class="sec-body">${paragraphs(section) || `<p class="hint">${esc(section.note)}</p>`}</div>`;
    else if (!waiting) body = '<div class="sec-body"><p class="hint">Not written yet.</p></div>';

    const synthesis = item.kind === "synthesis";
    const actions = synthesis
      ? `<button type="button" data-act="regenerate" data-id="${item.id}">Regenerate from the report</button>
          <button type="button" data-act="rewrite" data-id="${item.id}">Rewrite with instructions</button>`
      : `<button type="button" data-act="expand" data-id="${item.id}">More detail</button>
          <button type="button" data-act="replace_sources" data-id="${item.id}">Find better sources</button>
          <button type="button" data-act="rewrite" data-id="${item.id}">Rewrite with instructions</button>
          <button type="button" data-act="regenerate" data-id="${item.id}">Regenerate</button>`;
    const tools = report.status === "ready" && section && !READ_ONLY ? `<details class="menu">
        <summary class="icon-btn" aria-label="Change this section" title="Change this section">
          <svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>
        </summary>
        <div class="menu-list">
          ${actions}
          <button type="button" class="danger" data-act="remove" data-id="${item.id}">Remove section</button>
        </div></details>` : "";
    const removed = section && section.stats.dropped
      ? `<span class="pill" title="Sentences removed because their source did not back them">${section.stats.dropped} removed</span>` : "";
    const stale = synthesis && section && section.stale
      ? `<button type="button" class="pill warn pill-btn" data-act="regenerate" data-id="${item.id}" title="The sections it summarises changed. Click to write it again.">out of date · update</button>` : "";
    const badges = `${synthesis ? '<span class="pill" title="Written from the verified sentences of the other sections">from the report</span>' : ""}
        ${doing ? `<span class="pill live">${doing}</span>` : ""}
        ${section && section.version > 1 ? `<span class="pill">v${section.version}</span>` : ""}
        ${stale}${removed}${tools}`;
    return foldable(item.id, `${index + 1}. ${item.title}`, body, badges, `${doing ? "busy" : ""} ${synthesis ? "synth" : ""}`);
  }

  // The brackets are part of the text, so copied, printed and spoken citations read "[5][6]", never "56".
  function citeLabel(n) {
    return `[${n}]`;
  }

  function paragraphs(section) {
    const numbers = state.report.numbers;
    const groups = {};
    const flagged = conflictMarks(section);
    section.claims.forEach((claim, i) => {
      const chips = claim.source_ids.filter((sid) => numbers[sid]).map((sid) =>
        `<a class="cite" href="#" data-sec="${section.id}" data-claim="${i}" data-sid="${sid}" aria-label="Source ${numbers[sid]}">${citeLabel(numbers[sid])}</a>`).join("");
      const end = /[.!?]$/.test(claim.text) ? claim.text.slice(-1) : "";
      const text = end ? claim.text.slice(0, -1) : claim.text;
      const marks = flagged[i] || [];
      const mark = marks.length
        ? ` cf-mark" data-cf="${marks[0].id}" tabindex="0" role="button" title="${marks.map((m) => `Conflict ${m.label}`).join(", ")} - click to view" aria-label="${esc(text)}. Conflict ${marks.map((m) => m.label).join(", ")}, press Enter to view`
        : "";
      (groups[claim.para] ||= []).push(`<span class="c ${claim.status}${mark}" id="cl-${section.id}-${i}">${esc(text)}</span> ${chips}${end}`);
    });
    return Object.values(groups).map((lines) => `<p>${lines.join(" ")}</p>`).join("");
  }

  function references() {
    const report = state.report;
    const ids = Object.keys(report.numbers);
    if (!ids.length) return "";
    return `<section class="refs" id="refs"><h2>References</h2><ol>${ids.map((sid) => {
      const source = report.sources[sid];
      return `<li id="ref-${report.numbers[sid]}"><a href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">${esc(plainTitle(source.title))}</a> (${esc(source.domain)})
        <span class="ref-dates">${esc(window.Insights ? window.Insights.dates(source) : "")}</span></li>`;
    }).join("")}</ol></section>`;
  }

  // ---------------------------------------------------------------- human step 1: the outline
  function outlineEditor() {
    if (!state.draft) state.draft = state.report.outline.map((item) => ({ ...item }));
    const last = state.draft.length - 1;
    return `<div class="outline-edit">
      <p>This is the plan. Rename, reorder, remove or add sections, then approve it. Nothing is researched until you do.</p>
      ${state.draft.map((item, i) => `<div class="outline-item">
        <span class="num">${i + 1}</span>
        <div><input class="input" data-title="${i}" value="${esc(item.title)}" maxlength="120" aria-label="Section ${i + 1} title">
          <div class="qs">${esc((item.questions || []).join("  ·  "))}</div></div>
        <div class="acts">
          <button class="icon-btn" data-move="${i}" data-by="-1" aria-label="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
          <button class="icon-btn" data-move="${i}" data-by="1" aria-label="Move down" ${i === last ? "disabled" : ""}>↓</button>
          <button class="icon-btn" data-drop="${i}" aria-label="Remove section" title="Remove section">✕</button>
        </div></div>`).join("")}
      <div class="outline-foot">
        <button class="btn primary" data-approve>Approve and start research</button>
        <button class="btn" data-add>Add a section</button>
      </div></div>`;
  }

  function redrawOutline() {
    state.drawn = "";
    draw();
  }

  // ---------------------------------------------------------------- clicks
  sheet.addEventListener("input", (event) => {
    const index = event.target.dataset.title;
    if (index !== undefined) state.draft[index].title = event.target.value;
  });

  sheet.addEventListener("click", async (event) => {
    const target = event.target.closest("button, a.cite");
    if (target && target.dataset.fold) {
      const id = target.dataset.fold;
      if (state.collapsed.has(id)) state.collapsed.delete(id); else state.collapsed.add(id);
      state.quiet = true;
      state.drawn = "";
      draw();
      $(`[data-fold="${id}"]`)?.focus();
      return;
    }
    if (target && target.dataset.openConflict) { openCompare(target.dataset.openConflict); return; }
    if (target && target.matches("a.cite") && !target.dataset.sid) { event.preventDefault(); goTo(target.getAttribute("href").slice(1)); return; }
    if (!target) return;
    const data = target.dataset;

    if (target.matches("a.cite")) {
      event.preventDefault();
      showEvidence(target);
    } else if (data.move !== undefined) {
      const from = Number(data.move), to = from + Number(data.by);
      [state.draft[from], state.draft[to]] = [state.draft[to], state.draft[from]];
      redrawOutline();
    } else if (data.drop !== undefined) {
      if (state.draft.length > 1) state.draft.splice(Number(data.drop), 1);
      redrawOutline();
    } else if (data.add !== undefined) {
      state.draft.push({ id: "", title: "", questions: [], queries: [] });
      redrawOutline();
      sheet.querySelector(`[data-title="${state.draft.length - 1}"]`).focus();
    } else if (data.approve !== undefined) {
      const outline = state.draft.filter((item) => item.title.trim());
      if (!outline.length) return;
      target.disabled = true;
      await send("/outline", { outline });
      state.draft = null;
    } else if (data.act) {
      let text = "";
      if (data.act === "rewrite") {
        text = window.prompt("How should this section change?") || "";
        if (!text.trim()) return;
      }
      if (data.act === "remove" && !(await confirmDialog({
        title: "Remove this section?", text: "The section and its sources are taken out of the report.", confirm: "Remove", danger: true,
      }))) return;
      await send("/feedback", { text, section_id: data.id, action: data.act });
    } else if (data.resume !== undefined) {
      await send("/resume");
    }
  });

  async function send(path, body) {
    try {
      await api(path, { method: "POST", body });
    } catch (error) {
      window.alert(error.message);
    }
    load();
  }

  const request = composer.querySelector("textarea");
  async function revise() {
    const text = request.value.trim();
    if (!text) return;
    request.value = "";
    await send("/feedback", { text });
  }
  composer.addEventListener("submit", (event) => { event.preventDefault(); revise(); });
  request.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); revise(); }
  });

  document.addEventListener("click", async (event) => {
    const target = event.target;
    if (target.closest("[data-print]")) window.print();
    if (target.closest("[data-delete]") && await confirmDialog({
      title: "Delete this report?", text: "The report, its sources and its chat will be removed for good.", confirm: "Delete", danger: true,
    })) {
      await api("", { method: "DELETE" }).catch((error) => window.alert(error.message));
      location.href = "/";
    }
    const toggle = target.closest("[data-toggle]");
    if (toggle && toggle.dataset.toggle === "panel") $("#panel").classList.toggle("is-open");
    if (toggle && toggle.dataset.toggle === "sidebar") {
      const sidebar = $("#sidebar");
      const open = !sidebar.classList.contains("is-open");
      sidebar.classList.toggle("is-open", open);
      $(".scrim").hidden = !open;
    }
    // close any open "..." menu when clicking elsewhere
    for (const menu of document.querySelectorAll("details.menu[open]")) {
      if (!menu.contains(target) || target.closest(".menu-list")) menu.open = false;
    }
    if (!target.closest(".cite, .pop")) hideEvidence();
  });

  // ---------------------------------------------------------------- evidence popover
  function showEvidence(chip) {
    const report = state.report;
    const source = report.sources[chip.dataset.sid];
    const claim = report.sections[chip.dataset.sec].claims[chip.dataset.claim];
    const checked = claim.status === "supported" ? "ok" : "warn";
    pop.innerHTML = `<a class="card-title" href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">${esc(plainTitle(source.title))}</a>
      <div class="card-row">
        <span class="pill">${esc(source.domain)}</span>
        <span class="pill">source trust ${Math.round(source.trust * 100)}%</span>
        <span class="pill ${checked}">${claim.status}${claim.score ? " · match " + claim.score.toFixed(2) : ""}</span>
      </div>
      <div class="card-row">${esc(window.Insights ? window.Insights.dates(source) : "")}</div>
      ${claim.quote ? `<p class="q">${esc(claim.quote)}</p><p class="hint" style="margin-top:6px">Closest passage in the sources this sentence cites</p>` : ""}`;
    pop.hidden = false;
    const box = chip.getBoundingClientRect();
    const left = Math.min(innerWidth - pop.offsetWidth - 12, Math.max(12, box.left - 40));
    const below = box.bottom + 8 + pop.offsetHeight < innerHeight;
    pop.style.left = left + "px";
    pop.style.top = (below ? box.bottom + 8 : box.top - pop.offsetHeight - 8) + "px";
    if (!calm) animate(pop, { opacity: [0, 1], scale: [0.96, 1] }, { duration: 0.16 });
    document.querySelectorAll(".cite.on, .card.on").forEach((el) => el.classList.remove("on"));
    chip.classList.add("on");
    const card = side.querySelector(`[data-source="${chip.dataset.sid}"]`);
    if (card) {
      card.classList.add("on");
      card.scrollIntoView({ block: "nearest" });
    }
  }

  function hideEvidence() {
    pop.hidden = true;
    document.querySelectorAll(".cite.on, .card.on").forEach((el) => el.classList.remove("on"));
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideEvidence();
  });
  const scroller = $("#scroll");
  const readBar = $("#read-bar");
  scroller.addEventListener("scroll", () => {
    hideEvidence();
    const room = scroller.scrollHeight - scroller.clientHeight;
    if (readBar) readBar.style.transform = `scaleX(${room > 0 ? Math.min(1, scroller.scrollTop / room) : 0})`;
  }, { passive: true });

  // ---------------------------------------------------------------- right panel
  function showTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".panel-tab").forEach((b) => {
      b.classList.toggle("on", b.dataset.tab === tab);
      b.setAttribute("aria-selected", String(b.dataset.tab === tab));
    });
    state.chatFor = null;
    $("#panel").classList.add("is-open");
    drawSide();
    enter(side.querySelectorAll(".card, .insight, .senti, .toc-link"));
  }
  $(".panel-tabs").addEventListener("click", (event) => {
    const tab = event.target.dataset.tab;
    if (tab) showTab(tab);
  });

  function drawSide() {
    if (!state.report) return;
    if (state.tab === "chat") {
      if (state.chatFor !== state.report.session_id + state.report.status) drawChat();
      return;
    }
    const I = window.Insights;
    side.innerHTML = {
      outline: outlineHtml,
      sources: () => I.sourceExplorer(state.report, state.ins, helpers),
      analysis: () => I.analysis(state.report, state.ins, helpers),
      conflicts: conflictsHtml,
      activity: activityHtml,
    }[state.tab]();
    const log = side.querySelector(".log");
    if (log) log.scrollTop = log.scrollHeight;
  }

  function outlineHtml() {
    const report = state.report;
    if (!report.outline.length) return '<p class="hint">The outline appears here once it is planned.</p>';
    const rows = report.outline.map((item, i) => {
      const section = report.sections[item.id];
      const doing = doingNow(item.id);
      const trust = section && section.text ? Math.round(section.trust * 100) + "%" : "";
      const clashes = conflictsOn() ? report.conflicts.per_section[item.id] || 0 : 0;
      const chip = clashes ? `<span class="pill warn cf-chip" title="${clashes} conflict${clashes > 1 ? "s" : ""} in this section">${clashes} conflict${clashes > 1 ? "s" : ""}</span>` : "";
      return `<a class="toc-link ${state.here === "sec-" + item.id ? "here" : ""}" href="#sec-${item.id}">
        <span class="toc-row"><span class="t">${i + 1}. ${esc(item.title)}</span>${chip}
        <span class="n ${doing ? "live" : ""}">${doing || trust}</span></span>
        <span class="meter"><i style="transform: scaleX(${section ? section.trust : 0})"></i></span></a>`;
    }).join("");
    const busy = BUSY.includes(report.status);
    const log = busy && state.log.length
      ? `<h3>Live activity</h3><div class="log">${state.log.slice(-12).map((e) => `<span><b>${esc(e.stage)}</b> ${esc(e.message)}</span>`).join("")}</div>` : "";
    const top = window.Insights ? `<h3>Research overview</h3>${window.Insights.overview(report, helpers)}` : "";
    return `${top}<h3>Sections and trust</h3>${rows}${log}`;
  }

  function toneClass(label) {
    return { positive: "ok", negative: "bad" }[label] || "";
  }

  // A diverging bar: it grows from the neutral midpoint towards -1 or +1, with the exact score beside it.
  function scale(score, lexicon) {
    const clamp = (value) => Math.max(-1, Math.min(1, Number(value) || 0));
    const signed = (value) => (value > 0 ? "+" : value < 0 ? "\u2212" : "") + Math.abs(value).toFixed(2);
    const value = clamp(score);
    const tone = value >= 0.15 ? "pos" : value <= -0.15 ? "neg" : "mid";
    const width = Math.max(Math.abs(value) * 50, 1.5);
    const left = value < 0 ? 50 - width : 50;
    const tick = lexicon === undefined || lexicon === null ? ""
      : `<u style="left:${(clamp(lexicon) + 1) * 50}%" title="Word-list score ${signed(clamp(lexicon))}"></u>`;
    return `<div class="scale ${tone}" role="img" aria-label="Score ${signed(value)} on a scale from \u22121 to +1">
      <div class="scale-track"><i style="left:${left}%;width:${width}%"></i>${tick}</div>
      <span class="scale-val">${signed(value)}</span></div>`;
  }

  // ---------------------------------------------------------------- conflicts between sources
  // Off by default and per report. While off nothing is highlighted, counted or sent to the server.
  const TRUST_PARTS = [
    ["authority", "Authority", 0.30], ["recency", "Recency", 0.20], ["proximity", "Proximity to data", 0.20],
    ["corroboration", "Corroboration", 0.20], ["transparency", "Transparency", 0.10],
  ];

  function conflictsOn() {
    return Boolean(state.report && state.report.conflicts && state.report.conflicts.enabled);
  }

  function liveConflicts() {
    return conflictsOn() ? state.report.conflicts.items.filter((item) => !item.dismissed) : [];
  }

  function conflictKey() {
    const view = state.report && state.report.conflicts;
    if (!view) return "";
    return [view.enabled, view.checked_at, view.items.map((i) => i.conflict_id + i.dismissed + (i.applied_at || "")).join(",")].join("/");
  }

  // claim index -> conflicts it is part of, only while the sentence still reads the same
  function conflictMarks(section) {
    const marks = {};
    for (const item of liveConflicts()) {
      for (const side of item.positions) {
        for (const ref of side.sentences) {
          const claim = section.claims[ref.claim_index];
          if (ref.section_id !== section.id || !claim || claim.text !== ref.text) continue;
          const list = (marks[ref.claim_index] ||= []);
          if (!list.some((m) => m.id === item.conflict_id)) list.push({ id: item.conflict_id, label: item.label });
        }
      }
    }
    return marks;
  }

  // The tab always checks the whole report; the results are listed section by section.
  function scopeDraft() {
    return { kind: "all", section_id: "" };
  }

  function when(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return date.toDateString() === new Date().toDateString() ? time : `${date.toLocaleDateString()} ${time}`;
  }

  // One plain sentence per outcome: what the check suggests, in words a reader can act on.
  // `keep` is "both" for two sources and "all" for three or more.
  const GUIDE = {
    RESOLVED: () => "One source is clearly more trustworthy, so it is recommended. You can still pick another.",
    RECONCILED: (keep) => `${keep === "all" ? "All these" : "Both"} figures can be true (they cover a different period or scope), so keeping ${keep === "all" ? "all of them" : "both"} is recommended.`,
    UNRESOLVED: (keep) => `The sources are too close to call. Pick the one you trust, or keep ${keep}.`,
    ESCALATE: (keep) => `Neither source is strong. Pick one, keep ${keep}, or search for the original data first.`,
  };

  // The server lists each conflict's choices (item.options: a source's claim id, or "both") with the sentence the
  // report would say and how many sentences Apply would change, and names the recommended one (item.recommended).
  function optionOf(item, choice) {
    return (item.options || []).find((o) => o.choice === choice);
  }

  // What the card has selected: the user's pick, else what was applied last, else the recommended choice.
  function pickOf(item) {
    for (const choice of [state.cf.pick[item.conflict_id], item.applied_choice]) {
      if (choice && optionOf(item, choice)) return choice;
    }
    return item.recommended;
  }

  function site(domain) {
    return (domain || "").replace(/^www\./, "");
  }

  function conflictsHtml() {
    const report = state.report;
    const view = report.conflicts;
    const on = view.enabled;
    const toggle = `<div class="cf-switch-row">
        <span class="cf-switch-label" id="cf-label">Conflict detection</span>
        <button type="button" class="switch" data-cf-toggle aria-pressed="${on}" aria-labelledby="cf-label cf-state">
          <span class="switch-track" aria-hidden="true"><i></i></span><span class="switch-text" id="cf-state">${on ? "ON" : "OFF"}</span>
        </button></div>`;
    if (!on) {
      return `${toggle}<p class="hint cf-off">When on, the report is checked for sentences whose sources disagree. Each conflict is listed under its section with the sources side by side and their trust scores. You pick the source the report should use, and only those sentences change.</p>
        <p class="hint cf-off">While off, nothing is checked, highlighted or sent to a model.</p>`;
    }
    if (report.status !== "ready" && !view.checked_at) return `${toggle}<p class="hint">Conflicts can be checked once the report is ready.</p>`;
    const revising = report.status !== "ready";
    const status = state.cf.running
      ? '<span class="cf-status live">Checking the report…</span>'
      : view.checked_at ? `<span class="cf-status">Last checked: ${when(view.checked_at)}</span>` : '<span class="cf-status">Not checked yet</span>';

    let results;
    if (state.cf.running) {
      results = '<div class="card cf-card cf-skel" aria-hidden="true"><div class="skel"></div><div class="skel"></div><div class="skel"></div></div>'.repeat(2);
    } else if (!view.checked_at) {
      results = '<p class="hint">The check starts automatically.</p>';
    } else {
      const items = view.items.filter((item) => !item.dismissed);
      const hidden = view.items.filter((item) => item.dismissed);
      // each conflict is listed once, under the first section it appears in
      const groups = new Map();
      for (const item of items) {
        const sid = item.sections[0];
        if (!groups.has(sid)) groups.set(sid, []);
        groups.get(sid).push(item);
      }
      const ordered = report.outline.filter((entry) => groups.has(entry.id));
      for (const sid of groups.keys()) if (!ordered.some((e) => e.id === sid)) ordered.push({ id: sid, title: sid });
      const pending = items.filter((item) => !item.applied_at).length;
      results = items.length
        ? `<p class="cf-summary">${items.length} conflict${items.length === 1 ? "" : "s"} in ${ordered.length} section${ordered.length === 1 ? "" : "s"}${pending < items.length ? ` · ${items.length - pending} applied` : ""}</p>`
        : '<p class="hint cf-empty">No conflicts found. The sources in this report agree with each other.</p>';
      if (view.stale) results += '<p class="notice cf-note">The report changed after this check. Re-run it to update the results.</p>';
      results += ordered.map((entry) => {
        const list = groups.get(entry.id);
        const number = report.outline.indexOf(entry) + 1;
        return `<section class="cf-group" aria-labelledby="cfg-${entry.id}">
          <h3 class="cf-group-title" id="cfg-${entry.id}"><a href="#sec-${entry.id}">${number ? `${number}. ` : ""}${esc(entry.title)}</a>
            <span class="pill warn">${list.length}</span></h3>
          ${list.map(conflictCard).join("")}</section>`;
      }).join("");
      if (hidden.length) {
        results += `<button type="button" class="linkish" data-cf-show-dismissed aria-expanded="${state.cf.showDismissed}">${hidden.length} dismissed · ${state.cf.showDismissed ? "hide" : "show"}</button>`;
        if (state.cf.showDismissed) results += hidden.map(conflictCard).join("");
      }
    }
    return `${toggle}
      <div class="cf-run-row">
        <button type="button" class="btn small" data-cf-run ${state.cf.running || revising ? "disabled" : ""}>Re-run</button>
        <span aria-live="polite">${status}</span>
      </div>
      ${revising ? '<p class="notice cf-note" aria-live="polite">The report is being revised. The check runs again when it is done.</p>' : ""}
      ${state.cf.error ? `<p class="notice bad cf-note" role="alert">${esc(state.cf.error)}</p>` : ""}
      <div class="cf-results" aria-busy="${state.cf.running}">${results}</div>`;
  }

  function trustParts(trust) {
    return TRUST_PARTS.map(([key, label, weight]) => `<div class="cf-part">
        <span>${label} <small>×${weight.toFixed(2)}</small></span>
        <span class="meter" aria-hidden="true"><i style="transform:scaleX(${trust[key]})"></i></span>
        <span class="cf-num">${trust[key].toFixed(2)}</span></div>`).join("");
  }

  // Older reports stored page titles with HTML entities ("&amp;", "&#8211;"): show them as text.
  function plainTitle(text) {
    const box = document.createElement("textarea");
    box.innerHTML = text || "";
    return box.value;
  }

  function conflictCard(item) {
    const report = state.report;
    const id = item.conflict_id;
    const titles = Object.fromEntries(report.outline.map((entry, i) => [entry.id, `${i + 1}. ${entry.title}`]));
    const busy = state.cf.busy[id];
    const applied = Boolean(item.applied_at);
    // an applied conflict stays open: the user can switch to another source and apply again
    const locked = item.dismissed || report.status !== "ready" || Boolean(busy);
    const choice = pickOf(item);
    const recommended = item.recommended;
    const also = item.sections.slice(1).map((sid) => titles[sid]).filter(Boolean);
    const keep = item.positions.length > 2 ? "all" : "both";  // "Keep both values" / "Keep all values"

    const option = (value, body) => `<label class="cf-opt ${choice === value ? "on" : ""}">
        <input type="radio" name="cf-pick-${id}" value="${value}" data-cf-pick="${id}" ${choice === value ? "checked" : ""} ${locked ? "disabled" : ""}>
        <span class="cf-opt-body">${body}</span></label>`;
    const sourceOption = (side) => {
      const t = side.trust;
      const n = report.numbers[side.source_id];
      const value = [side.value, side.period ? `(${side.period})` : ""].filter(Boolean).join(" ");
      const facts = [t.kind, t.published ? `published ${t.published.slice(0, 4)}` : "no publish date", t.primary ? "owns the data" : "",
        t.corroborating.length ? `${t.corroborating.length} other site${t.corroborating.length > 1 ? "s" : ""} agree` : ""].filter(Boolean);
      return option(side.claim_id, `
        <span class="cf-opt-head">
          <span class="cf-dom">${esc(site(side.domain))}</span>
          ${side.claim_id === recommended ? '<span class="pill ok">Recommended</span>' : ""}
          <span class="cf-score" title="Trust score, 0 to 1">trust ${t.total.toFixed(2)}</span>
        </span>
        <span class="meter cf-meter" aria-hidden="true"><i style="transform:scaleX(${t.total})"></i></span>
        <span class="cf-opt-value">${esc(value || "see quote")}</span>
        <span class="hint cf-facts">${esc(facts.join(" · "))}</span>
        <details class="cf-more"><summary>Quote and trust details</summary>
          <blockquote class="q">“${esc(side.quote)}”</blockquote>
          <p class="cf-src-row">${n ? `<a class="cite" href="#ref-${n}" data-ref aria-label="Reference ${n}">${citeLabel(n)}</a>` : ""}
            <a class="cf-src" href="${esc(side.url)}" target="_blank" rel="noopener noreferrer">${esc(plainTitle(side.title) || side.domain)}</a></p>
          ${side.also.length ? `<p class="hint">${side.also.length} more source${side.also.length > 1 ? "s" : ""} state the same value.</p>` : ""}
          <div class="cf-parts">${trustParts(t)}</div>
        </details>`);
    };
    const both = optionOf(item, "both") ? option("both", `
        <span class="cf-opt-head"><span class="cf-dom">Keep ${keep} values</span>${recommended === "both" ? '<span class="pill ok">Recommended</span>' : ""}</span>
        <span class="hint cf-facts">One sentence that names each source and what it reports.</span>`) : "";

    const picks = optionOf(item, choice) || { wording: "", changes: 0 };
    const preview = picks.wording;
    const count = picks.changes;
    const picked = item.positions.find((p) => p.claim_id === choice);
    const using = picked ? site(picked.domain) : `${keep} values`;
    // no re-check needed first: an option whose sentences no longer match the report counts 0 changes
    const applyOff = locked || !preview || !count;
    const current = applied && choice === item.applied_choice && !count;  // what the report already says
    const appliedWith = item.positions.find((p) => p.claim_id === item.applied_choice);
    const appliedName = appliedWith ? site(appliedWith.domain) : `${keep} values`;
    const applyTitle = !count ? "The report already says this" : `Rewrite ${count} sentence${count === 1 ? "" : "s"} using ${using}`;
    const leads = (item.leads || []).length ? `<div class="cf-leads"><span class="hint">Search for the original data</span>${item.leads.map((lead) => {
      const side = item.positions.find((p) => p.claim_id === lead.supports);
      return `<div class="cf-lead"><a href="${esc(lead.url)}" target="_blank" rel="noopener noreferrer">${esc(plainTitle(lead.title) || lead.domain)}</a>
        <div class="card-row"><span class="pill">${esc(lead.domain)}</span><span class="pill">${esc(lead.kind)}</span>${side ? `<span class="pill ok">states ${esc(side.value)}</span>` : '<span class="pill">no matching figure</span>'}</div>
        ${lead.quote ? `<blockquote class="q">“${esc(lead.quote)}”</blockquote>` : ""}</div>`;
    }).join("")}</div>` : "";

    return `<article class="card cf-card ${item.dismissed ? "is-dismissed" : ""} ${applied ? "is-applied" : ""}" id="cf-${id}" data-cf-card="${id}" tabindex="-1" aria-labelledby="cf-t-${id}">
      <div class="cf-head"><span class="cf-id">${item.label}</span><h4 class="cf-topic" id="cf-t-${id}">${esc(item.topic)}</h4></div>
      ${also.length ? `<p class="hint cf-also">Also in: ${also.map(esc).join(", ")}</p>` : ""}
      <p class="cf-guide">${applied ? `Applied using ${esc(appliedName)}. You can pick another source and apply again.` : (GUIDE[item.resolution] ? GUIDE[item.resolution](keep) : "")}</p>
      <fieldset class="cf-opts"><legend class="visually-hidden">Which source should the report use for ${esc(item.topic)}?</legend>
        ${item.positions.map(sourceOption).join("")}${both}</fieldset>
      ${preview && !item.dismissed ? `<div class="cf-wording"><span class="hint">${current || !count ? "The report now says" : `After applying, ${count} sentence${count === 1 ? "" : "s"} will read`}</span><p>${esc(preview)}</p></div>` : ""}
      ${leads}
      <div class="cf-actions">
        ${item.dismissed ? `<button type="button" class="btn small" data-cf-restore="${id}">Restore</button>` : `
        <button type="button" class="btn small primary" data-cf-apply="${id}" ${applyOff ? "disabled" : ""} title="${esc(applyTitle)}">${busy === "apply" ? "Applying…" : current || (applied && !count) ? "Applied" : "Apply"}</button>
        ${item.resolution === "ESCALATE" && !applied ? `<button type="button" class="btn small" data-cf-find="${id}" ${busy ? "disabled" : ""}>${busy === "find" ? "Searching…" : "Find original data"}</button>` : ""}
        ${applied ? "" : `<button type="button" class="btn small" data-cf-dismiss="${id}" ${busy ? "disabled" : ""}>Dismiss</button>`}`}
      </div></article>`;
  }

  // Redraw the panel (and, when highlights changed, the report) but keep keyboard focus where it was.
  function redrawConflicts(sheetToo) {
    const focused = document.activeElement;
    const attrs = focused && side.contains(focused) ? [...focused.attributes] : [];
    const focusKey = (attrs.find((a) => a.name.startsWith("data-cf-")) || attrs.find((a) => a.name === "name"))?.name || null;
    const focusValue = focusKey ? focused.getAttribute(focusKey) : null;
    if (sheetToo) {
      state.quiet = true;
      state.drawn = "";
      draw();
    } else {
      drawSide();
    }
    if (focusKey) {
      const selector = focusKey === "name" ? `[name="${focusValue}"]:checked` : `[${focusKey}${focusValue ? `="${focusValue}"` : ""}]`;
      side.querySelector(selector)?.focus();
    }
  }

  function applyView(view) {
    state.report.conflicts = view;
  }

  async function runConflicts(force) {
    const scope = scopeDraft();
    state.cf.running = true;
    state.cf.error = "";
    redrawConflicts(false);
    try {
      const view = await api("/conflicts/run", { method: "POST", body: { scope: scope.kind, section_id: scope.section_id, force } });
      applyView(view);
    } catch (error) {
      state.cf.error = error.message;
    }
    state.cf.running = false;
    state.cf.autoKey = state.report.updated_at + JSON.stringify(scopeDraft());
    redrawConflicts(true);
  }

  // ON and never checked, or the report text changed since the last check: check again, once per change.
  function autoCheckConflicts() {
    const report = state.report;
    if (READ_ONLY || !conflictsOn() || report.status !== "ready" || state.cf.running) return;
    const view = report.conflicts;
    if (view.checked_at && !view.stale) return;
    const key = report.updated_at + JSON.stringify(scopeDraft());
    if (state.cf.autoKey === key) return;
    state.cf.autoKey = key;
    runConflicts(false);
  }

  async function conflictAction(id, kind, path, body) {
    state.cf.busy[id] = kind;
    state.cf.error = "";
    redrawConflicts(false);
    try {
      const result = await api(`/conflicts/${id}/${path}`, { method: "POST", body });
      if (result.items) applyView(result);
    } catch (error) {
      state.cf.error = error.message;
    }
    delete state.cf.busy[id];
    if (kind === "apply") {
      state.cf.autoKey = "";
      load();  // the fix runs as a normal revision: poll until it is done, then the check re-runs itself
    }
    redrawConflicts(true);
  }

  async function setConflicts(enabled) {
    try {
      applyView(await api("/conflicts/toggle", { method: "PUT", body: { enabled } }));
    } catch (error) {
      state.cf.error = error.message;
    }
    state.cf.autoKey = "";
    redrawConflicts(true);
    autoCheckConflicts();
  }

  side.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || state.tab !== "conflicts") return;
    const data = button.dataset;
    if (data.cfCompare) openCompare(data.cfCompare);
    else if (data.cfToggle !== undefined) setConflicts(!conflictsOn());
    else if (data.cfRun !== undefined) runConflicts(true);
    else if (data.cfApply) {
      const item = state.report.conflicts.items.find((i) => i.conflict_id === data.cfApply);
      if (item) conflictAction(data.cfApply, "apply", "apply", { choice: pickOf(item) });
    }
    else if (data.cfFind) conflictAction(data.cfFind, "find", "find-source");
    else if (data.cfDismiss) conflictAction(data.cfDismiss, "dismiss", "dismiss", { dismissed: true });
    else if (data.cfRestore) conflictAction(data.cfRestore, "dismiss", "dismiss", { dismissed: false });
    else if (data.cfShowDismissed !== undefined) {
      state.cf.showDismissed = !state.cf.showDismissed;
      redrawConflicts(false);
    }
  });

  // Picking a source only updates the preview; nothing is sent until Apply.
  side.addEventListener("change", (event) => {
    const target = event.target;
    if (state.tab !== "conflicts" || !target.dataset.cfPick) return;
    state.cf.pick[target.dataset.cfPick] = target.value;
    redrawConflicts(false);
    side.querySelector(`input[name="cf-pick-${target.dataset.cfPick}"]:checked`)?.focus();
  });

  // A highlighted sentence opens its conflict card.
  function openConflict(id) {
    $("#panel").classList.add("is-open");
    if (state.tab !== "conflicts") {
      state.tab = "conflicts";
      document.querySelectorAll(".panel-tab").forEach((b) => b.classList.toggle("on", b.dataset.tab === "conflicts"));
      drawSide();
    }
    const card = side.querySelector(`[data-cf-card="${id}"]`);
    if (!card) return;
    card.scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
    side.querySelectorAll(".cf-card.on").forEach((el) => el.classList.remove("on"));
    card.classList.add("on");
    card.focus({ preventScroll: true });
  }
  sheet.addEventListener("click", (event) => {
    const mark = event.target.closest(".cf-mark");
    if (mark && !event.target.closest("a.cite")) openConflict(mark.dataset.cf);
  });
  sheet.addEventListener("keydown", (event) => {
    const mark = event.target.closest(".cf-mark");
    if (mark && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      openConflict(mark.dataset.cf);
    }
  });

  // ---------------------------------------------------------------- analysis, navigation
  function goTo(id) {
    const match = /^cl-(.+)-(\d+)$/.exec(id) || /^sec-(.+)$/.exec(id);
    if (match && state.collapsed.has(match[1])) {
      state.collapsed.delete(match[1]);
      state.quiet = true;
      state.drawn = "";
      draw();
    }
    const el = document.getElementById(id);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: calm ? "auto" : "smooth" });
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 1600);
  }

  let compareBox = null;
  function openCompare(id) {
    const item = (state.report.conflicts?.items || []).find((i) => i.conflict_id === id);
    if (!item || !window.Insights) return;
    if (!compareBox) {
      compareBox = document.createElement("dialog");
      compareBox.className = "dialog cmp-dialog";
      compareBox.setAttribute("aria-label", "Conflicting sources side by side");
      document.body.append(compareBox);
      compareBox.addEventListener("click", (event) => {
        const link = event.target.closest("[data-claim-link], a[data-ref]");
        if (event.target === compareBox || event.target.closest("[data-close]")) compareBox.close();
        else if (link) {
          event.preventDefault();
          compareBox.close();
          goTo(link.getAttribute("href").slice(1));
        }
      });
    }
    compareBox.innerHTML = window.Insights.compare(state.report, item, helpers);
    compareBox.showModal();
  }

  side.addEventListener("click", (event) => {
    const target = event.target.closest("button, a[data-ref], a[data-claim-link]");
    if (!target) return;
    const data = target.dataset;
    if (data.ref !== undefined || data.claimLink !== undefined) {
      event.preventDefault();
      goTo(target.getAttribute("href").slice(1));
    } else if (data.toneFilter) { state.ins.toneFilter = data.toneFilter; drawSide(); }
    else if (data.openConflict) openCompare(data.openConflict);
    else if (data.addSynthesis !== undefined) { target.disabled = true; send("/feedback", { text: "", action: "add_synthesis" }); }
  });
  side.addEventListener("toggle", (event) => {
    const details = event.target;
    if (details.dataset && details.dataset.srcDetails) state.ins.openSource = details.open ? details.dataset.srcDetails : null;
  }, true);

  // Activity = what each revision changed, then what each run cost.
  function activityHtml() {
    const report = state.report;
    const entries = [...report.history].reverse();
    const history = entries.length ? entries.map((entry) => `<div class="card">
      <span class="card-title">${entry.kind === "initial" ? "First draft" : "Revision"} <span class="source-score">${entry.at.replace("T", " ").slice(0, 16)}</span></span>
      ${entry.request ? `<div class="card-row">“${esc(entry.request)}”</div>` : ""}
      ${entry.note ? `<div class="card-row">${esc(entry.note)}</div>` : ""}
      ${entry.changed.map((change) => `<div style="margin-top:10px"><span class="pill">${esc(change.title)} · v${change.version}</span>
        ${change.before ? `<div class="diff">${wordDiff(change.before, change.after)}</div>` : ""}</div>`).join("")}
      ${entry.kind !== "initial" ? `<div class="card-row">${entry.changed.length} of ${report.outline.length} sections were redone. The rest were not touched.</div>` : ""}
    </div>`).join("") : '<p class="hint">Each run is recorded here with what changed.</p>';

    const runs = report.runs;
    const sum = (key) => runs.reduce((total, run) => total + (run[key] || 0), 0);
    const kinds = { conflicts: "conflicts", conflict_search: "source search", conflict_fix: "conflict fix" };
    const row = (run) => `<tr><td>${kinds[run.kind] || run.kind}</td><td>${run.seconds}s</td><td>${run.llm_calls}</td>
      <td>${run.input_tokens + run.output_tokens}</td><td>${run.search_calls ?? 0}</td><td>${run.pages_read ?? 0}</td></tr>`;
    const table = runs.length ? `<table class="runs"><thead><tr><th>Run</th><th>Time</th><th>LLM</th><th>Tokens</th><th>Search</th><th>Pages</th></tr></thead>
      <tbody>${runs.map(row).join("")}
      <tr><td>Total</td><td>${sum("seconds").toFixed(1)}s</td><td>${sum("llm_calls")}</td><td>${sum("input_tokens") + sum("output_tokens")}</td>
        <td>${sum("search_calls")}</td><td>${sum("pages_read")}</td></tr></tbody></table>
      <p class="hint" style="margin-top:10px">Estimated cost $${sum("cost_usd").toFixed(4)} at list prices. Every run is also traced in LangSmith with the report id.</p>` : "";
    return `<h3>Changes</h3>${history}<h3>Runs</h3>${table || '<p class="hint">No runs yet.</p>'}`;
  }

  // Word-level diff using the longest common subsequence of the two texts.
  function wordDiff(before, after) {
    const a = before.split(/\s+/).slice(0, 500), b = after.split(/\s+/).slice(0, 500);
    const table = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
      }
    }
    const out = [];
    let i = 0, j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) { out.push(esc(a[i])); i++; j++; }
      else if (j < b.length && (i === a.length || table[i][j + 1] >= table[i + 1][j])) { out.push(`<ins>${esc(b[j])}</ins>`); j++; }
      else { out.push(`<del>${esc(a[i])}</del>`); i++; }
    }
    return out.join(" ");
  }

  side.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.analyse !== undefined) {
      state.ins.analysing = true;
      drawSide();
      try {
        state.report = { ...(await api("/analysis", { method: "POST" })), events: [] };
      } catch (error) {
        window.alert(error.message);
      }
      state.ins.analysing = false;
      state.quiet = true;
      state.drawn = "";
      draw();
    } else if (button.dataset.ingest !== undefined) {
      button.disabled = true;
      button.textContent = "Indexing";
      try {
        const result = await api("/kb", { method: "POST" });
        state.report.session_id = result.session_id;
        state.report.kb = result.kb;
      } catch (error) {
        window.alert(error.message);
      }
      drawChat();
    } else if (button.dataset.ask !== undefined) {
      $("#chat-form input").value = button.textContent;
      $("#chat-form").requestSubmit();
    }
  });

  // ---------------------------------------------------------------- chat with the report
  async function drawChat() {
    const report = state.report;
    state.chatFor = report.session_id + report.status;
    if (report.status !== "ready") {
      side.innerHTML = '<p class="hint">Chat is available once the report is ready.</p>';
      return;
    }
    if (!report.session_id) {
      side.innerHTML = `<p class="hint" style="margin-bottom:12px">Add this report to the knowledge base to ask questions about it. Each section is chunked, embedded and stored with its title and source links.</p>
        <button class="btn primary" data-ingest>Add to knowledge base</button>`;
      return;
    }
    if (!state.synced) {
      // Once per visit: make sure the index matches the report. Unchanged sections are skipped, so this is
      // cheap, and it repairs the index after the embedding model (and so the collection) was switched.
      state.synced = true;
      try { report.kb = (await api("/kb", { method: "POST" })).kb; } catch { /* chat still works on the old index */ }
      if (state.tab !== "chat") return;
    }
    const session = await fetch("/api/sessions/" + report.session_id).then((r) => (r.ok ? r.json() : { messages: [] }));
    const asks = ["Summarise this report", ...report.outline.flatMap((item) => item.questions || []).slice(0, 2)];
    side.innerHTML = `<div class="pchat">
      <div class="messages" id="chat-log"></div>
      ${session.messages.length ? "" : `<div class="starters" id="asks">${asks.map((q) => `<button class="starter" data-ask>${esc(q)}</button>`).join("")}</div>`}
      <form id="chat-form"><div class="composer-box">
        <input name="content" placeholder="Ask about this report" maxlength="2000" required aria-label="Question">
        <button class="send" type="submit" aria-label="Ask"><svg class="icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></svg></button>
      </div></form>
      <p class="hint">${report.kb ? report.kb.chunks + " chunks indexed. " : ""}Answers come only from this report.</p></div>`;
    for (const message of session.messages) addMessage(message.role, message.content, message.sources);
    $("#chat-form").addEventListener("submit", ask);
  }

  function addMessage(role, text, sources = []) {
    const log = $("#chat-log");
    const bubble = document.createElement("article");
    bubble.className = "message " + role;
    bubble.innerHTML = '<div class="content"></div>';
    bubble.firstChild.textContent = text;
    log.append(bubble);
    showFrom(bubble, sources, text);
    log.scrollTop = log.scrollHeight;
    return bubble;
  }

  function showFrom(bubble, sources, text = "") {
    // A "not found" reply has nothing to attribute, so it gets no source line.
    if (!sources || !sources.length || /^I couldn't (find|verify)/.test(text)) return;
    const sections = [...new Set(sources.map((s) => s.section).filter(Boolean))];
    const where = sections.length > 3 ? `the whole report (${sections.length} sections)` : sections.map(esc).join(", ");
    const urls = [...new Set(sources.flatMap((s) => s.urls || []))].slice(0, 4);
    const from = document.createElement("div");
    from.className = "msg-from";
    from.innerHTML = `From ${where || esc(sources[0].source)}` +
      (urls.length ? " · " + urls.map((url) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(new URL(url).hostname.replace("www.", ""))}</a>`).join(", ") : "");
    bubble.append(from);
  }

  async function ask(event) {
    event.preventDefault();
    const form = event.target;
    const content = form.content.value.trim();
    if (!content) return;
    form.content.value = "";
    form.querySelector("button").disabled = true;
    form.content.disabled = true;
    $("#asks")?.remove();
    addMessage("user", content);
    const reply = addMessage("assistant", "");
    const body = reply.firstChild;
    reply.insertAdjacentHTML("afterbegin", '<div class="thinking"><span class="slots" aria-hidden="true">' + "<i></i>".repeat(6) + "</span><span>Reading the report</span></div>");
    try {
      const response = await fetch(`/api/sessions/${state.report.session_id}/messages/stream`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }),
      });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let end;
        while ((end = buffer.indexOf("\n\n")) !== -1) {
          const [eventLine, dataLine] = buffer.slice(0, end).split("\n");
          buffer = buffer.slice(end + 2);
          const kind = eventLine.slice(7);
          const data = JSON.parse(dataLine.slice(6));
          if (kind === "token" || kind === "done") reply.querySelector(".thinking")?.remove();
          if (kind === "token") { reply.classList.add("streaming"); body.textContent += data; }
          if (kind === "done") { body.textContent = data.content; showFrom(reply, data.sources, data.content); }
          $("#chat-log").scrollTop = $("#chat-log").scrollHeight;
        }
      }
    } catch (error) {
      reply.querySelector(".thinking")?.remove();
      body.textContent = "Something went wrong: " + error.message;
    }
    reply.classList.remove("streaming");
    form.querySelector("button").disabled = false;
    form.content.disabled = false;
    form.content.focus();
  }

  load();
})();
