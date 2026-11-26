# Changelog

All notable changes to this project. Add new entries under **Unreleased**; `bump-my-version` turns that heading into the release heading.

## Unreleased

## 0.1.1 — 2026-11-26

- **Fix: the skipped-lines notification wasn't saved when a reason was long.** InvenTree keeps a notification's message in 250 characters; a longer one (e.g. a ValidationMixin plugin's reason such as OMG's BOM check) failed with `value too long for type character varying(250)`, so nobody was told. The message now names every skipped part first, then as much of the reasons as fits, ending with "…"; the full reasons are in the log.

## v0.1.0 - 2026-11-25

First release.

- Create build orders for assembly lines when a sales order is issued, linked to the order
- Lines for the same part are combined into one build
- Idempotent: only uncovered quantity gets a build; builds are never cancelled or reduced
- Skip assemblies with an unvalidated or changed BOM, inactive parts, and (optionally) unlocked parts
- Full (build to order) and Shortfall (use free stock first) quantity modes
- Follow line additions and quantity increases on issued orders
- Optional: issue new builds straight away (cascades into the built-in Auto Create Builds plugin)
- Optional: auto-allocate available component stock
- Configurable build title
- Notify the order's creator and responsible owner about skipped lines, including rejections from ValidationMixin plugins
