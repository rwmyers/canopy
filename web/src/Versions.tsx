import { useEffect, useMemo, useRef, useState } from "react";
import { api, asked, type Side, type Sides, type Version, type Versions } from "./api";
import { Picker, type Option } from "./Picker";

const NOW: Version = { id: "", name: "The code as it is now", kind: "", date: "", note: "with what isn’t committed yet" };
const about = (v: Version) => [v.kind, v.date, v.note].filter(Boolean).join(" · ");
const SOME = 40;

/** The versions that match: by name first, then by message, each newest first. Something else can still be a commit
 *  that Git knows. */
export const versionOptions = (all: Version[]) => (query: string): Option[] => {
  const q = query.toLowerCase();
  const rank = (v: Version) => {
    const name = v.name.toLowerCase();
    return name === q ? 0 : name.startsWith(q) || (v.kind === "commit" && v.id.startsWith(q)) ? 1 : name.includes(q) ? 2 : v.note.toLowerCase().includes(q) ? 3 : 9;
  };
  const found = all.map((v) => [rank(v), v] as const).filter(([r]) => r < 9).sort((a, b) => a[0] - b[0]).slice(0, SOME);
  const options = found.map(([, v]) => v.kind === "commit" ? { key: v.id, text: `${v.name} ${v.note}`, note: v.date } : { key: v.id, text: v.name, note: [v.kind, v.date].filter(Boolean).join(" · ") });
  return options.length || !query ? options : [{ key: query, text: query, note: "Look it up in Git" }];
};

/** Which two versions of the repo to compare. Choosing them opens an address of its own, so Back works. */
export function VersionMenu({ two }: { two?: Sides }) {
  const [open, setOpen] = useState(false);
  const [known, setKnown] = useState<Versions | null>(null);
  const [problem, setProblem] = useState("");
  const [chosen, setChosen] = useState<Record<Side, string>>({ old: asked?.old ?? "", new: asked?.new ?? "" });
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    api.versions().then((found) => {
      setKnown(found); setProblem("");
      if (!asked) setChosen((c) => (c.old || c.new ? c : { old: found.start ?? "", new: "" }));
    }, (e: Error) => setProblem(e.message));
    // Choosing an option removes it, so by now it may no longer be in the menu
    const away = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !e.composedPath().includes(root.current!)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", away);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", away); };
  }, [open]);
  const all = useMemo(() => [NOW, ...known?.versions ?? []], [known]);
  const options = useMemo(() => versionOptions(all), [all]);
  const side = (which: Side, title: string) => {
    const now = all.find((v) => v.id === chosen[which]);
    return (
      <div className="version" data-side={which}>
        <h3>{title}</h3>
        <b>{now?.name ?? chosen[which]}</b>
        {now && <small>{about(now)}</small>}
        <Picker label={`${title} version`} placeholder="Branch, tag or commit" options={options} onPick={(o) => setChosen({ ...chosen, [which]: o.key })} />
      </div>
    );
  };
  const go = () => {
    const query = new URLSearchParams(Object.entries(chosen).filter(([, id]) => id));
    location.assign(`/?${query}`);
  };
  return (
    <div className="views versions" ref={root}>
      <button aria-expanded={open} onClick={() => setOpen(!open)}>{two ? "Versions" : "Compare"}</button>
      {open && (
        <div className="menu" role="dialog" aria-label="Versions to compare">
          {known ? <>
            {side("old", "Older")}
            {side("new", "Newer")}
            <div className="buttons">
              <button onClick={go} disabled={chosen.old === chosen.new}>Show what changed</button>
              <button onClick={() => setChosen({ old: chosen.new, new: chosen.old })}>Swap</button>
              {two && <button onClick={() => location.assign("/")}>Stop comparing</button>}
            </div>
          </> : !problem && <p>Reading the versions…</p>}
          {problem && <p className="problem">{problem}</p>}
        </div>
      )}
    </div>
  );
}

/** Reads the code again. The diagram stays as it is, with what changed in it. */
export function Rescan({ again, failed }: { again: () => Promise<void>; failed: (why: string) => void }) {
  const [state, setState] = useState<"" | "busy" | "done">("");
  useEffect(() => {
    if (state !== "done") return;
    const later = setTimeout(() => setState(""), 2000);
    return () => clearTimeout(later);
  }, [state]);
  const run = () => {
    setState("busy");
    again().then(() => { failed(""); setState("done"); }, (e: Error) => { failed(e.message); setState(""); });
  };
  return <button onClick={run} disabled={state === "busy"} title="Read the code again, as it is now">{{ "": "Rescan", busy: "Scanning…", done: "Up to date" }[state]}</button>;
}
