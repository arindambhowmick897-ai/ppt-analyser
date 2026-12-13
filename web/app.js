"use strict";

/* PPT Analyzer front end. Plain JS, no build step.
   Every piece of report data is inserted with textContent (never innerHTML). */

const API = (window.PPT_API_BASE || "").replace(/\/+$/, "");
const MAX_MB = 50;
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const PURPOSES = [
  { key: "meeting", label: "Work meeting or update", hint: "Status, numbers, decisions, next steps" },
  { key: "client", label: "Client or sales pitch", hint: "Their problem, your fix, proof, price" },
  { key: "college", label: "Class or lecture", hint: "Teaching a topic, with references" },
  { key: "hackathon", label: "Hackathon pitch", hint: "Judges, a few minutes, a live demo" },
  { key: "viva", label: "Project review or viva", hint: "Examiners, methodology, results" },
  { key: "investor", label: "Investor pitch", hint: "Few words, big fonts, the ask" },
  { key: "research", label: "Research or conference", hint: "Method, experiments, findings" },
  { key: "custom", label: "Something else", hint: "Describe it or paste a rubric" },
];

const CRITERIA = [
  ["content_density", "Concise text"], ["structure", "Structure"], ["typography", "Font sizes"],
  ["contrast", "Contrast"], ["design", "Layout"], ["readability", "Readability"],
  ["images", "Images"], ["pacing", "Pacing"],
];

const state = { file: null, report: null, coaching: "", deckName: "", current: 0 };
const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}


/* ------------------------------------------------------------ server wake-up */

async function wakeServer() {
  const status = $("server-status");
  const slow = setTimeout(() => {
    status.textContent = "Waking the server (it sleeps when idle, up to a minute)";
    status.className = "server is-waking";
  }, 1500);
  try {
    const res = await fetch(`${API}/health`, { cache: "no-store" });
    if (!res.ok) throw new Error(String(res.status));
    status.textContent = "Server ready";
    status.className = "server is-ready";
  } catch {
    status.textContent = "Server is starting; you can still upload";
    status.className = "server is-waking";
  } finally {
    clearTimeout(slow);
  }
}

/* ------------------------------------------------------------ hero: the seat slider */

function seatMessage(row) {
  if (row <= 4) return `Row ${row}: everything is readable up close.`;
  if (row <= 9) return `Row ${row}: the 9.5 pt bullets are getting hard to read. The title is fine.`;
  if (row <= 15) return `Row ${row}: the bullets have turned into grey lines. Only the 34 pt title still reads.`;
  return `Row ${row}: a title and a smudge. Body text needs 20 pt or more to reach here.`;
}

function wireSeat() {
  const range = $("seat-range");
  const surface = $("screen-surface");
  const update = () => {
    const row = Number(range.value);
    const t = (row - 1) / 19;
    surface.style.setProperty("--seat", t.toFixed(3));
    range.style.setProperty("--fill", `${(t * 100).toFixed(1)}%`);
    $("seat-out").textContent = seatMessage(row);
  };
  range.addEventListener("input", update);
  update();
}

/* ------------------------------------------------------------ form */

function renderPurposes() {
  const grid = $("purpose-grid");
  PURPOSES.forEach((p, i) => {
    const input = el("input", { type: "radio", name: "purpose", value: p.key, id: `p-${p.key}` });
    input.addEventListener("change", () => { $("custom-fields").hidden = p.key !== "custom"; });
    grid.append(el("label", { class: "purpose", for: `p-${p.key}` }, input,
      el("span", {}, el("b", { text: p.label }), el("small", { text: p.hint }))));
  });
}

function formStatus(msg) { const s = $("form-status"); s.textContent = msg; s.classList.remove("is-error"); }
function formError(msg, focusId) {
  const s = $("form-status");
  s.textContent = msg;
  s.classList.add("is-error");
  if (focusId) $(focusId).focus();
}
const mb = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });

function setFile(file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".pptx")) {
    return formError("That file isn't a .pptx. Save it from PowerPoint as .pptx (PowerPoint 2007 or newer) and try again.");
  }
  if (file.size > MAX_MB * 1024 * 1024) {
    return formError(`That file is ${mb.format(file.size / 1048576)} MB; the limit is ${MAX_MB} MB. Compress its images (File > Compress Pictures) and try again.`);
  }
  state.file = file;
  $("drop-label").textContent = file.name;
  $("drop-sub").textContent = `${mb.format(file.size / 1048576)} MB. Click to choose a different deck.`;
  $("drop").classList.add("has-file");
  formStatus("");
}

function wireDrop() {
  const drop = $("drop");
  wireSources();
  $("file").addEventListener("change", (e) => setFile(e.target.files[0]));
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("is-over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); setFile(e.dataTransfer.files[0]); });
}

/* Progress: step 1 is real upload progress; steps 2-3 follow the server's usual timing; step 4
   completes when the report arrives. */
function progressTo(step) {
  const items = [...$("progress").children];
  items.forEach((li, i) => {
    li.classList.toggle("is-done", i < step);
    li.classList.toggle("is-active", i === step);
  });
}

function postAnalyze(fd) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API}/analyze`);
    xhr.responseType = "json";
    const timers = [];
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) $("progress").children[0].textContent = `Uploading ${Math.round((e.loaded / e.total) * 100)}%`;
    };
    xhr.upload.onload = () => {
      $("progress").children[0].textContent = "Uploaded";
      progressTo(1);
      timers.push(setTimeout(() => progressTo(2), 700), setTimeout(() => progressTo(3), 3200));
    };
    xhr.onload = () => {
      timers.forEach(clearTimeout);
      const body = xhr.response || {};
      if (xhr.status >= 200 && xhr.status < 300) resolve(body);
      else reject(new Error(typeof body.detail === "string" ? body.detail : `The server returned an error (${xhr.status}). Try again in a minute.`));
    };
    xhr.onerror = () => {
      timers.forEach(clearTimeout);
      reject(new Error("Couldn't reach the server. Check your connection and try again; if it was asleep it may need a minute."));
    };
    xhr.send(fd);
  });
}

async function submit(e) {
  e.preventDefault();
  if (!state.file) return formError("Choose a deck first: from your computer, a cloud drive or a link.", "drop-btn");
  const picked = document.querySelector('input[name="purpose"]:checked');
  if (!picked) return formError("Pick who will watch it: the rules differ (a viva allows more words than a pitch).", "p-hackathon");
  const purpose = picked.value;
  const minutes = $("time-limit").value.trim();
  if (minutes && !(Number(minutes) > 0 && Number(minutes) <= 240)) return formError("Enter a time limit between 1 and 240 minutes, or leave it empty.", "time-limit");

  state.minutes = minutes;
  state.delivery = document.querySelector('input[name="delivery"]:checked')?.value || "present";
  const fd = new FormData();
  fd.append("file", state.file);
  fd.append("profile", purpose);
  fd.append("delivery", state.delivery);
  if (minutes) fd.append("time_limit_min", minutes);
  if (purpose === "custom") {
    if ($("custom-purpose").value.trim()) fd.append("custom_purpose", $("custom-purpose").value.trim());
    if ($("rubric").value.trim()) fd.append("rubric", $("rubric").value.trim());
  }

  const btn = $("submit");
  btn.disabled = true;
  btn.textContent = "Checking…";
  formStatus("");
  $("progress").children[0].textContent = "Uploading";
  $("progress").hidden = false;
  progressTo(0);
  $("submit").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "center" });
  const t0 = Date.now();
  try {
    const report = await postAnalyze(fd);
    progressTo(4);
    state.deckName = state.file.name.replace(/\.pptx$/i, "");
    showReport(report, Date.now() - t0);
  } catch (err) {
    formError(err.message);
  } finally {
    $("progress").hidden = true;
    btn.disabled = false;
    btn.textContent = "Check my deck";
  }
}

/* ------------------------------------------------------------ view switching */

function setView(view) {
  const report = view === "report";
  $("landing-hero").hidden = report;
  $("landing").hidden = report;
  $("landing-more").hidden = report;
  $("report-top").hidden = !report;
  $("report").hidden = !report;
  window.scrollTo({ top: 0 });
}

function backToUpload() {
  setView("landing");
  if (location.hash === "#report") history.pushState({}, "", location.pathname);
}

/* ------------------------------------------------------------ report */

function showReport(report, ms, opts = {}) {
  state.report = report;
  state.coaching = "";
  state.current = 0;
  setView("report");

  const d = report.deck, p = report.profile;
  const sel = $("re-purpose");
  sel.replaceChildren(...PURPOSES.filter((x) => x.key !== "custom" || p.key === "custom")
    .map((x) => el("option", { value: x.key, selected: x.key === p.key, text: x.label.toLowerCase() })));
  sel.disabled = false;
  $("report-title").textContent = state.deckName || "Your deck";
  const bits = [`${d.analyzed_slides} slides`];
  if (d.time_limit_min) bits.push(`${d.time_limit_min} minute slot`);
  bits.push(`checked in ${(ms / 1000).toFixed(1)} s`);
  $("deck-meta").textContent = bits.join(", ");

  const notice = $("visual-notice");
  notice.hidden = !report.visual?.reason;
  notice.textContent = report.visual?.reason || "";

  renderScore(report.scores);
  renderFixes(report.top_fixes);
  renderStory(report.sections, p.label);
  renderDeckFlags(report.deck_flags, report.visual?.palette || []);
  renderFilmstrip(report.slides);
  selectSlide(Math.max(0, report.slides.findIndex((s) => s.flags.length)), false);

  $("report-title").focus({ preventScroll: true });
  if (opts.replace) history.replaceState({ view: "report" }, "", "#report");
  else history.pushState({ view: "report" }, "", "#report");
  streamCoaching();
}

// Status colour always travels with a word (green and amber are close for protan readers).
function status(v) {
  if (v >= 75) return { word: "Good", c: "var(--pass-b)" };
  if (v >= 50) return { word: "Fair", c: "var(--warn-b)" };
  return { word: "Weak", c: "var(--pen-bright)" };
}

function renderScore(scores) {
  const num = $("score-num");
  countUp(num, scores.overall);
  const band = status(scores.overall);
  const bandEl = $("score-band");
  bandEl.style.setProperty("--c", band.c);
  bandEl.textContent = { Good: "Ready to present, with polish", Fair: "Fixable before you present", Weak: "Needs real work before you present" }[band.word];
  const adj = $("score-adj");
  adj.replaceChildren(...(scores.adjustments || []).map((a) => el("li", { text: `${a.points} points: ${a.reason}` })));
  adj.hidden = !adj.children.length;

  const body = $("criteria");
  body.replaceChildren();
  CRITERIA.filter(([key]) => typeof scores.criteria[key] === "number")
    .sort((a, b) => scores.criteria[a[0]] - scores.criteria[b[0]])
    .forEach(([key, label], i) => {
      const v = scores.criteria[key], st = status(v);
      const fill = el("i");
      fill.style.width = `${Math.max(v, 1)}%`;
      fill.style.setProperty("--c", st.c);
      fill.style.animationDelay = `${0.1 + i * 0.06}s`;
      body.append(el("tr", {},
        el("td", { class: "m-name", text: label }),
        el("td", { class: "m-bar" }, el("span", { class: "meter", "aria-hidden": "true" }, fill)),
        el("td", { class: "m-val", text: String(v) }),
        el("td", { class: "m-status", text: st.word })));
    });
  notScoredRow(body, scores);
}

function notScoredRow(body, scores) {
  if (typeof scores.criteria.pacing === "number") return;
  body.append(el("tr", { class: "m-off" },
    el("td", { class: "m-name", text: "Pacing" }),
    el("td", { class: "m-bar" }, el("span", { class: "meter", "aria-hidden": "true" })),
    el("td", { class: "m-val", text: "–" }),
    el("td", { class: "m-status", text: "Add a time limit to score it" })));
}

async function rejudge() {
  const sel = $("re-purpose");
  const fd = new FormData();
  fd.append("file", state.file);
  fd.append("profile", sel.value);
  fd.append("delivery", state.delivery || "present");
  if (state.minutes) fd.append("time_limit_min", state.minutes);
  if (sel.value === "custom") {
    if ($("custom-purpose").value.trim()) fd.append("custom_purpose", $("custom-purpose").value.trim());
    if ($("rubric").value.trim()) fd.append("rubric", $("rubric").value.trim());
  }
  const radio = $(`p-${sel.value}`);
  if (radio) radio.checked = true;
  sel.disabled = true;
  $("deck-meta").textContent = `Re-checking as a ${sel.options[sel.selectedIndex].text}…`;
  const t0 = Date.now();
  try {
    showReport(await postAnalyze(fd), Date.now() - t0, { replace: true });
  } catch (err) {
    $("deck-meta").textContent = err.message;
    sel.disabled = false;
  }
}

function countUp(node, target) {
  if (reduceMotion) { node.textContent = target; return; }
  const start = performance.now(), dur = 900;
  const tick = (now) => {
    const k = Math.min(1, (now - start) / dur);
    node.textContent = Math.round(target * (1 - Math.pow(1 - k, 3)));
    if (k < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

function slideChips(slides) {
  if (!slides || !slides.length) return null;
  const wrap = el("div", { class: "slide-chips" });
  slides.slice(0, 8).forEach((n) => {
    const b = el("button", { type: "button", class: "chip-btn", text: `Slide ${n}` });
    b.addEventListener("click", () => jumpToSlide(n));
    wrap.append(b);
  });
  if (slides.length > 8) wrap.append(el("span", { class: "chip-btn", text: `+${slides.length - 8} more` }));
  return wrap;
}

function renderFixes(fixes) {
  const ol = $("fixes");
  ol.replaceChildren();
  if (!fixes.length) { ol.append(el("li", {}, el("p", { class: "empty", text: "Nothing urgent. Your deck passed every check." }))); return; }
  for (const f of fixes) {
    // The slide list is shown as buttons below, so drop it from the sentence.
    const detail = f.slides && f.slides.length ? f.detail.replace(/\s*\((?:on )?slides? [^)]*\)/i, "") : f.detail;
    ol.append(el("li", {}, el("div", {}, el("b", { text: f.title }), el("p", { text: detail }), slideChips(f.slides))));
  }
}

function renderStory(sections, label) {
  const ol = $("sections");
  ol.replaceChildren();
  if (!sections.length) {
    $("story-sub").textContent = "There is no fixed storyline for this purpose.";
    return;
  }
  const covered = sections.filter((s) => s.status === "covered").length;
  $("story-sub").textContent = `${covered} of ${sections.length} sections a ${label.toLowerCase()} usually needs are clearly covered. Missing ones show where they would fit.`;
  for (const s of sections) {
    const where = s.status === "missing"
      ? (s.suggested_after_slide ? `add after slide ${s.suggested_after_slide}` : "add a slide")
      : s.status === "weak" ? `only partly, slide ${s.best_slide}` : `slide ${s.best_slide}`;
    const content = [el("span", { class: "node", "aria-hidden": "true" }), el("b", { text: s.name }), el("small", { text: where }),
      el("span", { class: "visually-hidden", text: ` (${s.status})` })];
    if (s.best_slide && s.status !== "missing") {
      const b = el("button", { type: "button", class: "track-btn", "aria-label": `${s.name}: ${s.status}, show slide ${s.best_slide}` }, ...content);
      b.addEventListener("click", () => jumpToSlide(s.best_slide));
      ol.append(el("li", { class: `is-${s.status}` }, b));
    } else {
      ol.append(el("li", { class: `is-${s.status}` }, ...content));
    }
  }
}

function luminance(hex) {
  const c = hex.replace("#", "").match(/../g).map((h) => parseInt(h, 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}

function renderDeckFlags(flags, palette) {
  const ul = $("deckflags");
  ul.replaceChildren();
  const shown = flags.filter((f) => f.code !== "MISSING_SECTION");
  if (!shown.length) ul.append(el("li", { class: "empty", text: "No deck-wide problems found." }));
  const sev = { high: "High", medium: "Medium", low: "Low" };
  for (const f of shown) ul.append(el("li", { class: `sev-${f.severity}` }, el("span", { class: "sev", text: sev[f.severity] || f.severity }),
    el("div", {}, el("b", { text: f.message }), el("small", { text: f.fix }))));

  const pal = $("palette");
  pal.replaceChildren();
  if (!palette.length) return;
  const strip = el("div", { class: "swatches", role: "img", "aria-label": `Main colours: ${palette.map((c) => c.hex).join(", ")}` });
  for (const c of palette) {
    const sw = el("span", { "data-hex": c.hex, title: `${c.hex}, ${(c.share * 100).toFixed(0)}% of the slides` });
    sw.style.background = c.hex;
    sw.style.setProperty("--share", Math.max(0.04, c.share).toFixed(3));
    sw.style.setProperty("--c", luminance(c.hex) > 0.4 ? "#131C29" : "#FFFFFF");
    strip.append(sw);
  }
  pal.append(el("h3", { text: "Colours on your slides, by area" }), strip,
    el("p", { class: "swatch-hex" }, ...palette.map((c) => el("span", { text: `${c.hex} ${Math.round(c.share * 100)}%` }))));
}


/* ------------------------------------------------------------ red pen over the slide */

const SVGNS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs = {}) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}

// Deterministic wobble, so a slide's marks look the same every time it is shown.
function rng(seed) {
  let t = seed >>> 0;
  return () => { t = (t * 1664525 + 1013904223) >>> 0; return t / 4294967296 - 0.5; };
}

// A hand-drawn loop around a box: four bowed sides, rounded corners, a little overshoot at the end.
function penLoop(x0, y0, x1, y1, seed) {
  const r = rng(seed);
  const j = (k) => r() * k;
  const p = 7;
  const a = [x0 - p + j(4), y0 - p + j(4)], b = [x1 + p + j(5), y0 - p + j(4)];
  const c = [x1 + p + j(4), y1 + p + j(5)], d = [x0 - p + j(5), y1 + p + j(4)];
  const w = x1 - x0, h = y1 - y0;
  const f = (v) => v.toFixed(1);
  return `M${f(a[0] + 10)} ${f(a[1] - 2)}`
    + ` C${f(a[0] + w * .35)} ${f(a[1] - 4 + j(4))}, ${f(b[0] - w * .3)} ${f(b[1] + j(4))}, ${f(b[0])} ${f(b[1])}`
    + ` C${f(b[0] + 4 + j(3))} ${f(b[1] + h * .35)}, ${f(c[0] + j(3))} ${f(c[1] - h * .3)}, ${f(c[0])} ${f(c[1])}`
    + ` C${f(c[0] - w * .35)} ${f(c[1] + 4 + j(4))}, ${f(d[0] + w * .3)} ${f(d[1] + j(4))}, ${f(d[0])} ${f(d[1])}`
    + ` C${f(d[0] - 4 + j(3))} ${f(d[1] - h * .35)}, ${f(a[0] - 2 + j(3))} ${f(a[1] + h * .3)}, ${f(a[0])} ${f(a[1] + 6)}`
    + ` S${f(a[0] + 6)} ${f(a[1] - 6)}, ${f(a[0] + 28)} ${f(a[1] - 5 + j(3))}`;
}

/* The slide image plus an SVG layer of red-pen loops and handwritten numbers, one per flagged area.
   Coordinates use a 1000-wide box with the image's own aspect ratio. */
function markedSlide(s, alt) {
  const fig = el("span", { class: "marked" });
  const img = el("img", { src: s.thumbnail, alt, width: 960, height: 540 });
  fig.append(img);
  const draw = () => {
    const H = img.naturalWidth ? (1000 * img.naturalHeight) / img.naturalWidth : 562.5;
    const layer = svgEl("svg", { class: "pen-layer", viewBox: `0 0 1000 ${H.toFixed(1)}`, preserveAspectRatio: "none", "aria-hidden": "true" });
    const groups = new Map();
    for (const f of s.flags) {
      if (!f.marker || !f.bbox) continue;
      const key = f.bbox.join(",");
      if (!groups.has(key)) groups.set(key, { bbox: f.bbox, markers: [] });
      groups.get(key).markers.push(f.marker);
    }
    const placed = [];
    [...groups.values()].forEach((g, gi) => {
      const [bx, by, bw, bh] = g.bbox;
      const x0 = Math.max(8, bx * 1000), y0 = Math.max(8, by * H);
      const x1 = Math.min(992, (bx + bw) * 1000), y1 = Math.min(H - 8, (by + bh) * H);
      if (x1 <= x0 || y1 <= y0) return;
      const grp = svgEl("g", { class: "pen-group", "data-markers": g.markers.join(" ") });
      const path = svgEl("path", { d: penLoop(x0, y0, x1, y1, s.index * 97 + gi * 13), pathLength: "1" });
      path.style.animationDelay = `${0.15 + gi * 0.35}s`;
      grp.append(path);
      // Handwritten number(s) outside the top-right corner; dodge earlier labels and the edges.
      const label = g.markers.join(", ");
      const lw = 26 + label.length * 20, lh = 54;
      let lx = x1 + 12, ly = y0 + 22;
      if (lx + lw > 995) { lx = x0 - lw - 12; }
      if (lx < 4) { lx = Math.max(4, x1 - lw); ly = y0 - 14 > lh ? y0 - 14 : y1 + lh; }
      while (placed.some(([px, py]) => Math.abs(px - lx) < lw && Math.abs(py - ly) < lh)) ly += lh;
      ly = Math.min(ly, H - 6);
      placed.push([lx, ly]);
      const t = svgEl("text", { x: lx.toFixed(1), y: ly.toFixed(1) });
      t.textContent = label;
      t.style.animationDelay = `${0.6 + gi * 0.35}s`;
      grp.append(t);
      layer.append(grp);
    });
    fig.append(layer);
  };
  if (img.complete && img.naturalWidth) draw(); else img.addEventListener("load", draw, { once: true });
  return fig;
}

function highlightMarkers(markers) {
  document.querySelectorAll(".pen-group").forEach((g) => {
    const mine = markers && g.dataset.markers.split(" ").some((m) => markers.includes(m));
    g.classList.toggle("is-hot", !!mine);
    g.classList.toggle("is-dim", !!markers && !mine);
  });
}

/* ------------------------------------------------------------ light table */

function renderFilmstrip(slides) {
  const ol = $("filmstrip");
  ol.replaceChildren();
  slides.forEach((s, i) => {
    const btn = el("button", { type: "button", class: "frame", "aria-label": `Slide ${s.index}: ${s.title || "Untitled"}, ${s.flags.length ? `${s.flags.length} problem${s.flags.length > 1 ? "s" : ""}` : "no problems"}` },
      s.thumbnail ? el("img", { src: s.thumbnail, alt: "", loading: "lazy", width: 320, height: 180 }) : el("span", { class: "ph", text: `Slide ${s.index}` }),
      el("span", { class: "frame-no", text: String(s.index), "aria-hidden": "true" }),
      s.flags.length ? el("span", { class: "frame-badge", text: String(s.flags.length), "aria-hidden": "true" }) : el("span", { class: "frame-ok", "aria-hidden": "true" }));
    btn.addEventListener("click", () => selectSlide(i));
    ol.append(el("li", { class: s.flags.length ? "" : "is-clean" }, btn));
  });
}

function visibleIndexes() {
  const only = $("only-issues").checked;
  return state.report.slides.map((s, i) => [s, i]).filter(([s]) => !only || s.flags.length).map(([, i]) => i);
}

function selectSlide(i, scrollStrip = true) {
  const slides = state.report.slides;
  const s = slides[i];
  if (!s) return;
  state.current = i;
  const title = s.title || "Untitled slide";

  [...$("filmstrip").querySelectorAll(".frame")].forEach((f, j) => f.setAttribute("aria-current", j === i ? "true" : "false"));
  if (scrollStrip) $("filmstrip").children[i]?.scrollIntoView({ block: "nearest", inline: "nearest" });

  const holder = $("viewer-slide");
  holder.replaceChildren();
  if (s.thumbnail) {
    const b = el("button", { type: "button", "aria-label": `Enlarge slide ${s.index}` },
      markedSlide(s, `Slide ${s.index}: ${title}${s.flags.length ? ", with problems circled in red" : ""}`));
    b.addEventListener("click", () => zoom(s, title));
    holder.append(b);
  } else {
    holder.append(el("div", { class: "ph", text: "Preview not available for this slide" }));
  }

  const vis = visibleIndexes();
  const pos = vis.indexOf(i);
  $("viewer-count").textContent = `Slide ${s.index} of ${slides.length}`;
  $("prev").disabled = pos <= 0;
  $("next").disabled = pos === -1 || pos >= vis.length - 1;
  $("viewer-title").textContent = title;
  const meta = [`${s.word_count} words`];
  if (s.min_font_pt) meta.push(`smallest text ${s.min_font_pt} pt`);
  if (s.image_count) meta.push(`${s.image_count} image${s.image_count > 1 ? "s" : ""}`);
  $("viewer-meta").textContent = meta.join(", ");

  const ul = $("viewer-flags");
  ul.replaceChildren();
  if (!s.flags.length) {
    ul.append(el("li", { class: "clean" }, el("span", { class: "clean-tick", "aria-hidden": "true" }), "Nothing to fix on this slide."));
    return;
  }
  for (const f of s.flags) {
    const li = el("li", f.marker ? { tabindex: "0", "data-marker": String(f.marker) } : {},
      el("span", { class: f.marker ? "marker" : "marker marker-none", text: f.marker ? String(f.marker) : "", "aria-hidden": "true" }),
      el("div", {}, f.marker ? el("span", { class: "visually-hidden", text: `Box ${f.marker}: ` }) : null,
        el("b", { text: f.message }), el("small", { text: f.fix })));
    if (f.marker) {
      const on = () => highlightMarkers([String(f.marker)]);
      const off = () => highlightMarkers(null);
      li.addEventListener("mouseenter", on); li.addEventListener("focus", on);
      li.addEventListener("mouseleave", off); li.addEventListener("blur", off);
    }
    ul.append(li);
  }
}

function step(dir) {
  const vis = visibleIndexes();
  const pos = vis.indexOf(state.current);
  const next = vis[pos + dir];
  if (next !== undefined) selectSlide(next);
}

function jumpToSlide(number) {
  const i = state.report.slides.findIndex((s) => s.index === number);
  if (i < 0) return;
  if ($("only-issues").checked && !state.report.slides[i].flags.length) {
    $("only-issues").checked = false;
    $("filmstrip").classList.remove("only-issues");
  }
  selectSlide(i);
  document.querySelector(".lighttable").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
}

function zoom(s, title) {
  $("zoom-title").textContent = `Slide ${s.index}: ${title}`;
  $("zoom-body").replaceChildren(markedSlide(s, `Slide ${s.index}: ${title}${s.flags.length ? ", with problems circled in red" : ""}`));
  $("zoom-dialog").showModal();
}

/* ------------------------------------------------------------ AI coaching (SSE over fetch) */

function reportWithoutThumbnails() {
  return { ...state.report, slides: state.report.slides.map(({ thumbnail, ...rest }) => rest) };
}

async function streamCoaching() {
  const box = $("coach-text");
  const src = $("coach-src");
  box.textContent = "";
  box.setAttribute("aria-busy", "true");
  src.textContent = "";
  try {
    const res = await fetch(`${API}/critique`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ report: reportWithoutThumbnails() }),
    });
    if (!res.ok || !res.body) throw new Error(String(res.status));
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (!dataLine) continue;
        const ev = JSON.parse(dataLine.slice(6));
        if (ev.type === "token") {
          state.coaching += ev.text;
          box.textContent = state.coaching;
        } else if (ev.type === "done") {
          $("coach-status").textContent = "Coaching notes are ready.";
          src.textContent = ev.source === "qwen"
            ? "Written by Qwen2.5 on our own server, from the measurements above."
            : "Written from the rule checks (the AI model was unavailable).";
        }
      }
    }
  } catch {
    if (!state.coaching) {
      state.coaching = state.report.top_fixes.map((f, i) => `${i + 1}. ${f.title}: ${f.detail}`).join("\n");
      box.textContent = state.coaching;
      src.textContent = "Written from the rule checks (the AI coach couldn't be reached).";
    }
  } finally {
    box.setAttribute("aria-busy", "false");
  }
}

/* ------------------------------------------------------------ prompt & PDF */

function openPrompt() {
  $("prompt-text").value = state.report.ai_prompt || "";
  $("btn-copy").textContent = "Copy prompt";
  $("prompt-dialog").showModal();
  $("prompt-text").scrollTop = 0;
}

async function copyPrompt() {
  const text = $("prompt-text").value;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    $("prompt-text").select();
    document.execCommand("copy");
  }
  $("btn-copy").textContent = "Copied";
  $("copy-status").textContent = "Prompt copied to the clipboard.";
  setTimeout(() => { $("btn-copy").textContent = "Copy prompt"; $("copy-status").textContent = ""; }, 2500);
}

async function downloadPdf() {
  const btn = $("btn-pdf");
  btn.disabled = true;
  btn.textContent = "Preparing PDF…";
  try {
    const res = await fetch(`${API}/report.pdf`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ report: state.report, coaching: state.coaching }),
    });
    if (!res.ok) throw new Error(String(res.status));
    const url = URL.createObjectURL(await res.blob());
    const a = el("a", { href: url, download: `${state.deckName || "deck"}-audit.pdf` });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    btn.textContent = "Download PDF report";
  } catch {
    btn.textContent = "PDF failed. Try again";
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------ init */

document.addEventListener("DOMContentLoaded", () => {
  wireSeat();
  renderPurposes();
  wireDrop();
  $("upload-form").addEventListener("submit", submit);
  $("btn-prompt").addEventListener("click", openPrompt);
  $("btn-copy").addEventListener("click", copyPrompt);
  $("btn-pdf").addEventListener("click", downloadPdf);
  $("btn-again").addEventListener("click", backToUpload);
  $("re-purpose").addEventListener("change", rejudge);
  $("prev").addEventListener("click", () => step(-1));
  $("next").addEventListener("click", () => step(1));
  $("only-issues").addEventListener("change", (e) => {
    $("filmstrip").classList.toggle("only-issues", e.target.checked);
    const vis = visibleIndexes();
    if (vis.length && !vis.includes(state.current)) selectSlide(vis[0]);
    else selectSlide(state.current, false);
  });
  document.querySelector(".lighttable").addEventListener("keydown", (e) => {
    if (e.target.matches("input, textarea")) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); step(-1); }
    if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); step(1); }
  });
  window.addEventListener("popstate", () => {
    if (!state.report) return;
    if (location.hash === "#report") setView("report");
    else setView("landing");
  });
  if (location.hash === "#report") history.replaceState({}, "", location.pathname);
  wakeServer();
});


/* ------------------------------------------------------------ scroll motion */

(function scrollMotion() {
  if (reduceMotion || !("IntersectionObserver" in window)) return;
  document.documentElement.classList.add("motion");
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) { e.target.classList.add("is-in"); io.unobserve(e.target); }
  }, { rootMargin: "0px 0px -4% 0px", threshold: 0 });
  document.querySelectorAll(".reveal").forEach((n) => io.observe(n));

  // Parallax: photos drift slower than the page.
  const layers = [
    [document.querySelector(".stage-photo img"), 0.28],
    [document.querySelector(".band-photo img"), -0.18],
  ].filter(([n]) => n);
  let ticking = false;
  const update = () => {
    ticking = false;
    for (const [img, k] of layers) {
      const box = img.parentElement.getBoundingClientRect();
      if (box.bottom < 0 || box.top > innerHeight) continue;
      const offset = k > 0 ? -box.top * k : (box.top + box.height / 2 - innerHeight / 2) * k - box.height * 0.15;
      img.style.setProperty("--py", `${offset.toFixed(1)}px`);
    }
  };
  addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(update); } }, { passive: true });
  addEventListener("resize", update);
  update();
})();


/* ------------------------------------------------------------ pointer light */

(function pointerLight() {
  if (reduceMotion || !matchMedia("(hover: hover) and (pointer: fine)").matches) return;
  const card = document.querySelector(".hero-card");
  const REACH = 140; // px: how far from a box its edge starts to light up
  let px = -1e4, py = -1e4, queued = false;

  const visible = (n) => n.offsetParent !== null || n.getClientRects().length;

  const paint = () => {
    queued = false;
    // Boxes: the edge nearest the pointer lights up, fading out REACH px away.
    for (const n of document.querySelectorAll(".spot, .lit-surface")) {
      if (!visible(n)) continue;
      const r = n.getBoundingClientRect();
      if (r.bottom < -REACH || r.top > innerHeight + REACH) continue;
      const dx = Math.max(r.left - px, 0, px - r.right);
      const dy = Math.max(r.top - py, 0, py - r.bottom);
      const near = Math.max(0, 1 - Math.hypot(dx, dy) / REACH);
      n.style.setProperty("--cx", `${(px - r.left).toFixed(0)}px`);
      n.style.setProperty("--cy", `${(py - r.top).toFixed(0)}px`);
      n.style.setProperty("--near", near.toFixed(3));
      n.classList.toggle("is-hot", dx === 0 && dy === 0);
    }
    // Banners: a soft light inside them, clipped to their shape.
    for (const n of document.querySelectorAll(".lit-surface")) {
      if (!visible(n)) continue;
      const r = n.getBoundingClientRect();
      const inside = px >= r.left && px <= r.right && py >= r.top && py <= r.bottom;
      n.classList.toggle("is-lit", inside);
      if (inside) {
        n.style.setProperty("--mx", `${(px - r.left).toFixed(0)}px`);
        n.style.setProperty("--my", `${(py - r.top).toFixed(0)}px`);
      }
    }
    // The glass sample card tilts toward the pointer while it's over the banner.
    if (card && visible(card)) {
      const stage = document.getElementById("stage").getBoundingClientRect();
      const over = py >= stage.top && py <= stage.bottom;
      const c = card.getBoundingClientRect();
      card.style.setProperty("--ry", over ? `${(((px - (c.left + c.width / 2)) / stage.width) * 8).toFixed(2)}deg` : "0deg");
      card.style.setProperty("--rx", over ? `${((-(py - (c.top + c.height / 2)) / stage.height) * 6).toFixed(2)}deg` : "0deg");
      card.style.setProperty("--cx", `${(px - c.left).toFixed(0)}px`);
      card.style.setProperty("--cy", `${(py - c.top).toFixed(0)}px`);
    }
  };
  const queue = () => { if (!queued) { queued = true; requestAnimationFrame(paint); } };

  addEventListener("pointermove", (e) => { if (e.pointerType === "mouse") { px = e.clientX; py = e.clientY; queue(); } }, { passive: true });
  addEventListener("scroll", queue, { passive: true });
  document.addEventListener("pointerleave", () => { px = py = -1e4; queue(); });
})();


/* ------------------------------------------------------------ upload sources */

const SOURCES = {
  drive: { title: "Get your deck from Google Drive", steps: [
    "In Google Drive, right-click the .pptx file or the Google Slides deck and choose Share.",
    "Under General access, pick 'Anyone with the link', then Copy link.",
    "Paste it below. Google Slides decks are exported to .pptx for you."] },
  dropbox: { title: "Get your deck from Dropbox", steps: [
    "In Dropbox, hover over the .pptx file and click Share, or Copy link.",
    "Make sure the link is set so anyone with it can view.",
    "Paste it below."] },
  onedrive: { title: "Get your deck from OneDrive", steps: [
    "In OneDrive, select the .pptx file and choose Share.",
    "Set it to 'Anyone with the link can view', then Copy.",
    "Paste it below. SharePoint links from work accounts work too if they allow anyone to view."] },
  link: { title: "Get your deck from a link", steps: [
    "Copy a share link to a .pptx file or a Google Slides deck.",
    "Google Drive, Dropbox, OneDrive and SharePoint links all work.",
    "Paste it below."] },
};

function openMenu(open) {
  const menu = $("source-menu"), btn = $("drop-btn");
  menu.hidden = !open;
  btn.setAttribute("aria-expanded", String(open));
  if (open) menu.querySelector("[role=menuitem]").focus();
}

function pickSource(src) {
  openMenu(false);
  if (src === "computer") return $("file").click();
  if (src === "dropbox" && window.PPT_DROPBOX_APP_KEY) return dropboxChooser();
  openLinkDialog(src);
}

function openLinkDialog(src) {
  const cfg = SOURCES[src] || SOURCES.link;
  $("link-title").textContent = cfg.title;
  $("link-steps").replaceChildren(...cfg.steps.map((t) => el("li", { text: t })));
  $("link-status").textContent = "";
  $("link-url").value = "";
  $("link-dialog").showModal();
  $("link-url").focus();
}

async function fetchFromLink(e) {
  e.preventDefault();
  const url = $("link-url").value.trim();
  const status = $("link-status"), go = $("link-go");
  if (!/^https?:\/\//i.test(url)) { status.textContent = "Paste the full link, starting with https://"; $("link-url").focus(); return; }
  go.disabled = true; go.textContent = "Downloading…"; status.textContent = "";
  try {
    const res = await fetch(`${API}/fetch-link`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url }) });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : `The server returned an error (${res.status}).`);
    }
    const blob = await res.blob();
    const name = res.headers.get("X-Filename") || "Shared deck.pptx";
    setFile(new File([blob], name, { type: blob.type }));
    $("link-dialog").close();
    $("drop-btn").focus();
  } catch (err) {
    status.textContent = err.message || "Couldn't download from that link.";
  } finally {
    go.disabled = false; go.textContent = "Get the deck";
  }
}

// Dropbox's own picker, used when an app key is set in config.js (free at dropbox.com/developers).
function dropboxChooser() {
  const run = () => window.Dropbox.choose({
    linkType: "direct", multiselect: false, extensions: [".pptx"],
    success: async ([file]) => {
      formStatus("Downloading from Dropbox…");
      try {
        const blob = await (await fetch(file.link)).blob();
        setFile(new File([blob], file.name, { type: blob.type }));
      } catch { formError("Couldn't download that file from Dropbox. Try sharing a link instead."); }
    },
  });
  if (window.Dropbox) return run();
  const tag = document.createElement("script");
  tag.src = "https://www.dropbox.com/static/api/2/dropins.js";
  tag.id = "dropboxjs";
  tag.dataset.appKey = window.PPT_DROPBOX_APP_KEY;
  tag.onload = run;
  tag.onerror = () => openLinkDialog("dropbox");
  document.head.append(tag);
}

function wireSources() {
  const btn = $("drop-btn"), menu = $("source-menu");
  btn.addEventListener("click", () => openMenu(menu.hidden));
  menu.addEventListener("click", (e) => { const b = e.target.closest("[data-src]"); if (b) pickSource(b.dataset.src); });
  menu.addEventListener("keydown", (e) => {
    const items = [...menu.querySelectorAll("[role=menuitem]")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
    if (e.key === "Home") { e.preventDefault(); items[0].focus(); }
    if (e.key === "End") { e.preventDefault(); items.at(-1).focus(); }
    if (e.key === "Escape" || e.key === "Tab") { openMenu(false); if (e.key === "Escape") btn.focus(); }
  });
  document.addEventListener("pointerdown", (e) => { if (!menu.hidden && !e.target.closest("#drop")) openMenu(false); });
  $("link-form").addEventListener("submit", fetchFromLink);
  $("link-cancel").addEventListener("click", () => $("link-dialog").close());
}
