import { $ } from "../ui-core.js?v=20261216_lite";

const NAV_SECTIONS = ["operations", "resources", "router", "evaluation", "providers-budget", "jobs", "setup"];
const SURFACES = ["all", "read", "mutate"];

function currentParams() {
  return new URLSearchParams(window.location.search || "");
}

function setUrlParam(key, value) {
  const params = currentParams();
  if (!value) params.delete(key);
  else params.set(key, value);
  const query = params.toString();
  const next = `${window.location.pathname}${query ? `?${query}` : ""}`;
  window.history.replaceState({}, "", next);
}

function setActiveNav(section) {
  for (const name of NAV_SECTIONS) {
    const active = name === section;
    const btn = document.querySelector(`[data-nav-btn="${name}"]`);
    const panel = document.querySelector(`[data-nav-section="${name}"]`);
    if (btn) btn.classList.toggle("active", active);
    if (panel) panel.style.display = active ? "" : "none";
  }
  window.dispatchEvent(new CustomEvent("llm-manager:navigation", { detail: { section } }));
}

function setSurfaceFilter(surface) {
  for (const name of SURFACES) {
    const btn = document.querySelector(`[data-surface-btn="${name}"]`);
    if (btn) btn.classList.toggle("active", name === surface);
  }

  const cards = document.querySelectorAll("[data-surface]");
  for (const card of cards) {
    const cardSurface = card.getAttribute("data-surface") || "read";
    const visible = surface === "all" || cardSurface === surface;
    card.style.display = visible ? "" : "none";
  }
}

export function wireShellDomain(capabilities = {}) {
  const params = currentParams();
  const lite = capabilities.mode === "lite";
  const available = lite ? ["router", "evaluation", "providers-budget"] : NAV_SECTIONS;
  const initialNav = available.includes(params.get("nav")) ? params.get("nav") : (lite ? "router" : "operations");
  const initialSurface = SURFACES.includes(params.get("surface")) ? params.get("surface") : "all";

  for (const section of NAV_SECTIONS) {
    const button = document.querySelector(`[data-nav-btn="${section}"]`);
    if (button) button.hidden = !available.includes(section);
  }
  const mode = $("instanceMode");
  if (mode) mode.textContent = lite ? "Lite mode · remote providers only" : "Full mode";
  const feedback = $("liteFeedback");
  if (feedback) feedback.style.display = lite ? "" : "none";

  setActiveNav(initialNav);
  setSurfaceFilter(initialSurface);

  for (const section of available) {
    document.querySelector(`[data-nav-btn="${section}"]`)?.addEventListener("click", () => {
      setActiveNav(section);
      setUrlParam("nav", section);
    });
  }

  for (const surface of SURFACES) {
    document.querySelector(`[data-surface-btn="${surface}"]`)?.addEventListener("click", () => {
      setSurfaceFilter(surface);
      setUrlParam("surface", surface === "all" ? "" : surface);
    });
  }

  $("btnJumpEval")?.addEventListener("click", () => {
    setActiveNav("evaluation");
    setUrlParam("nav", "evaluation");
  });

  $("btnJumpRouter")?.addEventListener("click", () => {
    setActiveNav("router");
    setUrlParam("nav", "router");
  });
}
