import type { ReactNode } from "react";
import { ApprovalForm } from "@/components/approval-form";
import { ApprovalHistory } from "@/components/approval-history";
import { ChatMarkdown } from "@/components/chat-markdown";
import { PackageFileReader } from "@/components/package-file-reader";
import { ReviewDiagram } from "@/components/review-diagram";
import { fetchBpmnXmlForSession } from "@/lib/bpmn-generate";
import { fillTemplate } from "@/lib/chat-template";
import { getI18n } from "@/lib/i18n";
import { logger } from "@/lib/logger";
import { getProfile } from "@/lib/profile";
import { getSession, type WizardSession } from "@/lib/sessions";
import { TIER_STRINGS, type TierStrings } from "@/lib/tier-strings";
import { apiGetPocFiles, apiGetPocRunOutput, apiListWaiting } from "@/lib/wizard-api-client";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-8">
      <h2 className="text-sm font-semibold text-text-strong">{title}</h2>
      {children}
    </section>
  );
}

/** What could not be read is left out; the rest is still there to judge the gate by. */
async function orNull<T>(what: string, read: Promise<T>): Promise<T | null> {
  try {
    return await read;
  } catch (err) {
    logger.warn({ err }, `approval.${what} could not be read`);
    return null;
  }
}

type RunOutput = {
  record?: unknown;
  document?: unknown;
  transcript?: unknown;
  files?: Array<{ name: string; body: string }>;
  warnings?: Array<string | { code?: string; message?: string }>;
};

async function runOutput(session: WizardSession): Promise<RunOutput | null> {
  if (!session.lastSuccessfulRun) return null;
  const res = await apiGetPocRunOutput(session.id, session.lastSuccessfulRun);
  return res.ok ? ((await res.json()) as RunOutput) : null;
}

function BusinessContext({ session, s }: { session: WizardSession; s: TierStrings["approvals"] }) {
  const bc = session.businessContext;
  const rows = bc
    ? (Object.keys(s.business) as Array<keyof typeof s.business>)
        .map((key) => [s.business[key], bc[key]] as const)
        .filter(([, value]) => value && value.length > 0)
    : [];
  if (rows.length === 0) return <p className="mt-2 text-sm text-text-muted">{s.empty}</p>;
  return (
    <dl className="mt-2 divide-y divide-border border-y border-border text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="grid gap-x-6 gap-y-0.5 py-2 sm:grid-cols-[11rem_1fr]">
          <dt className="text-text-muted">{label}</dt>
          <dd className="min-w-0 break-words text-text">{Array.isArray(value) ? value.join("; ") : value}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * Another user's session that awaits the reader's approval, read only: what the
 * gate decides on, the conversation it came from, and the decision. wizard_api
 * serves it to an approver only while it waits (services/gate_approval.py).
 */
export default async function ApprovalPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const { locale, t } = await getI18n();
  const all = TIER_STRINGS[locale];
  const s = all.approvals;
  const profile = await getProfile();
  const waiting = profile ? (await apiListWaiting()).find((w) => w.id === id) : undefined;
  const session = waiting && (await getSession(id));
  const request = session?.approval?.request;
  if (!waiting || !session || !request) {
    // Approved, changed or taken back meanwhile, or never this reader's.
    return (
      <main id="main-content" className="flex-1 px-4 pt-16 sm:px-6">
        <p role="status" className="mx-auto max-w-3xl text-sm text-text-secondary">
          {s.gone}
        </p>
      </main>
    );
  }

  const gate = waiting.gate;
  const [xml, files, output] = await Promise.all([
    gate >= 2 ? orNull("bpmn", fetchBpmnXmlForSession(id, session.blueprint)) : null,
    gate >= 3 ? orNull("files", apiGetPocFiles(id)) : null,
    gate >= 3 ? orNull("output", runOutput(session)) : null,
  ]);
  const spec = session.targetOutputSpec;
  const shownResult = output?.record ?? output?.document ?? output?.transcript;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <main id="main-content" className="scroll-thin min-h-0 flex-1 overflow-y-auto max-lg:mt-12">
        <div className="mx-auto w-full max-w-4xl px-4 pb-10 pt-2 sm:px-6 lg:pt-6">
          <h1 className="break-words text-xl font-semibold tracking-tight text-text-strong">{waiting.title}</h1>
          <p className="mt-1 text-sm text-text-secondary">
            {fillTemplate(s.gate, { n: String(gate), topic: t.gateTopics[gate - 1] ?? "" })}
            {" · "}
            {fillTemplate(s.by, { name: waiting.maker ?? s.someone })}
          </p>
          <p className="mt-3 text-sm text-text-muted">{s.readOnly}</p>
          {/* AI Act art. 50: in view before the AI output below, as on the session page. */}
          <p className="mt-1 text-xs text-text-muted" data-testid="approval-ai-notice">
            {s.aiNotice}
          </p>

          <Section title={s.requirements}>
            <BusinessContext session={session} s={s} />
          </Section>
          {session.assumptions && session.assumptions.length > 0 && (
            <Section title={s.assumptions}>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-text">
                {session.assumptions.map((a) => (
                  <li key={a.id || a.text} className="break-words">
                    {a.text}
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {spec && spec.fields.length > 0 && (
            <Section title={s.fields}>
              <dl className="mt-2 divide-y divide-border border-y border-border text-sm">
                {spec.fields.map((field) => (
                  <div key={field} className="grid gap-x-6 gap-y-0.5 py-2 sm:grid-cols-[14rem_1fr]">
                    <dt className="break-words text-text">{field.replaceAll("_", " ")}</dt>
                    <dd className="min-w-0 break-words text-text-secondary">{spec.fieldDescriptions[field]}</dd>
                  </div>
                ))}
              </dl>
            </Section>
          )}
          {gate >= 2 && (
            <>
              <Section title={s.solution}>
                <ol className="mt-2 list-decimal space-y-1.5 pl-5 text-sm text-text">
                  {session.blueprint.steps.map((blueprintStep) => (
                    <li key={blueprintStep.id} className="break-words">
                      {blueprintStep.name}
                      {blueprintStep.description && (
                        <span className="block text-text-secondary">{blueprintStep.description}</span>
                      )}
                    </li>
                  ))}
                </ol>
              </Section>
              <Section title={s.diagram}>
                {xml ? (
                  <ReviewDiagram xml={xml} label={s.diagram} failed={s.diagramFailed} />
                ) : (
                  <p className="mt-2 text-sm text-text-muted">{s.diagramFailed}</p>
                )}
              </Section>
            </>
          )}
          {gate >= 3 && (
            <>
              <Section title={s.result}>
                {gate === 3 && (session.reviewWaiting ?? 0) > 0 && (
                  <p className="mt-2 text-sm font-medium text-warning-text" data-testid="approval-waiting-items">
                    {fillTemplate(s.waitingItems, { n: String(session.reviewWaiting) })}
                  </p>
                )}
                {output?.warnings?.map((warning, index) => {
                  const text = typeof warning === "string" ? warning : (warning.message ?? "");
                  return text ? (
                    <p key={`${index}-${text}`} className="mt-2 text-sm text-warning-text">
                      {text}
                    </p>
                  ) : null;
                })}
                {shownResult ? (
                  <pre className="mt-2 max-h-[30rem] overflow-auto whitespace-pre-wrap break-words rounded-md bg-surface-muted p-3 text-xs text-text">
                    {typeof shownResult === "string" ? shownResult : JSON.stringify(shownResult, null, 2)}
                  </pre>
                ) : (
                  <p className="mt-2 text-sm text-text-muted">{s.noResult}</p>
                )}
              </Section>
              {files && files.files.length > 0 && (
                <Section title={s.files}>
                  <div className="mt-2 divide-y divide-border border-y border-border">
                    {files.files.map((path) => (
                      <PackageFileReader key={path} sessionId={id} path={path} failed={s.empty} />
                    ))}
                  </div>
                </Section>
              )}
            </>
          )}
          {session.messages.length > 0 && (
            <Section title={s.conversation}>
              <p className="mt-1 text-xs text-text-muted">{t.chatAiNotice}</p>
              <ol className="mt-3 space-y-5">
                {session.messages.map((message, i) => (
                  <li key={message.id ?? i} className="text-sm text-text">
                    <p className="text-xs font-medium text-text-muted">
                      {message.role === "user" ? s.user : s.wizard}
                    </p>
                    <div className="mt-1 min-w-0 break-words">
                      {message.role === "user" ? (
                        <p className="whitespace-pre-wrap">{message.content}</p>
                      ) : (
                        <ChatMarkdown content={message.content} final />
                      )}
                    </div>
                  </li>
                ))}
              </ol>
            </Section>
          )}
        </div>
      </main>
      <ApprovalHistory approval={session.approval} s={all} locale={locale} />
      <div className="shrink-0 border-t border-border bg-surface px-4 py-3 sm:px-6">
        <ApprovalForm
          // What was shown is what is approved.
          key={request.fingerprint}
          sessionId={id}
          gate={gate}
          fingerprint={request.fingerprint}
          override={waiting.role === "override"}
          labels={{
            approve: t.gateDecisions[gate - 1] ?? s.approve,
            approving: s.approving,
            override: s.override,
            overrideTitle: s.overrideTitle,
            reason: s.reason,
            errors: {
              failed: all.failed,
              changed: s.changed,
              reason_required: s.reasonShort,
              agent_busy: s.changed,
              gate_not_ready: s.notReady,
            },
          }}
        />
      </div>
    </div>
  );
}
