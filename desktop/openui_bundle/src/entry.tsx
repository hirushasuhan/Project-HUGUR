import { z } from "zod";

// Disable runtime JIT codegen (`new Function`) so OpenUI works cleanly under strict CSP
if (typeof (z as any).config === "function") {
  try {
    (z as any).config({ jitless: true });
  } catch {
    // ignore if unsupported
  }
}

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

interface OpenUIErrorBoundaryProps {
  children?: React.ReactNode;
  resetKey?: unknown;
  onError?: (error: unknown) => void;
}

interface OpenUIErrorBoundaryState {
  hasError: boolean;
  message: string;
}

class OpenUIErrorBoundary extends React.Component<
  OpenUIErrorBoundaryProps,
  OpenUIErrorBoundaryState
> {
  constructor(props: OpenUIErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: unknown): OpenUIErrorBoundaryState {
    const msg =
      error instanceof Error && error.message
        ? error.message
        : String(error || "Unexpected render error");
    return { hasError: true, message: msg };
  }

  componentDidCatch(error: unknown): void {
    if (typeof this.props.onError === "function") {
      try {
        this.props.onError(error);
      } catch {
        // ignore callback failures
      }
    }
  }

  componentDidUpdate(prevProps: OpenUIErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, message: "" });
    }
  }

  render(): React.ReactNode {
    if (this.state.hasError) {
      return (
        <div role="alert" className="hugur-openui-error-fallback">
          <strong>Interactive UI failed to render.</strong>{" "}
          <span>{this.state.message}</span>
        </div>
      );
    }
    return this.props.children;
  }
}

window.__HugurOpenUI = {
  React,
  createRoot,
  Renderer,
  ErrorBoundary: OpenUIErrorBoundary,
  ThemeProvider,
  hugurFullLibrary,
  parseOpenUI: parse,
  autoClose,
  sanitizeHref: hugurSanitizeHref,
  sanitizeImageSrc: hugurSanitizeImageSrc,
};
