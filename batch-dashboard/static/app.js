// ─── State ──────────────────────────────────────────────────────
let currentBatch = null;
let pollInterval = null;
let sortCol = "index";
let sortDir = 1;
let searchQuery = "";

// ─── DOM Helpers ────────────────────────────────────────────────
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// ─── API ────────────────────────────────────────────────────────
async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(`/api${path}`, opts);
  return res.json();
}

// ─── Init ───────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
  loadBatches();
  startPolling();

  // Event listeners
  $("#batch-select").addEventListener("change", (e) => {
    if (e.target.value) loadBatch(e.target.value);
  });

  $("#search-input").addEventListener("input", (e) => {
    searchQuery = e.target.value.toLowerCase();
    renderTable();
  });

  $("#btn-scrape").addEventListener("click", startScrape);
  $("#btn-build").addEventListener("click", startBuild);
  $("#btn-pipeline").addEventListener("click", startPipeline);
  $("#btn-copy-urls").addEventListener("click", copyAllUrls);
  $("#btn-export").addEventListener("click", exportCSV);
  $("#btn-resume").addEventListener("click", resumeBatch);
});

// ─── Polling ────────────────────────────────────────────────────
function startPolling() {
  pollInterval = setInterval(async () => {
    const status = await api("/status");
    const dot = $(".status-dot");
    if (Object.keys(status.active).length > 0) {
      dot.className = "status-dot active";
      $("#status-text").textContent = "Running";
    } else {
      dot.className = "status-dot idle";
      $("#status-text").textContent = "Idle";
    }

    // Refresh current batch data
    if (currentBatch) {
      const data = await api(`/batch/${currentBatch.batch_id}`);
      if (data && !data.error) {
        currentBatch = data;
        renderStats();
        renderProgress();
        renderTable();
        renderAnalytics();
      }
    }

    // Refresh batch list
    loadBatches(false);
  }, 5000);
}

// ─── Load Batches ───────────────────────────────────────────────
async function loadBatches(selectFirst = true) {
  const batches = await api("/batches");
  const select = $("#batch-select");
  const currentVal = select.value;

  select.innerHTML = '<option value="">-- Select Batch --</option>';
  batches.forEach((b) => {
    const opt = document.createElement("option");
    opt.value = b.batch_id;
    opt.textContent = `${b.batch_id} (${b.industry} / ${b.location})`;
    select.appendChild(opt);
  });

  if (currentVal) {
    select.value = currentVal;
  } else if (selectFirst && batches.length > 0) {
    select.value = batches[0].batch_id;
    loadBatch(batches[0].batch_id);
  }
}

async function loadBatch(batchId) {
  const data = await api(`/batch/${batchId}`);
  if (data.error) return;
  currentBatch = data;
  renderStats();
  renderProgress();
  renderTable();
  renderAnalytics();

  // Update badges
  $("#badge-industry").textContent = data.industry || "";
  $("#badge-lang").textContent = data.language || "English";
}

// ─── Render Stats ───────────────────────────────────────────────
function renderStats() {
  if (!currentBatch) return;
  const s = currentBatch.stats || {};
  $("#stat-total").textContent = s.total || 0;
  $("#stat-built").textContent = s.succeeded || 0;
  $("#stat-building").textContent = s.in_progress || 0;
  $("#stat-failed").textContent = s.failed || 0;
  $("#stat-pending").textContent = s.pending || 0;
  $("#stat-filtered").textContent = s.filtered_out || 0;

  // Email stats
  const leads = currentBatch.leads || [];
  const sent = leads.filter((l) => l.email_status === "sent").length;
  const noEmail = leads.filter((l) => l.email_status === "no_email").length;
  const hasEmail = leads.filter((l) => l.email && l.email.length > 0).length;
  $("#stat-emails-sent").textContent = sent;
  $("#stat-has-email").textContent = hasEmail;
}

// ─── Render Progress ────────────────────────────────────────────
function renderProgress() {
  if (!currentBatch) return;
  const s = currentBatch.stats || {};
  const total = s.total - (s.filtered_out || 0);
  const built = s.succeeded || 0;

  const sitePct = total > 0 ? Math.round((built / total) * 100) : 0;
  $("#progress-sites-fill").style.width = sitePct + "%";
  $("#progress-sites-pct").textContent = sitePct + "%";

  const leads = currentBatch.leads || [];
  const withEmail = leads.filter((l) => l.email && l.status === "succeeded").length;
  const sent = leads.filter((l) => l.email_status === "sent").length;
  const emailPct = withEmail > 0 ? Math.round((sent / withEmail) * 100) : 0;
  $("#progress-emails-fill").style.width = emailPct + "%";
  $("#progress-emails-pct").textContent = emailPct + "%";
}

// ─── Render Table ───────────────────────────────────────────────
function renderTable() {
  if (!currentBatch) {
    $("#lead-table-body").innerHTML =
      '<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:40px">Select a batch to view leads</td></tr>';
    return;
  }

  let leads = [...(currentBatch.leads || [])];

  // Search filter
  if (searchQuery) {
    leads = leads.filter(
      (l) =>
        l.business_name.toLowerCase().includes(searchQuery) ||
        (l.website || "").toLowerCase().includes(searchQuery) ||
        (l.status || "").includes(searchQuery)
    );
  }

  // Sort
  leads.sort((a, b) => {
    let av = a[sortCol] ?? "";
    let bv = b[sortCol] ?? "";
    if (typeof av === "number" && typeof bv === "number") return (av - bv) * sortDir;
    return String(av).localeCompare(String(bv)) * sortDir;
  });

  const tbody = $("#lead-table-body");
  tbody.innerHTML = leads
    .map((l) => {
      const siteUrl = l.generated_url
        ? `<a href="${l.generated_url}" target="_blank">${truncate(l.generated_url, 30)}</a>`
        : "—";
      const emailBadge = l.email_status
        ? `<span class="status-badge status-${l.email_status}">${l.email_status}</span>`
        : "—";
      const estLoss = l.revenue_estimate?.estimated_missed_revenue_per_month || "—";

      return `<tr>
        <td>${l.business_name}</td>
        <td>${l.website ? `<a href="${l.website}" target="_blank">${truncate(l.website, 25)}</a>` : "—"}</td>
        <td>${siteUrl}</td>
        <td><span class="status-badge status-${l.status}">${l.status}</span></td>
        <td>${l.tier || "—"}</td>
        <td>${l.score ?? "—"}</td>
        <td>${emailBadge}</td>
        <td>${estLoss}</td>
      </tr>`;
    })
    .join("");
}

function truncate(str, len) {
  if (!str) return "";
  return str.length > len ? str.slice(0, len) + "..." : str;
}

// Column sort
document.addEventListener("click", (e) => {
  if (e.target.matches("th[data-sort]")) {
    const col = e.target.dataset.sort;
    if (sortCol === col) {
      sortDir *= -1;
    } else {
      sortCol = col;
      sortDir = 1;
    }
    renderTable();
  }
});

// ─── Render Analytics ───────────────────────────────────────────
function renderAnalytics() {
  if (!currentBatch) return;
  const leads = currentBatch.leads || [];

  // A/B test
  const stealth = leads.filter((l) => l.email_variant === "stealth");
  const direct = leads.filter((l) => l.email_variant === "direct");
  const stealthSent = stealth.filter((l) => l.email_status === "sent").length;
  const directSent = direct.filter((l) => l.email_status === "sent").length;

  $("#analytics-stealth-sent").textContent = stealthSent;
  $("#analytics-direct-sent").textContent = directSent;

  // Avg predicted rates
  const avgRate = (arr, field) => {
    const vals = arr
      .map((l) => l.email_tracking?.[field])
      .filter(Boolean)
      .map((v) => parseFloat(v));
    if (vals.length === 0) return "—";
    return (vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(1) + "%";
  };

  $("#analytics-stealth-open").textContent = avgRate(stealth, "predicted_open_rate");
  $("#analytics-direct-open").textContent = avgRate(direct, "predicted_open_rate");
  $("#analytics-stealth-reply").textContent = avgRate(stealth, "predicted_reply_rate");
  $("#analytics-direct-reply").textContent = avgRate(direct, "predicted_reply_rate");

  // Revenue impact
  const withRevenue = leads.filter((l) => l.revenue_estimate?.estimated_missed_revenue_per_month);
  $("#analytics-revenue-leads").textContent = withRevenue.length;

  // Tier breakdown
  const tiers = {};
  leads.forEach((l) => {
    if (l.tier) tiers[l.tier] = (tiers[l.tier] || 0) + 1;
  });
  $("#analytics-tiers").textContent = Object.entries(tiers)
    .map(([k, v]) => `${k}: ${v}`)
    .join(", ") || "—";
}

// ─── Actions ────────────────────────────────────────────────────
async function startScrape() {
  const industry = $("#input-industry").value;
  const location = $("#input-location").value;
  const count = parseInt($("#input-count").value) || 100;
  if (!location) return alert("Enter a location");
  disableButtons();
  await api("/scrape", "POST", { industry, location, count });
}

async function startBuild() {
  const industry = $("#input-industry").value;
  const location = $("#input-location").value;
  const count = parseInt($("#input-count").value) || 100;
  const concurrency = parseInt($("#input-concurrency").value) || 3;
  if (!location) return alert("Enter a location");
  disableButtons();
  // First scrape, then the user triggers build from the batch
  await api("/scrape", "POST", { industry, location, count });
  // After scrape, user will need to select the CSV and build
  // For now, show a message
  setTimeout(() => {
    alert("Scraping started. Once complete, select the batch and use Resume to build.");
    enableButtons();
  }, 1000);
}

async function startPipeline() {
  const industry = $("#input-industry").value;
  const location = $("#input-location").value;
  const count = parseInt($("#input-count").value) || 100;
  const concurrency = parseInt($("#input-concurrency").value) || 3;
  const senderName = $("#input-sender-name")?.value || "";
  const senderPhone = $("#input-sender-phone")?.value || "";
  if (!location) return alert("Enter a location");
  disableButtons();
  await api("/pipeline", "POST", {
    industry, location, count, concurrency,
    sender_name: senderName, sender_phone: senderPhone,
  });
}

async function resumeBatch() {
  if (!currentBatch) return alert("Select a batch first");
  const concurrency = parseInt($("#input-concurrency").value) || 3;
  const manifestPath = `${currentBatch.csv_source}`.replace(/\/leads\/.*/, `/batches/${currentBatch.batch_id}/manifest.json`);
  // Use the batch path from the batches directory
  const path = `${window.location.origin}/api/resume`;
  await api("/resume", "POST", {
    manifest_path: `${homeDir()}/batches/${currentBatch.batch_id}/manifest.json`,
    concurrency,
  });
}

function homeDir() {
  // Best effort — the server knows the real path
  return "/Users/jalenjohn";
}

function copyAllUrls() {
  if (!currentBatch) return;
  const urls = currentBatch.leads
    .filter((l) => l.generated_url)
    .map((l) => l.generated_url)
    .join("\n");
  navigator.clipboard.writeText(urls).then(() => alert(`Copied ${urls.split("\n").length} URLs`));
}

function exportCSV() {
  if (!currentBatch) return;
  const headers = ["business_name", "website", "generated_url", "status", "tier", "score", "email", "email_status"];
  const rows = currentBatch.leads.map((l) =>
    headers.map((h) => `"${(l[h] ?? "").toString().replace(/"/g, '""')}"`).join(",")
  );
  const csv = [headers.join(","), ...rows].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${currentBatch.batch_id}_results.csv`;
  a.click();
}

function disableButtons() {
  $$(".btn").forEach((b) => (b.disabled = true));
  setTimeout(enableButtons, 5000);
}

function enableButtons() {
  $$(".btn").forEach((b) => (b.disabled = false));
}
