from __future__ import annotations

from typing import Optional

from brain.config import AppConfig
from brain.tools.ask_user import AskUserTool
from brain.tools.base import Tool, ToolExecutionContext, ToolResult, ToolTraceStep
from brain.tools.registry import ToolExpandTool
from brain.tools.bg_task_tools import (
    BgTaskCancelTool,
    BgTaskInspectTool,
    BgTaskListTool,
    BgTaskSubmitTool,
)
from brain.tools.browser_tools import (
    BrowserActTool,
    BrowserExtractTool,
    BrowserHandoffTool,
    BrowserOpenTool,
    BrowserSnapshotTool,
)
from brain.tools.clipboard_tool import ClipboardTool
from brain.tools.doc_tools import (
    DocGenerateTool,
    DocInspectTool,
    DocMatchRenameTool,
    DocRenameTool,
    PDFOpsTool,
    SheetTransformTool,
)
from brain.tools.desktop_io import (
    BatchPathContextStore,
    FinderGetSelectionTool,
    InboxScanTool,
    actions_for_media_type,
    build_path_manifest,
    execute_desktop_action,
    infer_media_type,
    is_sensitive_path,
)
from brain.tools.executor import ToolExecutor, ToolLoopResult
from brain.tools.history_tool import MemorySearchTool, WorkHistoryInspectTool
from brain.tools.image_gen import ImageGenerationTool
from brain.tools.image_search import (
    CompositeImageSearchProvider,
    ImageSearchTool,
    TavilyImageSearchProvider,
)
from brain.tools.macos_apps import (
    MacOSBrowserTabsTool,
    MacOSCalendarCreateTool,
    MacOSCalendarListTool,
    MacOSMailDraftTool,
    MacOSMailSearchTool,
    MacOSNotesCreateTool,
    MacOSNotesSearchTool,
    MacOSRemindersCreateTool,
    MacOSRemindersListTool,
)
from brain.tools.mcp_client import MCPClientManager, MCPServerStatus, MCPToolAdapter
from brain.tools.mcp_oauth import FileTokenStorage, MCPOAuthCoordinator
from brain.tools.registry import ToolRegistry
from brain.tools.orchestration_tools import (
    TaskCancelTool,
    TaskDispatchTool,
    TaskFollowupTool,
    TaskInspectTool,
)
from brain.tools.python_sandbox import PythonSandboxTool
from brain.tools.scheduler_tool import CancelTaskTool, ListTasksTool, ScheduleTaskTool
from brain.tools.screen_tool import ScreenUnderstandTool
from brain.tools.sheet_tools import (
    DocInsertSheetEmbedTool,
    SheetControlViewTool,
    SheetCreateTaskBoardTool,
    SheetLinkDocTool,
    SheetProposeDiffTool,
    SheetAggregateTool,
    SheetQueryTool,
    SheetReadTool,
    SheetRunRowTaskTool,
    SheetRunScriptTool,
    SheetSaveViewTool,
    SheetScriptSaveTool,
    WorkbookConvertModeTool,
    WorkbookHighlightTool,
    WorkbookInspectLayoutTool,
    WorkbookProposeEditsTool,
    WorkbookReadRangeTool,
)
from brain.tools.shell_tool import ShellTool
from brain.tools.skill_tools import (
    SkillDiscoverTool,
    SkillInstallTool,
    SkillLoadTool,
    SkillManageTool,
)
from brain.tools.surface_tools import DocProposeDiffTool
from brain.tools.trace_tools import TraceInspectTool
from brain.tools.trigger_tools import TriggerManageTool
from brain.tools.ui_control import OpenQimingxingUITool
from brain.tools.ui_surface_tool import RenderUISurfaceTool
from brain.tools.vein_tools import (
    VeinMutateNodeTool,
    VeinResourceContextTool,
    VeinSearchTool,
)
from brain.tools.wiki_tools import (
    JournalAppendTool,
    WikiCompileTool,
    WikiCreateDocTool,
    WikiNeighborsTool,
    WikiReadTool,
    WikiSearchTool,
    WikiUpdateDocTool,
)
from brain.tools.web_search import (
    DeepSeekSearchProvider,
    MultiSearchProvider,
    SearchProvider,
    TavilySearchProvider,
    WebFetchTool,
    WebSearchTool,
    build_search_provider,
)
from brain.utils import truncate_head_tail


def build_default_tool_registry(
    config: AppConfig,
    *,
    search_provider: Optional[SearchProvider] = None,
) -> ToolRegistry:
    """Build the default Stage 5 ToolRegistry according to AppConfig.tools."""
    registry = ToolRegistry()
    if not config.tools.enabled:
        return registry

    registry.register(ToolExpandTool(registry))
    if config.tools.web_search.enabled:
        provider = search_provider or build_search_provider(config.tools.web_search)
        registry.register(WebSearchTool(config.tools.web_search, provider=provider))
        registry.register(WebFetchTool(config.tools.web_search, provider=provider))

    if config.tools.image_search.enabled:
        registry.register(ImageSearchTool(config.tools.image_search))

    if config.tools.image_gen.enabled:
        registry.register(ImageGenerationTool(config.tools.image_gen))

    if config.tools.shell.enabled:
        registry.register(ShellTool(config.tools.shell))

    if config.tools.python_sandbox.enabled:
        registry.register(PythonSandboxTool(config.tools.python_sandbox))

    if config.wiki.enabled:
        registry.register(WikiSearchTool())
        registry.register(WikiReadTool())
        registry.register(WikiNeighborsTool())
        registry.register(JournalAppendTool())
        registry.register(WikiCompileTool())
        registry.register(WikiCreateDocTool())
        registry.register(WikiUpdateDocTool())

    if getattr(getattr(config.tools, "compat_skills", None), "enabled", True):
        from brain.skills.local_tools import LocalSkillDiscoverTool, LocalSkillLoadTool

        registry.register(LocalSkillDiscoverTool())
        registry.register(LocalSkillLoadTool())

    if config.tools.external_skills.enabled:
        registry.register(SkillDiscoverTool())
        registry.register(SkillLoadTool())
        registry.register(SkillInstallTool())
        registry.register(SkillManageTool())

    registry.register(ClipboardTool())
    registry.register(FinderGetSelectionTool(
        max_paths=config.batch_context.max_paths,
        max_tree_depth=config.batch_context.max_tree_depth,
    ))
    registry.register(InboxScanTool(config))
    registry.register(MemorySearchTool())
    registry.register(WorkHistoryInspectTool())
    registry.register(ScreenUnderstandTool())
    registry.register(TraceInspectTool())
    registry.register(DocInspectTool())
    registry.register(SheetReadTool())
    registry.register(SheetAggregateTool())
    registry.register(SheetQueryTool())
    registry.register(SheetControlViewTool())
    registry.register(SheetSaveViewTool())
    registry.register(SheetProposeDiffTool())
    registry.register(SheetRunScriptTool())
    registry.register(SheetScriptSaveTool())
    registry.register(WorkbookInspectLayoutTool())
    registry.register(WorkbookReadRangeTool())
    registry.register(WorkbookHighlightTool())
    registry.register(WorkbookProposeEditsTool())
    registry.register(WorkbookConvertModeTool())
    registry.register(DocInsertSheetEmbedTool())
    registry.register(SheetLinkDocTool())
    registry.register(SheetCreateTaskBoardTool())
    registry.register(SheetRunRowTaskTool())
    registry.register(SheetTransformTool())
    registry.register(PDFOpsTool())
    registry.register(DocGenerateTool())
    registry.register(DocRenameTool())
    registry.register(DocMatchRenameTool())
    registry.register(BrowserOpenTool())
    registry.register(BrowserSnapshotTool())
    registry.register(BrowserActTool())
    registry.register(BrowserExtractTool())
    registry.register(BrowserHandoffTool())
    registry.register(AskUserTool())
    registry.register(OpenQimingxingUITool())
    registry.register(RenderUISurfaceTool())
    registry.register(ScheduleTaskTool())
    registry.register(ListTasksTool())
    registry.register(CancelTaskTool())
    registry.register(TriggerManageTool())
    if config.background_tasks.enabled:
        registry.register(BgTaskSubmitTool())
        registry.register(BgTaskListTool())
        registry.register(BgTaskCancelTool())
        registry.register(BgTaskInspectTool())
        registry.register(TaskDispatchTool())
        registry.register(TaskFollowupTool())
        registry.register(TaskInspectTool())
        registry.register(TaskCancelTool())
    registry.register(MacOSNotesSearchTool())
    registry.register(MacOSNotesCreateTool())
    registry.register(MacOSCalendarListTool())
    registry.register(MacOSCalendarCreateTool())
    registry.register(MacOSRemindersListTool())
    registry.register(MacOSRemindersCreateTool())
    registry.register(MacOSBrowserTabsTool())
    registry.register(MacOSMailSearchTool())
    registry.register(MacOSMailDraftTool())
    registry.register(DocProposeDiffTool())
    registry.register(VeinSearchTool())
    registry.register(VeinResourceContextTool())
    registry.register(VeinMutateNodeTool())
    return registry


__all__ = [
    "AskUserTool",
    "BatchPathContextStore",
    "BgTaskCancelTool",
    "BgTaskInspectTool",
    "BgTaskListTool",
    "BgTaskSubmitTool",
    "BrowserActTool",
    "BrowserExtractTool",
    "BrowserHandoffTool",
    "BrowserOpenTool",
    "BrowserSnapshotTool",
    "CancelTaskTool",
    "ClipboardTool",
    "DeepSeekSearchProvider",
    "DocGenerateTool",
    "DocInspectTool",
    "DocMatchRenameTool",
    "DocProposeDiffTool",
    "DocRenameTool",
    "FinderGetSelectionTool",
    "FileTokenStorage",
    "ImageSearchTool",
    "InboxScanTool",
    "TaskCancelTool",
    "TaskDispatchTool",
    "TaskFollowupTool",
    "TaskInspectTool",
    "TraceInspectTool",
    "TriggerManageTool",
    "ListTasksTool",
    "MCPClientManager",
    "MCPOAuthCoordinator",
    "MCPServerStatus",
    "MCPToolAdapter",
    "MacOSBrowserTabsTool",
    "MacOSCalendarCreateTool",
    "MacOSCalendarListTool",
    "MacOSMailDraftTool",
    "MacOSMailSearchTool",
    "MacOSNotesCreateTool",
    "MacOSNotesSearchTool",
    "MacOSRemindersCreateTool",
    "MacOSRemindersListTool",
    "OpenQimingxingUITool",
    "RenderUISurfaceTool",
    "PDFOpsTool",
    "ScheduleTaskTool",
    "ScreenUnderstandTool",
    "SearchProvider",
    "SheetControlViewTool",
    "SheetProposeDiffTool",
    "SheetAggregateTool",
    "SheetQueryTool",
    "SheetReadTool",
    "SheetSaveViewTool",
    "SheetRunScriptTool",
    "SheetScriptSaveTool",
    "WorkbookHighlightTool",
    "WorkbookInspectLayoutTool",
    "WorkbookConvertModeTool",
    "WorkbookProposeEditsTool",
    "WorkbookReadRangeTool",
    "DocInsertSheetEmbedTool",
    "SheetCreateTaskBoardTool",
    "SheetLinkDocTool",
    "SheetRunRowTaskTool",
    "SheetTransformTool",
    "ShellTool",
    "PythonSandboxTool",
    "SkillDiscoverTool",
    "SkillLoadTool",
    "SkillInstallTool",
    "SkillManageTool",
    "WikiSearchTool",
    "WikiReadTool",
    "WikiNeighborsTool",
    "JournalAppendTool",
    "WikiCompileTool",
    "WikiCreateDocTool",
    "WikiUpdateDocTool",
    "VeinSearchTool",
    "VeinResourceContextTool",
    "VeinMutateNodeTool",
    "Tool",
    "ToolExecutionContext",
    "ToolExecutor",
    "ToolLoopResult",
    "ToolRegistry",
    "ToolResult",
    "ToolTraceStep",
    "CompositeImageSearchProvider",
    "ImageGenerationTool",
    "TavilyImageSearchProvider",
    "TavilySearchProvider",
    "MultiSearchProvider",
    "WebFetchTool",
    "WebSearchTool",
    "build_search_provider",
    "MemorySearchTool",
    "WorkHistoryInspectTool",
    "actions_for_media_type",
    "build_default_tool_registry",
    "build_path_manifest",
    "execute_desktop_action",
    "infer_media_type",
    "is_sensitive_path",
    "truncate_head_tail",
]
