import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

SCRIPT_VERSION_RE = re.compile(r'src="app\.js\?v=([^\"]+)"')
IMPORT_RE = re.compile(r'from\s+["\']([^"\']+\.js)(?:\?v=([^"\']+))?["\']')


def test_dashboard_module_graph_uses_one_cache_version():
    index = (WEB / "index.html").read_text()
    match = SCRIPT_VERSION_RE.search(index)
    assert match, "index.html must cache-bust the dashboard entry module"
    build_version = match.group(1)

    module_files = [WEB / "app.js", *sorted((WEB / "js").rglob("*.js"))]
    for module_file in module_files:
        source = module_file.read_text()
        for import_path, import_version in IMPORT_RE.findall(source):
            assert import_version == build_version, (
                f"{module_file.relative_to(ROOT)} imports {import_path} without the "
                f"current dashboard cache version {build_version}"
            )
            target = (module_file.parent / import_path).resolve()
            assert target.is_relative_to(WEB.resolve())
            assert target.is_file(), f"missing dashboard module: {target}"


def test_dashboard_exposes_runtime_controls_and_service_health_bubbles():
    index = (WEB / "index.html").read_text()
    operations = (WEB / "js" / "domains" / "operations.js").read_text()

    for element_id in (
        "apiHealthBubble",
        "tgwHealthBubble",
        "sillyHealthBubble",
        "openClawHealthBubble",
        "chatContextPreset",
        "chatContextValue",
        "chatParallel",
        "chatFit",
        "chatGpu",
        "intentGpu",
        "smallGpu",
        "intentContextValue",
        "smallContextValue",
    ):
        assert f'id="{element_id}"' in index

    for request_field in ("max_seq_len", "llama_cpp_parallel", "llama_cpp_fit", "gpu_device"):
        assert request_field in operations


def test_resource_gpu_history_is_lightweight_and_tab_scoped():
    index = (WEB / "index.html").read_text()
    resources = (WEB / "js" / "domains" / "resources.js").read_text()
    shell = (WEB / "js" / "domains" / "shell.js").read_text()

    for element_id in ("resourceGpuChartStatus", "resourceGpuCharts"):
        assert f'id="{element_id}"' in index

    assert "VRAM used" in index
    assert "GPU activity" in index
    assert "RESOURCE_POLL_INTERVAL_MS = 5000" in resources
    assert 'api("/resources/topology")' in resources
    assert "document.hidden" in resources
    assert 'window.addEventListener("llm-manager:navigation"' in resources
    assert 'new CustomEvent("llm-manager:navigation"' in shell


def test_setup_surface_and_backend_choices_are_component_driven():
    index = (WEB / "index.html").read_text()
    setup = (WEB / "js" / "domains" / "setup.js").read_text()
    operations = (WEB / "js" / "domains" / "operations.js").read_text()
    for element_id in (
        "componentCards",
        "setupRefresh",
        "modelDownloadRepo",
        "modelDownloadRevision",
        "modelDownloadName",
        "managedJobs",
    ):
        assert f'id="{element_id}"' in index
    assert 'api("/components")' in setup
    assert 'api("/models/downloads"' in setup
    assert "updateBackendCapabilities(COMPONENT_CACHE)" in operations
    assert "ui_features" in operations
