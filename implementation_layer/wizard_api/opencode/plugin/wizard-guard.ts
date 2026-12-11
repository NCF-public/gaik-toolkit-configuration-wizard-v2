// The wizard's tool guard for an agent on OpenCode (wizard_api/services/opencode_agent.py).
// Before every tool call, built-in, custom or MCP, OpenCode runs this hook with the call's
// exact arguments. wizard_api decides it with the session's ToolGuard; anything but an
// explicit allow throws, and OpenCode gives the reason to the model as the tool's error.
// The call's id goes along, so wizard_api can tell a call it allowed from one that ran
// unchecked, and so does what the session has cost so far: OpenCode reports that to its
// ACP client only when a prompt ends, and the prompt's spending limit holds between calls.
type MessageInfo = { id?: unknown; role?: unknown; sessionID?: unknown; cost?: unknown }
type BusEvent = { type?: unknown; properties?: { info?: MessageInfo } }

export const WizardGuard = async () => {
  // Per session, each assistant message's cost so far (OpenCode updates it after every step).
  const costs = new Map<string, Map<string, number>>()
  return {
    event: async ({ event }: { event: BusEvent }) => {
      if (event?.type !== "message.updated") return
      const info = event.properties?.info
      if (!info || info.role !== "assistant") return
      if (typeof info.id !== "string" || typeof info.sessionID !== "string") return
      if (typeof info.cost !== "number" || !Number.isFinite(info.cost)) return
      let session = costs.get(info.sessionID)
      if (!session) costs.set(info.sessionID, (session = new Map()))
      session.set(info.id, info.cost)
    },
    "tool.execute.before": async (
      input: { tool: string; sessionID?: string; callID?: string },
      output: { args: unknown },
    ) => {
      let cost = 0
      for (const value of costs.get(input.sessionID ?? "")?.values() ?? []) cost += value
      let verdict: { allow?: unknown; reason?: unknown } = {}
      try {
        const res = await fetch(process.env.WIZARD_AGENT_GUARD_URL ?? "", {
          method: "POST",
          headers: {
            "content-type": "application/json",
            authorization: `Bearer ${process.env.WIZARD_AGENT_TOKEN ?? ""}`,
          },
          body: JSON.stringify({ tool: input.tool, args: output.args, callID: input.callID, cost }),
          signal: AbortSignal.timeout(30000),
          redirect: "error",
        })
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
