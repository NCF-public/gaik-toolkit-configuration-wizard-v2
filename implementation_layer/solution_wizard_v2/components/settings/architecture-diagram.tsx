"use client";

import { useState } from "react";
import { Icon } from "@/components/icons";
import { type ARCHITECTURE, BOX, LINKS, type Part, type PartId, type PartState, PLACE, type Tone, VIEW } from "@/lib/architecture";

type Text = (typeof ARCHITECTURE)["en"];

const TONE_TEXT: Record<Tone, string> = {
  ok: "text-success-text",
  warn: "text-warning-text",
  off: "text-text-muted",
};
const TONE_FILL: Record<Tone, string> = {
  ok: "fill-success-text",
  warn: "fill-warning-text",
  off: "fill-text-muted",
};
const TONE_ICON = { ok: "check", warn: "circleAlert", off: "minus" } as const;

function States({ states, tones }: { states: PartState[]; tones: Text["ui"]["tones"] }) {
  return (
    <ul className="space-y-1 text-sm">
      {states.map((state) => (
        <li key={state.text} className={`flex items-start gap-2 ${TONE_TEXT[state.tone]}`}>
          <Icon name={TONE_ICON[state.tone]} size={16} className="mt-0.5 shrink-0" />
          <span className="sr-only">{tones[state.tone]}: </span>
          {state.text}
        </li>
      ))}
    </ul>
  );
}

/**
 * The wizard's parts with this installation's own state on each, and what
 * happens between them step by step. A phone gets the parts as a list instead.
 */
export function ArchitectureDiagram({ parts, flows, ui }: { parts: Part[]; flows: Text["flows"]; ui: Text["ui"] }) {
  const [flowIndex, setFlowIndex] = useState(0);
  const [step, setStep] = useState(0);
  const [chosen, setChosen] = useState<PartId | null>(null);

  const flow = flows[flowIndex];
  const link = LINKS[flow.steps[step].link];
  const shown = parts.find((part) => part.id === (chosen ?? link.to))!;
  const goTo = (next: number) => {
    setStep(next);
    setChosen(null);
  };

  return (
    <section aria-label={ui.diagram} data-testid="architecture" className="my-6">
      <ul className="divide-y divide-border border-y border-border sm:hidden">
        {parts.map((part) => (
          <li key={part.id} className="space-y-1 py-3">
            <p className="text-sm font-semibold text-text-strong">{part.name}</p>
            <p className="text-sm text-text-secondary">{part.what}</p>
            <States states={part.states} tones={ui.tones} />
          </li>
        ))}
      </ul>

      <div className="max-sm:hidden">
        <div role="group" aria-label={ui.follow} className="mb-4 flex flex-wrap gap-2">
          {flows.map((item, index) => (
            <button
              key={item.id}
              type="button"
              aria-pressed={index === flowIndex}
              onClick={() => {
                setFlowIndex(index);
                goTo(0);
              }}
              className="rounded-md border border-border-control px-3 py-1 text-sm text-text-secondary transition-colors hover:text-text aria-pressed:border-brand aria-pressed:bg-brand-soft aria-pressed:text-brand-text"
            >
              {item.name}
            </button>
          ))}
        </div>

        <svg viewBox={`0 0 ${VIEW.width} ${VIEW.height}`} role="group" aria-label={ui.diagram} className="h-auto w-full">
          <defs>
            {(["idle", "active"] as const).map((name) => (
              <marker
                key={name}
                id={`architecture-${name}`}
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="8"
                markerHeight="8"
                markerUnits="userSpaceOnUse"
                orient="auto"
              >
                <path d="M0 0 10 5 0 10z" className={name === "active" ? "fill-brand" : "fill-border-control"} />
              </marker>
            ))}
          </defs>
          {/* The step's own arrow last, over the line it shares with others. */}
          {[...Object.values(LINKS).filter((item) => item !== link), link].map((item) => {
            const active = item === link && !chosen;
            return (
              <polyline
                key={`${item.from}-${item.to}`}
                points={item.points.map((point) => point.join(",")).join(" ")}
                markerEnd={`url(#architecture-${active ? "active" : "idle"})`}
                className={`fill-none ${active ? "stroke-brand stroke-[2.5]" : "stroke-border-control stroke-1"}`}
              />
            );
          })}
          {parts.map((part) => {
            const [x, y] = PLACE[part.id];
            // The box has room for one: what needs a look goes before what is in order.
            const state = part.states.find((item) => item.tone === "warn") ?? part.states[0];
            const active = chosen ? part.id === chosen : part.id === link.from || part.id === link.to;
            return (
              <g
                key={part.id}
                role="button"
                tabIndex={0}
                aria-pressed={part.id === chosen}
                aria-label={[part.name, state?.text].filter(Boolean).join(", ")}
                data-testid={`part-${part.id}`}
                data-tone={state?.tone}
                className="group cursor-pointer outline-none"
                onClick={() => setChosen(part.id === chosen ? null : part.id)}
                onKeyDown={(event) => {
                  if (event.key !== "Enter" && event.key !== " ") return;
                  event.preventDefault();
                  setChosen(part.id === chosen ? null : part.id);
                }}
              >
                <rect
                  x={x}
                  y={y}
                  width={BOX.width}
                  height={BOX.height}
                  rx={8}
                  className={`group-hover:stroke-brand group-focus-visible:stroke-brand group-focus-visible:stroke-[4] ${
                    active ? "fill-brand-soft stroke-brand stroke-2" : "fill-surface stroke-border-strong"
                  }`}
                />
                <text
                  x={x + BOX.width / 2}
                  y={y + (state ? 23 : 32)}
                  textAnchor="middle"
                  className="fill-text-strong text-[13px] font-semibold"
                >
                  {part.name}
                </text>
                {state && (
                  <text x={x + BOX.width / 2} y={y + 41} textAnchor="middle" className={`text-[12px] ${TONE_FILL[state.tone]}`}>
                    {state.text}
                  </text>
                )}
              </g>
            );
          })}
        </svg>

        <div className="mt-5 grid gap-6 sm:grid-cols-2">
          <div>
            <div className="flex items-center gap-2">
              {([[-1, ui.previous], [1, ui.next]] as const).map(([by, label]) => (
                <button
                  key={by}
                  type="button"
                  aria-label={label}
                  disabled={!flow.steps[step + by]}
                  onClick={() => goTo(step + by)}
                  className="rounded-md border border-border-control p-1.5 text-text-secondary transition-colors hover:text-text disabled:opacity-40"
                >
                  <Icon name="chevronRight" size={16} className={by < 0 ? "rotate-180" : ""} />
                </button>
              ))}
              <p className="text-sm tabular-nums text-text-muted">
                {step + 1} / {flow.steps.length}
              </p>
            </div>
            <p aria-live="polite" data-testid="architecture-step" className="mt-3 text-sm text-text">
              {flow.steps[step].text}
            </p>
          </div>

          <div aria-live="polite" data-testid="architecture-part" className="space-y-2">
            <h3 className="text-sm font-semibold text-text-strong">{shown.name}</h3>
            <p className="text-sm text-text-secondary">{shown.what}</p>
            <States states={shown.states} tones={ui.tones} />
            {shown.settings.length > 0 && (
              <p className="text-xs text-text-muted">
                {ui.settings}: {shown.settings.map((name, i) => (
                  <span key={name}>
                    {i > 0 && ", "}
                    <code className="inline-block max-w-full break-all">{name}</code>
                  </span>
                ))}
              </p>
            )}
          </div>
        </div>
      </div>
      <p className="mt-4 text-xs text-text-muted">{ui.note}</p>
    </section>
  );
}
