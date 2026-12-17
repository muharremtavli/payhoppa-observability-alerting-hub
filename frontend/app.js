const STORAGE_KEY = "payhoppa_observability_api_url";

const apiUrlInput = document.getElementById("apiUrlInput");
const connectBtn = document.getElementById("connectBtn");
const refreshBtn = document.getElementById("refreshBtn");
const statusMessage = document.getElementById("statusMessage");
const connectionDot = document.getElementById("connectionDot");

const kpiTotalServices = document.getElementById("kpiTotalServices");
const kpiHealthy = document.getElementById("kpiHealthy");
const kpiOpenIncidents = document.getElementById("kpiOpenIncidents");
const kpiAvgLatency = document.getElementById("kpiAvgLatency");

const serviceSelect = document.getElementById("serviceSelect");
const simHealthyBtn = document.getElementById("simHealthyBtn");
const simWarningBtn = document.getElementById("simWarningBtn");
const simCriticalBtn = document.getElementById("simCriticalBtn");

const serviceMatrix = document.getElementById("serviceMatrix");
const incidentsTableBody = document.getElementById("incidentsTableBody");

function getApiUrl() {
  return apiUrlInput.value.trim().replace(/\/+$/, "");
}

function setStatus(text, isError = false) {
  statusMessage.textContent = text;
  statusMessage.style.color = isError ? "#991b1b" : "#526358";
  connectionDot.style.background = isError ? "#f87171" : "#4ade80";
}

function formatDate(isoStr) {
  if (!isoStr) return "-";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleString("tr-TR");
}

async function apiRequest(path, options = {}) {
  const baseUrl = getApiUrl();
  if (!baseUrl) {
    throw new Error("Lütfen geçerli bir Lambda Function URL girin.");
  }
  const response = await fetch(`${baseUrl}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || `HTTP ${response.status}`);
  }
  return data;
}

function renderOverview(data) {
  const summary = data.summary || {};
  kpiTotalServices.textContent = summary.total_services ?? 7;
  kpiHealthy.textContent = summary.healthy_count ?? 0;
  kpiOpenIncidents.textContent = summary.open_incidents ?? 0;
  kpiAvgLatency.textContent = `${summary.avg_latency_ms ?? 0} ms`;

  const services = data.services || [];
  if (!services.length) {
    serviceMatrix.innerHTML = `<div class="empty-state">Servis verisi bulunamadı.</div>`;
    return;
  }

  serviceMatrix.innerHTML = services
    .map(
      (svc) => `
      <div class="service-card">
        <div class="service-card-top">
          <span class="service-name">${svc.service}</span>
          <span class="badge badge-${svc.status}">${svc.status}</span>
        </div>
        <div class="service-metrics">
          <div>
            <span>Gecikme</span>
            <strong>${svc.latency_ms} ms</strong>
          </div>
          <div>
            <span>Hata Oranı</span>
            <strong>%${svc.error_rate}</strong>
          </div>
          <div>
            <span>İstek</span>
            <strong>${svc.requests_count}</strong>
          </div>
        </div>
        <div style="font-size: 0.74rem; color: #526358;">
          Son güncelleme: ${svc.has_data ? formatDate(svc.last_seen) : "Henüz veri yok"}
        </div>
      </div>
    `
    )
    .join("");
}

function renderIncidents(data) {
  const incidents = data.incidents || [];
  if (!incidents.length) {
    incidentsTableBody.innerHTML = `
      <tr>
        <td colspan="8" class="empty-state">Henüz olay kaydı bulunmuyor.</td>
      </tr>
    `;
    return;
  }

  incidentsTableBody.innerHTML = incidents
    .map((inc) => {
      const isResolved = inc.status === "RESOLVED";
      const isAck = inc.status === "ACKNOWLEDGED";
      return `
        <tr>
          <td><code>${inc.incident_id}</code></td>
          <td><strong>${inc.service}</strong></td>
          <td><span class="badge badge-${inc.severity}">${inc.severity}</span></td>
          <td><span class="badge badge-${inc.status}">${inc.status}</span></td>
          <td>${inc.reason || "-"}</td>
          <td>${inc.note || "-"}</td>
          <td>${formatDate(inc.created_at)}</td>
          <td>
            <div class="actions-cell">
              <button
                class="btn btn-warning btn-sm"
                onclick="updateIncidentStatus('${inc.incident_id}', 'ACKNOWLEDGED')"
                ${isAck || isResolved ? "disabled" : ""}
              >
                Üstlen
              </button>
              <button
                class="btn btn-healthy btn-sm"
                onclick="updateIncidentStatus('${inc.incident_id}', 'RESOLVED')"
                ${isResolved ? "disabled" : ""}
              >
                Çözüldü
              </button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function refreshDashboard() {
  try {
    setStatus("Veriler yenileniyor...");
    const [overview, incidents] = await Promise.all([
      apiRequest("/overview"),
      apiRequest("/incidents"),
    ]);
    renderOverview(overview);
    renderIncidents(incidents);
    setStatus(`Bağlı • Son güncelleme: ${new Date().toLocaleTimeString("tr-TR")}`);
  } catch (err) {
    setStatus(`Bağlantı hatası: ${err.message}`, true);
  }
}

async function sendSimulatedTelemetry(latencyMs, errorRate, statusLabel) {
  const service = serviceSelect.value;
  try {
    setStatus(`${service} için ${statusLabel} telemetrisi gönderiliyor...`);
    const res = await apiRequest("/telemetry", {
      method: "POST",
      body: JSON.stringify({
        service,
        latency_ms: latencyMs,
        error_rate: errorRate,
        requests_count: Math.floor(Math.random() * 400) + 100,
        status: statusLabel,
      }),
    });
    const incNote = res.incident ? ` (Olay açıldı: ${res.incident.incident_id})` : "";
    setStatus(`${service} -> ${res.severity}${incNote}`);
    await refreshDashboard();
  } catch (err) {
    setStatus(`Telemetri hatası: ${err.message}`, true);
  }
}

window.updateIncidentStatus = async function updateIncidentStatus(incidentId, status) {
  const defaultNote =
    status === "ACKNOWLEDGED"
      ? "Nöbetçi mühendis tarafından üstlenildi"
      : "Kök neden giderildi ve servis stabilize edildi";
  const note = window.prompt(`${incidentId} için not girin:`, defaultNote);
  if (note === null) return;

  try {
    setStatus(`${incidentId} durumu ${status} olarak güncelleniyor...`);
    await apiRequest(`/incidents/${incidentId}/status`, {
      method: "POST",
      body: JSON.stringify({ status, note }),
    });
    await refreshDashboard();
  } catch (err) {
    setStatus(`Güncelleme hatası: ${err.message}`, true);
  }
};

connectBtn.addEventListener("click", () => {
  const url = getApiUrl();
  if (!url) {
    setStatus("Lütfen geçerli bir API URL girin.", true);
    return;
  }
  localStorage.setItem(STORAGE_KEY, url);
  refreshDashboard();
});

refreshBtn.addEventListener("click", refreshDashboard);

simHealthyBtn.addEventListener("click", () =>
  sendSimulatedTelemetry(120, 0.2, "HEALTHY")
);
simWarningBtn.addEventListener("click", () =>
  sendSimulatedTelemetry(950, 2.5, "WARNING")
);
simCriticalBtn.addEventListener("click", () =>
  sendSimulatedTelemetry(2200, 12.0, "CRITICAL")
);

window.addEventListener("DOMContentLoaded", () => {
  const savedUrl = localStorage.getItem(STORAGE_KEY);
  if (savedUrl) {
    apiUrlInput.value = savedUrl;
    refreshDashboard();
  }
});
