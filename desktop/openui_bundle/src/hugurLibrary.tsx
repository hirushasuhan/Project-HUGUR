import React from "react";
import { defineComponent } from "@openuidev/react-lang";
import {
  Card as OpenUICard,
  CardSourceContext,
  openuiChatLibrary,
  Sources as OpenUISources,
} from "@openuidev/react-ui";
import { MarkDownRenderer as OpenUIMarkDownRenderer } from "@openuidev/react-ui/MarkDownRenderer";
import { Image as OpenUIImage } from "@openuidev/react-ui/Image";
import { ImageBlock as OpenUIImageBlock } from "@openuidev/react-ui/ImageBlock";

/**
 * Sanitize link hrefs emitted inside OpenUI MarkDownRenderer.
 * Blocks javascript:, vbscript:, data:, file:, and unknown schemes.
 */
export function hugurSanitizeHref(rawUrl: unknown): string {
  if (!rawUrl || typeof rawUrl !== "string") return "#";
  const trimmed = rawUrl.trim();
  const lower = trimmed.toLowerCase();
  if (
    lower.startsWith("javascript:") ||
    lower.startsWith("vbscript:") ||
    lower.startsWith("data:") ||
    lower.startsWith("file:")
  ) {
    return "#";
  }
  if (/^(https?:|mailto:|\/|\.\/|#)/i.test(trimmed)) {
    return trimmed;
  }
  return "#";
}

/**
 * Sanitize image sources against HUGUR's Tauri CSP (`img-src 'self' asset: tauri: data: http://127.0.0.1:*`).
 * Rejects SVG data URIs and unapproved external hosts.
 */
export function hugurSanitizeImageSrc(rawSrc: unknown): string {
  if (!rawSrc || typeof rawSrc !== "string") return "";
  const trimmed = rawSrc.trim();
  const lower = trimmed.toLowerCase();
  if (lower.startsWith("data:image/")) {
    if (lower.startsWith("data:image/svg")) return "";
    if (/^data:image\/(png|jpeg|jpg|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(trimmed)) {
      return trimmed;
    }
    return "";
  }
  if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//i.test(trimmed)) {
    return trimmed;
  }
  if (/^(\/generated_images\/|\/assets\/|asset:|tauri:)/i.test(trimmed)) {
    return trimmed;
  }
  return "";
}

const origComps = openuiChatLibrary.components;

const SafeMarkDownRenderer = defineComponent({
  name: "MarkDownRenderer",
  props: origComps.MarkDownRenderer.props as any,
  description: origComps.MarkDownRenderer.description,
  component: ({ props }) => (
    <OpenUIMarkDownRenderer
      textMarkdown={String(props.textMarkdown ?? "")}
      variant={props.variant as "clear" | "card" | "sunk" | undefined}
      options={{
        components: {
          a({ href, children, ...rest }: any) {
            const safeHref = hugurSanitizeHref(href);
            return (
              <a
                href={safeHref}
                target="_blank"
                rel="noopener noreferrer"
                className="openui-markdown-renderer-link"
                {...rest}
              >
                {children}
              </a>
            );
          },
        },
      }}
    />
  ),
});

const SafeImage = defineComponent({
  name: "Image",
  props: origComps.Image.props as any,
  description: origComps.Image.description,
  component: ({ props }) => {
    const safeSrc = hugurSanitizeImageSrc(props.src);
    if (!safeSrc) {
      return (
        <div className="hugur-openui-img-blocked">
          Image blocked or unavailable offline: {String(props.alt || "image")}
        </div>
      );
    }
    return <OpenUIImage src={safeSrc} alt={String(props.alt ?? "")} />;
  },
});

const SafeImageBlock = defineComponent({
  name: "ImageBlock",
  props: origComps.ImageBlock.props as any,
  description: origComps.ImageBlock.description,
  component: ({ props }) => {
    const safeSrc = hugurSanitizeImageSrc(props.src);
    if (!safeSrc) {
      return (
        <div className="hugur-openui-img-blocked">
          Image blocked or unavailable offline: {String(props.alt || "image")}
        </div>
      );
    }
    return <OpenUIImageBlock src={safeSrc} alt={props.alt ? String(props.alt) : undefined} />;
  },
});

const OrigImageGalleryComp = origComps.ImageGallery.component;
const SafeImageGallery = defineComponent({
  name: "ImageGallery",
  props: origComps.ImageGallery.props as any,
  description: origComps.ImageGallery.description,
  component: (renderProps) => {
    const rawImages = Array.isArray(renderProps.props?.images) ? renderProps.props.images : [];
    const safeImages = rawImages
      .map((im: any) => ({ ...im, src: hugurSanitizeImageSrc(im?.src) }))
      .filter((im: any) => !!im.src);
    if (!safeImages.length) {
      return <div className="hugur-openui-img-blocked">Images blocked or unavailable offline.</div>;
    }
    return <OrigImageGalleryComp {...renderProps} props={{ ...renderProps.props, images: safeImages }} />;
  },
});

const OrigImageTextComp = origComps.ImageText.component;
const SafeImageText = defineComponent({
  name: "ImageText",
  props: origComps.ImageText.props as any,
  description: origComps.ImageText.description,
  component: (renderProps) => {
    const safeSrc = hugurSanitizeImageSrc(renderProps.props?.src);
    return <OrigImageTextComp {...renderProps} props={{ ...renderProps.props, src: safeSrc }} />;
  },
});

const OrigImageTextLargeComp = origComps.ImageTextLarge.component;
const SafeImageTextLarge = defineComponent({
  name: "ImageTextLarge",
  props: origComps.ImageTextLarge.props as any,
  description: origComps.ImageTextLarge.description,
  component: (renderProps) => {
    const safeSrc = hugurSanitizeImageSrc(renderProps.props?.src);
    return <OrigImageTextLargeComp {...renderProps} props={{ ...renderProps.props, src: safeSrc }} />;
  },
});

const OrigVisualCardBlockComp = origComps.VisualCardBlock.component;
const SafeVisualCardBlock = defineComponent({
  name: "VisualCardBlock",
  props: origComps.VisualCardBlock.props as any,
  description: origComps.VisualCardBlock.description,
  component: (renderProps) => {
    const items = Array.isArray(renderProps.props?.items) ? renderProps.props.items : [];
    const safeItems = items.map((item: any) =>
      item && item.props
        ? { ...item, props: { ...item.props, bgImageSrc: hugurSanitizeImageSrc(item.props.bgImageSrc) } }
        : item
    );
    return <OrigVisualCardBlockComp {...renderProps} props={{ ...renderProps.props, items: safeItems }} />;
  },
});

const SafeCard = defineComponent({
  name: "Card",
  props: origComps.Card.props as any,
  description: origComps.Card.description,
  component: ({ props, renderNode }) => {
    const rawSources = Array.isArray(props.sources) ? props.sources : [];
    const safeSources = rawSources.map((s: any) => {
      const cleaned = s?.url ? hugurSanitizeHref(s.url) : "#";
      const titleStr = String(s?.title ?? "").trim();
      const sourceStr = String(s?.sourceName ?? "").trim();
      const hasRawHttp = Boolean(s?.url && typeof s.url === "string" && /^https?:\/\//i.test(s.url.trim()));
      let resolvedUrl: string | undefined =
        cleaned && cleaned !== "#" ? cleaned : undefined;
      if (!resolvedUrl && !hasRawHttp && !s?.url && (titleStr || sourceStr)) {
        const q = `${sourceStr} ${titleStr}`.trim();
        resolvedUrl = `https://www.google.com/search?q=${encodeURIComponent(q)}`;
      }
      return {
        title: titleStr,
        sourceName: sourceStr,
        url: resolvedUrl,
        // Omit external Google s2/favicons requests blocked by Tauri CSP so SourceFaviconImage renders the crisp globe SVG icon instead of a broken <img>
        faviconUrl: "",
      };
    });
    return (
      <CardSourceContext.Provider value={safeSources}>
        <OpenUICard
          width="full"
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "var(--openui-space-m)",
          }}
        >
          {renderNode(props.children)}
          <OpenUISources />
        </OpenUICard>
      </CardSourceContext.Provider>
    );
  },
});

export const hugurFullLibrary = openuiChatLibrary.extend({
  components: {
    override: [
      SafeCard,
      SafeMarkDownRenderer,
      SafeImage,
      SafeImageBlock,
      SafeImageGallery,
      SafeImageText,
      SafeImageTextLarge,
      SafeVisualCardBlock,
    ],
  },
});

export const COMPACT_COMPONENT_NAMES = [
  "Card",
  "CardHeader",
  "InlineHeader",
  "TextContent",
  "MarkDownRenderer",
  "Callout",
  "CodeBlock",
  "Separator",
  "Table",
  "Col",
  "BarChart",
  "LineChart",
  "HorizontalBarChart",
  "PieChart",
  "Series",
  "Slice",
  "Form",
  "FormControl",
  "Label",
  "Input",
  "TextArea",
  "Select",
  "SelectItem",
  "CheckBoxGroup",
  "CheckBoxItem",
  "RadioGroup",
  "RadioItem",
  "Button",
  "Buttons",
  "FollowUpBlock",
  "FollowUpItem",
  "Tabs",
  "TabItem",
  "TagBlock",
  "Tag",
  "EntityList",
  "ListBlock",
  "ListItem",
] as const;
