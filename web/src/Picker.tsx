import { useId, useMemo, useRef, useState } from "react";
import { signature, type Model } from "./model";

export interface Option { key: string; text: string; note: string }

interface Props {
  label: string;
  placeholder: string;
  options: (query: string) => Option[];
  onPick: (option: Option) => void;
  autoFocus?: boolean;
}

/** A text box that lists matches while you type. */
export function Picker({ label, placeholder, options, onPick, autoFocus }: Props) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState(0);
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const found = useMemo(() => (open ? options(query.trim()) : []), [open, query, options]);
  const pick = (o: Option) => { onPick(o); setQuery(""); setOpen(false); input.current?.blur(); };
  return (
    <div className="picker">
      <input
        ref={input} value={query} placeholder={placeholder} aria-label={label} autoFocus={autoFocus} spellCheck={false}
        role="combobox" aria-expanded={open && found.length > 0} aria-controls={id} aria-autocomplete="list"
        aria-activedescendant={found[at] ? `${id}-${at}` : undefined}
        onChange={(e) => { setQuery(e.target.value); setAt(0); setOpen(true); }}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setAt((n) => Math.min(n + 1, found.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setAt((n) => Math.max(n - 1, 0)); }
          else if (e.key === "Enter" && found[at]) pick(found[at]);
          else if (e.key === "Escape") { setOpen(false); input.current?.blur(); }
        }}
      />
      {open && (found.length > 0 || query) && (
        <ul className="options" id={id} role="listbox">
          {found.map((o, i) => (
            <li key={o.key} id={`${id}-${i}`} role="option" aria-selected={i === at}
              onMouseDown={(e) => { e.preventDefault(); pick(o); }} onMouseEnter={() => setAt(i)}>
              <span>{o.text}</span><small>{o.note}</small>
            </li>
          ))}
          {!found.length && <li className="none">Nothing matches</li>}
        </ul>
      )}
    </div>
  );
}

const MOST = 40;

/** Exact names first, then names that start with the query, then the rest. */
function ranked<T>(all: T[], query: string, name: (t: T) => string, full: (t: T) => string): T[] {
  const q = query.toLowerCase();
  const rank = (t: T) => {
    const n = name(t).toLowerCase();
    return n === q ? 0 : n.startsWith(q) ? 1 : n.includes(q) ? 2 : full(t).toLowerCase().includes(q) ? 3 : 9;
  };
  return all.map((t) => [rank(t), t] as const).filter(([r]) => r < 9)
    .sort((a, b) => a[0] - b[0] || name(a[1]).length - name(b[1]).length || full(a[1]).localeCompare(full(b[1])))
    .slice(0, MOST).map(([, t]) => t);
}

export const itemOptions = (model: Model, kinds: string[]) => (query: string): Option[] =>
  ranked(model.graph.items.filter((i) => kinds.includes(i.kind)), query, (i) => i.name, (i) => i.id)
    .map((i) => ({ key: i.id, text: i.name, note: `${i.form ?? i.kind} · ${i.declared_in ? model.items.get(i.declared_in)?.name : i.namespace || i.at[0]!.file}` }));

export const pathOptions = (paths: string[], note: string) => (query: string): Option[] =>
  ranked(paths, query, (p) => p, (p) => p).map((p) => ({ key: p, text: p, note }));

/** Methods and functions with a body, which a sequence diagram can start from. */
export const startOptions = (model: Model) => {
  const starts = model.graph.items.filter((i) => model.graph.bodies[i.id]);
  return (query: string): Option[] => ranked(starts, query, (i) => i.name, (i) => i.id)
    .map((i) => ({ key: i.id, text: signature(i), note: i.declared_in ? model.items.get(i.declared_in)!.name : i.namespace || i.at[0]!.file }));
};

export const searchOptions = (model: Model) => {
  const items = itemOptions(model, ["class", "function"]), folders = pathOptions(model.folders, "folder");
  return (query: string) => (query
    ? [...items(query).slice(0, 30), ...folders(query).slice(0, 10).map((o) => ({ ...o, key: `folder:${o.key}` }))]
    : []);
};
