# Changelog

Add notes for the next release under **Unreleased** as you work. `build-and-bump.ps1` turns that heading into the version number and date when you release.

## Unreleased

- Default branch renamed to `main`, matching the other OMG InvenTree plugins; CI now runs on pushes to `main`
- Fixed the GitHub release step in CI: `--latest=auto` isn't a valid `gh release create` option, so the release failed after the tests passed. GitHub now picks the latest release itself (its default).

## 0.1.2 — 2026-11-26

- **Auto Builds panel on sales orders** (orders with assembly lines): what happened to each assembly part the last time the plugin ran - build created (with a link), nothing to build, or skipped with the **full** reason (a notification only has room for 250 characters, so long reasons such as OMG's BOM check were cut off) - plus every build order linked to the order
- **Run again** button on the panel: creates whatever the order still needs once a reason is fixed (only the missing quantity - nothing is duplicated). Needs permission to add build orders; only for issued orders
- Every run is recorded on the sales order (metadata key `salesorderbuilds`): when, what started it (order issued, line changed, or Run again and by whom), and each part's outcome
- API for the panel: `GET /plugin/salesorderbuilds/order/<pk>/` and `POST /plugin/salesorderbuilds/order/<pk>/run/`
- The skipped-lines notification now points to the Auto Builds panel for the full reasons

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
