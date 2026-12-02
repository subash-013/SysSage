import type { Parent, Root, RootContent } from 'mdast';
import {
  Children,
  cloneElement,
  isValidElement,
  memo,
  useState,
  type HTMLAttributes,
  type ReactElement,
  type ReactNode,
  type TableHTMLAttributes,
} from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

const CITATION_CLASS = 'citation-chip';
/** Lists and tables longer than this show only their first rows until "Show all" is used. */
export const COLLAPSE_LIMIT = 10;

function ShowAllButton({
  expanded,
  total,
  onToggle,
}: {
  expanded: boolean;
  total: number;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={expanded}
      className="mt-1 rounded-lg border border-line px-3 py-1 text-xs font-medium text-accent hover:bg-surface-hover"
    >
      {expanded ? `Show top ${COLLAPSE_LIMIT}` : `Show all ${total}`}
    </button>
  );
}

/** Keeps the first `limit` element children (and any whitespace text between them). */
function takeElements(children: ReactNode, limit: number): { shown: ReactNode[]; total: number } {
  const all = Children.toArray(children);
  const total = all.filter((child) => isValidElement(child)).length;
  const shown: ReactNode[] = [];
  let seen = 0;
  for (const child of all) {
    if (isValidElement(child)) {
      if (seen >= limit) break;
      seen += 1;
    }
    shown.push(child);
  }
  return { shown, total };
}

function CollapsibleList({
  ordered,
  listProps,
  children,
}: {
  ordered: boolean;
  listProps: HTMLAttributes<HTMLUListElement | HTMLOListElement>;
  children?: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const { shown, total } = takeElements(children, COLLAPSE_LIMIT);
  const List = ordered ? 'ol' : 'ul';
  const collapsible = total > COLLAPSE_LIMIT;
  return (
    <>
      <List {...listProps}>{collapsible && !expanded ? shown : children}</List>
      {collapsible ? (
        <ShowAllButton
          expanded={expanded}
          total={total}
          onToggle={() => setExpanded((value) => !value)}
        />
      ) : null}
    </>
  );
}

function CollapsibleTable({
  tableProps,
  children,
}: {
  tableProps: TableHTMLAttributes<HTMLTableElement>;
  children?: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  let total = 0;
  const limited = Children.map(children, (child) => {
    if (!isValidElement(child) || child.type !== 'tbody') return child;
    const body = child as ReactElement<{ children?: ReactNode }>;
    const taken = takeElements(body.props.children, COLLAPSE_LIMIT);
    total = taken.total;
    return cloneElement(body, undefined, taken.shown);
  });
  const collapsible = total > COLLAPSE_LIMIT;
  return (
    <>
      <div className="table-wrap">
        <table {...tableProps}>{collapsible && !expanded ? limited : children}</table>
      </div>
      {collapsible ? (
        <ShowAllButton
          expanded={expanded}
          total={total}
          onToggle={() => setExpanded((value) => !value)}
        />
      ) : null}
    </>
  );
}
const CITATION_PATTERN = /\[(E\d+)\]/g;

function splitText(value: string): RootContent[] {
  const out: RootContent[] = [];
  let last = 0;
  for (const match of value.matchAll(CITATION_PATTERN)) {
    const index = match.index;
    if (index > last) out.push({ type: 'text', value: value.slice(last, index) });
    out.push({
      type: 'inlineCode',
      value: match[1] ?? '',
      data: { hProperties: { className: [CITATION_CLASS] } },
    });
    last = index + match[0].length;
  }
  if (last < value.length) out.push({ type: 'text', value: value.slice(last) });
  return out;
}

function transform(parent: Parent): void {
  parent.children = parent.children.flatMap((child): RootContent[] => {
    if (child.type === 'text') return splitText(child.value);
    if ('children' in child) transform(child);
    return [child];
  });
}

/** Turns `[E1234]` in text into marked inline-code nodes, which `components.code` renders as chips. */
function remarkCitations() {
  return (tree: Root): void => {
    transform(tree);
  };
}

function remarkSeparateTableProse() {
  return (tree: Root, file: { value: string | Uint8Array }): void => {
    const lines = String(file.value).split(/\r?\n/);
    function visit(parent: Parent): void {
      parent.children = parent.children.flatMap((child): RootContent[] => {
        if (child.type === 'table' && (child.children[0]?.children.length ?? 0) > 1) {
          const isProse = (row: (typeof child.children)[number]) => {
            const source = lines[(row.position?.start.line ?? 0) - 1] ?? '';
            const cells = row.children;
            return (
              !source.includes('|') &&
              /[.!?]\s*$/.test(source) &&
              cells.slice(1).every((cell) => cell.children.length === 0)
            );
          };
          const index = child.children.findIndex((row, i) => i > 0 && isProse(row));
          if (index > 0 && child.children.slice(index).every(isProse)) {
            return [
              { ...child, children: child.children.slice(0, index) },
              ...child.children.slice(index).map((row): RootContent => ({
                type: 'paragraph',
                children: row.children[0]?.children ?? [],
              })),
            ];
          }
        }
        if ('children' in child) visit(child);
        return [child];
      });
    }
    visit(tree);
  };
}

const components: Components = {
  code({ className, children, node, ...rest }) {
    if (className?.split(' ').includes(CITATION_CLASS)) {
      return (
        <span
          className="ml-0.5 inline-block rounded bg-chip px-1.5 py-0.5 align-baseline font-mono text-[0.8em] leading-none text-chip-fg"
          aria-label={`Event ${typeof children === 'string' ? children : ''}`}
          data-testid="citation"
        >
          {children}
        </span>
      );
    }
    return (
      <code className={className} {...rest}>
        {children}
      </code>
    );
  },
  a({ node, children, ...rest }) {
    return (
      <a {...rest} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  },
  table({ node, children, ...rest }) {
    return <CollapsibleTable tableProps={rest}>{children}</CollapsibleTable>;
  },
  ul({ node, children, ...rest }) {
    return (
      <CollapsibleList ordered={false} listProps={rest}>
        {children}
      </CollapsibleList>
    );
  },
  ol({ node, children, ...rest }) {
    return (
      <CollapsibleList ordered listProps={rest}>
        {children}
      </CollapsibleList>
    );
  },
};

const remarkPlugins = [remarkGfm, remarkSeparateTableProse, remarkCitations];

function MarkdownImpl({ children }: { children: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={remarkPlugins} components={components}>
        {children}
      </ReactMarkdown>
    </div>
  );
}

export const Markdown = memo(MarkdownImpl);
