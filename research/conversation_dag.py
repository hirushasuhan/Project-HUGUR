"""Conversation DAG (Branching Topic Trees & WAL Persistence) facade.

Delegates implementation to cohesive internal submodules under ``research._conversation_dag_pkg``
while preserving full public and internal symbol compatibility on ``research.conversation_dag``.
"""

from __future__ import annotations

import hashlib as hashlib
import json as json
import os as os
import re as re
import threading as threading
import time as time
import uuid as uuid
from collections.abc import Callable as Callable
from collections.abc import Sequence as Sequence
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from pathlib import Path as Path
from typing import Any as Any

from research import ingest as ingest
from research._conversation_dag_pkg import core as _dag_core
from research._conversation_dag_pkg import models as _dag_models
from research._conversation_dag_pkg import persistence as _dag_persistence
from research._conversation_dag_pkg.core import _ConversationDAGCoreMixin
from research._conversation_dag_pkg.models import (
    _DAG_LOCK as _DAG_LOCK,
)
from research._conversation_dag_pkg.models import (
    _OVERRIDE_TAG_RE as _OVERRIDE_TAG_RE,
)
from research._conversation_dag_pkg.models import (
    _ROOT_PARENT_KEY as _ROOT_PARENT_KEY,
)
from research._conversation_dag_pkg.models import (
    _TAG_THINK_RE as _TAG_THINK_RE,
)
from research._conversation_dag_pkg.models import (
    _UNSET as _UNSET,
)
from research._conversation_dag_pkg.models import (
    MAX_WAL_REPLAY_BYTES as MAX_WAL_REPLAY_BYTES,
)
from research._conversation_dag_pkg.models import (
    ChatTurnNode as ChatTurnNode,
)
from research._conversation_dag_pkg.models import (
    TopicBranch as TopicBranch,
)
from research._conversation_dag_pkg.models import (
    _RecordMap as _RecordMap,
)
from research._conversation_dag_pkg.models import (
    _sanitize_text_for_dag as _sanitize_text_for_dag,
)
from research._conversation_dag_pkg.models import (
    _TrackedDict as _TrackedDict,
)
from research._conversation_dag_pkg.models import (
    _TrackedList as _TrackedList,
)
from research._conversation_dag_pkg.models import (
    extract_distilled_conclusion as extract_distilled_conclusion,
)
from research._conversation_dag_pkg.persistence import _ConversationDAGPersistenceMixin
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research.atomic_io import atomic_write_text as atomic_write_text
from research.thinking_engine import (
    _extract_topic_salience_terms as _extract_topic_salience_terms,
)


class ConversationDAG(_ConversationDAGPersistenceMixin, _ConversationDAGCoreMixin):
    """Topic-branched conversation DAG with WAL persistence and secret screening."""


_enable_facade_sync(
    __name__,
    (_dag_models, _dag_core, _dag_persistence),
)
