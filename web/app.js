import { wireOperationsDomain, refreshAll } from "./js/domains/operations.js?v=20260818_2";
import { wireEvaluationDomain } from "./js/domains/evaluation.js?v=20260818_2";
import { wireRouterDomain } from "./js/domains/router.js?v=20260818_2";
import { wireShellDomain } from "./js/domains/shell.js?v=20260818_2";
import { wireGovernanceDomain } from "./js/domains/governance.js?v=20260818_2";
import { wireResourcesDomain } from "./js/domains/resources.js?v=20260818_2";

function wireApp() {
  wireShellDomain();
  wireOperationsDomain();
  wireEvaluationDomain();
  wireRouterDomain();
  wireGovernanceDomain();
  wireResourcesDomain();
}

wireApp();
refreshAll();
