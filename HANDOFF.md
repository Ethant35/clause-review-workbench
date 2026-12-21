# Handoff — current state

Author: Ethan. Updated December 21, 2026.

## Released

v1.5.1 is the latest release (tag commit 14ee3f6, PR #11):
https://github.com/Ethant35/clause-review-workbench/releases/tag/v1.5.1

## Merged on main, not yet released

- **Rule coverage (PR #12).** Commercial policy 1.0.2, analysis revision 7. Liability
  caps passed a held-out CUAD bar (115/121). Termination for convenience failed
  (60/78) and is withdrawn. See docs/legal-evaluation.md.
- **Tracked-change DOCX (PR #13, #15).** Each review analyzes the proposed or the
  original version. Inserted, deleted, merged and split table cells now resolve in
  both. A tracked merge that hides text inside a merged cell is rejected.
- **Redline export (PR #14).** Reviewer-written edits become tracked changes and
  findings become comments in a new DOCX. The stored original is never written. Each
  file must pass a read-back check before download. Code: `redline.py`.

A packaged release needs the full build, notarize, publish and verify process.

## Last qualification: main at b6ff761, December 21, 2026

`scripts/clean_acceptance.sh` passed: 224 Python tests + 10 subtests, adversarial
90/90, interactions 98/98, frontend readiness 14/14, zoom 9/9, tracked-change and
redline browser tests, upgrades from v1.0.0, v1.0.1 and v1.1.0, and load. revision_e2e,
review_context_e2e and usability_frontend passed.

## Deferred checks

- Open a redline export in Microsoft Word; accept all, then reject all. **Unverified.**
- Upload a file that Word itself saved with tracked cell changes. Fixtures are
  hand-built XML.
- Optional paid AI provider tests. No paid calls have been made.

## Open decision

- `npm audit` reports vite 6.4.5 (critical, network-exposed dev server) and semver
  6.3.1 (moderate). Both are build-only; the dev server binds to 127.0.0.1 and runtime
  dependencies report 0. The main checkout has uncommitted edits of unknown origin
  (Dec 14) that move vite to 6.4.6. Ethan decides whether to commit them.

## Limits

- Review aid only, not legal advice. No independent lawyer has validated the app.
- Termination for convenience is not checked. Review it manually.
- Redline: new clauses go at the end of the document. Signed files are refused.

## Working notes

- Workspace: /Users/ethantarnarider/Dev/Open source. Never stage or delete the
  untracked " 2" iCloud duplicates. They break local pytest and the floor guard;
  clean clones are unaffected.
- Restore with `uv sync --frozen`, `npm --prefix frontend ci` and `npm --prefix
  frontend run build`. Build the app outside synced folders.
- One branch and PR per item, Ethan as author, rebase merge.
- The CUAD archive is local at artifacts/revisions-20261028/cuad-data.zip.
