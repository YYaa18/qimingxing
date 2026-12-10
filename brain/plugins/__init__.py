"""Reversible plugin host, package transactions, secrets, and effect contracts."""

from brain.plugins.command_registry import (
    CORE_COMMAND_NAMES,
    CommandParseError,
    CommandRegistrationError,
    PluginCommandRegistry,
    ResolvedCommand,
    SlashCommandSpec,
)
from brain.plugins.card_actions import CardActionRegistry
from brain.plugins.effects import (
    EffectPolicyError,
    ToolEffect,
    ToolEffectDecision,
    authorize_tool_effect,
    extract_declared_paths,
    parse_path_roles,
    parse_tool_effect,
)
from brain.plugins.generations import (
    CurrentGeneration,
    Generation,
    GenerationError,
    GenerationStore,
    RepairReport,
)
from brain.plugins.compat_hooks_bridge import CompatHooksBridge
from brain.plugins.hook_bus import PluginHookBus
from brain.plugins.http_fetch import SafePluginHttpFetcher
from brain.plugins.kernel import (
    PluginConflictError,
    PluginError,
    PluginKernel,
    PluginNotFoundError,
    PluginValidationError,
)
from brain.plugins.manifest import (
    QmxPluginManifest,
    PluginCardAction,
    PluginManifestError,
    PluginPermissions,
    PluginTool,
    load_manifest,
    validate_schema,
)
from brain.plugins.package import (
    ImportedPackage,
    PackageFile,
    PackageLimits,
    PackageSecurityError,
    import_package,
    inspect_package,
    sanitize_html,
    sanitize_svg,
)
from brain.plugins.patch_store import (
    PluginPatch,
    PluginPatchConflict,
    PluginPatchError,
    PluginPatchState,
    PluginPatchStore,
    PluginPatchUpdate,
)
from brain.plugins.secrets import PLUGIN_SECRET_SERVICE, PluginSecretError, PluginSecrets
from brain.plugins.scope import (
    PluginScopeOverlay,
    ScopedPluginView,
    deserialize_scope_set,
    serialize_scope_set,
)
from brain.plugins.staging import (
    StagingError,
    StagingPreparation,
    StagingRecord,
    StagingStore,
)

__all__ = [
    "CORE_COMMAND_NAMES",
    "CardActionRegistry",
    "CommandParseError",
    "CommandRegistrationError",
    "CompatHooksBridge",
    "CurrentGeneration",
    "EffectPolicyError",
    "Generation",
    "GenerationError",
    "GenerationStore",
    "ImportedPackage",
    "PLUGIN_SECRET_SERVICE",
    "PackageFile",
    "PackageLimits",
    "PackageSecurityError",
    "PluginCommandRegistry",
    "PluginCardAction",
    "PluginConflictError",
    "PluginError",
    "PluginKernel",
    "PluginHookBus",
    "PluginManifestError",
    "PluginNotFoundError",
    "PluginPatch",
    "PluginPatchConflict",
    "PluginPatchError",
    "PluginPatchState",
    "PluginPatchStore",
    "PluginPatchUpdate",
    "PluginPermissions",
    "PluginScopeOverlay",
    "PluginSecretError",
    "PluginSecrets",
    "PluginTool",
    "PluginValidationError",
    "QmxPluginManifest",
    "RepairReport",
    "ResolvedCommand",
    "SafePluginHttpFetcher",
    "ScopedPluginView",
    "SlashCommandSpec",
    "StagingError",
    "StagingPreparation",
    "StagingRecord",
    "StagingStore",
    "ToolEffect",
    "ToolEffectDecision",
    "authorize_tool_effect",
    "deserialize_scope_set",
    "extract_declared_paths",
    "import_package",
    "inspect_package",
    "load_manifest",
    "parse_path_roles",
    "parse_tool_effect",
    "sanitize_html",
    "sanitize_svg",
    "serialize_scope_set",
    "validate_schema",
]
