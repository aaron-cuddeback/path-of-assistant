"use client";

import {
  Children,
  cloneElement,
  isValidElement,
  memo,
  useMemo,
  useRef,
  type ReactElement,
  type ReactNode,
} from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { type PassivePlan, type TreeLayoutNode, openTradeLink } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import {
  type PassiveNodeAction,
  type PassiveNodeHighlight,
  type PassiveNodeLookup,
  type SectionIntent,
  getSectionIntentAtOffset,
  parseHeadingSections,
  resolveMatchedNodeWithAction,
} from "@/lib/passiveTreeLookup";

interface MarkdownRendererProps {
  content: string;
  passiveLookup?: PassiveNodeLookup | null;
  allocatedNodeIds?: ReadonlySet<string>;
  allocatedDistances?: ReadonlyMap<string, number>;
  passivePlan?: PassivePlan | null;
  pinnedPassiveNodeId?: string | null;
  isTreeTabOpen?: boolean;
  onHoverPassiveNode?: (highlight: PassiveNodeHighlight | null) => void;
  onClickPassiveNode?: (highlight: PassiveNodeHighlight) => void;
}

const REMARK_PLUGINS = [remarkGfm];

const BASE_MARKDOWN_COMPONENTS: Components = {
  a: ({ href, children }) => (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => void openTradeLink(e, href)}
    >
      {children}
    </a>
  ),
};

interface LinkifyContext {
  lookup: PassiveNodeLookup;
  allocatedIds?: ReadonlySet<string>;
  allocatedDistances?: ReadonlyMap<string, number>;
  passivePlan?: PassivePlan | null;
  pinnedNodeId?: string | null;
  isTreeTabOpen?: boolean;
  sectionIntent: SectionIntent;
  onHover?: (highlight: PassiveNodeHighlight | null) => void;
  onClick?: (highlight: PassiveNodeHighlight) => void;
  beforeText: string;
  t: ReturnType<typeof useI18n>["t"];
  ts: ReturnType<typeof useI18n>["ts"];
}

interface TextSegmentSpec {
  text: string;
  followingText: string;
  inEmphasis: boolean;
  keyPrefix: string;
}

interface ChildWalkSpec {
  inEmphasis: boolean;
  keyPrefix: string;
  trailingFromParent: string;
}

const ACTION_STYLE_MAP: Record<PassiveNodeAction, { pinned: string; idle: string; dot: string }> = {
  remove: {
    pinned: "bg-rose-500/20 text-rose-200 decoration-rose-400",
    idle: "text-rose-200/95 decoration-rose-400/70 hover:bg-rose-500/15 hover:text-rose-100",
    dot: "bg-rose-400",
  },
  add: {
    pinned: "bg-emerald-500/20 text-emerald-200 decoration-emerald-400",
    idle: "text-emerald-200/95 decoration-emerald-400/70 hover:bg-emerald-500/15 hover:text-emerald-100",
    dot: "bg-emerald-400",
  },
  neutral: {
    pinned: "bg-slate-400/20 text-slate-100 decoration-slate-300",
    idle: "text-slate-200 decoration-slate-400/70 hover:bg-slate-400/15 hover:text-white",
    dot: "bg-slate-400",
  },
  allocated: {
    pinned: "bg-[#dfba78]/20 text-[#f8e3b0] decoration-[#dfba78]",
    idle: "text-[#f0d290] decoration-[#dfba78]/65 hover:bg-[#dfba78]/15 hover:text-[#fae6b6]",
    dot: "bg-[#f0c665]",
  },
};

const NODE_TYPE_NAMES: Record<string, string> = {
  keystone: "Keystone",
  notable: "Notable",
  jewel: "Jewel Socket",
};

const ACTION_LABEL_KEYS = {
  remove: "tree.suggested_remove",
  add: "tree.suggested_add",
  neutral: "tree.not_allocated",
  allocated: "tree.allocated",
} as const;

function actionStyles(action: PassiveNodeAction, isPinned: boolean): string {
  const entry = ACTION_STYLE_MAP[action];
  return isPinned ? entry.pinned : entry.idle;
}

function actionDot(action: PassiveNodeAction): string {
  return ACTION_STYLE_MAP[action].dot;
}

function extractPlainText(node: ReactNode): string {
  if (typeof node === "string") return node;
  if (typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractPlainText).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractPlainText(node.props?.children);
  }
  return "";
}

function buildPassiveTooltip(
  resolved: TreeLayoutNode,
  matchTotal: number,
  action: PassiveNodeAction,
  ctx: LinkifyContext
): string {
  const isPinned = ctx.pinnedNodeId === resolved.id;
  const typeLabel = ctx.ts(NODE_TYPE_NAMES[resolved.t] ?? "Small Passive");
  const statusLabel = ctx.t(ACTION_LABEL_KEYS[action]);
  const countSuffix = matchTotal > 1 ? ` × ${matchTotal}` : "";
  const pinHintKey = isPinned
    ? "tree.link_unpin"
    : ctx.isTreeTabOpen
      ? "tree.link_pin"
      : "tree.link_show";
  return [
    `${resolved.ln || resolved.n} (${typeLabel} • ${statusLabel}${countSuffix})`,
    ...resolved.s.slice(0, 4).map((s) => `• ${s}`),
    ctx.t(pinHintKey),
  ].join("\n");
}

function renderPassiveLinkButton(opts: {
  key: string;
  label: string;
  highlight: PassiveNodeHighlight;
  ctx: LinkifyContext;
}): ReactElement {
  const { key, label, highlight, ctx } = opts;
  const { node: resolved, nodes: resolvedNodes, action } = highlight;
  const isPinned = ctx.pinnedNodeId === resolved.id;
  const tooltip = buildPassiveTooltip(resolved, resolvedNodes.length, action, ctx);

  return (
    <button
      key={key}
      type="button"
      title={tooltip}
      onMouseEnter={() => ctx.onHover?.(highlight)}
      onMouseLeave={() => ctx.onHover?.(null)}
      onFocus={() => ctx.onHover?.(highlight)}
      onBlur={() => ctx.onHover?.(null)}
      onMouseDown={(e) => e.preventDefault()}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        ctx.onClick?.({ ...highlight, pinned: true });
      }}
      className={`inline items-baseline rounded-sm px-0.5 font-inherit underline decoration-dotted underline-offset-[3px] transition-colors cursor-pointer ${actionStyles(
        action,
        isPinned
      )}`}
    >
      <span
        aria-hidden="true"
        className={`mr-1 inline-block h-1.5 w-1.5 rounded-full align-middle ${actionDot(action)}`}
      />
      {label}
    </button>
  );
}

function matchPassiveAtOffset(
  spec: TextSegmentSpec,
  match: RegExpExecArray,
  lastIdx: number,
  ctx: LinkifyContext
) {
  const matchedStr = match[0];
  const start = match.index;
  const prefix = spec.text.slice(lastIdx, start);
  const contextBefore = (ctx.beforeText + prefix).slice(-140);
  const afterInSegment = spec.text.slice(start + matchedStr.length);
  const contextAfter = (afterInSegment + spec.followingText).slice(0, 60);
  const resolved = resolveMatchedNodeWithAction(
    ctx.lookup,
    matchedStr,
    contextBefore,
    contextAfter,
    ctx.sectionIntent,
    ctx.allocatedIds,
    ctx.allocatedDistances,
    spec.inEmphasis,
    ctx.passivePlan
  );
  if (!resolved) return null;
  return { matchedStr, start, prefix, contextBefore, resolved };
}

function linkifyTextSegment(spec: TextSegmentSpec, ctx: LinkifyContext): ReactNode {
  const regex = ctx.lookup.regex;
  if (!regex || !spec.text) {
    ctx.beforeText = (ctx.beforeText + spec.text).slice(-140);
    return spec.text;
  }

  regex.lastIndex = 0;
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  const nodes: ReactNode[] = [];
  let matchCount = 0;

  while ((match = regex.exec(spec.text)) !== null) {
    const hit = matchPassiveAtOffset(spec, match, lastIdx, ctx);
    if (!hit) continue;
    if (hit.start > lastIdx) nodes.push(hit.prefix);
    ctx.beforeText = hit.contextBefore;
    nodes.push(
      renderPassiveLinkButton({
        key: `${spec.keyPrefix}-pnode-${matchCount++}-${hit.resolved.node.id}`,
        label: hit.matchedStr,
        highlight: hit.resolved,
        ctx,
      })
    );
    ctx.beforeText = (ctx.beforeText + hit.matchedStr).slice(-140);
    lastIdx = hit.start + hit.matchedStr.length;
  }

  if (nodes.length === 0) {
    ctx.beforeText = (ctx.beforeText + spec.text).slice(-140);
    return spec.text;
  }
  if (lastIdx < spec.text.length) {
    const tail = spec.text.slice(lastIdx);
    nodes.push(tail);
    ctx.beforeText = (ctx.beforeText + tail).slice(-140);
  }
  return nodes;
}

const SKIP_TAGS = new Set(["a", "pre", "code", "button", "script", "style"]);
const BLOCK_TAGS = new Set(["p", "li", "td", "th", "blockquote", "h2", "h3"]);
const EMPHASIS_TAGS = new Set(["strong", "b", "em", "i"]);

type MarkdownChildElement = ReactElement<{ children?: ReactNode; node?: { tagName?: string } }>;

function getMarkdownTag(el: MarkdownChildElement): string {
  if (typeof el.type === "string") return el.type.toLowerCase();
  return el.props.node?.tagName ?? "";
}

function linkifyElementNode(
  el: MarkdownChildElement,
  opts: { nextKey: string; nextSiblingText: string; inEmphasis: boolean },
  ctx: LinkifyContext
): ReactNode {
  const tag = getMarkdownTag(el);
  if (SKIP_TAGS.has(tag) || BLOCK_TAGS.has(tag) || el.props?.children === undefined) {
    return el;
  }
  const nextChildren = linkifyChildren(el.props.children, ctx, {
    inEmphasis: opts.inEmphasis || EMPHASIS_TAGS.has(tag),
    keyPrefix: opts.nextKey,
    trailingFromParent: opts.nextSiblingText,
  });
  return cloneElement(el, { key: el.key ?? `${opts.nextKey}-el` }, nextChildren);
}

const DEFAULT_WALK_SPEC: ChildWalkSpec = {
  inEmphasis: false,
  keyPrefix: "r",
  trailingFromParent: "",
};

function linkifyChildren(
  children: ReactNode,
  ctx: LinkifyContext,
  walk: ChildWalkSpec = DEFAULT_WALK_SPEC
): ReactNode {
  const arr = Children.toArray(children);
  return arr.map((child, idx) => {
    const nextSiblingText =
      idx + 1 < arr.length
        ? arr.slice(idx + 1).map(extractPlainText).join("").slice(0, 60)
        : walk.trailingFromParent;
    const nextKey = `${walk.keyPrefix}-${idx}`;

    if (typeof child === "string") {
      return linkifyTextSegment(
        {
          text: child,
          followingText: nextSiblingText,
          inEmphasis: walk.inEmphasis,
          keyPrefix: nextKey,
        },
        ctx
      );
    }
    if (isValidElement<{ children?: ReactNode; node?: { tagName?: string } }>(child)) {
      return linkifyElementNode(
        child,
        { nextKey, nextSiblingText, inEmphasis: walk.inEmphasis },
        ctx
      );
    }
    return child;
  });
}

type BlockTag = "p" | "li" | "td" | "th" | "blockquote" | "h2" | "h3";

interface RendererStateSnapshot {
  passiveLookup?: PassiveNodeLookup | null;
  headingSections: ReturnType<typeof parseHeadingSections>;
  allocatedNodeIds?: ReadonlySet<string>;
  allocatedDistances?: ReadonlyMap<string, number>;
  passivePlan?: PassivePlan | null;
  pinnedPassiveNodeId?: string | null;
  isTreeTabOpen?: boolean;
  onHoverPassiveNode?: (highlight: PassiveNodeHighlight | null) => void;
  onClickPassiveNode?: (highlight: PassiveNodeHighlight) => void;
  t: ReturnType<typeof useI18n>["t"];
  ts: ReturnType<typeof useI18n>["ts"];
}

function makeBlockWrapper(Tag: BlockTag, stateRef: { current: RendererStateSnapshot }) {
  function BlockComponent({
    children,
    node,
  }: {
    children?: ReactNode;
    node?: { position?: { start?: { offset?: number } } };
  }) {
    const s = stateRef.current;
    if (!s.passiveLookup?.regex) return <Tag>{children}</Tag>;
    const offset = node?.position?.start?.offset;
    const ctx: LinkifyContext = {
      lookup: s.passiveLookup,
      allocatedIds: s.allocatedNodeIds,
      allocatedDistances: s.allocatedDistances,
      passivePlan: s.passivePlan,
      pinnedNodeId: s.pinnedPassiveNodeId,
      isTreeTabOpen: s.isTreeTabOpen,
      sectionIntent: getSectionIntentAtOffset(s.headingSections, offset),
      onHover: s.onHoverPassiveNode,
      onClick: s.onClickPassiveNode,
      beforeText: "",
      t: s.t,
      ts: s.ts,
    };
    return <Tag>{linkifyChildren(children, ctx)}</Tag>;
  }
  return BlockComponent;
}

const MarkdownRenderer = memo(function MarkdownRenderer({
  content,
  passiveLookup,
  allocatedNodeIds,
  allocatedDistances,
  passivePlan,
  pinnedPassiveNodeId,
  isTreeTabOpen,
  onHoverPassiveNode,
  onClickPassiveNode,
}: MarkdownRendererProps) {
  const { t, ts } = useI18n();
  const headingSections = useMemo(
    () => (passiveLookup?.regex ? parseHeadingSections(content) : []),
    [content, passiveLookup]
  );

  const snapshot: RendererStateSnapshot = {
    passiveLookup,
    headingSections,
    allocatedNodeIds,
    allocatedDistances,
    passivePlan,
    pinnedPassiveNodeId,
    isTreeTabOpen,
    onHoverPassiveNode,
    onClickPassiveNode,
    t,
    ts,
  };
  const stateRef = useRef<RendererStateSnapshot>(snapshot);
  stateRef.current = snapshot;

  const hasLookup = Boolean(passiveLookup?.regex);

  const components = useMemo<Components>(() => {
    if (!hasLookup) return BASE_MARKDOWN_COMPONENTS;
    return {
      ...BASE_MARKDOWN_COMPONENTS,
      p: makeBlockWrapper("p", stateRef),
      li: makeBlockWrapper("li", stateRef),
      td: makeBlockWrapper("td", stateRef),
      th: makeBlockWrapper("th", stateRef),
      blockquote: makeBlockWrapper("blockquote", stateRef),
      h2: makeBlockWrapper("h2", stateRef),
      h3: makeBlockWrapper("h3", stateRef),
    };
  }, [hasLookup]);

  return (
    <div className="poe-markdown text-sm sm:text-[15px] text-zinc-200">
      <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={components}>
        {content}
      </ReactMarkdown>
    </div>
  );
});

export default MarkdownRenderer;
