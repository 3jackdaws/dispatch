"""PreToolUse hook for the house agent (house.py): denies any tool that is not a Home Assistant MCP tool or one of
Dispatch's schedule tools (schedule.py's MCP server: timers, alarms and later home requests).

Claude Code runs this with the tool call as JSON on stdin. It prints a deny decision for anything else, and for anything
it can't read, so a bad input fails closed. It never allows a call: the house agent's --allowedTools and dontAsk mode
decide that, and a hook can only take a call away. Stdlib only.

Run as a script: `python house_guard.py` (house.py writes that command into the settings it passes to claude). The quick
question agent (quick.py) runs it as `python house_guard.py mcp__dispatch-web__`: the prefixes given on the command line
replace the house agent's, so it allows only those tools.
"""
import json
import sys

PREFIXES = ("mcp__home-assistant__", "mcp__dispatch-schedule__")


def decide(payload, prefixes=PREFIXES):
    """None to let the call go on to the normal checks, or the deny decision to print."""
    name = payload.get("tool_name") if isinstance(payload, dict) else None
    if isinstance(name, str) and any(name.startswith(p) and len(name) > len(p) for p in prefixes):
        return None
    shown = name if isinstance(name, str) else "?"
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"This agent can only use its own tools ({', '.join(prefixes)}), not {shown[:80]!r}.",
    }}


def main(stdin=sys.stdin, stdout=sys.stdout, argv=None):
    prefixes = tuple(a for a in (sys.argv[1:] if argv is None else argv) if a.startswith("mcp__")) or PREFIXES
    try:
        payload = json.load(stdin)
    except ValueError:
        payload = None
    decision = decide(payload, prefixes) if payload is not None else {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "The house agent's hook could not read the tool call."}}
    if decision is not None:
        stdout.write(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
