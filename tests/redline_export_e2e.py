"""Real-browser acceptance for DOCX redline export.

Author: Ethan. Write an edit and a new clause, download the redline, and read it
back in the app. Localhost only.
"""
import json
import os
import re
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
from tests.test_tracked_changes import docx, run

ARTIFACTS = ROOT / "artifacts"
ARTIFACTS.mkdir(exist_ok=True)
RUN = Path(tempfile.mkdtemp(prefix="redline-export-e2e-", dir=ARTIFACTS))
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
    old = "Each party's aggregate liability will not exceed the fees paid in the preceding 24 months."
    new = old.replace("24", "12")
    data = docx("<w:p>" + run(old) + "</w:p><w:p>" + run("Governed by Delaware law.") + "</w:p>")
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
            doc = client.post("/api/documents", files={"file": ("contract.docx", data)}).raise_for_status().json()
            plain = client.post("/api/documents", files={"file": ("plain.txt", b"Governed by Delaware law.")}).raise_for_status().json()
            for item in (doc, plain):
                client.post(f"/api/documents/{item['id']}/reviews", json={"playbook_id": "commercial"}).raise_for_status()
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True).new_page()
                outside = []
                page.on("request", lambda req: outside.append(req.url) if not req.url.startswith(BASE) else None)
                page.goto(BASE)
                page.locator(".doc-row", has_text="plain.txt").click()
                expect(page.get_by_role("heading", level=2, name="plain.txt")).to_be_visible(timeout=15000)
                expect(page.locator(".issue-card").first).to_be_visible()
                expect(page.get_by_label("Proposed edit")).to_have_count(0)
                expect(page.locator("#export-select option[value=redline]")).to_have_count(0)

                page.locator(".doc-row", has_text="contract.docx").click()
                expect(page.get_by_role("heading", level=2, name="contract.docx")).to_be_visible(timeout=15000)
                page.locator(".issue-card", has_text="liability-cap").first.click()
                page.get_by_role("button", name="Start from quoted text").click()
                box = page.get_by_label("Proposed edit")
                expect(box).to_have_value(old)
                box.fill(new)
                page.get_by_role("button", name="Save edit").click()
                expect(page.get_by_text("Reviewer update saved locally.")).to_be_visible()
                expect(page.get_by_role("button", name="Remove edit")).to_be_visible()
                page.locator(".issue-card", has_text="audit-rights").first.click()
                page.get_by_label("Proposed edit").fill("Either party may audit once per year.")
                page.get_by_role("button", name="Save edit").click()
                expect(page.get_by_role("button", name="Remove edit")).to_be_visible()
                page.reload()
                page.locator(".doc-row", has_text="contract.docx").click()
                page.locator(".issue-card", has_text="liability-cap").first.click()
                expect(page.get_by_label("Proposed edit")).to_have_value(new)

                page.get_by_label("Export review").select_option("redline")
                panel = page.get_by_role("region", name="Redline export")
                expect(panel).to_contain_text("2 proposed edits become tracked changes")
                expect(panel).to_contain_text("reviewer notes are left out")
                panel.get_by_label("Name on tracked changes").fill("Jordan Lee")
                page.screenshot(path=RUN / "redline-panel.png", full_page=True)
                with page.expect_download() as download:
                    panel.get_by_role("button", name="Download redline").click()
                path = RUN / "redline.docx"
                download.value.save_as(path)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(panel.get_by_role("button", name="Download redline")).to_be_visible()
                page.set_viewport_size({"width": 1440, "height": 1000})

                # A refused export explains itself and downloads nothing.
                page.route("**/export?format=redline*", lambda route: route.fulfill(status=422, json={"detail": "Two edits conflict."}))
                panel.get_by_role("button", name="Download redline").click()
                expect(page.get_by_text("Two edits conflict.")).to_be_visible()
                page.unroute("**/export?format=redline*")

                # Read the exported file back through the normal upload.
                page.locator("input[type=file]").first.set_input_files(path)
                expect(page.get_by_role("heading", level=2, name="redline.docx")).to_be_visible(timeout=15000)
                page.get_by_role("tab", name="Extracted source").click()
                expect(page.locator("del.tc-del", has_text="24")).to_be_visible()
                expect(page.locator("ins.tc-ins", has_text="12")).to_have_attribute("title", re.compile("Jordan Lee"))
                expect(page.locator("ins.tc-ins", has_text="Either party may audit once per year.")).to_be_visible()
                assert client.get(f"/api/documents/{doc['id']}/original").content == data
                assert not outside and NETWORK.read_text() == ""
                browser.close()
        result = {"author": "Ethan", "status": "PASS", "run": str(RUN.relative_to(ROOT)),
                  "checks": ["edit starts from the quoted text and persists after reload", "new clause for an absence finding",
                             "panel states contents and named author", "narrow layout has no overflow",
                             "refused export shows its reason", "exported redline reads back with exact changes",
                             "text documents offer no redline", "original bytes unchanged", "no outbound requests"]}
        (RUN / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result))
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=10)
        log.close()


if __name__ == "__main__":
    main()
