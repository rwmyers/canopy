import { ReactFlowProvider } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useReducer, useState } from "react";
import { api, asked, type Proposal, type Saved, type Sides } from "./api";
import { ChangeList, type Renames } from "./Changed";
import { ChatBox } from "./ChatBox";
import { ClassDiagram, type Selection } from "./ClassDiagram";
import { narrow } from "./compare";
import { Details } from "./Details";
import { hasScope, START, tags, tidy } from "./filters";
import { FilterPanel } from "./FilterPanel";
import { step, type Doc } from "./history";
import { arrange, startSize } from "./layout";
import { Model } from "./model";
import { Picker, searchOptions, startOptions, type Option } from "./Picker";
import { sequence } from "./sequence";
import { SequenceDiagram } from "./SequenceDiagram";
import type { Filters, Graph, Suggestion, View } from "./types";
import { Rescan, VersionMenu } from "./Versions";
import { ViewMenu } from "./ViewMenu";
import { carryOver, changes, forget, fromView, show, titleOf, toView } from "./views";

export const FRESH: Doc = { diagram: "class", view: null, filters: START, hidden: [], layout: {}, arranged: false, known: null, members: {}, depth: 2, only: "all", skip: [] };
const FRESH_SEQUENCE: Doc = { ...FRESH, diagram: "sequence", filters: {} };
const SMALL = 60, MANY = 150;

export function App() {
  const [model, setModel] = useState<Model | null>(null);
  const [two, setTwo] = useState<Sides | null>(null);
  const [repo, setRepo] = useState(false);
  const [problem, setProblem] = useState("");
  const read = () => api.graph().then(({ graph, reads, compare, repo }) => {
    if (!compare && graph.version > reads) {
      setProblem(`This graph was made by a newer canopy (format ${graph.version}, and this one reads ${reads}). Update canopy to open it.`);
    } else open(graph, compare ?? null, !!repo);
  });
  const open = (graph: Graph, compare: Sides | null, repo: boolean) => {
    setModel(new Model(graph)); setTwo(compare); setRepo(repo);
    document.title = `${graph.project} – canopy`;
  };
  useEffect(() => {
    (asked ? api.compareVersions(asked, [], true).then(({ graph, compare }) => open(graph, compare, true)) : read()).catch((e: Error) => setProblem(e.message));
  }, []);
  if (problem) return <main className="message"><h1>canopy can’t open this</h1><p>{problem}</p>{asked && <p><a href="/">Open the code as it is now</a></p>}</main>;
  if (!model) return <main className="message"><p>{asked ? "Scanning both versions…" : "Reading the graph…"}</p></main>;
  return <ReactFlowProvider>{two ? <Compared first={model} from={two} /> : <Workspace model={model} rescan={repo ? () => api.scan().then(read) : undefined} />}</ReactFlowProvider>;
}

interface Comparing { two: Sides; renames: Renames; problem: string; settle: () => void }
/** A repo's versions can be compared, and a graph file that stands alone can't. */
const ofRepo = (two: Sides) => two.old.version !== undefined;

/** Two scans. Accepting a rename compares them again. */
function Compared({ first, from }: { first: Model; from: Sides }) {
  const [{ model, two }, setFound] = useState({ model: first, two: from });
  const [refused, setRefused] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const accepted = model.graph.renames!;
  const again = (renames: [string, string][]) => {
    setBusy(true);
    // The same commits as before, even if a branch has moved on since
    const answer: Promise<{ graph: Graph; compare?: Sides }> = ofRepo(two)
      ? api.compareVersions({ old: two.old.id!, new: two.new.id! }, renames, false).then(({ graph }) => ({ graph })) : api.compare(renames);
    answer.then(({ graph }) => { setFound({ model: new Model(graph), two }); setProblem(""); }, (e: Error) => setProblem(e.message)).finally(() => setBusy(false));
  };
  const rescan = () => api.compareVersions(asked!, [], true).then(({ graph, compare }) => setFound({ model: new Model(graph), two: compare }));
  const key = (s: Suggestion) => `${s.from} ${s.to}`;
  const suggestions = useMemo(() => model.graph.suggestions!.filter((s) => !refused.includes(key(s))), [model, refused]);
  const comparing: Comparing = {
    two, problem, settle: () => setProblem(""),
    renames: {
      suggestions, accepted, busy,
      accept: (some) => again([...accepted, ...some.map((s): [string, string] => [s.from, s.to])]),
      refuse: (one) => setRefused([...refused, key(one)]),
      undo: (one) => again(accepted.filter((r) => r[0] !== one[0])),
    },
  };
  return <Workspace model={model} comparing={comparing} rescan={ofRepo(two) ? rescan : undefined} />;
}

/** Keys typed into a box with text in it belong to that box. */
const typing = (e: KeyboardEvent) => e.target instanceof HTMLElement &&
  (e.target.isContentEditable || /^(TEXTAREA|SELECT)$/.test(e.target.tagName) ||
    (e.target instanceof HTMLInputElement && e.target.type !== "checkbox" && e.target.value !== ""));

/** `rescan` is there if the page is about a repo. */
function Workspace({ model, comparing, rescan }: { model: Model; comparing?: Comparing; rescan?: () => Promise<void> }) {
  // A comparison starts with what changed
  const [fresh, freshSequence] = useMemo(() => comparing ? [{ ...FRESH, only: "near" as const }, { ...FRESH_SEQUENCE, only: "near" as const }] : [FRESH, FRESH_SEQUENCE], [!comparing]);
  const [history, change] = useReducer(step, { past: [], now: fresh, future: [] });
  const doc = history.now;
  const [selected, select] = useState<Selection>(null);
  const [everything, setEverything] = useState(false);
  const [drawMany, setDrawMany] = useState(false);
  const [focus, setFocus] = useState(0);

  const commit = useCallback((c: Partial<Doc>) => change({ type: "set", change: c }), []);
  const amend = useCallback((c: Partial<Doc>) => change({ type: "amend", change: c }), []);
  const setFilters = useCallback((filters: Filters) => commit({ filters: tidy(filters) }), [commit]);

  const shown = useMemo(() => {
    const all = show(model, doc);
    return comparing ? narrow(model, all, doc.only, doc.skip) : all;
  }, [model, doc.filters, doc.hidden, doc.known, doc.view, doc.only, doc.skip]);
  const [look, setLook] = useState<{ box: string }>();
  // What was selected may be gone after another scan. And once a rename is accepted, what the diagram is about may have another id
  useEffect(() => {
    select(null);
    if (!comparing) return;
    const ids = new Map(model.graph.items.flatMap((i): [string, string][] => (i.was?.id ? [[i.was.id, i.id]] : [])));
    if (ids.size) change({ type: "renamed", ids });
  }, [model]);
  const inSequence = doc.diagram === "sequence";
  const seq = useMemo(() => inSequence && doc.start ? sequence(model, { start: doc.start, depth: doc.depth, filters: doc.filters, hidden: doc.hidden, changes: !!comparing && doc.only !== "all" }) : null,
    [model, inSequence, doc.start, doc.depth, doc.filters, doc.hidden, doc.only]);
  const [refused, setRefused] = useState<Set<string>>(new Set());
  const since = useMemo(() => changes(model, doc, refused), [model, doc, refused]);

  const [saved, setSaved] = useState<Saved[]>([]);
  const view = doc.view;
  const [problem, setProblem] = useState("");
  useEffect(() => { if (!comparing) api.views().then((r) => setSaved(r.views), (e: Error) => setProblem(e.message)); }, []);
  const openView = (v: View) => {
    change({ type: "open", doc: fromView(v) });
    setRefused(new Set()); setDrawMany(true); select(null); setFocus((n) => n + 1);
  };
  const saveView = async (name: string) => {
    const made = toView(name, model, doc);
    setSaved((await api.saveView(made)).views);
    change({ type: "saved", change: { known: made.known, members: made.members!, view: made } });
  };
  const deleteView = async (name: string) => {
    setSaved((await api.deleteView(name)).views);
    if (view?.name === name) change({ type: "saved", change: { known: null, members: {}, view: null } });
  };
  const edited = useMemo(() => {
    if (!view) return false;
    const now = toView(view.name, model, doc);
    return JSON.stringify([now.filters, now.hidden, now.layout, now.start, now.depth]) !==
      JSON.stringify([view.filters, view.hidden, view.layout, view.start, view.depth]);
  }, [view, model, doc]);
  const search = useMemo(() => searchOptions(model), [model]);
  const starts = useMemo(() => startOptions(model), [model]);

  const setDiagram = (diagram: Doc["diagram"]) => {
    if (diagram === doc.diagram) return;
    const { other, ...here } = doc;
    commit({ ...(other ?? (diagram === "class" ? fresh : freshSequence)), start: other?.start, other: here });
    select(null);
  };
  /** Another starting method is another diagram, so columns go back to their automatic places. */
  const setStart = (start: string | undefined) => {
    const { other, ...here } = doc;
    const base = inSequence ? { ...doc, hidden: [] } : { ...(other ?? freshSequence), hidden: [], filters: other?.filters ?? {}, other: here };
    commit({ ...base, start, layout: {}, arranged: false, known: null, members: {}, view: null });
    if (start) select({ item: start });
  };
  const bad = model.graph.files.filter((f) => f.parse_errors);

  /** A search result starts over with that class or folder. The other filters stay. */
  const goTo = (o: Option) => {
    if (inSequence) { setStart(o.key); return; }
    const kept = { ...doc.filters, folders: undefined, namespaces: undefined, name: undefined, near: undefined };
    if (o.key.startsWith("folder:")) setFilters({ ...kept, folders: [o.key.slice(7)] });
    else { setFilters({ ...kept, near: { item: o.key, steps: 1 } }); select({ item: o.key }); }
    setDrawMany(false);
  };

  const undo = () => { change({ type: "undo" }); };
  const redo = () => { change({ type: "redo" }); };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || typing(e)) return;
      const key = e.key.toLowerCase();
      if (key === "z" && !e.shiftKey) { e.preventDefault(); undo(); }
      else if (key === "y" || (key === "z" && e.shiftKey)) { e.preventDefault(); redo(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  /** Something from the list of changes. It's brought into view, or looked around if it isn't in the diagram. */
  const visit = (id: string) => {
    const box = model.boxOf(id)!;
    if (inSequence) {
      if (model.graph.bodies[id]) setStart(id);
      else select({ item: id });
      return;
    }
    if (!(shown.boxes.length > MANY && !drawMany) && shown.boxes.some((b) => b.box.id === box)) setLook({ box });
    else setFilters({ ...START, near: { item: id, steps: 1 } });
    select({ item: id });
  };
  const rearrange = async () => {
    if (inSequence) { commit({ layout: {}, arranged: false }); return; }
    const layout = await arrange(new Map(shown.boxes.map((b) => [b.box.id, startSize(b, shown.boxes.length)])), shown.edges);
    commit({ layout: { ...doc.layout, ...layout }, arranged: false });
    setFocus((n) => n + 1);
  };
  const hide = (id: string) => { commit({ hidden: [...doc.hidden, id] }); select(null); };
  const changeOf = useCallback((id: string) => model.boxChange(id), [model]);
  const isNew = useCallback((id: string) => since.fresh.has(id), [since.fresh]);
  const dismiss = useCallback((id: string) => commit(forget(doc, id)), [commit, doc]);
  const lost = [...since.goneMembers.values()].flat().length + since.goneBoxes.length;

  /** Filters from the chat are one step for Undo, like any other change. */
  const applyProposals = (proposals: Proposal[]): string => {
    const filters = proposals.reduce<Filters>((f, p) => tidy(p.keep_current ? { ...f, ...p.filters } : p.filters), doc.filters);
    const { other, ...here } = doc;
    // Steps from a class and kinds of arrows mean nothing in a sequence diagram
    if (inSequence && (filters.near || filters.hide_links)) commit({ ...(other ?? fresh), start: undefined, filters, other: here });
    else commit({ filters });
    setDrawMany(false); select(null);
    return `${tags(filters, model).map((t) => t.text).join(", ") || "no filters"}.`;
  };

  const active = tags(doc.filters, model, inSequence ? "calls" : "links");
  const scoped = inSequence ? !!seq : hasScope(doc.filters) || everything || doc.arranged || !!comparing;
  const boxes = seq ? seq.columns.length : inSequence ? 0 : shown.boxes.length;
  const count = seq ? `${seq.calls} ${seq.calls === 1 ? "call" : "calls"}, ${boxes} ${boxes === 1 ? "column" : "columns"}${seq.rest ? `, ${seq.rest} more not changed` : ""}` : `${boxes} ${boxes === 1 ? "box" : "boxes"}`;
  return (
    <div className="app">
      <header className="bar">
        {comparing ? <Versions model={model} two={comparing.two} /> : <h1>{model.graph.project}{model.graph.commit && <small>{model.graph.commit}</small>}</h1>}
        <div className="switch" role="group" aria-label="Kind of diagram">
          <button aria-pressed={!inSequence} onClick={() => setDiagram("class")}>Classes</button>
          <button aria-pressed={inSequence} onClick={() => setDiagram("sequence")}>Sequence</button>
        </div>
        {inSequence ? <Picker key="start" label="Find a starting method" placeholder="Find a starting method" options={starts} onPick={goTo} />
          : <Picker key="find" label="Find a class, function or folder" placeholder="Find a class, function or folder" options={search} onPick={goTo} />}
        {!comparing && <ViewMenu saved={saved} current={view?.name ?? null} edited={edited} canSave={scoped && boxes > 0}
          onOpen={openView} onSave={saveView} onDelete={deleteView} />}
        {rescan && <VersionMenu two={comparing?.two} />}
        {rescan && <Rescan again={rescan} failed={setProblem} />}
        <div className="buttons">
          <button onClick={undo} disabled={!history.past.length} title="Undo (Ctrl+Z)">Undo</button>
          <button onClick={redo} disabled={!history.future.length} title="Redo (Ctrl+Shift+Z)">Redo</button>
          <button onClick={rearrange} disabled={!scoped || !boxes || (inSequence && !doc.arranged)} title={inSequence ? "Put the columns back in order" : "Lay out every box again"}>Arrange</button>
        </div>
      </header>
      <aside className="panel filter-panel"><FilterPanel model={model} filters={doc.filters} onChange={setFilters}
        compare={comparing && { only: doc.only, skip: doc.skip, set: commit }}
        sequence={inSequence ? { start: doc.start, depth: doc.depth, setStart, setDepth: (depth) => commit({ depth }) } : undefined} /></aside>
      <main>
        <div className="tags" aria-label="Active filters">
          {active.map((t) => (
            <button key={t.text} className="tag" onClick={() => setFilters(t.without)} title="Remove this filter">{t.text}<i aria-hidden="true">×</i></button>
          ))}
          {doc.hidden.length > 0 && (
            <button className="tag" onClick={() => commit({ hidden: [] })} title="Show them again">{doc.hidden.length} hidden<i aria-hidden="true">×</i></button>)}
          {active.length > 1 && <button className="clear" onClick={() => setFilters({})}>Clear all</button>}
          <span className="count" role="status">{scoped ? count : ""}</span>
        </div>
        {problem && <div className="notice" role="alert">{problem}<button onClick={() => setProblem("")}>Close</button></div>}
        {comparing?.problem && <div className="notice" role="alert">{comparing.problem}<button onClick={comparing.settle}>Close</button></div>}
        {(since.fresh.size > 0 || lost > 0 || since.strayed.length > 0) && (
          <div className="notice" role="status">
            Since this view was saved{view?.commit && view.commit !== model.graph.commit ? ` at ${view.commit}` : ""}: {since.fresh.size} new, {lost} gone
            {since.strayed.length > 0 && `, ${since.strayed.length} no longer match the filters`}. Saving again clears the marks.
          </div>
        )}
        {since.renames.map((r) => (
          <div className="notice rename" key={r.from}>
            <span><b>{titleOf(r.from)}</b> may now be <b>{model.items.get(r.to)!.name}</b>{titleOf(r.from) === model.items.get(r.to)!.name && ` in ${model.items.get(r.to)!.at[0]!.file}`}. {r.same} of {r.of} members match.</span>
            <button onClick={() => commit(carryOver(model, doc, r))}>Same class, keep its place</button>
            <button onClick={() => setRefused(new Set([...refused, `${r.from} ${r.to}`]))}>Not the same</button>
          </div>
        ))}
        <div className="canvas">
          {inSequence ? (!seq ? (
            <div className="start">
              <h2>Which method do you want to follow?</h2>
              <p>The diagram shows the calls it makes, from top to bottom in source order.</p>
              <Picker label="Starting method" placeholder="Type a method or function" options={starts} onPick={goTo} autoFocus={!history.past.length} />
            </div>
          ) : <>
            {!seq.columns.length && <div className="notice" role="alert">{titleOf(seq.start)} is no longer in the code. Choose another starting method.</div>}
            {seq.cut && <div className="notice">This diagram is very long, so some calls aren’t followed. Lower “Calls deep”, or add a filter.</div>}
            {seq.columns.length > 0 && !seq.nodes.length && <div className="notice">{seq.rest > 0 ? "Nothing in this flow changed, as far as it’s followed." : model.graph.bodies[seq.start] ? "Every call in it is filtered out or hidden." : "It has no calls that canopy could read."}</div>}
            <SequenceDiagram model={model} seq={seq} doc={doc} gone={since.goneBoxes} lost={since.goneMembers} isNew={isNew} selected={selected} select={select} commit={commit} dismiss={dismiss} />
          </>) : !scoped ? (
            <div className="start">
              <h2>What do you want to look at?</h2>
              <p>{model.graph.files.length} files, {[...model.boxes.values()].filter((b) => b.kind === "class").length} classes. Pick one class or folder to begin.</p>
              <Picker label="Class, function or folder" placeholder="Type a class, function or folder" options={search} onPick={goTo} autoFocus={!history.past.length} />
              <ul className="folders">{model.folders.filter((f) => f.split("/").length <= 2).slice(0, 14).map((f) => (
                <li key={f}><button onClick={() => goTo({ key: `folder:${f}`, text: f, note: "" })}>{f}</button></li>))}</ul>
              {boxes <= SMALL && <button className="go" onClick={() => setEverything(true)}>Show all {boxes} boxes</button>}
              {bad.length > 0 && <p className="problem">{bad.length} {bad.length === 1 ? "file has" : "files have"} syntax canopy couldn’t read, so parts may be missing: {bad.sort((a, b) => b.parse_errors - a.parse_errors).slice(0, 3).map((f) => f.path).join(", ")}{bad.length > 3 && " and others"}.</p>}
            </div>
          ) : boxes > MANY && !drawMany ? (
            <div className="start">
              <h2>{boxes} boxes match</h2>
              <p>That’s too many to read. Add a filter on the left, or look around one class.</p>
              {comparing && doc.only === "near" && <button className="go" onClick={() => commit({ only: "changes" })}>Show only what changed, without its neighbors</button>}
              <button className="go" onClick={() => setDrawMany(true)}>Draw them anyway</button>
            </div>
          ) : comparing && !model.changesIn.size && !boxes ? (
            <div className="start"><h2>Nothing changed</h2><p>Both scans have the same classes, functions, links and steps. Lines that only moved within a file don’t count.</p>
              <button className="go" onClick={() => commit({ only: "all" })}>Show everything</button></div>
          ) : boxes === 0 && !since.goneBoxes.length ? (
            <div className="start"><h2>Nothing matches these filters</h2><p>Remove one of the tags above, or undo.</p></div>
          ) : (
            <ClassDiagram shown={shown} doc={doc} gone={since.goneBoxes} lost={since.goneMembers} isNew={isNew} selected={selected} select={select}
              commit={commit} amend={amend} dismiss={dismiss} focus={focus} changeOf={comparing && changeOf} look={look} />
          )}
        </div>
      </main>
      <div className="side">
      <aside className="panel detail-panel">
        {selected ? <Details model={model} selected={selected} select={select} setNear={(near) => {
          if (!inSequence) { setFilters({ ...doc.filters, near }); return; }
          const { other, ...here } = doc;
          commit({ ...(other ?? fresh), start: undefined, filters: tidy({ ...START, near }), other: here });
        }} hide={hide} follow={setStart} />
          : <p className="hint">{inSequence ? "Click a call or a column to see its source." : "Click a class, a member or an arrow to see where it comes from."}</p>}
      </aside>
      {comparing ? <ChangeList model={model} skip={doc.skip} selected={selected} select={visit} follow={setStart} renames={comparing.renames} /> : <ChatBox apply={applyProposals} />}
      </div>
    </div>
  );
}

/** Which two scans these are: by version or commit, or else by the folder they're in. */
function Versions({ model, two }: { model: Model; two: Sides }) {
  const { old, commit, project } = model.graph;
  const byCommit = commit && old!.commit && commit !== old!.commit;
  const folder = (side: Sides["old"]) => side.target.slice(side.target.lastIndexOf("/") + 1);
  if (two.old.name) return <h1 title={`${two.old.name} (${old!.commit})\n${two.new.name} (${commit})`}>{project}<small>{two.old.name} → {two.new.name}</small></h1>;
  return <h1 title={`${two.old.target}\n${two.new.target}`}>{project}<small>{byCommit ? `${old!.commit} → ${commit}` : `${folder(two.old)} → ${folder(two.new)}`}</small></h1>;
}
