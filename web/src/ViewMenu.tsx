import { useEffect, useRef, useState } from "react";
import type { Saved } from "./api";
import type { View } from "./types";

interface Props {
  saved: Saved[];
  current: string | null;
  edited: boolean;
  canSave: boolean;
  onOpen: (view: View) => void;
  onSave: (name: string) => Promise<void>;
  onDelete: (name: string) => Promise<void>;
}

export function ViewMenu({ saved, current, edited, canSave, onOpen, onSave, onDelete }: Props) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [sure, setSure] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    setName(current ?? ""); setSure(null); setProblem("");
    const away = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", away);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", away); };
  }, [open, current]);
  const run = (work: Promise<void>, done?: () => void) => work.then(done, (e: Error) => setProblem(e.message));
  const typed = name.trim();
  const replaces = typed !== current && saved.some((v) => v.view?.name === typed);
  return (
    <div className="views" ref={root}>
      <button aria-expanded={open} onClick={() => setOpen(!open)}>{current ? `View: ${current}${edited ? " (edited)" : ""}` : "Views"}</button>
      {open && (
        <div className="menu" role="dialog" aria-label="Saved views">
          {saved.length ? <ul>{saved.map(({ file, view, error }) => view ? (
            <li key={file} className={view.name === current ? "current" : ""}>
              <button className="go" onClick={() => { onOpen(view); setOpen(false); }}>{view.name}</button>
              {sure === file
                ? <><button onClick={() => run(onDelete(view.name))}>Delete it</button><button onClick={() => setSure(null)}>Keep</button></>
                : <button aria-label={`Delete ${view.name}`} onClick={() => setSure(file)}>Delete</button>}
            </li>
          ) : <li key={file} className="problem">{file} can’t be opened: {error}</li>)}</ul> : <p>No saved views yet.</p>}
          <form onSubmit={(e) => { e.preventDefault(); if (typed && canSave) run(onSave(typed), () => setOpen(false)); }}>
            <input aria-label="Name of the view" placeholder="Name this view" value={name} onChange={(e) => setName(e.target.value)} />
            <button disabled={!typed || !canSave}>{replaces ? "Replace" : "Save"}</button>
          </form>
          {problem && <p className="problem">{problem}</p>}
        </div>
      )}
    </div>
  );
}
