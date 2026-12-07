# Handoff — current state

Author: Ethan. Updated December 6, 2026.

## Released

v1.5.1 is the latest release:
https://github.com/Ethant35/clause-review-workbench/releases/tag/v1.5.1
Tag commit 14ee3f6. Merged through PR #11. The Apple Silicon DMG and app are signed,
separately notarized and stapled. Clean-clone acceptance, native bundle checks, the
v1.5.0 native upgrade, public download hashes and a quarantined-install browser
journey passed. Details: evidence/release-1.5.1/release-qualification.json.

## Merged since v1.5.1 (unreleased)

Commercial policy 1.0.2, analysis revision 7 (PR "Rule coverage"). Liability-cap
detection passed a held-out CUAD bar fixed before tuning (115/121 located). Termination
for convenience failed it (60/78) and is withdrawn: not in the shipped policy, WITHDRAWN
for saved policies, and stated as "Not checked" in the UI and exports. Evidence:
evidence/rule-coverage/, docs/legal-evaluation.md. Not yet in a packaged release.

## Limits that still apply

- Review aid only, not legal advice. No independent lawyer has validated the
  app's judgments. The legal-review packet is prepared, not executed.
- Termination for convenience is not checked. Review it manually.
- CUAD counts are clause-detection diagnostics, not legal accuracy. The CUAD test
  split is exposed development data; see docs/legal-evaluation.md.
- DOCX files with tracked changes are rejected. Users must resolve them first.
- Optional AI provider tests stay off. No paid calls have been made.

## In progress

1. Tracked-change DOCX intake (branch codex/tracked-changes-docx): read insertions and deletions, show them distinctly,
   analyze proposed or original text with exact citations.

## Next, not started

- DOCX redline export (tracked-change output for negotiated edits).

## Working notes

- Workspace: /Users/ethantarnarider/Dev/Open source. Untracked " 2" files are
  iCloud duplicates; never stage them. They also make plain `pytest tests`
  collect two stale duplicate tests that fail; clean clones are unaffected.
- Restore with `uv sync --frozen` and `npm --prefix frontend ci && npm --prefix
  frontend run build`. Build the app outside synced folders (/private/tmp).
- Commit and push as you work, on a branch with a PR, with Ethan as author.
- The CUAD archive (SHA256 f8161d18…) is local at
  artifacts/revisions-20261028/cuad-data.zip and is not committed.
