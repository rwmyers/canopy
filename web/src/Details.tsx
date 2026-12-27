import { useEffect, useMemo, useState } from "react";
import { api, type SourcePlace } from "./api";
import type { Selection } from "./ClassDiagram";
import { callsIn, signature, twin, type Edge, type Model } from "./model";
import type { Filters, Item } from "./types";

interface Props {
  model: Model;
  selected: Exclude<Selection, null>;
  select: (s: Selection) => void;
  setNear: (near: Filters["near"]) => void;
  hide: (id: string) => void;
}

function describe(item: Item): string {
  const words = [item.visibility, item.static && "static", item.abstract ? "abstract" : item.virtual && "virtual", item.form ?? item.kind];
  return words.filter(Boolean).join(" ");
}

export function Details({ model, selected, ...rest }: Props) {
  if ("edge" in selected) {
    const edge = model.edges.find((e) => e.id === selected.edge);
    return edge ? <EdgeDetails model={model} edge={edge} select={rest.select} /> : null;
  }
  const item = model.items.get(selected.item);
  return item ? <ItemDetails key={item.id} model={model} item={item} {...rest} /> : null;
}

function ItemButton({ model, id, select }: { model: Model; id: string; select: (s: Selection) => void }) {
  const item = model.items.get(id);
  if (!item) return <span>{model.boxes.get(id)?.title ?? id}</span>;
  const owner = item.owner && item.kind !== "class" ? `${model.items.get(item.owner)?.name}::` : "";
  return <button className="go" title={id} onClick={() => select({ item: id })}>{owner}{item.kind === "class" ? item.name + twin(id) : signature(item)}</button>;
}

function EdgeDetails({ model, edge, select }: { model: Model; edge: Edge; select: (s: Selection) => void }) {
  return (
    <section>
      <p className="what">{edge.certainty} link</p>
      <h2><ItemButton model={model} id={edge.from} select={select} /> {edge.kind} <ItemButton model={model} id={edge.to} select={select} /></h2>
      {edge.why && <p>Guessed: {edge.why}.</p>}
      {edge.through.length > 0 && <p>Through {edge.kind === "calls" ? "calls to " : ""}{edge.through.join(", ")}.</p>}
    </section>
  );
}

function ItemDetails({ model, item, select, setNear, hide }: Omit<Props, "selected"> & { item: Item }) {
  const [places, setPlaces] = useState<SourcePlace[] | null>(null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let live = true;
    api.source(item.id).then((r) => live && setPlaces(r.places), (e: Error) => live && setProblem(e.message));
    return () => { live = false; };
  }, [item.id]);
  const box = model.boxOf(item.id)!;
  const links = useMemo(() => {
    if (item.kind !== "class") return [];
    const seen = new Map<string, { text: string; id: string }>();
    for (const e of model.edges) {
      if (e.kind === "calls" || (e.from !== item.id && e.to !== item.id)) continue;
      const out = e.from === item.id;
      const words = { inherits: ["Inherits", "Inherited by"], implements: ["Implements", "Implemented by"], uses: ["Uses", "Used by"] }[e.kind];
      const text = words[out ? 0 : 1]!, id = out ? e.to : e.from;
      seen.set(`${text} ${id}`, { text, id });
    }
    return [...seen.values()].sort((a, b) => a.text.localeCompare(b.text));
  }, [model, item]);
  const calls = useMemo(() => [...callsIn(model.graph.bodies[item.id] ?? [])], [model, item]);
  const callers = useMemo(() => item.kind === "method" || item.kind === "function"
    ? Object.entries(model.graph.bodies).filter(([, b]) => [...callsIn(b)].some((c) => c.to.includes(item.id))).map(([id]) => id) : [], [model, item]);
  const groups = [...new Set(links.map((l) => l.text))];
  return (
    <section>
      <p className="what">{describe(item)}</p>
      <h2>{item.kind === "class" ? item.name : signature(item)}</h2>
      <p className="id">{item.id}</p>
      <div className="buttons">
        <button onClick={() => setNear({ item: box.startsWith("functions:") ? item.id : box, steps: 1 })}>Show around {item.kind === "class" ? "this" : "its box"}</button>
        <button onClick={() => hide(item.id)}>Hide</button>
      </div>
      {groups.map((g) => (
        <div className="links" key={g}><h3>{g}</h3><ul>{links.filter((l) => l.text === g).map((l) => (
          <li key={l.id}><ItemButton model={model} id={l.id} select={select} /></li>))}</ul></div>
      ))}
      {callers.length > 0 && <div className="links"><h3>Called by</h3><ul>{callers.map((id) => (
        <li key={id}><ItemButton model={model} id={id} select={select} /></li>))}</ul></div>}
      {calls.length > 0 && <div className="links"><h3>Calls</h3><ul>{calls.map((c, i) => (
        <li key={i} className={c.certainty} title={c.why}>{c.to.length
          ? c.to.map((t) => <ItemButton key={t} model={model} id={t} select={select} />) : <code>{c.text}</code>}</li>))}</ul></div>}
      <h3>Source</h3>
      {problem && <p className="problem">{problem}</p>}
      {places?.map((p) => (
        <figure key={`${p.file}:${p.line}`} className="excerpt">
          <figcaption>{p.file}:{p.line}{item.at.length > 1 ? ` (${p.role})` : ""}</figcaption>
          {p.missing ? <p className="problem">This file is no longer there. Scan again.</p> : (
            <pre>{p.lines.map((row, i) => <span key={i} data-line={p.line + i}>{row}{"\n"}</span>)}</pre>)}
          {!!p.cut && <p>{p.cut} more lines not shown.</p>}
          {p.changed && <p className="problem">This file has changed since the scan, so the lines may be off.</p>}
        </figure>
      ))}
    </section>
  );
}
