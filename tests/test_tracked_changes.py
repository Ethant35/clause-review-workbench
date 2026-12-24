"""Tracked-change DOCX intake: two exact text views and a redline. Author: Ethan."""
from io import BytesIO
import hashlib
import re
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
import yaml
from docx import Document
from lxml import etree

from backend.workbench.engine import analyze, validate_evidence
from backend.workbench.models import Playbook
from backend.workbench.parsing import ParseError, document_view, extract

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
ROOT = __import__("pathlib").Path(__file__).parents[1]


def docx(body, slim=False):
    """A real python-docx package whose body is replaced by the given XML.

    slim=True keeps only the default styles. The stock template has about 18,000 style
    elements, and extract() parses them again for every document. Use it for generated cases.
    """
    base = BytesIO()
    Document().save(base)
    out = BytesIO()
    with ZipFile(base) as src, ZipFile(out, "w", ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                xml = data.decode()
                sect = re.search(r"<w:sectPr.*</w:sectPr>", xml, re.S).group(0)
                xml = re.sub(r"<w:body>.*</w:body>", f"<w:body>{body}{sect}</w:body>", xml, flags=re.S)
                data = xml.encode()
            elif slim and item.filename in ("word/styles.xml", "word/stylesWithEffects.xml"):
                styles = etree.fromstring(data)
                for style in styles.xpath("w:latentStyles | w:style[not(@w:default='1')]", namespaces=styles.nsmap):
                    styles.remove(style)
                data = etree.tostring(styles)
            dst.writestr(item, data)
    return out.getvalue()


def run(text):
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def ins(text, author="Counsel A"):
    return f'<w:ins w:id="1" w:author="{author}" w:date="2026-11-01T00:00:00Z">{run(text)}</w:ins>'


def dele(text, author="Counsel B"):
    return (f'<w:del w:id="2" w:author="{author}" w:date="2026-11-02T00:00:00Z">'
            f'<w:r><w:delText xml:space="preserve">{text}</w:delText></w:r></w:del>')


CAP = ("<w:p>" + run("Each party's aggregate liability will not exceed the fees paid in the preceding ")
       + dele("24") + ins("12") + run(" months.") + "</w:p>")


def test_versions_are_exact_and_original_bytes_are_unchanged():
    data = docx(CAP + "<w:p>" + run("Governed by ") + dele("New York") + ins("Delaware") + run(" law.") + "</w:p>")
    before = hashlib.sha256(data).hexdigest()
    document = extract(data)
    assert hashlib.sha256(data).hexdigest() == before
    proposed = document_view(document, "proposed")
    original = document_view(document, "original")
    assert "preceding 12 months" in proposed["text"] and "24" not in proposed["text"]
    assert "preceding 24 months" in original["text"] and "12 months" not in original["text"]
    assert "Governed by Delaware law." in proposed["text"]
    assert "Governed by New York law." in original["text"]
    for view in (proposed, original):
        for block in view["blocks"]:
            assert view["text"][block["start"]:block["end"]] == block["text"]
    assert {b["id"][0] for b in original["blocks"]} == {"o"}
    assert {b["id"][0] for b in proposed["blocks"]} == {"b"}
    tracked = document["tracked_changes"]
    assert tracked["insertions"] == 2 and tracked["deletions"] == 2
    kinds = [s["kind"] for s in tracked["paragraphs"][0]["segments"]]
    assert kinds == ["equal", "delete", "insert", "equal"]
    assert tracked["paragraphs"][0]["segments"][2]["author"] == "Counsel A"
    assert any("tracked changes" in w for w in document["warnings"])


def test_citations_point_to_the_analyzed_version():
    document = extract(docx(CAP))
    policy = Playbook.model_validate(yaml.safe_load((ROOT / "playbooks/commercial.yaml").read_text()))
    for version, months in (("proposed", 12), ("original", 24)):
        view = document_view(document, version)
        issues, checks = analyze(view, policy)
        assert all(validate_evidence(i, view) for i in issues)
        cap = next(c for c in checks if c["rule_id"] == "liability-cap")
        assert cap["properties"]["period_months"] == months
        # Anchors from one version never validate against the other.
        other = document_view(document, "original" if version == "proposed" else "proposed")
        anchored = [i for i in issues if i["source_anchor"]]
        assert all(not validate_evidence(i, other) for i in anchored)


def test_paragraph_mark_and_whole_paragraph_revisions():
    body = ('<w:p><w:pPr><w:rPr><w:del w:id="3" w:author="B" w:date="2026-11-03T00:00:00Z"/></w:rPr></w:pPr>'
            + run("First part") + "</w:p><w:p>" + run(" joined in proposed.") + "</w:p>"
            + "<w:p>" + ins("A wholly new clause.") + "</w:p>"
            + "<w:p>" + dele("A removed clause.") + "</w:p>")
    document = extract(docx(body))
    proposed = [b["text"] for b in document_view(document, "proposed")["blocks"]]
    original = [b["text"] for b in document_view(document, "original")["blocks"]]
    assert proposed == ["First part joined in proposed.", "A wholly new clause."]
    assert original == ["First part", " joined in proposed.", "A removed clause."]
    redline = document["tracked_changes"]["paragraphs"]
    assert redline[0]["proposed_block"] == redline[1]["proposed_block"] == "b1"
    assert redline[2]["original_block"] is None and redline[3]["proposed_block"] is None


def test_moves_and_inserted_then_deleted_text():
    body = ("<w:p>" + run("Keep ")
            + '<w:moveFrom w:id="4" w:author="C" w:date="2026-11-04T00:00:00Z">' + run("moved words") + "</w:moveFrom>"
            + '<w:ins w:id="5" w:author="D" w:date="2026-11-05T00:00:00Z"><w:del w:id="6" w:author="E" w:date="2026-11-06T00:00:00Z">'
            + '<w:r><w:delText>gone</w:delText></w:r></w:del></w:ins></w:p>'
            + "<w:p>" + '<w:moveTo w:id="7" w:author="C" w:date="2026-11-04T00:00:00Z">' + run("moved words") + "</w:moveTo></w:p>")
    document = extract(docx(body))
    assert document_view(document, "proposed")["text"] == "Keep \n\nmoved words"
    assert document_view(document, "original")["text"] == "Keep moved words"
    segments = document["tracked_changes"]["paragraphs"][0]["segments"]
    assert {"kind": "inserted_then_deleted"}.items() <= segments[-1].items()
    assert document["tracked_changes"]["moves"] == 1


def test_inserted_and_deleted_table_rows():
    def row(text, mark=""):
        return f"<w:tr><w:trPr>{mark}</w:trPr><w:tc><w:p>{run(text)}</w:p></w:tc></w:tr>"
    body = ("<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/></w:tblGrid>" + row("Kept row")
            + row("New row", '<w:ins w:id="8" w:author="F" w:date="2026-11-07T00:00:00Z"/>')
            + row("Old row", '<w:del w:id="9" w:author="G" w:date="2026-11-08T00:00:00Z"/>') + "</w:tbl>")
    document = extract(docx(body))
    assert [b["text"] for b in document_view(document, "proposed")["blocks"]] == ["Kept row", "New row"]
    assert [b["text"] for b in document_view(document, "original")["blocks"]] == ["Kept row", "Old row"]
    assert document_view(document, "proposed")["blocks"][1]["row"] == 2


def test_version_choice_is_required_and_checked():
    tracked = extract(docx(CAP))
    plain = extract(docx("<w:p>" + run("Plain clause.") + "</w:p>"))
    assert "tracked_changes" not in plain
    assert document_view(plain, None) is plain
    with pytest.raises(ValueError):
        document_view(tracked, None)
    with pytest.raises(ValueError):
        document_view(plain, "original")


def cell(content, mark=""):
    content = content if content.startswith("<w:") else run(content)
    return f'<w:tc><w:tcPr><w:tcW w:w="100" w:type="dxa"/>{mark}</w:tcPr><w:p>{content}</w:p></w:tc>'


def table(*rows):
    return '<w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="100"/></w:tblGrid>' + "".join(
        r if r.startswith("<w:tr>") else f"<w:tr>{r}</w:tr>" for r in rows) + "</w:tbl><w:p/>"


def mark(name, author="Cell Author", **attributes):
    extra = "".join(f' w:{k}="{v}"' for k, v in attributes.items())
    return f'<w:{name} w:id="20" w:author="{author}" w:date="2026-11-09T00:00:00Z"{extra}/>'


def both(document):
    tracked = document["tracked_changes"]
    return [b["text"] for b in document["blocks"]], [b["text"] for b in tracked["views"]["original"]["blocks"]]


def test_inserted_and_deleted_cells_resolve_in_both_versions():
    document = extract(docx(table(cell("Fee") + cell("Old cap", mark("cellDel")) + cell("New cap", mark("cellIns")) + cell("Term"))))
    assert both(document) == (["Fee", "New cap", "Term"], ["Fee", "Old cap", "Term"])
    tracked = document["tracked_changes"]
    assert [p["cell_change"] for p in tracked["paragraphs"]] == [None, "deleted", "inserted", None]
    assert tracked["paragraphs"][2]["segments"] == [{"kind": "insert", "text": "New cap", "author": "Cell Author", "date": "2026-11-09T00:00:00Z"}]
    assert "1 inserted, 1 deleted, 0 with a merge" in tracked["summary"]
    for version, text, number in (("proposed", "New cap", 3), ("original", "Old cap", 2)):
        view = document_view(document, version)
        block = next(b for b in view["blocks"] if b["text"] == text)
        assert (block["row"], block["cell"]) == (1, number) and view["text"][block["start"]:block["end"]] == text


def test_cell_marks_combine_with_run_and_row_marks():
    row_deleted = f"<w:tr><w:trPr>{mark('del')}</w:trPr>" + cell("Never final", mark("cellIns")) + cell("Gone") + "</w:tr>"
    document = extract(docx(table(cell(run("keep ") + dele("cut", "Run Author"), mark("cellIns")) + cell(ins("x") + run("y"), mark("cellDel")) + cell("z"), row_deleted)))
    assert both(document) == (["keep ", "z"], ["y", "z", "Gone"])
    segments = document["tracked_changes"]["paragraphs"][0]["segments"]
    assert [(s["kind"], s["author"]) for s in segments] == [("insert", "Cell Author"), ("inserted_then_deleted", "Run Author")]


def test_nested_tables_follow_every_enclosing_row_and_cell():
    nested = table(cell("Inner"))
    outer = f'<w:tc><w:tcPr>{mark("cellIns")}</w:tcPr>{nested}</w:tc>'
    deleted_row = f"<w:tr><w:trPr>{mark('del')}</w:trPr><w:tc><w:tcPr/>{table(cell('Row inner'))}</w:tc></w:tr>"
    document = extract(docx(table(cell("Base") + outer, deleted_row)))
    assert both(document) == (["Base", "Inner"], ["Base", "Row inner"])


def test_multi_paragraph_cells_never_join_across_cells():
    two = f'<w:tc><w:tcPr>{mark("cellDel")}</w:tcPr><w:p>{run("One")}</w:p><w:p>{run("Two")}</w:p></w:tc>'
    document = extract(docx(table(cell("A") + two + cell("B"))))
    assert both(document) == (["A", "B"], ["A", "One", "Two", "B"])


def test_cell_merges_and_splits_keep_words_and_are_labeled():
    merged = extract(docx(table(cell("Top", mark("cellMerge", vMerge="rest")), cell("<w:r/>", mark("cellMerge", vMerge="cont")))))
    assert both(merged) == (["Top"], ["Top"])
    assert merged["tracked_changes"]["paragraphs"][0]["cell_change"] == "merged"
    # The merge itself moves words with ordinary run marks.
    moved = extract(docx(table(cell(run("Top ") + ins("Below"), mark("cellMerge", vMerge="rest")), cell(dele("Below"), mark("cellMerge", vMerge="cont")))))
    assert both(moved) == (["Top Below"], ["Top ", "Below"])
    split = extract(docx(table(cell("Top", mark("cellMerge", vMergeOrig="rest")), cell(ins("Now separate"), mark("cellMerge", vMergeOrig="cont")))))
    assert both(split) == (["Top", "Now separate"], ["Top"])
    assert split["tracked_changes"]["paragraphs"][1]["cell_change"] == "split"


@pytest.mark.parametrize("content, attributes", [
    (run("Hidden after merge"), {"vMerge": "cont"}),
    (run("Hidden before split"), {"vMergeOrig": "cont"}),
    (ins("Hidden insertion"), {"vMerge": "cont", "vMergeOrig": "cont"}),
])
def test_merge_that_hides_text_is_rejected(content, attributes):
    with pytest.raises(ParseError, match="hides text"):
        extract(docx(table(cell("Top", mark("cellMerge", vMerge="rest")), cell(content, mark("cellMerge", **attributes)))))


def test_cell_citations_validate_only_in_their_version():
    old = "Each party's aggregate liability will not exceed the fees paid in the preceding 24 months."
    document = extract(docx(table(cell(old, mark("cellDel")) + cell(old.replace("24", "12"), mark("cellIns")))))
    policy = Playbook.model_validate(yaml.safe_load((ROOT / "playbooks/commercial.yaml").read_text()))
    for version, months in (("proposed", 12), ("original", 24)):
        view = document_view(document, version)
        issues, checks = analyze(view, policy)
        assert next(c for c in checks if c["rule_id"] == "liability-cap")["properties"]["period_months"] == months
        assert all(validate_evidence(i, view) for i in issues)


def test_untracked_docx_extraction_is_unchanged():
    data = docx("<w:p>" + run("Alpha clause.") + "</w:p><w:p>" + run("Beta clause.") + "</w:p>")
    document = extract(data)
    assert document["text"] == "Alpha clause.\n\nBeta clause."
    assert [b["id"] for b in document["blocks"]] == ["b1", "b2"]


def test_api_reviews_each_version_with_exact_citations(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.workbench import store
    from backend.workbench.main import app
    monkeypatch.setattr(store, "DATA", tmp_path); monkeypatch.setattr(store, "RETENTION_DAYS", 0)
    data = docx(CAP + "<w:p>" + run("Governed by ") + dele("New York") + ins("Delaware") + run(" law.") + "</w:p>")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        doc = client.post("/api/documents", files={"file": ("redline.docx", data)}).json()
        assert doc["tracked_changes"]["insertions"] == 2
        assert "tracked_changes" not in client.get("/api/documents").json()[0]
        missing = client.post(f"/api/documents/{doc['id']}/reviews", json={"playbook_id": "commercial"})
        assert missing.status_code == 422 and "proposed or original" in missing.text
        reviews = {}
        for version in ("proposed", "original"):
            response = client.post(f"/api/documents/{doc['id']}/reviews", json={"playbook_id": "commercial", "text_version": version})
            assert response.status_code == 201, response.text
            review = response.json(); reviews[version] = review
            assert review["text_version"] == version
            view = document_view(client.get(f"/api/documents/{doc['id']}").json(), version)
            for issue in review["issues"]:
                anchors = [issue["source_anchor"]] + [a for r in issue.get("interactions", []) for a in r["evidence"]]
                assert all(view["text"][a["start"]:a["end"]] == a["text"] for a in anchors if a)
            body = client.get(f"/api/reviews/{review['id']}/export?format=markdown").text
            assert f"Analyzed text: {version} version" in body
        comparison = client.get(f"/api/reviews/{reviews['proposed']['id']}/comparison", params={"baseline_review_id": reviews["original"]["id"]})
        assert comparison.status_code == 200, comparison.text
        assert client.get(f"/api/documents/{doc['id']}/original").content == data
        plain = client.post("/api/documents", files={"file": ("plain.txt", b"Governed by Delaware law.")}).json()
        bad = client.post(f"/api/documents/{plain['id']}/reviews", json={"playbook_id": "commercial", "text_version": "original"})
        assert bad.status_code == 422


def test_wholly_inserted_document_has_an_empty_original_that_cannot_be_reviewed():
    document = extract(docx("<w:p>" + ins("Entire new agreement.") + "</w:p>"))
    assert document["text"] == "Entire new agreement."
    assert document["tracked_changes"]["views"]["original"] == {"text": "", "blocks": []}
    with pytest.raises(ValueError, match="no text"):
        document_view(document, "original")
