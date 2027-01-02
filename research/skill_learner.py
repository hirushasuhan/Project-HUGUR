"""Continuous Skill Learning, Workflow Distillation & Instincts facade.

Delegates implementation to cohesive internal submodules under ``research._skill_learner_pkg``
while preserving full public and internal symbol compatibility on ``research.skill_learner``.
"""

from __future__ import annotations

import hashlib as hashlib
import json as json
import os as os
import re as re
import stat as stat
import threading as threading
import time as time
from collections.abc import Callable as Callable
from collections.abc import Sequence as Sequence
from dataclasses import asdict as asdict
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from pathlib import Path as Path
from typing import Any as Any

from research import ephemeral_policy as ephemeral_policy
from research import ingest as ingest
from research import path_security as path_security
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._skill_learner_pkg import catalog as _sl_catalog
from research._skill_learner_pkg import distiller as _sl_distiller
from research._skill_learner_pkg import workflow as _sl_workflow
from research._skill_learner_pkg.catalog import (
    AGENCY_SPECIALIST_SKILLS as AGENCY_SPECIALIST_SKILLS,
)
from research._skill_learner_pkg.catalog import (
    NEXUS_RUNBOOKS as NEXUS_RUNBOOKS,
)
from research._skill_learner_pkg.catalog import (
    InstinctRecord as InstinctRecord,
)
from research._skill_learner_pkg.catalog import (
    LearnedSkillSummary as LearnedSkillSummary,
)
from research._skill_learner_pkg.catalog import (
    classify_nexus_runbook as classify_nexus_runbook,
)
from research._skill_learner_pkg.catalog import (
    compute_project_scope_id as compute_project_scope_id,
)
from research._skill_learner_pkg.catalog import (
    format_nexus_handoff as format_nexus_handoff,
)
from research._skill_learner_pkg.distiller import (
    SkillDistiller as SkillDistiller,
)
from research._skill_learner_pkg.workflow import (
    _SKILL_DOMAINS as _SKILL_DOMAINS,
)
from research._skill_learner_pkg.workflow import (
    _STATION_IDENTITY_RE as _STATION_IDENTITY_RE,
)
from research._skill_learner_pkg.workflow import (
    _TRIVIAL_GREETING_RE as _TRIVIAL_GREETING_RE,
)
from research._skill_learner_pkg.workflow import (
    _extract_concrete_techniques as _extract_concrete_techniques,
)
from research._skill_learner_pkg.workflow import (
    _generalize_workflow_literals as _generalize_workflow_literals,
)
from research._skill_learner_pkg.workflow import (
    assess_workflow_worthiness as assess_workflow_worthiness,
)
from research._skill_learner_pkg.workflow import (
    render_canonical_skill_md as render_canonical_skill_md,
)
from research.atomic_io import atomic_write_json as atomic_write_json
from research.plugin_manager import PluginBundleManager as PluginBundleManager
from research.plugin_manager import PluginScanner as PluginScanner
from research.plugin_manager import (
    parse_skill_md_frontmatter as parse_skill_md_frontmatter,
)
from research.plugin_manager import sanitize_skill_slug as sanitize_skill_slug

_enable_facade_sync(
    __name__,
    (_sl_catalog, _sl_workflow, _sl_distiller),
)
