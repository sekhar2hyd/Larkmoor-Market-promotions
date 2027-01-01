const SUPABASE_URL = "https://apimayjzkpufnutxaofi.supabase.co";
const SUPABASE_KEY = "sb_publishable_JuIxr2wHqxMZkXvF_yBfQA_x1KVnBhc";
// Cloud Run address of the review agent. Leave empty to hide the Ask screen.
const AGENT_URL = "https://larkmoor-agent-847511673401.us-central1.run.app";
const db = window.supabase ? window.supabase.createClient(SUPABASE_URL, SUPABASE_KEY) : null;

async function loadDecisions() {
  if (!db) return;
  const { data, error } = await db.from("promotion_decisions")
    .select("*").order("created_at", { ascending: false });
  if (error) return console.error(error);
  decisions = data.map(r => ({
    id: r.event_id, status: r.decision, reason: r.reason, category: r.category,
    time: new Date(r.created_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }),
    person: r.person, agentDecision: r.agent_decision, incrementalGM: r.incremental_gm, region: r.region, changeTo: r.change_to
  }));
  localStorage.setItem("larkmoor-decisions", JSON.stringify(decisions));
}

let promotions = [];
let forecasts = [];
let decisions = JSON.parse(localStorage.getItem("larkmoor-decisions") || "[]");
let activeCategory = "All categories";
let activeRegion = "All regions";
let selectedPromo = null;
let selectedOverride = false;

const icons = {
  Snacks: '<svg viewBox="0 0 24 24"><path d="M5 8c0-3 14-3 14 0v9H5zM8 8v9M16 8v9M9 12h6"/></svg>',
  Beverages: '<svg viewBox="0 0 24 24"><path d="M8 3h8l-1 5H9zM9 8h6v12H9zM10 12h4"/></svg>',
  Paper: '<svg viewBox="0 0 24 24"><path d="M7 4h10l2 6H5zM5 10h14v10H5zM9 14h6"/></svg>',
  Laundry: '<svg viewBox="0 0 24 24"><path d="M5 3h14v18H5zM8 6h8M12 16a4 4 0 100-8 4 4 0 000 8z"/></svg>',
  Dairy: '<svg viewBox="0 0 24 24"><path d="M8 3h8l2 5v11H6V8zM6 8h12M9 12h6M9 16h6"/></svg>',
  Frozen: '<svg viewBox="0 0 24 24"><path d="M3 16c0-5 3-8 9-8s9 3 9 8v3H3zM8 8c0-2 1-3 3-3M13 8c0-2 1-3 3-3"/></svg>'
};

function formatMoney(value) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(value);
}

function viewOf(promo) {
  if (activeRegion === "All regions" || !promo.region_metrics) return promo;
  const region = promo.region_metrics[activeRegion];
  if (!region) return promo;
  return {
    ...promo,
    ...region,
    decision: region.decision,
    reason:
      region.incremental_gm <= 0
        ? `${activeRegion}: true incremental margin is zero or negative.`
        : region.incremental_gm <= 0.10 * region.baseline_gm
          ? `${activeRegion}: true incremental margin is positive but thin.`
          : region.execution_rate < 70
            ? `${activeRegion}: margin exceeds the safety cushion, but display execution is ${region.execution_rate}% (needs 70%).`
            : `${activeRegion}: margin exceeds the safety cushion with ${region.execution_rate}% display execution.`
  };
}

function latestQueue() {
  if (!promotions.length) return [];
  const latestWeek = promotions.reduce((latest, p) => p.start_week > latest ? p.start_week : latest, "");
  return promotions.filter(p => p.start_week === latestWeek).sort((a, b) => b.incremental_gm - a.incremental_gm);
}

function visiblePromotions() {
  const decidedIds = decisions.map(d => d.id);
  return latestQueue().filter(p =>
    !decidedIds.includes(p.event_id) &&
    (activeCategory === "All categories" || p.category === activeCategory) &&
    (activeRegion === "All regions" ||
      p.region_scope === "All" ||
      p.region_scope === activeRegion)
  );
}

function renderQueue() {
  const list = document.getElementById("recommendation-list");
  const visible = visiblePromotions();
  const queue = latestQueue();
  document.getElementById("queue-count").textContent = visible.length;
  document.getElementById("decision-subtitle").textContent =
    `${visible.length} recommendation${visible.length === 1 ? "" : "s"} · ${new Set(visible.map(p => p.category)).size} categories`;

  if (!visible.length) {
    list.innerHTML = '<div class="empty-log">No promotion offers awaiting a decision in this filter.</div>';
  } else {
    list.innerHTML = visible.map(p => {
      const view = viewOf(p);
      const outcome = activeRegion === "All regions" && p.advice === "CHANGE" ? "See change" : view.decision === "APPROVE" ? "Approve" : view.decision === "CHECK" ? "Review risk" : "Reject";
      return `
      <article class="promo-card">
        <div class="promo-icon">${icons[p.category] || icons.Paper}</div>
        <div class="promo-main">
          <span class="category">${p.category} · ${p.event_id}</span>
          <h3>${p.name}</h3>
          <div class="promo-meta">${p.start_week} · ${p.region_scope} · ${p.mechanic}</div>
          <div class="phone-summary ${view.decision.toLowerCase()}">${activeRegion === "All regions" && p.advice ? "" : `${view.decision} · `}${view.incremental_gm >= 0 ? "+" : ""}${formatMoney(view.incremental_gm)}</div>
          ${activeRegion === "All regions" && p.advice ? `<p class="advice ${p.advice.toLowerCase()}"><b>${p.advice}</b> ${p.advice_text}</p>` : ""}
          <p class="reason">${view.reason}</p>
        </div>
        <div class="confidence">
          <div class="confidence-top"><span>${p.measurement === "forecast" ? "Expected display rate" : p.display_required ? "Display executed" : "Display"}</span><strong>${p.display_required ? `${view.execution_rate}%` : "No display needed"}</strong></div>
          <div class="confidence-bar"><i style="width:${p.display_required ? view.execution_rate : 100}%"></i></div>
          <div class="forecast">
            <strong>${view.incremental_gm >= 0 ? "+" : ""}${formatMoney(view.incremental_gm)}</strong>
            <span>${p.measurement === "forecast" ? "forecast incremental GM" : "measured incremental GM"} · ${p.display_required ? `${view.execution_rate}% execution` : "no display needed"}</span>
          </div>
        </div>
        <div class="promo-actions">
          <button class="review-btn" data-action="${view.decision === "REJECT" ? "approve" : "reject"}" data-id="${p.event_id}">${view.decision === "REJECT" ? "Override" : "Reject"}</button>
          <button class="review-btn approve" data-action="${view.decision === "REJECT" ? "reject" : "approve"}" data-id="${p.event_id}">${outcome}</button>
        </div>
      </article>`;
    }).join("");
  }
  updateForecast(queue);
}

function updateForecast(queue) {
  const regionalQueue = queue.filter(p =>
    activeRegion === "All regions" ||
    p.region_scope === "All" ||
    p.region_scope === activeRegion
  );
  const measured = promotions.filter(p =>
    p.measurement === "measured" &&
    (activeRegion === "All regions" || p.region_scope === "All" || p.region_scope === activeRegion)
  );
  const latestMeasured = measured.reduce((latest, p) =>
    p.start_week > latest ? p.start_week : latest, ""
  );
  const cutoff = latestMeasured
    ? new Date(new Date(latestMeasured + "T00:00:00").getTime() - 364 * 86400000).toISOString().slice(0, 10)
    : "";
  const baselineGM = measured
    .filter(p => p.start_week >= cutoff)
    .reduce((sum, p) => sum + viewOf(p).incremental_gm, 0);
  const target = baselineGM * 1.10;
  const targetGap = target - baselineGM;
  const lossAvoided = regionalQueue.reduce((sum, p) => {
    const view = viewOf(p);
    if (activeRegion === "All regions" && p.advice === "CHANGE") return sum + p.change_gain;
    return sum + (view.decision === "REJECT" ? Math.max(0, -view.incremental_gm) : 0);
  }, 0);

  document.querySelector(".kpi-grid .kpi-card:first-child .kpi-value").textContent = formatMoney(baselineGM);
  document.querySelector(".kpi-grid .kpi-card.target .kpi-value").textContent = formatMoney(target);
  document.getElementById("forecast-value").textContent = formatMoney(lossAvoided);
  const pct = targetGap ? lossAvoided / targetGap * 100 : 0;
  const gapLabel = document.getElementById("forecast-gap");
  gapLabel.textContent = `${pct.toFixed(1)}% of gap`;
  gapLabel.className = pct >= 100 ? "pill" : "warning";
  document.getElementById("target-needed").textContent = `+${formatMoney(targetGap)}`;
  if (queue.length) {
    const start = new Date(queue[0].start_week + "T00:00:00");
    const end = new Date(start);
    end.setDate(start.getDate() + 6);
    const fmt = date => date.toLocaleDateString("en-US", { month: "short", day: "numeric" }).toUpperCase();
    document.getElementById("week-label").textContent = `WEEK OF ${fmt(start)}–${fmt(end)}`;
  }
}

function renderPortfolio() {
  const grid = document.getElementById("portfolio-grid");
  grid.innerHTML = promotions
    .filter(p => p.incremental_gm !== 0)
    .sort((a, b) => b.incremental_gm - a.incremental_gm)
    .slice(0, 8)
    .map(p => {
      const view = viewOf(p);
      return `
      <article class="portfolio-card">
        <span class="category">${p.category} · ${view.decision}</span>
        <h3>${p.name}</h3>
        <div class="portfolio-stats">
          <div><span>Risk-adjusted GM</span><strong>${formatMoney(view.incremental_gm)}</strong></div>
          <div><span>Incremental units</span><strong>${view.incremental_units >= 0 ? "+" : ""}${view.incremental_units}</strong></div>
          <div><span>${view.display_probability ? "Display probability" : "Display executed"}</span><strong>${view.display_probability || p.execution_rate}%</strong></div>
        </div>
      </article>`;
    }).join("");
}

function renderForecast() {
  const grid = document.getElementById("forecast-grid");
  grid.innerHTML = promotions
    .filter(promo => promo.measurement === "forecast")
    .map(promo => {
      return `
      <article class="portfolio-card">
        <span class="category">${promo.category || "Promotion"} · Forecast</span>
        <h3>${promo.name || promo.event_id}</h3>
        <div class="portfolio-stats">
          <div><span>Baseline GM</span><strong>${formatMoney(promo.baseline_gm)}</strong></div>
          <div><span>Predicted units</span><strong>${promo.actual_units.toLocaleString()}</strong></div>
          <div><span>Predicted sales</span><strong>${formatMoney(promo.actual_gm + promo.actual_units * promo.unit_cost)}</strong></div>
          <div><span>True incremental margin</span><strong>${formatMoney(promo.incremental_gm)}</strong></div>
          <div><span>Stock-up / siblings</span><strong>${formatMoney(promo.stockup_gm)} / ${formatMoney(promo.sibling_gm)}</strong></div>
        </div>
      </article>`;
    }).join("");
}

function renderLog() {
  const log = document.getElementById("decision-log");
  if (!decisions.length) {
    log.innerHTML = '<div class="empty-log">Your approved and rejected decisions will appear here.</div>';
    return;
  }
  log.innerHTML = decisions.map(d => {
    const p = promotions.find(x => x.event_id === d.id);
    return `<article class="log-row">
      <span class="status-badge ${d.status.toLowerCase()}">${d.status}</span>
      <div><h3>${p?.name || d.id}${d.changeTo ? ` → ${d.changeTo}` : ""}</h3><p>${d.reason}</p></div>
      <div class="log-meta">${d.category || p?.category}</div>
      <div class="log-meta">${d.time}<br>${d.person}</div>
    </article>`;
  }).join("");
}

function openDecision(promo, action) {
  selectedPromo = promo;
  const view = viewOf(promo);
  const promoMarginChange = view.actual_gm - view.baseline_gm;
  const funding = activeRegion === "All regions"
    ? view.risk_adjusted_vendor_funding
    : view.expected_funding;
  const stockup = view.stockup_gm ?? 0;
  const siblings = view.sibling_gm ?? 0;
  const net = promoMarginChange + funding + stockup + siblings;
  const titles = { approve: "Approve promotion?", reject: activeRegion === "All regions" && promo.advice === "CHANGE" ? "Change or reject?" : "Reject promotion?" };
  const override = action === "approve" && view.decision !== "APPROVE";
  selectedOverride = override;
  document.getElementById("modal-title").textContent =
    override ? (view.decision === "REJECT" ? "Override reject?" : "Approve despite risk?")
             : titles[action];
  document.getElementById("modal-eyebrow").textContent = `${promo.category} · ${promo.event_id}`;
  const rejectButton = document.getElementById("reject-btn");
  const approveButton = document.getElementById("approve-btn");
  const agentRejects = view.decision === "REJECT";
  rejectButton.classList.toggle("approve-btn", agentRejects);
  rejectButton.classList.toggle("reject-btn", !agentRejects);
  approveButton.classList.toggle("approve-btn", !agentRejects);
  approveButton.classList.toggle("reject-btn", agentRejects);
  rejectButton.textContent = "Reject";
  approveButton.textContent = agentRejects ? "Override and approve" : "Approve promotion";
  document.getElementById("modal-promo").innerHTML =
    `<h3>${promo.name}</h3>
     <p>${promo.start_week} · ${promo.region_scope} · ${promo.mechanic}<br>
     Promo margin change: ${formatMoney(promoMarginChange)} · Funding: ${formatMoney(funding)} · Stock-up: ${formatMoney(stockup)} · Siblings: ${formatMoney(siblings)} · Net: ${formatMoney(net)}<br>
     Promised funding: ${formatMoney(view.promised_funding)}${view.display_probability != null && view.promised_funding > 0 ? ` · Display probability: ${view.display_probability}%` : ""}<br>
     Agent: ${view.decision} · ${!promo.display_required ? "No display needed" : `${promo.measurement === "forecast" ? "Expected display rate" : "Display executed"}: ${view.execution_rate}%`} · ${view.display_probability ? `${activeRegion} view` : `${promo.confidence}% data confidence`}</p>
     <p><strong>${view.reason}</strong></p>
     ${activeRegion === "All regions" && promo.advice ? `<p class="advice ${promo.advice.toLowerCase()}"><b>${promo.advice}</b> ${promo.advice_text}</p>` : ""}`;
  const changeButton = document.getElementById("change-btn");
  const canChange = activeRegion === "All regions" && promo.advice === "CHANGE";
  changeButton.hidden = !canChange;
  changeButton.textContent = canChange ? `Change to ${promo.change_to}` : "";
  document.getElementById("decision-reason").value = "";
  document.getElementById("reason-required").textContent = "(required)";
  document.getElementById("decision-modal").hidden = false;
  setTimeout(() => document.getElementById("decision-reason").focus(), 50);
}

function closeDecision() {
  document.getElementById("decision-modal").hidden = true;
  selectedPromo = null;
  selectedOverride = false;
}

function saveDecision(status) {
  const reason = document.getElementById("decision-reason").value.trim();
  selectedOverride = status === "Approved" && viewOf(selectedPromo).decision !== "APPROVE";
  const isChip = [...document.querySelectorAll("#reason-chips button")].some(b => b.textContent === reason);
  if (!reason || (selectedOverride && (reason.split(/\s+/).length < 3 || isChip))) {
    document.getElementById("decision-reason").focus();
    document.getElementById("reason-required").textContent =
      selectedOverride ? "(override needs your own reason, at least 3 words)" : "(please add a reason)";
    return;
  }
  const promoName = selectedPromo.name;
  const view = viewOf(selectedPromo);
  const changeTo = status === "Changed" ? selectedPromo.change_to : null;
  decisions.unshift({
    changeTo,
    id: selectedPromo.event_id,
    status,
    reason,
    category: selectedPromo.category,
    time: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
    person: "Jordan Kim",
    agentDecision: view.decision,
    agentReason: view.reason,
    incrementalGM: view.incremental_gm,
    region: activeRegion
  });
  localStorage.setItem("larkmoor-decisions", JSON.stringify(decisions));
  if (db) {
  db.from("promotion_decisions").insert({
    event_id: selectedPromo.event_id, decision: status, reason,
    person: "Jordan Kim", agent_decision: view.decision, agent_reason: view.reason,
    incremental_gm: view.incremental_gm, category: selectedPromo.category, region: activeRegion,
    change_to: changeTo
  }).then(({ error }) => { if (error) showToast("Not saved to Supabase: " + error.message); });
}
  closeDecision();
  renderQueue();
  renderLog();
  showToast(`${promoName} ${status.toLowerCase()}`);
}

function showToast(message) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.classList.add("show");
  setTimeout(() => toast.classList.remove("show"), 2400);
}

function switchView(view) {
  document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
  document.getElementById(`${view}-view`).classList.add("active");
  document.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("active", b.dataset.view === view));
  document.getElementById("page-title").textContent =
    view === "queue" ? "Review queue" : view === "portfolio" ? "Portfolio" : view === "forecast" ? "Forecast" : view === "ask" ? "Ask the agent" : "Decision log";
  if (view === "portfolio") renderPortfolio();
  if (view === "forecast") renderForecast();
  if (view === "decisions") renderLog();
}

document.querySelectorAll("[data-view]").forEach(button =>
  button.addEventListener("click", () => switchView(button.dataset.view))
);
document.getElementById("recommendation-list").addEventListener("click", event => {
  const button = event.target.closest("[data-id]");
  if (!button) return;
  const promo = promotions.find(p => p.event_id === button.dataset.id);
  openDecision(promo, button.dataset.action);
});
document.getElementById("modal-close").addEventListener("click", closeDecision);
document.getElementById("decision-modal").addEventListener("click", event => {
  if (event.target.id === "decision-modal") closeDecision();
});
document.getElementById("approve-btn").addEventListener("click", () => saveDecision("Approved"));
document.getElementById("change-btn").addEventListener("click", () => saveDecision("Changed"));
document.getElementById("reject-btn").addEventListener("click", () => saveDecision("Rejected"));
document.getElementById("reason-chips").addEventListener("click", event => {
  if (event.target.tagName === "BUTTON") document.getElementById("decision-reason").value = event.target.textContent;
});

async function loadRecommendations() {
  if (!db) throw new Error("Supabase unavailable");
  const { data: recs, error } = await db
    .from("promo_recommendations")
    .select("*");
  if (error) throw error;

  promotions = recs;
  const latestUpdate = promotions.reduce((latest, p) =>
    p.updated_at && p.updated_at > latest ? p.updated_at : latest, ""
  );
  const lastUpdated = document.getElementById("last-updated");
  if (latestUpdate) {
    lastUpdated.textContent = `Updated ${new Date(latestUpdate).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    })}`;
  }
  const latest = latestQueue();
  const categories = ["All categories", ...new Set(latest.map(p => p.category))];
  document.getElementById("filter-menu").innerHTML =
    categories.map(c => `<button data-category="${c}">${c}</button>`).join("");
  document.getElementById("filter-btn").addEventListener("click", () =>
    document.getElementById("filter-menu").classList.toggle("open")
  );
  document.getElementById("filter-menu").addEventListener("click", event => {
    if (event.target.dataset.category) {
      activeCategory = event.target.dataset.category;
      document.querySelector("#filter-btn span").textContent = activeCategory;
      document.getElementById("filter-menu").classList.remove("open");
      renderQueue();
    }
  });
  const regions = ["All regions", "North", "Central", "South"];
  document.getElementById("region-filter-menu").innerHTML =
    regions.map(region => `<button data-region="${region}">${region}</button>`).join("");
  document.getElementById("region-filter-btn").addEventListener("click", () =>
    document.getElementById("region-filter-menu").classList.toggle("open")
  );
  document.getElementById("region-filter-menu").addEventListener("click", event => {
    if (event.target.dataset.region) {
      activeRegion = event.target.dataset.region;
      document.querySelector("#region-filter-btn span").textContent = activeRegion;
      document.getElementById("region-filter-menu").classList.remove("open");
      renderQueue();
    }
  });
  renderQueue();
  renderPortfolio();
  renderForecast();
  renderLog();
  loadDecisions().then(() => { renderQueue(); renderLog(); });
}

loadRecommendations().catch(error => {
  document.getElementById("recommendation-list").innerHTML =
    `<div class="empty-log">${error.message}. Start the app from a local server or deploy it to Vercel.</div>`;
});

async function loadForecasts() {
  if (!db) throw new Error("Supabase unavailable");
  const { data: fcst, error } = await db
    .from("promo_forecasts")
    .select("*");
  if (error) throw error;

  forecasts = fcst;
  renderForecast();
}

loadForecasts().catch(error => {
  document.getElementById("forecast-grid").innerHTML =
    `<div class="empty-log">${error.message}. Start the app from a local server or deploy it to Vercel.</div>`;
});

document.getElementById("new-analysis").addEventListener("click", () => {
  showToast("Profitability analysis refreshed from the supplied extract");
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("sw.js").catch(() => {}));
}


let chatSession = null;
let chatBusy = false;

function addChat(role, text) {
  const bubble = document.createElement("div");
  bubble.className = `chat-bubble ${role}`;
  bubble.textContent = text;
  document.getElementById("chat-log").append(bubble);
  bubble.scrollIntoView({ block: "nearest" });
  return bubble;
}

function addConfirm(pending) {
  const box = addChat("confirm", pending.summary);
  const actions = document.createElement("div");
  actions.className = "modal-actions";
  [["Cancel", false, "reject-btn"], ["Confirm and save", true, "approve-btn"]].forEach(([label, approved, style]) => {
    const button = document.createElement("button");
    button.textContent = label;
    button.className = style;
    button.addEventListener("click", () => {
      actions.remove();
      askAgent({ confirm: { id: pending.id, approved } });
    });
    actions.append(button);
  });
  box.append(actions);
  box.scrollIntoView({ block: "nearest" });
}

function setChatEnabled(enabled) {
  document.querySelectorAll("#chat-form input, #chat-form button, #chat-chips button")
    .forEach(element => { element.disabled = !enabled; });
}

async function askAgent(body) {
  if (chatBusy) return;
  chatBusy = true;
  setChatEnabled(false);
  if (body.message) addChat("user", body.message);
  const thinking = addChat("agent", "Checking the numbers…");
  let waiting = false;
  try {
    const response = await fetch(`${AGENT_URL}/chat`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ session_id: chatSession, ...body })
    });
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 410) chatSession = null;
      throw new Error(typeof data.detail === "string" ? data.detail : "Please try again.");
    }
    chatSession = data.session_id;
    thinking.textContent = data.reply;
    if (data.pending) {
      waiting = true;
      addConfirm(data.pending);
    }
    if (data.saved) {
      await loadDecisions();
      renderQueue();
      renderLog();
    }
  } catch (error) {
    thinking.textContent = error instanceof SyntaxError || error instanceof TypeError
      ? "The agent can't be reached. Check your connection and try again."
      : error.message;
  }
  chatBusy = false;
  setChatEnabled(!waiting);
}

if (AGENT_URL) {
  document.querySelectorAll('[data-view="ask"]').forEach(button => { button.hidden = false; });
  document.querySelector(".bottom-nav").classList.add("with-ask");
  document.getElementById("chat-form").addEventListener("submit", event => {
    event.preventDefault();
    const input = document.getElementById("chat-input");
    const message = input.value.trim();
    if (!message || chatBusy) return;
    input.value = "";
    askAgent({ message });
  });
  document.getElementById("chat-chips").addEventListener("click", event => {
    if (event.target.tagName === "BUTTON") askAgent({ message: event.target.textContent });
  });
}
