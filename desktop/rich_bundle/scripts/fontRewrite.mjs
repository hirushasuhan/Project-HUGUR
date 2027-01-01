const KATEX_FONT_FACE_SRC_RE =
  /src:url\((fonts\/[^)]+\.woff2)\) format\("woff2"\)(?:,url\([^)]+\) format\("[^"]+"\))*/g;

/**
 * Rewrite KaTeX `@font-face` `src:` declarations to keep only local `.woff2` entries
 * so no missing `.woff`/`.ttf` requests occur at runtime.
 */
export function rewriteKatexFontFaceToWoff2Only(rawCss) {
  if (typeof rawCss !== "string") {
    throw new TypeError("Expected KaTeX CSS input to be a string");
  }
  const inputWoff2Count = (rawCss.match(/fonts\/[^)]+\.woff2/g) || []).length;
  const rewritten = rawCss.replace(
    KATEX_FONT_FACE_SRC_RE,
    'src:url($1) format("woff2")',
  );
  const outputWoff2Count = (rewritten.match(/fonts\/[^)]+\.woff2/g) || []).length;
  if (inputWoff2Count > 0 && outputWoff2Count !== inputWoff2Count) {
    throw new Error(
      `KaTeX font-face rewrite dropped .woff2 entries (${outputWoff2Count} remaining vs ${inputWoff2Count} input)`,
    );
  }
  return rewritten;
}
