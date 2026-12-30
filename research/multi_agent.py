"""Multi-Agent Autonomous Developer Team facade.

Delegates implementation to cohesive internal submodules under ``research._multi_agent_pkg``
while preserving full public and internal symbol compatibility on ``research.multi_agent``.
"""

from __future__ import annotations

from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._multi_agent_pkg import (
    collaborative as _ma_collaborative,
)
from research._multi_agent_pkg import (
    office as _ma_office,
)
from research._multi_agent_pkg import (
    policy as _ma_policy,
)
from research._multi_agent_pkg import (
    workflows as _ma_workflows,
)
from research._multi_agent_pkg.collaborative import _MultiAgentCollaborativeMixin
from research._multi_agent_pkg.office import _MultiAgentOfficeMixin
from research._multi_agent_pkg.policy import (
    _DEFAULT_SKILL_DISTILLER as _DEFAULT_SKILL_DISTILLER,
)
from research._multi_agent_pkg.policy import (
    _DEFAULT_SKILL_DISTILLER_LOCK as _DEFAULT_SKILL_DISTILLER_LOCK,
)
from research._multi_agent_pkg.policy import (
    _MAX_DISCOVERY_BYTES as _MAX_DISCOVERY_BYTES,
)
from research._multi_agent_pkg.policy import (
    _UNTRUSTED_MARKER_RE as _UNTRUSTED_MARKER_RE,
)
from research._multi_agent_pkg.policy import (
    AGENT_CAPABILITY_CARDS as AGENT_CAPABILITY_CARDS,
)
from research._multi_agent_pkg.policy import (
    SYNC_TOOL_NAME as SYNC_TOOL_NAME,
)
from research._multi_agent_pkg.policy import (
    AgentMessage as AgentMessage,
)
from research._multi_agent_pkg.policy import (
    BudgetPolicy as BudgetPolicy,
)
from research._multi_agent_pkg.policy import (
    CRASHTracker as CRASHTracker,
)
from research._multi_agent_pkg.policy import (
    Grant as Grant,
)
from research._multi_agent_pkg.policy import (
    OfficeControlPlane as OfficeControlPlane,
)
from research._multi_agent_pkg.policy import (
    ParaMemoryStore as ParaMemoryStore,
)
from research._multi_agent_pkg.policy import (
    PermissionDenied as PermissionDenied,
)
from research._multi_agent_pkg.policy import (
    PureWindowsPath as PureWindowsPath,
)
from research._multi_agent_pkg.policy import (
    RadialExplorer as RadialExplorer,
)
from research._multi_agent_pkg.policy import (
    Risk as Risk,
)
from research._multi_agent_pkg.policy import (
    SkillDistiller as SkillDistiller,
)
from research._multi_agent_pkg.policy import (
    SubconsciousBlackboard as SubconsciousBlackboard,
)
from research._multi_agent_pkg.policy import (
    TeamRoleModelRegistry as TeamRoleModelRegistry,
)
from research._multi_agent_pkg.policy import (
    ThoughtGraph as ThoughtGraph,
)
from research._multi_agent_pkg.policy import (
    TicketBoard as TicketBoard,
)
from research._multi_agent_pkg.policy import (
    Tool as Tool,
)
from research._multi_agent_pkg.policy import (
    ToolBroker as ToolBroker,
)
from research._multi_agent_pkg.policy import (
    ToolRequest as ToolRequest,
)
from research._multi_agent_pkg.policy import (
    _atomic_write_text as _atomic_write_text,
)
from research._multi_agent_pkg.policy import (
    _contains_untrusted_marker as _contains_untrusted_marker,
)
from research._multi_agent_pkg.policy import (
    _get_default_skill_distiller as _get_default_skill_distiller,
)
from research._multi_agent_pkg.policy import (
    _has_usable_cloud_models as _has_usable_cloud_models,
)
from research._multi_agent_pkg.policy import (
    _is_cloud_model_name as _is_cloud_model_name,
)
from research._multi_agent_pkg.policy import (
    _is_internet_allowed_safely as _is_internet_allowed_safely,
)
from research._multi_agent_pkg.policy import (
    _is_safe_readable_workspace_file as _is_safe_readable_workspace_file,
)
from research._multi_agent_pkg.policy import (
    _shared_atomic_write_text as _shared_atomic_write_text,
)
from research._multi_agent_pkg.policy import (
    _validate_relative_sync_path as _validate_relative_sync_path,
)
from research._multi_agent_pkg.policy import (
    _validate_workspace_dir as _validate_workspace_dir,
)
from research._multi_agent_pkg.policy import (
    assess_team_execution_policy as assess_team_execution_policy,
)
from research._multi_agent_pkg.policy import (
    ast_guard as ast_guard,
)
from research._multi_agent_pkg.policy import (
    build_agent_persona_context as build_agent_persona_context,
)
from research._multi_agent_pkg.policy import (
    classify_nexus_runbook as classify_nexus_runbook,
)
from research._multi_agent_pkg.policy import (
    discover_available_models as discover_available_models,
)
from research._multi_agent_pkg.policy import (
    extract_structured_verdict as extract_structured_verdict,
)
from research._multi_agent_pkg.policy import (
    format_nexus_handoff as format_nexus_handoff,
)
from research._multi_agent_pkg.policy import (
    format_role_cognitive_prompt as format_role_cognitive_prompt,
)
from research._multi_agent_pkg.policy import (
    get_role_agent_card as get_role_agent_card,
)
from research._multi_agent_pkg.policy import (
    ingest as ingest,
)
from research._multi_agent_pkg.policy import (
    make_project_sync_broker as make_project_sync_broker,
)
from research._multi_agent_pkg.policy import (
    net_guard as net_guard,
)
from research._multi_agent_pkg.policy import (
    resolve_agent_mentions as resolve_agent_mentions,
)
from research._multi_agent_pkg.workflows import _MultiAgentWorkflowsMixin


class MultiAgentTeam(
    _MultiAgentCollaborativeMixin,
    _MultiAgentWorkflowsMixin,
    _MultiAgentOfficeMixin,
):
    """Autonomous multi-agent developer team coordinating PM, Dev, Specialist, and QA roles."""


_enable_facade_sync(
    __name__,
    (_ma_policy, _ma_office, _ma_workflows, _ma_collaborative),
)
