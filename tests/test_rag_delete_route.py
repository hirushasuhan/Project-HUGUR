"""Unit tests for DELETE /api/rag/collections (`delete_rag_collections`)."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

import desktop.bridge_server  # noqa: F401  # Ensures bridge namespace cross-binding
from desktop.bridge.router import RouteContext, RouteRegistry
from desktop.bridge.routes import rag as rag_routes


class _RecordingRequestHandler:
    """Minimal request handler double compatible with RouteRegistry.dispatch."""

    def __init__(self, path: str = "/api/rag/collections") -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.responses: list[tuple[int, dict[str, Any]]] = []
        self.errors: list[tuple[int, str]] = []

    def _validate_request(self) -> bool:
        return True

    def _validate_api_token(self) -> bool:
        return True

    def _enforce_workspace_boundary(
        self,
        method: str,
        path: str,
        *,
        query_params: dict[str, list[str]] | None = None,
        body: dict[str, Any] | None = None,
    ) -> bool:
        return True

    def _send_json(self, data: dict[str, Any], status: int = 200) -> None:
        self.responses.append((status, data))

    def _send_error_response(self, status: int, message: str) -> None:
        self.errors.append((status, message))


class TestRagDeleteCollectionRoute(unittest.TestCase):
    """Tests for `delete_rag_collections` directly and through `RouteRegistry.dispatch`."""

    def setUp(self) -> None:
        self.registry = RouteRegistry()
        rag_routes.register_routes(self.registry)

    def test_direct_delete_success_returns_200(self) -> None:
        handler = _RecordingRequestHandler()
        ctx = RouteContext(
            method="DELETE",
            path="/api/rag/collections",
            query_params={"id": ["col-123"]},
        )
        fake_store = mock.Mock()
        fake_store.delete_collection.return_value = True

        with mock.patch.object(rag_routes, "_local_rag_store", fake_store, create=True):
            rag_routes.delete_rag_collections(handler, ctx)

        fake_store.delete_collection.assert_called_once_with("col-123")
        self.assertEqual(
            handler.responses,
            [(200, {"success": True, "error": None})],
        )

    def test_direct_delete_missing_or_blank_id_returns_400(self) -> None:
        cases = [
            {},
            {"id": [""]},
            {"id": ["   "]},
        ]
        for query_params in cases:
            with self.subTest(query_params=query_params):
                handler = _RecordingRequestHandler()
                ctx = RouteContext(
                    method="DELETE",
                    path="/api/rag/collections",
                    query_params=query_params,
                )
                fake_store = mock.Mock()

                with mock.patch.object(
                    rag_routes, "_local_rag_store", fake_store, create=True
                ):
                    rag_routes.delete_rag_collections(handler, ctx)

                fake_store.delete_collection.assert_not_called()
                self.assertEqual(
                    handler.responses,
                    [(400, {"success": False, "error": "Collection id is required."})],
                )

    def test_direct_delete_unknown_collection_returns_404(self) -> None:
        handler = _RecordingRequestHandler()
        ctx = RouteContext(
            method="DELETE",
            path="/api/rag/collections",
            query_params={"id": ["missing-col"]},
        )
        fake_store = mock.Mock()
        fake_store.delete_collection.return_value = False

        with mock.patch.object(rag_routes, "_local_rag_store", fake_store, create=True):
            rag_routes.delete_rag_collections(handler, ctx)

        fake_store.delete_collection.assert_called_once_with("missing-col")
        self.assertEqual(
            handler.responses,
            [
                (
                    404,
                    {
                        "success": False,
                        "error": "Collection not found: missing-col",
                    },
                )
            ],
        )

    def test_dispatch_delete_success_returns_200(self) -> None:
        handler = _RecordingRequestHandler("/api/rag/collections?id=%20col-42%20")
        fake_store = mock.Mock()
        fake_store.delete_collection.return_value = True

        with mock.patch.object(rag_routes, "_local_rag_store", fake_store, create=True):
            self.registry.dispatch(handler, "DELETE")

        fake_store.delete_collection.assert_called_once_with("col-42")
        self.assertEqual(
            handler.responses,
            [(200, {"success": True, "error": None})],
        )
        self.assertEqual(handler.errors, [])

    def test_dispatch_delete_missing_or_blank_id_returns_400(self) -> None:
        for path in (
            "/api/rag/collections",
            "/api/rag/collections?id=",
            "/api/rag/collections?id=%20%20",
        ):
            with self.subTest(path=path):
                handler = _RecordingRequestHandler(path)
                fake_store = mock.Mock()

                with mock.patch.object(
                    rag_routes, "_local_rag_store", fake_store, create=True
                ):
                    self.registry.dispatch(handler, "DELETE")

                fake_store.delete_collection.assert_not_called()
                self.assertEqual(
                    handler.responses,
                    [(400, {"success": False, "error": "Collection id is required."})],
                )
                self.assertEqual(handler.errors, [])

    def test_dispatch_delete_unknown_collection_returns_404(self) -> None:
        handler = _RecordingRequestHandler("/api/rag/collections?id=unknown-99")
        fake_store = mock.Mock()
        fake_store.delete_collection.return_value = False

        with mock.patch.object(rag_routes, "_local_rag_store", fake_store, create=True):
            self.registry.dispatch(handler, "DELETE")

        fake_store.delete_collection.assert_called_once_with("unknown-99")
        self.assertEqual(
            handler.responses,
            [
                (
                    404,
                    {
                        "success": False,
                        "error": "Collection not found: unknown-99",
                    },
                )
            ],
        )
        self.assertEqual(handler.errors, [])

    def test_dispatch_delete_multiple_id_params_uses_first_value(self) -> None:
        handler = _RecordingRequestHandler(
            "/api/rag/collections?id=first-col&id=second-col"
        )
        fake_store = mock.Mock()
        fake_store.delete_collection.return_value = True

        with mock.patch.object(rag_routes, "_local_rag_store", fake_store, create=True):
            self.registry.dispatch(handler, "DELETE")

        fake_store.delete_collection.assert_called_once_with("first-col")
        self.assertEqual(
            handler.responses,
            [(200, {"success": True, "error": None})],
        )


if __name__ == "__main__":
    unittest.main()
