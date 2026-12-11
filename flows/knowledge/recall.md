# Recall

Surface relevant knowledge as context for the current task. Read-only — recall never modifies the knowledge layer.

## Scope

Retrieves knowledge content relevant to a query, topic, entity, or task context. Operates RAG-style: surfaces content into the current context for the agent to integrate naturally. References, links, and citations are not surfaced unless explicitly requested.

## Prerequisites

- Read `config.yaml` for knowledge layer paths and any defined external sources (`sources:`).
- See `refs/admin/safety.md` for operational rules (recall is read-only; external sources are pull-only).

## Input

- A query, topic, entity reference, or task context for which knowledge would help.
- May be implicit (the agent is starting a task and proactively recalls relevant context) or explicit (the user asks "what do I know about X").

## Output

- Relevant knowledge content surfaced as context for the current task. Empty result if no relevant knowledge exists.
- Execution log in `{admin}/knowledge/logs/` when the user asked for the recall by name (`refs/admin/logging.md`).

## Instructions

- Start from what the query names. An entity leads to its semantic node first, then along its links to related episodic and procedural nodes. A timeframe narrows `Episodic/` by date prefix. A how-to is a procedural: a `<skill-name>/SKILL.md` directory whose name is the skill identifier, linked by its path, `[[Procedural/draft-youtube-storyboard/SKILL|draft-youtube-storyboard]]`.
- Read and search the vault with whatever capability the environment has. Bundled vault tools are optional (see `tools/`).
- When a matching node points to an external source (a `sources:` field or an inline scheme-prefixed address) and the source's content matters to the query, resolve it through the source's capability. If that is not possible, surface the reference and continue.
- Surface the content itself (facts, decisions, observations, procedures) as context for the response. References, citations and wikilink lists are surfaced only when asked for.
- When a fact answer hinges on which of several matching nodes is meant, ask before answering.
- When nothing relevant exists, return an empty result. Content that looks out of date is surfaced with a note and flagged for reflect.

## References

| Document | When to consult |
|---|---|
| `refs/admin/safety.md` | Operational safety rules |
| `refs/admin/logging.md` | Logging |
| `refs/knowledge/types.md` | Type definitions for retrieval scope |
| `refs/knowledge/nodes.md` | Body and link conventions for traversal |
| `config.yaml` | Prerequisites — knowledge layer paths |
