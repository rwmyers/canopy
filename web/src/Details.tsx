import { useEffect, useMemo, useState } from "react";
import { api, type Side, type SourcePlace } from "./api";
import { Both, Differences, Mark, StepMark } from "./Changed";
import type { Selection } from "./ClassDiagram";
import { callsIn, signature, twin, type Edge, type Model } from "./model";
import { stepMarks, type CallStep, type Change, type Filters, type Item, type Marked } from "./types";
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
  if ("call" in selected) return <CallDetails model={model} call={selected.call} caller={selected.caller} side={selected.side} select={rest.select} follow={rest.follow} />;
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
      <p className="what">{edge.certainty} link{edge.change === "added" ? ", only in the newer scan" : edge.change === "removed" ? ", only in the older scan" : edge.was ? `, ${edge.was} before` : ""}</p>
      <h2><ItemButton model={model} id={edge.from} select={select} /> {edge.kind} <ItemButton model={model} id={edge.to} select={select} /></h2>
      {edge.why && <p>Guessed: {edge.why}.</p>}
      {edge.through.length > 0 && <p>{edge.kind === "calls" ? "Through calls to" : edge.from.startsWith("functions:") ? "In" : "Through"}{" "}{edge.through.join(", ")}.</p>}
    </section>
  );
}

/** One call: where it's written, and every method it could reach. */
function CallDetails({ model, call, caller, side, select, follow }: { model: Model; call: CallStep; caller: string; side?: Side } & Pick<Props, "select" | "follow">) {
  const { places, problem } = useSource(side === "old" ? oldId(model, caller) : caller, side);
  const was = side === "new" ? stepMarks(call).was : undefined;
  const place = places?.find((p) => p.role === "definition" && p.line <= call.line && call.line < p.line + p.lines.length);
  const from = place && Math.max(0, call.line - place.line - 3);
  return (
    <section>
      <p className="what">{call.certainty} call{side === "old" ? ", as in the older scan" : ""}</p>
      <h2>{call.text}</h2>
      {was?.text !== undefined && <p>Before: <code>{was.text}</code></p>}
      {call.why && <p>Guessed: {inWords(call.why, caller)}.</p>}
      {call.to.length ? (
        <div className="links targets"><h3>{call.to.length > 1 ? "Possible targets" : call.certainty === "certain" ? "Target" : "Possible target"}</h3>
          <ul>{call.to.map((id) => (
            <li key={id} data-target={id}><ItemButton model={model} id={id} select={select} />
              {model.graph.bodies[id] && <button onClick={() => follow(id)}>Start here</button>}</li>))}</ul></div>
      ) : <p>Canopy found no target for this in the project. It may be a library call, a macro, or something syntax alone can’t tell.</p>}
      {was?.to && <div className="links" data-before><h3>Before, it went to</h3>
        {was.to.length ? <ul>{was.to.map((id) => <li key={id}><ItemButton model={model} id={id} select={select} /></li>)}</ul> : <p>Nothing canopy found in the project.</p>}
        {was.certainty !== call.certainty && <p>That was {was.certainty}.</p>}</div>}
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

const oldId = (model: Model, id: string) => model.items.get(id)?.was?.id ?? id;

/** An empty id asks for nothing. */
function useSource(id: string, side?: Side) {
  const [found, setFound] = useState<{ id: string; side?: Side; places: SourcePlace[] | null; problem: string }>({ id, side, places: null, problem: "" });
  useEffect(() => {
    let live = true;
    if (id) api.source(id, side).then((r) => live && setFound({ id, side, places: r.places, problem: "" }), (e: Error) => live && setFound({ id, side, places: null, problem: e.message }));
    return () => { live = false; };
  }, [id, side]);
  return found.id === id && found.side === side ? found : { places: null, problem: "" };
}

function ItemDetails({ model, item, select, setNear, hide, follow }: Omit<Props, "selected"> & { item: Item }) {
  const gone = item.change === "removed";
  const { places, problem } = useSource(gone ? oldId(model, item.id) : item.id, model.compares ? (gone ? "old" : "new") : undefined);
  const both = !!item.change && !gone && item.change !== "added";
  const old = useSource(both ? oldId(model, item.id) : "", "old");
  // The same place in both scans. A role such as the definition is there once, or else they go in order
  const before = (p: SourcePlace, i: number) => {
    const same = places!.filter((q) => q.role === p.role).indexOf(p);
    return old.places?.filter((q) => q.role === p.role)[same] ?? (places!.length === 1 && old.places?.length === 1 ? old.places[i] : undefined);
  };
  const paired = new Set(places && old.places ? places.map(before) : []);
  const box = model.boxOf(item.id)!;
  const links = useMemo(() => {
    if (item.kind === "function")
      return model.graph.links.filter((l) => l.from === item.id && l.to).map((l) => ({ text: "Uses", id: l.to!, change: (l as Marked<Change>).change }));
    if (item.kind !== "class") return [];
    const seen = new Map<string, { text: string; id: string; change?: Change }>();
    for (const e of model.edges) {
      if (e.kind === "calls" || (e.from !== item.id && e.to !== item.id)) continue;
      const out = e.from === item.id;
      const words = { inherits: ["Inherits", "Inherited by"], implements: ["Implements", "Implemented by"], uses: ["Uses", "Used by"] }[e.kind];
      const text = words[out ? 0 : 1]!, id = out ? e.to : e.from;
      // Two arrows between the same two only count as a change if both came or went
      const known = seen.get(`${text} ${id}`);
      seen.set(`${text} ${id}`, { text, id, change: !known || known.change === e.change ? e.change : undefined });
    }
    return [...seen.values()].sort((a, b) => a.text.localeCompare(b.text));
  }, [model, item]);
  const calls = useMemo(() => [...callsIn(model.graph.bodies[item.id] ?? [])], [model, item]);
  const callers = useMemo(() => item.kind === "method" || item.kind === "function"
    ? Object.entries(model.graph.bodies).flatMap(([id, b]) => {
      // Which scans have a call from there
      const before = [...callsIn(b)].some((c) => { const m = stepMarks(c); return m.change !== "added" && m.change !== "moved_in" && (m.was?.to ?? c.to).includes(item.id); });
      const now = [...callsIn(b)].some((c) => { const m = stepMarks(c); return m.change !== "removed" && m.change !== "moved_out" && c.to.includes(item.id); });
      return before || now ? [{ id, change: before === now ? undefined : now ? "added" as const : "removed" as const }] : [];
    }) : [], [model, item]);
  const groups = [...new Set(links.map((l) => l.text))];
  return (
    <section>
      <p className="what">{describe(item)}</p>
      <h2>{item.kind === "class" ? item.name : signature(item)}</h2>
      <p className="id">{item.id}</p>
      {item.was?.id && <p className="id">{item.was.id} before</p>}
      <Differences item={item} follow={model.graph.bodies[item.id] && (() => follow(item.id))} />
      {item.doc && <p className="doc">{item.doc}</p>}
      <div className="buttons">
        {model.graph.bodies[item.id] && <button onClick={() => follow(item.id)}>Sequence from here</button>}
        <button onClick={() => setNear({ item: box.startsWith("functions:") ? item.id : box, steps: 1 })}>Show around {item.kind === "class" ? "this" : "its box"}</button>
        <button onClick={() => hide(item.id)}>Hide</button>
      </div>
      {groups.map((g) => (
        <div className="links" key={g}><h3>{g}</h3><ul>{links.filter((l) => l.text === g).map((l) => (
          <li key={l.id} data-change={l.change}><Mark change={l.change} /><ItemButton model={model} id={l.id} select={select} /></li>))}</ul></div>
      ))}
      {callers.length > 0 && <div className="links"><h3>Called by</h3><ul>{callers.map(({ id, change }) => (
        <li key={id} data-change={change}><Mark change={change} /><ItemButton model={model} id={id} select={select} /></li>))}</ul></div>}
      {calls.length > 0 && <div className="links"><h3>Calls</h3><ul>{calls.map((c, i) => (
        <li key={i} className={c.certainty} title={inWords(c.why, item.id)} data-change={stepMarks(c).change}><StepMark change={stepMarks(c).change} was={stepMarks(c).was?.text} />{c.to.length
          ? c.to.map((t) => <ItemButton key={t} model={model} id={t} select={select} />) : <code>{c.text}</code>}</li>))}</ul></div>}
      <h3>Source</h3>
      {problem && <p className="problem">{problem}</p>}
      {both && old.problem && <p className="problem">The older code can’t be shown. {old.problem}</p>}
      {(!both || old.places || old.problem) && places?.map((p, i) => (both && before(p, i) && !p.missing && !before(p, i)!.missing
        ? <Both key={`${p.file}:${p.line}`} before={before(p, i)!} now={p} /> :
        <figure key={`${p.file}:${p.line}`} className="excerpt">
          <figcaption>{p.file}:{p.line}{item.at.length > 1 ? ` (${p.role})` : ""}</figcaption>
          {p.missing ? <p className="problem">This file is no longer there. Scan again.</p> : (
            <pre>{p.lines.map((row, i) => <span key={i} data-line={p.line + i}>{row}{"\n"}</span>)}</pre>)}
          {!!p.cut && <p>{p.cut} more lines not shown.</p>}
          {p.changed && <p className="problem">This file has changed since the scan, so the lines may be off.</p>}
        </figure>
      ))}
      {both && old.places?.filter((p) => !paired.has(p)).map((p) => (
        <figure key={`old ${p.file}:${p.line}`} className="excerpt"><figcaption>{p.file}:{p.line} ({p.role}, only in the older scan)</figcaption>
          <pre>{p.lines.map((row, i) => <span key={i} data-line={p.line + i} className="removed" data-sign="−">{row}{"\n"}</span>)}</pre></figure>))}
    </section>
  );
}
