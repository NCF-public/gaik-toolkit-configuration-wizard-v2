// One of the wizard's own tools for an agent on OpenCode; wizard_api runs it
// (POST /agent/tools/read_history, routers/agent_callbacks.py) for the agent's session.
import { tool } from "@opencode-ai/plugin"
import { callWizard } from "../wizard"

export default tool({
  description:
    "What the monitoring stack recorded of this session's blueprint versions: test runs, cost, " +
    "reviewers' corrections, checks against right answers where the session was judged, and the " +
    "user's ratings. Call it before you propose how to improve a solution that has been test-run. " +
    "It only reads.",
  args: {},
  async execute(args) {
    // Longer than the API can take: it asks the stack for a minute at most, and the last
    // question may take its own time on top (services/session_history.py, TOTAL_S).
    return callWizard("read_history", args, 110000)
  },
})
