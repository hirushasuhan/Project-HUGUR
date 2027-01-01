import { generatePrompt } from "@openuidev/lang-core";
import { openuiChatExamples } from "@openuidev/react-ui/genui-lib";
import { COMPACT_COMPONENT_NAMES, hugurFullLibrary } from "./hugurLibrary";

const HUGUR_COMMON_RULES = [
  "Use inline mode: answer conversational or code-editing questions in normal Markdown, and emit ```openui-lang fenced blocks whenever structured charts, tables, forms, KPI cards, or interactive workflows make the answer clearer.",
  "Never emit raw `]]>openui:scripts` blocks or JavaScript code inside UI specs.",
  "For `Image` / `ImageBlock`, NEVER invent external `https://` image URLs (such as picsum.photos or unsplash); only reference local HUGUR `/generated_images/` or `/assets/` paths when provided.",
  "Always place `root = Card([...])` as the first line inside each ```openui-lang block so the layout streams top-down immediately.",
];

const COMPACT_EXAMPLES = [
  `Example 1 — Data Table:
\`\`\`openui-lang
root = Card([hdr, tbl])
hdr = CardHeader("Language Popularity", "Top 5 languages")
tbl = Table([Col("Language", langs), Col("Share %", shares)])
langs = ["Python", "TypeScript", "Rust", "Go", "Java"]
shares = [31.2, 22.8, 14.5, 11.4, 20.1]
\`\`\``,
  `Example 2 — Grouped Bar Chart:
\`\`\`openui-lang
root = Card([hdr, chart])
hdr = CardHeader("Quarterly Revenue", "Product A vs Product B")
chart = BarChart(labels, [s1, s2], "grouped")
labels = ["Q1", "Q2", "Q3", "Q4"]
s1 = Series("Product A", [120, 150, 180, 210])
s2 = Series("Product B", [90, 110, 140, 165])
\`\`\``,
  `Example 3 — Interactive Form:
\`\`\`openui-lang
root = Card([hdr, frm])
hdr = CardHeader("Deploy Configuration", "Choose environment options")
frm = Form("deploy_cfg", btns, [envCtrl, notesCtrl])
envCtrl = FormControl("Environment", Select("env", [SelectItem("staging", "Staging"), SelectItem("prod", "Production")], "Select...", { required: true }))
notesCtrl = FormControl("Release Notes", TextArea("notes", "Summary of changes...", 3))
btns = Buttons([Button("Apply Config", @ToAssistant("Apply deployment config"), "primary")])
\`\`\``,
];

export const MICRO_COMPONENT_NAMES = [
  "Card",
  "CardHeader",
  "TextContent",
  "Callout",
  "Table",
  "Col",
  "BarChart",
  "LineChart",
  "PieChart",
  "Series",
  "Slice",
  "Form",
  "FormControl",
  "Input",
  "TextArea",
  "Select",
  "SelectItem",
  "Buttons",
  "Button",
  "FollowUpBlock",
  "FollowUpItem",
] as const;

export interface OpenUISpecShape {
  root?: string;
  components: Record<string, { signature: string; description?: string }>;
  componentGroups?: Array<{ name: string; components: string[]; notes?: string[] }>;
}

export function buildSubsetPrompt(
  fullSpec: OpenUISpecShape,
  names: readonly string[],
  examples: string[],
): string {
  const subset = new Set<string>(names);
  const subComponents: Record<string, { signature: string; description?: string }> = {};
  const missing: string[] = [];
  for (const name of names) {
    const specEntry = fullSpec.components[name];
    if (!specEntry) {
      missing.push(name);
      continue;
    }
    subComponents[name] = specEntry;
  }
  if (missing.length > 0) {
    throw new Error(
      `buildSubsetPrompt: unknown component(s) absent from fullSpec.components: ${missing.join(", ")}`,
    );
  }
  const subGroups = (fullSpec.componentGroups ?? [])
    .map((g) => ({
      ...g,
      components: g.components.filter((c) => subset.has(c)),
    }))
    .filter((g) => g.components.length > 0);
  return generatePrompt({
    root: "Card",
    components: subComponents,
    componentGroups: subGroups,
    inlineMode: true,
    examples,
    additionalRules: HUGUR_COMMON_RULES,
  });
}

export default function buildSpec() {
  const fullSpec = hugurFullLibrary.toSpec();
  const fullPrompt = hugurFullLibrary.prompt({
    inlineMode: true,
    examples: openuiChatExamples.slice(0, 5),
    additionalRules: HUGUR_COMMON_RULES,
  });

  const compactPrompt = buildSubsetPrompt(fullSpec, COMPACT_COMPONENT_NAMES, COMPACT_EXAMPLES);
  const microPrompt = buildSubsetPrompt(fullSpec, MICRO_COMPONENT_NAMES, COMPACT_EXAMPLES.slice(0, 3));

  return {
    version: "1.0.0",
    root: fullSpec.root || "Card",
    components: fullSpec.components,
    compact_components: [...COMPACT_COMPONENT_NAMES],
    micro_components: [...MICRO_COMPONENT_NAMES],
    full_prompt: fullPrompt,
    compact_prompt: compactPrompt,
    micro_prompt: microPrompt,
  };
}
