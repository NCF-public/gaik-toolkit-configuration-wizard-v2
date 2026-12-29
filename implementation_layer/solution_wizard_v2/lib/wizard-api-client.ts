import { reviewsToShow, type UploadReview } from "@/lib/upload-review";
import { TRACE_HEADER, getIncomingTraceId, getTraceId } from "@/lib/request-context";
import { withoutStartLines } from "@/lib/chat-background";
import { accountHeaders, type OwnAccount } from "@/lib/providers";
import type { RatingBody } from "@/lib/run-rating";

const DEFAULT_API_URL = "http://localhost:8100";

/**
 * traceId for the outgoing wizard_api call (S3-10): prefer the
 * AsyncLocalStorage context withLogging set up (route handlers), falling
 * back to reading the header straight off the incoming request (Server
 * Actions, which never run inside that ALS scope).
 */
async function outgoingTraceId(): Promise<string> {
  return getTraceId() ?? (await getIncomingTraceId());
}

/** Shared service secret wizard_api checks on every call (#132). */
export const SERVICE_TOKEN_HEADER = "X-Wizard-Service-Token";

/**
 * The user this server-side call acts for (#134), as their owner id
 * (`lib/owner-id.ts`), never the e-mail address. wizard_api serves a
 * `/sessions/{id}/...` route only when the session belongs to this user, so
 * the proxy's own ownership check is no longer the last line.
 */
export const USER_ID_HEADER = "X-Wizard-User-Id";

/** Says that this user is the installation's admin, as their sign-in named them (lib/admin.ts). */
export const USER_ADMIN_HEADER = "X-Wizard-User-Admin";

/**
 * The access token the sign-in proxy forwarded for this user (lib/proxy-auth.ts).
 * With WIZARD_AUTH_MODE=proxy on it too, wizard_api checks the token itself and
 * serves only the user it names. Other sign-ins have none to pass on.
 */
export const USER_TOKEN_HEADER = "X-Wizard-User-Token";

/** How long a claim stands before it is made again (an operator may have released an account's data). */
const CLAIM_AGAIN_MS = 10 * 60 * 1000;
const CLAIM_TIMEOUT_MS = 5000;
const claims = new Map<string, { at: number; done: Promise<void> }>();

/**
 * Before the first call for an account: what its address held in wizard_api
 * (sessions from before accounts owned them, limits an admin gave the address)
 * moves to the account. The first account to come with an address gets it; a
 * later one with the same address finds nothing. A failure does not stop the
 * call, and the next one tries again.
 */
function claimForAccount(owner: string, addressOwner: string, userToken?: string): Promise<void> {
  const key = `${owner} ${addressOwner}`;
  const known = claims.get(key);
  if (known && Date.now() - known.at < CLAIM_AGAIN_MS) return known.done;
  const claim = async () => {
    const token = process.env.WIZARD_API_TOKEN?.trim();
    const res = await fetch(`${getWizardApiUrl() ?? DEFAULT_API_URL}/owners/claim-account`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        [USER_ID_HEADER]: owner,
        ...(token ? { [SERVICE_TOKEN_HEADER]: token } : {}),
        ...(userToken ? { [USER_TOKEN_HEADER]: userToken } : {}),
      },
      body: JSON.stringify({ address_owner_id: addressOwner }),
      cache: "no-store",
      signal: AbortSignal.timeout(CLAIM_TIMEOUT_MS),
    });
    if (!res.ok) throw new Error(`claim-account ${res.status}`);
  };
  const done = claim().catch((error: unknown) => {
    claims.delete(key);
    console.error("moving an address's sessions to its account failed:", String(error));
  });
  claims.set(key, { at: Date.now(), done });
  return done;
}

/** Kept out of the user object, which pages hand on: the token goes to wizard_api only. */
async function userTokenForUpstream(): Promise<string | undefined> {
  const { ACCESS_TOKEN_HEADER, proxyAuthEnabled } = await import("@/lib/proxy-auth");
  if (!proxyAuthEnabled()) return undefined;
  const { headers } = await import("next/headers");
  return (await headers()).get(ACCESS_TOKEN_HEADER) ?? undefined;
}

async function currentUserForUpstream(): Promise<{
  id: string;
  admin: boolean;
  token?: string;
} | null> {
  try {
    // Lazy import: this module is also loaded where no request (and no cookie
    // store) exists — build steps, tests — and must not drag auth in there.
    const { getCurrentUser } = await import("@/lib/current-user");
    const user = await getCurrentUser();
    if (!user?.email) return null;
    const { ownerId, ownerOf } = await import("@/lib/owner-id");
    const id = ownerOf(user);
    const token = await userTokenForUpstream();
    if (user.account) await claimForAccount(id, ownerId(user.email), token);
    return { id, admin: user.admin === true, token };
  } catch {
    return null;
  }
}

/**
 * Headers every outgoing wizard_api call needs: the traceId (S3-10), the
 * service token (#132) and the user the call acts for (#134). Centralised so a new call site can't quietly omit the
 * token. When WIZARD_API_TOKEN is unset the header is simply absent, matching
 * the api's own "unconfigured = auth off" mode — that keeps local dev and the
 * docker stack working, and means this is inert until the deployment sets it.
 */
export async function outgoingHeaders(): Promise<Record<string, string>> {
  const headers: Record<string, string> = {
    [TRACE_HEADER]: await outgoingTraceId(),
  };
  const token = process.env.WIZARD_API_TOKEN?.trim();
  if (token) headers[SERVICE_TOKEN_HEADER] = token;
  const user = await currentUserForUpstream();
  if (user) {
    headers[USER_ID_HEADER] = user.id;
    if (user.admin) headers[USER_ADMIN_HEADER] = "1";
    if (user.token) headers[USER_TOKEN_HEADER] = user.token;
  }
  return headers;
}

export function getWizardApiUrl(): string | null {
  const url = process.env.WIZARD_API_URL?.trim();
  return url || null;
}

export function wizardApiEnabled(): boolean {
  return Boolean(getWizardApiUrl());
}

/**
 * The wizard_api build version, read from its `/health` endpoint. The web image
 * carries its own NEXT_PUBLIC_APP_VERSION, but the backend that runs the agent
 * and scaffolds the PoC deploys independently, so the UI shows both. Best-effort:
 * returns null when the api is unset, unreachable, or slow, so the footer never
 * blocks a page render on it.
 */
export async function getApiVersion(): Promise<string | null> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  try {
    const res = await fetch(`${base}/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(2000),
    });
    if (!res.ok) return null;
    const data = (await res.json()) as { version?: string };
    return data.version?.trim() || null;
  } catch {
    return null;
  }
}

/**
 * The agent harnesses wizard_api can run a user's own key on (`/health`,
 * agent_harnesses): Claude Code, and OpenCode when the api's image has it. OpenCode
 * is what runs a key of a provider other than Anthropic. Only what the api lists
 * counts: an api that lists none, such as one from before own keys, ignores the
 * account and answers on the deployment's own, and one that does not answer is
 * taken as listing none. Without a wizard_api (the in-memory mock store) no agent
 * runs, and every choice can be tried. Read at most once a minute.
 */
export async function getAgentHarnesses({ fresh = false }: { fresh?: boolean } = {}): Promise<string[]> {
  const base = getWizardApiUrl();
  if (!base) return ["claude-code", "opencode"];
  try {
    // `fresh` is for a check that lets a turn or an account through: a cached
    // answer would outlive a rollback to an api that ignores the account and
    // bills the deployment. The menu's offer can be a minute old.
    const res = await fetch(`${base}/health`, {
      ...(fresh ? { cache: "no-store" as const } : { next: { revalidate: 60 } }),
      signal: AbortSignal.timeout(2000),
    });
    if (!res.ok) return [];
    const data = (await res.json()) as { agent_harnesses?: unknown };
    const listed = Array.isArray(data.agent_harnesses) ? data.agent_harnesses : [];
    return ["claude-code", "opencode"].filter((harness) => listed.includes(harness));
  } catch {
    return [];
  }
}

/** How long the api's content check setting is kept before it is asked again. */
const CONTENT_CHECK_TTL_MS = 60_000;
let contentCheckCache: { value: boolean; at: number } | null = null;

/**
 * Whether wizard_api checks uploaded images and documents for content the
 * terms of use do not allow (`content_check` in its `/health`). Best-effort and
 * kept for a minute: false when the api is unset, unreachable or slow, so a page
 * never waits on it and says nothing it cannot back up.
 */
export async function getContentCheckEnabled(): Promise<boolean> {
  if (contentCheckCache && Date.now() - contentCheckCache.at < CONTENT_CHECK_TTL_MS) {
    return contentCheckCache.value;
  }
  const base = getWizardApiUrl();
  if (!base) return false;
  try {
    const res = await fetch(`${base}/health`, { cache: "no-store", signal: AbortSignal.timeout(2000) });
    if (!res.ok) return false;
    const data = (await res.json()) as { content_check?: unknown };
    const value = data.content_check === true;
    contentCheckCache = { value, at: Date.now() };
    return value;
  } catch {
    return false;
  }
}

/** For tests: forget the cached setting. */
export function forgetContentCheckSetting(): void {
  contentCheckCache = null;
}

/**
 * Ask a person to review an upload the content check refused: the note and
 * the same file, relayed as multipart. Raw Response so the route can relay the
 * api's refusal (409 already sent, 422 another file, 429 too many today).
 */
export async function apiAppealUploadRefusal(id: string, reference: string, form: FormData): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/upload-refusals/${encodeURIComponent(reference)}/appeal`,
    { method: "POST", headers: await outgoingHeaders(), body: form, cache: "no-store" },
  );
}

/** The reviews this session's user asked for. Best-effort: none when the api does not answer. */
export async function getUploadReviews(id: string): Promise<UploadReview[]> {
  if (!getWizardApiUrl()) return [];
  try {
    const { reviews } = await wizardFetch<{ reviews: UploadReview[] }>(
      `/sessions/${encodeURIComponent(id)}/upload-refusals`,
      { signal: AbortSignal.timeout(2000) },
    );
    return reviewsToShow(reviews, Date.now());
  } catch {
    return [];
  }
}

/** A refused upload that waits for an admin; its file is read apart (apiReadUploadReview). */
export type ApiUploadReview = {
  reference: string;
  email: string | null;
  kind: string;
  size: number;
  category: string;
  severity: number;
  note: string | null;
  asked_at: string;
  file_kept: boolean;
};

export async function apiGetUploadReviews() {
  return wizardFetch<{ waiting: ApiUploadReview[]; kept_days: number }>("/admin/upload-reviews");
}

export async function apiDecideUploadReview(reference: string, decision: "allowed" | "upheld") {
  return wizardFetch<void>(`/admin/upload-reviews/${encodeURIComponent(reference)}`, {
    method: "POST",
    body: JSON.stringify({ decision }),
  });
}

/** The kept file. Raw Response, so the route can stream it to the admin. */
export async function apiReadUploadReview(reference: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/admin/upload-reviews/${encodeURIComponent(reference)}/file`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

// --- Agent chat (#29 frontend half) -----------------------------------------
//
// The live V1 agent runs in wizard_api (#29, backend — owned by wizard_api).
// This is only the FRONTEND consumer: when the agent chat endpoint is live we
// proxy the user's message to it and stream the reply straight through. It is
// gated behind an explicit opt-in flag so that, until that backend endpoint
// exists, dev/mock stays the default and nothing 404-spams.
//
// Proposed SSE contract (to confirm with wizard_api): the endpoint answers with
// `text/event-stream` frames identical to the UI's own chat SSE —
//   data: {"delta": "<token>"}   (repeated)
//   data: {"done": true}         (terminal)
//   data: {"error": true}        (on failure)
// so the route can pipe the upstream body through unchanged.

/** True when chat should be served by the wizard_api agent instead of the mock. */
export function wizardAgentChatEnabled(): boolean {
  return wizardApiEnabled() && process.env.WIZARD_AGENT_CHAT === "true";
}

/**
 * Open the upstream agent chat stream. Returns the raw fetch Response so the
 * caller can pipe `response.body` through as SSE. Never throws for HTTP errors —
 * the caller inspects `response.ok` and falls back to the mock on failure.
 */
export async function openAgentChatStream(
  id: string,
  message: string,
  locale?: string,
  /** Files attached to the message, by the names the upload gave them. */
  attachments: string[] = [],
  ownKey?: OwnAccount | null,
  /** The gate, approved by another person, that this message tells the agent of. */
  wake?: number,
): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  // A session's first message starts with the app's own lines (lib/chat-background.ts).
  // `written` names the user's words without them: what wizard_api records as the
  // message where the user allowed storing its text. Named here, on the server, and
  // only when the message has such lines.
  const written = withoutStartLines(message);
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/chat`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...(await outgoingHeaders()),
      // The user's own model account (lib/own-key.ts): the agent runs on it.
      ...(ownKey ? accountHeaders(ownKey) : {}),
    },
    // `locale` pins the agent's reply language to the UI locale (fi/en).
    body: JSON.stringify({
      message,
      ...(locale ? { locale } : {}),
      ...(wake ? { wake } : {}),
      ...(written && written !== message ? { written } : {}),
      ...(attachments.length ? { attachments } : {}),
    }),
    cache: "no-store",
    // The request may carry the user's key: it goes to wizard_api or nowhere.
    redirect: "error",
  });
}

/**
 * Join the reply that is on its way for a session (GET /chat/stream): the
 * frames from the turn's first one. 204 when no turn is running. Returns the
 * raw Response, like openAgentChatStream.
 */
export async function openRunningChatStream(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/chat/stream`, {
    headers: { Accept: "text/event-stream", ...(await outgoingHeaders()) },
    cache: "no-store",
  });
}

/**
 * Stop the reply that is being written for a session (POST /chat/stop): 202
 * when the stop was passed on to the agent, 409 when no reply is running.
 * Returns the raw Response, like openAgentChatStream.
 */
export async function stopAgentChat(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/chat/stop`, {
    method: "POST",
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * Gives the session's recording answer, which wizard_api takes once, with the
 * version of the wording it was given to. Raw Response: the caller tells
 * "already answered" (409) from a failure.
 */
export async function apiAnswerRecording(
  id: string,
  answer: SessionRecording,
  notice: number,
): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/recording`, {
    method: "POST",
    headers: { ...(await outgoingHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify({ aiops_recording: answer, notice_version: notice }),
    cache: "no-store",
  });
}

async function wizardFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  const res = await fetch(`${base}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(await outgoingHeaders()),
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new WizardApiError(res.status, path, text);
  }
  // A 204 has nothing to read.
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/**
 * A non-2xx answer from wizard_api; `code` is the `detail.error` of a
 * structured refusal and `reason` its `detail.reason`, where the api gives one
 * (a `gate_not_ready` for Gate 3 says `package_changed` when the package was
 * changed after the run that passed).
 */
export class WizardApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;
  readonly reason: string | undefined;
  /** The answer's body as it came; a relay passes it on only through lib/safe-error. */
  readonly body: string;

  constructor(status: number, path: string, body: string) {
    super(`wizard_api ${status} ${path}: ${body}`);
    this.name = "WizardApiError";
    this.status = status;
    this.body = body;
    this.code = detailField(body, "error");
    this.reason = detailField(body, "reason");
  }
}

function detailField(body: string, field: "error" | "reason"): string | undefined {
  try {
    const detail = (JSON.parse(body) as { detail?: unknown }).detail;
    if (detail && typeof detail === "object" && field in detail) {
      const value = (detail as Record<string, unknown>)[field];
      return typeof value === "string" ? value : undefined;
    }
  } catch {
    // Not JSON: nothing to read.
  }
  return undefined;
}

export type ApiBlueprintVersion = {
  version: number;
  note: string;
  created_at: string;
};

export type ApiSessionDetail = {
  id: string;
  user_id: string;
  title: string;
  step: number;
  status: string;
  gate_statuses: Record<string, string>;
  metadata: Record<string, unknown>;
  output_dir: string;
  active_version: number;
  /** "stored", "not_stored" or "not_asked"; missing from an API older than the question. */
  aiops_recording?: string;
  /** The recording wording this deployment asks with; missing from an older API. */
  aiops_notice_offered?: number;
  versions: ApiBlueprintVersion[];
  blueprint: {
    name: string;
    description: string;
    goal: string;
    steps: Array<{
      id: string;
      name: string;
      type: string;
      component?: string;
      description?: string;
    }>;
  };
  business_context?: {
    current_process: string;
    pain_points: string[];
    intended_users: string[];
    reviewers: string[];
    expected_value: string[];
    knowledge_processes: string[];
    domain: string;
  } | null;
  target_output_spec?: {
    schema_name: string;
    fields: string[];
    field_types: Record<string, string>;
    required_fields: string[];
    optional_fields: string[];
    field_descriptions: Record<string, string>;
    allowed_values: Record<string, string[]>;
    missing_value_policy: string;
    validation_rules: string[];
  } | null;
  extraction_proposal?: {
    prompt_markdown: string;
    schema_generated: boolean;
    schema_code?: string;
  } | null;
  assumptions?: Array<{
    id: string;
    text: string;
    status: string;
    impact: string;
  }>;
  messages: Array<{
    id: string;
    role: string;
    content: string;
    createdAt: string;
  }>;
  /** The message the wizard is answering right now; not in `messages` yet. */
  pending_turn?: { user_message: string; started_at: string; attachments?: string[] } | null;
  /** Whether a wizard process is held for the session, or is starting, right now. */
  agent_live?: boolean;
  /** How many items the test run that passed left waiting for a person's decision. */
  review_waiting?: number;
  /** How many of them have a decision saved since; the next run applies it. */
  review_decided?: number;
  /** Who approves the session's gates, and what has been decided (wizard_api gate_approval.view). */
  approval?: ApiApproval;
  created_at: string;
  updated_at: string;
};

export type ApiSessionSummary = {
  id: string;
  user_id: string;
  step: number;
  gate_statuses: Record<string, string>;
  metadata: Record<string, unknown>;
  output_dir: string;
  active_version: number;
  created_at: string;
  updated_at: string;
};

/** The user's answer to whether a session's data may be stored for AIOps. */
export type SessionRecording = "stored" | "not_stored";

/** The session starts as not asked: its chat asks the recording question (apiAnswerRecording). */
export async function apiCreateSession(userId: string, title: string, choice: AgentChoice = {}) {
  return wizardFetch<ApiSessionDetail>("/sessions", {
    method: "POST",
    body: JSON.stringify({
      user_id: userId,
      title,
      ...(choice.model ? { agent_model: choice.model } : {}),
      ...(choice.effort ? { agent_effort: choice.effort } : {}),
    }),
  });
}

/** What a session runs on; left out, the organisation's default. */
export type AgentChoice = { model?: string | null; effort?: string | null };

/** Raw Response: the caller tells a refusal (409) from a failure by its status. */
export async function apiDeleteSession(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/** Raw Response so the route can relay the zip. */
export async function apiExportSession(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/export`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * Moves the sessions saved under the user's e-mail address (before owner ids)
 * to their owner id. The header names the owner id; the count is how many moved.
 */
export async function apiClaimLegacySessions(legacyUserId: string) {
  const data = await wizardFetch<{ moved: number }>("/owners/claim", {
    method: "POST",
    body: JSON.stringify({ legacy_user_id: legacyUserId }),
  });
  return data.moved;
}

export async function apiListSessions(userId: string) {
  const data = await wizardFetch<{ sessions: ApiSessionSummary[] }>(
    `/sessions?user_id=${encodeURIComponent(userId)}`,
  );
  return data.sessions;
}

export async function apiGetSession(id: string) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}`);
}

export async function apiPatchSession(
  id: string,
  body: {
    step?: number;
    gate_statuses?: Record<string, string>;
    metadata?: Record<string, unknown>;
    /** With Gate 3's approval: how many waiting items the user leaves undecided. */
    accept_waiting_items?: number;
  },
) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

/** Releases the agent held for a session (POST …/agent/end); the session stays. */
export async function apiEndAgent(id: string) {
  return wizardFetch<{ ended: boolean }>(`/sessions/${encodeURIComponent(id)}/agent/end`, {
    method: "POST",
  });
}

/** Takes back the approval of gate 1–4 and of the gates after it (POST …/reopen). */
export async function apiReopenGate(id: string, gate: number, reason = "") {
  return wizardFetch<ApiSessionDetail>(
    `/sessions/${encodeURIComponent(id)}/gates/${gate}/reopen`,
    { method: "POST", body: JSON.stringify({ reason }) },
  );
}

export async function apiPostMessages(
  id: string,
  userContent: string,
  assistantContent: string,
) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}/messages`, {
    method: "POST",
    body: JSON.stringify({
      user_content: userContent,
      assistant_content: assistantContent,
    }),
  });
}

export async function apiPostVersion(
  id: string,
  note: string,
  content?: ApiSessionDetail["blueprint"],
) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}/versions`, {
    method: "POST",
    body: JSON.stringify({ note, content }),
  });
}

/**
 * `baseVersion`: the version the edit was made on; wizard_api refuses the save
 * over a newer one (409 changed_elsewhere). Without it the save writes over
 * whatever is there (the user chose to keep their edit).
 */
export async function apiPatchBlueprint(
  id: string,
  content: ApiSessionDetail["blueprint"],
  note = "Blueprint päivitetty",
  baseVersion?: number,
) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}/blueprint`, {
    method: "PATCH",
    body: JSON.stringify({ content, note, ...(baseVersion === undefined ? {} : { base_version: baseVersion }) }),
  });
}

export async function apiGetSessionBpmn(
  id: string,
  { dataObjects = true }: { dataObjects?: boolean } = {},
): Promise<string> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  const query = dataObjects ? "" : "?data_objects=0";
  const res = await fetch(`${base}/sessions/${encodeURIComponent(id)}/bpmn${query}`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`wizard_api ${res.status} /sessions/${id}/bpmn: ${text}`);
  }
  return res.text();
}

/** `baseVersion`: the version the canvas was drawn from; wizard_api requires it
 * for a save to the agent's draft and checks it under the session's lock. */
export async function apiSyncSessionBpmn(id: string, xml: string, baseVersion?: number) {
  return wizardFetch<ApiSessionDetail>(`/sessions/${encodeURIComponent(id)}/bpmn/sync`, {
    method: "POST",
    body: JSON.stringify({ xml, ...(baseVersion === undefined ? {} : { base_version: baseVersion }) }),
  });
}

export type ApiPocFiles = {
  generated: boolean;
  files: string[];
  /**
   * The deployable zip's entries by the names it gives them (`poc/run_poc.py`,
   * `use_case.blueprint.json`, `docs/user_guide.md`, `AI-GENERATED.json`): what
   * the person receiving the package gets, without the test data. Absent from
   * an api that does not list it.
   */
  package_files?: string[];
  /** What the deployable package carries beside poc/: blueprint, diagrams, documentation. */
  solution_files?: string[];
  /** Whether the package carries app.py + ui/solution.json so the opt-in Next.js starter can be bundled. */
  supports_frontend?: boolean;
  /** Whether the files add up to a package worth handing over (wizard_api's package check). */
  ready?: boolean;
  /** What is missing when `ready` is false. */
  problems?: string[];
  /** Digest of the files a preflight reads; a new one means the package was rewritten. */
  version?: string;
  /**
   * Digest of the package as a test run is tied to it: the session's
   * `last_successful_run_package` is this value as it was when the run that
   * passed was started. Absent from an api that does not keep it.
   */
  package_digest?: string;
};

/** List the files the PoC scaffolder produced (empty until it has run). */
export async function apiGetPocFiles(id: string): Promise<ApiPocFiles> {
  return wizardFetch<ApiPocFiles>(`/sessions/${encodeURIComponent(id)}/poc/files`);
}

/**
 * One file of the package as text, for the PoC tab's editor. `path` is
 * relative to poc/. Raw Response: the route relays the file, or the api's
 * refusal (a path outside the package, an environment file, a binary).
 */
export async function apiGetPocFile(id: string, path: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/file?path=${encodeURIComponent(path)}`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/** What differs in the package from the one the latest test run was started on. */
export async function apiGetPocChanges(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/changes`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * One file the deployable package carries beside poc/ (`docs/user_guide.md`,
 * `AI-GENERATED.json`), read only, for the PoC tab's viewer. `path` is the
 * file's name in the package. Raw Response, as for a package file.
 */
export async function apiGetSolutionFile(id: string, path: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/solution/file?path=${encodeURIComponent(path)}`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * Save the editor's text over one file of the package. `baseDigest` is the
 * digest the file was read with: the api answers 409 when the file changed
 * since (the agent rewrote it).
 */
export async function apiPutPocFile(
  id: string,
  path: string,
  content: string,
  baseDigest: string,
): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/file?path=${encodeURIComponent(path)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...(await outgoingHeaders()) },
    body: JSON.stringify({ content, base_digest: baseDigest }),
    cache: "no-store",
  });
}

/** One file in the package's sample_input/, as wizard_api lists it (#95). */
/** `uploaded` is false for an example the wizard wrote there itself. */
export type ApiPocInput = { name: string; bytes: number; uploaded?: boolean };

export type ApiExpectedPocInput = {
  kind: string;
  label: string;
  extensions: string[];
  multiple?: boolean;
  required?: boolean;
  can_synthesize?: boolean;
};

export type ApiAcceptedPocInput = {
  kind?: string;
  label: string;
  extensions: string[];
};

export type ApiPocInputsResponse = {
  files: ApiPocInput[];
  expected_inputs?: ApiExpectedPocInput[];
  accepted_inputs?: ApiAcceptedPocInput[];
};

export async function apiListPocInputs(id: string): Promise<ApiPocInputsResponse> {
  return wizardFetch<ApiPocInputsResponse>(`/sessions/${encodeURIComponent(id)}/poc/input`);
}

export async function apiCreatePocSampleInput(id: string, kind?: string, slotIndex?: number): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/input/sample`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await outgoingHeaders()) },
    body: JSON.stringify({ kind, slot_index: slotIndex }),
    cache: "no-store",
  });
}

/**
 * Add one sample input file to the session's package (#95). The multipart body
 * is passed on as built by the route; no Content-Type here, fetch sets the
 * boundary. Raw Response: the route relays 201, and the api's 409 (no package
 * yet) and 422 (name or size refused) with their messages.
 */
export async function apiUploadPocInput(id: string, form: FormData): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/input`, {
    method: "POST",
    headers: await outgoingHeaders(),
    body: form,
    cache: "no-store",
  });
}

/** A file for the next chat message (wizard_api `chat_attachments`). */
export async function apiUploadAttachment(id: string, form: FormData): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/attachments`, {
    method: "POST",
    headers: await outgoingHeaders(),
    body: form,
    cache: "no-store",
  });
}

/** The attached files no message took yet: the next message's, after a reload. */
export async function apiListAttachments(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/attachments`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * Take an attached file off before it is sent. The name goes in the body, not
 * the path: request paths are logged, and a file's name can carry personal data.
 */
export async function apiDeleteAttachment(id: string, name: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/attachments`, {
    method: "DELETE",
    headers: { ...(await outgoingHeaders()), "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
    cache: "no-store",
  });
}

export async function apiDeletePocInput(id: string, name: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/poc/input/${encodeURIComponent(name)}`,
    { method: "DELETE", headers: await outgoingHeaders(), cache: "no-store" },
  );
}

/**
 * The package as someone else receives it (#143): served by wizard_api only
 * after a run it recorded as successful, without sample input and run output.
 * Raw Response so the route can relay the zip, or the api's 409 saying why not.
 */
export async function apiGetDeployablePocZip(
  id: string,
  options?: { includeFrontend?: boolean },
): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  const query = options?.includeFrontend ? "?include_frontend=true" : "";
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/deployable${query}`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/**
 * Fetch the generated PoC folder as a zip. Returns the raw Response so the route
 * can stream the bytes straight through; caller checks `response.ok`.
 */
/**
 * Ask wizard_api to scaffold the PoC package from the session's active
 * blueprint (#93). Deterministic and repeatable — a second call after a
 * blueprint change rewrites the package rather than leaving the old one.
 * Returns the raw Response so the caller can distinguish "not generated"
 * from a transport or auth failure.
 */
export async function apiGeneratePoc(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/generate`, {
    method: "POST",
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

export async function apiGetPocZip(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  // outgoingHeaders(), not just the trace id: ServiceTokenMiddleware exempts
  // only /health and OPTIONS, so without the service token this 401s on every
  // deployment where WIZARD_API_TOKEN is set.
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

// --- Sandbox PoC runs (#91 / #92 / #94) -------------------------------------

/** The transcription services the session's runs may use, and the one they use. */
export async function apiGetTranscription(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/transcription`, {
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

export async function apiChooseTranscription(id: string, service: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/transcription`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...(await outgoingHeaders()) },
    body: JSON.stringify({ service }),
    cache: "no-store",
  });
}

/** Start a sandbox run of the session's generated package, of the version the page showed. */
export async function apiCreatePocRun(id: string, version: string | null): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(await outgoingHeaders()) },
    body: JSON.stringify({ version }),
    cache: "no-store",
  });
}

/** Start the preflight of the session's generated package (#252). */
export async function apiCreatePocCheck(id: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/poc/check`, {
    method: "POST",
    headers: await outgoingHeaders(),
    cache: "no-store",
  });
}

/** Follow one run's output. The response is an SSE stream to pipe through. */
export async function apiStreamPocRun(id: string, runId: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/stream`,
    { headers: await outgoingHeaders(), cache: "no-store" },
  );
}

/** What a finished run wrote to output/, read from its log between the markers. */
export async function apiGetPocRunOutput(id: string, runId: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/output`,
    { headers: await outgoingHeaders(), cache: "no-store" },
  );
}

/** One file a run wrote to output/, as it wrote it (a PDF report included). */
export async function apiGetPocRunFile(id: string, runId: string, name: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(name)}`,
    { headers: await outgoingHeaders(), cache: "no-store" },
  );
}

/** Where a run got to, for a client that is not following the stream. */
export async function apiGetPocRun(id: string, runId: string): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(
    `${base}/sessions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`,
    { headers: await outgoingHeaders(), cache: "no-store" },
  );
}

/**
 * The user's thumb on one run, with an optional comment (M4, lib/run-rating.ts).
 * Raw Response: the route tells 201 from the api's refusals (409
 * `rating_not_asked`, 404, 422, 429).
 */
export async function apiRateRun(id: string, runId: string, body: RatingBody): Promise<Response> {
  return sendJson(
    sessionPath(id, `runs/${encodeURIComponent(runId)}/rating`),
    "POST",
    body,
  );
}

/** Takes the user's rating of one run back (204, also when it had none). */
export async function apiRemoveRating(id: string, runId: string): Promise<Response> {
  return sendJson(sessionPath(id, `runs/${encodeURIComponent(runId)}/rating`), "DELETE");
}

/** The session's run ratings, as a list. */
export async function apiListRatings(id: string): Promise<Response> {
  return sendJson(sessionPath(id, "ratings"), "GET");
}

/**
 * Cases (the generated solution in use): one relay for every
 * `/sessions/{id}/cases/...` call. `subpath` is checked by the route against
 * the shapes the api serves, so a caller cannot reach another api path.
 * Raw Response: the route passes JSON, the api's errors and input files through.
 */
export async function apiCases(id: string, subpath: string, init: RequestInit = {}): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  const suffix = subpath ? `/${subpath}` : "";
  return fetch(`${base}/sessions/${encodeURIComponent(id)}/cases${suffix}`, {
    ...init,
    headers: { ...(await outgoingHeaders()), ...(init.headers as Record<string, string> | undefined) },
    cache: "no-store",
  });
}

// -- edits to the full blueprint draft (routers/blueprint_edit.py) ---------------
//
// Raw Responses: the Next routes pass a refusal on (409 changed_elsewhere,
// 422 invalid_operation...) through lib/safe-error and trim a success.

async function sendJson(path: string, method: string, body?: unknown): Promise<Response> {
  const base = getWizardApiUrl() ?? DEFAULT_API_URL;
  return fetch(`${base}${path}`, {
    method,
    headers:
      body === undefined
        ? await outgoingHeaders()
        : { "Content-Type": "application/json", ...(await outgoingHeaders()) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    cache: "no-store",
  });
}

const sessionPath = (id: string, rest: string) => `/sessions/${encodeURIComponent(id)}/${rest}`;
const dataObjectsQuery = (dataObjects: boolean) => `?data_objects=${dataObjects ? 1 : 0}`;

/** `{base_version, operations}` applied to the draft: 200 `{session, warnings, needs_attention, bpmn_changed}`. */
export async function apiPostOperations(id: string, body: unknown): Promise<Response> {
  return sendJson(sessionPath(id, "blueprint/operations"), "POST", body);
}

/** `{base_version}`: back to the blueprint before the last write; 200 the session. */
export async function apiUndoBlueprint(id: string, body: unknown): Promise<Response> {
  return sendJson(sessionPath(id, "blueprint/undo"), "POST", body);
}

/** Where the user placed the diagram's shapes and edges, for one drawing mode; 204. */
export async function apiPutBpmnLayout(
  id: string,
  body: unknown,
  { dataObjects = true }: { dataObjects?: boolean } = {},
): Promise<Response> {
  return sendJson(sessionPath(id, `bpmn/layout${dataObjectsQuery(dataObjects)}`), "PUT", body);
}

/** `{mapping: {element_id: {kind, blueprint_path}}}` of the diagram drawn in that mode. */
export async function apiGetBpmnMapping(
  id: string,
  { dataObjects = true }: { dataObjects?: boolean } = {},
): Promise<Response> {
  return sendJson(sessionPath(id, `bpmn/mapping${dataObjectsQuery(dataObjects)}`), "GET");
}

/** `{version, draft, readonly_sections, draft_digest}`: the full draft; 409 no_draft before there is one. */
export async function apiGetFullBlueprint(id: string): Promise<Response> {
  return sendJson(sessionPath(id, "blueprint/full"), "GET");
}

/**
 * `{base_version, base_digest, draft}`: the full draft saved whole, `base_digest`
 * the `draft_digest` it was read with (409 changed_elsewhere once the file has
 * changed since); answers as the operations do.
 */
export async function apiPutFullBlueprint(id: string, body: unknown): Promise<Response> {
  return sendJson(sessionPath(id, "blueprint/full"), "PUT", body);
}

// --- Usage tiers, the admin's settings and a second person's approval ------------

export type UsageTier = "advanced" | "normal" | "lite";
export type GateApprovalMode = "self" | "second" | "poc";

export type ApiApproval = {
  mode?: GateApprovalMode;
  /** "gate_1"…: the gates that need a second person. */
  needs_second?: string[];
  /** How many users may approve this session's gates. */
  approvers?: number;
  /** `waiting`: the items of the test run the maker left undecided. */
  request?: { gate: string; at: string; fingerprint: string; waiting?: number } | null;
  maker_name?: string | null;
  history?: Array<{
    gate: string;
    action: "requested" | "approved" | "overridden";
    by_name: string | null;
    at: string;
    reason?: string;
    /** Gate 3: how many items of the test run the approval left undecided. */
    waiting?: number;
  }>;
  /** A gate another person approved that the wizard has not been told of. */
  wake?: number | null;
};

export type ApiProfile = {
  tier: UsageTier;
  admin: boolean;
  approver: boolean;
  models: Array<{ id: string; effort: boolean }>;
  default_model: string;
  efforts: string[];
  preferences: { model: string | null; effort: string | null };
  /** Whether the tier has an own key; the key itself is this app's (lib/own-key.ts). */
  own_key: { allowed: boolean };
  caps: {
    user_usd: number | null;
    session_usd: number | null;
    given_usd: number | null;
    own_usd: number | null;
  };
  used_usd: number;
  /** The day (UTC, YYYY-MM-DD) `used_usd` starts again from zero; null is never. */
  cap_resets_on: string | null;
  warn_ratio: number;
  usd_eur_rate: number | null;
  gate_approval: GateApprovalMode;
  awaiting_approval: number;
};

/** Says that the user is here; what their tier gives them comes back. */
export async function apiSignIn(email: string) {
  return wizardFetch<ApiProfile>("/me", { method: "POST", body: JSON.stringify({ email }) });
}

export async function apiSavePreferences(body: {
  model?: string | null;
  effort?: string | null;
  own_cap_usd?: number | null;
}) {
  return wizardFetch<ApiProfile>("/me/preferences", { method: "PUT", body: JSON.stringify(body) });
}

export type ApiMyUsage = {
  session_cap_usd: number | null;
  sessions: Array<{ id: string; title: string; used_usd: number }>;
  max_sessions: number | null;
  live_agents: number;
  max_live_agents: number;
};

export async function apiMyUsage() {
  return wizardFetch<ApiMyUsage>("/me/usage");
}

export type ApiUser = {
  owner_id: string;
  email: string | null;
  tier: UsageTier;
  admin: boolean;
  approver: boolean;
  cap_usd: number | null;
  cap_in_force_usd: number | null;
  tier_cap_usd: number | null;
  used_usd: number;
  signed_in: boolean;
};

export async function apiListUsers() {
  return wizardFetch<{
    users: ApiUser[];
    approvers: number;
    gate_approval: GateApprovalMode;
    highest_cap_usd: number | null;
    caps_locked: boolean;
  }>("/admin/users");
}

export async function apiInviteUser(body: { owner_id: string; email: string; tier: UsageTier }) {
  return wizardFetch<ApiUser>("/admin/users", { method: "POST", body: JSON.stringify(body) });
}

export async function apiChangeUser(
  ownerId: string,
  body: { tier?: UsageTier; approver?: boolean; cap_usd?: number | null },
) {
  return wizardFetch<ApiUser>(`/admin/users/${encodeURIComponent(ownerId)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function apiRemoveUser(ownerId: string) {
  return wizardFetch<void>(`/admin/users/${encodeURIComponent(ownerId)}`, { method: "DELETE" });
}

export type ApiSetting = {
  name: string;
  env: string;
  kind: string;
  choices: string[];
  value: unknown;
  default: unknown;
  bound: unknown;
  changed: boolean;
  locked: boolean;
};

export type ApiSettings = {
  settings: ApiSetting[];
  /** The provider a key is stored for; it is not used with another. */
  provider_key_for: string | null;
  keys_can_be_stored: boolean;
  /** What the installation has set; an api from before it was shown leaves it out. */
  security?: ApiSecurityState;
};

export type ApiSecurityState = {
  agent: "pod" | "container" | "api";
  agent_network: "listed" | "public" | "shared";
  malware_scan: boolean;
  data_encrypted: boolean;
  /** The rest is left out by an api from before the architecture page showed it. */
  content_check?: boolean;
  /** Whether the api checks the user's own sign-in, not only the web app's word. */
  user_token?: boolean;
  test_runs?: "own_key" | "shared_key" | "off";
  monitoring?: boolean;
  /** Whether the monitoring stores what users write, when the user allows it. */
  monitoring_text?: boolean;
};

export async function apiGetSettings() {
  return wizardFetch<ApiSettings>("/admin/settings");
}

export async function apiChangeSettings(values: Record<string, unknown>) {
  return wizardFetch<ApiSettings>("/admin/settings", {
    method: "PUT",
    body: JSON.stringify({ values }),
  });
}

export async function apiSaveProviderKey(provider: string, key: string) {
  return wizardFetch<void>("/admin/settings/provider-key", {
    method: "PUT",
    body: JSON.stringify({ provider, key }),
  });
}

export async function apiRemoveProviderKey() {
  return wizardFetch<void>("/admin/settings/provider-key", { method: "DELETE" });
}

export type ApiTranscriptionServer = {
  id: string;
  name: string;
  address: string;
  languages: string[];
  processed: "own" | "external";
};

export type ApiTranscriptionSettings = {
  cloud: boolean;
  default: string | null;
  servers: ApiTranscriptionServer[];
  locked: boolean;
  keys_can_be_stored: boolean;
};

export async function apiGetTranscriptionSettings() {
  return wizardFetch<ApiTranscriptionSettings>("/admin/transcription");
}

export async function apiSaveTranscriptionOptions(cloud: boolean, service: string | null) {
  return wizardFetch<ApiTranscriptionSettings>("/admin/transcription", {
    method: "PUT",
    body: JSON.stringify({ cloud, default: service }),
  });
}

/** Add a server (`id` null) or change one; without `key` the saved key stays. */
export async function apiSaveTranscriptionServer(
  id: string | null,
  server: Omit<ApiTranscriptionServer, "id"> & { key?: string },
) {
  return wizardFetch<ApiTranscriptionSettings>(
    `/admin/transcription/servers${id ? `/${encodeURIComponent(id)}` : ""}`,
    { method: id ? "PUT" : "POST", body: JSON.stringify(server) },
  );
}

export async function apiRemoveTranscriptionServer(id: string) {
  return wizardFetch<void>(`/admin/transcription/servers/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export async function apiTestTranscriptionServer(id: string) {
  return wizardFetch<{ result: string }>(
    `/admin/transcription/servers/${encodeURIComponent(id)}/test`,
    { method: "POST" },
  );
}

export type ApiUsage = {
  month: string;
  deployment_used_usd: number;
  deployment_cap_usd: number | null;
  warn_ratio: number;
  usd_eur_rate: number | null;
  /** The day (UTC, YYYY-MM-DD) the users' amounts start again from zero; null is never. */
  cap_resets_on: string | null;
  users: Array<{
    owner_id: string;
    email: string | null;
    tier: UsageTier;
    used_usd: number;
    cap_usd: number | null;
  }>;
  sessions: Array<{
    id: string;
    title: string;
    email: string | null;
    used_usd: number;
    cap_usd: number | null;
  }>;
  more_sessions: boolean;
};

export async function apiUsage() {
  return wizardFetch<ApiUsage>("/admin/usage");
}

export type ApiWaiting = {
  id: string;
  title: string;
  gate: number;
  /** "override": no approver could, and the reader is an admin. */
  role: "approver" | "override";
  maker: string | null;
  asked_at: string | null;
};

export async function apiListWaiting() {
  return (await wizardFetch<{ waiting: ApiWaiting[] }>("/approvals")).waiting;
}

export async function apiApprove(body: {
  session_id: string;
  gate: number;
  fingerprint: string;
  reason?: string;
}) {
  return wizardFetch<{ approved: boolean }>("/approvals", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Sends the gate the session stands on to the organisation's approvers. */
export async function apiRequestApproval(id: string, gate: number, acceptWaiting?: number) {
  const query = acceptWaiting ? `?accept_waiting_items=${acceptWaiting}` : "";
  return wizardFetch<ApiSessionDetail>(
    `/sessions/${encodeURIComponent(id)}/gates/${gate}/request-approval${query}`,
    { method: "POST" },
  );
}
