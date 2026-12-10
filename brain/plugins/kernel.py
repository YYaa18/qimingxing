"""Phase-1 reversible Tier-0 plugin host.

The kernel owns immutable generation activation, configuration epochs, namespace
preflight, and per-plugin fibers.  Startup is fail-soft: one broken package can
never prevent unrelated plugins (or the host) from starting.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

from brain.connectors.manifest import ConnectorManifest
from brain.plugins.command_registry import (
    CommandHandler,
    CommandRegistrationError,
    PluginCommandRegistry,
    SlashCommandSpec,
)
from brain.plugins.fiber import PluginFiber
from brain.plugins.generations import CurrentGeneration, Generation, GenerationError, GenerationStore
from brain.plugins.legacy import LegacyExtSkillPluginAdapter
from brain.plugins.manifest import QmxPluginManifest, load_manifest
from brain.plugins.patch_store import PluginPatchConflict
from brain.plugins.package import PackageSecurityError, inspect_package, sanitize_html, sanitize_svg
from brain.plugins.secrets import PluginSecrets
from brain.workers.spec import WorkerSpec

logger = logging.getLogger("qimingxing.plugins.kernel")


class PluginError(RuntimeError):
    """Base class for plugin host failures."""


class PluginNotFoundError(PluginError):
    """The requested plugin is not installed."""


class PluginConflictError(PluginError):
    """A revision or capability namespace conflict prevents the operation."""


class PluginValidationError(PluginError):
    """A package, manifest, configuration, or integrity check failed."""


@dataclass
class _Runtime:
    plugin_id: str
    generation: Generation
    manifest: QmxPluginManifest | None
    permissions: dict[str, Any]
    owner: str
    host_version: str
    fiber: PluginFiber
    config: dict[str, Any]
    config_epoch: int = 0
    enabled: bool = True
    revision: int = 0
    previous_digest: str | None = None
    status: str = "inactive"
    error: str = ""
    legacy: bool = False
    card_assets: dict[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.enabled and self.status == "active"


async def _value(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class PluginKernel:
    def __init__(
        self,
        plugins_root: Path | str,
        *,
        staging_root: Path | str | None = None,
        patch_path: Path | str | None = None,
        staging_store: Any = None,
        patch_store: Any = None,
        generations: Any = None,
        secrets: PluginSecrets | None = None,
        tool_registry: Any = None,
        worker_store: Any = None,
        connector_registry: Any = None,
        card_registry: Any = None,
        skill_registry: Any = None,
        commands: PluginCommandRegistry | None = None,
        legacy_roots: list[Path | str] | None = None,
        host_version: str = "",
        manifest_loader: Callable[..., QmxPluginManifest] | None = None,
        generation_factory: Callable[..., GenerationStore] | None = None,
    ) -> None:
        from brain.utils import get_app_version

        self.plugins_root = Path(plugins_root).expanduser()
        self.staging_root = Path(staging_root) if staging_root is not None else self.plugins_root / ".staging"
        self.patch_path = Path(patch_path) if patch_path is not None else self.plugins_root / "plugins.patch.yaml"
        self._staging_store = staging_store
        self._patch_store = patch_store
        self._generations = generations
        self._generation_factory = generation_factory
        self.secrets = secrets
        self.tool_registry = tool_registry
        self.worker_store = worker_store
        self.connector_registry = connector_registry
        self.card_registry = card_registry
        self.skill_registry = skill_registry
        self.commands = commands or PluginCommandRegistry()
        self.host_version = host_version or get_app_version()
        self._manifest_loader = manifest_loader or load_manifest
        self.legacy_roots = list(legacy_roots or [])
        self._legacy: LegacyExtSkillPluginAdapter | None = None
        self._runtimes: dict[str, _Runtime] = {}
        self._generation_stores: dict[str, GenerationStore] = {}
        self._skill_dirs: dict[str, list[str]] = {}
        self._lock = asyncio.Lock()
        self._started = False

    @property
    def revision(self) -> int:
        return int(self.patch_store.load().revision)

    @property
    def staging_store(self) -> Any:
        if self._staging_store is None:
            from brain.plugins.staging import StagingStore

            self._staging_store = StagingStore(self.staging_root)
        return self._staging_store

    @property
    def patch_store(self) -> Any:
        if self._patch_store is None:
            from brain.plugins.patch_store import PluginPatchStore

            if self.secrets is None:
                self.secrets = PluginSecrets()
            root = self.patch_path.parent if self.patch_path.suffix.lower() in {".yaml", ".yml"} else self.patch_path
            self._patch_store = PluginPatchStore(root, secrets=self.secrets)
            self.patch_path = self._patch_store.path
        return self._patch_store

    @property
    def generation_store(self) -> Any:
        return self._generations

    @property
    def legacy_adapter(self) -> LegacyExtSkillPluginAdapter | None:
        return self._legacy

    def _generation_store(self, plugin_id: str) -> GenerationStore:
        existing = self._generation_stores.get(plugin_id)
        if existing is not None:
            return existing
        if self._generations is not None:
            factory = getattr(self._generations, "for_plugin", None) or getattr(self._generations, "get", None)
            store = factory(plugin_id) if callable(factory) else self._generations
        else:
            factory = self._generation_factory or GenerationStore
            store = factory(self.plugins_root, plugin_id)
        self._generation_stores[plugin_id] = store
        return store

    def active_plugin_ids(self) -> set[str]:
        active = {plugin_id for plugin_id, runtime in self._runtimes.items() if runtime.active}
        if self._legacy is not None:
            active.update(self._legacy.active_plugin_ids())
        return active

    def register_core_command(self, name: str, handler: CommandHandler) -> Any:
        return self.commands.register_core_command(name, handler)

    def list_skill_dirs(self, plugin_id: str | None = None) -> dict[str, list[str]]:
        """Return mounted skill directories for read-only catalog consumers."""
        if plugin_id is not None:
            return {plugin_id: list(self._skill_dirs.get(plugin_id, ()))}
        return {key: list(value) for key, value in sorted(self._skill_dirs.items())}

    def get_card(self, plugin_id: str, relative_path: str) -> str | None:
        """Return sanitized static card HTML/SVG owned by an active plugin."""
        runtime = self._runtimes.get(plugin_id)
        if runtime is None or not runtime.active:
            return None
        return runtime.card_assets.get(relative_path)

    def _load_manifest(self, path: Path) -> QmxPluginManifest:
        try:
            manifest = self._manifest_loader(path, host_version=self.host_version)
        except TypeError:
            manifest = self._manifest_loader(path)
        except Exception as exc:
            raise PluginValidationError(str(exc)) from exc
        return manifest

    @staticmethod
    def _inspect(path: Path, digest: str | None = None) -> Any:
        try:
            result = inspect_package(path)
        except (PackageSecurityError, OSError, ValueError) as exc:
            raise PluginValidationError(str(exc)) from exc
        if digest is not None and result.digest != digest:
            raise PluginValidationError("package digest does not match the approved generation")
        return result

    def _validate_tier_zero(self, manifest: QmxPluginManifest, path: Path) -> None:
        if manifest.trust_tier != "declarative":
            raise PluginValidationError("Phase 1 only mounts declarative (Tier-0) plugins")
        try:
            manifest.check_compatibility(host_version=self.host_version)
        except Exception as exc:
            raise PluginValidationError(str(exc)) from exc
        for candidate in path.rglob("*"):
            relative = candidate.relative_to(path)
            if candidate.is_symlink():
                raise PluginValidationError("plugin package contains a symlink")
            if candidate.is_file() and (
                candidate.suffix.lower() in {".py", ".pyc", ".so", ".dylib", ".dll", ".exe"}
                or relative.parts[0] == "runtime"
                or relative.name == "hooks.json"
            ):
                raise PluginValidationError("Tier-0 plugins cannot contain executable payloads")
        for relative in manifest.contributes.connectors:
            connector_path = path / relative
            try:
                raw_connector = yaml.safe_load(connector_path.read_text(encoding="utf-8-sig"))
                connector = ConnectorManifest.model_validate(raw_connector)
            except Exception as exc:
                raise PluginValidationError("invalid connector contribution") from exc
            if connector.runtime.kind not in {"builtin_webhook", "mcp_http"}:
                raise PluginValidationError("Tier-0 connectors must use declarative HTTP/Webhook runtimes")
            if connector.runtime.kind == "mcp_http":
                from urllib.parse import urlsplit

                url = urlsplit(connector.runtime.url or "")
                hostname = (url.hostname or "").lower()
                if (
                    not manifest.permissions.allow_network
                    or url.scheme != "https"
                    or not hostname
                    or not manifest.permissions.allowed_domains
                    or not any(
                        hostname == domain or hostname.endswith("." + domain)
                        for domain in manifest.permissions.allowed_domains
                    )
                ):
                    raise PluginValidationError("Tier-0 HTTP connector exceeds plugin network permissions")
        for relative in manifest.contributes.workers:
            worker_path = path / relative
            try:
                raw_worker = yaml.safe_load(worker_path.read_text(encoding="utf-8-sig"))
                worker = WorkerSpec.model_validate(raw_worker)
            except Exception as exc:
                raise PluginValidationError("invalid worker contribution") from exc
            mandate = worker.mandate
            if mandate.shell_policy != "deny":
                raise PluginValidationError("Tier-0 workers cannot execute shell commands")
            if mandate.allow_network and (
                not manifest.permissions.allow_network or not manifest.permissions.allowed_domains
            ):
                raise PluginValidationError("Tier-0 worker network access exceeds plugin permissions")
            if mandate.allow_network and manifest.permissions.allowed_domains:
                if not mandate.allowed_domains or any(
                    not any(domain == allowed or domain.endswith("." + allowed) for allowed in manifest.permissions.allowed_domains)
                    for domain in mandate.allowed_domains
                ):
                    raise PluginValidationError("Tier-0 worker domains exceed plugin permissions")
            writable = manifest.permissions.writable_paths
            if mandate.allowed_paths and not writable:
                raise PluginValidationError("Tier-0 worker paths exceed plugin permissions")
            if any(
                not any(item == root or item.startswith(root.rstrip("/") + "/") for root in writable)
                for item in mandate.allowed_paths
            ):
                raise PluginValidationError("Tier-0 worker paths exceed plugin permissions")
        if self.secrets is not None:
            for field_name in manifest.secret_fields:
                self.secrets.remember_field(manifest.id, field_name)

    @staticmethod
    def _effective_permissions(manifest: QmxPluginManifest, requested: Mapping[str, Any] | None) -> dict[str, Any]:
        ceiling = manifest.permissions.model_dump(mode="json")
        if requested is None:
            return ceiling
        if not isinstance(requested, Mapping) or set(requested) - set(ceiling):
            raise PluginValidationError("permissions contain unknown fields")
        effective = dict(ceiling)
        for key, value in requested.items():
            if key == "allow_network":
                if not isinstance(value, bool):
                    raise PluginValidationError("allow_network must be boolean")
                if value and not ceiling[key]:
                    raise PluginValidationError("requested network permission exceeds manifest ceiling")
                effective[key] = bool(value)
                continue
            if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
                raise PluginValidationError(f"{key} must be a list")
            values = list(value)
            if any(not isinstance(item, str) or not item for item in values) or len(set(values)) != len(values):
                raise PluginValidationError(f"{key} contains invalid entries")
            allowed: list[str] = []
            for item in values:
                if key == "allowed_domains":
                    permitted = any(item == root or item.endswith("." + root) for root in ceiling[key])
                elif key in {"readable_paths", "writable_paths"}:
                    permitted = any(item == root or item.startswith(root.rstrip("/") + "/") for root in ceiling[key])
                else:
                    permitted = item in ceiling[key]
                if not permitted:
                    raise PluginValidationError(f"requested {key} exceeds manifest ceiling")
                allowed.append(item)
            effective[key] = sorted(allowed)
        return effective

    def _source_manifest(self, source: Path) -> tuple[QmxPluginManifest, Path]:
        source = Path(source)
        if source.is_dir():
            manifest = self._load_manifest(source / "qmx-plugin.yaml")
            self._inspect(source)
            self._validate_tier_zero(manifest, source)
            return manifest, source
        # ZIP inspection needs a private materialization. Never execute from it.
        import tempfile

        temporary = Path(tempfile.mkdtemp(prefix="qmx-plugin-inspect-"))
        try:
            from brain.plugins.package import import_package

            imported = import_package(source, temporary / "package")
            manifest = self._load_manifest(temporary / "package" / "qmx-plugin.yaml")
            self._inspect(temporary / "package", imported.digest)
            self._validate_tier_zero(manifest, temporary / "package")
            return manifest, source
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def _restore_current(store: Any, current: CurrentGeneration) -> None:
        """Restore the exact pre-transaction pointer, including previous digest."""
        restore = getattr(store, "restore", None)
        if callable(restore):
            restore(current)
            return
        # Compatibility with Phase0 stores that predate restore(). Both members
        # are private to the generation transaction and are used under its lock.
        with store._locked():
            store._atomic_json(store.current_path, {
                "format": 1,
                "digest": current.digest,
                "previous_digest": current.previous_digest,
                "activated_at": current.activated_at,
            })

    async def start(self) -> None:
        async with self._lock:
            if self._started:
                return
            self._started = True
            self.plugins_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                if self.secrets is None:
                    self.secrets = PluginSecrets()
            except Exception:
                logger.warning("Plugin secret storage unavailable at startup", exc_info=True)
            for root in self.legacy_roots:
                adapter = LegacyExtSkillPluginAdapter(root, explicit_plugin_ids=lambda: set(self._runtimes))
                # Merge roots deterministically while preserving explicit ownership.
                previous = self._legacy
                if previous is None:
                    self._legacy = adapter
                else:
                    original_discover = previous.discover
                    previous.discover = lambda a=adapter, old=original_discover: sorted(  # type: ignore[method-assign]
                        [*old(), *a.discover()], key=lambda view: view.plugin_id
                    )
            try:
                entries = sorted(self.plugins_root.iterdir(), key=lambda path: path.name)
            except OSError:
                return
            for directory in entries:
                if directory.name.startswith(".") or not directory.is_dir() or directory.is_symlink():
                    continue
                if directory.name in self._runtimes:
                    continue
                if not (directory / "current.json").exists():
                    continue
                try:
                    current = await asyncio.to_thread(self._generation_store(directory.name).current)
                    if current is None:
                        continue
                    manifest = self._load_manifest(current.path / "qmx-plugin.yaml")
                    if manifest.id != directory.name:
                        raise PluginValidationError("manifest id does not match install directory")
                    self._inspect(current.path)
                    self._validate_tier_zero(manifest, current.path)
                    if self.patch_store.approved(manifest.id) not in (None, current.digest):
                        raise PluginValidationError("installed digest is not the approved generation")
                    runtime = _Runtime(
                        plugin_id=manifest.id,
                        generation=current.generation,
                        manifest=manifest,
                        permissions={},
                        owner="startup",
                        host_version=self.host_version,
                        fiber=PluginFiber(manifest.id),
                        config={},
                        previous_digest=current.previous_digest,
                    )
                    await self._apply_patch(runtime, epoch=runtime.config_epoch)
                    if runtime.enabled:
                        await self._mount(runtime)
                    else:
                        runtime.status = "disabled"
                    self._runtimes[manifest.id] = runtime
                except Exception as exc:
                    logger.warning("Plugin '%s' failed closed during startup", directory.name, exc_info=True)
                    fiber = PluginFiber(directory.name)
                    fiber.quarantine(str(exc))
                    self._runtimes[directory.name] = _Runtime(
                        plugin_id=directory.name,
                        generation=Generation(directory.name, "", directory, 0.0),
                        manifest=None,
                        permissions={}, owner="startup", host_version=self.host_version,
                        fiber=fiber, config={}, status="quarantined", error=str(exc),
                    )

    async def stop(self) -> None:
        async with self._lock:
            for plugin_id in sorted(self._runtimes, reverse=True):
                runtime = self._runtimes[plugin_id]
                try:
                    await runtime.fiber.dispose()
                except Exception:
                    logger.warning("Plugin '%s' cleanup failed", plugin_id, exc_info=True)
                runtime.status = "inactive"
            self._skill_dirs.clear()
            self._started = False

    async def prepare(self, source: Path | str, owner: str, permissions: Mapping[str, Any] | None = None) -> Any:
        manifest, _ = await asyncio.to_thread(self._source_manifest, Path(source))
        permissions = self._effective_permissions(manifest, permissions)
        try:
            return await asyncio.to_thread(
                self.staging_store.prepare,
                Path(source),
                plugin_id=manifest.id,
                permissions=permissions,
                host_version=self.host_version,
                owner=owner,
            )
        except PluginValidationError:
            raise
        except Exception as exc:
            raise PluginValidationError(str(exc)) from exc

    def _patch_record(self, plugin_id: str) -> Any:
        return self.patch_store.load().plugins.get(plugin_id)

    async def _apply_patch(self, runtime: _Runtime, *, epoch: int | None = None) -> None:
        state = self.patch_store.load()
        record = state.plugins.get(runtime.plugin_id)
        runtime.revision = state.revision
        if record is None:
            return
        runtime.enabled = bool(record.enabled)
        runtime.config_epoch = max(runtime.config_epoch, epoch if epoch is not None else self.patch_store.epoch)
        if runtime.enabled:
            runtime.config = await self._resolve_config(runtime.manifest, epoch=runtime.config_epoch)
        else:
            runtime.config = {}

    async def _resolve_config(self, manifest: QmxPluginManifest, *, epoch: int) -> dict[str, Any]:
        if manifest is None:
            return {}
        result = await _value(self.patch_store.resolve_config(manifest, epoch))
        if not isinstance(result, Mapping):
            raise PluginValidationError("resolved plugin config must be an object")
        return dict(result)

    def _contribution_path(self, runtime: _Runtime, relative: str, *, directory: bool = False) -> Path:
        root = runtime.generation.path.resolve()
        path = (root / relative).resolve()
        if path != root and root not in path.parents:
            raise PluginValidationError("contribution path escapes the generation")
        if path.is_symlink() or not (path.is_dir() if directory else path.is_file()):
            raise PluginValidationError(f"missing or unsafe contribution: {relative}")
        return path

    def _command_handler(self, runtime: _Runtime, spec: SlashCommandSpec) -> CommandHandler:
        async def handler(resolved: Any, arguments: list[str] | tuple[str, ...], context: Any) -> dict[str, Any]:
            template = getattr(spec, "template", None)
            if template:
                from string import Formatter

                try:
                    for _text, field_name, _format_spec, _conversion in Formatter().parse(template):
                        if field_name is not None and field_name != "args" and not field_name.startswith("args["):
                            raise ValueError("unsupported template field")
                    output = template.format(args=" ".join(arguments))
                except (KeyError, IndexError, ValueError) as exc:
                    raise PluginValidationError("Invalid command template") from exc
            else:
                output = spec.description
            metadata: dict[str, Any] = {
                "command": resolved.name,
                "arguments": list(arguments),
                "plugin_id": runtime.plugin_id,
                "generation": runtime.generation.digest,
                "config_epoch": runtime.config_epoch,
            }
            card_template = getattr(spec, "card_template", None)
            if card_template:
                # Optional pure-template card content is static and sanitized at mount.
                metadata["card"] = runtime.card_assets.get(card_template, "")
            return {"ok": True, "output": output, "text": output, "metadata": metadata}

        return handler

    async def _mount(self, runtime: _Runtime) -> None:
        assert runtime.manifest is not None
        fiber = runtime.fiber
        contributions = runtime.manifest.contributes
        # Namespace preflight happens before any disposer or mutation.
        for command in contributions.commands:
            existing = self.commands.resolve_command(f"/{command.name}")
            if existing is not None and existing.plugin_id != runtime.plugin_id:
                raise PluginConflictError(f"Command '/{command.name}' is already registered")
        for relative in contributions.connectors:
            path = self._contribution_path(runtime, relative)
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            manifest = ConnectorManifest.model_validate(raw)
            existing = self.connector_registry.get_manifest(manifest.connector_id) if self.connector_registry is not None else None
            if existing is not None:
                raise PluginConflictError(f"Connector '{manifest.connector_id}' is already registered")
        for relative in contributions.workers:
            path = self._contribution_path(runtime, relative)
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            spec = WorkerSpec.model_validate(raw)
            if self.worker_store is not None and self.worker_store.exists(spec.slug):
                raise PluginConflictError(f"Worker '{spec.slug}' is already registered")

        await fiber.run_mount(lambda: self._mount_contributions(runtime))

    async def _mount_contributions(self, runtime: _Runtime) -> None:
        assert runtime.manifest is not None
        fiber = runtime.fiber
        contributions = runtime.manifest.contributes
        skill_dirs: list[str] = []
        for relative in contributions.skills:
            path = self._contribution_path(runtime, relative, directory=True)
            if not (path / "SKILL.md").is_file():
                raise PluginValidationError(f"skill contribution has no SKILL.md: {relative}")
            skill_dirs.append(str(path))
            if self.skill_registry is not None:
                register = getattr(self.skill_registry, "register_skill_dir", None)
                if callable(register):
                    await _value(register(str(path), plugin_id=runtime.plugin_id))
                    fiber.add_disposer(lambda p=str(path): self.skill_registry.unregister_skill_dir(p))
        self._skill_dirs[runtime.plugin_id] = skill_dirs

        for relative in contributions.workers:
            path = self._contribution_path(runtime, relative)
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            spec = WorkerSpec.model_validate(raw)
            if self.worker_store is not None:
                registered = self.worker_store.register_ephemeral(spec)
                fiber.add_disposer(lambda s=registered: self.worker_store.unregister_ephemeral(s.slug, expected=s))

        for relative in contributions.connectors:
            path = self._contribution_path(runtime, relative)
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            manifest = ConnectorManifest.model_validate(raw)
            if self.connector_registry is not None:
                self.connector_registry.register(manifest)
                fiber.add_disposer(lambda m=manifest: self.connector_registry.unregister(m.connector_id, expected=m))

        for relative in contributions.cards:
            path = self._contribution_path(runtime, relative)
            raw = path.read_text(encoding="utf-8")
            try:
                content = sanitize_svg(raw) if path.suffix.lower() == ".svg" else sanitize_html(raw)
            except ValueError as exc:
                raise PluginValidationError(str(exc)) from exc
            runtime.card_assets[relative] = content
            if self.card_registry is not None:
                register = getattr(self.card_registry, "register_card", None)
                unregister = getattr(self.card_registry, "unregister_card", None)
                if callable(register):
                    await _value(register(relative, content, plugin_id=runtime.plugin_id))
                    if callable(unregister):
                        fiber.add_disposer(lambda r=relative: unregister(r))

        for command in contributions.commands:
            spec = SlashCommandSpec(
                name=command.name, description=command.description,
                input_hint=command.input_hint, risk=command.risk,
                template=getattr(command, "template", None),
                card_template=getattr(command, "card_template", None),
            )
            if spec.card_template:
                card_path = self._contribution_path(runtime, spec.card_template)
                try:
                    raw_card = card_path.read_text(encoding="utf-8")
                    runtime.card_assets[spec.card_template] = (
                        sanitize_svg(raw_card) if card_path.suffix.lower() == ".svg" else sanitize_html(raw_card)
                    )
                except ValueError as exc:
                    raise PluginValidationError(str(exc)) from exc
            self.commands.register(
                spec, self._command_handler(runtime, spec), plugin_id=runtime.plugin_id,
                generation_hash=runtime.generation.digest, config_epoch=runtime.config_epoch,
            )
            fiber.add_disposer(
                lambda name=command.name: self.commands.unregister(name, plugin_id=runtime.plugin_id)
            )
        runtime.status = "active"
        runtime.error = ""

    def _public_view(self, runtime: _Runtime) -> dict[str, Any]:
        manifest = runtime.manifest
        if manifest is not None:
            try:
                config = self.patch_store.public_config(manifest)
            except Exception:
                config = {}
        else:
            config = {}
        return {
            "plugin_id": runtime.plugin_id,
            "name": manifest.id if manifest is not None else runtime.plugin_id,
            "version": manifest.version if manifest is not None else "",
            "generation": runtime.generation.generation_id,
            "generation_hash": runtime.generation.digest,
            "digest": runtime.generation.digest,
            "previous_digest": runtime.previous_digest,
            "trust_tier": manifest.trust_tier if manifest is not None else "declarative",
            "status": runtime.status,
            "enabled": runtime.enabled,
            "config": config,
            "config_schema": manifest.config_schema if manifest is not None else {},
            "config_epoch": runtime.config_epoch,
            "revision": runtime.revision,
            "permissions": dict(runtime.permissions),
            "owner": runtime.owner,
            "host_version": runtime.host_version,
            "error": runtime.error,
            "legacy": runtime.legacy,
            "cards": sorted(runtime.card_assets),
        }

    async def list_plugins(self) -> list[dict[str, Any]]:
        async with self._lock:
            views = [self._public_view(self._runtimes[key]) for key in sorted(self._runtimes)]
            if self._legacy is not None:
                views.extend(view.to_dict() for view in self._legacy.discover())
            return sorted(views, key=lambda view: view["plugin_id"])

    def _runtime(self, plugin_id: str) -> _Runtime:
        runtime = self._runtimes.get(plugin_id)
        if runtime is None:
            raise PluginNotFoundError(f"Plugin not found: {plugin_id}")
        return runtime

    def _check_revision(self, runtime: _Runtime, expected_revision: int | None) -> None:
        if expected_revision is not None and int(expected_revision) != runtime.revision:
            raise PluginConflictError("Plugin configuration revision conflict")

    async def commit(
        self,
        staging_id: str,
        challenge: str,
        digest: str,
        permissions: Mapping[str, Any],
        host_version: str,
        owner: str,
    ) -> dict[str, Any]:
        async with self._lock:
            record = await asyncio.to_thread(self.staging_store.get, staging_id)
            if record is None:
                raise PluginValidationError("staging record does not exist")
            if record.host_version != host_version or record.owner != owner or record.digest != digest:
                raise PluginValidationError("commit binding does not match the prepared package")
            package_path = record.path / "package"
            self._inspect(package_path, digest)
            manifest = self._load_manifest(package_path / "qmx-plugin.yaml")
            if manifest.id != record.plugin_id:
                raise PluginValidationError("manifest id does not match staging identity")
            self._validate_tier_zero(manifest, package_path)
            effective_permissions = self._effective_permissions(manifest, permissions)
            if dict(record.permissions) != effective_permissions:
                raise PluginValidationError("permissions do not match the approval binding")
            previous = self._runtimes.get(manifest.id)
            # Validate all contribution namespaces while the old generation is live.
            for command in manifest.contributes.commands:
                existing = self.commands.resolve_command(f"/{command.name}")
                if existing is not None and existing.plugin_id != manifest.id:
                    raise PluginConflictError(f"Command '/{command.name}' is already registered")
            store = self._generation_store(manifest.id)
            old_current = await asyncio.to_thread(store.current)
            try:
                generation = await asyncio.to_thread(
                    self.staging_store.commit, staging_id, challenge,
                    digest=digest, permissions=effective_permissions, host_version=host_version,
                    owner=owner, generations=store, repair=False,
                )
            except Exception as exc:
                raise PluginValidationError(str(exc)) from exc
            if previous is not None:
                try:
                    await previous.fiber.dispose()
                except Exception as exc:
                    if old_current is not None:
                        await asyncio.to_thread(self._restore_current, store, old_current)
                    previous.fiber.quarantine(str(exc))
                    previous.status = "quarantined"
                    previous.error = str(exc)
                    raise PluginValidationError(str(exc)) from exc
                previous.status = "inactive"
            runtime = _Runtime(
                plugin_id=manifest.id, generation=generation, manifest=manifest,
                permissions=effective_permissions, owner=owner, host_version=host_version,
                fiber=PluginFiber(manifest.id), config={},
                config_epoch=(previous.config_epoch + 1) if previous is not None else 0,
                previous_digest=old_current.digest if old_current is not None else None,
            )
            try:
                patch_update = await self.patch_store.update(
                    manifest.id,
                    expected_revision=self.revision,
                    enabled=True,
                    approved_sha256=generation.digest,
                    manifest=manifest,
                )
                runtime.revision = patch_update.revision
                runtime.config_epoch = patch_update.epoch
                await self._apply_patch(runtime, epoch=runtime.config_epoch)
                if runtime.enabled:
                    await self._mount(runtime)
                else:
                    runtime.status = "disabled"
            except BaseException as exc:
                try:
                    await runtime.fiber.dispose()
                except Exception:
                    pass
                if old_current is not None:
                    try:
                        await asyncio.to_thread(self._restore_current, store, old_current)
                        if previous is not None:
                            try:
                                restored_patch = await self.patch_store.update(
                                    manifest.id, expected_revision=self.revision,
                                    approved_sha256=old_current.digest, manifest=previous.manifest,
                                )
                                previous.revision = restored_patch.revision
                            except Exception:
                                pass
                            if previous.enabled:
                                await self._mount(previous)
                                previous.status = "active"
                            else:
                                previous.status = "disabled"
                    except Exception as restore_exc:
                        logger.error("Failed to restore plugin '%s' after commit failure", manifest.id, exc_info=True)
                        if previous is not None:
                            previous.fiber.quarantine(str(restore_exc))
                            previous.status = "quarantined"
                if previous is not None:
                    self._runtimes[manifest.id] = previous
                else:
                    self._runtimes.pop(manifest.id, None)
                    try:
                        await self.patch_store.delete_plugin(manifest.id, expected_revision=self.revision, manifest=manifest)
                    except Exception:
                        pass
                    await asyncio.to_thread(shutil.rmtree, self.plugins_root / manifest.id, True)
                    self._generation_stores.pop(manifest.id, None)
                if isinstance(exc, PluginConflictError):
                    raise
                raise PluginValidationError(str(exc)) from exc
            self._runtimes[manifest.id] = runtime
            await asyncio.to_thread(store.repair_orphans)
            return self._public_view(runtime)

    async def patch_plugin(
        self,
        plugin_id: str,
        expected_revision: int,
        enabled: bool | None = None,
        config: Mapping[str, Any] | None = None,
        clear_secrets: list[str] | tuple[str, ...] | None = None,
        secret_values: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            runtime = self._runtime(plugin_id)
            self._check_revision(runtime, expected_revision)
            try:
                updated = await self.patch_store.update(
                    plugin_id, expected_revision=expected_revision,
                    enabled=enabled, config=config,
                    clear_secrets=tuple(clear_secrets or ()),
                    secret_values=secret_values, manifest=runtime.manifest,
                )
            except PluginPatchConflict as exc:
                raise PluginConflictError(str(exc)) from exc
            except Exception as exc:
                raise PluginValidationError(str(exc)) from exc
            runtime.revision = updated.revision
            runtime.config_epoch = updated.epoch
            await self._apply_patch(runtime, epoch=updated.epoch)
            if runtime.enabled:
                await self._reload_runtime(runtime)
            else:
                try:
                    await runtime.fiber.dispose()
                except Exception as exc:
                    runtime.fiber.quarantine(str(exc))
                    runtime.status = "quarantined"
                    runtime.error = str(exc)
                    raise PluginValidationError(str(exc)) from exc
                runtime.status = "disabled"
            return self._public_view(runtime)

    async def _reload_runtime(self, runtime: _Runtime) -> None:
        store = self._generation_store(runtime.plugin_id)
        try:
            current = await asyncio.to_thread(store.current)
            if current is None:
                raise PluginValidationError("current generation is missing")
            if current.digest != runtime.generation.digest:
                raise PluginValidationError("current generation changed unexpectedly")
            self._inspect(current.path)
            manifest = self._load_manifest(current.path / "qmx-plugin.yaml")
            if self.patch_store.approved(runtime.plugin_id) not in (None, current.digest):
                raise PluginValidationError("installed digest is not the approved generation")
            await runtime.fiber.dispose()
            runtime.fiber = PluginFiber(runtime.plugin_id)
            runtime.card_assets.clear()
            if runtime.enabled:
                await self._mount(runtime)
            else:
                runtime.status = "disabled"
        except BaseException as exc:
            try:
                await runtime.fiber.dispose()
            except Exception:
                pass
            runtime.fiber.quarantine(str(exc))
            runtime.status = "quarantined"
            runtime.error = str(exc)
            raise

    async def reload_plugin(self, plugin_id: str, expected_revision: int | None = None) -> dict[str, Any]:
        async with self._lock:
            runtime = self._runtime(plugin_id)
            self._check_revision(runtime, expected_revision)
            runtime.config_epoch += 1
            await self._reload_runtime(runtime)
            return self._public_view(runtime)

    async def rollback_plugin(self, plugin_id: str, expected_revision: int | None = None) -> dict[str, Any]:
        async with self._lock:
            runtime = self._runtime(plugin_id)
            self._check_revision(runtime, expected_revision)
            store = self._generation_store(plugin_id)
            current = await asyncio.to_thread(store.current)
            if current is None or current.previous_digest is None:
                raise PluginConflictError("No previous generation is available")
            try:
                generation = await asyncio.to_thread(store.rollback, repair=False)
                manifest = self._load_manifest(generation.path / "qmx-plugin.yaml")
                self._inspect(generation.path)
                self._validate_tier_zero(manifest, generation.path)
            except Exception as exc:
                try:
                    await asyncio.to_thread(self._restore_current, store, current)
                except Exception:
                    pass
                raise PluginValidationError(str(exc)) from exc
            old = (runtime.generation, runtime.manifest, runtime.fiber, runtime.status, runtime.config_epoch, runtime.previous_digest)
            runtime.status = "inactive"
            try:
                await runtime.fiber.dispose()
            except Exception as exc:
                await asyncio.to_thread(self._restore_current, store, current)
                runtime.fiber.quarantine(str(exc))
                runtime.status = "quarantined"
                runtime.error = str(exc)
                raise PluginValidationError(str(exc)) from exc
            runtime.generation = generation
            runtime.manifest = manifest
            runtime.previous_digest = current.digest
            runtime.fiber = PluginFiber(plugin_id)
            runtime.card_assets.clear()
            runtime.config_epoch += 1
            try:
                patch_update = await self.patch_store.update(
                    plugin_id, expected_revision=runtime.revision,
                    approved_sha256=generation.digest, manifest=manifest,
                )
                runtime.revision = patch_update.revision
                runtime.config_epoch = patch_update.epoch
                await self._apply_patch(runtime, epoch=runtime.config_epoch)
                if runtime.enabled:
                    await self._mount(runtime)
                else:
                    runtime.status = "disabled"
            except BaseException as exc:
                try:
                    await runtime.fiber.dispose()
                    await asyncio.to_thread(self._restore_current, store, current)
                    (runtime.generation, runtime.manifest, runtime.fiber, runtime.status,
                     runtime.config_epoch, runtime.previous_digest) = old
                    runtime.revision = self.revision
                    try:
                        restore_patch = await self.patch_store.update(
                            plugin_id, expected_revision=runtime.revision,
                            approved_sha256=current.digest, manifest=runtime.manifest,
                        )
                        runtime.revision = restore_patch.revision
                    except Exception:
                        pass
                    if old[3] == "active":
                        await self._mount(runtime)
                except Exception as restore_exc:
                    runtime.status = "quarantined"
                    runtime.fiber.quarantine(str(restore_exc))
                    runtime.error = str(restore_exc)
                    raise PluginValidationError(str(restore_exc)) from restore_exc
                raise
            await asyncio.to_thread(store.repair_orphans)
            return self._public_view(runtime)

    async def uninstall_plugin(self, plugin_id: str, expected_revision: int | None = None) -> dict[str, Any]:
        async with self._lock:
            runtime = self._runtime(plugin_id)
            self._check_revision(runtime, expected_revision)
            runtime.status = "inactive"
            try:
                await runtime.fiber.dispose()
            except Exception as exc:
                runtime.fiber.quarantine(str(exc))
                runtime.status = "quarantined"
                runtime.error = str(exc)
                raise PluginValidationError(str(exc)) from exc
            try:
                await self.patch_store.delete_plugin(
                    plugin_id, expected_revision=runtime.revision, manifest=runtime.manifest
                )
            except PluginPatchConflict as exc:
                raise PluginConflictError(str(exc)) from exc
            plugin_dir = self.plugins_root / plugin_id
            await asyncio.to_thread(shutil.rmtree, plugin_dir, True)
            self._runtimes.pop(plugin_id, None)
            self._generation_stores.pop(plugin_id, None)
            self._skill_dirs.pop(plugin_id, None)
            return {"plugin_id": plugin_id, "uninstalled": True}

    def resolve_command(self, text: str) -> Any:
        return self.commands.resolve_command(text)

    async def execute_command(self, resolved: Any, arguments: Any, context: Any) -> Any:
        if not isinstance(resolved, SlashCommandSpec) and not hasattr(resolved, "handler"):
            raise PluginValidationError("resolved command is invalid")
        if resolved.plugin_id is not None:
            runtime = self._runtime(resolved.plugin_id)
            if not runtime.active:
                raise PluginConflictError("Plugin is not active")
            if (
                resolved.generation_hash != runtime.generation.digest
                or resolved.config_epoch != runtime.config_epoch
            ):
                raise PluginConflictError("Command activation snapshot is stale")
        if arguments is None:
            arguments = getattr(resolved, "arguments", ())
        if isinstance(arguments, (str, bytes)) or not isinstance(arguments, (list, tuple)):
            raise PluginValidationError("command arguments must be a list")
        args = list(arguments)
        return await _value(resolved.handler(resolved, args, context))
