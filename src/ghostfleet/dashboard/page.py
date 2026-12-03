"""Dashboard page. All dynamic text is inserted with textContent: model and computer output are data."""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GhostFleet</title>
<style>
  :root { --bg:#0b0e14; --panel:#121826; --line:#24304a; --text:#d7deea; --dim:#7d8aa5; --ghost:#a9f5d0;
          --pass:#5ee0a0; --fail:#ff6b6b; --warn:#ffc857; --model:#8ab4ff; --computer:#c792ea; --human:#ffc857;
          --verifier:#5ee0a0; --engine:#a9f5d0; --policy:#7d8aa5; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.45 ui-sans-serif,system-ui,"Segoe UI",sans-serif; background:
         radial-gradient(1200px 600px at 80% -10%, #16233d 0%, transparent 60%), var(--bg); color:var(--text); }
  header { display:flex; align-items:center; gap:14px; padding:18px 28px; border-bottom:1px solid var(--line); }
  header h1 { margin:0; font-size:20px; letter-spacing:.5px; }
  header .tag { color:var(--dim); }
  .ghost { width:30px; height:34px; position:relative; animation:float 3.2s ease-in-out infinite; }
  .ghost::before { content:""; position:absolute; inset:0; background:var(--ghost); border-radius:15px 15px 4px 4px;
                   clip-path:polygon(0 0,100% 0,100% 100%,83% 88%,66% 100%,50% 88%,33% 100%,17% 88%,0 100%); }
  .ghost::after { content:"• •"; position:absolute; top:9px; left:0; right:0; text-align:center; color:#0b0e14;
                  font-weight:900; letter-spacing:2px; }
  @keyframes float { 50% { transform:translateY(-4px); } }
  main { display:grid; grid-template-columns:280px 1fr; gap:20px; padding:20px 28px; }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .panel h2 { margin:0 0 10px; font-size:12px; text-transform:uppercase; letter-spacing:1.2px; color:var(--dim); }
  .orders button { display:block; width:100%; text-align:left; margin:0 0 8px; padding:10px 12px; border-radius:9px;
                   border:1px solid var(--line); background:#0f1522; color:var(--text); cursor:pointer; }
  .orders button.active { border-color:var(--ghost); }
  .orders small { display:block; color:var(--dim); }
  .verdict { display:flex; gap:12px; flex-wrap:wrap; margin-bottom:14px; }
  .badge { padding:10px 14px; border-radius:10px; border:1px solid var(--line); min-width:150px; }
  .badge b { display:block; font-size:18px; }
  .badge span { color:var(--dim); font-size:12px; }
  .pass { color:var(--pass); } .fail { color:var(--fail); } .warn { color:var(--warn); }
  .lanes { display:grid; grid-template-columns:repeat(5,1fr); gap:6px; margin:4px 0 8px; }
  .lanes div { font-size:11px; text-transform:uppercase; letter-spacing:1px; color:var(--dim); text-align:center;
               padding:4px; border-bottom:2px solid var(--line); }
  .timeline { position:relative; }
  .event { display:grid; grid-template-columns:repeat(5,1fr); gap:6px; margin:6px 0; }
  .event .card { grid-column:var(--col); background:#0f1522; border:1px solid var(--line); border-left:3px solid
                 var(--c); border-radius:8px; padding:8px 10px; }
  .event .kind { font-size:11px; color:var(--c); text-transform:uppercase; letter-spacing:1px; }
  .event pre { white-space:pre-wrap; margin:6px 0 0; font:12px/1.35 ui-monospace,Consolas,monospace;
               color:var(--dim); max-height:160px; overflow:auto; }
  .quota div { display:flex; justify-content:space-between; padding:4px 0; border-bottom:1px dashed var(--line); }
  .note { color:var(--dim); font-size:12px; margin-top:10px; }
</style>
</head>
<body>
<header><div class="ghost" aria-hidden="true"></div><h1>GhostFleet</h1>
<span class="tag">One task. Many models, agents and computers. One verifiable result.</span></header>
<main>
  <aside>
    <div class="panel orders"><h2>Work Orders</h2><div id="orders"></div></div>
    <div class="panel quota" style="margin-top:16px"><h2>Free quota (never converted to USD)</h2>
      <div id="quota"></div></div>
  </aside>
  <section>
    <div class="verdict" id="verdict"></div>
    <div class="panel">
      <h2>Timeline</h2>
      <div class="lanes"><div>Policy</div><div>Model pool</div><div>Human</div><div>Computer pool</div>
        <div>Verifier &amp; Engine</div></div>
      <div class="timeline" id="timeline"></div>
      <p class="note">Only the ProDocuX Kernel verdict and the PDX Engine receipt decide success.
        Model reviews are advisory.</p>
    </div>
  </section>
</main>
<script>
const COL = {policy:1, model:2, human:3, computer:4, verifier:5, engine:5};
let current = null;
function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text; return n; }
async function get(url) { const r = await fetch(url, {cache:"no-store"}); return r.json(); }
function badge(label, value, cls) { const b = el("div", "badge"); b.append(el("span", "", label));
  b.append(el("b", cls || "", value)); return b; }
async function loadOrders() {
  const orders = await get("/api/work-orders"); const box = document.getElementById("orders"); box.replaceChildren();
  if (!current && orders.length) current = orders[0].id;
  for (const o of orders) { const b = el("button", o.id === current ? "active" : "", o.id);
    b.append(el("small", o.succeeded ? "pass" : "", o.result)); b.onclick = () => { current = o.id; refresh(); };
    box.append(b); }
}
async function loadQuota() {
  const q = await get("/api/quota"); const box = document.getElementById("quota"); box.replaceChildren();
  for (const [pid, v] of Object.entries(q)) { const row = el("div"); row.append(el("span", "", pid));
    row.append(el("b", "", `${v.remaining} ${v.unit}`)); box.append(row); }
  if (!Object.keys(q).length) box.append(el("span", "note", "no tracked quota yet"));
}
async function loadOrder() {
  if (!current) return; const d = await get(`/api/work-orders/${encodeURIComponent(current)}`);
  const kernel = [...d.events].reverse().find(e => e.kind === "kernel");
  const result = [...d.events].reverse().find(e => e.kind === "result");
  const v = document.getElementById("verdict"); v.replaceChildren();
  const status = kernel ? kernel.detail.status : "pending";
  v.append(badge("Kernel verdict", status, status === "pass" ? "pass" : status === "pending" ? "warn" : "fail"));
  const eng = d.engine.available ? d.engine.state : "not started";
  const engCls = eng === "completed" ? "pass" : ["cancelled", "failed"].includes(eng) ? "fail" : "warn";
  v.append(badge("Engine workflow", eng, engCls));
  v.append(badge("Receipt", d.engine.receipt ? d.engine.receipt.receipt_id.slice(0, 28) : "none",
                 d.engine.receipt ? "" : "warn"));
  v.append(badge("Result", result ? result.message : "running",
                 result && result.message === "Work Order succeeded" ? "pass" : result ? "fail" : "warn"));
  const t = document.getElementById("timeline"); t.replaceChildren();
  for (const e of d.events) { const row = el("div", "event"); const card = el("div", "card");
    card.style.setProperty("--col", COL[e.pool] || 1); card.style.setProperty("--c", `var(--${e.pool})`);
    card.append(el("div", "kind", `${new Date(e.at * 1000).toLocaleTimeString()} · ${e.kind}`));
    card.append(el("div", "", e.message.split("\n")[0]));
    const extra = e.detail.patch || e.detail.output_tail;
    if (extra) card.append(el("pre", "", extra));
    row.append(card); t.append(row); }
}
async function refresh() { await loadOrders(); await loadQuota(); await loadOrder(); }
refresh(); setInterval(refresh, 3000);
</script>
</body>
</html>
"""
