import { api } from "../api.js?v=20261216_lite";
import { $, setStatus } from "../ui-core.js?v=20261216_lite";

const RESOURCE_POLL_INTERVAL_MS = 5000;
const RESOURCE_HISTORY_LIMIT = 60;
const SVG_NAMESPACE = "http://www.w3.org/2000/svg";

const gpuHistory = new Map();
let resourcePollTimer = null;
let resourcePollEpoch = 0;
let resourceControlVersion = null;
const unloadingRuntimes = new Set();
let latestTopology = null;

function textCell(value) {
  const cell = document.createElement("td");
  cell.textContent = value == null ? "" : String(value);
  return cell;
}

function pill(text, tone = "") {
  const item = document.createElement("span");
  item.className = `pill ${tone}`.trim();
  item.textContent = text;
  return item;
}

function numberOrNull(value) {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function clampPercent(value) {
  return Math.max(0, Math.min(100, value));
}

function isResourcesTabSelected() {
  const section = document.querySelector('[data-nav-section="resources"]');
  return Boolean(section && section.style.display !== "none");
}

function pollingAllowed() {
  return isResourcesTabSelected() && !document.hidden;
}

function setChartStatus(message) {
  const status = $("resourceGpuChartStatus");
  if (status) status.textContent = message;
}

function recordGpuSamples(topology) {
  const sampledAt = Date.now();
  const visibleDevices = new Set();
  for (const device of topology.devices || []) {
    visibleDevices.add(device.device_id);
    const telemetry = device.telemetry || {};
    const usedMemory = numberOrNull(telemetry.used_memory_mib);
    const totalMemory = numberOrNull(telemetry.total_memory_mib);
    const memoryPercent = usedMemory != null && totalMemory > 0
      ? clampPercent((usedMemory / totalMemory) * 100)
      : null;
    const utilization = numberOrNull(telemetry.utilization_percent);
    const samples = gpuHistory.get(device.device_id) || [];
    samples.push({
      sampledAt,
      memoryPercent,
      utilizationPercent: utilization == null ? null : clampPercent(utilization),
    });
    if (samples.length > RESOURCE_HISTORY_LIMIT) {
      samples.splice(0, samples.length - RESOURCE_HISTORY_LIMIT);
    }
    gpuHistory.set(device.device_id, samples);
  }

  for (const deviceId of gpuHistory.keys()) {
    if (!visibleDevices.has(deviceId)) gpuHistory.delete(deviceId);
  }
}

function svgNode(name, attributes = {}) {
  const node = document.createElementNS(SVG_NAMESPACE, name);
  for (const [key, value] of Object.entries(attributes)) {
    node.setAttribute(key, String(value));
  }
  return node;
}

function seriesPath(samples, field, width, height, padding) {
  const usableWidth = width - (padding * 2);
  const usableHeight = height - (padding * 2);
  const denominator = Math.max(samples.length - 1, 1);
  let path = "";
  let drawing = false;
  samples.forEach((sample, index) => {
    const value = sample[field];
    if (value == null) {
      drawing = false;
      return;
    }
    const x = padding + ((index / denominator) * usableWidth);
    const y = padding + (((100 - value) / 100) * usableHeight);
    path += drawing
      ? ` L${x.toFixed(1)} ${y.toFixed(1)}`
      : `M${x.toFixed(1)} ${y.toFixed(1)} l0.01 0`;
    drawing = true;
  });
  return path;
}

function latestValue(samples, field) {
  for (let index = samples.length - 1; index >= 0; index -= 1) {
    if (samples[index][field] != null) return samples[index][field];
  }
  return null;
}

function renderGpuCharts(topology) {
  const root = $("resourceGpuCharts");
  if (!root) return;
  root.replaceChildren();

  const devices = topology.devices || [];
  if (!devices.length) {
    const empty = document.createElement("div");
    empty.className = "muted";
    empty.textContent = "No accelerator telemetry is available.";
    root.appendChild(empty);
    return;
  }

  for (const device of devices) {
    const samples = gpuHistory.get(device.device_id) || [];
    const latestMemory = latestValue(samples, "memoryPercent");
    const latestUtilization = latestValue(samples, "utilizationPercent");
    const panel = document.createElement("div");
    panel.className = "gpu-chart-panel";

    const header = document.createElement("div");
    header.className = "gpu-chart-header";
    const name = document.createElement("strong");
    name.textContent = device.name || device.device_id;
    const values = document.createElement("span");
    values.className = "muted mono";
    values.textContent = `VRAM ${latestMemory == null ? "?" : latestMemory.toFixed(1)}% · activity ${latestUtilization == null ? "?" : latestUtilization.toFixed(1)}%`;
    header.append(name, values);
    panel.appendChild(header);

    const width = 520;
    const height = 150;
    const padding = 18;
    const chart = svgNode("svg", {
      class: "gpu-chart",
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": `${device.name || device.device_id} VRAM usage and activity history`,
      preserveAspectRatio: "none",
    });
    for (const percent of [0, 50, 100]) {
      const y = padding + (((100 - percent) / 100) * (height - (padding * 2)));
      chart.appendChild(svgNode("line", {
        class: "gpu-chart-grid-line",
        x1: padding,
        x2: width - padding,
        y1: y,
        y2: y,
      }));
    }
    chart.appendChild(svgNode("path", {
      class: "gpu-chart-series gpu-chart-memory",
      d: seriesPath(samples, "memoryPercent", width, height, padding),
    }));
    chart.appendChild(svgNode("path", {
      class: "gpu-chart-series gpu-chart-activity",
      d: seriesPath(samples, "utilizationPercent", width, height, padding),
    }));
    panel.appendChild(chart);
    root.appendChild(panel);
  }
}

function renderDevices(topology) {
  const root = $("resourceDeviceGrid");
  if (!root) return;
  root.replaceChildren();
  for (const device of topology.devices || []) {
    const card = document.createElement("div");
    card.className = "card";
    const heading = document.createElement("h3");
    heading.textContent = `${device.name} · ${device.device_id}`;
    card.appendChild(heading);
    const telemetry = device.telemetry || {};
    const allocation = device.allocation || {};
    card.appendChild(pill(`state: ${device.administrative_state}`, device.administrative_state === "online" ? "ok" : "warn"));
    card.appendChild(pill(`telemetry: ${telemetry.telemetry_confidence || "unknown"}`));
    card.appendChild(pill(`used: ${telemetry.used_memory_mib ?? "?"} MiB`));
    card.appendChild(pill(`free: ${telemetry.free_memory_mib ?? "?"} MiB`));
    card.appendChild(pill(`reserved: ${allocation.reserved_memory_mib || 0} MiB`, allocation.exclusive ? "warn" : ""));
    const processes = device.processes || [];
    const tableWrap = document.createElement("div");
    tableWrap.className = "table-wrap";
    const table = document.createElement("table");
    const caption = document.createElement("caption");
    caption.textContent = "GPU compute processes";
    const head = document.createElement("thead");
    const headings = document.createElement("tr");
    for (const label of ["Process / model", "PID", "VRAM", "Action"]) {
      const th = document.createElement("th");
      th.textContent = label;
      th.scope = "col";
      headings.appendChild(th);
    }
    head.appendChild(headings);
    const body = document.createElement("tbody");
    const byId = new Map((topology.runtimes || []).map((runtime) => [runtime.runtime_id, runtime]));
    for (const process of [...processes].sort((a, b) => (b.used_memory_mib ?? -1) - (a.used_memory_mib ?? -1))) {
      const tr = document.createElement("tr");
      const identity = textCell(process.model_identity || process.process_name || "Unknown process");
      const details = document.createElement("div");
      details.className = "muted mono";
      details.textContent = [process.model_identity ? process.process_name : null, process.unit_name].filter(Boolean).join(" · ");
      identity.appendChild(details);
      tr.append(identity, textCell(process.pid), textCell(process.used_memory_mib == null ? "Unavailable" : `${process.used_memory_mib} MiB`));
      const runtime = byId.get(process.runtime_id);
      const action = textCell("");
      if (runtime) action.appendChild(unloadControl(runtime));
      else {
        action.textContent = "Not managed";
        action.className = "muted";
        action.title = "This process is not associated with a registered runtime. Use its owning app to release GPU memory.";
      }
      tr.appendChild(action);
      body.appendChild(tr);
    }
    table.append(caption, head, body);
    tableWrap.appendChild(table);
    if (processes.length) card.appendChild(tableWrap);
    const note = document.createElement("p");
    note.className = "muted";
    const processStatus = telemetry.process_telemetry_status || "unavailable";
    if (processStatus === "stale") {
      note.textContent = "Process list is stale; waiting for fresh GPU telemetry.";
    } else if (processStatus === "unavailable") {
      note.textContent = "GPU process reporting is unavailable. Registered runtimes are listed below.";
      note.title = telemetry.process_telemetry_error || "";
    } else if (processStatus === "partial") {
      note.textContent = "The driver reports these processes but does not expose their individual VRAM usage (common on WSL). Per-GPU process placement may also be approximate.";
    } else {
      const accounted = processes.reduce((sum, process) => sum + (numberOrNull(process.used_memory_mib) || 0), 0);
      const used = numberOrNull(telemetry.used_memory_mib);
      note.textContent = processes.length ? `${accounted} MiB reported for compute processes.` : "No GPU compute processes reported.";
      if (used != null) note.textContent += ` ${Math.max(0, used - accounted)} MiB is not attributed to compute processes (display, driver, or other use).`;
    }
    card.appendChild(note);
    const runtimes = document.createElement("div");
    runtimes.className = "muted mono";
    runtimes.style.marginTop = "10px";
    runtimes.style.whiteSpace = "pre-line";
    const residents = (device.runtimes || []).filter((row) => row.observed_state !== "stopped");
    runtimes.textContent = residents.length
      ? residents.map((row) => `${row.runtime_id}: ${row.observed_state}${row.model_identity ? ` · ${row.model_identity}` : ""}`).join("\n")
      : "No registered resident runtimes.";
    card.appendChild(runtimes);
    root.appendChild(card);
  }
}

function applyTopology(topology, { recordHistory = false } = {}) {
  latestTopology = topology;
  const host = topology.host_memory || {};
  $("resourceTelemetryPill").textContent = `telemetry: ${topology.telemetry_confidence || "unknown"}`;
  $("resourceHostMemory").textContent = `RAM available ${host.available_mib ?? "?"} MiB · swap used ${host.swap_used_mib ?? "?"} MiB`;
  renderDevices(topology);
  renderRuntimes(topology.runtimes || []);
  if (recordHistory) recordGpuSamples(topology);
  renderGpuCharts(topology);
  if (recordHistory) {
    setChartStatus(`Live · every 5 seconds · ${new Date().toLocaleTimeString()}`);
  }
}

function renderRequests(rows) {
  const body = $("resourceRequestsBody");
  if (!body) return;
  body.replaceChildren();
  for (const request of rows || []) {
    const tr = document.createElement("tr");
    tr.appendChild(textCell(request.request_id));
    tr.appendChild(textCell(request.workload?.id));
    tr.appendChild(textCell(request.priority_class));
    tr.appendChild(textCell(request.state));
    tr.appendChild(textCell(request.allocation?.devices?.join(", ") || ""));
    tr.appendChild(textCell(request.reason?.message || ""));
    body.appendChild(tr);
  }
}

function renderRuntimes(rows) {
  const body = $("resourceRuntimesBody");
  if (!body) return;
  body.replaceChildren();
  for (const runtime of rows || []) {
    const tr = document.createElement("tr");
    tr.appendChild(textCell(runtime.runtime_id));
    tr.appendChild(textCell(runtime.devices?.join(", ") || "CPU"));
    tr.appendChild(textCell(runtime.observed_state));
    tr.appendChild(textCell(runtime.desired_state));
    tr.appendChild(textCell(runtime.in_flight));
    tr.appendChild(textCell(runtime.model_identity || ""));
    const action = textCell("");
    action.appendChild(unloadControl(runtime));
    tr.appendChild(action);
    body.appendChild(tr);
  }
}

function unloadControl(runtime) {
  const wrapper = document.createElement("div");
  const button = document.createElement("button");
  const pending = unloadingRuntimes.has(runtime.runtime_id);
  button.type = "button";
  button.textContent = pending ? "Unloading…" : "Unload";
  button.disabled = pending || !runtime.can_unload;
  button.title = runtime.unload_blocked_reason || `Release GPU memory used by ${runtime.runtime_id}`;
  button.setAttribute("aria-label", `Unload ${runtime.runtime_id}`);
  button.addEventListener("click", () => unloadRuntime(runtime));
  wrapper.appendChild(button);
  if (runtime.unload_blocked_reason) {
    const reason = document.createElement("div");
    reason.className = "muted";
    reason.textContent = runtime.unload_blocked_reason;
    wrapper.appendChild(reason);
  }
  return wrapper;
}

async function unloadRuntime(runtime) {
  const id = runtime.runtime_id;
  if (unloadingRuntimes.has(id) || !runtime.can_unload) return;
  if (!window.confirm(`Unload ${runtime.model_identity || id} from ${id}? This may stop its service. A new request can load it again.`)) return;
  unloadingRuntimes.add(id);
  if (latestTopology) applyTopology(latestTopology);
  setStatus(`Unloading ${id}…`, "info");
  let failure = null;
  try {
    await api(`/resources/runtimes/${encodeURIComponent(id)}/unload`, { method: "POST" });
  } catch (error) {
    failure = error;
  } finally {
    unloadingRuntimes.delete(id);
  }
  try {
    await refreshResources();
    setStatus(failure ? `Unload failed: ${failure.message}` : `${id} unloaded.`, failure ? "bad" : "ok");
  } catch (error) {
    if (latestTopology) applyTopology(latestTopology);
    setStatus(failure ? `Unload failed: ${failure.message}` : `Unloaded ${id}; refresh failed: ${error.message}`, "warn");
  }
}

export async function refreshResources({ recordHistory = pollingAllowed() } = {}) {
  const [status, topology, requests] = await Promise.all([
    api("/resources/status"),
    api("/resources/topology"),
    api("/resources/requests?limit=100"),
  ]);
  applyResourceControl(status);
  $("resourceStatusPill").textContent = status.effective_automatic_lifecycle_enabled
    ? "lifecycle: automatic"
    : status.manager_enabled
      ? "lifecycle: enabled / policy observe-only"
      : "lifecycle: disabled";
  $("resourceQueuePill").textContent = `queued: ${status.pending_requests || 0}`;
  $("resourceAllocationsPill").textContent = `allocations: ${status.active_allocations || 0}`;
  applyTopology(topology, { recordHistory });
  renderRequests(requests.requests || []);
}

function applyResourceControl(control) {
  const enabled = Boolean(control?.manager_enabled);
  resourceControlVersion = Number.isInteger(Number(control?.version)) ? Number(control.version) : null;
  const toggle = $("resourceManagerToggle");
  if (toggle) {
    toggle.checked = enabled;
    toggle.disabled = false;
    toggle.setAttribute("aria-checked", enabled ? "true" : "false");
  }
  const label = $("resourceManagerToggleLabel");
  if (label) label.textContent = enabled ? "Manager ON" : "Manager OFF";
  const meta = $("resourceControlMeta");
  if (meta) {
    const worker = control?.worker_running ? "worker running" : "worker stopped";
    meta.textContent = `v${control?.version ?? "?"} · ${worker} · ${control?.changed_by || "unknown"} · ${control?.changed_at || "unknown time"}`;
    meta.title = control?.reason || "";
  }
  const banner = $("resourceDisabledBanner");
  if (banner) banner.style.display = enabled ? "none" : "";
  const tick = $("resourceTickBtn");
  if (tick) {
    tick.disabled = !enabled;
    tick.title = enabled ? "" : "Enable model manager before running the scheduler.";
  }
}

async function refreshResourceControl() {
  const control = await api("/resources/control");
  applyResourceControl(control);
  return control;
}

async function updateResourceControl(enabled) {
  const toggle = $("resourceManagerToggle");
  if (enabled && !window.confirm(
    "Enable model manager automation? It will wait through a startup grace period before scheduling or changing runtimes."
  )) {
    if (toggle) toggle.checked = false;
    return;
  }
  if (toggle) toggle.disabled = true;
  try {
    const control = await api("/resources/control", {
      method: "PUT",
      body: {
        enabled,
        expected_version: resourceControlVersion,
        actor: "dashboard",
        reason: enabled
          ? "Operator enabled model manager from the Resources tab"
          : "Operator disabled model manager from the Resources tab",
      },
    });
    applyResourceControl(control);
    setStatus(`Model manager is now ${enabled ? "enabled" : "disabled"}.`, enabled ? "ok" : "warn");
    if (pollingAllowed()) await refreshResources();
  } catch (error) {
    await refreshResourceControl().catch(() => {});
    setStatus(`Model manager control failed: ${error.message}`, "bad");
  } finally {
    if (toggle) toggle.disabled = false;
  }
}

function stopResourcePolling() {
  resourcePollEpoch += 1;
  if (resourcePollTimer != null) {
    window.clearTimeout(resourcePollTimer);
    resourcePollTimer = null;
  }
  setChartStatus("Paused · updates only while Resources is visible");
}

function scheduleResourcePoll(epoch) {
  if (epoch !== resourcePollEpoch || !pollingAllowed()) return;
  resourcePollTimer = window.setTimeout(async () => {
    resourcePollTimer = null;
    if (epoch !== resourcePollEpoch || !pollingAllowed()) return;
    try {
      const topology = await api("/resources/topology");
      if (epoch === resourcePollEpoch && pollingAllowed()) {
        applyTopology(topology, { recordHistory: true });
      }
    } catch (error) {
      if (epoch === resourcePollEpoch && pollingAllowed()) {
        setChartStatus(`Telemetry unavailable · ${error.message}`);
      }
    } finally {
      scheduleResourcePoll(epoch);
    }
  }, RESOURCE_POLL_INTERVAL_MS);
}

async function startResourcePolling() {
  stopResourcePolling();
  if (!pollingAllowed()) return;
  const epoch = resourcePollEpoch;
  setChartStatus("Loading GPU telemetry…");
  try {
    await refreshResources({ recordHistory: true });
  } catch (error) {
    if (epoch === resourcePollEpoch && pollingAllowed()) {
      setStatus(`Resource manager: ${error.message}`, "warn");
      setChartStatus(`Telemetry unavailable · ${error.message}`);
    }
  } finally {
    scheduleResourcePoll(epoch);
  }
}

async function action(path, message) {
  setStatus(message, "info");
  await api(path, { method: "POST" });
  await refreshResources();
  setStatus(`${message} complete.`, "ok");
}

export function wireResourcesDomain() {
  $("resourceRefreshBtn")?.addEventListener("click", () => refreshResources().catch((error) => setStatus(error.message, "bad")));
  $("resourceDiscoverBtn")?.addEventListener("click", () => action("/resources/discover", "Discovering runtimes").catch((error) => setStatus(error.message, "bad")));
  $("resourceTickBtn")?.addEventListener("click", () => action("/resources/scheduler/tick", "Running scheduler").catch((error) => setStatus(error.message, "bad")));
  $("resourceManagerToggle")?.addEventListener("change", (event) => updateResourceControl(Boolean(event.target.checked)));
  window.addEventListener("llm-manager:navigation", (event) => {
    if (event.detail?.section === "resources") startResourcePolling();
    else stopResourcePolling();
  });
  document.addEventListener("visibilitychange", () => {
    if (pollingAllowed()) startResourcePolling();
    else stopResourcePolling();
  });
  refreshResourceControl().catch((error) => setStatus(`Resource control: ${error.message}`, "warn"));
  if (pollingAllowed()) startResourcePolling();
  else stopResourcePolling();
}
