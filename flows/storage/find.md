# Find

Retrieve items from the CFS storage layer.

## Scope

Handles retrieval by specific query, by category/criteria, or by exploratory browsing. Read-only — find never modifies the storage layer.

## Prerequisites

- Read `config.yaml` for storage layer addresses and backend declarations. See `refs/admin/addressing.md` for the grammar and `refs/admin/safety.md` § Backend dispatch for how to operate on each — note that a remote backend's mirror, where declared, may lag the authoritative source.

## Input

- A query from the user: a specific item description, a category or criteria to filter by, or a browsing goal.

## Output

- Located item(s) with their full path(s) and relevant context.
- Execution log in `{admin}/storage/logs/` when the user asked for the find by name (`refs/admin/logging.md`).

## Instructions

- Narrow with `refs/storage/routing.md` read in reverse: a known entity leads to its folder, and a known domain or category narrows further. An entity's folder name can differ from how the user refers to it (`refs/storage/entities.md`).
- Inspect every configured location for the class, the default and the additional ones (`refs/storage/routing.md` § Multi-location awareness).
- When an item is not where it should be, look in sibling domains, in other entities and by content keywords before reporting that it was not found.
- Return each item with its full path. Group a long result and let the user drill down.

## References

| Document | When to consult |
|---|---|
| `refs/admin/safety.md` | Operational safety rules |
| `refs/storage/routing.md` | Storage structure, for narrowing |
| `refs/storage/entities.md` | Entity identification |
| `refs/admin/logging.md` | Logging |
| `config.yaml` | Prerequisites — storage addresses and backends |
