# ruff: noqa: E402
"""Custom assistant presets persistence store."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlite3

sys.dont_write_bytecode = True

from .lazy import (
    _PRESET_ID_RE,
    MCPHubManager,
    MCPVaultManager,
    ModelCouncilRunner,
    OfficeControlPlane,
    PluginBundleManager,
    SidecarRuntimeManager,
    SkillDistiller,
    StylometryAnalyzer,
    TicketBoard,
    _LazySingletonProxy,
    _model_hub_mod,
    _office_control_plane_mod,
    is_internet_enabled,
)
from .logging_store import _log


class AssistantPresetStore:
    """Thread-safe SQLite store for user-defined Custom Assistant Presets."""

    MAX_NAME_LEN = 80
    MAX_DESC_LEN = 500
    MAX_MODEL_LEN = 160
    MAX_PROMPT_LEN = 8000
    MAX_AGENCY_ID_LEN = 120
    MAX_LIST_ITEMS = 64
    MAX_ITEM_LEN = 120
    MAX_IMPORT_ITEMS = 100
    EXPORT_SCHEMA_VERSION = 1
    EXPORT_FORMAT = "hugur-assistant-presets"
    VALID_CONFLICT_MODES = ("skip", "overwrite", "rename")

    def __init__(self, db_path: Path | None = None) -> None:
        if db_path is not None:
            self.db_path = Path(db_path)
        else:
            env_path = os.environ.get("HUGUR_PRESETS_DB_PATH", "").strip()
            self.db_path = (
                Path(env_path)
                if env_path
                else (Path.home() / ".pai" / "assistant_presets.db")
            )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        import sqlite3

        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS assistant_presets (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        base_model TEXT NOT NULL DEFAULT 'auto',
                        system_prompt TEXT NOT NULL DEFAULT '',
                        temperature REAL NOT NULL DEFAULT 0.3,
                        top_p REAL NOT NULL DEFAULT 0.9,
                        max_tokens INTEGER,
                        reasoning_effort TEXT NOT NULL DEFAULT 'auto',
                        collection_ids TEXT NOT NULL DEFAULT '[]',
                        mcp_server_names TEXT NOT NULL DEFAULT '[]',
                        source_agency_id TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_assistant_presets_updated
                        ON assistant_presets(updated_at DESC);
                    """
                )
                existing_cols = {
                    str(r["name"])
                    for r in conn.execute(
                        "PRAGMA table_info(assistant_presets)"
                    ).fetchall()
                }
                if "reasoning_effort" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE assistant_presets ADD COLUMN reasoning_effort TEXT NOT NULL DEFAULT 'auto'"
                    )
                conn.commit()
            finally:
                conn.close()

    @classmethod
    def _clean_str_list(cls, raw: Any) -> list[str]:
        if not isinstance(raw, (list, tuple)):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            val = str(item or "").strip()[: cls.MAX_ITEM_LEN]
            if val and val not in seen:
                seen.add(val)
                out.append(val)
            if len(out) >= cls.MAX_LIST_ITEMS:
                break
        return out

    @classmethod
    def _row_to_dict(cls, row: sqlite3.Row) -> dict[str, Any]:
        try:
            col_ids = json.loads(row["collection_ids"] or "[]")
            if not isinstance(col_ids, list):
                col_ids = []
        except Exception:
            col_ids = []
        try:
            mcp_names = json.loads(row["mcp_server_names"] or "[]")
            if not isinstance(mcp_names, list):
                mcp_names = []
        except Exception:
            mcp_names = []
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "base_model": str(row["base_model"] or "auto"),
            "system_prompt": str(row["system_prompt"] or ""),
            "temperature": float(row["temperature"])
            if row["temperature"] is not None
            else 0.3,
            "top_p": float(row["top_p"]) if row["top_p"] is not None else 0.9,
            "max_tokens": int(row["max_tokens"])
            if row["max_tokens"] is not None
            else None,
            "reasoning_effort": cls._sanitize_reasoning_effort(
                row["reasoning_effort"] if "reasoning_effort" in row.keys() else "auto",
                default="auto",
            ),
            "collection_ids": [str(x) for x in col_ids if str(x).strip()],
            "mcp_server_names": [str(x) for x in mcp_names if str(x).strip()],
            "source_agency_id": str(row["source_agency_id"] or ""),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _sanitize_reasoning_effort(value: Any, *, default: str = "auto") -> str:
        from . import chat_pipeline as _chat_pipeline

        return _chat_pipeline._sanitize_reasoning_effort(value, default=default)

    @classmethod
    def _normalize_fields(
        cls,
        payload: dict[str, Any],
        *,
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from . import chat_pipeline as _chat_pipeline
        from . import system_service as _system_service

        if not isinstance(payload, dict):
            raise ValueError("Preset payload must be a JSON object.")
        base = existing or {}
        raw_name = payload.get("name") if "name" in payload else base.get("name", "")
        name = str(raw_name or "").strip()[: cls.MAX_NAME_LEN]
        if not name:
            raise ValueError("Preset name is required.")

        raw_desc = (
            payload.get("description")
            if "description" in payload
            else base.get("description", "")
        )
        description = str(raw_desc or "").strip()[: cls.MAX_DESC_LEN]

        raw_model = (
            payload.get("base_model")
            if "base_model" in payload
            else base.get("base_model", "auto")
        )
        base_model = str(raw_model or "").strip()[: cls.MAX_MODEL_LEN] or "auto"

        raw_prompt = (
            payload.get("system_prompt")
            if "system_prompt" in payload
            else base.get("system_prompt", "")
        )
        system_prompt = str(raw_prompt or "").strip()[: cls.MAX_PROMPT_LEN]

        raw_temp = (
            payload.get("temperature")
            if "temperature" in payload
            else base.get("temperature", 0.3)
        )
        temperature = _chat_pipeline._sanitize_temperature(raw_temp, default=0.3)

        raw_top_p = (
            payload.get("top_p") if "top_p" in payload else base.get("top_p", 0.9)
        )
        top_p = _chat_pipeline._sanitize_top_p(raw_top_p, default=0.9)
        if top_p is None:
            top_p = 0.9

        raw_max_tokens = (
            payload.get("max_tokens")
            if "max_tokens" in payload
            else base.get("max_tokens", None)
        )
        max_tokens = _system_service._sanitize_bounded_int(
            raw_max_tokens, cap=131072, default=None
        )

        raw_reasoning_effort = (
            payload.get("reasoning_effort")
            if "reasoning_effort" in payload
            else base.get("reasoning_effort", "auto")
        )
        reasoning_effort = _chat_pipeline._sanitize_reasoning_effort(
            raw_reasoning_effort, default="auto"
        )

        raw_cols = (
            payload.get("collection_ids")
            if "collection_ids" in payload
            else base.get("collection_ids", [])
        )
        collection_ids = cls._clean_str_list(raw_cols)

        raw_mcps = (
            payload.get("mcp_server_names")
            if "mcp_server_names" in payload
            else base.get("mcp_server_names", [])
        )
        mcp_server_names = cls._clean_str_list(raw_mcps)

        raw_agency = (
            payload.get("source_agency_id")
            if "source_agency_id" in payload
            else base.get("source_agency_id", "")
        )
        source_agency_id = str(raw_agency or "").strip()[: cls.MAX_AGENCY_ID_LEN]

        return {
            "name": name,
            "description": description,
            "base_model": base_model,
            "system_prompt": system_prompt,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "reasoning_effort": reasoning_effort,
            "collection_ids": collection_ids,
            "mcp_server_names": mcp_server_names,
            "source_agency_id": source_agency_id,
        }

    def list_presets(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM assistant_presets ORDER BY updated_at DESC, name ASC"
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                conn.close()

    def get_preset(self, preset_id: str) -> dict[str, Any] | None:
        pid = str(preset_id or "").strip()
        if not pid or not _PRESET_ID_RE.match(pid):
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM assistant_presets WHERE id = ?", (pid,)
                ).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                conn.close()

    def create_preset(self, payload: dict[str, Any]) -> dict[str, Any]:
        fields = self._normalize_fields(payload)
        now = time.time()
        preset_id = f"preset_{uuid.uuid4().hex[:12]}"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO assistant_presets (
                        id, name, description, base_model, system_prompt,
                        temperature, top_p, max_tokens, reasoning_effort, collection_ids,
                        mcp_server_names, source_agency_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        preset_id,
                        fields["name"],
                        fields["description"],
                        fields["base_model"],
                        fields["system_prompt"],
                        fields["temperature"],
                        fields["top_p"],
                        fields["max_tokens"],
                        fields["reasoning_effort"],
                        json.dumps(fields["collection_ids"]),
                        json.dumps(fields["mcp_server_names"]),
                        fields["source_agency_id"],
                        now,
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return {
            "id": preset_id,
            **fields,
            "created_at": now,
            "updated_at": now,
        }

    def update_preset(
        self, preset_id: str, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        pid = str(preset_id or "").strip()
        if not pid or not _PRESET_ID_RE.match(pid):
            raise ValueError("Invalid preset id.")
        with self._lock:
            existing = self.get_preset(pid)
            if existing is None:
                return None
            fields = self._normalize_fields(payload, existing=existing)
            now = time.time()
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE assistant_presets
                    SET name = ?, description = ?, base_model = ?, system_prompt = ?,
                        temperature = ?, top_p = ?, max_tokens = ?, reasoning_effort = ?,
                        collection_ids = ?, mcp_server_names = ?, source_agency_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        fields["name"],
                        fields["description"],
                        fields["base_model"],
                        fields["system_prompt"],
                        fields["temperature"],
                        fields["top_p"],
                        fields["max_tokens"],
                        fields["reasoning_effort"],
                        json.dumps(fields["collection_ids"]),
                        json.dumps(fields["mcp_server_names"]),
                        fields["source_agency_id"],
                        now,
                        pid,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            return {
                "id": pid,
                **fields,
                "created_at": existing["created_at"],
                "updated_at": now,
            }

    def delete_preset(self, preset_id: str) -> bool:
        pid = str(preset_id or "").strip()
        if not pid or not _PRESET_ID_RE.match(pid):
            return False
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM assistant_presets WHERE id = ?", (pid,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    @classmethod
    def export_preset_dict(cls, preset: dict[str, Any]) -> dict[str, Any]:
        """Serialize a preset to its portable schema (no internal IDs, timestamps, keys, or paths)."""
        from . import chat_pipeline as _chat_pipeline
        from . import system_service as _system_service

        return {
            "name": str(preset.get("name") or "").strip()[: cls.MAX_NAME_LEN],
            "description": str(preset.get("description") or "").strip()[
                : cls.MAX_DESC_LEN
            ],
            "base_model": str(preset.get("base_model") or "auto").strip()[
                : cls.MAX_MODEL_LEN
            ]
            or "auto",
            "system_prompt": str(preset.get("system_prompt") or "").strip()[
                : cls.MAX_PROMPT_LEN
            ],
            "temperature": _chat_pipeline._sanitize_temperature(
                preset.get("temperature"), default=0.3
            ),
            "top_p": _chat_pipeline._sanitize_top_p(preset.get("top_p"), default=0.9)
            or 0.9,
            "max_tokens": _system_service._sanitize_bounded_int(
                preset.get("max_tokens"), cap=131072, default=None
            ),
            "reasoning_effort": _chat_pipeline._sanitize_reasoning_effort(
                preset.get("reasoning_effort"), default="auto"
            ),
            "collection_ids": cls._clean_str_list(preset.get("collection_ids")),
            "mcp_server_names": cls._clean_str_list(preset.get("mcp_server_names")),
            "source_agency_id": str(preset.get("source_agency_id") or "").strip()[
                : cls.MAX_AGENCY_ID_LEN
            ],
        }

    def export_presets(self, preset_id: str | None = None) -> dict[str, Any] | None:
        """Export either all saved presets or one requested preset in a versioned JSON envelope."""
        if preset_id is not None and str(preset_id).strip() != "":
            pid = str(preset_id).strip()
            if not _PRESET_ID_RE.match(pid):
                raise ValueError("Invalid preset id.")
            preset = self.get_preset(pid)
            if preset is None:
                return None
            exported = [self.export_preset_dict(preset)]
        else:
            exported = [self.export_preset_dict(p) for p in self.list_presets()]
        return {
            "schema_version": self.EXPORT_SCHEMA_VERSION,
            "format": self.EXPORT_FORMAT,
            "presets": exported,
        }

    @classmethod
    def _extract_import_items(cls, raw_payload: Any) -> list[Any]:
        """Extract raw preset objects from native HUGUR, Open WebUI, or LM Studio JSON payloads."""
        if isinstance(raw_payload, list):
            return raw_payload
        if isinstance(raw_payload, dict):
            for key in ("presets", "models", "data"):
                if key in raw_payload and isinstance(raw_payload[key], list):
                    return raw_payload[key]
            if any(
                k in raw_payload
                for k in (
                    "name",
                    "id",
                    "system_prompt",
                    "base_model",
                    "base_model_id",
                    "params",
                    "inference_params",
                    "operation",
                )
            ):
                return [raw_payload]
        raise ValueError(
            "Import payload must be a JSON array or a valid preset object."
        )

    @classmethod
    def _map_import_entry(cls, entry: Any) -> dict[str, Any]:
        """Normalize a native HUGUR, Open WebUI, or LM Studio preset entry."""
        if not isinstance(entry, dict):
            raise ValueError("Preset entry must be a JSON object.")

        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
        inf_params = (
            entry.get("inference_params")
            if isinstance(entry.get("inference_params"), dict)
            else {}
        )
        load_params = (
            entry.get("load_params")
            if isinstance(entry.get("load_params"), dict)
            else {}
        )

        # LM Studio v0.3+ operation.fields key/value format
        op_fields: dict[str, Any] = {}
        operation = entry.get("operation")
        if isinstance(operation, dict) and isinstance(operation.get("fields"), list):
            for field in operation["fields"]:
                if isinstance(field, dict) and isinstance(field.get("key"), str):
                    op_fields[field["key"]] = field.get("value")

        raw_name = (
            entry.get("name")
            if entry.get("name") not in (None, "")
            else entry.get("title")
            if entry.get("title") not in (None, "")
            else entry.get("id")
        )
        raw_desc = (
            entry.get("description")
            if entry.get("description") not in (None, "")
            else meta.get("description")
            if meta.get("description") not in (None, "")
            else entry.get("summary")
        )
        raw_model = (
            entry.get("base_model")
            if entry.get("base_model") not in (None, "")
            else entry.get("base_model_id")
            if entry.get("base_model_id") not in (None, "")
            else entry.get("model")
            if entry.get("model") not in (None, "")
            else op_fields.get("llm.modelKey")
            if op_fields.get("llm.modelKey") not in (None, "")
            else load_params.get("model")
            if load_params.get("model") not in (None, "")
            else "auto"
        )
        raw_prompt = (
            entry.get("system_prompt")
            if entry.get("system_prompt") not in (None, "")
            else params.get("system")
            if params.get("system") not in (None, "")
            else params.get("system_prompt")
            if params.get("system_prompt") not in (None, "")
            else inf_params.get("pre_prompt")
            if inf_params.get("pre_prompt") not in (None, "")
            else inf_params.get("system_prompt")
            if inf_params.get("system_prompt") not in (None, "")
            else op_fields.get("llm.prediction.systemPrompt")
            if op_fields.get("llm.prediction.systemPrompt") not in (None, "")
            else entry.get("system")
            if entry.get("system") not in (None, "")
            else ""
        )

        def _first_present(*vals: Any) -> Any:
            for v in vals:
                if v is not None and v != "":
                    return v
            return None

        raw_temp = _first_present(
            entry.get("temperature"),
            params.get("temperature"),
            inf_params.get("temperature"),
            op_fields.get("llm.prediction.temperature"),
        )
        raw_top_p = _first_present(
            entry.get("top_p"),
            params.get("top_p"),
            inf_params.get("top_p"),
            op_fields.get("llm.prediction.topPSampling"),
        )
        raw_max_tokens = _first_present(
            entry.get("max_tokens"),
            params.get("max_tokens"),
            params.get("num_predict"),
            inf_params.get("max_tokens"),
            inf_params.get("max_predicted_tokens"),
            inf_params.get("n_predict"),
            op_fields.get("llm.prediction.maxPredictedTokens"),
        )
        # LM Studio and Ollama use -1 or 0 to represent unlimited max tokens
        if isinstance(raw_max_tokens, (int, float)) and not isinstance(
            raw_max_tokens, bool
        ):
            if raw_max_tokens <= 0:
                raw_max_tokens = None

        raw_reasoning_effort = _first_present(
            entry.get("reasoning_effort"),
            params.get("reasoning_effort"),
            inf_params.get("reasoning_effort"),
            op_fields.get("llm.prediction.reasoningEffort"),
        )

        raw_collections: list[str] = []
        if isinstance(entry.get("collection_ids"), list):
            raw_collections.extend(str(c) for c in entry["collection_ids"] if c)
        elif isinstance(meta.get("knowledge"), list):
            for k_item in meta["knowledge"]:
                if isinstance(k_item, str) and k_item.strip():
                    raw_collections.append(k_item.strip())
                elif isinstance(k_item, dict):
                    k_ref = (
                        k_item.get("id")
                        or k_item.get("collection_name")
                        or k_item.get("name")
                        or ""
                    )
                    if str(k_ref).strip():
                        raw_collections.append(str(k_ref).strip())

        raw_mcps = (
            entry.get("mcp_server_names")
            if isinstance(entry.get("mcp_server_names"), list)
            else []
        )

        mapped = {
            "name": raw_name,
            "description": raw_desc or "",
            "base_model": raw_model or "auto",
            "system_prompt": raw_prompt or "",
            "temperature": raw_temp if raw_temp is not None else 0.3,
            "top_p": raw_top_p if raw_top_p is not None else 0.9,
            "max_tokens": raw_max_tokens,
            "reasoning_effort": (
                raw_reasoning_effort if raw_reasoning_effort is not None else "auto"
            ),
            "collection_ids": raw_collections,
            "mcp_server_names": raw_mcps,
            "source_agency_id": entry.get("source_agency_id") or "",
        }
        return cls._normalize_fields(mapped)

    @classmethod
    def _make_unique_name(cls, base_name: str, taken_lower: set[str]) -> str:
        """Generate a unique renamed copy name within MAX_NAME_LEN."""
        clean_base = str(base_name or "").strip()[: cls.MAX_NAME_LEN]
        suffix_num = 2
        while True:
            suffix = f" ({suffix_num})"
            max_base = max(1, cls.MAX_NAME_LEN - len(suffix))
            candidate = f"{clean_base[:max_base].rstrip()}{suffix}"
            if candidate.lower() not in taken_lower:
                return candidate
            suffix_num += 1

    def import_presets(
        self,
        raw_payload: Any,
        *,
        conflict_mode: str = "skip",
    ) -> dict[str, Any]:
        """Validate, normalize, and bulk-import presets with skip/overwrite/rename conflict handling."""
        mode = str(conflict_mode or "skip").strip().lower()
        if mode not in self.VALID_CONFLICT_MODES:
            raise ValueError(
                "Invalid conflict_mode. Expected 'skip', 'overwrite', or 'rename'."
            )
        raw_items = self._extract_import_items(raw_payload)
        if len(raw_items) == 0:
            raise ValueError("No presets provided for import.")
        if len(raw_items) > self.MAX_IMPORT_ITEMS:
            raise ValueError(
                f"Import exceeds maximum of {self.MAX_IMPORT_ITEMS} presets per upload."
            )

        normalized_entries: list[dict[str, Any]] = []
        errors: list[str] = []
        for idx, entry in enumerate(raw_items):
            try:
                normalized_entries.append(self._map_import_entry(entry))
            except ValueError as exc:
                errors.append(f"Item #{idx + 1}: {exc}")

        if not normalized_entries:
            raise ValueError("No valid presets found in import payload.")

        with self._lock:
            existing_list = self.list_presets()
            by_name_lower: dict[str, dict[str, Any]] = {
                str(p["name"]).strip().lower(): p for p in existing_list
            }
            taken_lower: set[str] = set(by_name_lower.keys())

            imported_presets: list[dict[str, Any]] = []
            skipped_names: list[str] = []
            created_count = 0
            overwritten_count = 0
            renamed_count = 0

            now_base = time.time()
            conn = self._connect()
            try:
                for idx, raw_fields in enumerate(normalized_entries):
                    fields = raw_fields
                    now = now_base + (idx * 0.0001)
                    name_key = fields["name"].strip().lower()
                    existing = by_name_lower.get(name_key)

                    if existing is not None:
                        if mode == "skip":
                            skipped_names.append(fields["name"])
                            continue
                        if mode == "overwrite":
                            pid = existing["id"]
                            conn.execute(
                                """
                                UPDATE assistant_presets
                                SET name = ?, description = ?, base_model = ?, system_prompt = ?,
                                    temperature = ?, top_p = ?, max_tokens = ?, reasoning_effort = ?,
                                    collection_ids = ?, mcp_server_names = ?, source_agency_id = ?,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    fields["name"],
                                    fields["description"],
                                    fields["base_model"],
                                    fields["system_prompt"],
                                    fields["temperature"],
                                    fields["top_p"],
                                    fields["max_tokens"],
                                    fields["reasoning_effort"],
                                    json.dumps(fields["collection_ids"]),
                                    json.dumps(fields["mcp_server_names"]),
                                    fields["source_agency_id"],
                                    now,
                                    pid,
                                ),
                            )
                            record = {
                                "id": pid,
                                **fields,
                                "created_at": existing["created_at"],
                                "updated_at": now,
                            }
                            by_name_lower[name_key] = record
                            imported_presets.append(record)
                            overwritten_count += 1
                            continue
                        # mode == "rename"
                        new_name = self._make_unique_name(fields["name"], taken_lower)
                        fields = {**fields, "name": new_name}
                        name_key = new_name.strip().lower()
                        renamed_count += 1
                    else:
                        created_count += 1

                    preset_id = f"preset_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        """
                        INSERT INTO assistant_presets (
                            id, name, description, base_model, system_prompt,
                            temperature, top_p, max_tokens, reasoning_effort, collection_ids,
                            mcp_server_names, source_agency_id, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            preset_id,
                            fields["name"],
                            fields["description"],
                            fields["base_model"],
                            fields["system_prompt"],
                            fields["temperature"],
                            fields["top_p"],
                            fields["max_tokens"],
                            fields["reasoning_effort"],
                            json.dumps(fields["collection_ids"]),
                            json.dumps(fields["mcp_server_names"]),
                            fields["source_agency_id"],
                            now,
                            now,
                        ),
                    )
                    record = {
                        "id": preset_id,
                        **fields,
                        "created_at": now,
                        "updated_at": now,
                    }
                    by_name_lower[name_key] = record
                    taken_lower.add(name_key)
                    imported_presets.append(record)
                conn.commit()
            finally:
                conn.close()

            return {
                "success": True,
                "conflict_mode": mode,
                "imported": len(imported_presets),
                "created": created_count,
                "overwritten": overwritten_count,
                "renamed": renamed_count,
                "skipped": len(skipped_names),
                "skipped_names": skipped_names,
                "errors": errors,
                "presets": imported_presets,
            }


_assistant_preset_store = _LazySingletonProxy(AssistantPresetStore)
_stylometry_analyzer = _LazySingletonProxy(StylometryAnalyzer)
_council_runner = _LazySingletonProxy(ModelCouncilRunner)
_mcp_vault = _LazySingletonProxy(MCPVaultManager)
_mcp_hub = _LazySingletonProxy(
    lambda: MCPHubManager(
        vault=_mcp_vault._lazy_resolve(),
        offline_check_fn=lambda: is_internet_enabled(),  # noqa: PLW0108  # Late lookup preserves test monkeypatching of is_internet_enabled
    )
)
_plugin_mgr = _LazySingletonProxy(PluginBundleManager)
_skill_learner = _LazySingletonProxy(
    lambda: SkillDistiller(plugin_mgr=_plugin_mgr._lazy_resolve())
)
_office_control = _LazySingletonProxy(OfficeControlPlane)


def _remove_office_agent(office_control: Any, role: str) -> dict[str, Any]:
    """Remove a custom specialist role from the Virtual Office org chart."""
    slug = (role or "").strip().lower()
    valid_slug_re = _office_control_plane_mod.VALID_SLUG_RE
    if not slug or not valid_slug_re.match(slug):
        return {
            "success": False,
            "error": "Invalid agent role slug.",
        }
    defaults = _office_control_plane_mod.default_org_roster()
    if slug in defaults:
        return {
            "success": False,
            "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
        }
    roster = office_control.load_org_roster()
    if slug not in roster:
        return {"success": False, "error": f"Unknown office role '{slug}'."}
    if not roster[slug].get("custom"):
        return {
            "success": False,
            "error": f"Built-in core role '{slug}' cannot be removed from the org chart.",
        }
    removed = roster.pop(slug)
    reassigned_reports: list[str] = []
    for other_role, cfg in roster.items():
        if cfg.get("reports_to") == slug:
            cfg["reports_to"] = "project_manager"
            reassigned_reports.append(other_role)
    office_control._save_org_roster(roster)
    return {
        "success": True,
        "agent": removed,
        "roster": roster,
        "reassigned_reports": reassigned_reports,
    }


_backlog_ticket_board = _LazySingletonProxy(
    lambda: TicketBoard(goal_title="Office Task & Issue Queue")
)
_sidecar_mgr = _LazySingletonProxy(
    lambda: SidecarRuntimeManager()  # noqa: PLW0108  # Late lookup preserves test monkeypatching of SidecarRuntimeManager
)


class _DynamicGGUFIndexerProxy:
    """Delegates attribute lookups to the active module-level _gguf_indexer."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_gguf_indexer, name)


def _resolve_model_storage_root() -> Path:
    from . import models_service as _models_service

    return Path(_models_service.get_model_storage_path())


_gguf_indexer = _LazySingletonProxy(
    lambda: _model_hub_mod.LocalGGUFIndexer()  # noqa: PLW0108  # Late lookup preserves lazy module proxy and monkeypatching
)
_hub_download_mgr = _LazySingletonProxy(
    lambda: _model_hub_mod.HubDownloadManager(
        storage_root_fn=_resolve_model_storage_root,
        internet_enabled_fn=lambda: is_internet_enabled(),  # noqa: PLW0108  # Late lookup preserves test monkeypatching of is_internet_enabled
        indexer=_DynamicGGUFIndexerProxy(),
    )
)

_PRESET_SEED_LOCK = threading.Lock()
_PRESET_SEED_DONE = False


def _ensure_agency_presets_seeded_once() -> None:
    """Idempotently seed core agency presets once (deferred out of module import)."""
    global _PRESET_SEED_DONE
    if _PRESET_SEED_DONE:
        return
    if os.environ.get("PAI_SKIP_PRESET_SEED") == "1":
        _PRESET_SEED_DONE = True
        return
    with _PRESET_SEED_LOCK:
        if _PRESET_SEED_DONE:
            return
        try:
            _skill_learner.ensure_agency_presets_seeded(enable_core=True)
        except Exception:
            _log.warning("Agency preset seeding failed", exc_info=True)
        finally:
            _PRESET_SEED_DONE = True


_sync_chat_abort_event = threading.Event()
# Backwards-compatible alias for anonymous synchronous /api/chat aborts
# (background /api/chat/submit jobs use per-task events inside ChatJobManager).
_chat_abort_event = _sync_chat_abort_event
_TEAM_RUNS_LOCK = threading.Lock()
_TEAM_RUNS: dict[str, dict[str, Any]] = {}
_TEAM_CANCEL_EVENTS: dict[str, threading.Event] = {}
_SUPERVISOR_RUNS_LOCK = threading.Lock()
_SUPERVISOR_RUNS: dict[str, dict[str, Any]] = {}
_SUPERVISOR_CANCEL_EVENTS: dict[str, threading.Event] = {}
_SUPERVISOR_MAX_LOG_LINES = 200
_SUPERVISOR_MAX_RUNS = 50
_SUPERVISOR_MAX_LINE_CHARS = 500
_STATIC_PREVIEW_LOCK = threading.Lock()
_STATIC_PREVIEW_SERVERS: dict[str, dict[str, Any]] = {}


def _prune_supervisor_runs_locked() -> None:
    """Keep the in-memory supervisor run registry bounded by removing oldest terminal runs."""
    if len(_SUPERVISOR_RUNS) <= _SUPERVISOR_MAX_RUNS:
        return
    terminal_ids = [
        rid
        for rid, entry in sorted(
            _SUPERVISOR_RUNS.items(),
            key=lambda kv: float(kv[1].get("started_at", 0.0)),
        )
        if entry.get("status") not in ("RUNNING", "STOPPING")
    ]
    excess = len(_SUPERVISOR_RUNS) - _SUPERVISOR_MAX_RUNS
    for rid in terminal_ids[:excess]:
        _SUPERVISOR_RUNS.pop(rid, None)
        _SUPERVISOR_CANCEL_EVENTS.pop(rid, None)


def _append_supervisor_log(run_id: str, line: str, *, level: str = "info") -> None:
    """Append a bounded, single-line log entry to a supervisor run's in-memory ring buffer."""
    cleaned = str(line or "").replace("\r", "").strip()
    if not cleaned:
        return
    if len(cleaned) > _SUPERVISOR_MAX_LINE_CHARS:
        cleaned = cleaned[: _SUPERVISOR_MAX_LINE_CHARS - 3] + "..."
    ts_str = time.strftime("%H:%M:%S")
    with _SUPERVISOR_RUNS_LOCK:
        entry = _SUPERVISOR_RUNS.get(run_id)
        if entry is None:
            return
        logs = entry.setdefault("logs", [])
        logs.append({"ts": ts_str, "text": cleaned, "level": level})
        if len(logs) > _SUPERVISOR_MAX_LOG_LINES:
            del logs[:-_SUPERVISOR_MAX_LOG_LINES]
        entry["updated_at"] = time.time()


def _snapshot_supervisor_run(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe snapshot of a Continuous Supervisor run entry."""
    return {
        "run_id": str(entry.get("run_id") or ""),
        "task": str(entry.get("task") or ""),
        "project_dir": str(entry.get("project_dir") or ""),
        "use_team": bool(entry.get("use_team", True)),
        "status": str(entry.get("status") or "RUNNING"),
        "current_turn": int(entry.get("current_turn") or 0),
        "max_turns": int(entry.get("max_turns") or 6),
        "started_at": float(entry.get("started_at") or 0.0),
        "updated_at": float(entry.get("updated_at") or 0.0),
        "finished_at": entry.get("finished_at"),
        "error": str(entry.get("error") or ""),
        "summary": str(entry.get("summary") or ""),
        "logs": list(entry.get("logs") or []),
    }
