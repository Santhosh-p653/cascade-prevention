/**
 * Timeout Cascade & Circuit Breaker Console
 * Vanilla JS Application Controller
 */

// State
let cooldownTimer = null;
let cooldownRemaining = 0;
let isSimulating = false;
const recentResponses = [];

function getApiBase() {
  const input = document.getElementById('api-base-input');
  if (input && input.value.trim()) {
    return input.value.trim().replace(/\/+$/, '');
  }
  return 'http://localhost:8000';
}

// UI Elements
const el = {
  connectionStatus: document.getElementById('connection-status'),
  connectionText: document.getElementById('connection-text'),
  offlineBanner: document.getElementById('offline-banner'),
  offlineUrl: document.getElementById('offline-url'),

  breakerBanner: document.getElementById('breaker-banner'),
  breakerTitle: document.getElementById('breaker-title'),
  breakerFailures: document.getElementById('breaker-failures'),
  cooldownContainer: document.getElementById('cooldown-container'),
  cooldownCountdown: document.getElementById('cooldown-countdown'),

  simSpinner: document.getElementById('sim-spinner'),
  simButtons: document.querySelectorAll('.btn-group .btn'),

  cardTotalRequests: document.getElementById('card-total-requests'),
  valTotalRequests: document.getElementById('val-total-requests'),
  cardAvgLatency: document.getElementById('card-avg-latency'),
  valAvgLatency: document.getElementById('val-avg-latency'),
  cardFailedResponses: document.getElementById('card-failed-responses'),
  valFailedResponses: document.getElementById('val-failed-responses'),
  cardErrorRate: document.getElementById('card-error-rate'),
  valErrorRate: document.getElementById('val-error-rate'),

  dispatchLog: document.getElementById('dispatch-log'),
  incidentsTableBody: document.getElementById('incidents-table-body'),

  diagnosticsCard: document.getElementById('diagnostics-card'),
  diagTitle: document.getElementById('diag-title'),
  diagHypothesis: document.getElementById('diag-hypothesis'),
  diagMitigation: document.getElementById('diag-mitigation'),
  diagPayload: document.getElementById('diag-payload'),
};

// Set Connection Status Badge
function setConnectionState(state) {
  if (state === 'connected') {
    el.connectionStatus.className = 'status-badge connected';
    el.connectionText.textContent = 'Connected';
    el.offlineBanner.classList.add('hidden');
  } else if (state === 'offline') {
    el.connectionStatus.className = 'status-badge offline';
    el.connectionText.textContent = 'Offline';
    el.offlineUrl.textContent = getApiBase();
    el.offlineBanner.classList.remove('hidden');
  } else {
    el.connectionStatus.className = 'status-badge connecting';
    el.connectionText.textContent = 'Connecting...';
  }
}

// Update Circuit Breaker Display
function updateCircuitBreaker(circuit) {
  const state = circuit.state || 'CLOSED';
  const threshold = circuit.threshold || 3;
  const failureCount = circuit.failure_count || 0;

  el.breakerFailures.textContent = `${failureCount} / ${threshold}`;

  el.breakerBanner.classList.remove('state-closed', 'state-half-open', 'state-open');

  if (state === 'CLOSED') {
    el.breakerBanner.classList.add('state-closed');
    el.breakerTitle.textContent = 'CLOSED (Passing Traffic)';
    stopCooldownTimer();
  } else if (state === 'HALF_OPEN') {
    el.breakerBanner.classList.add('state-half-open');
    el.breakerTitle.textContent = 'HALF-OPEN (Canary Probe Mode)';
    stopCooldownTimer();
  } else if (state === 'OPEN') {
    el.breakerBanner.classList.add('state-open');
    el.breakerTitle.textContent = 'OPEN (Fast Failing / Fallback Active)';

    if (circuit.opened_at) {
      const cooldownSec = circuit.cooldown_seconds || 3.0;
      const elapsed = Date.now() / 1000 - circuit.opened_at;
      const remaining = Math.max(0, cooldownSec - elapsed);
      startCooldownTimer(remaining);
    }
  }
}

function startCooldownTimer(seconds) {
  cooldownRemaining = seconds;
  el.cooldownContainer.classList.remove('hidden');
  el.cooldownCountdown.textContent = `${cooldownRemaining.toFixed(1)}s remaining`;

  if (cooldownTimer) clearInterval(cooldownTimer);
  cooldownTimer = setInterval(() => {
    cooldownRemaining = Math.max(0, cooldownRemaining - 0.1);
    el.cooldownCountdown.textContent = `${cooldownRemaining.toFixed(1)}s remaining`;
    if (cooldownRemaining <= 0) {
      clearInterval(cooldownTimer);
      cooldownTimer = null;
    }
  }, 100);
}

function stopCooldownTimer() {
  if (cooldownTimer) {
    clearInterval(cooldownTimer);
    cooldownTimer = null;
  }
  cooldownRemaining = 0;
  el.cooldownContainer.classList.add('hidden');
}

// Update Metrics Display
function updateMetrics(metrics) {
  const total = metrics.total_requests || 0;
  const avgLatency = metrics.avg_latency_ms || 0;
  const failed = metrics.error_count || 0;
  const errorRate = metrics.error_rate || 0;

  el.valTotalRequests.textContent = total;
  el.valAvgLatency.textContent = `${avgLatency} ms`;
  el.valFailedResponses.textContent = failed;
  el.valErrorRate.textContent = `${errorRate}%`;

  if (avgLatency > 300) {
    el.cardAvgLatency.classList.add('warn');
  } else {
    el.cardAvgLatency.classList.remove('warn');
  }

  if (errorRate > 20) {
    el.cardErrorRate.classList.add('warn');
  } else {
    el.cardErrorRate.classList.remove('warn');
  }
}

// Update Incidents Table
function updateIncidents(incidents) {
  if (!incidents || incidents.length === 0) {
    el.incidentsTableBody.innerHTML = `
      <tr>
        <td colspan="5" class="table-empty">No incidents detected. System healthy.</td>
      </tr>
    `;
    return;
  }

  el.incidentsTableBody.innerHTML = incidents.map(inc => `
    <tr>
      <td><span class="table-code">${escapeHtml(inc.incident_id)}</span></td>
      <td>${escapeHtml(inc.service_name)}</td>
      <td>${escapeHtml(inc.reason)}</td>
      <td>${escapeHtml(String(inc.metric_value))}</td>
      <td>
        <button class="btn-action" onclick="inspectIncident('${escapeHtml(inc.incident_id)}')">Diagnose</button>
      </td>
    </tr>
  `).join('');
}

// Render Recent Response Feed
function renderDispatchLog() {
  if (recentResponses.length === 0) {
    el.dispatchLog.innerHTML = `
      <div class="empty-feed">No requests dispatched yet. Click a simulation button above to generate traffic.</div>
    `;
    return;
  }

  el.dispatchLog.innerHTML = recentResponses.map(r => `
    <div class="feed-item ${r.status_code >= 500 ? 'error' : 'success'}">
      <div class="feed-mode">${escapeHtml(r.mode)}</div>
      <div>Status: <strong>${r.status_code}</strong></div>
      <div>Latency: ${Math.round(r.duration_ms)}ms</div>
      ${r.fallback ? '<div class="feed-fallback">Fallback Active</div>' : ''}
    </div>
  `).join('');
}

// Poll Backend Data
async function fetchData() {
  const apiBase = getApiBase();

  try {
    const [mRes, cRes, iRes] = await Promise.all([
      fetch(`${apiBase}/metrics`),
      fetch(`${apiBase}/circuit-breaker`),
      fetch(`${apiBase}/incidents`),
    ]);

    if (!mRes.ok || !cRes.ok || !iRes.ok) {
      throw new Error(`HTTP Error during fetch`);
    }

    const [metrics, circuit, incidents] = await Promise.all([
      mRes.json(),
      cRes.json(),
      iRes.json(),
    ]);

    setConnectionState('connected');
    updateMetrics(metrics);
    updateCircuitBreaker(circuit);
    updateIncidents(incidents);
  } catch (err) {
    setConnectionState('offline');
  }
}

// Trigger Failure Simulation
async function triggerSimulation(mode) {
  if (isSimulating) return;

  const apiBase = getApiBase();
  isSimulating = true;
  el.simSpinner.classList.remove('hidden');
  el.simButtons.forEach(btn => btn.disabled = true);

  try {
    const res = await fetch(`${apiBase}/simulate?mode=${encodeURIComponent(mode)}`, {
      method: 'POST'
    });
    const data = await res.json();

    recentResponses.unshift({
      id: Date.now(),
      mode: mode.toUpperCase(),
      status_code: data.status_code,
      duration_ms: data.duration_ms,
      fallback: Boolean(data.data?.circuit_open)
    });

    if (recentResponses.length > 8) {
      recentResponses.pop();
    }

    renderDispatchLog();
    await fetchData();
  } catch (err) {
    console.error('Simulation error:', err);
    recentResponses.unshift({
      id: Date.now(),
      mode: mode.toUpperCase(),
      status_code: 0,
      duration_ms: 0,
      fallback: false
    });
    renderDispatchLog();
  } finally {
    isSimulating = false;
    el.simSpinner.classList.add('hidden');
    el.simButtons.forEach(btn => btn.disabled = false);
  }
}

// Diagnose Incident
async function inspectIncident(incidentId) {
  const apiBase = getApiBase();

  try {
    const res = await fetch(`${apiBase}/diagnostics/${encodeURIComponent(incidentId)}`, {
      method: 'POST'
    });

    if (!res.ok) {
      alert(`Could not diagnose incident ${incidentId}`);
      return;
    }

    const data = await res.json();
    el.diagTitle.textContent = `Diagnostic Report: ${data.incident_id}`;
    el.diagHypothesis.textContent = data.root_cause_hypothesis || 'N/A';
    el.diagMitigation.textContent = data.suggested_mitigation || 'N/A';
    el.diagPayload.textContent = JSON.stringify(data.prompt_payload || data, null, 2);

    el.diagnosticsCard.classList.remove('hidden');
    el.diagnosticsCard.scrollIntoView({ behavior: 'smooth' });
  } catch (err) {
    console.error('Diagnostic error:', err);
    alert(`Failed to contact diagnostics engine: ${err.message}`);
  }
}

function closeDiagnostics() {
  el.diagnosticsCard.classList.add('hidden');
}

// Utility: Escape HTML
function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

// Initialize on page load
window.addEventListener('DOMContentLoaded', () => {
  // Check if opened from same origin or custom port
  if (window.location.protocol.startsWith('http') && window.location.port === '8000') {
    document.getElementById('api-base-input').value = window.location.origin;
  }

  fetchData();
  setInterval(fetchData, 1500);

  // If user changes API base input, trigger immediate fetch
  const apiInput = document.getElementById('api-base-input');
  if (apiInput) {
    apiInput.addEventListener('change', () => {
      fetchData();
    });
  }
});
