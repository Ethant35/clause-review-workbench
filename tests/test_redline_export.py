"""DOCX redline export: tracked changes, comments and preserved originals. Author: Ethan."""
from io import BytesIO
import hashlib
from zipfile import ZipFile

import pytest
from docx import Document
from docx.shared import RGBColor
from hypothesis import given, settings, strategies as st
from lxml import etree

from backend.workbench import redline
from backend.workbench.parsing import document_view, extract
from backend.workbench.redline import RedlineError, build_redline, edit_operations
from tests.test_tracked_changes import cell, dele, docx, ins, mark, run, table

NS = redline.NS


def issue(document, block=None, **fields):
    anchor = next(b for b in document["blocks"] if b["id"] == block) if block else None
    return {"id": f"i-{block}-{len(fields)}", "rule_id": "liability-cap", "severity": "high", "category": "Limitation of liability",
            "observed_language": anchor and anchor["text"], "absence": anchor is None, "source_anchor": anchor,
            "explanation": "Check this passage.", "preferred_position": "INTERNAL POSITION", "negotiating_response": "Please revise.",
            "status": "unresolved", "notes": "INTERNAL NOTE", "confidence": "OBJECTIVE", "origin": "deterministic", **fields}


def review(issues, version=None):
    result = {"id": "r", "playbook_name": "Commercial contracts", "playbook_snapshot": {"name": "Commercial contracts", "rules": []},
              "issues": issues, "checks": [], "ai_status": "NOT_REQUESTED", "review_revision": 7, "extraction_revision": 6}
    return {**result, "text_version": version} if version else result


def views(data):
    document = extract(data)
    tracked = document.get("tracked_changes")
    original = tracked["views"]["original"]["blocks"] if tracked else document["blocks"]
    return [b["text"] for b in document["blocks"]], [b["text"] for b in original]


def part(data, name="word/document.xml"):
    with ZipFile(BytesIO(data)) as z:
        return etree.fromstring(z.read(name))


def words(data):
    return "".join(part(data, "word/comments.xml").itertext())


def test_edit_marks_only_changed_words_and_keeps_run_formatting():
    source = Document()
    source.core_properties.author = "Original Drafter"
    p = source.add_paragraph("Liability is limited to ")
    bold = p.add_run("twelve months"); bold.bold = True; bold.font.color.rgb = RGBColor(200, 0, 0)
    p.add_run(" of fees.")
    source.add_paragraph("Untouched.", style="Intense Quote")
    out = BytesIO(); source.save(out); data = out.getvalue()
    before = hashlib.sha256(data).hexdigest()
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="Liability is limited to six months of fees.")]), document, data, "Jordan Lee")
    assert hashlib.sha256(data).hexdigest() == before and result != data
    assert views(result) == (["Liability is limited to six months of fees.", "Untouched."], ["Liability is limited to twelve months of fees.", "Untouched."])
    xml = part(result)
    [deleted], [inserted] = xml.findall(f".//{NS}del"), xml.findall(f".//{NS}ins")
    assert "".join(deleted.itertext()) == "twelve" and "".join(inserted.itertext()) == "six"
    for change in (deleted, inserted):
        assert change.get(NS + "author") == "Jordan Lee" and change.get(NS + "date").endswith("Z")
        assert change.find(f"{NS}r/{NS}rPr/{NS}b") is not None
        assert change.find(f"{NS}r/{NS}rPr/{NS}color").get(NS + "val") == "C80000"
    # Everything except the changed parts is copied byte for byte.
    changed = {"word/document.xml", "word/comments.xml", "word/_rels/document.xml.rels", "[Content_Types].xml", "docProps/core.xml"}
    with ZipFile(BytesIO(data)) as a, ZipFile(BytesIO(result)) as b:
        assert set(b.namelist()) - set(a.namelist()) <= changed
        assert all(a.read(n) == b.read(n) for n in a.namelist() if n not in changed)
        assert not a.testzip() and not b.testzip()
    opened = Document(BytesIO(result))
    assert opened.core_properties.author == "Original Drafter" and opened.core_properties.last_modified_by == "Jordan Lee"
    assert opened.paragraphs[1].style.name == "Intense Quote"


def test_comments_carry_findings_but_not_notes_positions_or_dismissed_items():
    data = docx("<w:p>" + run("Cap clause.") + "</w:p><w:p>" + run("Other clause.") + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, "b1", status="accepted"),
                                   issue(document, "b2", status="rejected", category="Dismissed topic", proposed_text="Never exported."),
                                   issue(document, category="Audit rights"),
                                   issue(document, "b2", category="Data terms", origin="ai")]), document, data)
    text = words(result)
    assert "Confirmed by reviewer" in text and "not legal advice" in text and "located for: Audit rights" in text
    assert "AI-assisted finding" in text and "Not checked: Termination for convenience" in text
    assert not any(hidden in text for hidden in ("INTERNAL", "Dismissed topic", "Never exported"))
    assert views(result) == (["Cap clause.", "Other clause."],) * 2
    comments = part(result, "word/comments.xml").findall(NS + "comment")
    assert len(comments) == 3 and {c.get(NS + "author") for c in comments} == {"Ethan"}
    ids = {c.get(NS + "id") for c in comments}
    for tag in ("commentRangeStart", "commentRangeEnd", "commentReference"):
        assert {e.get(NS + "id") for e in part(result).iter(NS + tag)} == ids


def test_no_ai_tool_is_named_as_author_anywhere():
    data = docx("<w:p>" + run("Old words.") + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, "b1", origin="ai", proposed_text="New words.")]), document, data)
    names = {v for n in ("word/document.xml", "word/comments.xml") for e in part(result, n).iter() for k, v in e.attrib.items() if k.endswith(("author", "initials"))}
    assert names == {"Ethan", "E"}


def test_edits_layer_over_another_authors_changes():
    data = docx("<w:p>" + run("Fees paid in the ") + dele("24") + ins("12 whole") + run(" months.") + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="Fees paid in the 12 prior whole calendar months.")], "proposed"), document, data)
    assert views(result) == (["Fees paid in the 12 prior whole calendar months."], ["Fees paid in the 24 months."])
    # The other author's insertion is split, so new words never carry their name.
    owners = {"".join(e.itertext()): e.get(NS + "author") for e in part(result).iter(NS + "ins")}
    assert owners["12 "] == owners["whole"] == "Counsel A"
    assert {v for k, v in owners.items() if k not in {"12 ", "whole"}} == {"Ethan"}
    assert not [e for e in part(result).iter(NS + "ins") if e.getparent().tag == NS + "ins"]


def test_deleting_inside_another_authors_insertion_and_move():
    move = '<w:moveTo w:id="7" w:author="C" w:date="2026-11-04T00:00:00Z">' + run("moved words here") + "</w:moveTo>"
    data = docx("<w:p>" + run("Keep ") + ins("added text ") + move + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="Keep text moved here")], "proposed"), document, data)
    assert views(result) == (["Keep text moved here"], ["Keep "])


def test_edits_inside_inserted_and_neighboring_cells():
    data = docx(table(cell("Old", mark("cellDel")) + cell("New cap", mark("cellIns")) + cell("Term")))
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="New limit"), issue(document, "b2", proposed_text="Term end")], "proposed"), document, data)
    assert views(result) == (["New limit", "Term end"], ["Old", "Term"])
    before, after = part(data), part(result)
    assert [len(x.findall(f".//{NS}{t}")) for x in (before, after) for t in ("cellIns", "cellDel")] == [1, 1, 1, 1]
    original = document_view(document, "original")
    with pytest.raises(RedlineError, match="already has tracked changes"):
        build_redline(review([issue(original, "o1", proposed_text="Older")], "original"), original, data)


def test_original_version_edits_only_where_nothing_is_tracked():
    data = docx("<w:p>" + run("Clean clause.") + "</w:p><w:p>" + run("Law of ") + dele("Oregon") + ins("Texas") + "</w:p>")
    document = document_view(extract(data), "original")
    result = build_redline(review([issue(document, "o1", proposed_text="Clear clause."), issue(document, "o2")], "original"), document, data)
    assert views(result) == (["Clear clause.", "Law of Texas"], ["Clean clause.", "Law of Oregon"])
    with pytest.raises(RedlineError, match="already has tracked changes"):
        build_redline(review([issue(document, "o2", proposed_text="Law of Idaho")], "original"), document, data)


def test_new_clause_is_added_at_the_end_and_rejects_cleanly():
    data = docx("<w:p>" + run("First.") + '</w:p><w:p><w:pPr><w:jc w:val="both"/></w:pPr>' + run("Last.") + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, proposed_text="Audit.\nEither party may audit.\n\nOnce per year.")]), document, data)
    assert views(result) == (["First.", "Last.", "Audit.", "Either party may audit.", "Once per year."], ["First.", "Last."])
    paragraphs = part(result).findall(f".//{NS}p")
    marks = [p.find(f"{NS}pPr/{NS}rPr/{NS}ins") is not None for p in paragraphs]
    assert marks == [False, True, True, True, False]  # reject merges back into "Last."
    assert all(p.find(f"{NS}pPr/{NS}jc") is not None for p in paragraphs[1:])
    assert part(result).find(f"{NS}body")[-1].tag == NS + "sectPr"


def test_existing_comments_and_annotation_ids_do_not_collide():
    source = Document()
    p = source.add_paragraph("Reviewed clause.")
    source.add_comment(p.runs, text="Earlier comment", author="Pat", initials="P")
    out = BytesIO(); source.save(out); data = out.getvalue()
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="Revised clause.")]), document, data)
    comments = part(result, "word/comments.xml").findall(NS + "comment")
    assert "Earlier comment" in words(result) and comments[0].get(NS + "author") == "Pat"
    ids = [c.get(NS + "id") for c in comments] + [e.get(NS + "id") for t in ("ins", "del") for e in part(result).iter(NS + t)]
    assert len(ids) == len(set(ids))


def test_breaks_links_and_table_cells_survive_edits():
    body = ('<w:p><w:r><w:t>Pay on</w:t><w:br w:type="page"/><w:t xml:space="preserve"> time</w:t><w:tab/><w:t>now</w:t></w:r></w:p>'
            '<w:p>' + run("See ") + '<w:hyperlink w:anchor="x">' + run("Section one") + "</w:hyperlink></w:p>"
            "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid><w:tr><w:tc><w:p>" + run("Cell value") + "</w:p></w:tc></w:tr></w:tbl><w:p/>")
    data = docx(body)
    document = extract(data)
    edits = {"b1": "Pay at once\nthen\tnow", "b2": "See Section two", "b3": "Cell amount"}
    result = build_redline(review([issue(document, b, proposed_text=t) for b, t in edits.items()]), document, data)
    assert views(result) == (list(edits.values()), [b["text"] for b in document["blocks"]])
    [page] = [e for e in part(result).iter(NS + "br") if e.get(NS + "type") == "page"]
    assert not [a for a in page.iterancestors() if a.tag == NS + "del"]
    assert part(result).find(f".//{NS}hyperlink/{NS}ins") is not None


@pytest.mark.parametrize("change, message", [
    (lambda d: [issue(d, "b1", proposed_text="A"), issue(d, "b1", proposed_text="B")], "different edits"),
    (lambda d: [issue(d, "b1", source_anchor={**d["blocks"][0], "text": "Stale quote"})], "could not be matched"),
    (lambda d: [issue(d, "b1", source_anchor={**d["blocks"][0], "location": "Paragraph 99"})], "could not be matched"),
    (lambda d: [issue(d, "b1", status="rejected")], "nothing to export"),
])
def test_unfaithful_exports_are_refused(change, message):
    data = docx("<w:p>" + run("Clause.") + "</w:p>")
    document = extract(data)
    with pytest.raises(RedlineError, match=message):
        build_redline(review(change(document)), document, data)


def test_same_edit_on_two_findings_is_applied_once():
    data = docx("<w:p>" + run("Clause one.") + "</w:p>")
    document = extract(data)
    result = build_redline(review([issue(document, "b1", proposed_text="Clause two."), issue(document, "b1", proposed_text="Clause two.", x=1)]), document, data)
    assert views(result)[0] == ["Clause two."] and len(part(result).findall(f".//{NS}ins")) == 1


def test_signed_and_non_docx_originals_are_refused():
    data = docx("<w:p>" + run("Clause.") + "</w:p>")
    document = extract(data)
    signed = BytesIO(data)
    with ZipFile(signed, "a") as z:
        z.writestr("_xmlsignatures/sig1.xml", "<Signature/>")
    with pytest.raises(RedlineError, match="digitally signed"):
        build_redline(review([issue(document, "b1")]), document, signed.getvalue())
    text = extract(b"Clause.")
    with pytest.raises(RedlineError, match="needs a DOCX"):
        build_redline(review([issue(text, "b1")]), text, b"Clause.")


def test_read_back_check_blocks_a_wrong_result(monkeypatch):
    data = docx("<w:p>" + run("Clause one.") + "</w:p>")
    document = extract(data)
    monkeypatch.setattr(redline, "_apply_edit", lambda *a: None)
    with pytest.raises(RedlineError, match="did not reproduce"):
        build_redline(review([issue(document, "b1", proposed_text="Clause two.")]), document, data)


TEXT = st.text(alphabet="ab c.$<&\t\n-é漢", min_size=1, max_size=30).filter(lambda s: s.strip())


@settings(max_examples=150, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(["equal", "insert", "delete"]), TEXT), min_size=1, max_size=5), TEXT)
def test_any_edit_over_any_tracked_paragraph_round_trips(segments, proposed):
    from xml.sax.saxutils import escape
    def xml(kind, text):
        body = "".join("<w:tab/>" if c == "\t" else "<w:br/>" if c == "\n" else
                       f'<w:{"delText" if kind == "delete" else "t"} xml:space="preserve">{escape(c)}</w:{"delText" if kind == "delete" else "t"}>' for c in text)
        inner = f"<w:r>{body}</w:r>"
        tag = {"insert": "ins", "delete": "del"}.get(kind)
        return f'<w:{tag} w:id="1" w:author="A">{inner}</w:{tag}>' if tag else inner
    data = docx("<w:p>" + "".join(xml(k, t) for k, t in segments) + "</w:p><w:p>" + run("Tail.") + "</w:p>", slim=True)
    document = extract(data)
    if document["blocks"][0]["location"] != "Paragraph 1":
        return
    before = views(data)
    version = "proposed" if document.get("tracked_changes") else None
    result = build_redline(review([issue(document, "b1", proposed_text=proposed)], version), document, data)
    assert views(result) == ([proposed, *before[0][1:]], before[1])
    # Word shows a plain w:t inside w:del as live text, and extract() cannot see that mistake.
    assert not part(result).findall(f".//{NS}del//{NS}t")


@settings(max_examples=200, deadline=None)
@given(TEXT, TEXT)
def test_edit_operations_rebuild_the_new_text(old, new):
    out, at = "", 0
    for start, end, inserted in edit_operations(old, new):
        assert start >= at
        out, at = out + old[at:start] + inserted, end
    assert out + old[at:] == new


def test_large_rewrite_stays_bounded():
    old, new = "alpha beta " * 3000, "gamma delta " * 1600
    assert edit_operations(old, new)


def test_api_saves_edits_and_exports_without_touching_the_original(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.workbench import store
    from backend.workbench.main import app
    monkeypatch.setattr(store, "DATA", tmp_path); monkeypatch.setattr(store, "RETENTION_DAYS", 0)
    data = docx("<w:p>" + run("Each party's aggregate liability will not exceed the fees paid in the preceding 24 months.") + "</w:p>")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        doc = client.post("/api/documents", files={"file": ("cap.docx", data)}).json()
        saved = client.post(f"/api/documents/{doc['id']}/reviews", json={"playbook_id": "commercial"}).json()
        cap = next(i for i in saved["issues"] if i["rule_id"] == "liability-cap")
        url = f"/api/reviews/{saved['id']}/issues/{cap['id']}"
        new = cap["source_anchor"]["text"].replace("24", "12")
        assert client.patch(url, json={"proposed_text": new}).json()["proposed_text"] == new
        assert client.patch(url, json={"notes": "kept"}).json()["proposed_text"] == new
        assert client.patch(url, json={"proposed_text": "bad \u0001"}).status_code == 422
        response = client.get(f"/api/reviews/{saved['id']}/export", params={"format": "redline", "author": "Jordan Lee"})
        assert response.status_code == 200 and response.headers["content-disposition"].endswith('.docx"')
        assert views(response.content) == ([new], [cap["source_anchor"]["text"]])
        assert client.get(f"/api/reviews/{saved['id']}/export", params={"format": "redline", "author": " "}).status_code == 422
        assert client.get(f"/api/documents/{doc['id']}/original").content == data
        assert (tmp_path / "sources" / doc["id"]).read_bytes() == data
        assert "Reviewer proposed edit:** " + new[:4] in client.get(f"/api/reviews/{saved['id']}/export?format=markdown").text
        assert client.patch(url, json={"proposed_text": "  "}).json()["proposed_text"] == ""
        plain = client.post("/api/documents", files={"file": ("a.txt", b"Governed by Delaware law.")}).json()
        other = client.post(f"/api/documents/{plain['id']}/reviews", json={"playbook_id": "commercial"}).json()
        assert client.get(f"/api/reviews/{other['id']}/export?format=redline").status_code == 422
