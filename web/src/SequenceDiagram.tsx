import { memo, useMemo, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { Mark as ChangeMark, StepMark } from "./Changed";
import type { Selection } from "./ClassDiagram";
import type { Doc } from "./history";
import type { Model } from "./model";
import { columnPlaces, draw, methodTitle, type CallRow, type Column, type Drawing, type FrameRow, type Place, type ReturnRow, type Sequence } from "./sequence";
import { inWords } from "./why";

interface Props {
  model: Model;
  seq: Sequence;
  doc: Doc;
  gone: { id: string; title: string }[];
  lost: Map<string, string[]>;
  isNew: (id: string) => boolean;
  selected: Selection;
  select: (s: Selection) => void;
  commit: (change: Partial<Doc>) => void;
  dismiss: (id: string) => void;
}

const CLOSED = {
  depth: "It makes calls of its own. Raise “Calls deep” to see them.",
  again: "Already running further up, so its calls aren’t repeated here.",
  guessed: "Canopy isn’t sure this is the target, so it doesn’t follow it. Click to see the choices.",
  long: "Left out because the diagram is already very long.",
};

export function SequenceDiagram({ model, seq, doc, gone, lost, isNew, selected, select, commit, dismiss }: Props) {
  const columns: (Column | { id: string; title: string; form?: undefined; item?: undefined })[] = useMemo(() => [...seq.columns, ...gone], [seq, gone]);
  const settled = useMemo(() => columnPlaces(model, seq, columns, doc.arranged ? doc.layout : {}), [model, seq, columns, doc.arranged, doc.layout]);
  const [drag, setDrag] = useState<{ id: string; from: number; by: number; size: boolean } | null>(null);
  const places = useMemo(() => {
    if (!drag) return settled;
    const p = settled.get(drag.id)!;
    return new Map(settled).set(drag.id, moved(p, drag.by, drag.size));
  }, [settled, drag]);
  const drawing = useMemo(() => draw(model, seq, places), [model, seq, places]);

  const dragged = useRef(false);
  const grab = (id: string, size: boolean) => (e: PointerEvent<HTMLElement>) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId); // Clicks then go to the column too, not to what's inside it
    dragged.current = false;
    setDrag({ id, from: e.clientX, by: 0, size });
  };
  const pull = (e: PointerEvent) => { e.stopPropagation(); if (drag) setDrag({ ...drag, by: Math.round(e.clientX - drag.from) }); };
  const drop = (e: PointerEvent) => {
    e.stopPropagation(); // The edge is inside the column, and both listen
    if (drag && Math.abs(drag.by) > 2) {
      dragged.current = true;
      commit({ arranged: true, layout: { ...doc.layout, ...Object.fromEntries([...places].map(([id, p]) => [id, { x: p.x, y: 0, width: p.width }])) } });
    }
    setDrag(null);
  };

  const shift = -drawing.left, wide = drawing.width + shift;
  return (
    <div className="sequence" onClick={(e) => e.target === e.currentTarget && select(null)}>
      <div className="columns" style={{ width: wide }}>
        {columns.map((c) => {
          const p = places.get(c.id)!, faded = c.form === undefined, missing = lost.get(c.id) ?? [];
          return (
            <div key={c.id} className={`column${faded ? " gone" : ""}${selected && "item" in selected && selected.item === c.id ? " on" : ""}`}
              data-column={c.id} data-mark={faded ? "gone" : isNew(c.id) ? "new" : undefined} data-change={model.boxChange(c.id)} style={{ left: p.x + shift, width: p.width }}
              onPointerDown={grab(c.id, false)} onPointerMove={pull} onPointerUp={drop} onPointerCancel={() => setDrag(null)}
              onClick={() => { if (!dragged.current && c.item) select({ item: c.item }); dragged.current = false; }}>
              <button className="name" title={c.id}>
                <small>{faded ? "no longer in the code" : c.form}</small><strong>{c.title}</strong>
              </button>
              {faded ? <><em className="mark gone">gone</em><button className="dismiss" onPointerDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); dismiss(c.id); }}>Dismiss</button></>
                : isNew(c.id) && <em className="mark new">new</em>}
              <ChangeMark change={model.boxChange(c.id)} />
              {missing.map((m) => (
                <div className="lost" key={m} data-gone={m}><s title={m}>{m.slice(c.id.length + 2)}</s> <em className="mark gone">gone</em>
                  <button className="dismiss" aria-label={`Dismiss ${m.slice(c.id.length + 2)}`} onPointerDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); dismiss(m); }}>×</button></div>))}
              <i className="edge" onPointerDown={grab(c.id, true)} onPointerMove={pull} onPointerUp={drop} />
            </div>
          );
        })}
      </div>
      <div className="steps" style={{ width: wide, height: drawing.height }}>
        <div className="shift" style={{ left: shift }}>
          <Steps model={model} drawing={drawing} places={places} selected={selected} select={select} isNew={isNew} />
        </div>
      </div>
    </div>
  );
}

const moved = (p: Place, by: number, size: boolean): Place => (size ? { ...p, width: Math.max(70, p.width + by) } : { ...p, x: p.x + by });

const Steps = memo(function Steps({ model, drawing, places, selected, select, isNew }: {
  model: Model; drawing: Drawing; places: Map<string, Place>; selected: Selection; select: Props["select"]; isNew: Props["isNew"];
}) {
  const chosen = selected && "call" in selected ? selected.call : null;
  const calls = drawing.rows.filter((r): r is CallRow => r.type === "call");
  return (
    <>
      <svg width={drawing.width - drawing.left} height={drawing.height} viewBox={`${drawing.left} 0 ${drawing.width - drawing.left} ${drawing.height}`} style={{ left: drawing.left }} aria-hidden="true">
        <defs>
          {["", "on", "unknown", "added", "removed", "changed", "moved_in", "moved_out"].map((kind) => (
            <marker key={kind} id={`call-end-${kind}`} className={kind} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto">
              <path className="line" d="M1 1 9 5 1 9" /></marker>))}
        </defs>
        {[...places].map(([id, p]) => <line key={id} className="lifeline" x1={p.x + p.width / 2} x2={p.x + p.width / 2} y1={0} y2={drawing.height} />)}
        {drawing.bars.map((b, i) => <rect key={i} className="bar-now" x={b.x} y={b.y} width={10} height={b.height} />)}
        {calls.map((r, i) => {
          const on = r.node.step === chosen, kind = on ? "on" : r.node.change ?? (r.node.step.certainty === "unknown" ? "unknown" : "");
          const y = r.y + (r.to === undefined ? 12 : r.to === r.from ? 9 : 24);
          const d = r.to === undefined ? `M${r.from} ${y}h20` : r.to === r.from ? `M${r.from} ${y}h20v13h-18` : `M${r.from} ${y}H${r.to}`;
          return <path key={i} className={`link calls ${r.node.step.certainty}${on ? " on" : ""}${r.node.change ? ` ${r.node.change}` : ""}`} d={d} markerEnd={`url(#call-end-${kind})`} />;
        })}
      </svg>
      {drawing.rows.map((r, i) => r.type === "frame" ? <Frame key={i} row={r} /> : r.type === "return" ? <Back key={i} row={r} /> : (
        <Call key={i} model={model} row={r} on={r.node.step === chosen} isNew={r.node.step.to.some(isNew)} select={select} />))}
    </>
  );
});

function Call({ model, row, on, isNew, select }: { model: Model; row: CallRow; on: boolean; isNew: boolean; select: Props["select"] }): ReactNode {
  const { step, closed, caller, change, was, elsewhere, below, side } = row.node, across = row.to !== undefined && row.to !== row.from;
  const title = [step.to.length ? step.to.map((id) => methodTitle(model, id)).join("\nor ") : "No target found in this project", step.why && `Guessed: ${inWords(step.why, caller)}`, closed && CLOSED[closed], below && "Something it leads to has changed."].filter(Boolean).join("\n");
  return (
    <button className={`call ${step.certainty}${on ? " on" : ""}${across ? " across" : ""}`} title={title}
      style={{ left: row.x, top: row.y, width: row.width }} onClick={() => select({ call: step, caller, side: model.compares ? side : undefined })}
      data-step="call" data-level={row.level} data-line={step.line} data-certainty={step.certainty} data-to={JSON.stringify(step.to)} data-from={row.node.from} data-column={row.node.to} data-change={change}>
      <StepMark change={change} was={was} elsewhere={elsewhere} /><span>{row.label}</span>{closed === "depth" && <i className={below ? "below" : ""}>⋯</i>}{closed === "again" && <i>↻</i>}{isNew && <em className="mark new">new</em>}
    </button>
  );
}

const Back = ({ row }: { row: ReturnRow }) => (
  <div className="return" style={{ left: row.x, top: row.y }} data-step="return" data-level={row.level} data-line={row.node.line} title={row.node.text} data-change={row.node.change}>
    <StepMark change={row.node.change} was={row.node.was} /><b>return</b> <span>{row.node.text}</span></div>);

const Frame = ({ row }: { row: FrameRow }) => (
  <div className="frame" data-change={row.node.change} style={{ left: row.x, top: row.y, width: row.width, height: row.height }}>
    <div className="frame-name" data-step={row.node.kind} data-level={row.level} data-line={row.node.line} title={row.node.label} data-change={row.node.change}><StepMark change={row.node.change} was={row.node.was} /><b>{row.node.kind}</b> <span>{row.node.label}</span></div>
    {row.parts.map((p, i) => <div key={i} className="frame-part" data-level={row.level} data-y={row.y + p.y} style={{ top: p.y }} title={p.label} data-change={p.change}><StepMark change={p.change} was={p.was} /><span>{p.label}</span></div>)}
  </div>);
