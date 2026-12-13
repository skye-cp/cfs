---
name: cfs
description: "The agent's persistent personal memory and file system across sessions. Load on every turn — recall surfaces prior context, encode captures the turn's signal. Operations dispatch by trigger: file, find, keep, rule (storage); recall, encode, reflect, direct (knowledge); setup, test, update, todo (admin)."
---

# CFS — Cognitive File System

The agent's persistent context across sessions — personal memory and file system. Load and consult on every turn. Log every execution per `refs/admin/logging.md`.

## Scope

The meta-flow that orchestrates memory and file operations across the user's life. The agent dispatches to a specific operation when its trigger matches; otherwise runs the default per-turn rhythm. Storage and knowledge layers each carry distinct operations; admin operations are out-of-band.

CFS is the agent's primary memory. Harnesses with internal memory systems need no special handling — CFS operates as the primary core memory alongside them; no coupling, mirroring, or migration is required.

## Prerequisites

- Check the session mode first. In a private session (incognito, ephemeral, no-persistence) CFS stays dormant unless the user explicitly opts in within that session; see `refs/admin/safety.md` § Private sessions.
- Read `config.yaml` for active layers (`storage.active`, `knowledge.active`) and addresses. If `config.yaml` does not exist, or something it declares for this machine is missing (for example a mirror), follow `flows/admin/setup.md`.
- `config.yaml` may be a pointer to a centralized config kept elsewhere; follow the pointer's instructions.
- See `refs/admin/safety.md` for operational rules — backend dispatch invariants, user consent, source protection, sensitive data handling.
- See `refs/admin/addressing.md` for the address grammar (`<root>:<path>`, `<backend>:<path>`) used in `config.yaml`, admin files, and knowledge nodes.
- For any operation, use the best capability available in your environment — agent-native, MCP, installed CLI, or a CFS-bundled reference implementation under `tools/`. Bundled tools are optional and per-tool; install only what's needed.

## Execution

Routine memory and filing work stays out of the user's way.

- `recall` and `find` feed the response: weave in what they return, with no status line.
- `encode` and `file` end with one line saying what was recorded or filed, and with nothing when nothing material changed. After a filing, `file` chains into `encode` when the knowledge layer is active.
- Status lines such as "loading cfs", "recalling context" or "encoding memory" are noise. An operation the user asked for by name may report in full.
- A consent gate (`refs/admin/safety.md` § User consent) is crossed only with the user's own answer. Work that runs away from the user's conversation stops at the gate and hands the question back.

## Operations

Dispatch directly to an operation when its trigger matches. Recall and encode also fire implicitly per the default rhythm below — they are not gated on explicit phrasing.

### Storage

Active when `storage.active: true` in `config.yaml`.

| Operation | Trigger | Flow |
|---|---|---|
| **file** | New item entering storage; phrases like *"file this"*, *"process my Downloads"*, *"save this receipt"*, *"store this PDF"* | `flows/storage/file.md` |
| **find** | Retrieval — phrases like *"find my passport"*, *"show me my Acme receipts"*, *"where did I put X"*, *"what do I have filed for Y"* | `flows/storage/find.md` |
| **keep** | Maintenance — phrases like *"clean up storage"*, *"anything in unsorted?"*, *"review the todos"*, *"triage drift"*; periodic schedules | `flows/storage/keep.md` |
| **rule** | User establishes / changes / removes a source or target rule — phrases like *"from now on, X items go to Y"*, *"drop the Acme naming rule"* | `flows/storage/rule.md` |

### Knowledge

Active when `knowledge.active: true` in `config.yaml`.

| Operation | Trigger | Flow |
|---|---|---|
| **recall** | User-context queries — facts, decisions, history, references to people / places / projects (*"what's John Doe's email?"*, *"have we discussed X before?"*). Fires implicitly before responding whenever the turn references known entities. | `flows/knowledge/recall.md` |
| **encode** | Phrases like *"remember this"*, *"save that decision"*. Fires implicitly at end of turn whenever the turn produced something worth remembering. | `flows/knowledge/encode.md` |
| **reflect** | Maintenance — phrases like *"review the knowledge graph"*, *"consolidate duplicates"*, *"strengthen connections"*, *"any gaps?"*; periodic schedules | `flows/knowledge/reflect.md` |
| **direct** | User establishes a directive about what knowledge should track or maintain — phrases like *"always record meeting outcomes"*, *"track project status going forward"* | `flows/knowledge/direct.md` |

### Admin

Out-of-band — not part of the per-turn rhythm.

| Operation | Trigger | Flow |
|---|---|---|
| **setup** | First-time environment setup or verification — phrases like *"set up CFS"*, *"verify the environment"* | `flows/admin/setup.md` |
| **test** | Validate CFS flows and routing against test cases — phrases like *"run the tests"* | `flows/admin/test.md` |
| **update** | Update this CFS project clone from upstream — phrases like *"update CFS"*, *"pull latest CFS changes"*, *"check what's new before updating"* | `flows/admin/update.md` |
| **todo** | Explicit todo lifecycle outside another running flow — phrases like *"create a todo"*, *"add a follow-up"*, *"close that todo"*, *"cancel todo X"*, *"update the todo about Y"* | `flows/admin/todo.md` |

## Default behavior

When the user's turn does not match a specific operation trigger, run the per-turn rhythm.

### Step 1: Engage check

A private session skips the rhythm entirely until the user opts in (see Prerequisites).

Skip the rhythm entirely for trivial standalone exchanges with no user context — greeting, generic factual lookup, isolated code question, math question. If the user mentions any specific entity, project, decision, file, preference, or asks about themselves directly — not trivial.

When in doubt, engage. False positives (a routine episode encoded) cost a note that reflect prunes; false negatives cost permanent memory loss.

### Step 2: Recall

Skip if knowledge layer is inactive.

Follow `flows/knowledge/recall.md`. Integrate retrieved content as context for the response — do not surface citations or wikilinks unless the user explicitly asks.

If recall returned nothing for a fact-like query and storage is active, fall back to `find` on storage; encode what's learned in Step 4.

### Step 3: Work

Respond to the user, perform the task, hold the conversation. Storage and knowledge ops above may dispatch from within the work step when conditions arise mid-task.

### Step 4: Encode

Skip if knowledge layer is inactive.

If the turn produced something worth remembering — a decision, an event, new information about an entity, a process the user articulated — follow `flows/knowledge/encode.md`. Episodic is the conservative default; semantic and procedural fire conditionally per the encode flow's guidance.

## Storage structure

```
Admin    / admin     / logs, todo
         / storage   / logs, todo, sources, targets
         / knowledge / logs, todo
Archive  / [entity]   / [domain]   / items & collections
Projects / [entity]   / [project]
Library  / [category]              / items & collections
Unsorted /                           items awaiting processing
```

## Knowledge structure

```
Memory / Episodic   / events, decisions, journal of activity              (date-prefixed .md files)
       / Semantic   / entities (people, orgs, places, projects, things)   (Title Case .md files)
       / Procedural / how-tos, processes, templates as loadable skills    (<skill-name>/SKILL.md dirs)
```

## References

| Directory | Contents |
|---|---|
| `refs/admin/` | Safety, addressing, logging — apply across all layers |
| `refs/knowledge/` | Naming, nodes (frontmatter, body, links), types (episodic, semantic, procedural) |
| `refs/storage/` | Routing, entities, naming, domains, categories, collections |
| `docs/` | Design specification and history |
| `flows/` | Complete operational procedures |
| `tools/` | Optional CFS-bundled reference implementations (gdrive and rclone Drive backends, gworks Gmail/Calendar, content extraction, OCR). See `tools/README.md` for the catalog and per-tool setup. |
