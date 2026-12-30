"""Leaf exception types for the signed-release updater.

Extracted from ``research/updater.py`` to break the circular dependency between
``research/pai_core_bridge.py`` and ``research/updater.py``.
"""

from __future__ import annotations


class UpdateRejected(Exception):
    """A release failed verification; nothing was installed."""
