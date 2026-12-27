const $ = s => document.querySelector(s);
let token = localStorage.getItem("tw_token");
let convId = null;
let tracking = null;
const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}), ...(opts.headers || {}) } });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail?.message || j.detail || r.statusText);
  return j;
}

// ---------- auth
document.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach(x => x.classList.toggle("on", x === b));
  $("#authForm").classList.toggle("signup", b.dataset.tab === "signup");
});
$("#authForm").onsubmit = async e => {
  e.preventDefault();
  const f = new FormData(e.target), signup = e.target.classList.contains("signup");
  const body = Object.fromEntries(f);
  try {
    const res = signup
      ? await api("/api/auth/signup", { method: "POST", body: JSON.stringify({ ...body, budget: +body.budget || 500, allergens: (body.allergens || "").split(",").map(s => s.trim()).filter(Boolean) }) })
      : await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email: body.email, password: body.password }) });
    token = res.token; localStorage.setItem("tw_token", token); boot();
  } catch (err) { $("#authErr").textContent = err.message; }
};

async function boot() {
  try {
    const cities = (await api("/api/cities")).cities;
    $("#citySel").innerHTML = cities.map(c => `<option>${c}</option>`).join("");
  } catch {}
  if (!token) { $("#auth").classList.remove("hidden"); $("#app").classList.add("hidden"); return; }
  try {
    const me = await api("/api/me");
    $("#auth").classList.add("hidden"); $("#app").classList.remove("hidden");
    $("#who").innerHTML = `${me.name || me.email} · ${me.city} <button id="out">Log out</button>`;
    $("#out").onclick = () => { localStorage.removeItem("tw_token"); token = null; location.reload(); };
    $("#profile").innerHTML = `<div class="line"><span>Diet</span><b>${me.diet}</b></div>
      <div class="line"><span>Allergens</span><b>${(me.allergens || []).join(", ") || "none"}</b></div>
      <div class="line"><span>Budget</span><b>₹${me.budget}</b></div>
      <div class="muted">${me.address || "No address set"}</div>
      <p class="muted">MCP token for Claude Desktop or Cursor:<br><code style="word-break:break-all">${token}</code></p>`;
    if (!$("#log").children.length) bot("Hi! I'm Genie. Tell me what you feel like eating, with any budget, time or spice level.");
    refreshCart(); refreshOrder();
  } catch { localStorage.removeItem("tw_token"); token = null; boot(); }
}

// ---------- chat
function bubble(cls, text) { const d = document.createElement("div"); d.className = "msg " + cls; d.textContent = text; $("#log").appendChild(d); $("#log").scrollTop = 1e9; return d; }
const bot = t => bubble("bot", t);

function toolCard(name, args) {
  const d = document.createElement("details"); d.className = "tool";
  d.innerHTML = `<summary>🔧 ${name}(${Object.entries(args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ")}) <span class="st">…</span></summary><pre></pre>`;
  $("#log").appendChild(d); $("#log").scrollTop = 1e9; return d;
}

async function send(text) {
  if (!text.trim()) return;
  bubble("user", text); $("#msg").value = "";
  let cur = null, lastTool = null;
  const r = await fetch("/api/genie/chat", { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token }, body: JSON.stringify({ message: text, conversation_id: convId }) });
  const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "";
  while (true) {
    const { value, done } = await reader.read(); if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, i); buf = buf.slice(i + 2);
      const isMeta = raw.startsWith("event: meta");
      const line = raw.split("\n").find(l => l.startsWith("data: ")); if (!line) continue;
      const ev = JSON.parse(line.slice(6));
      if (isMeta) { convId = ev.conversation_id; continue; }
      if (ev.type === "text") { if (!cur) cur = bot(""); cur.textContent += ev.delta; $("#log").scrollTop = 1e9; }
      else if (ev.type === "tool_call") { cur = null; lastTool = toolCard(ev.name, ev.args); }
      else if (ev.type === "tool_result" && lastTool) {
        const ok = ev.result && ev.result.ok !== false;
        lastTool.querySelector(".st").innerHTML = ok ? '<span class="ok">ok</span>' : `<span class="bad">${ev.result.error_code || "error"}</span>`;
        lastTool.querySelector("pre").textContent = JSON.stringify(ev.result, null, 2).slice(0, 4000);
        if (ev.name === "place_order" && ok) track(ev.result.order.order_id);
      }
      else if (ev.type === "cart") refreshCart();
      else if (ev.type === "error") bubble("bot", "⚠️ " + ev.message);
    }
  }
}
$("#chatForm").onsubmit = e => { e.preventDefault(); send($("#msg").value); };
document.querySelectorAll(".suggest button").forEach(b => b.onclick = () => send(b.textContent));

// ---------- cart and orders
async function refreshCart() {
  const c = await api("/api/cart");
  if (!c.items.length) { $("#cart").innerHTML = '<span class="muted">Empty</span>'; return; }
  $("#cart").innerHTML = `<div class="muted">${c.restaurant.name}</div>` +
    c.items.map(i => `<div class="line"><span>${i.quantity} × ${i.name}</span><span>₹${i.line_total}</span></div>`).join("") +
    `<div class="line muted"><span>Delivery</span><span>₹${c.delivery_fee}</span></div>
     <div class="line total"><span>Total</span><span>₹${c.total}</span></div>
     <div class="muted">Arrives in about ${c.eta_min} min</div>` +
    c.warnings.map(w => `<div class="warn">${w}</div>`).join("");
}
function renderOrder(o) {
  const idx = STEPS.indexOf(o.status);
  $("#order").innerHTML = `<div class="line"><b>${o.restaurant}</b><span>₹${o.total}</span></div>
    <div class="muted">${o.order_id} · expected by ${o.expected_by}</div>
    <div class="line"><span>Status</span><b>${o.status.replaceAll("_", " ")}</b></div>
    <div class="steps">${STEPS.map((s, i) => `<span class="${i <= idx ? "done" : ""}"></span>`).join("")}</div>`;
}
async function refreshOrder() {
  const { orders } = await api("/api/orders");
  if (orders.length) { renderOrder(orders[0]); if (!["DELIVERED", "CANCELLED"].includes(orders[0].status)) track(orders[0].order_id, true); }
}
// Live tracking pushed over SSE (G3)
async function track(id, quiet) {
  if (tracking) tracking.abort();
  tracking = new AbortController();
  const r = await fetch(`/api/orders/${id}/events`, { headers: { Authorization: "Bearer " + token }, signal: tracking.signal });
  const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "", first = true;
  while (true) {
    const { value, done } = await reader.read(); if (done) break;
    buf += dec.decode(value, { stream: true }); let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, i); buf = buf.slice(i + 2);
      const line = raw.split("\n").find(l => l.startsWith("data: ")); if (!line) continue;
      const o = JSON.parse(line.slice(6)); renderOrder(o);
      if (!(quiet && first)) bubble("bot", `📦 Order ${o.order_id}: ${o.status.replaceAll("_", " ").toLowerCase()}`);
      first = false;
    }
  }
}

// ---------- voice (bonus): browser speech in and out
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SR) {
  const rec = new SR(); rec.lang = "en-IN"; rec.interimResults = false;
  rec.onresult = e => send(e.results[0][0].transcript);
  $("#mic").onclick = () => rec.start();
} else $("#mic").classList.add("hidden");

boot();
