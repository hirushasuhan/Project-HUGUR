import hljs from "highlight.js/lib/common";

globalThis.hljs = hljs;
if (typeof self !== "undefined") {
  self.hljs = hljs;
}
if (typeof window !== "undefined") {
  window.hljs = hljs;
}
