from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Set, Tuple

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from brain.tickets.models import TicketMandate
    from brain.worker import WorkerMandate

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

ThinkingEffort = Literal["off", "low", "medium", "high"]
ShellPolicy = Literal["deny", "safe_only", "confirm"]
SurfaceWritePolicy = Literal["read_only", "propose_diff", "direct"]
BrowserMode = Literal["isolated", "live"]
DefaultSurface = Literal["chat_report", "live_doc", "live_sheet", "file_bundle"]


class WorkerTriggersSpec(BaseModel):
    mentions: List[str] = Field(default_factory=list)
    auto_dispatch_keywords: List[str] = Field(default_factory=list)
    schedule_cron: str = ""


class WorkerIdentitySpec(BaseModel):
    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=80)
    icon: str = Field(default="cpu.fill", max_length=64)
    accent_color: str = Field(default="blue", max_length=32)
    description: str = Field(default="", max_length=300)
    enabled: bool = True
    builtin: bool = False
    triggers: WorkerTriggersSpec = Field(default_factory=WorkerTriggersSpec)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        clean = str(value or "").strip().lower()
        if not SLUG_RE.fullmatch(clean):
            raise ValueError(
                "Worker slug 仅允许小写字母、数字、下划线或短横线，且须以字母或数字开头"
            )
        return clean


class WorkerModelSpec(BaseModel):
    profile_name: str = Field(default="", max_length=120)
    thinking_effort: ThinkingEffort = "medium"
    max_steps: int = Field(default=16, ge=1, le=64)
    max_reworks: int = Field(default=1, ge=0, le=3)
    max_wall_seconds: int = Field(default=300, ge=30, le=3600)
    max_cost_cny: float = Field(default=2.0, ge=0.0, le=100.0)


class WorkerMandateSpec(BaseModel):
    allowed_paths: List[str] = Field(default_factory=list)
    allow_network: bool = True
    shell_policy: ShellPolicy = "deny"
    surface_write_policy: SurfaceWritePolicy = "propose_diff"
    browser_mode: BrowserMode = "isolated"
    allowed_domains: List[str] = Field(default_factory=list)
    require_approval_risks: List[str] = Field(
        default_factory=lambda: ["high", "destructive"]
    )


class WorkerToolsSpec(BaseModel):
    allowed_packs: List[str] = Field(default_factory=list)
    enable_tools: List[str] = Field(default_factory=list)
    disable_tools: List[str] = Field(default_factory=list)
    pinned_skills: List[str] = Field(default_factory=list)
    mcp_servers: List[str] = Field(default_factory=list)
    plugins: List[str] = Field(default_factory=list)
    disable_plugins: List[str] = Field(default_factory=list)

    def resolved_tool_names(self, *, shell_policy: ShellPolicy = "deny") -> List[str]:
        """Return a deterministic, sorted tool list (KV/Prefix Cache safe)."""
        from brain.worker import WORKER_PACK_TOOLS

        allowed: Set[str] = {"ask_user"}
        for pack in self.allowed_packs:
            clean = str(pack or "").strip()
            if clean in WORKER_PACK_TOOLS:
                allowed.update(WORKER_PACK_TOOLS[clean])
        for tool_name in self.enable_tools:
            clean = str(tool_name or "").strip()
            if clean:
                allowed.add(clean)
        for tool_name in self.disable_tools:
            allowed.discard(str(tool_name or "").strip())
        if shell_policy == "deny":
            allowed.discard("shell_exec")
        return sorted(allowed)


class WorkerOutputSpec(BaseModel):
    default_surface: DefaultSurface = "chat_report"
    doc_template: str = Field(default="", max_length=2000)
    sheet_target: str = Field(default="", max_length=200)
    sheet_schema_columns: List[str] = Field(default_factory=list)
    system_instructions: str = Field(default="", max_length=4000)


class WorkerVerifierSpec(BaseModel):
    require_source_urls: bool = False
    require_non_empty_sections: List[str] = Field(default_factory=list)
    required_columns: List[str] = Field(default_factory=list)
    check_formulas: bool = False
    acceptance_criteria: List[str] = Field(default_factory=list)


class WorkerSpec(BaseModel):
    """Unified 6-module declarative specification for a Qimingxing Worker."""

    version: int = Field(default=2, ge=1)
    identity: WorkerIdentitySpec
    model: WorkerModelSpec = Field(default_factory=WorkerModelSpec)
    mandate: WorkerMandateSpec = Field(default_factory=WorkerMandateSpec)
    tools: WorkerToolsSpec = Field(default_factory=WorkerToolsSpec)
    output: WorkerOutputSpec = Field(default_factory=WorkerOutputSpec)
    verifier: WorkerVerifierSpec = Field(default_factory=WorkerVerifierSpec)

    @property
    def slug(self) -> str:
        return self.identity.slug

    def validate_references(self) -> None:
        """Validate pack and tool names against current Worker capability registry."""
        from brain.worker import WORKER_PACK_TOOLS

        for pack in self.tools.allowed_packs:
            if pack.startswith("mcp:"):
                continue
            if pack.startswith("plugin:") and SLUG_RE.fullmatch(pack[7:]):
                continue
            if pack not in WORKER_PACK_TOOLS:
                raise ValueError(f"未知 Worker 能力包: {pack}")
        for plugin_id in self.tools.plugins:
            if not SLUG_RE.fullmatch(plugin_id):
                raise ValueError(f"无效插件 ID: {plugin_id}")
        for plugin_id in self.tools.disable_plugins:
            if not SLUG_RE.fullmatch(plugin_id):
                raise ValueError(f"无效禁用插件 ID: {plugin_id}")
        known_tools: Set[str] = {
            t for pack_tools in WORKER_PACK_TOOLS.values() for t in pack_tools
        }
        known_tools.update({"ask_user", "plan_update"})
        for name in [*self.tools.enable_tools, *self.tools.disable_tools]:
            if name.startswith("mcp__"):
                continue
            if "__" in name and SLUG_RE.fullmatch(name.split("__", 1)[0]) and SLUG_RE.fullmatch(name.split("__", 1)[1]):
                continue
            if name not in known_tools:
                raise ValueError(f"未知工具名称: {name}")
        if self.mandate.browser_mode == "live" and not self.mandate.allowed_domains:
            raise ValueError("browser_mode=live 时必须填写非空的 allowed_domains")

    def to_worker_mandate(
        self,
        *,
        origin: str = "explicit_user",
        extra_writable_paths: Optional[List[str]] = None,
    ) -> "WorkerMandate":
        from brain.worker import WorkerMandate

        packs = list(self.tools.allowed_packs)
        for plugin_id in self.tools.plugins:
            tag = f"plugin:{plugin_id}"
            if tag not in packs:
                packs.append(tag)
        for server in self.tools.mcp_servers:
            tag = f"mcp:{server}"
            if tag not in packs:
                packs.append(tag)
        writable = list(self.mandate.allowed_paths)
        for path in extra_writable_paths or []:
            if path and path not in writable:
                writable.append(path)
        return WorkerMandate(
            origin=origin,
            allowed_packs=packs,
            writable_paths=writable,
            max_steps=self.model.max_steps,
            max_reworks=self.model.max_reworks,
            max_cost_cny=self.model.max_cost_cny,
            max_wall_seconds=self.model.max_wall_seconds,
            allow_network=self.mandate.allow_network,
            shell_policy=self.mandate.shell_policy,
            surface_write_policy=self.mandate.surface_write_policy,
            browser_mode=self.mandate.browser_mode,
            allowed_domains=list(self.mandate.allowed_domains),
            require_approval_risks=list(self.mandate.require_approval_risks),
        )

    def to_ticket_mandate(self, *, goal: str, origin: str = "explicit_user") -> "TicketMandate":
        from brain.tickets.models import TicketMandate

        wm = self.to_worker_mandate(origin=origin)
        return TicketMandate.from_worker_mandate(
            wm,
            worker_slug=self.identity.slug,
            goal=goal,
        )

    def effective_acceptance_criteria(self) -> List[str]:
        criteria = list(self.verifier.acceptance_criteria)
        if self.verifier.require_source_urls:
            criteria.append("交付内容必须包含可点击的真实来源 URL")
        if self.verifier.required_columns:
            criteria.append(
                "表格产物必须包含必填列: " + ", ".join(self.verifier.required_columns)
            )
        if self.verifier.check_formulas:
            criteria.append("表格公式字段不得出现 #REF! / #DIV/0! / #VALUE! 错误")
        for sec in self.verifier.require_non_empty_sections:
            criteria.append(f"必须包含非空章节: {sec}")
        return list(dict.fromkeys(c for c in criteria if c.strip()))

    def verify_output(
        self,
        summary: str,
        *,
        sheet_columns: Optional[List[str]] = None,
    ) -> Tuple[bool, List[str]]:
        """Deterministic Verifier checks defined by the WorkerSpec."""
        issues: List[str] = []
        text = str(summary or "").strip()
        if not text:
            issues.append("最终输出为空")
        if self.verifier.require_source_urls:
            if not re.search(r"https?://[^\s)\]>]+", text):
                issues.append("缺少来源 URL（require_source_urls=true）")
        for section in self.verifier.require_non_empty_sections:
            sec = section.strip()
            if not sec:
                continue
            if sec not in text:
                issues.append(f"缺少必填章节: {sec}")
        if self.verifier.required_columns:
            if sheet_columns is not None:
                present = {c.strip() for c in sheet_columns}
                missing = [c for c in self.verifier.required_columns if c.strip() not in present]
            else:
                missing = [c for c in self.verifier.required_columns if c.strip() not in text]
            if missing:
                issues.append("缺少必填列: " + ", ".join(missing))
        if self.verifier.check_formulas:
            if re.search(r"#(?:REF|DIV/0|VALUE|NAME\?|N/A)!", text):
                issues.append("检测到未修复的表格公式错误标记")
        return (len(issues) == 0), issues

    def to_yaml_dict(self) -> Dict[str, Any]:
        return self.model_dump(mode="json")


BUILTIN_WORKERS: Dict[str, WorkerSpec] = {
    "research_analyst": WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="research_analyst",
            name="深度调研员",
            icon="magnifyingglass.circle.fill",
            accent_color="indigo",
            description="联网检索多源一手资料、交叉核验事实并沉淀到活文档或知识库。",
            enabled=True,
            builtin=True,
            triggers=WorkerTriggersSpec(
                mentions=["@调研员", "@research"],
                auto_dispatch_keywords=["竞品调研", "深度调研", "行业报告", "多源对比"],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort="medium",
            max_steps=18,
            max_reworks=1,
            max_wall_seconds=300,
            max_cost_cny=2.5,
        ),
        mandate=WorkerMandateSpec(
            allow_network=True,
            shell_policy="deny",
            surface_write_policy="propose_diff",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=["web_research", "knowledge_wiki"],
            disable_tools=["web_image_search"],
        ),
        output=WorkerOutputSpec(
            default_surface="live_doc",
            system_instructions=(
                "优先查阅一手来源与官方文档，每个关键数据或结论必须附带真实可访问的 URL；"
                "若存在口径差异或时间差，显式标注来源日期与差异点。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            require_source_urls=True,
            acceptance_criteria=["结论清晰、数据有明确来源链接"],
        ),
    ),
    "doc_secretary": WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="doc_secretary",
            name="办公文档秘书",
            icon="doc.text.fill",
            accent_color="blue",
            description="处理 PDF、Word、Excel 整理与批量重命名，禁止 shell 兜底，严守目录边界。",
            enabled=True,
            builtin=True,
            triggers=WorkerTriggersSpec(
                mentions=["@文档秘书", "@doc"],
                auto_dispatch_keywords=["发票重命名", "整理PDF", "批量改名", "生成Word"],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort="low",
            max_steps=16,
            max_reworks=1,
            max_wall_seconds=300,
            max_cost_cny=1.5,
        ),
        mandate=WorkerMandateSpec(
            allow_network=False,
            shell_policy="deny",
            surface_write_policy="propose_diff",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=["doc_office"],
            disable_tools=["shell_exec"],
        ),
        output=WorkerOutputSpec(
            default_surface="file_bundle",
            system_instructions=(
                "只修改授权输出目录中的文件，绝不覆盖原始文件；"
                "发票或凭证按表格键值重命名优先使用 doc_match_rename 一步完成。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            acceptance_criteria=[
                "所有产物均落在授权目录且可正常打开",
                "未覆盖或破坏源文件",
            ]
        ),
    ),
    "sheet_architect": WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="sheet_architect",
            name="智能表分析师",
            icon="tablecells.fill",
            accent_color="green",
            description="面向智能表的结构化建模、数据清洗、公式核验与汇总分析。",
            enabled=True,
            builtin=True,
            triggers=WorkerTriggersSpec(
                mentions=["@表格师", "@sheet"],
                auto_dispatch_keywords=["清洗表格", "汇总表", "智能表分析", "公式校验"],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort="medium",
            max_steps=18,
            max_reworks=1,
            max_wall_seconds=300,
            max_cost_cny=2.0,
        ),
        mandate=WorkerMandateSpec(
            allow_network=False,
            shell_policy="deny",
            surface_write_policy="propose_diff",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=["doc_office", "knowledge_wiki"],
            disable_tools=["shell_exec"],
        ),
        output=WorkerOutputSpec(
            default_surface="live_sheet",
            system_instructions=(
                "优先读取表结构再提出 diff 变更；数值汇总通过公式或脚本精确计算，严禁口算或估算。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            check_formulas=True,
            acceptance_criteria=["表头与字段类型保持一致", "所有计算指标可复算"],
        ),
    ),
    "code_craftsman": WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="code_craftsman",
            name="代码与脚本工程师",
            icon="chevron.left.forwardslash.chevron.right",
            accent_color="orange",
            description="在隔离 Git Worktree 中编写、重构与验证 Python/自动化脚本，支持一键 Diff 合并与回滚。",
            enabled=True,
            builtin=True,
            triggers=WorkerTriggersSpec(
                mentions=["@工程师", "@code"],
                auto_dispatch_keywords=["写脚本", "重构代码", "排查报错", "自动化脚本"],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort="high",
            max_steps=24,
            max_reworks=2,
            max_wall_seconds=480,
            max_cost_cny=3.5,
        ),
        mandate=WorkerMandateSpec(
            allow_network=False,
            shell_policy="safe_only",
            surface_write_policy="direct",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=["dev_ops", "doc_office"],
        ),
        output=WorkerOutputSpec(
            default_surface="file_bundle",
            system_instructions=(
                "先读代码再改代码；所有改动在隔离工作树中完成并通过最小验证测试后再提交。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            acceptance_criteria=["改动通过语法与最小功能验证", "未遗留临时调试文件"]
        ),
    ),
    "browser_scout": WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="browser_scout",
            name="浏览器只读采集员",
            icon="safari.fill",
            accent_color="teal",
            description="在隔离浏览器中只读采集公开网页数据，禁止登录、填表或提交写操作。",
            enabled=True,
            builtin=True,
            triggers=WorkerTriggersSpec(
                mentions=["@采集员", "@browser"],
                auto_dispatch_keywords=["网页采集", "抓取页面", "只读浏览"],
            ),
        ),
        model=WorkerModelSpec(
            thinking_effort="low",
            max_steps=16,
            max_reworks=1,
            max_wall_seconds=300,
            max_cost_cny=1.5,
        ),
        mandate=WorkerMandateSpec(
            allow_network=True,
            shell_policy="deny",
            surface_write_policy="propose_diff",
            browser_mode="isolated",
        ),
        tools=WorkerToolsSpec(
            allowed_packs=["browser_auto", "doc_office"],
            disable_tools=["browser_act", "shell_exec"],
        ),
        output=WorkerOutputSpec(
            default_surface="live_doc",
            system_instructions=(
                "只读取公开网页内容并记录访问 URL，禁止提交表单、点击写操作或登录授权。"
            ),
        ),
        verifier=WorkerVerifierSpec(
            require_source_urls=True,
            acceptance_criteria=["仅执行只读访问，未触发写操作或登录"],
        ),
    ),
}
