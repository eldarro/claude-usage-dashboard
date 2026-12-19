"use strict";

const $ = id => document.getElementById(id);
const HOUR = 3600, DAY = 86400, WEEK = 7 * DAY;
let data;
const view = { unit: "all", offset: 0, computer: "", project: "", type: "", measure: "cost", sort: "cost", desc: true, estimates: true };
try { Object.assign(view, JSON.parse(localStorage.getItem("view")), { offset: 0 }); } catch { /* first visit */ }

// ------------------------------------------------------------------ helpers

const SVG_TAGS = new Set(["svg", "g", "path", "line", "text"]);

function el(tag, props = {}, ...children) {
  const node = SVG_TAGS.has(tag) ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "style") Object.assign(node.style, v);
    else if (v === true && !k.startsWith("aria-")) node.setAttribute(k, "");
    else if (v != null && (v !== false || k.startsWith("aria-"))) node.setAttribute(k, v);
  }
  node.append(...children.flat().filter(c => c != null));
  return node;
}

const whole = n => Math.round(n).toLocaleString("en-US");
const money = n => "$" + n.toLocaleString("en-US", n > 0 && n < 100 ? { minimumFractionDigits: 2, maximumFractionDigits: 2 } : { maximumFractionDigits: 0 });
const axisMoney = n => "$" + n.toLocaleString("en-US", { maximumFractionDigits: 2 });
const compact = n => n < 10000 ? whole(n) : new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(n);
const percent = n => n > 0 && n < .01 ? "<1%" : Math.round(n * 100) + "%";
const plural = (n, word) => `${whole(n)} ${word}${n === 1 ? "" : "s"}`;
const day = (t, opts = { month: "short", day: "numeric", year: "numeric" }) => new Date(t * 1000).toLocaleDateString("en-US", opts);
const sum = (rows, pick) => rows.reduce((a, r) => a + pick(r), 0);
const groupSum = (rows, key, pick) => {
  const m = new Map();
  for (const r of rows) m.set(key(r), (m.get(key(r)) || 0) + pick(r));
  return m;
};

// ------------------------------------------------------------------ periods

const at = (y, m, d) => new Date(y, m, d).getTime() / 1000;

function period(unit = view.unit, offset = view.offset) {
  const now = new Date(data.generated * 1000), y = now.getFullYear(), m = now.getMonth();
  if (unit === "week") {
    const monday = now.getDate() - (now.getDay() + 6) % 7 + offset * 7;
    const start = at(y, m, monday), end = at(y, m, monday + 7);
    return { start, end, label: `${day(start, { month: "short", day: "numeric" })} – ${day(end - 2 * HOUR)}` };
  }
  if (unit === "month") {
    const start = at(y, m + offset, 1);
    return { start, end: at(y, m + offset + 1, 1), label: day(start, { month: "long", year: "numeric" }) };
  }
  if (unit === "year") return { start: at(y + offset, 0, 1), end: at(y + offset + 1, 0, 1), label: String(y + offset) };
  const first = new Date(firstShown() * 1000);
  return { start: at(first.getFullYear(), first.getMonth(), first.getDate()), end: at(y, m, now.getDate() + 1), label: `Since ${day(firstShown())}` };
}

/** Start of the shown history: estimates can reach back before the first log. */
const firstShown = () => view.estimates && data.estUsage.length ? Math.min(data.first, data.firstEstimated) : data.first;

/** Split a period into the columns of the chart: days, weeks or months. */
function bins(p) {
  const s = new Date(p.start * 1000), y = s.getFullYear(), m = s.getMonth(), d = s.getDate();
  const out = [];
  if (view.unit === "week" || view.unit === "month") {
    for (let i = 0; at(y, m, d + i) < p.end; i++) {
      const start = at(y, m, d + i);
      out.push({ start, end: at(y, m, d + i + 1), label: view.unit === "week" ? day(start, { weekday: "short" }) : String(d + i), full: day(start, { weekday: "long", month: "long", day: "numeric" }) });
    }
  } else if (view.unit === "all" && p.end - p.start < 60 * WEEK) {
    const monday = d - (s.getDay() + 6) % 7;
    for (let i = 0; at(y, m, monday + i) < p.end; i += 7) {
      const start = at(y, m, monday + i);
      out.push({ start, end: at(y, m, monday + i + 7), label: day(start, { month: "short", day: "numeric" }), full: "Week of " + day(start) });
    }
  } else {
    for (let i = 0; at(y, m + i, 1) < p.end; i++) {
      const start = at(y, m + i, 1);
      out.push({ start, end: at(y, m + i + 1, 1), label: day(start, view.unit === "all" ? { month: "short", year: "2-digit" } : { month: "short" }), full: day(start, { month: "long", year: "numeric" }) });
    }
  }
  return out;
}

const isCode = e => e.kind === "code" || e.kind === "temporary";
const logged = rows => rows.filter(r => !r.estimated);
const ESTIMATE = { name: "Estimated from git history", color: "url(#estimate-hatch)", stroke: "var(--estimate)", swatch: "var(--estimate)" };
const typeOf = r => data.projects[r.project].type;
const inside = p => r => r.hour * HOUR >= p.start && r.hour * HOUR < p.end;
const onComputer = r => !view.computer || data.computers[r.computer].id === view.computer;
const ofProject = r => (!view.project || data.projects[r.project].path === view.project) && (!view.type || typeOf(r) === view.type);
const matches = r => onComputer(r) && ofProject(r);

/** Plan weeks that reset in a period, plus the current one if the period includes today. */
const planWeeks = p => data.limits.filter(w => w.end > p.start && (w.end <= p.end || (w.start < data.generated && data.generated < p.end)));

// ------------------------------------------------------------------ tooltip and chart

function showTip(x, y, title, rows) {
  const tip = $("tip");
  tip.replaceChildren(el("strong", {}, title), ...rows.map(([value, label, color]) =>
    el("div", {}, color ? el("i", { style: { background: color } }) : null, el("b", {}, value), el("span", {}, label))));
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, x + 16 + box.width > innerWidth ? x - box.width - 16 : x + 16) + "px";
  tip.style.top = Math.max(8, Math.min(y + 12, innerHeight - box.height - 8)) + "px";
}
const hideTip = () => { $("tip").hidden = true; };

function ticks(max) {
  const size = 10 ** Math.floor(Math.log10(max / 4));
  const step = [1, 2, 2.5, 5, 10].map(k => k * size).find(s => max / s <= 4.001);
  return Array.from({ length: Math.ceil(max / step - 1e-9) + 1 }, (_, i) => i * step);
}

/** columns: [{label, full, parts: [{value, color}], tip: [[value, label, color]], faded}] */
function columnChart(box, columns, { axis, height = 240, full, name }) {
  const width = box.clientWidth;
  if (!width) return;
  const max = full || Math.max(...columns.map(c => sum(c.parts, p => p.value)));
  if (!(max > 0)) return box.replaceChildren(el("p", { class: "empty" }, "No usage in this period."));
  const scale = ticks(max), top = scale[scale.length - 1];
  const left = 12 + Math.max(...scale.map(t => axis(t).length)) * 7, bottom = 24, head = 22;
  const plot = height - bottom - head, slot = (width - left) / columns.length;
  const bar = Math.min(24, Math.max(2, slot - (slot > 8 ? 4 : 1)));
  const yOf = v => head + plot * (1 - v / top);
  const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", tabindex: 0, "aria-label": `${name}. Use the arrow keys to read each column.` });
  for (const t of scale) {
    svg.append(
      el("line", { x1: left, x2: width, y1: yOf(t), y2: yOf(t), stroke: t ? "var(--grid)" : "var(--axis)" }),
      el("text", { x: left - 8, y: yOf(t) + 4, "text-anchor": "end" }, axis(t)));
  }
  const every = Math.ceil((Math.max(...columns.map(c => c.label.length)) * 7 + 10) / slot);
  const groups = columns.map((c, i) => {
    const x = left + slot * i + (slot - bar) / 2, g = el("g", { opacity: c.faded ? .35 : 1 });
    const parts = c.parts.filter(p => p.value > 0);
    let y = yOf(0);
    parts.forEach((p, n) => {
      const full = plot * p.value / top, last = n === parts.length - 1;
      const h = Math.max(1, full - (last ? 0 : Math.min(2, full / 2))), r = last ? Math.min(4, h, bar / 2) : 0;
      g.append(el("path", { fill: p.color, stroke: p.stroke, "stroke-width": p.stroke && 1,
        d: `M${x},${y} v${-(h - r)} q0,${-r} ${r},${-r} h${bar - 2 * r} q${r},0 ${r},${r} v${h - r} z` }));
      y -= full;
    });
    svg.append(g);
    if (i % every === 0) svg.append(el("text", { x: left + slot * (i + .5), y: height - 6, "text-anchor": "middle" }, c.label));
    return g;
  });
  let active = -1;
  const select = (i, x, y) => {
    if (groups[active]) groups[active].style.filter = "";
    active = i;
    if (i < 0) return hideTip();
    groups[i].style.filter = "brightness(1.12)";
    const r = svg.getBoundingClientRect();
    showTip(x ?? r.left + left + slot * (i + .5), y ?? r.top + head, columns[i].full, columns[i].tip);
  };
  svg.addEventListener("pointermove", e => {
    const i = Math.floor((e.clientX - svg.getBoundingClientRect().left - left) / slot);
    select(i >= 0 && i < columns.length ? i : -1, e.clientX, e.clientY);
  });
  svg.addEventListener("pointerleave", () => select(-1));
  svg.addEventListener("blur", () => select(-1));
  svg.addEventListener("keydown", e => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (step) { e.preventDefault(); select(Math.max(0, Math.min(columns.length - 1, active + step))); }
    if (e.key === "Escape") select(-1);
  });
  box.replaceChildren(svg);
}

/** heads: [[label, isNumber]]; a cell is text or a ready-made <td>. */
function table(heads, rows) {
  return el("table", {},
    el("thead", {}, el("tr", {}, heads.map(([label, num]) => el("th", { class: num && "num", scope: "col" }, label)))),
    el("tbody", {}, rows.map(r => el("tr", {}, r.map((c, i) => c instanceof Element ? c : el("td", { class: heads[i][1] && "num" }, c))))));
}

// ------------------------------------------------------------------ sections

function drawFilters(p) {
  for (const b of $("units").children) b.setAttribute("aria-pressed", b.dataset.unit === view.unit);
  for (const b of $("measures").children) b.setAttribute("aria-pressed", b.dataset.measure === view.measure);
  $("period").textContent = p.label;
  $("earlier").hidden = $("later").hidden = view.unit === "all";
  $("earlier").disabled = p.start <= firstShown();
  $("estimates-toggle").hidden = !data.estUsage.length;
  $("estimates").checked = view.estimates;
  $("later").disabled = view.offset >= 0;
  const names = [...data.projects].sort((a, b) => a.name.localeCompare(b.name));
  $("project").replaceChildren(el("option", { value: "" }, "All projects"), ...names.map(x =>
    el("option", { value: x.path }, names.some(n => n !== x && n.name === x.name) ? x.path : x.name)));
  $("project").value = view.project;
  $("type").replaceChildren(el("option", { value: "" }, "All types"), ...Object.entries(data.types).map(([k, v]) => el("option", { value: k }, v)));
  $("type").value = view.type;
  $("computer-filter").hidden = data.computers.length < 2;
  $("computer").replaceChildren(el("option", { value: "" }, "All computers"), ...data.computers.map(c => el("option", { value: c.id }, c.name)));
  $("computer").value = view.computer;
  $("clear").hidden = !view.computer && !view.project && !view.type;
}

function drawTiles(p, usage, edits, allUsage, allEdits) {
  const before = view.unit === "all" ? null : period(view.unit, view.offset - 1);
  const compare = before && before.end > firstShown()
    ? (rows, value) => `${value(rows.filter(r => matches(r) && inside(before)(r)))} the ${view.unit} before` : () => null;
  const code = rows => sum(rows.filter(isCode), e => e.added);
  const lines = kind => sum(edits, e => e.kind === kind ? e.added : 0);
  const sessions = rows => whole(new Set(logged(rows).map(r => r.session)).size);
  const days = new Set(logged(usage).map(r => new Date(r.hour * HOUR * 1000).toDateString())).size;
  const guessed = usage.filter(r => r.estimated), guessedCode = code(edits.filter(e => e.estimated));
  const estimated = (value, text) => guessed.length ? `~${value} ${text}` : null;
  const price = data.settings.plan_price;
  const months = Math.max(0, Math.min(p.end, data.generated) - Math.max(p.start, firstShown())) / (365.25 / 12 * DAY);
  const tile = (label, value, ...notes) => el("div", { class: "tile" },
    el("div", { class: "muted" }, label), el("div", { class: "value" }, value), notes.filter(Boolean).map(n => el("small", {}, n)));
  $("tiles").replaceChildren(
    tile("Cost at API prices", money(sum(usage, r => r.usd)), estimated(money(sum(guessed, r => r.usd)), "of it estimated from git history"),
      compare(allUsage, rows => money(sum(rows, r => r.usd))),
      price && !view.computer && !view.project && !view.type && `Your plan cost about ${money(price * months)} over this time`),
    tile("Tokens", compact(sum(usage, r => r.tokens)), estimated(compact(sum(guessed, r => r.tokens)), "estimated"),
      `${compact(sum(usage, r => r.output))} written by Claude${guessed.length ? " in logged sessions" : ""}`,
      compare(allUsage, rows => compact(sum(rows, r => r.tokens)))),
    tile("Lines of code written", whole(code(edits)), estimated(whole(guessedCode), "estimated from git commits"),
      `${whole(lines("temporary"))} of them in temporary scripts`,
      `${whole(lines("docs"))} more in documents`, compare(allEdits, rows => whole(code(rows)))),
    tile("Sessions", sessions(usage), `on ${plural(days, "active day")}`, guessed.length ? "Estimates have no sessions" : null,
      compare(allUsage, sessions)),
    limitTile(p, tile));
}

const MEASURES = {
  cost: { title: "Cost at API prices", format: money, axis: axisMoney, pick: r => r.usd },
  tokens: { title: "Tokens", format: compact, axis: compact, pick: r => r.tokens },
  lines: { title: "Lines of code written", format: whole, axis: compact, pick: r => r.added },
};

function drawTrend(p, usage, edits) {
  const { title, format, axis, pick } = MEASURES[view.measure];
  $("trend-title").textContent = title;
  const all = view.measure === "lines" ? edits.filter(isCode) : usage, rows = logged(all);
  const guessed = all.filter(r => r.estimated && pick(r) > 0);
  const used = Object.keys(data.types).filter(t => rows.some(r => typeOf(r) === t && pick(r) > 0));
  const columns = bins(p).map(b => {
    const by = groupSum(rows.filter(inside(b)), typeOf, pick);
    const parts = used.map(t => ({ value: by.get(t) || 0, color: `var(--${t})`, name: data.types[t] }));
    if (guessed.length) parts.push({ ...ESTIMATE, value: sum(guessed.filter(inside(b)), pick) });
    const total = sum(parts, x => x.value);
    const tip = parts.filter(x => x.value > 0).map(x => [format(x.value), x.name, x.swatch || x.color]);
    return { ...b, parts, total, tip: tip.length === 1 ? tip : [[format(total), "in total"], ...tip] };
  });
  $("legend").replaceChildren(...used.map(t => el("span", {}, el("i", { class: "swatch", style: { background: `var(--${t})` } }), data.types[t])),
    guessed.length ? el("span", {}, el("i", { class: "swatch hatch" }), ESTIMATE.name) : null);
  $("estimate-note").hidden = !guessed.length;
  const e = data.estimate;
  if (guessed.length && e) {
    $("estimate-note").textContent = `Hatched parts are estimates for time without session logs, made from ${plural(e.commits, "git commit")} ` +
      `between ${day(e.first)} and ${day(e.last)} that no logged session explains. ` +
      `In all, about ${money(e.central.usd)} and ${compact(e.central.tokens)} tokens; likely ${money(e.low.usd)} to ${money(e.high.usd)}. ` +
      (e.measured ? "Tokens per line of code are measured on your logged sessions." : "Tokens per line of code are a typical figure, not measured here.");
  }
  columnChart($("trend"), columns, { axis, name: title + " over time" });
  $("trend-table").replaceChildren(table([["Period"], ...used.map(t => [data.types[t], 1]), ...(guessed.length ? [["Estimated", 1]] : []), ["Total", 1]],
    columns.filter(c => c.total > 0).map(c => [c.full, ...c.parts.map(x => format(x.value)), format(c.total)])));
}

function drawTypes(usage, edits) {
  const cost = groupSum(usage, typeOf, r => r.usd), lines = groupSum(edits.filter(isCode), typeOf, e => e.added);
  const guessed = groupSum(usage.filter(r => r.estimated), typeOf, r => r.usd);
  const total = sum(usage, r => r.usd), max = Math.max(...cost.values(), 0), width = v => (max ? 100 * v / max : 0) + "%";
  const rows = [...cost].sort((a, b) => b[1] - a[1]).map(([t, v]) => {
    const g = guessed.get(t) || 0;
    return el("button", {
      type: "button", class: "type-row", "aria-pressed": view.type === t,
      onclick: () => change({ type: view.type === t ? "" : t }),
    },
      el("span", {}, data.types[t]),
      el("span", { class: "track" },
        v - g > 0 ? el("span", { class: "fill", style: { width: width(v - g), background: `var(--${t})` } }) : null,
        g > 0 ? el("span", { class: "fill hatch", title: `~${money(g)} estimated`, style: { width: width(g) } }) : null),
      el("span", { class: "num" }, money(v), el("small", {},
        `${percent(total ? v / total : 0)}, ${plural(lines.get(t) || 0, "line")}${g > 0 ? `, ~${money(g)} estimated` : ""}`)));
  });
  $("by-type").replaceChildren(...(rows.length ? rows : [el("p", { class: "empty" }, "No usage in this period.")]));
}

const clock = t => new Date(t * 1000).toLocaleString("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

/** The weekly limit in the words of Claude's usage page: percent used. Finished weeks are averaged; the current one stands alone. */
function limitTile(p, tile) {
  const read = planWeeks(p).filter(w => w.percent != null), finished = read.filter(w => w.end <= data.generated);
  const shown = finished.length ? finished : read;
  if (!shown.length) return tile("Weekly limit used", "–", "No reading for this period", "Whole account, all computers");
  const used = Math.round(sum(shown, w => w.percent) / shown.length), last = shown[shown.length - 1];
  return tile("Weekly limit used", used + "%",
    `${100 - used}% left` + (finished.length > 1 ? `, on average over ${finished.length} weeks`
      : finished.length ? ` when the week ended ${day(last.end)}` : `, resets ${clock(last.end)}`),
    shown.length === 1 && last.fable != null && `Fable: ${last.fable}% used`,
    "Whole account, all computers");
}

const LIMITS = [["percent", "All models", "var(--software)"], ["fable", "Fable", "var(--research)"]];

function drawLimits(p) {
  const known = data.limits.filter(w => w.percent != null || w.fable != null), now = data.limits[data.limits.length - 1];
  $("limit-now").replaceChildren(...(!now || now.read_at == null
    ? [el("p", {}, "There is no reading for the current week yet. Add one in Plan settings.")]
    : [...LIMITS.filter(([key]) => now[key] != null).map(([key, label, color]) => el("div", { class: "meter" },
      el("span", {}, label),
      el("span", { class: "meter-track", role: "meter", "aria-label": label, "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": now[key] },
        el("span", { class: "fill", style: { width: now[key] + "%", background: color } })),
      el("span", { class: "num" }, now[key] + "% used"))),
    el("p", { class: "muted" }, `Read ${clock(now.read_at)}. Resets ${clock(now.end)}.`)]));
  $("limit-history").hidden = !known.some(w => w.end <= data.generated);
  if ($("limit-history").hidden) return;
  const shown = data.limits.slice(-26);
  $("limit-charts").replaceChildren(...LIMITS.filter(([key]) => shown.some(w => w[key] != null)).map(([key, label, color]) => {
    const box = el("div", { class: "chart" });
    requestAnimationFrame(() => columnChart(box, shown.map(w => ({
      label: day(w.start, { month: "short", day: "numeric" }), full: `Week from ${day(w.start)}`, faded: w.end <= p.start || w.start >= p.end,
      parts: [{ value: w[key] || 0, color }],
      tip: w[key] == null ? [["–", "no reading"]] : [[w[key] + "%", "used", color], [100 - w[key] + "%", "left"], [clock(w.read_at), "last reading"]],
    })), { axis: t => t + "%", height: 150, full: 100, name: `${label}, percent of the weekly limit used` }));
    return el("div", {}, el("h3", {}, label), box);
  }));
  const cell = v => v == null ? "–" : v + "%";
  $("limit-table").replaceChildren(table([["Week from"], ["All models used", 1], ["Fable used", 1], ["Last reading", 1]],
    [...shown].reverse().map(w => [day(w.start), cell(w.percent), cell(w.fable), w.read_at ? clock(w.read_at) : "–"])));
}

function drawComputers(p, allUsage, allEdits) {
  $("computers-card").hidden = !data.pool;
  if (!data.pool) return;
  const keep = r => ofProject(r) && inside(p)(r);
  const usage = allUsage.filter(keep), edits = allEdits.filter(e => keep(e) && isCode(e)), { sessions, replies } = data.shared;
  $("computers-note").textContent = data.computers.length < 2
    ? `Only this computer so far. On each other computer, start the dashboard, select “Combine computers” and enter ${data.pool.repository}.`
    : "Select a computer to see only that one." + (sessions ? ` ${plural(sessions, "session")} ${sessions === 1 ? "was" : "were"} found on more than one computer. ` +
      `Replies in both places (${whole(replies)}) are counted once, on the computer where they seem to have started.` : "");
  $("computers").replaceChildren(table(
    [["Computer"], ["Cost", 1], ["Tokens", 1], ["Lines of code", 1], ["Sessions", 1], ["Last used", 1], ["Last upload", 1]],
    data.computers.map((c, i) => {
      const mine = usage.filter(r => r.computer === i), seen = logged(mine), guessed = sum(mine, r => r.estimated ? r.usd : 0);
      const last = Math.max(0, ...groupSum(seen, r => r.hour, () => 1).keys());
      return [el("td", { class: "title" },
        el("button", { type: "button", class: "link", "aria-pressed": view.computer === c.id, onclick: () => change({ computer: view.computer === c.id ? "" : c.id }) }, c.name),
        c.id === data.pool.this ? el("small", {}, "This computer") : null),
      el("td", { class: "num" }, money(sum(mine, r => r.usd)), guessed > 0 ? el("small", {}, `~${money(guessed)} estimated`) : null),
      compact(sum(mine, r => r.tokens)), whole(sum(edits.filter(e => e.computer === i), e => e.added)),
      whole(new Set(seen.map(r => r.session)).size), last ? day(last * HOUR) : "–", day(c.updated)];
    })));
}

function drawMatches() {
  const shown = data.pool ? data.matches.filter(m => m.members.length > 1 || m.why === "Your choice") : [];
  $("matches-box").hidden = !data.pool || data.projects.length < 2;
  if (!data.pool) return;
  const joined = shown.filter(m => m.members.length > 1).length, name = path => path.split("/").pop();
  $("matches-title").textContent = joined ? `${plural(joined, "project")} combined from several folders` : "Combine projects";
  const places = m => [...new Set(m.members.map(x => x[1]))].map(path =>
    el("div", {}, path, el("small", {}, m.members.filter(x => x[1] === path).map(x => x[0]).join(", "))));
  $("matches").replaceChildren(...(shown.length ? [table([["Project"], ["Folders"], ["Why"], [""]], shown.map(m => [
    el("td", { class: "title" }, name(m.path)), el("td", { class: "title" }, places(m)), m.why,
    el("td", {}, m.why === "Same Git repository" ? null : el("button", {
      type: "button", onclick: () => save({ match: { [m.why === "Your choice" ? "reset" : "separate"]: [m.path] } }),
    }, m.why === "Your choice" ? "Undo" : "Separate"))]))] : []));
  const paths = [...data.matches].sort((a, b) => name(a.path).localeCompare(name(b.path)));
  for (const field of ["first", "second"]) {
    $("combine").elements[field].replaceChildren(el("option", { value: "" }, "Choose a project"), ...paths.map(m =>
      el("option", { value: m.path }, paths.some(n => n !== m && name(n.path) === name(m.path)) ? m.path : name(m.path))));
  }
}

function drawProjects(usage, edits) {
  const rows = new Map();
  const row = i => {
    if (!rows.has(i)) rows.set(i, { i, name: data.projects[i].name, type: data.types[data.projects[i].type], cost: 0, guessed: 0, tokens: 0, lines: 0, ids: new Set(), last: 0 });
    return rows.get(i);
  };
  for (const r of usage) {
    const x = row(r.project);
    x.cost += r.usd; x.tokens += r.tokens; x.last = Math.max(x.last, r.hour * HOUR);
    if (r.estimated) x.guessed += r.usd; else x.ids.add(r.session);
  }
  for (const e of edits) if (isCode(e)) row(e.project).lines += e.added;
  const key = view.sort, list = [...rows.values()].map(x => ({ ...x, sessions: x.ids.size }));
  list.sort((a, b) => (typeof a[key] === "string" ? a[key].localeCompare(b[key]) : a[key] - b[key]) * (view.desc ? -1 : 1));
  const heads = [["name", "Project"], ["type", "Type of work"], ["cost", "Cost", 1], ["tokens", "Tokens", 1], ["lines", "Lines of code", 1], ["sessions", "Sessions", 1], ["last", "Last used", 1]];
  if (!list.length) return $("projects").replaceChildren(el("p", { class: "empty" }, "No usage in this period."));
  $("projects").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, heads.map(([k, label, num]) =>
      el("th", { scope: "col", class: num && "num", "aria-sort": k === key ? (view.desc ? "descending" : "ascending") : null },
        el("button", { type: "button", onclick: () => change({ sort: k, desc: k === key ? !view.desc : !!num }) }, label, k === key ? (view.desc ? " ↓" : " ↑") : ""))))),
    el("tbody", {}, list.map(x => {
      const p = data.projects[x.i];
      return el("tr", {},
        el("td", { class: "title" },
          el("button", { type: "button", class: "link", onclick: () => change({ project: view.project === p.path ? "" : p.path }) }, p.name),
          p.path === p.name ? null : el("small", {}, p.path)),
        el("td", {}, el("select", { "aria-label": `Type of work for ${p.name}`, onchange: e => save({ types: { [p.path]: e.target.value } }) },
          Object.entries(data.types).map(([k, v]) => el("option", { value: k, selected: k === p.type }, v)))),
        el("td", { class: "num" }, money(x.cost), x.guessed > 0 ? el("small", {}, `~${money(x.guessed)} estimated`) : null),
        ...[compact(x.tokens), whole(x.lines), whole(x.sessions), x.last ? day(x.last) : "–"].map(v => el("td", { class: "num" }, v)));
    }))));
}

const modelName = m => m.replace(/^claude-/, "").replace(/-(\d+)-(\d+)$/, " $1.$2").replace(/-(\d+)$/, " $1").replace(/^./, c => c.toUpperCase());

function drawModels(usage) {
  const rows = new Map();
  for (const r of usage) {
    if (!rows.has(r.model)) rows.set(r.model, [0, 0, 0, 0, 0]);
    const x = rows.get(r.model);
    [r.input, r.output, r.read, r.write, r.usd].forEach((v, i) => { x[i] += v; });
  }
  $("models").replaceChildren(table([["Model"], ["Input", 1], ["Output", 1], ["Cache reads", 1], ["Cache writes", 1], ["Cost", 1]],
    [...rows].sort((a, b) => b[1][4] - a[1][4]).map(([m, x]) =>
      [modelName(data.models[m]), ...x.slice(0, 4).map(compact), data.models[m] in data.unpriced ? "No price" : money(x[4])])));
}

function drawSessions(usage, edits) {
  const lines = groupSum(edits.filter(isCode), e => e.session, e => e.added);
  const last = new Map(), project = new Map();
  for (const r of usage) {
    last.set(r.session, Math.max(last.get(r.session) || 0, r.hour * HOUR));
    project.set(r.session, r.project);
  }
  const top = [...groupSum(usage, r => r.session, r => r.usd)].sort((a, b) => b[1] - a[1]).slice(0, 10);
  $("sessions").replaceChildren(table([["Session"], ["Last used", 1], ["Lines of code", 1], ["Cost", 1]], top.map(([s, usd]) => [
    el("td", { class: "title" }, data.sessions[s], el("small", {}, data.projects[project.get(s)].name)),
    day(last.get(s)), whole(lines.get(s) || 0), money(usd)])));
}

function draw() {
  if (view.project && !data.projects.some(p => p.path === view.project)) view.project = "";
  if (view.computer && !data.computers.some(c => c.id === view.computer)) view.computer = "";
  hideTip();
  const p = period(), keep = r => matches(r) && inside(p)(r);
  const withEstimates = view.estimates && data.estUsage.length > 0;
  const allUsage = withEstimates ? data.usage.concat(data.estUsage) : data.usage;
  const allEdits = withEstimates ? data.edits.concat(data.estEdits) : data.edits;
  const usage = allUsage.filter(keep), edits = allEdits.filter(keep);
  drawFilters(p);
  drawTiles(p, usage, edits, allUsage, allEdits);
  drawTrend(p, usage, edits);
  drawTypes(usage, edits);
  drawLimits(p);
  drawComputers(p, allUsage, allEdits);
  drawProjects(usage, edits);
  drawMatches();
  drawModels(logged(usage));
  drawSessions(logged(usage), logged(edits));
  const unpriced = Object.keys(data.unpriced), problem = data.pool && data.pool.problem;
  const notices = [
    problem && `Not in step with your other computers. ${problem}.`,
    unpriced.length && `No price is listed for ${unpriced.join(", ")}, so the totals leave out that cost. Add the price to usage/pricing.json.`,
    !data.usage.length && "No Claude sessions found yet."].filter(Boolean);
  $("notice").hidden = !notices.length;
  $("notice").textContent = notices.join(" ");
  $("open-pool").textContent = data.pool ? "Computers" : "Combine computers";
  $("source").textContent = `${data.computer}, updated ${new Date(data.generated * 1000).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}`;
  $("footer").textContent = `Costs use Anthropic’s API prices as of ${data.prices_checked}. On a subscription you don’t pay these amounts.`;
}

// ------------------------------------------------------------------ loading and saving

function unpack(raw) {
  raw.usage = raw.usage.map(([hour, project, model, session, input, output, read, write, usd, , computer = 0]) =>
    ({ hour, project, model, session, input, output, read, write, usd, computer, tokens: input + output + read + write }));
  raw.edits = raw.edits.map(([hour, project, session, kind, added, removed, computer = 0]) => ({ hour, project, session, kind, added, removed, computer }));
  raw.computers = raw.computers || [{ id: "", name: raw.computer }];
  raw.first = raw.usage.reduce((t, r) => Math.min(t, r.hour * HOUR), raw.generated);
  // Estimates from git history join the same lists, marked so every section can tell them apart.
  raw.estUsage = [];
  raw.estEdits = [];
  for (const [hour, project, tokens, usd, code, docs, computer = 0] of raw.estimated || []) {
    raw.estUsage.push({ hour, project, computer, tokens, usd, input: 0, output: 0, read: 0, write: 0, estimated: true });
    if (code) raw.estEdits.push({ hour, project, computer, kind: "code", added: code, removed: 0, estimated: true });
    if (docs) raw.estEdits.push({ hour, project, computer, kind: "docs", added: docs, removed: 0, estimated: true });
  }
  raw.firstEstimated = raw.estUsage.reduce((t, r) => Math.min(t, r.hour * HOUR), raw.generated);
  return raw;
}

function change(next) {
  Object.assign(view, next);
  localStorage.setItem("view", JSON.stringify(view));
  draw();
}

async function load(url, changes) {
  const options = changes && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes) };
  const response = await fetch(url, options), body = await response.json();
  if (!response.ok) throw new Error(body.error);
  data = unpack(body);
  $("main").hidden = false;
  draw();
}

async function save(changes) {
  try {
    await load("api/settings", changes);
    return null;
  } catch (e) {
    $("notice").hidden = false;
    return $("notice").textContent = `Couldn’t save: ${e.message}.`;
  }
}

async function refresh() {
  $("refresh").disabled = true;
  try { await load("api/data"); } catch (e) {
    console.error(e);
    $("source").textContent = "Can’t load the usage data. Check that the dashboard program is still running, then refresh.";
  }
  $("refresh").disabled = false;
}

$("units").addEventListener("click", e => e.target.dataset.unit && change({ unit: e.target.dataset.unit, offset: 0 }));
$("measures").addEventListener("click", e => e.target.dataset.measure && change({ measure: e.target.dataset.measure }));
$("earlier").addEventListener("click", () => change({ offset: view.offset - 1 }));
$("later").addEventListener("click", () => change({ offset: view.offset + 1 }));
$("computer").addEventListener("change", e => change({ computer: e.target.value }));
$("project").addEventListener("change", e => change({ project: e.target.value }));
$("type").addEventListener("change", e => change({ type: e.target.value }));
$("clear").addEventListener("click", () => change({ computer: "", project: "", type: "" }));
$("combine").addEventListener("submit", e => {
  e.preventDefault();
  const { first, second } = e.target.elements;
  if (first.value !== second.value) save({ match: { combine: [first.value, second.value] } });
});
$("estimates").addEventListener("change", e => change({ estimates: e.target.checked, offset: 0 }));
$("refresh").addEventListener("click", refresh);

const form = $("settings-form").elements;
$("open-settings").addEventListener("click", () => {
  const s = data.settings, now = data.limits[data.limits.length - 1], current = now && now.end > data.generated;
  form.percent.value = current ? now.percent ?? "" : "";
  form.fable.value = current ? now.fable ?? "" : "";
  const local = current && new Date((now.end - new Date(now.end * 1000).getTimezoneOffset() * 60) * 1000);
  form.resets.value = local ? local.toISOString().slice(0, 16) : "";
  form.plan_price.value = s.plan_price ?? "";
  $("settings-error").textContent = "";
  $("settings").showModal();
});
$("cancel-settings").addEventListener("click", () => $("settings").close());
$("settings-form").addEventListener("submit", async e => {
  e.preventDefault();
  const number = f => f.value === "" ? null : Number(f.value);
  const changes = { plan_price: number(form.plan_price) };
  if (form.percent.value !== "") {
    if (!form.resets.value) return $("settings-error").textContent = "Enter the reset time too.";
    changes.reading = { percent: number(form.percent), fable: number(form.fable), resets_at: new Date(form.resets.value).getTime() / 1000 };
  }
  const problem = await save(changes);
  if (problem) $("settings-error").textContent = problem;
  else $("settings").close();
});

const poolForm = $("pool-form").elements;
$("open-pool").addEventListener("click", () => {
  const pool = data.pool;
  $("pool-title").textContent = pool ? "Computers" : "Combine computers";
  $("pool-setup").hidden = $("pool-keys").hidden = !!pool;
  $("pool-connected").hidden = $("disconnect").hidden = !pool;
  $("pool-submit").textContent = pool ? "Save" : "Connect";
  if (pool) $("pool-connected").replaceChildren("This computer uploads its results to ",
    el("a", { href: `https://github.com/${pool.repository}`, target: "_blank", rel: "noopener" }, pool.repository),
    ". To add another computer, start the dashboard there and connect it to the same repository.");
  poolForm.repository.value = "";
  poolForm.name.value = pool ? data.computers.find(c => c.id === pool.this).name : data.computer;
  $("pool-error").textContent = "";
  $("pool").showModal();
});
async function changePool(changes) {
  const label = $("pool-submit").textContent;
  $("pool-submit").disabled = $("disconnect").disabled = true;
  if (changes.repository) $("pool-submit").textContent = "Connecting…";
  $("pool-error").textContent = "";
  try {
    await load("api/pool", changes);
    $("pool").close();
  } catch (e) {
    $("pool-error").textContent = e.message + ".";
  }
  $("pool-submit").disabled = $("disconnect").disabled = false;
  $("pool-submit").textContent = label;
}
$("cancel-pool").addEventListener("click", () => $("pool").close());
$("disconnect").addEventListener("click", () => changePool({ disconnect: true }));
$("pool-form").addEventListener("submit", e => {
  e.preventDefault();
  if (data.pool) return changePool({ name: poolForm.name.value });
  if (!poolForm.repository.value.trim()) return $("pool-error").textContent = "Enter the name of the repository.";
  changePool({ repository: poolForm.repository.value, name: poolForm.name.value });
});

addEventListener("scroll", hideTip, { passive: true });
let width = innerWidth;
addEventListener("resize", () => {
  if (data && innerWidth !== width) { width = innerWidth; draw(); }
});
refresh();
