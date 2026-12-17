import { api } from "../api.js?v=20261216_lite";
import { $ } from "../ui-core.js?v=20261216_lite";

let setupActive = false;
let refreshTimer = null;

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  if (text) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}

function stateTone(state) {
  if (state === "available" || state === "completed") return "ok";
  if (["broken", "incompatible", "failed", "interrupted"].includes(state)) return "bad";
  return "warn";
}

function renderComponents(snapshot) {
  const container = $("componentCards");
  if (!container) return;
  container.replaceChildren();
  const rows = Object.values(snapshot?.components || {});
  const available = rows.filter((row) => row.available).length;
  const summary = $("setupSummary");
  if (summary) {
    summary.textContent = `${available}/${rows.length} available${snapshot?.refreshing ? " · refreshing" : ""}`;
    summary.className = `pill ${snapshot?.refreshing ? "warn" : "ok"}`;
  }

  for (const component of rows) {
    const card = node("div", "", "card");
    card.dataset.surface = component.installable && !component.installed ? "mutate" : "read";
    const heading = node("h2", component.label || component.id);
    const statusRow = node("div", "", "row");
    const pill = node("span", component.state || "unknown", `pill ${stateTone(component.state)}`);
    const category = node("span", component.category || "component", "muted mono");
    statusRow.append(pill, category);
    const description = node("div", component.description || "", "muted");
    description.style.marginTop = "8px";
    const detail = node(
      "div",
      [component.detail, component.installed_version ? `installed ${component.installed_version}` : ""]
        .filter(Boolean).join(" · ") || "Ready",
      "muted mono"
    );
    detail.style.marginTop = "8px";
    card.append(heading, statusRow, description, detail);
    if (Array.isArray(component.requires) && component.requires.length) {
      const prerequisites = node("div", `requires: ${component.requires.join(", ")}`, "muted mono");
      prerequisites.style.marginTop = "6px";
      card.appendChild(prerequisites);
    }

    if (component.installable && !component.installed) {
      const actions = node("div", "", "row");
      actions.style.marginTop = "10px";
      const button = node("button", `Install pinned ${component.label}`, "btn ok");
      button.addEventListener("click", async () => {
        const revision = component.expected_revision ? ` at ${component.expected_revision}` : "";
        if (!window.confirm(`Install ${component.label}${revision}? Existing paths will not be overwritten.`)) return;
        button.disabled = true;
        try {
          await api(`/components/${encodeURIComponent(component.id)}/install`, {
            method: "POST",
            body: { acknowledge_unattended_install: true },
          });
          await refreshSetup();
        } catch (error) {
          window.alert(String(error?.message || error));
        } finally {
          button.disabled = false;
        }
      });
      actions.appendChild(button);
      card.appendChild(actions);
    } else if (component.state === "installed_unconfigured") {
      const hint = node("div", "Installed safely. Run the documented activation/bootstrap step before operations are enabled.", "muted");
      hint.style.marginTop = "10px";
      card.appendChild(hint);
    }
    container.appendChild(card);
  }
}

function jobAction(label, handler, className = "") {
  const button = node("button", label, className);
  button.addEventListener("click", handler);
  return button;
}

function renderJobs(jobs) {
  const container = $("managedJobs");
  if (!container) return;
  container.replaceChildren();
  if (!jobs.length) {
    container.textContent = "No managed jobs.";
    return;
  }
  for (const job of jobs) {
    const card = node("div", "", "status");
    card.style.marginBottom = "8px";
    const row = node("div", "", "row");
    row.append(
      node("span", `${job.job_kind}: ${job.target_id}`, "mono"),
      node("span", job.status, `pill ${stateTone(job.status)}`),
      node("span", `${job.stage} · ${job.progress}%`, "muted")
    );
    const message = node("div", job.error || job.result?.model_directory || job.result?.path || "", "muted mono");
    message.style.marginTop = "6px";
    const actions = node("div", "", "row");
    actions.style.marginTop = "8px";
    if (["queued", "running", "cancelling"].includes(job.status)) {
      actions.appendChild(jobAction("Cancel", async () => {
        await api(`/component-jobs/${encodeURIComponent(job.job_id)}/cancel`, { method: "POST" });
        await refreshSetup();
      }, "btn warn"));
    } else if (["failed", "cancelled", "interrupted"].includes(job.status)) {
      actions.appendChild(jobAction("Retry", async () => {
        try {
          await api(`/component-jobs/${encodeURIComponent(job.job_id)}/retry`, { method: "POST" });
          await refreshSetup();
        } catch (error) {
          window.alert(String(error?.message || error));
        }
      }));
    }
    actions.appendChild(jobAction("Log", async () => {
      try {
        const detail = await api(`/component-jobs/${encodeURIComponent(job.job_id)}?include_log=true&lines=200`);
        window.alert(detail.log_tail || "The job log is empty.");
      } catch (error) {
        window.alert(String(error?.message || error));
      }
    }));
    card.append(row, message, actions);
    container.appendChild(card);
  }
}

export async function refreshSetup({ forceProbe = false } = {}) {
  try {
    if (forceProbe) await api("/components/refresh", { method: "POST" });
    const [components, jobs] = await Promise.all([api("/components"), api("/component-jobs?limit=100")]);
    renderComponents(components);
    renderJobs(jobs.jobs || []);
  } catch (error) {
    const summary = $("setupSummary");
    if (summary) {
      summary.textContent = String(error?.message || error);
      summary.className = "pill bad";
    }
  }
}

async function startModelDownload() {
  const status = $("modelDownloadStatus");
  const payload = {
    repo_id: String($("modelDownloadRepo")?.value || "").trim(),
    revision: String($("modelDownloadRevision")?.value || "").trim(),
    local_name: String($("modelDownloadName")?.value || "").trim(),
    include_patterns: String($("modelDownloadPatterns")?.value || "")
      .split(",").map((value) => value.trim()).filter(Boolean),
  };
  if (!window.confirm(`Download ${payload.repo_id} into /models/${payload.local_name}?`)) return;
  if (status) status.textContent = "Submitting…";
  try {
    const response = await api("/models/downloads", { method: "POST", body: payload });
    if (status) status.textContent = `Queued ${response.job?.job_id || "job"}`;
    await refreshSetup();
  } catch (error) {
    if (status) status.textContent = String(error?.message || error);
  }
}

function updatePolling() {
  if (refreshTimer) window.clearInterval(refreshTimer);
  refreshTimer = null;
  if (setupActive && !document.hidden) {
    refreshTimer = window.setInterval(() => refreshSetup(), 5000);
  }
}

export function wireSetupDomain() {
  $("setupRefresh")?.addEventListener("click", () => refreshSetup({ forceProbe: true }));
  $("modelDownloadStart")?.addEventListener("click", startModelDownload);
  window.addEventListener("llm-manager:navigation", (event) => {
    setupActive = event.detail?.section === "setup";
    if (setupActive) refreshSetup();
    updatePolling();
  });
  document.addEventListener("visibilitychange", updatePolling);
}
