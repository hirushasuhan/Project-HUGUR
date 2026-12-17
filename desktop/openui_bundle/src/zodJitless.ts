import { z } from "zod";

// Disable runtime JIT codegen (`new Function`) BEFORE any @openuidev/* module
// initializes Zod schemas so strict `script-src 'self'` CSP produces zero violations.
if (typeof (z as any).config === "function") {
  try {
    (z as any).config({ jitless: true });
  } catch {
    // ignore if unsupported
  }
}
