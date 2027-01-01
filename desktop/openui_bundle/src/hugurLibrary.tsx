import React from "react";
import {
  defineComponent,
  parseStructuredRules,
  useFormValidation,
  useIsStreaming,
  useStateField,
} from "@openuidev/react-lang";
import {
  Card as OpenUICard,
  CardSourceContext,
  openuiChatLibrary,
  Sources as OpenUISources,
} from "@openuidev/react-ui";
import { FormControl as OpenUIFormControl, Hint as OpenUIHint } from "@openuidev/react-ui/FormControl";
import { Label as OpenUILabel } from "@openuidev/react-ui/Label";
import { MarkDownRenderer as OpenUIMarkDownRenderer } from "@openuidev/react-ui/MarkDownRenderer";
import { Image as OpenUIImage } from "@openuidev/react-ui/Image";
import { ImageBlock as OpenUIImageBlock } from "@openuidev/react-ui/ImageBlock";
import {
  Select as OpenUISelect,
  SelectContent as OpenUISelectContent,
  SelectItem as OpenUISelectItem,
  SelectTrigger as OpenUISelectTrigger,
  SelectValue as OpenUISelectValue,
} from "@openuidev/react-ui/Select";

/**
 * Sanitize link hrefs emitted inside OpenUI MarkDownRenderer.
 * Blocks javascript:, vbscript:, data:, file:, and unknown schemes.
 * Returns "" when the URL is blocked or invalid so callers render inert text instead of active anchors.
 */
export function hugurSanitizeHref(rawUrl: unknown): string {
  if (!rawUrl || typeof rawUrl !== "string") return "";
  const trimmed = rawUrl.trim();
  const lower = trimmed.toLowerCase();
  if (
    lower.startsWith("javascript:") ||
    lower.startsWith("vbscript:") ||
    lower.startsWith("data:") ||
    lower.startsWith("file:")
  ) {
    return "";
  }
  if (/^(https?:|mailto:|\/|\.\/|#)/i.test(trimmed)) {
    return trimmed;
  }
  return "";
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

const SELECT_SIZE_MAP = {
  small: "sm",
  medium: "md",
  large: "lg",
} as const;

export type OpenUISelectSize = (typeof SELECT_SIZE_MAP)[keyof typeof SELECT_SIZE_MAP];

export function resolveSelectSize(size: unknown): OpenUISelectSize {
  if (typeof size === "string" && size in SELECT_SIZE_MAP) {
    return SELECT_SIZE_MAP[size as keyof typeof SELECT_SIZE_MAP];
  }
  return "md";
}

interface GalleryImageInput {
  src?: unknown;
  alt?: unknown;
  details?: unknown;
  [key: string]: unknown;
}

interface SafeGalleryImage extends GalleryImageInput {
  src: string;
  alt: string;
}

interface BlockedImageTextProps {
  title?: unknown;
  subtitle?: unknown;
  alt?: unknown;
}

interface VisualCardItemLike {
  props?: {
    bgImageSrc?: unknown;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

interface RawCardSource {
  url?: unknown;
  title?: unknown;
  sourceName?: unknown;
}

interface FormControlInputNode {
  type?: unknown;
  props?: {
    name?: string | { name?: string };
    rules?: { required?: boolean };
  };
}

const SafeMarkDownRenderer = defineComponent({
  name: "MarkDownRenderer",
  props: origComps.MarkDownRenderer.props,
  description: origComps.MarkDownRenderer.description,
  component: ({ props }) => (
    <OpenUIMarkDownRenderer
      textMarkdown={String(props.textMarkdown ?? "")}
      variant={props.variant as "clear" | "card" | "sunk" | undefined}
      options={{
        components: {
          a({ href, children, ...rest }: React.ComponentPropsWithoutRef<"a">) {
            const safeHref = hugurSanitizeHref(href);
            if (!safeHref) {
              return (
                <span className="hugur-openui-link-blocked" data-blocked-link="true">
                  {children}
                  <span className="hugur-openui-link-blocked-note"> (blocked link)</span>
                </span>
              );
            }
            const isHashAnchor = safeHref.startsWith("#");
            return (
              <a
                href={safeHref}
                target={isHashAnchor ? undefined : "_blank"}
                rel={isHashAnchor ? undefined : "noopener noreferrer"}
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
  props: origComps.Image.props,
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
  props: origComps.ImageBlock.props,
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
    return <OpenUIImageBlock src={safeSrc} alt={String(props.alt ?? "")} />;
  },
});

const OrigImageGalleryComp = origComps.ImageGallery.component;
const SafeImageGallery = defineComponent({
  name: "ImageGallery",
  props: origComps.ImageGallery.props,
  description: origComps.ImageGallery.description,
  component: (renderProps) => {
    const rawImages: GalleryImageInput[] = Array.isArray(renderProps.props?.images)
      ? (renderProps.props.images as GalleryImageInput[])
      : [];
    const safeImages: SafeGalleryImage[] = [];
    const blockedAlts: string[] = [];
    let blockedCount = 0;

    for (const im of rawImages) {
      const safeSrc = hugurSanitizeImageSrc(im?.src);
      const desc = String(im?.alt ?? im?.details ?? "").trim();
      if (safeSrc) {
        safeImages.push({
          ...im,
          src: safeSrc,
          alt: im?.alt != null ? String(im.alt) : desc,
        });
      } else {
        blockedCount += 1;
        if (desc) blockedAlts.push(desc);
      }
    }

    if (!safeImages.length) {
      return (
        <div className="hugur-openui-img-blocked">
          Images blocked or unavailable offline
          {blockedAlts.length ? `: ${blockedAlts.join(", ")}` : "."}
        </div>
      );
    }
    if (blockedCount > 0) {
      return (
        <div className="hugur-openui-gallery-wrap">
          <OrigImageGalleryComp {...renderProps} props={{ ...renderProps.props, images: safeImages }} />
          <div className="hugur-openui-img-blocked">
            Blocked or unavailable images:{" "}
            {blockedAlts.length ? blockedAlts.join(", ") : `${blockedCount} image(s)`}
          </div>
        </div>
      );
    }
    return <OrigImageGalleryComp {...renderProps} props={{ ...renderProps.props, images: safeImages }} />;
  },
});

function renderBlockedImageTextFallback(props: BlockedImageTextProps | undefined, large: boolean) {
  const title = props?.title != null ? String(props.title).trim() : "";
  const subtitle = props?.subtitle != null ? String(props.subtitle).trim() : "";
  const altLabel = String(props?.alt || title || "image");
  return (
    <div
      className={
        "hugur-openui-img-blocked hugur-openui-img-text-fallback" +
        (large ? " hugur-openui-img-text-fallback--large" : "")
      }
    >
      <div className="hugur-openui-img-blocked-note">
        Image blocked or unavailable offline: {altLabel}
      </div>
      {title ? <div className="hugur-openui-img-text-title">{title}</div> : null}
      {subtitle ? <div className="hugur-openui-img-text-subtitle">{subtitle}</div> : null}
    </div>
  );
}

const OrigImageTextComp = origComps.ImageText.component;
const SafeImageText = defineComponent({
  name: "ImageText",
  props: origComps.ImageText.props,
  description: origComps.ImageText.description,
  component: (renderProps) => {
    const safeSrc = hugurSanitizeImageSrc(renderProps.props?.src);
    if (!safeSrc) {
      return renderBlockedImageTextFallback(renderProps.props, false);
    }
    const alt = String(renderProps.props?.alt ?? renderProps.props?.title ?? "");
    return <OrigImageTextComp {...renderProps} props={{ ...renderProps.props, src: safeSrc, alt }} />;
  },
});

const OrigImageTextLargeComp = origComps.ImageTextLarge.component;
const SafeImageTextLarge = defineComponent({
  name: "ImageTextLarge",
  props: origComps.ImageTextLarge.props,
  description: origComps.ImageTextLarge.description,
  component: (renderProps) => {
    const safeSrc = hugurSanitizeImageSrc(renderProps.props?.src);
    if (!safeSrc) {
      return renderBlockedImageTextFallback(renderProps.props, true);
    }
    const alt = String(renderProps.props?.alt ?? renderProps.props?.title ?? "");
    return <OrigImageTextLargeComp {...renderProps} props={{ ...renderProps.props, src: safeSrc, alt }} />;
  },
});

const OrigVisualCardBlockComp = origComps.VisualCardBlock.component;
const SafeVisualCardBlock = defineComponent({
  name: "VisualCardBlock",
  props: origComps.VisualCardBlock.props,
  description: origComps.VisualCardBlock.description,
  component: (renderProps) => {
    const items: VisualCardItemLike[] = Array.isArray(renderProps.props?.items)
      ? (renderProps.props.items as VisualCardItemLike[])
      : [];
    const safeItems = items.map((item) =>
      item && item.props
        ? { ...item, props: { ...item.props, bgImageSrc: hugurSanitizeImageSrc(item.props.bgImageSrc) } }
        : item
    );
    return <OrigVisualCardBlockComp {...renderProps} props={{ ...renderProps.props, items: safeItems }} />;
  },
});

const SafeCard = defineComponent({
  name: "Card",
  props: origComps.Card.props,
  description: origComps.Card.description,
  component: ({ props, renderNode }) => {
    const rawSources: RawCardSource[] = Array.isArray(props.sources)
      ? (props.sources as RawCardSource[])
      : [];
    const safeSources = rawSources.map((s) => {
      const cleaned = s?.url ? hugurSanitizeHref(s.url) : "";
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

interface HugurFormControlLabelContextValue {
  labelId: string;
  labelText: string;
}

const HugurFormControlLabelContext =
  React.createContext<HugurFormControlLabelContextValue | null>(null);

const AccessibleFormControl = defineComponent({
  name: "FormControl",
  props: origComps.FormControl.props,
  description: origComps.FormControl.description,
  component: ({ props, renderNode }) => {
    const formValidation = useFormValidation();
    const labelId = React.useId();
    const inputObj = props.input as FormControlInputNode | undefined;
    const rawName = inputObj?.type === "element" ? inputObj.props?.name : undefined;
    const fieldName =
      typeof rawName === "object" && rawName?.name ? rawName.name : (rawName as string | undefined);
    const error = fieldName ? formValidation?.errors[fieldName] : undefined;
    const isRequired = inputObj?.type === "element" && inputObj.props?.rules?.required === true;
    const labelStr = String(props.label ?? "");
    const labelText = labelStr.trim();
    const labelCtx = React.useMemo(
      () => ({ labelId, labelText }),
      [labelId, labelText],
    );

    return (
      <OpenUIFormControl>
        <OpenUILabel
          id={labelId}
          className="text-sm font-medium"
          required={isRequired}
          htmlFor={fieldName}
        >
          {labelStr}
        </OpenUILabel>
        <HugurFormControlLabelContext.Provider value={labelCtx}>
          {renderNode(props.input)}
        </HugurFormControlLabelContext.Provider>
        {error ? (
          <OpenUIHint hasError={true}>
            <svg
              aria-hidden="true"
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <circle cx="12" cy="12" r="10" />
              <line x1="12" y1="8" x2="12" y2="12" />
              <line x1="12" y1="16" x2="12.01" y2="16" />
            </svg>
            {error}
          </OpenUIHint>
        ) : props.hint ? (
          <OpenUIHint>{String(props.hint)}</OpenUIHint>
        ) : null}
      </OpenUIFormControl>
    );
  },
});

const AccessibleSelect = defineComponent({
  name: "Select",
  props: origComps.Select.props,
  description: origComps.Select.description,
  component: ({ props }) => {
    const isStreaming = useIsStreaming();
    const formValidation = useFormValidation();
    const labelCtx = React.useContext(HugurFormControlLabelContext);

    const field = useStateField(props.name, props.value);

    const rules = React.useMemo(() => parseStructuredRules(props.rules), [props.rules]);
    const hasRules = rules.length > 0;
    const items = (
      (props.items ?? []) as Array<{ props: { value: string; label?: string } }>
    ).filter((item) => item?.props?.value);

    const value = field.value ?? "";

    const handleChange = React.useCallback(
      (val: string) => {
        field.setValue(val);
        if (hasRules) {
          formValidation?.validateField(field.name, val, rules);
        }
      },
      [field, formValidation, hasRules, rules],
    );

    React.useEffect(() => {
      if (!isStreaming && hasRules && formValidation) {
        formValidation.registerField(field.name, rules, () => field.value);
        return () => formValidation.unregisterField(field.name);
      }
      return undefined;
    }, [field.name, field.value, formValidation, hasRules, isStreaming, rules]);

    const hasContextLabel = Boolean(labelCtx?.labelId && labelCtx.labelText);
    const placeholderText = String(props.placeholder ?? "").trim();
    const nameText = String(props.name ?? field.name ?? "").trim();
    const fallbackAriaLabel = hasContextLabel
      ? undefined
      : placeholderText || nameText || "Select option";

    return (
      <OpenUISelect
        name={field.name}
        value={value}
        onValueChange={handleChange}
        disabled={isStreaming}
        size={resolveSelectSize(props.size)}
      >
        <OpenUISelectTrigger
          aria-labelledby={hasContextLabel ? labelCtx!.labelId : undefined}
          aria-label={fallbackAriaLabel}
        >
          <OpenUISelectValue placeholder={props.placeholder || "Select..."} />
        </OpenUISelectTrigger>
        <OpenUISelectContent>
          {items.map((item, i) => (
            <OpenUISelectItem key={i} value={item.props.value}>
              {item.props.label || item.props.value}
            </OpenUISelectItem>
          ))}
        </OpenUISelectContent>
      </OpenUISelect>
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
      AccessibleFormControl,
      AccessibleSelect,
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
