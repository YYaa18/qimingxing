"""Plugin package transactions, secrets, and declarative effect contracts."""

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
from brain.plugins.secrets import PLUGIN_SECRET_SERVICE, PluginSecretError, PluginSecrets
from brain.plugins.staging import (
    StagingError,
    StagingPreparation,
    StagingRecord,
    StagingStore,
)

__all__ = [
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
    "PluginSecretError",
    "PluginSecrets",
    "RepairReport",
    "StagingError",
    "StagingPreparation",
    "StagingRecord",
    "StagingStore",
    "ToolEffect",
    "ToolEffectDecision",
    "authorize_tool_effect",
    "extract_declared_paths",
    "import_package",
    "inspect_package",
    "parse_path_roles",
    "parse_tool_effect",
    "sanitize_html",
    "sanitize_svg",
]
