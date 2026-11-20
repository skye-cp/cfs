# Logging

How to record operations and actionable items. Every flow execution must be logged.

---

## Location

Logs and todos live under per-section admin paths, resolved from the `admin:` field in `config.yaml`:

- **Admin flows** (setup, test) — `{admin}/admin/logs/` and `{admin}/admin/todo/`
- **Storage layer flows** (file, find, keep, rule) — `{admin}/storage/logs/` and `{admin}/storage/todo/`
- **Knowledge layer flows** (encode, recall, reflect, direct) — `{admin}/knowledge/logs/` and `{admin}/knowledge/todo/`

Create these directories if they don't exist.

## Filename convention

Log and todo filenames use a system-internal convention distinct from user-facing storage names: **lowercase, underscores bind words, hyphens separate components.** This applies to all CFS admin and project files (logs, todos, project source). Storage files in the user's filesystem use natural naming — see `refs/storage/naming.md`.

Specific filename formats are documented per type below.

## Logs

One log file per flow execution. Records what happened — decisions, observations, outcomes.

### Filename

```
YYYY-MM-DD-HHmm-[highest level]-[flow name].log
```

Examples:
```
2024-10-31-1430-warn-file.log
2024-11-02-0900-info-keep.log
2024-11-05-1015-error-file.log
```

Highest level is the most severe level recorded within the file: `info` < `warn` < `error`.

### Writing logs on a remote backend

When `{admin}` is on a remote backend (e.g. Google Drive), write logs through the backend's API, never through a mount such as `~/gdrive`, writable or not (`refs/admin/safety.md` § Writable mirrors). With rclone:

- **Start the run's log:** `tools/rclone/cfs_drive.py append FRAGMENT REMOTE --create`, or keep the log in the run folder and upload it once with `write LOCAL REMOTE --create`.
- **Add lines:** put them in a local fragment file (ending with a newline) and run `cfs_drive.py append FRAGMENT REMOTE`. It reads the log through the API, appends, writes with a compare-and-swap on the MD5 it read, and re-reads and retries if another writer changed the log meanwhile (up to 10 retries by default, with randomized waits that add up to at most 37.5 s). After a few seconds (`--settle`, default 3) it re-reads once more and appends again if another writer's upload replaced ours. It refuses when the log does not end with a newline or got shorter (signs of truncation): stop and report.
- **Shared daily logs** (one file several agents append to): always `append`; never rewrite the whole file from a local copy. Prefer a per-run log (one writer per file). A shared log has a few-second window per append (from the last check until the upload lands): another agent's append that lands in it can be overwritten. The writer whose line is overwritten sees this only if its own check runs after the overwrite, so `append` re-reads after `--settle` seconds; an overwrite later than that goes unnoticed. Never pass `--settle 0` on a shared log, and re-read the log after a burst of appends when the lines matter.
- **Level rises during the run:** rename the log with `cfs_drive.py moveto` to the new highest level after the last append has returned (an append whose log is renamed before its settle re-read refuses with exit 2).
- Exit codes: `0` the lines are in the log (and still there at the settle re-read). `2` (`REFUSED`) the lines were not appended (truncation sign, bad fragment, missing log without `--create`, duplicate names), except two cases the message names, where our lines were uploaded and are probably in the log, so the tool does not append again (check the log before retrying): the log holds exactly our upload but under a modtime far from ours, so the tool cannot tell whether it is ours; or the log's name is gone at the settle re-read (renamed, moved or trashed right after our upload; with or without `--create`), so look for the lines in the renamed file. `3` (`CONFLICT`) other writers kept changing the log until retries ran out: the lines are **not** in the log; or, with `--create`, two logs of that name now exist and ours is one of them: merge them. On `2` or `3` keep the lines locally and retry or report.

### Line format

```
YYYY-MM-DDTHH:MM:SS [level]: [description]
```

### Levels

| Level | When |
|---|---|
| `info` | Routine operations, decisions made, summaries |
| `warn` | Uncertainties, low confidence decisions, anomalies |
| `error` | Failures, items that couldn't be processed |

### Content guidance

Use judgment about detail level:

- **Uneventful operations** — brief summaries. Unit identified, routed, named, filed. One or two lines per unit.
- **Eventful operations** — full detail. What was found, what was unexpected, what decision was made and why, with paths and references.
- **Batch summary** — close every log with a summary line: units processed, warnings, errors.

### Sensitivity

Logs and todos handle sensitive personal data. They must not become a shadow knowledge base of extracted personal facts.

- **Default to minimal detail.** Record what happened and where, not what was in the document. Log the decision, not the content.
- **Never log extracted personal facts** — names, amounts, account numbers, tax IDs, medical details — unless essential for the actionability of a specific todo.
- **Reference items by path, not by content.** `Archive/Entity/Finance/2024-10-31 - Receipt.pdf` is sufficient. Do not quote or summarize document contents in log entries.
- **Todos should describe the issue and action needed**, not reproduce sensitive source material. "Entity name may be incomplete" is enough — do not include the candidate names.

### Example log

```
2024-10-31T14:30:01 info: Processing data context: 2 items from laptop_a:Downloads
2024-10-31T14:30:05 info: Unit 1/2: eDBV_2024.pdf
2024-10-31T14:30:08 info: Content extracted — customs declaration identified
2024-10-31T14:30:09 warn: Filename was misleading — routing and naming adjusted based on content
2024-10-31T14:30:10 info: Routed to Archive/[entity]/Finance
2024-10-31T14:30:11 info: Named per content and naming conventions
2024-10-31T14:30:12 warn: Entity name may be incomplete — fuller name found in content
2024-10-31T14:30:13 info: Todo created: entity_name_verification
2024-10-31T14:30:14 info: Filed to Archive/J Doe/Finance/2024-10-31 - Customs Declaration.pdf
2024-10-31T14:30:18 info: Unit 2/2: receipt_2024.pdf
2024-10-31T14:30:20 info: Content extracted — purchase receipt, J Doe, 2024-10-15
2024-10-31T14:30:21 info: Routed to Archive/J Doe/Finance, named: 2024-10-15 - Receipt.pdf
2024-10-31T14:30:22 info: Filed. No issues.
2024-10-31T14:30:25 info: Collection evaluation: 2 items in Archive/J Doe/Finance/ — below threshold.
2024-10-31T14:30:26 info: Batch complete. 2 units filed, 2 warnings, 0 errors.
```

## Todos

Separate from logs. Todos are actionable items that need attention — flagged for review, triage, redo, or user feedback.

This document specifies todo *format* (filename, fields, sensitivity rules). For the *procedure* to create, update, close, or cancel a todo outside another running flow, see `flows/admin/todo.md`.

### Filename

```
YYYY-MM-DD-HHmm-[pending|complete]-[descriptive_title].md
```

Examples:
```
2024-10-31-1430-pending-entity_name_incomplete_for_j_doe.md
2024-11-02-0900-pending-possible_misroute_insurance_claim.md
2024-11-05-1015-complete-entity_name_incomplete_for_j_doe.md
```

Status changes are reflected by renaming the file: `pending` → `complete`. On a Drive-backed admin path, rename with `rclone moveto` (or an equivalent Drive API call) after checking that the complete name does not exist yet, never with `mv` on a FUSE mount; then confirm through the API that the complete name has exactly one object and the pending name is gone. See `flows/admin/todo.md` Step 1b.

### Content

Free-form markdown with AI judgment. Always include:

- **Datetime** — when created
- **Source** — which flow and operation created it
- **Description** — what needs attention and why
- **Affected items** — paths to relevant files
- **Suggested next steps** — what to do about it

When it applies, also include, as header lines next to `Created:` and `Source:`:

- **Owner** — who acts on the todo: a person, or an agent by its name. One owner.
- **Waiting on** — who the todo waits on, when that is not the owner.

Update the content as the todo progresses — add resolution notes, decisions made, actions taken. A change of owner or of who it waits on updates those lines.

### Example todo

```markdown
# Entity Name Verification

Created: 2024-10-31T14:30
Source: file flow (flows/storage/file.md)
Owner: user

## Description

Content extraction revealed a fuller entity name than the one used for
the entity folder. Verification needed before renaming.

## Affected Items

- Archive/[entity]/Finance/ (and all items within)

## Suggested Next Steps

1. Review the source item to verify the correct full name
2. Rename entity folder if confirmed
3. Update any references to the old path
```

## When to create a todo

Not every warning needs a todo. Todos are for items that require human judgment or action beyond the current operation:

- Entity name needs verification or correction
- Item may be misrouted but agent isn't confident enough to re-route
- Content extraction failed and item needs re-evaluation
- Duplicate detected but unclear which version to keep
- User feedback needed on a routing or naming decision

Warnings that are fully resolved within the current operation (e.g., adjusted routing based on content extraction) are logged but don't need a todo.
