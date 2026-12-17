from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import sys
import sysconfig
import tempfile
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from .component_registry import ComponentRegistry, load_component_document
from .config_migrations import CONFIG_SCHEMA_VERSION, migrate_provider_models, migrate_provider_policies
from .resources.registry import WorkloadRegistry
from .runtime_store import RUNTIME_SCHEMA_VERSION, SQLiteRuntimeStore

REQUIRED_ASSETS = (
    "config/provider_models.json",
    "config/provider_policies.json",
    "config/resource_registry.json",
    "config/settings.example.env",
    "config/engine-chat.env",
    "config/engine-intent.env",
    "config/engine-small.env",
    "config/engine-embed.env",
    "config/backend-pins.json",
    "config/component_registry.json",
    "systemd/llm-manager-api.service",
    "systemd/llm-manager-engine@.service",
    "systemd/llm-dual.service",
    "systemd/llm-sillytavern.service",
    "systemd/llm-openclaw.service",
    "systemd/llm-tgw-webui.service",
    "sudoers/llm-manager",
    "run/engine_launcher.py",
    "run/launch_tgw.py",
    "run/launch_vllm.py",
    "run/launch_tabbyapi.py",
    "run/launch_llamacpp.py",
    "run/launch_dual_runtime.py",
    "run/launch_sillytavern.py",
    "web/index.html",
    "web/app.js",
    "web/js/api.js",
    "web/js/ui-core.js",
    "web/js/domains/setup.js",
)


def default_asset_root() -> Path:
    source_root = Path(__file__).resolve().parent.parent
    if (source_root / "deploy" / "systemd").exists():
        return source_root
    installed_assets = Path(sysconfig.get_path("data")) / "share" / "llm-manager"
    if installed_assets.is_dir():
        return installed_assets
    try:
        return Path(distribution("llm-manager").locate_file("share/llm-manager"))
    except PackageNotFoundError:
        return source_root


def _asset_path(asset_root: Path, relative: str) -> Path:
    if relative.startswith("systemd/") and (asset_root / "deploy" / relative).exists():
        return asset_root / "deploy" / relative
    if relative.startswith("sudoers/") and (asset_root / "deploy" / relative).exists():
        return asset_root / "deploy" / relative
    return asset_root / relative


def doctor(asset_root: Path, engines_root: Path | None = None) -> dict:
    errors: list[str] = []
    checked: list[str] = []
    for relative in REQUIRED_ASSETS:
        path = _asset_path(asset_root, relative)
        checked.append(str(path))
        if not path.is_file():
            errors.append(f"missing packaged asset: {relative}")

    config_checks = (
        ("config/provider_models.json", migrate_provider_models),
        ("config/provider_policies.json", migrate_provider_policies),
    )
    for relative, migrator in config_checks:
        path = _asset_path(asset_root, relative)
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text())
            migrated, _ = migrator(document)
            if migrated.get("schema_version") != CONFIG_SCHEMA_VERSION:
                errors.append(f"{relative} did not migrate to schema {CONFIG_SCHEMA_VERSION}")
        except Exception as exc:
            errors.append(f"invalid {relative}: {exc}")

    resource_registry = _asset_path(asset_root, "config/resource_registry.json")
    if resource_registry.is_file():
        try:
            WorkloadRegistry.load(resource_registry)
        except Exception as exc:
            errors.append(f"invalid config/resource_registry.json: {exc}")

    component_registry_path = _asset_path(asset_root, "config/component_registry.json")
    component_snapshot: dict = {}
    if component_registry_path.is_file():
        try:
            load_component_document(component_registry_path)
            component_snapshot = ComponentRegistry(
                component_registry_path,
                engines_root=engines_root or Path("/srv/2bananas/engines"),
            ).refresh()
        except Exception as exc:
            errors.append(f"invalid config/component_registry.json: {exc}")

    for relative in (
        "systemd/llm-manager-api.service",
        "systemd/llm-manager-engine@.service",
        "systemd/llm-dual.service",
        "systemd/llm-sillytavern.service",
        "systemd/llm-openclaw.service",
        "systemd/llm-tgw-webui.service",
    ):
        path = _asset_path(asset_root, relative)
        if not path.is_file():
            continue
        content = path.read_text()
        if "ExecStart=" not in content or "EnvironmentFile=" not in content:
            errors.append(f"{relative} lacks ExecStart or EnvironmentFile")
        if "{{" in content or "}}" in content:
            errors.append(f"{relative} contains unresolved template tokens")
        if relative.endswith("llm-manager-engine@.service"):
            required_supervision = (
                "Restart=on-failure",
                "RestartPreventExitStatus=78",
                "StartLimitIntervalSec=",
                "StartLimitBurst=",
            )
            for directive in required_supervision:
                if directive not in content:
                    errors.append(f"{relative} lacks bounded supervision directive: {directive}")

    with tempfile.TemporaryDirectory(prefix="llm-manager-doctor-") as temp_dir:
        store = SQLiteRuntimeStore(Path(temp_dir) / "runtime.db")
        if store.schema_version() != RUNTIME_SCHEMA_VERSION:
            errors.append("runtime SQLite migrations did not reach the current schema")

    return {
        "ok": not errors,
        "asset_root": str(asset_root),
        "config_schema_version": CONFIG_SCHEMA_VERSION,
        "runtime_schema_version": RUNTIME_SCHEMA_VERSION,
        "checked_count": len(checked),
        "host_prerequisites": {
            key: value
            for key, value in component_snapshot.get("components", {}).items()
            if value.get("category") == "prerequisite"
        },
        "available_components": component_snapshot.get("available", {}),
        "errors": errors,
    }


def doctor_lite(asset_root: Path) -> dict:
    """Validate the remote-only assets without inspecting local engines."""
    required = (
        "config/provider_models.json", "config/provider_policies.json",
        "config/settings.example.env", "config/component_registry.json", "systemd/llm-manager-lite.service",
        "web/index.html", "web/app.js", "web/js/api.js", "web/js/ui-core.js",
        *(f"web/js/domains/{name}.js" for name in
          ("shell", "operations", "resources", "setup", "router", "evaluation", "governance", "providers-budget")),
    )
    errors = [f"missing packaged asset: {item}" for item in required if not _asset_path(asset_root, item).is_file()]
    for name, migrator in (("provider_models.json", migrate_provider_models),
                           ("provider_policies.json", migrate_provider_policies)):
        try:
            migrator(json.loads(_asset_path(asset_root, f"config/{name}").read_text()))
        except Exception as exc:
            errors.append(f"invalid {name}: {exc}")
    try:
        load_component_document(_asset_path(asset_root, "config/component_registry.json"))
    except Exception as exc:
        errors.append(f"invalid component_registry.json: {exc}")
    with tempfile.TemporaryDirectory(prefix="llm-manager-lite-doctor-") as temp_dir:
        if SQLiteRuntimeStore(Path(temp_dir) / "runtime.db").schema_version() != RUNTIME_SCHEMA_VERSION:
            errors.append("runtime SQLite migration failed")
    return {"ok": not errors, "profile": "lite", "asset_root": str(asset_root), "errors": errors}


def bootstrap(
    asset_root: Path,
    home: Path,
    config_dir: Path,
    web_dir: Path,
    systemd_dir: Path | None = None,
    sudoers_dir: Path | None = None,
    run_dir: Path | None = None,
    service_user: str | None = None,
    profile: str = "full",
) -> dict:
    created: list[str] = []
    skipped: list[str] = []
    home.mkdir(parents=True, exist_ok=True)
    service_identity: tuple[int, int] | None = None
    if service_user:
        try:
            account = pwd.getpwnam(service_user)
        except KeyError as exc:
            raise ValueError(f"service user does not exist: {service_user}") from exc
        service_identity = (account.pw_uid, account.pw_gid)
    extra_dirs = [path for path in ((systemd_dir,) if profile == "lite" else (systemd_dir, sudoers_dir, run_dir))
                  if path is not None]
    home_dirs = [home / "run/state", home / "run/logs", home / "secrets"]
    if profile == "full":
        home_dirs.append(home / "openclaw")
    for path in (*home_dirs, config_dir, web_dir, *extra_dirs):
        path.mkdir(parents=True, exist_ok=True)
    (home / "secrets").chmod(0o700)
    home_owned_dirs = (home, home / "run", *home_dirs)
    if service_identity:
        for path in home_owned_dirs:
            os.chown(path, *service_identity)
        config_dir.chmod(0o770)
        os.chown(config_dir, 0, service_identity[1])

    copies = {
        "config/provider_models.json": config_dir / "provider_models.json",
        "config/provider_policies.json": config_dir / "provider_policies.json",
        "config/resource_registry.json": config_dir / "resource_registry.json",
        "config/settings.example.env": config_dir / "llm-manager.env.example",
        "config/engine-chat.env": config_dir / "engine-chat.env",
        "config/engine-intent.env": config_dir / "engine-intent.env",
        "config/engine-small.env": config_dir / "engine-small.env",
        "config/engine-embed.env": config_dir / "engine-embed.env",
        "config/backend-pins.json": config_dir / "backend-pins.json",
        "config/component_registry.json": config_dir / "component_registry.json",
    }
    if profile == "lite":
        copies = {key: value for key, value in copies.items() if key in {
            "config/provider_models.json", "config/provider_policies.json", "config/settings.example.env",
            "config/component_registry.json"}}
    if systemd_dir is not None:
        if profile == "lite":
            copies["systemd/llm-manager-lite.service"] = systemd_dir / "llm-manager-lite.service"
        else:
            copies.update({
            "systemd/llm-manager-api.service": systemd_dir / "llm-manager-api.service",
            "systemd/llm-manager-engine@.service": systemd_dir / "llm-manager-engine@.service",
            "systemd/llm-dual.service": systemd_dir / "llm-dual.service",
            "systemd/llm-sillytavern.service": systemd_dir / "llm-sillytavern.service",
            "systemd/llm-openclaw.service": systemd_dir / "llm-openclaw.service",
            "systemd/llm-tgw-webui.service": systemd_dir / "llm-tgw-webui.service",
            })
    if profile == "full" and sudoers_dir is not None:
        copies["sudoers/llm-manager"] = sudoers_dir / "llm-manager"
    if profile == "full" and run_dir is not None:
        for filename in (
            "engine_launcher.py",
            "launch_tgw.py",
            "launch_vllm.py",
            "launch_tabbyapi.py",
            "launch_llamacpp.py",
            "launch_dual_runtime.py",
            "launch_sillytavern.py",
        ):
            copies[f"run/{filename}"] = run_dir / filename
    for relative, destination in copies.items():
        if destination.exists():
            skipped.append(str(destination))
            continue
        shutil.copy2(_asset_path(asset_root, relative), destination)
        if relative.startswith("sudoers/"):
            destination.chmod(0o440)
        elif relative.startswith(("systemd/", "run/")):
            destination.chmod(0o755 if relative.startswith("run/") else 0o644)
        else:
            destination.chmod(0o640)
        if service_identity and destination.parent == config_dir:
            os.chown(destination, 0, service_identity[1])
            destination.chmod(
                0o660
                if destination.name in {"provider_models.json", "provider_policies.json"}
                else 0o640
            )
        created.append(str(destination))

    source_web = _asset_path(asset_root, "web")
    if source_web.is_dir():
        for source in source_web.rglob("*"):
            if not source.is_file():
                continue
            destination = web_dir / source.relative_to(source_web)
            if destination.exists():
                skipped.append(str(destination))
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            destination.chmod(0o644)
            created.append(str(destination))

    return {"ok": True, "created": created, "skipped_existing": skipped}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Validate or bootstrap an llm-manager installation")
    parser.add_argument("command", choices=("doctor", "bootstrap"))
    parser.add_argument("--profile", choices=("full", "lite"), default="full")
    parser.add_argument("--asset-root", type=Path, default=None)
    parser.add_argument("--home", type=Path, default=Path("/var/lib/llm-manager"))
    parser.add_argument("--config-dir", type=Path, default=Path("/etc/llm-manager"))
    parser.add_argument("--web-dir", type=Path, default=Path("/usr/share/llm-manager/web"))
    parser.add_argument("--systemd-dir", type=Path, default=Path("/etc/systemd/system"))
    parser.add_argument("--sudoers-dir", type=Path, default=Path("/etc/sudoers.d"))
    parser.add_argument("--run-dir", type=Path, default=Path("/usr/share/llm-manager/run"))
    parser.add_argument("--engines-root", type=Path, default=Path("/srv/2bananas/engines"))
    parser.add_argument("--service-user", default=None)
    args = parser.parse_args(argv)
    asset_root = (args.asset_root or default_asset_root()).resolve()
    result = (
        (doctor_lite(asset_root) if args.profile == "lite" else doctor(asset_root, args.engines_root))
        if args.command == "doctor"
        else bootstrap(
            asset_root,
            args.home,
            args.config_dir,
            args.web_dir,
            args.systemd_dir,
            args.sudoers_dir,
            args.run_dir,
            args.service_user,
            args.profile,
        )
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    if not result.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
