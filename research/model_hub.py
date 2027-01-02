"""Local & Remote Model Hub facade delegating to research._model_hub_pkg."""

from __future__ import annotations

import hashlib as hashlib
import json as json
import os as os
import queue as queue
import re as re
import threading as threading
import time as time
import urllib as urllib
import urllib.error  # noqa: F401
import urllib.parse  # noqa: F401
import urllib.request  # noqa: F401
import uuid as uuid
from collections import OrderedDict as OrderedDict
from collections.abc import Callable as Callable
from collections.abc import Sequence as Sequence
from pathlib import Path as Path
from typing import Any as Any

from research import atomic_io as atomic_io
from research import gguf_utils as gguf_utils
from research import ingest as ingest
from research import internet_service as internet_service
from research import model_resource_manager as model_resource_manager
from research import net_guard as net_guard
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._model_hub_pkg import (
    catalog as _sub_catalog,
)
from research._model_hub_pkg import (
    downloader as _sub_downloader,
)
from research._model_hub_pkg import (
    indexer as _sub_indexer,
)
from research._model_hub_pkg import (
    search as _sub_search,
)
from research._model_hub_pkg.catalog import (
    ALLOWED_HUB_HOST_SUFFIXES as ALLOWED_HUB_HOST_SUFFIXES,
)
from research._model_hub_pkg.catalog import (
    CURATED_HF_FALLBACK_CATALOG as CURATED_HF_FALLBACK_CATALOG,
)
from research._model_hub_pkg.catalog import (
    CURATED_OLLAMA_CATALOG as CURATED_OLLAMA_CATALOG,
)
from research._model_hub_pkg.catalog import (
    DOWNLOAD_CHUNK_BYTES as DOWNLOAD_CHUNK_BYTES,
)
from research._model_hub_pkg.catalog import (
    HUB_CACHE_TTL_SECONDS as HUB_CACHE_TTL_SECONDS,
)
from research._model_hub_pkg.catalog import (
    MAX_INDEX_FILES as MAX_INDEX_FILES,
)
from research._model_hub_pkg.catalog import (
    MAX_REDIRECTS as MAX_REDIRECTS,
)
from research._model_hub_pkg.catalog import (
    MAX_REMOTE_JSON_BYTES as MAX_REMOTE_JSON_BYTES,
)
from research._model_hub_pkg.catalog import (
    MAX_SCAN_DEPTH as MAX_SCAN_DEPTH,
)
from research._model_hub_pkg.catalog import (
    MAX_WATCH_FOLDERS as MAX_WATCH_FOLDERS,
)
from research._model_hub_pkg.catalog import (
    PARAM_SIZE_RE as PARAM_SIZE_RE,
)
from research._model_hub_pkg.catalog import (
    SHARD_RE as SHARD_RE,
)
from research._model_hub_pkg.catalog import (
    _atomic_write_json as _atomic_write_json,
)
from research._model_hub_pkg.catalog import (
    _get_pai_home as _get_pai_home,
)
from research._model_hub_pkg.catalog import (
    get_download_queue_path as get_download_queue_path,
)
from research._model_hub_pkg.catalog import (
    get_gguf_index_path as get_gguf_index_path,
)
from research._model_hub_pkg.catalog import (
    get_hub_cache_path as get_hub_cache_path,
)
from research._model_hub_pkg.downloader import (
    _MAX_HUB_QUEUE_SUBSCRIBERS as _MAX_HUB_QUEUE_SUBSCRIBERS,
)
from research._model_hub_pkg.downloader import (
    ALLOWED_DOWNLOAD_EXTENSIONS as ALLOWED_DOWNLOAD_EXTENSIONS,
)
from research._model_hub_pkg.downloader import (
    HubDownloadManager as HubDownloadManager,
)
from research._model_hub_pkg.downloader import (
    _sanitize_download_filename as _sanitize_download_filename,
)
from research._model_hub_pkg.downloader import (
    _validate_download_path_syntax as _validate_download_path_syntax,
)
from research._model_hub_pkg.indexer import (
    _INDEX_STATE_CACHE as _INDEX_STATE_CACHE,
)
from research._model_hub_pkg.indexer import (
    _INDEX_STATE_CACHE_LOCK as _INDEX_STATE_CACHE_LOCK,
)
from research._model_hub_pkg.indexer import (
    _INDEX_STATE_CACHE_MAX as _INDEX_STATE_CACHE_MAX,
)
from research._model_hub_pkg.indexer import (
    LocalGGUFIndexer as LocalGGUFIndexer,
)
from research._model_hub_pkg.indexer import (
    _clone_index_state as _clone_index_state,
)
from research._model_hub_pkg.indexer import (
    _validate_watch_folder_path as _validate_watch_folder_path,
)
from research._model_hub_pkg.indexer import (
    detect_known_external_folders as detect_known_external_folders,
)
from research._model_hub_pkg.search import (
    _build_hub_opener as _build_hub_opener,
)
from research._model_hub_pkg.search import (
    _extract_quant_from_filename as _extract_quant_from_filename,
)
from research._model_hub_pkg.search import (
    _fetch_hub_json as _fetch_hub_json,
)
from research._model_hub_pkg.search import (
    _fit_badge_from_mode as _fit_badge_from_mode,
)
from research._model_hub_pkg.search import (
    _group_hf_gguf_files as _group_hf_gguf_files,
)
from research._model_hub_pkg.search import (
    _GuardedHubRedirectHandler as _GuardedHubRedirectHandler,
)
from research._model_hub_pkg.search import (
    _infer_capabilities as _infer_capabilities,
)
from research._model_hub_pkg.search import (
    _infer_param_label as _infer_param_label,
)
from research._model_hub_pkg.search import (
    _is_allowed_hub_host as _is_allowed_hub_host,
)
from research._model_hub_pkg.search import (
    _load_hub_cache as _load_hub_cache,
)
from research._model_hub_pkg.search import (
    _save_hub_cache as _save_hub_cache,
)
from research._model_hub_pkg.search import (
    _search_huggingface_remote as _search_huggingface_remote,
)
from research._model_hub_pkg.search import (
    _search_ollama_catalog as _search_ollama_catalog,
)
from research._model_hub_pkg.search import (
    compute_model_fit as compute_model_fit,
)
from research._model_hub_pkg.search import (
    get_model_detail as get_model_detail,
)
from research._model_hub_pkg.search import (
    search_models as search_models,
)
from research._model_hub_pkg.search import (
    validate_hub_url as validate_hub_url,
)

_enable_facade_sync(
    __name__,
    (
        _sub_catalog,
        _sub_search,
        _sub_indexer,
        _sub_downloader,
    ),
    live_attrs={
        "_INDEX_STATE_CACHE": _sub_indexer,
    },
)
