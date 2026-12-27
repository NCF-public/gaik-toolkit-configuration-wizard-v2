// One of the wizard's own tools for an agent on OpenCode; wizard_api runs it
// (POST /agent/tools/reopen_gate, routers/agent_callbacks.py) for the agent's session.
import { tool } from "@opencode-ai/plugin"
import { callWizard } from "../wizard"

export default tool({
  description:
    "Take back the approval of a gate the user already approved, and of every gate after it, " +
    "because the user asked for a change to what that gate covers. Call it before making the change. " +
    "gate: 1 (requirements and target output), 2 (components, blueprint, workflow), 3 (PoC package " +
    "and test run) or 4 (handover). reason: one sentence saying what the user wants changed.",
  args: {
    gate: tool.schema.number().describe("The gate to reopen: 1, 2, 3 or 4"),
    reason: tool.schema.string().describe("One sentence saying what the user wants changed"),
  },
  async execute(args) {
    return callWizard("reopen_gate", args, 30000)
  },
})
