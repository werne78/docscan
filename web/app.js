/* DocScan local UI logic — 100% vanilla JS, zero external dependencies */

const state = {
  activeView: "dashboard",
  config: null,
  selectedReviewId: null,
  reviewDocs: [],
};

async function api(path, options = {}) {
  const resp = await fetch(path, options);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      if (body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch (_) {}
    throw new Error(detail);
  }
  return resp.json();
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function toast(msg, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

/* Navigation */
function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === viewName);
  });
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${viewName}`);
  });
  if (viewName === "dashboard") refreshDashboard();
  if (viewName === "review") refreshReviewQueue();
  if (viewName === "history") refreshHistory();
  if (viewName === "settings") loadSettingsForm();
}

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});

/* Health & Stats */
async function refreshHealthAndStats() {
  try {
    const [health, stats] = await Promise.all([api("/api/health"), api("/api/stats")]);
    const c = stats.counts;
    const activeCount = (c.queued || 0) + (c.processing || 0);

    document.getElementById("nav-active-count").textContent = activeCount;
    document.getElementById("nav-review-count").textContent = c.needs_review || 0;
    document.getElementById("nav-filed-count").textContent = c.filed || 0;

    document.getElementById("stat-active").textContent = activeCount;
    document.getElementById("stat-review").textContent = c.needs_review || 0;
    document.getElementById("stat-filed").textContent = c.filed || 0;
    document.getElementById("stat-failed").textContent = c.failed || 0;

    document.getElementById("dashboard-paths").textContent =
      `Watch: ${stats.watch_dir}  |  Output: ${stats.output_dir}`;

    const setDot = (id, status) => {
      const el = document.getElementById(id);
      el.className = `dot ${status}`;
    };
    setDot("dot-watcher", health.watcher_running ? "ok" : "warn");
    setDot("dot-ocr", health.ocr.ready ? "ok" : (health.ocr.tesseract_ok ? "warn" : "err"));
    setDot("dot-strata", health.strata.ok && health.strata.model_available ? "ok" : (health.strata.ok ? "warn" : "err"));
    document.getElementById("sidebar-strata-url").textContent = `Server: ${health.strata.base_url}`;
    document.getElementById("sidebar-model-name").textContent = `Model: ${health.strata.effective_model || "auto"}`;

    const warnings = [];
    if (!health.ocr.tesseract_ok) warnings.push("Tesseract OCR not found.");
    if (health.ocr.missing_languages && health.ocr.missing_languages.length) {
      warnings.push(`Missing Tesseract language pack(s): ${health.ocr.missing_languages.join(", ")}.`);
    }
    if (!health.strata.ok) {
      warnings.push(`Strata is unreachable at ${health.strata.base_url} (${health.strata.error || "check IP/port in Settings"}).`);
    } else if (!health.strata.model_available) {
      if (health.strata.configured_model) {
        warnings.push(`Configured model "${health.strata.configured_model}" not found on Strata.`);
      } else {
        warnings.push("Strata returned no available models from /v1/models.");
      }
    }

    const banner = document.getElementById("health-banner");
    if (warnings.length) {
      banner.textContent = "Environment notice: " + warnings.join(" ");
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  } catch (err) {
    console.error("Health refresh failed", err);
  }
}

/* Dashboard */
async function refreshDashboard() {
  try {
    const [docsData, eventsData] = await Promise.all([
      api("/api/documents?limit=25"),
      api("/api/events?limit=35"),
    ]);

    const tbody = document.getElementById("recent-docs-body");
    if (!docsData.documents.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">No documents processed yet.</td></tr>';
    } else {
      tbody.innerHTML = docsData.documents.map((d) => {
        const extracted = [d.doc_date, d.sender, d.subject].filter(Boolean).join(" · ") || "—";
        const conf = d.confidence ? `${Math.round(d.confidence * 100)}%` : "—";
        let actionBtn = "";
        if (d.status === "needs_review") {
          actionBtn = `<button class="btn btn-sm btn-primary" onclick="openInReview('${d.id}')">Review</button>`;
        } else if (d.status === "failed") {
          actionBtn = `<button class="btn btn-sm btn-secondary" onclick="retryDoc('${d.id}')">Retry</button>`;
        } else if (d.status === "filed") {
          actionBtn = `<button class="btn btn-sm btn-secondary" onclick="openPdfModal('${d.id}', '${escapeHtml(d.original_filename)}')">Preview</button>`;
        }
        return `
          <tr>
            <td><span class="pill pill-${escapeHtml(d.status)}">${escapeHtml(d.status.replace("_", " "))}</span></td>
            <td>${escapeHtml(d.original_filename)}</td>
            <td>${escapeHtml(extracted)}</td>
            <td>${conf}</td>
            <td>${actionBtn}</td>
          </tr>
        `;
      }).join("");
    }

    const evList = document.getElementById("event-list");
    if (!eventsData.events.length) {
      evList.innerHTML = '<li class="empty">No events yet.</li>';
    } else {
      evList.innerHTML = eventsData.events.map((e) => `
        <li class="event-${escapeHtml(e.level)}">
          <span class="event-time">${escapeHtml(e.created_at)}</span>
          ${escapeHtml(e.message)}
        </li>
      `).join("");
    }
  } catch (err) {
    console.error("Dashboard refresh failed", err);
  }
}

window.openInReview = async function (docId) {
  state.selectedReviewId = docId;
  switchView("review");
};

window.retryDoc = async function (docId) {
  try {
    await api(`/api/documents/${docId}/retry`, { method: "POST" });
    toast("Document re-queued for processing", "ok");
    refreshDashboard();
    refreshHealthAndStats();
  } catch (err) {
    toast(`Retry failed: ${err.message}`, "err");
  }
};

/* Upload & Dropzone */
async function uploadFiles(fileList) {
  for (const file of fileList) {
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      toast(`Skipped ${file.name}: only PDF files are supported.`, "err");
      continue;
    }
    const fd = new FormData();
    fd.append("file", file);
    try {
      await api("/api/documents/upload", { method: "POST", body: fd });
      toast(`Queued ${file.name}`, "ok");
    } catch (err) {
      toast(`Upload failed (${file.name}): ${err.message}`, "err");
    }
  }
  refreshHealthAndStats();
  refreshDashboard();
}

document.getElementById("file-upload-input").addEventListener("change", (e) => {
  if (e.target.files.length) {
    uploadFiles(e.target.files);
    e.target.value = "";
  }
});

const dropzone = document.getElementById("dropzone");
["dragenter", "dragover"].forEach((ev) => {
  dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
});
["dragleave", "drop"].forEach((ev) => {
  dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
  });
});
dropzone.addEventListener("drop", (e) => {
  if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
});

document.getElementById("btn-scan-now").addEventListener("click", async () => {
  try {
    const res = await api("/api/scan-now", { method: "POST" });
    toast(`Watch folder scanned — ${res.queued_count} new PDF(s) queued.`, "ok");
    refreshHealthAndStats();
    refreshDashboard();
  } catch (err) {
    toast(`Scan failed: ${err.message}`, "err");
  }
});

/* Review Queue */
async function ensureConfigLoaded() {
  if (!state.config) {
    state.config = await api("/api/config");
    populateCategorySelects(state.config.categories || []);
  }
}

function populateCategorySelects(categories) {
  const rfCat = document.getElementById("rf-category");
  const histCat = document.getElementById("history-category");
  const currentRf = rfCat.value;
  rfCat.innerHTML = categories.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  if (currentRf && categories.includes(currentRf)) rfCat.value = currentRf;

  const currentHist = histCat.value;
  histCat.innerHTML = '<option value="">All Categories</option>' +
    categories.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  histCat.value = currentHist;
}

async function refreshReviewQueue() {
  await ensureConfigLoaded();
  try {
    const data = await api("/api/documents?status=needs_review&limit=100");
    state.reviewDocs = data.documents;
    const listEl = document.getElementById("review-queue-items");

    if (!state.reviewDocs.length) {
      listEl.innerHTML = '<div class="empty">All caught up — no documents waiting for review.</div>';
      state.selectedReviewId = null;
      document.getElementById("review-workspace").classList.add("hidden");
      document.getElementById("review-empty-state").classList.remove("hidden");
      return;
    }

    if (!state.selectedReviewId || !state.reviewDocs.some((d) => d.id === state.selectedReviewId)) {
      state.selectedReviewId = state.reviewDocs[0].id;
    }

    listEl.innerHTML = state.reviewDocs.map((d) => `
      <div class="queue-item ${d.id === state.selectedReviewId ? "selected" : ""}" data-id="${d.id}">
        <div class="queue-item-title">${escapeHtml(d.original_filename)}</div>
        <div class="queue-item-sub">
          ${escapeHtml(d.sender || "Unknown sender")} · ${d.confidence ? Math.round(d.confidence * 100) + "%" : "—"}
        </div>
      </div>
    `).join("");

    listEl.querySelectorAll(".queue-item").forEach((el) => {
      el.addEventListener("click", () => selectReviewDoc(el.dataset.id));
    });

    await selectReviewDoc(state.selectedReviewId);
  } catch (err) {
    toast(`Failed to load review queue: ${err.message}`, "err");
  }
}

async function selectReviewDoc(docId) {
  state.selectedReviewId = docId;
  document.querySelectorAll(".queue-item").forEach((el) => {
    el.classList.toggle("selected", el.dataset.id === docId);
  });

  try {
    const doc = await api(`/api/documents/${docId}`);
    document.getElementById("review-empty-state").classList.add("hidden");
    document.getElementById("review-workspace").classList.remove("hidden");

    document.getElementById("review-doc-title").textContent = doc.original_filename;
    document.getElementById("review-doc-pages").textContent = `${doc.page_count || 0} page(s)`;
    document.getElementById("review-pdf-frame").src = `/api/documents/${doc.id}/pdf?t=${Date.now()}`;

    const reasonBox = document.getElementById("review-reason-box");
    const reasonText = doc.review_reasons || doc.error_message || "";
    if (reasonText) {
      reasonBox.textContent = `Held for review: ${reasonText}`;
      reasonBox.classList.remove("hidden");
    } else {
      reasonBox.classList.add("hidden");
    }

    const llmBox = document.getElementById("review-reasoning-box");
    if (doc.llm_reasoning) {
      llmBox.textContent = `LLM note (${Math.round((doc.confidence || 0) * 100)}%): ${doc.llm_reasoning}`;
      llmBox.classList.remove("hidden");
    } else {
      llmBox.classList.add("hidden");
    }

    document.getElementById("rf-date").value = doc.doc_date || "";
    document.getElementById("rf-sender").value = doc.sender || "";
    document.getElementById("rf-type").value = doc.document_type || "";
    document.getElementById("rf-subject").value = doc.subject || "";
    document.getElementById("rf-summary").value = doc.summary || "";
    document.getElementById("rf-ocr-text").textContent = doc.ocr_text || "(No OCR text)";

    const catSel = document.getElementById("rf-category");
    if (doc.category && Array.from(catSel.options).some((o) => o.value === doc.category)) {
      catSel.value = doc.category;
    } else if (catSel.options.length) {
      catSel.selectedIndex = catSel.options.length - 1;
    }

    document.getElementById("rf-dest-preview").textContent = doc.preview_dest_path || "—";
    updateLivePathPreview();
  } catch (err) {
    toast(`Could not load document: ${err.message}`, "err");
  }
}

let previewTimer = null;
function updateLivePathPreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    try {
      const res = await api("/api/preview-path", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doc_date: document.getElementById("rf-date").value,
          sender: document.getElementById("rf-sender").value,
          document_type: document.getElementById("rf-type").value,
          subject: document.getElementById("rf-subject").value,
          category: document.getElementById("rf-category").value,
        }),
      });
      document.getElementById("rf-dest-preview").textContent = res.destination_path;
    } catch (_) {}
  }, 160);
}

["rf-date", "rf-sender", "rf-type", "rf-subject", "rf-category"].forEach((id) => {
  document.getElementById(id).addEventListener("input", updateLivePathPreview);
  document.getElementById(id).addEventListener("change", updateLivePathPreview);
});

document.getElementById("review-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.selectedReviewId) return;
  const btn = document.getElementById("btn-approve-file");
  btn.disabled = true;
  try {
    const res = await api(`/api/documents/${state.selectedReviewId}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        doc_date: document.getElementById("rf-date").value,
        sender: document.getElementById("rf-sender").value,
        document_type: document.getElementById("rf-type").value,
        subject: document.getElementById("rf-subject").value,
        category: document.getElementById("rf-category").value,
        summary: document.getElementById("rf-summary").value,
      }),
    });
    toast(`Filed to ${res.document.filed_path}`, "ok");
    state.selectedReviewId = null;
    await refreshReviewQueue();
    refreshHealthAndStats();
  } catch (err) {
    toast(`Approval failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btn-rerun-llm").addEventListener("click", async () => {
  if (!state.selectedReviewId) return;
  const btn = document.getElementById("btn-rerun-llm");
  btn.disabled = true;
  btn.textContent = "Running LLM...";
  try {
    await api(`/api/documents/${state.selectedReviewId}/rerun-llm`, { method: "POST" });
    toast("LLM extraction refreshed", "ok");
    await selectReviewDoc(state.selectedReviewId);
  } catch (err) {
    toast(`LLM re-run failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Re-run LLM";
  }
});

document.getElementById("btn-dismiss-doc").addEventListener("click", async () => {
  if (!state.selectedReviewId) return;
  if (!confirm("Dismiss this document from the review queue? (Original watch-folder file will be kept.)")) return;
  try {
    await api(`/api/documents/${state.selectedReviewId}/dismiss`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delete_source: false }),
    });
    toast("Document dismissed", "info");
    state.selectedReviewId = null;
    await refreshReviewQueue();
    refreshHealthAndStats();
  } catch (err) {
    toast(`Dismiss failed: ${err.message}`, "err");
  }
});

document.getElementById("btn-refresh-review").addEventListener("click", refreshReviewQueue);

/* History / Archive */
async function refreshHistory() {
  await ensureConfigLoaded();
  const q = document.getElementById("history-search").value.trim();
  const cat = document.getElementById("history-category").value;
  const status = document.getElementById("history-status").value;
  const params = new URLSearchParams({ limit: "200" });
  if (q) params.set("search", q);
  if (cat) params.set("category", cat);
  if (status) params.set("status", status);

  try {
    const data = await api(`/api/documents?${params.toString()}`);
    const tbody = document.getElementById("history-body");
    if (!data.documents.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty">No matching documents.</td></tr>';
      return;
    }
    tbody.innerHTML = data.documents.map((d) => `
      <tr>
        <td>${escapeHtml(d.doc_date || "—")}</td>
        <td>${escapeHtml(d.category || "—")}</td>
        <td>
          <strong>${escapeHtml(d.sender || d.original_filename)}</strong><br/>
          <span class="muted">${escapeHtml(d.subject || "")}</span>
        </td>
        <td class="path-cell">${escapeHtml(d.filed_path || d.source_path || "—")}</td>
        <td><span class="pill pill-${escapeHtml(d.status)}">${escapeHtml(d.status.replace("_", " "))}</span></td>
        <td>
          <button class="btn btn-sm btn-secondary" onclick="openPdfModal('${d.id}', '${escapeHtml(d.original_filename)}')">Preview</button>
        </td>
      </tr>
    `).join("");
  } catch (err) {
    toast(`Search failed: ${err.message}`, "err");
  }
}

document.getElementById("btn-history-search").addEventListener("click", refreshHistory);
document.getElementById("history-search").addEventListener("keydown", (e) => {
  if (e.key === "Enter") refreshHistory();
});
document.getElementById("history-category").addEventListener("change", refreshHistory);
document.getElementById("history-status").addEventListener("change", refreshHistory);

/* PDF Modal */
window.openPdfModal = function (docId, title) {
  document.getElementById("modal-title").textContent = title || "Document Preview";
  document.getElementById("modal-pdf-frame").src = `/api/documents/${docId}/pdf?t=${Date.now()}`;
  document.getElementById("pdf-modal").classList.remove("hidden");
};

function closePdfModal() {
  document.getElementById("pdf-modal").classList.add("hidden");
  document.getElementById("modal-pdf-frame").src = "about:blank";
}
document.getElementById("pdf-modal-close").addEventListener("click", closePdfModal);
document.getElementById("modal-close-btn").addEventListener("click", closePdfModal);

/* Settings */
async function loadSettingsForm() {
  try {
    const cfg = await api("/api/config");
    state.config = cfg;
    populateCategorySelects(cfg.categories || []);

    document.getElementById("cfg-watch-dir").value = cfg.watch_dir;
    document.getElementById("cfg-output-dir").value = cfg.output_dir;
    document.getElementById("cfg-folder-template").value = cfg.folder_template;
    document.getElementById("cfg-filename-template").value = cfg.filename_template;
    document.getElementById("cfg-categories").value = (cfg.categories || []).join("\n");
    document.getElementById("cfg-delete-original").checked = !!cfg.delete_original_after_filing;
    document.getElementById("cfg-auto-watch").checked = !!cfg.auto_watch;

    document.getElementById("cfg-strata-host").value = cfg.strata_host || "127.0.0.1";
    document.getElementById("cfg-strata-port").value = cfg.strata_port || 8080;
    document.getElementById("cfg-strata-api-key").value = cfg.strata_api_key || "";
    document.getElementById("cfg-strata-model").value = cfg.strata_model || "";
    document.getElementById("cfg-confidence").value = cfg.confidence_threshold;
    document.getElementById("cfg-ocr-languages").value = cfg.ocr_languages;
    document.getElementById("cfg-strata-timeout").value = cfg.strata_timeout_seconds;
    document.getElementById("cfg-ocr-deskew").checked = !!cfg.ocr_deskew;
    document.getElementById("cfg-ocr-rotate").checked = !!cfg.ocr_rotate_pages;
    document.getElementById("cfg-ocr-skip-text").checked = !!cfg.ocr_skip_text;
  } catch (err) {
    toast(`Failed to load settings: ${err.message}`, "err");
  }
}

document.getElementById("btn-test-strata").addEventListener("click", async () => {
  const host = document.getElementById("cfg-strata-host").value.trim();
  const port = document.getElementById("cfg-strata-port").value.trim();
  const apiKey = document.getElementById("cfg-strata-api-key").value.trim();
  const out = document.getElementById("strata-test-result");
  out.textContent = "Testing Strata connection...";
  try {
    const params = new URLSearchParams();
    if (host) params.set("host", host);
    if (port) params.set("port", port);
    if (apiKey) params.set("api_key", apiKey);
    const res = await api(`/api/strata/test?${params.toString()}`);
    if (res.ok) {
      out.textContent = `Connected to ${res.base_url}! Found ${res.models.length} model(s): ${res.models.join(", ") || "none"}`;
      const dl = document.getElementById("strata-model-list");
      dl.innerHTML = res.models.map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
      const modelInput = document.getElementById("cfg-strata-model");
      if (!modelInput.value.trim() && res.models.length === 1) {
        modelInput.value = res.models[0];
      }
    } else {
      out.textContent = `Connection failed (${res.base_url}): ${res.error}`;
    }
  } catch (err) {
    out.textContent = `Error: ${err.message}`;
  }
});

document.getElementById("settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const statusEl = document.getElementById("settings-save-status");
  const categories = document.getElementById("cfg-categories").value
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);

  const updated = {
    ...(state.config || {}),
    watch_dir: document.getElementById("cfg-watch-dir").value.trim(),
    output_dir: document.getElementById("cfg-output-dir").value.trim(),
    folder_template: document.getElementById("cfg-folder-template").value.trim(),
    filename_template: document.getElementById("cfg-filename-template").value.trim(),
    categories: categories.length ? categories : ["Misc"],
    delete_original_after_filing: document.getElementById("cfg-delete-original").checked,
    auto_watch: document.getElementById("cfg-auto-watch").checked,
    strata_host: document.getElementById("cfg-strata-host").value.trim() || "127.0.0.1",
    strata_port: parseInt(document.getElementById("cfg-strata-port").value, 10) || 8080,
    strata_api_key: document.getElementById("cfg-strata-api-key").value.trim(),
    strata_model: document.getElementById("cfg-strata-model").value.trim(),
    confidence_threshold: parseFloat(document.getElementById("cfg-confidence").value),
    ocr_languages: document.getElementById("cfg-ocr-languages").value.trim(),
    strata_timeout_seconds: parseInt(document.getElementById("cfg-strata-timeout").value, 10),
    ocr_deskew: document.getElementById("cfg-ocr-deskew").checked,
    ocr_rotate_pages: document.getElementById("cfg-ocr-rotate").checked,
    ocr_skip_text: document.getElementById("cfg-ocr-skip-text").checked,
  };

  try {
    const saved = await api("/api/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updated),
    });
    state.config = saved;
    populateCategorySelects(saved.categories);
    statusEl.textContent = "Saved!";
    toast("Settings saved and applied", "ok");
    refreshHealthAndStats();
    setTimeout(() => { statusEl.textContent = ""; }, 2500);
  } catch (err) {
    toast(`Failed to save settings: ${err.message}`, "err");
  }
});

/* Initial load & light polling */
(async function init() {
  await ensureConfigLoaded();
  await refreshHealthAndStats();
  await refreshDashboard();
  setInterval(() => {
    refreshHealthAndStats();
    if (state.activeView === "dashboard") refreshDashboard();
  }, 3500);
})();
