import katex from "katex";
import "katex/contrib/mhchem";

globalThis.katex = katex;
if (typeof self !== "undefined") {
  self.katex = katex;
}
if (typeof window !== "undefined") {
  window.katex = katex;
}
