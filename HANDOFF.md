# Handoff — current state

Author: Ethan. Updated December 7, 2026.

## Released

v1.5.1 is the latest release:
https://github.com/Ethant35/clause-review-workbench/releases/tag/v1.5.1
Tag commit 14ee3f6 (PR #11). The Apple Silicon DMG and app are signed, separately
notarized and stapled. Public download hashes and a quarantined-install browser
journey passed. Details: evidence/release-1.5.1/release-qualification.json.

## Merged on main, not yet released

- **Rule coverage (PR #12).** Commercial policy 1.0.2, analysis revision 7.
  Liability-cap detection passed a held-out CUAD bar fixed before tuning (115/121).
  Termination for convenience failed it (60/78) and is withdrawn. It is not in the
  shipped policy, saved policies get `WITHDRAWN`, and the UI and exports say "Not
  checked". See docs/legal-evaluation.md and evidence/rule-coverage/.
- **Tracked-change DOCX (PR #13).** Redlines are accepted. The source view marks
  insertions and deletions. Each review analyzes the proposed or original version,
  chosen by the reviewer, and citations, exports, comparison and AI use that
  version. Original bytes are unchanged. Cell-level table revisions are still
  rejected. Extraction revision stays 6.

A 1.6.0 packaged release would need the full release process from 1.5.1: build,
notarize, publish and verify the public download.

## Limits that still apply

- Review aid only, not legal advice. No independent lawyer has validated the app's
  judgments. The legal-review packet is prepared, not executed.
- Termination for convenience is not checked. Review it manually.
- CUAD counts are clause-detection diagnostics, not legal accuracy.
- Optional AI provider tests stay off. No paid calls have been made.

## Next, not started

- **DOCX redline export.** Write reviewer edits back as Word tracked changes. Build
  on `parsing._tracked_paragraph` and the `tracked_changes.paragraphs` redline.
  Never modify the stored original; write a new file.

## Working notes

- Workspace: /Users/ethantarnarider/Dev/Open source. Untracked " 2" files are iCloud
  duplicates; never stage them. They make plain `pytest tests` collect stale tests
  that fail, and make the local floor guard report them. Clean clones are unaffected.
- Restore with `uv sync --frozen` and `npm --prefix frontend ci && npm --prefix
  frontend run build`. Build the app outside synced folders (/private/tmp).
- Qualification: `scripts/clean_acceptance.sh`, then revision_e2e,
  review_context_e2e and usability_frontend.
- Commit and push as you work, on a branch with a PR, with Ethan as author.
- The CUAD archive (SHA256 f8161d18…) is local at
  artifacts/revisions-20261028/cuad-data.zip and is not committed.
