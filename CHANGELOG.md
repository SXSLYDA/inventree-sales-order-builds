# Changelog

All notable changes to this project. Add new entries under **Unreleased**; `bump-my-version` turns that heading into the release heading.

## Unreleased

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
