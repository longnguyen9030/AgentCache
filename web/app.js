"use strict";
// AgentMonitor dashboard. Vanilla JS + hand-drawn SVG, no external assets.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { tab: "overview", filters: {}, session: null };

// ---------- formatting (N/A is explicit, never 0) ----------
const NA = '<span class="na">N/A</span>';
const fInt = (v) => (v == null ? NA : Math.round(v).toLocaleString("en-US"));
const fTok = (v) => {
  if (v == null) return NA;
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(2) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(2) + "M";
  if (a >= 1e3) return (v / 1e3).toFixed(1) + "k";
  return String(Math.round(v));
};
const fUsd = (v) => (v == null ? NA : "$" + (Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toFixed(4)));
const fPct = (v) => (v == null ? NA : (v * 100).toFixed(1) + "%");
const fTs = (t) => (t ? new Date(t).toLocaleString("vi-VN", { hour12: false }) : NA);
// measurement object {v,n,of} -> html, with partial-coverage marker
function mv(m, fmt) {
  if (!m || m.v == null) return NA;
  const part = m.of && m.n < m.of ? `<sup class="p" title="Chỉ ${m.n}/${m.of} mục có dữ liệu">*</sup>` : "";
  return fmt(m.v) + part;
}

// ---------- API ----------
async function api(path, params) {
  const q = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => { if (v !== "" && v != null) q.set(k, v); });
  const r = await fetch("/api/" + path + (q.toString() ? "?" + q : ""));
  return r.json();
}
async function post(path, body) {
  const r = await fetch("/api/" + path, { method: "POST", headers: { "Content-Type": "application/json", "X-AgentMonitor": "1" }, body: JSON.stringify(body || {}) });
  return r.json();
}
function fparams(extra) {
  const f = { ...state.filters, ...extra };
  f.sidechain = state.filters.sidechain === false ? "0" : "1";
  return f;
}

// ---------- tooltip ----------
const tip = $("#tip");
function showTip(e, html) {
  tip.innerHTML = html; tip.style.display = "block";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = e.clientX + 14, y = e.clientY + 14;
  if (x + w > innerWidth - 8) x = e.clientX - w - 14;
  if (y + h > innerHeight - 8) y = e.clientY - h - 14;
  tip.style.left = x + "px"; tip.style.top = y + "px";
}
const hideTip = () => (tip.style.display = "none");
const row = (k, v) => `<div class="r"><span>${k}</span><b>${v}</b></div>`;

// ---------- SVG charts ----------
const NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(NS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(el);
  return el;
}
function niceMax(v) {
  if (!v || v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}
// points: [{x:label, y:number|null, tip:html}], opts: {kind:'bar'|'line', fmt, color, yMax, markers:[{i,color,label}]}
function chart(host, points, opts) {
  host.innerHTML = "";
  if (!points.length) { host.innerHTML = '<p class="muted">Không có dữ liệu trong bộ lọc hiện tại.</p>'; return; }
  const W = Math.max(host.clientWidth, 320), H = opts.height || 220, m = { l: 56, r: 12, t: 12, b: 30 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": opts.label || "" }, host);
  const vals = points.map((p) => (opts.stack ? opts.stack.reduce((s, k) => s + (p[k] || 0), 0) : p.y)).filter((v) => v != null);
  const yMax = opts.yMax || niceMax(Math.max(0, ...vals));
  const y = (v) => m.t + ih - (v / yMax) * ih;
  const step = iw / points.length;
  const g = svgEl("g", { class: "axis" }, svg);
  for (let i = 0; i <= 4; i++) {
    const v = (yMax / 4) * i, yy = y(v);
    svgEl("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: "gridline" }, g);
    svgEl("text", { x: m.l - 6, y: yy + 4, "text-anchor": "end" }, g).textContent = opts.fmtAxis ? opts.fmtAxis(v) : v;
  }
  const every = Math.ceil(points.length / Math.max(1, Math.floor(iw / 70)));
  points.forEach((p, i) => {
    if (i % every === 0) svgEl("text", { x: m.l + step * i + step / 2, y: H - 8, "text-anchor": "middle" }, g).textContent = p.x;
  });
  const color = opts.color || "var(--s1)";
  if (opts.kind === "bar" || opts.stack) {
    const bw = Math.max(1, Math.min(28, step - 2));
    points.forEach((p, i) => {
      const x = m.l + step * i + (step - bw) / 2;
      if (opts.stack) {
        let acc = 0;
        opts.stack.forEach((k, si) => {
          const v = p[k]; if (!v) return;
          const y0 = y(acc), y1 = y(acc + v);
          const hgt = Math.max(0, y0 - y1 - (si > 0 && bw > 3 ? 1 : 0));
          svgEl("rect", { x, y: y1, width: bw, height: hgt, fill: opts.colors[si], rx: bw > 6 && si === opts.stack.length - 1 ? 2 : 0 }, svg);
          acc += v;
        });
        if (p.y == null && p.na) svgEl("text", { x: x + bw / 2, y: y(0) - 4, "text-anchor": "middle", class: "ax" }, svg).textContent = "N/A";
      } else if (p.y != null) {
        svgEl("rect", { x, y: y(p.y), width: bw, height: Math.max(0, y(0) - y(p.y)), fill: color, rx: bw > 6 ? 3 : 0 }, svg);
      }
    });
  } else {
    let d = "", pen = false;
    points.forEach((p, i) => {
      if (p.y == null) { pen = false; return; }
      const xx = m.l + step * i + step / 2;
      d += (pen ? "L" : "M") + xx + "," + y(p.y); pen = true;
    });
    svgEl("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round" }, svg);
    if (points.length <= 60) points.forEach((p, i) => {
      if (p.y != null) svgEl("circle", { cx: m.l + step * i + step / 2, cy: y(p.y), r: 3, fill: color, stroke: "var(--surface)", "stroke-width": 2 }, svg);
    });
  }
  // event markers: full lines when sparse, short ticks above the plot when dense
  const dense = (opts.markers || []).length > 40 || points.length > 200;
  (opts.markers || []).forEach((mk) => {
    const xx = m.l + step * mk.i + step / 2;
    if (!dense) svgEl("line", { x1: xx, x2: xx, y1: m.t, y2: m.t + ih, stroke: mk.color, "stroke-width": 1.5, "stroke-dasharray": mk.dash || "" }, svg);
    else if (mk.dash) svgEl("line", { x1: xx, x2: xx, y1: m.t + ih + 2, y2: m.t + ih + 8, stroke: mk.color, "stroke-width": 1.5 }, svg);
    else svgEl("path", { d: `M${xx - 3.5},${m.t - 8}L${xx + 3.5},${m.t - 8}L${xx},${m.t - 2}Z`, fill: mk.color }, svg);
  });
  // hover layer: one hit band per point, crosshair
  const cross = svgEl("line", { y1: m.t, y2: m.t + ih, stroke: "var(--ink2)", "stroke-width": 1, opacity: 0 }, svg);
  points.forEach((p, i) => {
    const r = svgEl("rect", { x: m.l + step * i, y: m.t, width: step, height: ih, fill: "transparent" }, svg);
    r.addEventListener("mousemove", (e) => { cross.setAttribute("x1", m.l + step * i + step / 2); cross.setAttribute("x2", m.l + step * i + step / 2); cross.setAttribute("opacity", 0.5); showTip(e, p.tip); });
    r.addEventListener("mouseleave", () => { cross.setAttribute("opacity", 0); hideTip(); });
    if (opts.onClick) { r.style.cursor = "pointer"; r.addEventListener("click", () => opts.onClick(p, i)); }
  });
}

// ---------- tables ----------
function table(el, cols, rows, onClick) {
  el.innerHTML = `<thead><tr>${cols.map((c) => `<th class="${c.l ? "l" : ""}" title="${esc(c.title || "")}">${c.h}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((r, i) => `<tr data-i="${i}">${cols.map((c) => `<td class="${c.l ? "l" : ""}">${c.f(r)}</td>`).join("")}</tr>`).join("")}</tbody>`;
  if (onClick) $$("tbody tr", el).forEach((tr) => tr.addEventListener("click", () => {
    $$("tr.sel", el).forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); onClick(rows[+tr.dataset.i]);
  }));
  if (!rows.length) el.innerHTML += `<tbody><tr><td class="l muted" colspan="${cols.length}">Không có dữ liệu.</td></tr></tbody>`;
}

// measurement columns (the specification table)
const SPEC = [
  ["requests", "Requests", fInt, "Số API request (đã dedupe)"],
  ["prompt_tokens", "Prompt tokens", fTok, "Tổng context gửi lên = uncached + cache read + cache write"],
  ["uncached_input", "Uncached input", fTok, "Input không qua cache (Claude: input_tokens; Codex: input − cached − write)"],
  ["cache_read", "Cache read", fTok, "Token đọc từ prompt cache"],
  ["cache_write", "Cache write", fTok, "Token ghi vào cache (5m + 1h + không rõ TTL)"],
  ["output", "Output", fTok, "Output tokens (đã gồm reasoning/thinking)"],
  ["reasoning_output", "Reasoning", fTok, "Reasoning/thinking tokens nếu log có ghi"],
  ["hit_rate", "Cache hit", fPct, "cache read / prompt tokens"],
  ["ctx_avg", "Ctx avg", fTok, "Prompt tokens trung bình mỗi request"],
  ["ctx_p95", "Ctx p95", fTok, "Phân vị 95 của prompt tokens"],
  ["ctx_max", "Ctx max", fTok, "Prompt lớn nhất"],
  ["util_max", "Util max", fPct, "prompt / context window (window lấy từ log, nếu thiếu thì từ pricing.json)"],
  ["growth_avg", "Δctx avg", fTok, "Mức tăng context trung bình giữa 2 request liên tiếp (main thread)"],
  ["growth_max", "Δctx max", fTok, "Mức tăng context lớn nhất"],
  ["compactions", "Compact", fInt, "Số lần compact context (chỉ khi nhóm theo source/project/session/ngày)"],
  ["tool_calls", "Tool calls", fInt, "Số tool call"],
  ["dup_calls", "Dup calls", fInt, "Tool call lặp lại cùng tool + cùng tham số (so bằng hash) trong 1 session"],
  ["dup_rate", "Dup %", fPct, "dup calls / tool calls"],
  ["result_chars", "Tool result chars", fTok, "Tổng độ dài kết quả tool đưa vào context (chỉ đếm, không lưu nội dung)"],
  ["dup_result_chars", "Dup result chars", fTok, "Độ dài kết quả của các lần gọi lặp"],
  ["cost", "Cost", fUsd, "Chi phí theo giá API (pricing.json), tính lúc xem"],
  ["cost_cache_write", "Cost cache write", fUsd, "Phần chi phí cho cache write"],
  ["savings", "Cache savings", fUsd, "Chi phí nếu không có cache − chi phí thực (âm = cache write tốn hơn lượng đọc lại)"],
  ["logged_cost", "Logged cost", fUsd, "cost-state của Claude Code (snapshot cộng dồn của process cuối, không cộng dồn lại)"],
];

// ---------- tabs ----------
async function loadOverview() {
  const d = await api("overview", fparams());
  const t = d.total;
  const kp = [
    ["Chi phí (API-equivalent)", mv(t.cost, fUsd), `cache tiết kiệm ${mv(t.savings, fUsd)}`],
    ["Cache hit rate", mv(t.hit_rate, fPct), `${mv(t.cache_read, fTok)} / ${mv(t.prompt_tokens, fTok)} tokens`],
    ["Requests", mv(t.requests, fInt), `${mv(t.output, fTok)} output tokens`],
    ["Context trung bình", mv(t.ctx_avg, fTok), `p95 ${mv(t.ctx_p95, fTok)} · max ${mv(t.ctx_max, fTok)}`],
    ["Tool calls trùng", mv(t.dup_calls, fInt), `${mv(t.dup_rate, fPct)} của ${mv(t.tool_calls, fInt)} calls`],
    ["Bất thường", String(Object.values(d.anomaly_counts).reduce((a, b) => a + b, 0)),
      Object.entries(d.anomaly_counts).map(([k, v]) => `${k} ${v}`).join(" · ") || "—"],
  ];
  $("#kpis").innerHTML = kp.map(([l, v, s]) => `<div class="kpi"><div class="l">${l}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join("");
  const s = d.series;
  chart($("#ch-cost"), s.map((p) => ({ x: p.day.slice(5), y: p.cost.v,
    tip: `<b>${p.day}</b>${row("Cost", mv(p.cost, fUsd))}${row("Requests", fInt(p.requests))}${row("Prompt tokens", mv(p.prompt_tokens, fTok))}` })),
    { kind: "bar", fmtAxis: (v) => "$" + v, label: "Chi phí theo ngày" });
  chart($("#ch-hit"), s.map((p) => ({ x: p.day.slice(5), y: p.hit_rate.v,
    tip: `<b>${p.day}</b>${row("Cache hit", mv(p.hit_rate, fPct))}${row("Requests", fInt(p.requests))}` })),
    { kind: "line", yMax: 1, fmtAxis: (v) => Math.round(v * 100) + "%", label: "Cache hit rate theo ngày" });
  const parts = [["Uncached input", t.cost_input], ["Cache read", t.cost_cache_read], ["Cache write", t.cost_cache_write], ["Output", t.cost_output]];
  const tot = parts.reduce((a, [, m]) => a + (m.v || 0), 0);
  $("#cost-split").innerHTML = `<table class="data"><thead><tr><th class="l">Thành phần</th><th>USD</th><th>Tỷ trọng</th></tr></thead><tbody>${
    parts.map(([k, m]) => `<tr><td class="l">${k}</td><td>${mv(m, fUsd)}</td><td>${m.v == null || !tot ? NA : fPct(m.v / tot)}</td></tr>`).join("")}</tbody></table>`;
  $("#unpriced").innerHTML = d.unpriced_models.length
    ? `<h3>Model chưa có giá <small>chi phí của các request này hiển thị N/A</small></h3><p>${d.unpriced_models.map(esc).join(", ")}</p><p class="hint">Nhờ Claude cập nhật pricing.json theo tài liệu chính thức, rồi tải lại trang.</p>`
    : `<p class="hint">Mọi model trong bộ lọc đều đã có giá trong pricing.json.</p>`;
}

async function loadBreakdown() {
  const group = $("#group-by").value;
  const rows = await api("breakdown", fparams({ group }));
  const cols = [{ h: { model: "Model", project: "Project", session: "Session", effort: "Reasoning", source: "Source", day: "Ngày" }[group], l: true, f: (r) => esc(r.label) }]
    .concat(SPEC.map(([k, h, fmt, title]) => ({ h, title, f: (r) => mv(r.m[k], fmt) })));
  table($("#tbl-breakdown"), cols, rows, group === "session" ? (r) => openSession(r.key) : null);
  $("#spec").innerHTML = `<table class="data"><thead><tr><th class="l">Measurement</th><th class="l">Định nghĩa</th></tr></thead><tbody>${
    SPEC.map(([, h, , t]) => `<tr><td class="l">${h}</td><td class="l">${esc(t)}</td></tr>`).join("")}</tbody></table>
    <p class="hint">Khi log thiếu một trường, giá trị là N/A. Không có giá trị nào được ước lượng. Bộ đếm cộng dồn (Codex total_token_usage, Claude cost-state) chỉ được lưu dạng snapshot để đối chiếu, không bao giờ cộng vào.</p>`;
}

async function loadSessions() {
  const rows = await api("sessions", fparams());
  table($("#tbl-sessions"), [
    { h: "Session", l: true, f: (r) => `${esc(r.project)}<br><span class="muted">${esc(r.source)} · ${esc((r.models || []).join(", "))}</span>` },
    { h: "Lần cuối", f: (r) => fTs(r.last_at) },
    { h: "Req", f: (r) => mv(r.m.requests, fInt) },
    { h: "Hit", f: (r) => mv(r.m.hit_rate, fPct) },
    { h: "Ctx max", f: (r) => mv(r.m.ctx_max, fTok) },
    { h: "Cost", f: (r) => mv(r.m.cost, fUsd) },
  ], rows, (r) => openSession(r.key));
  if (state.session) openSession(state.session, true);
}

async function openSession(id, quiet) {
  state.session = id;
  if (state.tab !== "sessions" && !quiet) switchTab("sessions");
  const d = await api("session", { id });
  const host = $("#session-detail");
  if (d.error) { host.innerHTML = `<p class="muted">${esc(d.error)}</p>`; return; }
  const s = d.session, m = d.measure;
  host.innerHTML = `
    <div class="card"><h3>${esc(s.project)} <small>${esc(s.source)} · ${esc(s.native_id)}</small></h3>
      <div class="kv">
        <div>Thư mục</div><div>${esc(s.project_path || "N/A")}</div>
        <div>Thời gian</div><div>${fTs(s.started_at)} → ${fTs(s.last_at)}</div>
        <div>Requests / Cost</div><div>${mv(m.requests, fInt)} · ${mv(m.cost, fUsd)} <span class="muted">(cache tiết kiệm ${mv(m.savings, fUsd)})</span></div>
        <div>Cache hit</div><div>${mv(m.hit_rate, fPct)}</div>
        <div>Context</div><div>avg ${mv(m.ctx_avg, fTok)} · max ${mv(m.ctx_max, fTok)} · util max ${mv(m.util_max, fPct)} · compact ${mv(m.compactions, fInt)}</div>
        <div>Tool calls</div><div>${mv(m.tool_calls, fInt)} · trùng ${mv(m.dup_calls, fInt)} (${mv(m.dup_rate, fPct)})</div>
        ${s.source === "codex" ? `<div>Rate limit</div><div>5h: ${s.rate_primary_pct == null ? NA : s.rate_primary_pct + "%"} · tuần: ${s.rate_secondary_pct == null ? NA : s.rate_secondary_pct + "%"}</div>` : ""}
        ${s.logged_cost_usd != null ? `<div>cost-state</div><div>${fUsd(s.logged_cost_usd)} <span class="muted">(snapshot của process Claude Code cuối)</span></div>` : ""}
        <div>Đối chiếu</div><div>${reconHtml(d.reconcile, s.source)}</div>
      </div></div>
    <div class="card"><h3>Thành phần context mỗi request <small>tokens</small></h3>
      <div class="legend"><span><i style="background:var(--s1)"></i>Cache read</span><span><i style="background:var(--s2)"></i>Cache write</span><span><i style="background:var(--s3)"></i>Uncached input</span>
      <span><i style="background:var(--ink2);width:2px"></i>compact (vạch dưới trục)</span><span style="color:var(--crit)">▼</span><span>cache hit giảm</span></div>
      <div id="ch-ctx" class="chart"></div></div>
    <div class="card"><h3>Cache hit rate mỗi request</h3><div id="ch-shit" class="chart"></div></div>
    <div class="card scroll"><h3>Bất thường <small>${d.anomalies.length}</small></h3><table id="tbl-sanom" class="data"></table></div>
    <div class="card scroll"><h3>Tool calls <small>nhóm theo tool + hash tham số</small></h3><table id="tbl-stools" class="data"></table></div>`;
  const ser = d.series;
  const idx = new Map(ser.map((r, i) => [r.key, i]));
  const comps = d.compactions.map((ts) => ({ i: ser.findIndex((r) => r.ts >= ts), color: "var(--ink2)", dash: "3,3" })).filter((x) => x.i >= 0);
  const drops = d.anomalies.filter((a) => a.kind === "cache_drop" && idx.has(a.request_key)).map((a) => ({ i: idx.get(a.request_key), color: "var(--crit)" }));
  const pts = ser.map((r, i) => {
    const w = r.cache_write_5m == null && r.cache_write_1h == null && r.cache_write_unspecified == null ? null
      : (r.cache_write_5m || 0) + (r.cache_write_1h || 0) + (r.cache_write_unspecified || 0);
    return { x: String(i + 1), read: r.cache_read || 0, write: w || 0, unc: r.uncached_input || 0, y: r.prompt_tokens, na: r.prompt_tokens == null,
      tip: `<b>#${i + 1} · ${fTs(r.ts)}</b>${row("Model", esc(r.model || "N/A"))}${row("Reasoning", esc(r.effort || "N/A"))}
        ${row("Prompt", fTok(r.prompt_tokens))}${row("Cache read", fTok(r.cache_read))}${row("Cache write", fTok(w))}${row("Uncached", fTok(r.uncached_input))}
        ${row("Output", fTok(r.output))}${row("Hit", fPct(r.hit_rate))}${row("Cost", fUsd(r.cost))}${r.is_sidechain ? row("Subagent", "có") : ""}` };
  });
  chart($("#ch-ctx"), pts, { stack: ["read", "write", "unc"], colors: ["var(--s1)", "var(--s2)", "var(--s3)"], fmtAxis: fTok, markers: comps.concat(drops), label: "Context mỗi request" });
  chart($("#ch-shit"), ser.map((r, i) => ({ x: String(i + 1), y: r.hit_rate, tip: `<b>#${i + 1}</b>${row("Hit", fPct(r.hit_rate))}${row("Prompt", fTok(r.prompt_tokens))}` })),
    { kind: "line", yMax: 1, fmtAxis: (v) => Math.round(v * 100) + "%", markers: drops, height: 160 });
  table($("#tbl-sanom"), anomCols(false), d.anomalies);
  table($("#tbl-stools"), [
    { h: "Tool", l: true, f: (r) => esc(r.tool_name) },
    { h: "MCP", l: true, f: (r) => esc(r.mcp_server || "—") },
    { h: "Args hash", l: true, f: (r) => `<code>${esc(r.args_hash || "—")}</code>` },
    { h: "Số lần", f: (r) => (r.count > 1 ? `<b>${r.count}</b>` : r.count) },
    { h: "Result chars", f: (r) => (r.chars_known ? fTok(r.result_chars) : NA) },
    { h: "Lần cuối", f: (r) => fTs(r.last) },
  ], d.tools);
}

function reconHtml(rc, source) {
  if (!rc) return NA;
  if (source === "codex") {
    const ok = Object.keys(rc.logged).every((k) => rc.logged[k] == null || rc.logged[k] === rc.computed[k]);
    return ok ? '<span class="ok">✓ khớp với thread_token_usage của Codex</span>'
      : `<span class="bad">✗ lệch</span> <span class="muted">${esc(JSON.stringify(rc.logged))} vs ${esc(JSON.stringify(rc.computed))}</span>`;
  }
  return '<span class="muted">Claude: dedupe theo message.id; cost-state chỉ là snapshot của process nên không dùng để đối chiếu.</span>';
}

const KIND = { cache_drop: "Cache hit giảm", context_jump: "Context tăng đột biến", context_util: "Gần đầy context window", dup_tool: "Tool call trùng" };
const SEV = { high: ["▲", "var(--crit)", "Cao"], medium: ["◆", "var(--serious)", "Trung bình"], low: ["●", "var(--warn)", "Thấp"] };
function anomDetail(a) {
  const d = a.detail;
  if (a.kind === "cache_drop") return `hit ${fPct(d.hit_rate)} (median trước ${fPct(d.median_prev)}) · prompt ${fTok(d.prompt_tokens)} · write ${fTok(d.cache_write_tokens)} · ${esc(d.causes.join("; "))}${d.request_cost_usd != null ? " · request " + fUsd(d.request_cost_usd) : ""}`;
  if (a.kind === "context_jump") return `+${fTok(d.delta_tokens)} (${fTok(d.from)} → ${fTok(d.to)}), ngưỡng ${fTok(d.threshold)}`;
  if (a.kind === "context_util") return `${fPct(d.utilization)} của ${fTok(d.context_window)} (window từ ${esc(d.window_source)})`;
  if (a.kind === "dup_tool") return `${esc(d.tool)} × ${d.count} · hash ${esc(d.args_hash)} · kết quả lặp ${d.repeated_result_chars == null ? "N/A" : fTok(d.repeated_result_chars)} chars`;
  return esc(JSON.stringify(d));
}
function anomCols(withSession) {
  const c = [
    { h: "Mức", l: true, f: (a) => { const [ic, col, lb] = SEV[a.severity] || SEV.low; return `<span class="badge ${a.severity}"><span style="color:${col}">${ic}</span>${lb}</span>`; } },
    { h: "Loại", l: true, f: (a) => KIND[a.kind] || esc(a.kind) },
    { h: "Thời điểm", l: true, f: (a) => fTs(a.ts) },
    { h: "Chi tiết", l: true, f: anomDetail },
  ];
  if (withSession) c.splice(2, 0, { h: "Project", l: true, f: (a) => esc(a.project) });
  return c;
}
async function loadAnomalies() {
  const rows = await api("anomalies", fparams({ kind: $("#anom-kind").value }));
  table($("#tbl-anom"), anomCols(true), rows, (a) => openSession(a.session_id));
}

async function loadTools() {
  const d = await api("tools", fparams());
  table($("#tbl-servers"), [
    { h: "Server", l: true, f: (r) => esc(r.server) }, { h: "Calls", f: (r) => fInt(r.calls) },
    { h: "Trùng", f: (r) => fInt(r.dup) }, { h: "Result chars", f: (r) => fTok(r.chars) },
  ], d.servers);
  table($("#tbl-tools"), [
    { h: "Tool", l: true, f: (r) => esc(r.tool) }, { h: "Server", l: true, f: (r) => esc(r.mcp_server) },
    { h: "Calls", f: (r) => fInt(r.calls) }, { h: "Trùng", f: (r) => fInt(r.dup) },
    { h: "Result chars", f: (r) => fTok(r.chars) }, { h: "Chars lặp", f: (r) => fTok(r.dup_chars) }, { h: "Sessions", f: (r) => fInt(r.sessions) },
  ], d.tools);
}

async function loadPricing() {
  const d = await api("pricing");
  $("#pricing-head").innerHTML = `<h3>pricing.json <small>cập nhật ${esc(d.updated_at || "N/A")}</small></h3>
    <p class="hint">Giá lấy từ tài liệu chính thức: ${Object.values(d.sources || {}).map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(u)}</a>`).join(" · ")}.
    Để cập nhật, nhờ Claude: “cập nhật pricing.json theo tài liệu chính thức”. Chi phí được tính lại khi xem, nên đổi giá sẽ áp dụng cho cả dữ liệu cũ.</p>`;
  table($("#tbl-pricing-seen"), [
    { h: "Model trong log", l: true, f: (r) => esc(r.model) },
    { h: "Tính giá theo", l: true, f: (r) => (r.priced_as ? esc(r.priced_as) : '<span class="bad">chưa có giá → N/A</span>') },
  ], d.models);
  const P = (v) => (v == null ? NA : "$" + v);
  table($("#tbl-pricing"), [
    { h: "Model", l: true, f: (r) => esc(r.id) }, { h: "Input", f: (r) => P(r.input) }, { h: "Cache read", f: (r) => P(r.cache_read) },
    { h: "Write 5m", f: (r) => P(r.cache_write_5m) }, { h: "Write 1h", f: (r) => P(r.cache_write_1h) }, { h: "Output", f: (r) => P(r.output) },
    { h: "Bậc giá", l: true, f: (r) => (r.tiers || []).map((t) => `&gt;${fTok(t.above_prompt_tokens)}: in $${t.input}/out $${t.output}`).join("<br>") || "—" },
    { h: "Window", f: (r) => fTok(r.context_window) }, { h: "Xác minh", f: (r) => esc(r.verified_at || "N/A") },
  ], Object.entries(d.entries).map(([id, e]) => ({ id, ...e })));
}

let cfg = null;
async function loadSettings() {
  cfg = await api("config");
  renderRoots();
  $("#det-form").innerHTML = Object.entries(cfg.detectors).map(([k, v]) => `<label>${esc(k)} <input data-det="${esc(k)}" type="number" step="any" value="${v}"></label>`).join("");
  table($("#tbl-files"), [
    { h: "File", l: true, f: (r) => `<span title="${esc(r.path)}">${esc(r.path)}</span>` }, { h: "Nguồn", l: true, f: (r) => esc(r.source) },
    { h: "Kích thước", f: (r) => fTok(r.size) + "B" }, { h: "Đã đọc", f: (r) => fTok(r.offset) + "B" },
    { h: "Dòng lỗi", f: (r) => fInt(r.bad_lines) }, { h: "Quét lần cuối", f: (r) => fTs(r.last_scan) },
  ], cfg.files);
}
function renderRoots() {
  const el = $("#tbl-roots");
  table(el, [
    { h: "Bật", l: true, f: (r) => `<input type="checkbox" data-root-en ${r.enabled !== false ? "checked" : ""}>` },
    { h: "Nguồn", l: true, f: (r) => esc(r.source) },
    { h: "Đường dẫn", l: true, f: (r) => `${esc(r.path)} ${r.exists === false ? '<span class="bad">(không tồn tại)</span>' : ""}` },
    { h: "", f: () => `<button class="ghost" data-root-del>Xóa</button>` },
  ], cfg.log_roots);
  $$("tbody tr", el).forEach((tr) => {
    const i = +tr.dataset.i;
    const en = $("[data-root-en]", tr), del = $("[data-root-del]", tr);
    if (en) en.addEventListener("change", () => (cfg.log_roots[i].enabled = en.checked));
    if (del) del.addEventListener("click", () => { cfg.log_roots.splice(i, 1); renderRoots(); });
  });
}

// ---------- status ----------
async function refreshStatus() {
  const s = await api("status");
  const lr = s.last_result || {};
  $("#scan-status").textContent = s.scanning ? "Đang quét…"
    : `${s.counts.files} file · ${s.counts.requests.toLocaleString()} requests · quét lúc ${s.last_scan ? new Date(s.last_scan).toLocaleTimeString("vi-VN", { hour12: false }) : "—"}${lr.error ? " · lỗi: " + lr.error : ""}`;
  return s;
}

// ---------- wiring ----------
const LOADERS = { overview: loadOverview, breakdown: loadBreakdown, sessions: loadSessions, anomalies: loadAnomalies, tools: loadTools, pricing: loadPricing, settings: loadSettings };
function switchTab(t) {
  state.tab = t;
  $$("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
  $$(".tab").forEach((s) => s.classList.toggle("on", s.id === "tab-" + t));
  $("#filters").style.display = ["pricing", "settings"].includes(t) ? "none" : "";
  location.hash = t;
  LOADERS[t]();
}
async function loadFilters() {
  const o = await api("filters");
  for (const k of ["source", "project", "model", "effort"]) {
    const sel = $(`[data-f="${k}"]`), cur = sel.value;
    sel.innerHTML = `<option value="">Tất cả</option>` + o[k].map((v) => `<option ${v === cur ? "selected" : ""}>${esc(v)}</option>`).join("");
  }
  state.dateMax = o.date_max;
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
$$("[data-f]").forEach((el) => el.addEventListener("change", () => {
  state.filters[el.dataset.f] = el.type === "checkbox" ? el.checked : el.value;
  LOADERS[state.tab]();
}));
$$("[data-range]").forEach((b) => b.addEventListener("click", () => {
  const n = b.dataset.range;
  const to = new Date(), from = new Date(Date.now() - (n - 1) * 864e5);
  const iso = (d) => d.toLocaleDateString("en-CA");
  state.filters.date_from = n ? iso(from) : ""; state.filters.date_to = n ? iso(to) : "";
  $('[data-f="date_from"]').value = state.filters.date_from; $('[data-f="date_to"]').value = state.filters.date_to;
  LOADERS[state.tab]();
}));
$("#group-by").addEventListener("change", loadBreakdown);
$("#anom-kind").addEventListener("change", loadAnomalies);
$("#btn-scan").addEventListener("click", async () => { await post("scan"); pollScan(); });
$("#btn-browse").addEventListener("click", async () => { const r = await post("browse", { initial: $("#new-path").value }); if (r.path) $("#new-path").value = r.path; });
$("#btn-add").addEventListener("click", () => {
  const p = $("#new-path").value.trim(); if (!p) return;
  cfg.log_roots.push({ source: $("#new-src").value, path: p, enabled: true }); $("#new-path").value = ""; renderRoots();
});
$("#btn-save").addEventListener("click", async () => { await post("config", { log_roots: cfg.log_roots }); await post("scan"); pollScan(); loadSettings(); });
$("#btn-rebuild").addEventListener("click", async () => {
  if (!confirm("Xóa dữ liệu thống kê trong SQLite và đọc lại toàn bộ log? (Log gốc không bị thay đổi)")) return;
  await post("rebuild"); pollScan();
});
$("#btn-save-det").addEventListener("click", async () => {
  const det = {}; $$("[data-det]").forEach((i) => (det[i.dataset.det] = parseFloat(i.value)));
  await post("config", { detectors: det }); const r = await post("redetect");
  alert(`Đã chạy lại detector: ${r.anomalies} bất thường.`);
});
async function pollScan() {
  const s = await refreshStatus();
  if (s.scanning) return setTimeout(pollScan, 1000);
  await loadFilters(); LOADERS[state.tab]();
}
let resizeT; addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => ["overview", "sessions"].includes(state.tab) && LOADERS[state.tab](), 250); });

(async function init() {
  await refreshStatus();
  await loadFilters();
  const t = location.hash.slice(1);
  switchTab(LOADERS[t] ? t : "overview");
  setInterval(refreshStatus, 15000);
})();
