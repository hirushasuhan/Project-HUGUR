import { z } from "zod";

export interface ZodConfigurable {
  config?: (options: { jitless: boolean }) => unknown;
}

/**
 * Disable runtime JIT codegen (`new Function`) BEFORE any @openuidev/* module
 * initializes Zod schemas so strict `script-src 'self'` CSP produces zero violations.
 */
export function configureZodJitless(zodModule: ZodConfigurable = z): boolean {
  if (typeof zodModule.config !== "function") {
    return false;
  }
  try {
    zodModule.config({ jitless: true });
    return true;
  } catch {
    // ignore if unsupported
    return false;
  }
}

configureZodJitless();
