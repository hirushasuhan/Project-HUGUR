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
