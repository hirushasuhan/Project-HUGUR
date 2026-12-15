/**
 * Bundled ES module bridge to Tauri 2.0 IPC & event APIs.
 * Replaces global `window.__TAURI__` usage so `withGlobalTauri: false` and strict CSP
 * (`script-src 'self'`) are enforced across HUGUR Studio.
 */
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export interface CspViolationRecord {
  blockedURI: string;
  violatedDirective: string;
  effectiveDirective: string;
  sourceFile: string;
  lineNumber: number;
}

const cspViolations: CspViolationRecord[] = [];

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("securitypolicyviolation", (ev: SecurityPolicyViolationEvent) => {
    cspViolations.push({
      blockedURI: ev.blockedURI || "",
      violatedDirective: ev.violatedDirective || "",
      effectiveDirective: ev.effectiveDirective || "",
      sourceFile: ev.sourceFile || "",
      lineNumber: ev.lineNumber || 0,
    });
  });
}

export function isTauriRuntime(): boolean {
  try {
    return Boolean(isTauri());
  } catch {
    return false;
  }
}

export async function invokeTauriCommand<T = unknown>(
  cmd: string,
  args: Record<string, unknown> = {},
): Promise<T | null> {
  if (!isTauriRuntime()) {
    return null;
  }
  try {
    return await invoke<T>(cmd, args);
  } catch (err) {
    console.warn("Tauri invoke error:", cmd, err);
    return null;
  }
}

export async function listenTauriEvent<T = unknown>(
  eventName: string,
  handler: (payload: T) => void,
): Promise<UnlistenFn | null> {
  if (!isTauriRuntime()) {
    return null;
  }
  try {
    return await listen<T>(eventName, (ev) => {
      handler(ev.payload);
    });
  } catch (err) {
    console.warn("Tauri listen error:", eventName, err);
    return null;
  }
}

export function getCspViolations(): CspViolationRecord[] {
  return cspViolations.slice();
}

export async function maybeRunE2ESelfTest(): Promise<void> {
  if (!isTauriRuntime()) {
    return;
  }
  let enabled = false;
  try {
    enabled = Boolean(await invoke<boolean>("get_e2e_mode"));
  } catch {
    return;
  }
  if (!enabled) {
    return;
  }

  try {
    // Allow splash window WM_CLOSE to settle and lazy-load OpenUI bundle under strict CSP
    await new Promise((r) => setTimeout(r, 250));
    const winObj = window as unknown as Record<string, unknown>;
    const openuiHost = winObj.HugurOpenUIHost as { ensureLoaded?: () => Promise<unknown> } | undefined;
    if (openuiHost && typeof openuiHost.ensureLoaded === "function") {
      try {
        await openuiHost.ensureLoaded();
      } catch {
        // Handled below via openuiParsed / openuiError
      }
    }
    const waitDeadline = Date.now() + 8000;
    while (!winObj.__HugurOpenUI && Date.now() < waitDeadline) {
      await new Promise((r) => setTimeout(r, 100));
    }

    const globalTauriPresent = typeof winObj["__TAURI__"] !== "undefined";
    const isTauriNow = isTauriRuntime();
    const bridgeConfig = await invokeTauriCommand<{ port: number; token: string }>("get_bridge_config");
    const engineStatus = await invokeTauriCommand<Record<string, unknown>>("get_engine_status");

    let bridgeHttpStatus = 0;
    let bridgeOk = false;
    let bridgeError: string | null = null;
    if (bridgeConfig && bridgeConfig.port && bridgeConfig.token) {
      try {
        const resp = await fetch(`http://127.0.0.1:${bridgeConfig.port}/api/models/recommended`, {
          method: "GET",
          headers: { "X-PAI-Token": bridgeConfig.token },
        });
        bridgeHttpStatus = resp.status;
        bridgeOk = resp.ok;
      } catch (err) {
        bridgeError = String(err);
      }
    }

    let openuiParsed = false;
    let openuiError: string | null = null;
    try {
      const oui = winObj.__HugurOpenUI as { parseOpenUI?: (src: string) => unknown } | undefined;
      if (oui && typeof oui.parseOpenUI === "function") {
        const parsed = oui.parseOpenUI('root = Card(title="E2E Strict CSP Check")');
        openuiParsed = Boolean(parsed);
      }
    } catch (err) {
      openuiError = String(err);
    }

    const report = {
      ok: true,
      globalTauriPresent,
      isTauri: isTauriNow,
      bridgeConfig: bridgeConfig
        ? { port: bridgeConfig.port, tokenLength: String(bridgeConfig.token || "").length }
        : null,
      engineStatus,
      bridgeHttpStatus,
      bridgeOk,
      bridgeError,
      openuiParsed,
      openuiError,
      cspViolations: getCspViolations(),
    };

    await invoke("submit_e2e_report", { report });
  } catch (err) {
    try {
      await invoke("submit_e2e_report", {
        report: { ok: false, error: String(err) },
      });
    } catch {
      // Ignore secondary reporting failure
    }
  }
}

declare global {
  interface Window {
    __HUGUR_E2E__?: Readonly<{
      isTauri: () => boolean;
      invoke: typeof invokeTauriCommand;
      getCspViolations: () => CspViolationRecord[];
    }>;
  }
}

if (typeof window !== "undefined") {
  window.__HUGUR_E2E__ = Object.freeze({
    isTauri: isTauriRuntime,
    invoke: invokeTauriCommand,
    getCspViolations,
  });
}
