import { useEffect, useMemo, useState, type ReactNode } from "react";
import { tidy } from "./filters";
import type { Model } from "./model";
import { itemOptions, pathOptions, Picker } from "./Picker";
import type { Certainty, Filters, ItemKind, LinkKind, Visibility } from "./types";

const KINDS: [ItemKind, string][] = [["class", "Classes"], ["function", "Functions"], ["field", "Fields"], ["method", "Methods"]];
const VISIBILITY: [Visibility, string][] = [["public", "Public"], ["protected", "Protected"], ["private", "Private"]];
const LINKS: [LinkKind, string][] = [["inherits", "Inherits"], ["implements", "Implements"], ["uses", "Uses"], ["calls", "Calls"]];
const CERTAINTY: [Certainty, string][] = [["certain", "Certain"], ["guessed", "Guessed"], ["unknown", "Unknown"]];

function Group({ title, children }: { title: string; children: ReactNode }) {
  return <fieldset><legend>{title}</legend>{children}</fieldset>;
}

function Toggles<T extends string>({ all, on, onChange }: { all: [T, string][]; on: T[]; onChange: (on: T[]) => void }) {
  return (
    <div className="toggles">
      {all.map(([key, text]) => (
        <label key={key}>
          <input type="checkbox" checked={on.includes(key)}
            onChange={(e) => onChange(all.map(([k]) => k).filter((k) => (k === key ? e.target.checked : on.includes(k))))} />
          <span>{text}</span>
        </label>
      ))}
    </div>
  );
}

export function FilterPanel({ model, filters, onChange }: { model: Model; filters: Filters; onChange: (f: Filters) => void }) {
  const set = (change: Partial<Filters>) => onChange(tidy({ ...filters, ...change }));
  const classes = useMemo(() => itemOptions(model, ["class", "function"]), [model]);
  const folders = useMemo(() => pathOptions(model.folders, "folder"), [model]);
  const spaces = useMemo(() => pathOptions(model.namespaces, "namespace"), [model]);
  /** All on means no filter */
  const some = <T,>(on: T[], all: unknown[]) => (on.length === all.length ? undefined : on);
  const shown = <T extends string>(all: [T, string][], hidden?: T[]) => all.map(([k]) => k).filter((k) => !hidden?.includes(k));
  const hidden = <T extends string>(all: [T, string][], on: T[]) => all.map(([k]) => k).filter((k) => !on.includes(k));
  const near = filters.near;
  return (
    <div className="filters">
      <Group title="Around a class">
        {near ? (
          <div className="near">
            <button className="chosen" title={near.item} onClick={() => set({ near: undefined })}>
              <span>{model.items.get(near.item)?.name ?? near.item}</span><i aria-label="Remove">×</i>
            </button>
            <label>Steps
              <input type="number" min={0} max={20} value={near.steps}
                onChange={(e) => set({ near: { ...near, steps: Math.max(0, Math.min(20, Math.round(+e.target.value) || 0)) } })} />
            </label>
          </div>
        ) : <Picker label="Choose a class to look around" placeholder="Choose a class" options={classes}
              onPick={(o) => set({ near: { item: o.key, steps: 1 } })} />}
      </Group>
      <Group title="Folder">
        <Picker label="Add a folder" placeholder="Add a folder" options={folders}
          onPick={(o) => set({ folders: [...new Set([...(filters.folders ?? []), o.key])] })} />
      </Group>
      {model.namespaces.length > 0 && (
        <Group title="Namespace">
          <Picker label="Add a namespace" placeholder="Add a namespace" options={spaces}
            onPick={(o) => set({ namespaces: [...new Set([...(filters.namespaces ?? []), o.key])] })} />
        </Group>
      )}
      <NameFilter filters={filters} set={set} />
      {model.languages.length > 1 && (
        <Group title="Language">
          <Toggles all={model.languages.map((l) => [l, l] as [string, string])} on={filters.languages ?? model.languages}
            onChange={(on) => set({ languages: some(on, model.languages) })} />
        </Group>
      )}
      <Group title="Item types">
        <Toggles all={KINDS} on={filters.kinds ?? KINDS.map(([k]) => k)} onChange={(on) => set({ kinds: some(on, KINDS) })} />
      </Group>
      <Group title="Visibility">
        <Toggles all={VISIBILITY} on={filters.visibility ?? VISIBILITY.map(([k]) => k)}
          onChange={(on) => set({ visibility: some(on, VISIBILITY) })} />
      </Group>
      <Group title="Links">
        <Toggles all={LINKS} on={shown(LINKS, filters.hide_links)} onChange={(on) => set({ hide_links: hidden(LINKS, on) })} />
      </Group>
      <Group title="Certainty of links">
        <Toggles all={CERTAINTY} on={shown(CERTAINTY, filters.hide_certainty)}
          onChange={(on) => set({ hide_certainty: hidden(CERTAINTY, on) })} />
      </Group>
    </div>
  );
}

/** Applies when you stop typing, so one name is one step for Undo. */
function NameFilter({ filters, set }: { filters: Filters; set: (f: Partial<Filters>) => void }) {
  const [text, setText] = useState(filters.name?.text ?? "");
  const [pattern, setPattern] = useState(filters.name?.pattern ?? false);
  useEffect(() => {
    setText(filters.name?.text ?? "");
    if (filters.name) setPattern(!!filters.name.pattern);
  }, [filters.name]);
  useEffect(() => {
    if (text === (filters.name?.text ?? "") && (!text || pattern === !!filters.name?.pattern)) return;
    const timer = setTimeout(() => set({ name: { text, pattern } }), 350);
    return () => clearTimeout(timer);
  });
  const broken = pattern && text && (() => { try { new RegExp(text); return false; } catch { return true; } })();
  return (
    <Group title="Name">
      <input value={text} placeholder={pattern ? "^Heat.*Task$" : "Part of a name"} aria-label="Name contains" spellCheck={false}
        aria-invalid={!!broken} onChange={(e) => setText(e.target.value)} />
      <label className="check"><input type="checkbox" checked={pattern} onChange={(e) => setPattern(e.target.checked)} />Use as a pattern</label>
      {broken && <p className="problem">That pattern isn’t complete, so it matches nothing.</p>}
    </Group>
  );
}

