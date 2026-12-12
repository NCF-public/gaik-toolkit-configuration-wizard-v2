// The wizard's tool guard for an agent on OpenCode (wizard_api/services/opencode_agent.py).
// Before every tool call, built-in, custom or MCP, OpenCode runs this hook with the call's
// exact arguments. wizard_api decides it with the session's ToolGuard; anything but an
// explicit allow throws, and OpenCode gives the reason to the model as the tool's error.
// The call's id goes along, so wizard_api can tell a call it allowed from one that ran
// unchecked, and so do what the session has cost and the model calls the prompt has made:
// OpenCode reports the cost to its ACP client only when a prompt ends, and its own step
// limit only asks the model to stop. Once loaded, the plugin reports itself: wizard_api
// gives the agent no prompt before that.
type MessageInfo = {
  id?: unknown
  role?: unknown
  sessionID?: unknown
  parentID?: unknown
  cost?: unknown
}
type BusEvent = { type?: unknown; properties?: { info?: MessageInfo } }
// Per session: each assistant message's cost so far (OpenCode updates it after every
// step), the prompt being answered, its model calls (one assistant message each) and
// the session's. Compacting the conversation adds a user message, which starts the
// prompt's count anew; wizard_api goes on from the session's.
type Session = { costs: Map<string, number>; prompt?: string; steps: Set<string>; calls: Set<string> }

const ask = (body: unknown) =>
  fetch(process.env.WIZARD_AGENT_GUARD_URL ?? "", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      authorization: `Bearer ${process.env.WIZARD_AGENT_TOKEN ?? ""}`,
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(30000),
    redirect: "error",
  })

export const WizardGuard = async () => {
  try {
    await ask({ hello: true })
  } catch {
    // wizard_api ends an agent that has not reported itself.
  }
  const sessions = new Map<string, Session>()
  return {
    event: async ({ event }: { event: BusEvent }) => {
      if (event?.type !== "message.updated") return
      const info = event.properties?.info
      if (!info || typeof info.id !== "string" || typeof info.sessionID !== "string") return
      let session = sessions.get(info.sessionID)
      if (!session) sessions.set(info.sessionID, (session = { costs: new Map(), steps: new Set(), calls: new Set() }))
      if (info.role === "user") {
        if (session.prompt !== info.id) session.steps = new Set()
        session.prompt = info.id
        return
      }
      if (info.role !== "assistant") return
      session.calls.add(info.id)
      if (info.parentID === session.prompt) session.steps.add(info.id)
      if (typeof info.cost === "number" && Number.isFinite(info.cost)) session.costs.set(info.id, info.cost)
    },
    "tool.execute.before": async (
      input: { tool: string; sessionID?: string; callID?: string },
      output: { args: unknown },
    ) => {
      const session = sessions.get(input.sessionID ?? "")
      let cost = 0
      for (const value of session?.costs.values() ?? []) cost += value
      const steps = session?.steps.size ?? 0
      const calls = session?.calls.size ?? 0
      let verdict: { allow?: unknown; reason?: unknown } = {}
      try {
        const res = await ask({ tool: input.tool, args: output.args, callID: input.callID, cost, steps, calls })
        verdict = res.ok ? await res.json() : { allow: false, reason: `The wizard's check failed (${res.status}).` }
      } catch {
        verdict = { allow: false, reason: "The wizard could not check this tool call, so it was not run." }
      }
      if (verdict.allow !== true) {
        throw new Error(typeof verdict.reason === "string" && verdict.reason ? verdict.reason : "The wizard refused this tool call.")
      }
    },
  }
}
