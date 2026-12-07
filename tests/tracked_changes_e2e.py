"""Real-browser acceptance for tracked-change DOCX review.

Author: Ethan. Upload a redline, see insertions and deletions, review the
original version, and follow a citation to the right paragraph. Localhost only.
"""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_tracked_changes import CAP, dele, docx, ins, run  # noqa: E402

ARTIFACTS = ROOT / "artifacts"
ARTIFACTS.mkdir(exist_ok=True)
RUN = Path(tempfile.mkdtemp(prefix="tracked-changes-e2e-", dir=ARTIFACTS))
NETWORK = RUN / "network.jsonl"
NETWORK.touch()
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    PORT = sock.getsockname()[1]
BASE = f"http://127.0.0.1:{PORT}"


def main():
    env = os.environ.copy()
    env.pop("OPENROUTER_API_KEY", None)
    env.update(CRW_DATA_DIR=str(RUN / "data"), CRW_PORT=str(PORT), CRW_NETWORK_AUDIT=str(NETWORK),
               CRW_PROCESS_REGISTRY=str(RUN / "processes.json"))
    log = (RUN / "server.log").open("w")
    server = subprocess.Popen([sys.executable, "tests/serve_checked.py"], cwd=ROOT, env=env,
                              stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    data = docx(CAP + "<w:p>" + run("Governed by ") + dele("New York") + ins("Delaware") + run(" law.") + "</w:p>")
    try:
        with httpx.Client(base_url=BASE, timeout=30, trust_env=False) as client:
            for _ in range(150):
                try:
                    if client.get("/api/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Local workbench did not start")
            doc = client.post("/api/documents", files={"file": ("redline.docx", data)}).raise_for_status().json()
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True).new_page()
                outside = []
                page.on("request", lambda req: outside.append(req.url) if not req.url.startswith(BASE) else None)
                page.goto(BASE)
                page.locator(".doc-row", has_text="redline.docx").click()
                expect(page.get_by_role("heading", level=2, name="redline.docx")).to_be_visible(timeout=15000)
                page.get_by_role("tab", name="Extracted source").click()
                expect(page.locator("del.tc-del", has_text="New York")).to_be_visible()
                expect(page.locator("ins.tc-ins", has_text="Delaware")).to_be_visible()
                assert "Deleted" in page.locator("del.tc-del").first.inner_text()  # screen-reader label
                page.get_by_label("Review against").select_option("commercial")
                page.get_by_label("Text to analyze").select_option("original")
                page.get_by_role("button", name="Run review", exact=True).click()
                expect(page.get_by_text("Review complete.", exact=True)).to_be_visible(timeout=20000)
                expect(page.get_by_text("Saved review: original")).to_be_visible()
                page.get_by_role("tab", name="Findings").click()
                page.locator(".issue-card", has_text="liability-cap").first.click()
                page.get_by_role("button", name="View in source").first.click()
                highlighted = page.locator(".source-highlight")
                expect(highlighted).to_have_count(1)
                expect(highlighted.locator("code")).to_contain_text("o1")
                expect(highlighted.locator("del.tc-del")).to_contain_text("24")
                page.screenshot(path=RUN / "tracked-review.png", full_page=True)
                with page.expect_download() as download:
                    page.get_by_label("Export review").select_option("json")
                path = RUN / "review.json"
                download.value.save_as(path)
                report = json.loads(path.read_text())
                assert report["text_version"] == "original"
                original = client.get(f"/api/documents/{doc['id']}").json()["tracked_changes"]["views"]["original"]["text"]
                for issue in report["issues"]:
                    anchor = issue["source_anchor"]
                    if anchor:
                        assert original[anchor["start"]:anchor["end"]] == anchor["text"]
                assert client.get(f"/api/documents/{doc['id']}/original").content == data
                assert not outside and NETWORK.read_text() == ""
                browser.close()
        result = {"author": "Ethan", "status": "PASS", "run": str(RUN.relative_to(ROOT)),
                  "checks": ["redline shows insertions and deletions with screen-reader labels",
                             "reviewer chooses original version", "citation highlights the original-version paragraph",
                             "export records the analyzed version with exact anchors", "original bytes unchanged",
                             "no outbound requests"]}
        (RUN / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result))
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=10)
        log.close()


if __name__ == "__main__":
    main()
