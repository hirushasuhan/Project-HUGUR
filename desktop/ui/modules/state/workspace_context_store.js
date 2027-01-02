// HUGUR Studio ES Module: state/workspace_context_store.js
import { uiActionHandlers } from "./store.js";

const _bridgeAdapter = {
  fetchBridgeJson: null,
  runBridgeAction: null,
};

export function configureWorkspaceContextBridge(adapter = {}) {
  if (!adapter || typeof adapter !== "object") return;
  if (typeof adapter.fetchBridgeJson === "function") {
    _bridgeAdapter.fetchBridgeJson = adapter.fetchBridgeJson;
  }
  if (typeof adapter.runBridgeAction === "function") {
    _bridgeAdapter.runBridgeAction = adapter.runBridgeAction;
  }
}

/**
 * Shared reactive store for Cowork mounted workspace folders and active run target.
 * Keeps every Connected Workspace Folders list and #cowork-run-folder synchronized
 * in the same render cycle across mount, disconnect, and selection events.
 */
export const WorkspaceContextStore = (() => {
  const _listeners = new Set();
  const _state = {
    folders: [],
    loaded: false,
    lastError: "",
    activeRunFolder: "",
  };

  function getSnapshot() {
    return {
      folders: _state.folders.slice(),
      loaded: _state.loaded,
      lastError: _state.lastError,
      activeRunFolder: _state.activeRunFolder,
    };
  }

  function notify() {
    const snap = getSnapshot();
    _listeners.forEach((fn) => {
      try {
        fn(snap);
      } catch (err) {
        console.error("WorkspaceContextStore subscriber error:", err);
      }
    });
  }

  function subscribe(listener) {
    if (typeof listener !== "function") return () => {};
    _listeners.add(listener);
    return () => {
      _listeners.delete(listener);
    };
  }

  function setFolders(folders) {
    _state.folders = Array.isArray(folders) ? folders.slice() : [];
    _state.loaded = true;
    _state.lastError = "";
    notify();
    return getSnapshot();
  }

  function setError(message) {
    _state.lastError = String(message || "");
    notify();
  }

  function clearError() {
    if (!_state.lastError) return;
    _state.lastError = "";
    notify();
  }

  function setActiveRunFolder(folderPath) {
    const nextVal = String(folderPath || "").trim();
    if (_state.activeRunFolder === nextVal) return;
    _state.activeRunFolder = nextVal;
    notify();
  }

  async function refreshFolders() {
    if (typeof _bridgeAdapter.fetchBridgeJson !== "function") {
      return { ok: false, res: null, folders: _state.folders.slice() };
    }
    const res = await _bridgeAdapter.fetchBridgeJson("/api/cowork/folders");
    if (!res.ok || !res.data || res.data.success === false) {
      return { ok: false, res, folders: _state.folders.slice() };
    }
    const folders = Array.isArray(res.data.folders) ? res.data.folders : [];
    setFolders(folders);
    return { ok: true, res, folders };
  }

  async function connectFolder({ path, name, button = null, busyLabel = "Mounting..." }) {
    let result;
    if (button && typeof _bridgeAdapter.runBridgeAction === "function") {
      result = await _bridgeAdapter.runBridgeAction("/api/cowork/folders/connect", {
        body: { path, name },
        button,
        busyLabel,
        errorTitle: "Mount Failed",
        errorMessage: "Could not mount folder into Cowork.",
      });
    } else if (typeof _bridgeAdapter.fetchBridgeJson === "function") {
      const res = await _bridgeAdapter.fetchBridgeJson("/api/cowork/folders/connect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, name }),
      });
      const ok = Boolean(res.ok && res.data && res.data.success !== false);
      const error = ok
        ? ""
        : (res.data && res.data.error) || res.message || "Could not mount folder into Cowork.";
      result = { ok, data: res.data || null, error, res };
    } else {
      result = { ok: false, data: null, error: "Bridge adapter not configured.", res: null };
    }

    if (!result.ok) {
      const errMsg =
        result.error ||
        (result.data && result.data.error) ||
        "Could not mount folder into Cowork.";
      setError(errMsg);
      return { ok: false, error: errMsg, data: result.data || null };
    }

    clearError();
    const refreshed = await refreshFolders();
    if (typeof uiActionHandlers.populateCoworkRunComposerSelectors === "function") {
      uiActionHandlers.populateCoworkRunComposerSelectors({ folders: _state.folders });
    }
    return { ok: true, error: "", data: result.data || null, folders: refreshed.folders };
  }

  async function disconnectFolder(folderId, { button = null, busyLabel = "Disconnecting..." } = {}) {
    let result;
    if (button && typeof _bridgeAdapter.runBridgeAction === "function") {
      result = await _bridgeAdapter.runBridgeAction("/api/cowork/folders/disconnect", {
        body: { folder_id: folderId },
        button,
        busyLabel,
        errorTitle: "Disconnect Failed",
        errorMessage: "Could not disconnect folder.",
      });
    } else if (typeof _bridgeAdapter.fetchBridgeJson === "function") {
      const res = await _bridgeAdapter.fetchBridgeJson("/api/cowork/folders/disconnect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ folder_id: folderId }),
      });
      const ok = Boolean(res.ok && res.data && res.data.success !== false);
      const error = ok
        ? ""
        : (res.data && res.data.error) || res.message || "Could not disconnect folder.";
      result = { ok, data: res.data || null, error, res };
    } else {
      result = { ok: false, data: null, error: "Bridge adapter not configured.", res: null };
    }

    if (!result.ok) {
      const errMsg =
        result.error ||
        (result.data && result.data.error) ||
        "Could not disconnect folder.";
      setError(errMsg);
      return { ok: false, error: errMsg, data: result.data || null };
    }

    clearError();
    const refreshed = await refreshFolders();
    if (typeof uiActionHandlers.populateCoworkRunComposerSelectors === "function") {
      uiActionHandlers.populateCoworkRunComposerSelectors({ folders: _state.folders });
    }
    return { ok: true, error: "", data: result.data || null, folders: refreshed.folders };
  }

  return Object.freeze({
    configureBridge: configureWorkspaceContextBridge,
    getSnapshot,
    subscribe,
    setFolders,
    setError,
    clearError,
    setActiveRunFolder,
    refreshFolders,
    connectFolder,
    disconnectFolder,
  });
})();
