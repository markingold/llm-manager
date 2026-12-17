import { wireOperationsDomain, refreshAll } from "./js/domains/operations.js?v=20261216_lite";
import { wireEvaluationDomain } from "./js/domains/evaluation.js?v=20261216_lite";
import { wireRouterDomain } from "./js/domains/router.js?v=20261216_lite";
import { wireShellDomain } from "./js/domains/shell.js?v=20261216_lite";
import { wireGovernanceDomain } from "./js/domains/governance.js?v=20261216_lite";
import { wireResourcesDomain } from "./js/domains/resources.js?v=20261216_lite";
import { wireSetupDomain } from "./js/domains/setup.js?v=20261216_lite";
import { api } from "./js/api.js?v=20261216_lite";

async function wireApp() {
  let capabilities;
  try {
    capabilities = await api("/capabilities");
  } catch (error) {
    document.getElementById("instanceMode").textContent = `Cannot load instance capabilities: ${error.message}. Reload to retry.`;
    return;
  }
  wireShellDomain(capabilities);
  wireOperationsDomain();
  wireEvaluationDomain(capabilities);
  wireRouterDomain();
  wireGovernanceDomain(capabilities);
  if (capabilities.features?.resources) wireResourcesDomain();
  if (capabilities.features?.component_setup) wireSetupDomain();
  await refreshAll(capabilities);
}

wireApp();
