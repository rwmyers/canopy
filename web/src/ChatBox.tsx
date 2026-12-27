import { useEffect, useRef, useState } from "react";
import { api, type ChatState, type Proposal } from "./api";

interface Entry { who: "you" | "cli" | "problem" | "applied"; text: string }

/** Talks to the user's own CLI. `apply` changes the diagram and says what it now shows. */
export function ChatBox({ apply }: { apply: (proposals: Proposal[]) => string }) {
  const [state, setState] = useState<ChatState | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [text, setText] = useState("");
  const [talk, setTalk] = useState<string | null>(null);
  const [since, setSince] = useState<number | null>(null);
  const [, tick] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const latest = useRef(apply);
  latest.current = apply;
  const refresh = () => api.chat().then(setState, () => setState({ on: false, problem: "canopy isn’t answering." }));
  useEffect(() => { refresh(); }, []);
  useEffect(() => { list.current?.scrollTo(0, list.current.scrollHeight); }, [entries, since]);
  useEffect(() => {
    if (since === null) return;
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [since]);

  const add = (...more: Entry[]) => setEntries((all) => [...all, ...more]);
  const send = async () => {
    const message = text.trim();
    if (!message || since !== null) return;
    setText(""); add({ who: "you", text: message }); setSince(Date.now());
    try {
      const { answer, proposals, talk: now } = await api.say(message, talk);
      setTalk(now);
      add({ who: "cli", text: answer || "(no answer)" });
      if (proposals.length) add({ who: "applied", text: latest.current(proposals) });
    } catch (e) {
      add({ who: "problem", text: (e as Error).message });
      refresh();
    } finally { setSince(null); }
  };
  if (!state) return <section className="chat" aria-label="Chat" />;
  return (
    <section className="chat" aria-label="Chat">
      <header><h3>Chat{state.on && state.cli && ` with ${state.cli}`}</h3>
        {entries.length > 0 && since === null && <button onClick={() => { setEntries([]); setTalk(null); }}>Start over</button>}</header>
      <div className="entries" ref={list} aria-live="polite">
        {!state.on ? <p className="hint">{state.problem ?? <>The chat box is off, and canopy runs no CLI. <code>canopy cli --on</code> turns it on.</>}</p>
          : !state.found ? <p className="problem">{state.cli} isn’t installed, or isn’t on the PATH. <code>canopy cli --set</code> chooses another CLI.</p>
          : !entries.length && <p className="hint">Ask about the code, or say what the diagram should show. Your messages, and the items and source lines {state.cli} asks for, may go to a hosted model.</p>}
        {entries.map((e, i) => e.who === "applied"
          ? <p key={i} className="applied">Diagram changed: {e.text} <span className="hint">Undo puts it back.</span></p>
          : <div key={i} className={`entry ${e.who}`}>{e.text}</div>)}
        {since !== null && <p className="hint waiting">{state.cli} is working, {Math.round((Date.now() - since) / 1000)} s <button onClick={() => api.stopChat().catch(() => {})}>Stop</button></p>}
      </div>
      {state.on && (
        <form onSubmit={(e) => { e.preventDefault(); send(); }}>
          <textarea aria-label="Message" placeholder="Show only what touches…" rows={2} value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
          <button disabled={!text.trim() || since !== null}>Send</button>
        </form>)}
    </section>
  );
}
