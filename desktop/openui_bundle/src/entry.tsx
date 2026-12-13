// Imported first so Zod runs with `jitless: true` before any @openuidev/* schema initializes
import "./zodJitless";
import { parse, autoClose } from "@openuidev/lang-core";
import { Renderer } from "@openuidev/react-lang";
import { ThemeProvider } from "@openuidev/react-ui";
import React from "react";
import { createRoot } from "react-dom/client";
import { hugurFullLibrary, hugurSanitizeHref, hugurSanitizeImageSrc } from "./hugurLibrary";

declare global {
  interface Window {
    __HugurOpenUI?: unknown;
  }
}

window.__HugurOpenUI = {
  React,
  createRoot,
  Renderer,
  ThemeProvider,
  hugurFullLibrary,
  parseOpenUI: parse,
  autoClose,
  sanitizeHref: hugurSanitizeHref,
  sanitizeImageSrc: hugurSanitizeImageSrc,
};
