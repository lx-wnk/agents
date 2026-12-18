#!/usr/bin/env bash
# PostToolUse(Agent) gate: enforce the verifier-not-author rule.
#
# When the orchestrator gets the result of a write-capable agent, inject a
# reminder that an INDEPENDENT reviewer (never the agent that produced the work)
# should verify the change before merge. PostToolUse context lands next to the
# Agent tool result in the orchestrator's conversation; SubagentStop context
# would go to the subagent itself instead. Hooks cannot dispatch agents, so the
# rule is surfaced as additionalContext.
#
# Requires: jq.
set -euo pipefail

input=$(cat)
agent=$(printf '%s' "$input" | jq -r '.tool_input.subagent_type // empty')
# Plugin agents are namespaced (agents:backend, agents-ops:backend); match the bare name.
agent=${agent##*:}

case "$agent" in
  backend|frontend|database|refactor|devops|debug|accessibility|chrome|testing|agent-tooling|docs) ;;
  *) exit 0 ;;
esac

jq -n --arg a "$agent" '{
  hookSpecificOutput: {
    hookEventName: "PostToolUse",
    additionalContext: ("Verifier protocol: write-capable agent [" + $a + "] returned. Dispatch an independent reviewer that is NOT [" + $a + "] before merging its work — use review-lite for diffs under 300 LOC (it has no shell: put the diff and the acceptance criteria in its prompt), review for larger general changes, or security when auth, crypto, secrets, or dependencies were touched.")
  }
}'

exit 0
