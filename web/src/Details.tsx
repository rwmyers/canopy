import { useEffect, useMemo, useState } from "react";
import { api, type SourcePlace } from "./api";
import type { Selection } from "./ClassDiagram";
import { callsIn, signature, twin, type Edge, type Model } from "./model";
import type { CallStep, Filters, Item } from "./types";
import { inWords } from "./why";

interface Props {
  model: Model;
  selected: Exclude<Selection, null>;
  select: (s: Selection) => void;
  setNear: (near: Filters["near"]) => void;
  hide: (id: string) => void;
  /** Opens the sequence diagram that starts there */
  follow: (id: string) => void;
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
  if ("call" in selected) return <CallDetails model={model} call={selected.call} caller={selected.caller} select={rest.select} follow={rest.follow} />;
  const item = model.items.get(selected.item);
  return item ? <ItemDetails key={item.id} model={model} item={item} {...rest} /> : null;
}

function ItemButton({ model, id, select }: { model: Model; id: string; select: (s: Selection) => void }) {
  const item = model.items.get(id);
  if (!item) return <span>{model.boxes.get(id)?.title ?? id}</span>;
  const owner = item.declared_in && item.kind !== "class" ? `${model.items.get(item.declared_in)?.name}::` : "";
  return <button className="go" title={id} onClick={() => select({ item: id })}>{owner}{item.kind === "class" ? item.name + twin(id) : signature(item)}</button>;
}

function EdgeDetails({ model, edge, select }: { model: Model; edge: Edge; select: (s: Selection) => void }) {
  return (
    <section>
      <p className="what">{edge.certainty} link</p>
      <h2><ItemButton model={model} id={edge.from} select={select} /> {edge.kind} <ItemButton model={model} id={edge.to} select={select} /></h2>
      {edge.why && <p>Guessed: {edge.why}.</p>}
      {edge.through.length > 0 && <p>{edge.kind === "calls" ? "Through calls to" : edge.from.startsWith("functions:") ? "In" : "Through"}{" "}{edge.through.join(", ")}.</p>}
    </section>
  );
}

/** One call: where it's written, and every method it could reach. */
function CallDetails({ model, call, caller, select, follow }: { model: Model; call: CallStep; caller: string } & Pick<Props, "select" | "follow">) {
  const { places, problem } = useSource(caller);
  const place = places?.find((p) => p.role === "definition" && p.line <= call.line && call.line < p.line + p.lines.length);
  const from = place && Math.max(0, call.line - place.line - 3);
  return (
    <section>
      <p className="what">{call.certainty} call</p>
      <h2>{call.text}</h2>
      {call.why && <p>Guessed: {inWords(call.why, caller)}.</p>}
      {call.to.length ? (
        <div className="links targets"><h3>{call.to.length > 1 ? "Possible targets" : call.certainty === "certain" ? "Target" : "Possible target"}</h3>
          <ul>{call.to.map((id) => (
            <li key={id} data-target={id}><ItemButton model={model} id={id} select={select} />
              {model.graph.bodies[id] && <button onClick={() => follow(id)}>Start here</button>}</li>))}</ul></div>
      ) : <p>Canopy found no target for this in the project. It may be a library call, a macro, or something syntax alone can’t tell.</p>}
      <h3>Called from</h3>
      <ItemButton model={model} id={caller} select={select} />
      {problem && <p className="problem">{problem}</p>}
      {place && <figure className="excerpt"><figcaption>{place.file}:{call.line}</figcaption>
        <pre>{place.lines.slice(from, from! + 7).map((row, i) => {
          const line = place.line + from! + i;
          return <span key={i} data-line={line} className={line === call.line ? "here" : ""}>{row}{"\n"}</span>;
        })}</pre>
        {place.changed && <p className="problem">This file has changed since the scan, so the lines may be off.</p>}</figure>}
    </section>
  );
}

function useSource(id: string) {
  const [found, setFound] = useState<{ id: string; places: SourcePlace[] | null; problem: string }>({ id, places: null, problem: "" });
  useEffect(() => {
    let live = true;
    api.source(id).then((r) => live && setFound({ id, places: r.places, problem: "" }), (e: Error) => live && setFound({ id, places: null, problem: e.message }));
    return () => { live = false; };
  }, [id]);
  return found.id === id ? found : { places: null, problem: "" };
}

function ItemDetails({ model, item, select, setNear, hide, follow }: Omit<Props, "selected"> & { item: Item }) {
  const { places, problem } = useSource(item.id);
  const box = model.boxOf(item.id)!;
  const links = useMemo(() => {
    if (item.kind === "function")
      return model.graph.links.filter((l) => l.from === item.id && l.to).map((l) => ({ text: "Uses", id: l.to! }));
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
      {item.doc && <p className="doc">{item.doc}</p>}
      <div className="buttons">
        {model.graph.bodies[item.id] && <button onClick={() => follow(item.id)}>Sequence from here</button>}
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
        <li key={i} className={c.certainty} title={inWords(c.why, item.id)}>{c.to.length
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
