"use strict";

let currentState = null;
let toastTimer = null;

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const total = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) return `${hrs}h ${String(mins).padStart(2, "0")}m`;
  if (mins > 0) return `${mins}m ${String(secs).padStart(2, "0")}s`;
  return `${secs}s`;
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function showToast(message, type = "info") {
  const el = document.getElementById("toastBanner");
  el.textContent = message;
  el.className = `toast ${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.add("hidden");
  }, 5000);
}

async function apiRequest(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function renderAll(state) {
  currentState = state;
  const serverNow = new Date(state.timestamp);
  document.getElementById("clockDisplay").textContent = serverNow.toLocaleTimeString();

  // KPIs
  const s = state.summary;
  document.getElementById("kpiIssued").textContent = s.total_tokens_issued;
  document.getElementById("kpiWaiting").textContent = s.total_waiting;
  document.getElementById("kpiInService").textContent = s.total_in_service;
  document.getElementById("kpiCompleted").textContent = s.total_completed;
  document.getElementById("kpiAvgWait").textContent = formatDuration(s.average_wait_seconds);

  // Unserved warning banner
  const warnEl = document.getElementById("unservedWarning");
  if (s.unserved_services && s.unserved_services.length > 0) {
    warnEl.textContent = `Attention: Service(s) with no active counter: ${s.unserved_services.join(", ")}. Visitors cannot be served until an open counter supports them.`;
    warnEl.classList.remove("hidden");
  } else {
    warnEl.classList.add("hidden");
  }

  renderServiceSelect(state.services);
  renderCounterServiceCheckboxes(state.services);
  renderCounters(state.counters);
  renderQueues(state.services, serverNow);
  renderMetricsTable(state.services);
}

function renderServiceSelect(services) {
  const select = document.getElementById("serviceSelect");
  const prev = select.value;
  select.innerHTML = "";
  services.forEach((svc) => {
    const opt = document.createElement("option");
    opt.value = svc.code;
    const noCounter = svc.report.active_counters === 0 ? " (No active counter)" : "";
    opt.textContent = `${svc.code} — ${svc.name}${noCounter}`;
    select.appendChild(opt);
  });
  if (prev && services.some((s) => s.code === prev)) {
    select.value = prev;
  }
}

function renderCounterServiceCheckboxes(services) {
  const container = document.getElementById("counterServiceCheckboxes");
  const checked = new Set(
    Array.from(container.querySelectorAll("input:checked")).map((i) => i.value)
  );
  container.innerHTML = "";
  services.forEach((svc) => {
    const label = document.createElement("label");
    label.className = "check-pill";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = svc.code;
    cb.checked = checked.has(svc.code);
    const span = document.createElement("span");
    span.textContent = svc.code;
    label.append(cb, span);
    container.appendChild(label);
  });
}

function renderCounters(counters) {
  const grid = document.getElementById("countersGrid");
  grid.innerHTML = "";

  counters.forEach((counter) => {
    const card = document.createElement("div");
    card.className = `counter-card${counter.is_open ? "" : " closed"}`;

    const top = document.createElement("div");
    top.className = "counter-top";

    const titleWrap = document.createElement("div");
    const title = document.createElement("div");
    title.className = "counter-title";
    title.textContent = `${counter.counter_id} · ${counter.name}`;
    const svcs = document.createElement("div");
    svcs.className = "counter-services";
    svcs.textContent = `Services: ${counter.supported_services.join(", ") || "None"}`;
    titleWrap.append(title, svcs);

    const statusBadge = document.createElement("span");
    statusBadge.className = `badge ${counter.is_open ? "badge-open" : "badge-closed"}`;
    statusBadge.textContent = counter.is_open ? "OPEN" : "CLOSED";
    top.append(titleWrap, statusBadge);

    const nowServing = document.createElement("div");
    nowServing.className = "now-serving";
    const nsLabel = document.createElement("div");
    nsLabel.className = "now-serving-label";
    nsLabel.textContent = "Now Serving";

    const nsToken = document.createElement("div");
    nsToken.className = "now-serving-token";
    const nsSub = document.createElement("div");
    nsSub.className = "now-serving-sub";

    if (counter.current_token) {
      const tok = counter.current_token;
      nsToken.textContent = tok.token_id;
      const namePart = tok.visitor_name ? `${tok.visitor_name} · ` : "";
      nsSub.textContent = `${namePart}${tok.service_code} · ${tok.priority} · waited ${formatDuration(tok.wait_seconds)}`;
    } else {
      nsToken.textContent = "Idle";
      nsSub.textContent = counter.is_open ? "Ready to call next token" : "Counter closed";
    }
    nowServing.append(nsLabel, nsToken, nsSub);

    const actions = document.createElement("div");
    actions.className = "counter-actions";

    const callBtn = document.createElement("button");
    callBtn.type = "button";
    callBtn.className = "btn btn-primary";
    callBtn.textContent = "Call Next";
    callBtn.disabled = !counter.is_open || Boolean(counter.current_token);
    callBtn.addEventListener("click", () => handleCounterAction(counter.counter_id, "call"));

    const completeBtn = document.createElement("button");
    completeBtn.type = "button";
    completeBtn.className = "btn btn-success";
    completeBtn.textContent = "Complete";
    completeBtn.disabled = !counter.current_token;
    completeBtn.addEventListener("click", () => handleCounterAction(counter.counter_id, "complete"));

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "btn btn-secondary";
    toggleBtn.textContent = counter.is_open ? "Close" : "Open";
    toggleBtn.disabled = Boolean(counter.current_token);
    toggleBtn.addEventListener("click", () => handleCounterAction(counter.counter_id, "toggle"));

    actions.append(callBtn, completeBtn, toggleBtn);
    card.append(top, nowServing, actions);
    grid.appendChild(card);
  });
}

function renderQueues(services, serverNow) {
  const container = document.getElementById("queuesContainer");
  container.innerHTML = "";

  services.forEach((svc) => {
    const card = document.createElement("div");
    const unserved = svc.report.active_counters === 0;
    card.className = `queue-card${unserved ? " unserved" : ""}`;

    const head = document.createElement("div");
    head.className = "queue-head";

    const title = document.createElement("div");
    title.className = "queue-title";
    title.textContent = `${svc.code} — ${svc.name}`;

    const badge = document.createElement("span");
    badge.className = `badge ${unserved ? "badge-warn" : "badge-neutral"}`;
    badge.textContent = unserved
      ? "No Counter"
      : `${svc.queue.length} waiting`;

    head.append(title, badge);
    card.appendChild(head);

    if (svc.queue.length === 0) {
      const empty = document.createElement("div");
      empty.className = "queue-empty";
      empty.textContent = "No waiting visitors";
      card.appendChild(empty);
    } else {
      const list = document.createElement("ul");
      list.className = "queue-list";
      svc.queue.forEach((tok, idx) => {
        const li = document.createElement("li");
        li.className = "queue-item";

        const left = document.createElement("div");
        const strong = document.createElement("strong");
        strong.textContent = `#${idx + 1} ${tok.token_id}`;
        const meta = document.createElement("div");
        meta.className = "hint";
        const waitedSec = Math.max(
          0,
          (serverNow.getTime() - new Date(tok.arrival_time).getTime()) / 1000
        );
        const nameText = tok.visitor_name ? `${tok.visitor_name} · ` : "";
        meta.textContent = `${nameText}arrived ${formatTime(tok.arrival_time)} (${formatDuration(waitedSec)})`;
        left.append(strong, meta);

        const right = document.createElement("div");
        right.style.display = "flex";
        right.style.alignItems = "center";
        right.style.gap = "6px";

        const prioBadge = document.createElement("span");
        prioBadge.className = `badge prio-${tok.priority}`;
        prioBadge.textContent = tok.priority.replace(/_/g, " ");

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-secondary btn-xs";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", () => handleCancelToken(tok.token_id));

        right.append(prioBadge, cancelBtn);
        li.append(left, right);
        list.appendChild(li);
      });
      card.appendChild(list);
    }

    container.appendChild(card);
  });
}

function renderMetricsTable(services) {
  const tbody = document.getElementById("metricsBody");
  tbody.innerHTML = "";

  services.forEach((svc) => {
    const r = svc.report;
    const tr = document.createElement("tr");

    const nameCell = document.createElement("td");
    const strong = document.createElement("strong");
    strong.textContent = svc.code;
    const span = document.createElement("span");
    span.className = "hint";
    span.textContent = ` ${svc.name}`;
    nameCell.append(strong, span);

    const cells = [
      r.active_counters,
      r.queue_length,
      r.in_service_count,
      r.completed_count,
      formatDuration(r.average_wait_seconds),
      formatDuration(r.average_service_seconds),
      formatDuration(r.current_max_wait_seconds),
    ];

    tr.appendChild(nameCell);
    cells.forEach((val) => {
      const td = document.createElement("td");
      td.className = "num";
      td.textContent = String(val);
      tr.appendChild(td);
    });

    tbody.appendChild(tr);
  });
}

async function refreshState() {
  try {
    const state = await apiRequest("/api/state");
    renderAll(state);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleCounterAction(counterId, action) {
  try {
    const data = await apiRequest(`/api/counters/${encodeURIComponent(counterId)}/${action}`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    renderAll(data.state);
    const toastType = action === "call" && !data.token ? "info" : "success";
    showToast(data.message, toastType);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleCancelToken(tokenId) {
  try {
    const data = await apiRequest(`/api/tokens/${encodeURIComponent(tokenId)}/cancel`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    renderAll(data.state);
    showToast(data.message, "info");
  } catch (err) {
    showToast(err.message, "error");
  }
}

document.getElementById("issueForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const serviceCode = document.getElementById("serviceSelect").value;
  const priority = document.querySelector('input[name="priority"]:checked').value;
  const visitorName = document.getElementById("visitorNameInput").value.trim();
  const customTokenId = document.getElementById("customTokenInput").value.trim();

  try {
    const data = await apiRequest("/api/tokens", {
      method: "POST",
      body: JSON.stringify({
        service_code: serviceCode,
        priority,
        visitor_name: visitorName || null,
        custom_token_id: customTokenId || null,
      }),
    });
    renderAll(data.state);
    showToast(data.message, "success");

    const tok = data.token;
    document.getElementById("ticketId").textContent = tok.token_id;
    const svc = data.state.services.find((s) => s.code === tok.service_code);
    const pos = svc ? svc.queue.findIndex((t) => t.token_id === tok.token_id) + 1 : null;
    document.getElementById("ticketMeta").textContent =
      `${tok.service_code} · ${tok.priority} · Queue position #${pos || 1} · Arrived ${formatTime(tok.arrival_time)}`;
    document.getElementById("issuedTicket").classList.remove("hidden");
    document.getElementById("visitorNameInput").value = "";
    document.getElementById("customTokenInput").value = "";
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("addServiceForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const code = document.getElementById("newSvcCode").value.trim();
  const prefix = document.getElementById("newSvcPrefix").value.trim();
  const name = document.getElementById("newSvcName").value.trim();
  try {
    const data = await apiRequest("/api/services", {
      method: "POST",
      body: JSON.stringify({ code, name, prefix: prefix || null }),
    });
    renderAll(data.state);
    showToast(data.message, "success");
    e.target.reset();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("addCounterForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const counterId = document.getElementById("newCounterId").value.trim();
  const name = document.getElementById("newCounterName").value.trim();
  const supported = Array.from(
    document.querySelectorAll("#counterServiceCheckboxes input:checked")
  ).map((cb) => cb.value);

  try {
    const data = await apiRequest("/api/counters", {
      method: "POST",
      body: JSON.stringify({
        counter_id: counterId,
        name,
        supported_services: supported,
      }),
    });
    renderAll(data.state);
    showToast(data.message, "success");
    e.target.reset();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("seedBtn").addEventListener("click", async () => {
  try {
    const data = await apiRequest("/api/demo/seed", { method: "POST", body: "{}" });
    renderAll(data.state);
    showToast(data.message, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  try {
    const data = await apiRequest("/api/reset", { method: "POST", body: "{}" });
    renderAll(data.state);
    document.getElementById("issuedTicket").classList.add("hidden");
    showToast(data.message, "info");
  } catch (err) {
    showToast(err.message, "error");
  }
});

refreshState();
setInterval(refreshState, 5000);
