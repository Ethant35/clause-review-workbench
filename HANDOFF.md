# Handoff — current state

Author: Ethan. Updated December 6, 2026.

## Released

v1.5.1 is the latest release:
https://github.com/Ethant35/clause-review-workbench/releases/tag/v1.5.1
Tag commit 14ee3f6. Merged through PR #11. The Apple Silicon DMG and app are signed,
separately notarized and stapled. Clean-clone acceptance, native bundle checks, the
v1.5.0 native upgrade, public download hashes and a quarantined-install browser
journey passed. Details: evidence/release-1.5.1/release-qualification.json.

## Limits that still apply

- Review aid only, not legal advice. No independent lawyer has validated the
  app's judgments. The legal-review packet is prepared, not executed.
- CUAD counts are clause-detection diagnostics, not legal accuracy. The CUAD test
  split is exposed development data; see docs/legal-evaluation.md.
- DOCX files with tracked changes are rejected. Users must resolve them first.
- Optional AI provider tests stay off. No paid calls have been made.

## In progress

1. Weak rules (branch codex/rule-coverage): liability-cap and termination for
   convenience. Tune on a pre-registered CUAD development split, then decide on a
   fresh held-out split (evaluation/cuad-split-v1.json). Withdraw a rule that
   misses the bar.
2. Tracked-change DOCX intake: read insertions and deletions, show them distinctly,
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
