# Storage schema and merge rules

Source: `~/.local/share/opencode/opencode.db` (SQLite). Read-only.

## Two generations

**v1 (legacy):** `session`, `message`, `part`. Only September data on this machine; do not use for recent audits.

**v2 (current):**

```
session_v2(id, project_id, parent_id, fork_session_id, title, directory, agent, model,
           cost, tokens_input, tokens_output, tokens_reasoning,
           tokens_cache_read, tokens_cache_write,
           time_created, time_updated, time_archived)
session_message(id, session_id, type, seq, time_created, data JSON)
session_part(message_id, session_id, ordinal, type, call_id, data JSON)
```

`session_v2.model` is a JSON string: `{"id","providerID","variant"}`.
`session_v2.agent` is the session owner; it is null for many roots. Per-message `data.agent` is authoritative for attribution.

## Message types

| `type` | Meaning |
|---|---|
| `assistant` | model output; carries `tokens`, `cost`, `agent`, `model`, `content[]` |
| `user` | real user message (`data.text`) |
| `synthetic` | system reminders, subagent results, continuation prompts |
| `system` | system messages |
| `compaction` | compaction events |
| `idle`, `model-switched`, `agent-switched`, `location-switched` | lifecycle events |

Count only `assistant` for turns/tokens. Count `user` for human prompts. Never count `synthetic` as a user turn.

## Content: inline vs parts

Two layouts coexist:

1. **Inline** — assistant `data.content[]` contains blocks:
   - `{"type":"reasoning","text":...}`
   - `{"type":"text","text":...}`
   - `{"type":"tool","id","name","state":{"status","input","content","metadata","time"}}`
2. **Parts** — `session_part` rows hold `reasoning` / `tool` / `text`; the message `data` has no content. Used by newer sessions.

Merge rule: collect tool blocks from both, deduplicate by `(session_id, call_id)`, prefer the `session_part` copy. A tool block's output is the concatenation of `state.content[].text`.

Tool error: `state.status == "error"` or `state.metadata.exit` not in `(None, 0)`.
Tool duration: `state.time.completed - state.time.created` (or `ran`).

## Sessions and roots

- `parent_id IS NULL` → root. Otherwise child/subagent.
- Root for a child: follow `parent_id` until null. Category is assigned on the root and inherited.
- `fork_session_id` is null in this database; if it appears, dedupe copied messages before counting.
- Archived sessions: `time_archived`; include them unless the audit explicitly excludes archives.

## Window

Use message timestamps, not session timestamps, for tokens/tools:

```
start <= session_message.time_created < end
```

Include sessions touched in the window:

```
session_v2.time_updated >= start AND session_v2.time_created < end
```

A session created before the window can still contribute in-window messages; a session created inside but idle before `start` contributes nothing. State the rule in the report.

## Gotchas

- `session_v2` session-level `tokens_*` columns are frequently 0; always sum per-message tokens.
- `data.tokens.cache.read` dominates volume; do not call it "input".
- `data.cost` is 0 for flat-rate/free providers; it is not a billing record.
- Some tools report absurd durations for detached processes; cap or exclude > 1 h.
- Tool output is capped near 51 KB by the harness; counts are lower bounds.
- Multi-command shell calls share one exit code; per-command SSA failure attribution is approximate.
