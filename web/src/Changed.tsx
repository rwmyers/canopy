import { useMemo, useState } from "react";
import type { Selection } from "./ClassDiagram";
import { KINDS, mergeLines, STEPS } from "./compare";
import type { SourcePlace } from "./api";
import { signature, twin, type Model } from "./model";
import type { Change, Item, StepChange, Suggestion } from "./types";
import { titleOf } from "./views";

/** A change as a small mark: a sign where there's little room, or its name. */
export function Mark({ change, word }: { change?: Change; word?: boolean }) {
  if (!change) return null;
  const [sign, name, meaning] = KINDS[change];
  return <em className={`mark ${change}${word ? "" : " sign"}`} title={meaning}>{word ? name : <><span aria-hidden="true">{sign}</span><span className="unseen">{name}</span></>}</em>;
}

export function StepMark({ change, was, elsewhere }: { change?: StepChange; was?: string; elsewhere?: boolean }) {
  if (!change) return null;
  const [sign, name] = STEPS[change];
  const says = elsewhere ? (change === "removed" ? "Where this call went before" : "Where this call goes now") : was !== undefined ? `${name}. Before: ${was}` : name;
  return <em className={`mark sign ${change}`} title={says}><span aria-hidden="true">{elsewhere ? "→" : sign}</span><span className="unseen">{says}</span></em>;
}

const places = (item: Pick<Item, "at">) => [...new Set(item.at.map((p) => p.file))].join(", ");
const FIELDS: Record<string, string> = {
  at: "File", form: "Kind", kind: "Kind", name: "Name", namespace: "Namespace", visibility: "Visibility", type: "Type", params: "Parameters", returns: "Returns",
};

/** What's different about an item, before and after. */
export function Differences({ item, follow }: { item: Item; follow?: () => void }) {
  if (!item.change) return null;
  const was = item.was ?? {}, what = item.what ?? [];
  const show = (key: string, from: Partial<Item>): string => {
    const value = (from as Record<string, unknown>)[key];
    if (value === null || value === undefined) return "none";
    if (key === "at") return places(from as Item);
    if (key === "params") return `(${(value as NonNullable<Item["params"]>).map((p) => (p.name ? `${p.type.text} ${p.name}` : p.type.text)).join(", ")})`;
    if (typeof value === "object") return (value as { text: string }).text;
    return String(value);
  };
  const plain = what.filter((key) => key in FIELDS);
  const flags = what.filter((key) => ["virtual", "static", "abstract"].includes(key));
  return (
    <div className="differences">
      <p><Mark change={item.change} word /> {KINDS[item.change][2]}.</p>
      {plain.length > 0 && <dl>{plain.map((key) => (
        <div key={key} data-field={key}><dt>{FIELDS[key]}</dt><dd><del>{show(key, was as Partial<Item>)}</del> → <ins>{show(key, item)}</ins></dd></div>))}</dl>}
      {flags.map((key) => <p key={key} data-field={key}>{(item as unknown as Record<string, unknown>)[key] ? `It’s ${key} now.` : `It’s no longer ${key}.`}</p>)}
      {what.includes("doc") && <div data-field="doc"><h3>Comment before</h3><p className="doc">{was.doc ?? "It had none."}</p></div>}
      {what.includes("body") && <p data-field="body">Its steps changed. {follow && <button className="go" onClick={follow}>Show them</button>}</p>}
      {what.includes("targets") && item.change !== "targets" && <p data-field="targets">A call in it can reach something else now.</p>}
    </div>
  );
}

/** One piece of source in both scans, with the lines that came and went. */
export function Both({ before, now }: { before: SourcePlace; now: SourcePlace }) {
  const lines = useMemo(() => mergeLines(before, now), [before, now]);
  const same = lines.every((l) => !l.change);
  return (
    <figure className="excerpt">
      <figcaption>{before.file === now.file ? "" : `${before.file}:${before.line} → `}{now.file}:{now.line}</figcaption>
      <pre>{lines.map((l, i) => <span key={i} data-line={l.line} className={l.change} data-sign={l.change ? KINDS[l.change][0] : " "}>{l.text}{"\n"}</span>)}</pre>
      {same && <p>The code itself is the same.</p>}
      {(!!before.cut || !!now.cut) && <p>Only the first 400 lines are compared.</p>}
      {(before.changed || now.changed) && <p className="problem">A file has changed since its scan and isn’t in Git as it was, so the lines may be off.</p>}
    </figure>
  );
}

const ORDER: Change[] = ["added", "removed", "changed", "targets", "doc"];
const SOME = 200;

export interface Renames {
  suggestions: Suggestion[];
  accepted: [string, string][];
  accept: (pairs: Suggestion[]) => void;
  refuse: (one: Suggestion) => void;
  undo: (one: [string, string]) => void;
  busy: boolean;
}

/** Everything that changed, as a list to click through. */
export function ChangeList({ model, skip, selected, select, follow, renames }: {
  model: Model; skip: Change[]; selected: Selection; select: (id: string) => void; follow: (id: string) => void; renames: Renames;
}) {
  const [all, setAll] = useState(false);
  const rows = useMemo(() => {
    const found = [...model.boxes.values()].flatMap((box) => {
      const change = model.boxChange(box.id);
      if (!change || ![...model.changesIn.get(box.id)!].some((c) => !skip.includes(c))) return [];
      // All of what's in a class that came or went did the same
      const members = change === "added" || change === "removed" ? [] : box.members.filter((m) => m.change && !skip.includes(m.change));
      return [{ box, change, members }];
    });
    return found.sort((a, b) => ORDER.indexOf(a.change) - ORDER.indexOf(b.change) || a.box.title.localeCompare(b.box.title) || a.box.id.localeCompare(b.box.id));
  }, [model, skip]);
  const chosen = selected && "item" in selected ? selected.item : "";
  const short = (id: string) => {
    const title = titleOf(id), at = id.lastIndexOf(`${title}(`);
    return (at < 0 ? title : id.slice(at).replace(/ \[[^\]]*\]$/, "")) + twin(id);
  };
  const why = (s: Suggestion) => s.because === "members" ? `${s.shared} of ${s.of} members match` : s.because === "body" ? "It has the same steps" : "It has the same name";
  const { suggestions, accepted } = renames;
  const shown = all ? rows : rows.slice(0, SOME);
  return (
    <section className="change-list" aria-label="What changed">
      {suggestions.length > 0 && <div className="renames">
        <h3>Possibly renamed</h3>
        {suggestions.length > 1 && <button disabled={renames.busy} onClick={() => renames.accept(suggestions)}>Accept all {suggestions.length}</button>}
        <ul>{suggestions.map((s) => (
          <li key={s.from} data-rename={s.from}>
            <span title={`${s.from}\n${s.to}`}><b>{short(s.from)}</b> → <b>{short(s.to)}</b></span>
            <small>{why(s)}{titleOf(s.from) === titleOf(s.to) && s.because === "members" ? `, now in ${places(model.items.get(s.to)!)}` : ""}.</small>
            <button disabled={renames.busy} onClick={() => renames.accept([s])}>Same one</button>
            <button disabled={renames.busy} onClick={() => renames.refuse(s)}>Not the same</button>
          </li>))}</ul></div>}
      {accepted.length > 0 && <div className="renames"><h3>Compared as the same</h3>
        <ul>{accepted.map((r) => <li key={r[0]} data-accepted={r[0]}><span title={`${r[0]}\n${r[1]}`}><b>{short(r[0])}</b> → <b>{short(r[1])}</b></span>
          <button disabled={renames.busy} onClick={() => renames.undo(r)}>Separate again</button></li>)}</ul></div>}
      <h3>What changed</h3>
      {rows.length === 0 && <p className="hint">{model.changesIn.size ? "Nothing of the kinds you’re showing." : "Nothing. Both scans have the same classes, functions and steps."}</p>}
      <ul className="changed">{shown.map(({ box, change, members }) => (
        <li key={box.id}>
          <button className={`go${chosen === box.id ? " on" : ""}`} title={box.id} data-change={change} onClick={() => select(box.item?.id ?? members[0]?.id ?? box.members[0]!.id)}><Mark change={change} />{box.kind === "functions" ? box.file : box.title}{twin(box.id)}</button>
          {members.length > 0 && <ul>{members.map((m) => (
            <li key={m.id}><button className={`go${chosen === m.id ? " on" : ""}`} title={m.id} data-change={m.change} onClick={() => select(m.id)}><Mark change={m.change} />{signature(m)}</button>
              {model.graph.bodies[m.id] && m.what?.some((w) => w === "body" || w === "targets") && <button className="flow" title="Show this in a sequence diagram" onClick={() => follow(m.id)}>Flow</button>}</li>))}</ul>}
        </li>))}</ul>
      {rows.length > shown.length && <button onClick={() => setAll(true)}>Show {rows.length - shown.length} more</button>}
    </section>
  );
}
