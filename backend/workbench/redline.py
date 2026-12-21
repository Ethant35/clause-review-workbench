"""Write review findings and reviewer edits into a new tracked-change DOCX.

The stored original is read, never written. Only the parts that carry changes
(document text, comments, their package entries and core properties) are rebuilt;
every other part is copied byte for byte, so styles, headers and layout survive.
Edits are reviewer-authored text. Findings become Word comments. Before a file is
returned it is extracted again: rejecting all changes must reproduce the source and
accepting all changes must reproduce the edited text.
"""
from copy import deepcopy
from datetime import datetime, timezone
from difflib import SequenceMatcher
from io import BytesIO
import posixpath
from zipfile import ZIP_DEFLATED, ZipFile

from docx.oxml import parse_xml
from lxml import etree
import regex

from .parsing import ParseError, TEXT_TAGS, _tracked_paragraph, _tracked_view, extract
from .safety import review_view

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = "{" + W + "}"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DCT = "http://purl.org/dc/terms/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
COMMENTS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
COMMENTS_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ILLEGAL = regex.compile(r"[^\t\n\r\u0020-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")
MAX_DIFF_TOKENS = 4000
WRAPPERS = {NS + "ins", NS + "moveTo"}


class RedlineError(ValueError):
    """The export cannot be written faithfully; the message is safe to show."""


def _xml(data):
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def _bytes(root):
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _clean(text):
    return ILLEGAL.sub("", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")


def edit_operations(old, new):
    """Word-level edits as (start, end, inserted text) over old, in order."""
    a, b = (regex.findall(r"\w+|\s|[^\w\s]", text) for text in (old, new))
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    middle_a, middle_b = a[head:len(a) - tail], b[head:len(b) - tail]
    if len(middle_a) + len(middle_b) > MAX_DIFF_TOKENS:
        codes = [("replace", 0, len(middle_a), 0, len(middle_b))]
    else:
        codes = SequenceMatcher(None, middle_a, middle_b, autojunk=False).get_opcodes()
    merged = []
    for index, (tag, i1, i2, j1, j2) in enumerate(codes):
        if tag == "equal":
            # A lone space between two changes reads better as one change.
            if not (merged and 0 < index < len(codes) - 1 and not "".join(middle_a[i1:i2]).strip()):
                continue
        if merged and merged[-1][1] == i1:
            merged[-1][1], merged[-1][3] = i2, j2
        else:
            merged.append([i1, i2, j1, j2])
    offsets = [0]
    for token in a:
        offsets.append(offsets[-1] + len(token))
    return [(offsets[head + i1], offsets[head + i2], "".join(middle_b[j1:j2])) for i1, i2, j1, j2 in merged]


class _Marks:
    """Unique annotation ids and one author/date for everything this export adds."""

    def __init__(self, root, author, when):
        used = [int(v) for e in root.iter() if isinstance(e.tag, str)
                for v in [e.get(NS + "id")] if v and v.lstrip("-").isdigit()]
        self.next_id = max(used, default=0) + 1
        self.author, self.date = author, when.strftime("%Y-%m-%dT%H:%M:%SZ")

    def element(self, name, root):
        e = root.makeelement(NS + name)
        e.set(NS + "id", str(self.next_id))
        e.set(NS + "author", self.author)
        e.set(NS + "date", self.date)
        self.next_id += 1
        return e


def _text(child):
    return str(child) if child.tag in {NS + t for t in TEXT_TAGS} else ""


def _new_run(root, text, base=None):
    run = root.makeelement(NS + "r")
    properties = base.find(NS + "rPr") if base is not None else None
    if properties is not None:
        properties = deepcopy(properties)
        for change in properties.findall(NS + "rPrChange"):
            properties.remove(change)
        run.append(properties)
    for part in regex.split(r"([\n\t])", text):
        if not part:
            continue
        child = root.makeelement(NS + {"\n": "br", "\t": "tab"}.get(part, "t"))
        if part not in "\n\t":
            child.text = part
            child.set(XML_SPACE, "preserve")
        run.append(child)
    return run


def _live_runs(paragraph, version):
    """Runs that belong to this version, by the same rules as extraction."""
    hidden = {"proposed": {NS + "del", NS + "moveFrom"}, "original": WRAPPERS}[version]
    for run in list(paragraph.iter(NS + "r")):
        if not any(a.tag in hidden for a in run.iterancestors() if a is not paragraph):
            yield run


def _split_runs(paragraphs, boundaries, version):
    """Cut runs at edit boundaries; return (run, start, end) covering the text."""
    pieces, offset, cuts = [], 0, sorted(boundaries)
    for paragraph in paragraphs:
        for run in _live_runs(paragraph, version):
            groups, start = [], offset
            for child in [c for c in run if c.tag != NS + "rPr"]:
                text = _text(child)
                if not text:
                    # Breaks, references and similar content keep their own run,
                    # so deleting neighboring text never deletes them.
                    groups.append([[child], offset, offset])
                    continue
                parts, position = [], offset
                for cut in [c for c in cuts if offset < c < offset + len(text)] + [offset + len(text)]:
                    parts.append((position, cut))
                    position = cut
                for n, (begin, end) in enumerate(parts):
                    piece = child if n == 0 else deepcopy(child)
                    if len(parts) > 1:
                        piece.text = text[begin - offset:end - offset]
                        piece.set(XML_SPACE, "preserve")
                    previous = groups[-1] if groups else None
                    if previous and previous[1] < previous[2] == begin and begin not in cuts:
                        previous[0].append(piece)
                        previous[2] = end
                    else:
                        groups.append([[piece], begin, end])
                offset += len(text)
            if start == offset:
                continue
            anchor = run
            for n, (children, begin, end) in enumerate(groups):
                if len(groups) == 1:
                    target = run
                else:
                    target = run.makeelement(NS + "r", run.attrib)
                    if run.find(NS + "rPr") is not None:
                        target.append(deepcopy(run.find(NS + "rPr")))
                    target.extend(children)
                    anchor.addnext(target)
                    anchor = target
                if begin < end:
                    pieces.append((target, begin, end))
            if len(groups) > 1:
                run.getparent().remove(run)
    return pieces


def _place(reference, new, marks, after=True):
    """Insert beside reference, splitting another author's insertion if needed.

    A new insertion must not sit inside someone else's w:ins or w:moveTo, or it
    would carry their name.
    """
    outer = None
    for ancestor in reference.iterancestors():
        if ancestor.tag == NS + "p":
            break
        if ancestor.tag in WRAPPERS:
            outer = ancestor
    current = reference
    while outer is not None and current is not outer:
        parent = current.getparent()
        siblings = list(current.itersiblings(preceding=not after))
        if siblings:
            shell = parent.makeelement(parent.tag, parent.attrib)
            if shell.get(NS + "id") is not None:
                shell.set(NS + "id", str(marks.next_id))
                marks.next_id += 1
            shell.extend(siblings if after else reversed(siblings))
            parent.addnext(shell) if after else parent.addprevious(shell)
        current = parent
    current.addnext(new) if after else current.addprevious(new)


def _apply_edit(root, paragraphs, version, old, new, marks):
    operations = edit_operations(old, new)
    pieces = _split_runs(paragraphs, {x for a, b, _ in operations for x in (a, b)}, version)
    for start, end, inserted in operations:
        reference, after = None, True
        wrapper = None
        removed = [p for p in pieces if start <= p[1] and p[2] <= end and start < end]
        for run, _, _ in removed:
            if wrapper is None or wrapper.getnext() is not run:
                wrapper = marks.element("del", root)
                run.addprevious(wrapper)
            wrapper.append(run)
            for child in run.findall(NS + "t"):
                child.tag = NS + "delText"
            reference = wrapper
        if not inserted:
            continue
        if removed:
            base = removed[0][0]
        else:
            before = [p for p in pieces if p[2] <= start]
            base = before[-1][0] if before else pieces[0][0]
            reference, after = base, bool(before)
            # The neighbor may already be deleted by an earlier edit.
            if reference.getparent().tag == NS + "del":
                reference = reference.getparent()
        addition = marks.element("ins", root)
        addition.append(_new_run(root, inserted, base))
        _place(reference, addition, marks, after)


def _mark_paragraph(paragraph, marks, root):
    properties = paragraph.find(NS + "pPr")
    if properties is None:
        properties = root.makeelement(NS + "pPr")
        paragraph.insert(0, properties)
    run_properties = properties.find(NS + "rPr")
    if run_properties is None:
        run_properties = root.makeelement(NS + "rPr")
        later = next((e for e in properties if e.tag in {NS + "sectPr", NS + "pPrChange"}), None)
        later.addprevious(run_properties) if later is not None else properties.append(run_properties)
    run_properties.insert(0, marks.element("ins", root))


def _append_clauses(root, body, texts, marks):
    """Add new paragraphs after the last one; return the first paragraph of each."""
    last = next((e for e in reversed(body) if e.tag == NS + "p"), None)
    properties = last.find(NS + "pPr") if last is not None else None
    mark = properties.find(NS + "rPr") if properties is not None else None
    # Rejecting must merge back into the last paragraph, so its mark becomes the
    # inserted one and the final new paragraph keeps the original mark.
    clean = (last is not None and not any(e.tag == NS + "tbl" for e in last.itersiblings())
             and (properties is None or properties.find(NS + "sectPr") is None)
             and (mark is None or not any(mark.find(NS + t) is not None for t in ("ins", "del", "moveFrom", "moveTo"))))
    template = None
    if properties is not None:
        template = deepcopy(properties)
        for name in ("sectPr", "pPrChange"):
            for e in template.findall(NS + name):
                template.remove(e)
        for e in template.findall(NS + "rPr"):
            for name in ("ins", "del", "moveFrom", "moveTo", "rPrChange"):
                for change in e.findall(NS + name):
                    e.remove(change)
    base = next((r for r in reversed(list(last.iter(NS + "r"))) if any(_text(c) for c in r)), None) if last is not None else None
    lines = [(n, line) for n, text in enumerate(texts) for line in text.split("\n") if line.strip()]
    tail = last if clean else next((e for e in reversed(body) if e.tag != NS + "sectPr"), None)
    if clean:
        _mark_paragraph(last, marks, root)
    firsts = {}
    for position, (n, line) in enumerate(lines):
        paragraph = root.makeelement(NS + "p")
        if template is not None:
            paragraph.append(deepcopy(template))
        addition = marks.element("ins", root)
        addition.append(_new_run(root, line, base))
        paragraph.append(addition)
        if not clean or position < len(lines) - 1:
            _mark_paragraph(paragraph, marks, root)
        if tail is not None:
            tail.addnext(paragraph)
        else:
            body.insert(0, paragraph)
        tail = paragraph
        firsts.setdefault(n, []).append(paragraph)
    return [firsts[n] for n in range(len(texts))], [line for _, line in lines]


class _Comments:
    def __init__(self, parts, root, marks):
        self.parts, self.root, self.marks = parts, root, marks
        self.relationships_name = "word/_rels/document.xml.rels"
        raw = parts.get(self.relationships_name)
        self.relationships = _xml(raw) if raw else etree.Element("{" + REL + "}Relationships", nsmap={None: REL})
        relation = next((r for r in self.relationships if r.get("Type") == COMMENTS_REL), None)
        if relation is not None:
            target = relation.get("Target", "")
            self.name = target.lstrip("/") if target.startswith("/") else posixpath.normpath("word/" + target)
            if self.name not in parts:
                raise RedlineError("The original has a broken comments part. No redline was created.")
            self.part = _xml(parts[self.name])
        else:
            number = 0
            self.name = "word/comments.xml"
            while self.name in parts:
                number += 1
                self.name = f"word/comments{number}.xml"
            self.part = etree.Element(NS + "comments", nsmap={"w": W})
            ids = {r.get("Id") for r in self.relationships}
            number = 1
            while f"rId{number}" in ids:
                number += 1
            etree.SubElement(self.relationships, "{" + REL + "}Relationship", Id=f"rId{number}",
                             Type=COMMENTS_REL, Target=posixpath.basename(self.name))
        used = [int(c.get(NS + "id")) for c in self.part.iter(NS + "comment") if (c.get(NS + "id") or "").isdigit()]
        marks.next_id = max([marks.next_id, *[i + 1 for i in used]])

    def add(self, paragraphs, lines):
        comment = self.marks.element("comment", self.part)
        comment.set(NS + "initials", "".join(w[0] for w in self.marks.author.split())[:4] or "R")
        for line in [part for text in lines for part in _clean(text).split("\n") if part.strip()]:
            p = etree.SubElement(comment, NS + "p")
            p.append(_new_run(p, line))
        self.part.append(comment)
        number = comment.get(NS + "id")
        start = self.root.makeelement(NS + "commentRangeStart", {NS + "id": number})
        first = paragraphs[0]
        properties = first.find(NS + "pPr")
        properties.addnext(start) if properties is not None else first.insert(0, start)
        paragraphs[-1].append(self.root.makeelement(NS + "commentRangeEnd", {NS + "id": number}))
        reference = self.root.makeelement(NS + "r")
        reference.append(self.root.makeelement(NS + "commentReference", {NS + "id": number}))
        paragraphs[-1].append(reference)

    def save(self):
        self.parts[self.name] = _bytes(self.part)
        self.parts[self.relationships_name] = _bytes(self.relationships)
        types = _xml(self.parts["[Content_Types].xml"])
        if not any(e.get("PartName") == "/" + self.name for e in types):
            etree.SubElement(types, "{" + CT + "}Override", PartName="/" + self.name, ContentType=COMMENTS_TYPE)
            self.parts["[Content_Types].xml"] = _bytes(types)


def _core_properties(parts, author, date):
    """Record who saved this copy. The original creator stays as it was."""
    name = "docProps/core.xml"
    if name not in parts:
        return
    core = _xml(parts[name])
    for tag, value in (("{" + CP + "}lastModifiedBy", author), ("{" + DCT + "}modified", date)):
        element = core.find(tag)
        if element is None:
            element = etree.SubElement(core, tag)
        element.text = value
        if tag.endswith("modified"):
            element.set("{" + XSI + "}type", "dcterms:W3CDTF")
    parts[name] = _bytes(core)


def _finding_lines(issue):
    status = {"accepted": "Confirmed by reviewer", "unresolved": "Needs decision"}[issue["status"]]
    lines = [f"{issue['category']} ({issue['severity']} priority). {status}.", issue["explanation"]]
    if issue.get("negotiating_response"):
        lines.append("Suggested response: " + issue["negotiating_response"])
    if issue.get("origin") == "ai":
        lines.append("AI-assisted finding. Verify it against the source.")
    return lines


def _view_texts(document):
    tracked = document.get("tracked_changes")
    original = tracked["views"]["original"]["blocks"] if tracked else document["blocks"]
    return [b["text"] for b in document["blocks"]], [b["text"] for b in original]


def build_redline(review, document, data, author="Ethan", when=None):
    """Return new DOCX bytes. ``document`` is the view that the review analyzed."""
    if document["format"] != "docx":
        raise RedlineError("Redline export needs a DOCX original. Use Markdown, DOCX report or JSON for this document.")
    author = " ".join(_clean(author).split())
    if not 1 <= len(author) <= 80:
        raise RedlineError("Enter a name of 1 to 80 characters for the tracked changes.")
    review = review_view(review)
    findings = [i for i in review["issues"] if i["status"] != "rejected"]
    if not findings:
        raise RedlineError("There is nothing to export. Every finding is dismissed or the review has none.")
    when = when or datetime.now(timezone.utc)
    version = review.get("text_version") or "proposed"
    with ZipFile(BytesIO(data)) as source:
        infos = list({info.filename: info for info in source.infolist()}.values())
        parts = {info.filename: source.read(info.filename) for info in infos}
    if any(name.startswith("_xmlsignatures/") for name in parts):
        raise RedlineError("The original is digitally signed. A redline would invalidate the signature, so none was created.")
    baseline = extract(data)
    root = parse_xml(parts["word/document.xml"])
    body = root.find(NS + "body")
    marks = _Marks(root, author, when)
    elements = list(body.iter(NS + "p"))
    models = [_tracked_paragraph(e, NS, "paragraph", f"Paragraph {n}", {}) for n, e in enumerate(elements, 1)]
    units = {name: _tracked_view(models, name, "x")[2] for name in ("proposed", "original")}

    def members(index, name):
        block = units[name][index]
        return [n for n, value in enumerate(units[name]) if value == block and block is not None]

    located, edits, additions = [], {}, []
    for issue in findings:
        proposed = _clean(issue.get("proposed_text"))
        anchor = issue.get("source_anchor")
        if anchor is None:
            if proposed.strip():
                additions.append((issue, proposed))
            continue
        match = regex.match(r"Paragraph (\d+)", anchor["location"])
        index = int(match[1]) - 1 if match else -1
        unit = members(index, version) if 0 <= index < len(elements) else []
        keep = {"equal", "insert"} if version == "proposed" else {"equal", "delete"}
        text = "".join(s["text"] for n in unit for s in models[n]["segments"] if s["kind"] in keep)
        if text != anchor["text"]:
            raise RedlineError(f"The passage cited for “{issue['category']}” ({anchor['location']}) could not be matched exactly in the original file. No redline was created.")
        located.append((issue, unit))
        if not proposed.strip() or proposed == text:
            continue
        if version == "original" and (unit != members(index, "proposed") or
                                      any(s["kind"] != "equal" for n in unit for s in models[n]["segments"])):
            raise RedlineError(f"The edit for “{issue['category']}” ({anchor['location']}) changes a passage that already has tracked changes. "
                               "Review the proposed version to edit it, or clear this edit.")
        previous = edits.setdefault(unit[0], (issue, unit, text, proposed))
        if previous[3] != proposed:
            raise RedlineError(f"“{previous[0]['category']}” and “{issue['category']}” propose different edits to the same passage ({anchor['location']}). Combine them in one finding and clear the other.")

    for issue, unit, text, proposed in edits.values():
        _apply_edit(root, [elements[n] for n in unit], version, text, proposed, marks)
    new_paragraphs, new_lines = [], []
    if additions:
        new_paragraphs, new_lines = _append_clauses(root, body, [text for _, text in additions], marks)
    comments = _Comments(parts, root, marks)
    summary = ["Clause Review Workbench export. Review aid, not legal advice; attorney review is required.",
               f"Playbook: {review['playbook_name']}."]
    if review.get("text_version"):
        summary.append(f"Findings refer to the {version} version of the earlier tracked changes.")
    summary += [review[key] for key in ("verification_warning", "unsupported_notice") if review.get(key)]
    added = {issue["id"] for issue, _ in additions}
    missing = [i for i in findings if i.get("source_anchor") is None and i["id"] not in added]
    if missing:
        summary.append("No matching provision was located for: " + "; ".join(i["category"] for i in missing) + ". Check the complete agreement.")
    if elements:
        comments.add([elements[0]], summary)
    for issue, unit in located:
        comments.add([elements[n] for n in unit], _finding_lines(issue))
    for (issue, _), paragraphs in zip(additions, new_paragraphs):
        comments.add(paragraphs, [*_finding_lines(issue), "New clause added at the end of the document. Move it to the right place."])
    parts["word/document.xml"] = _bytes(root)
    comments.save()
    _core_properties(parts, author, marks.date)

    out = BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as target:
        for info in infos:
            target.writestr(info, parts.pop(info.filename), compress_type=ZIP_DEFLATED)
        for name, content in parts.items():
            target.writestr(name, content)
    result = out.getvalue()

    # Independent read-back with the normal extractor.
    before_proposed, before_original = _view_texts(baseline)
    positions = {b["location"].split(" · ")[0]: n for n, b in enumerate(baseline["blocks"])}
    expected = list(before_proposed)
    for issue, unit, text, proposed in edits.values():
        expected[positions[f"Paragraph {unit[0] + 1}"]] = proposed
    expected += new_lines
    try:
        after_proposed, after_original = _view_texts(extract(result))
    except ParseError as exc:
        raise RedlineError("The redline failed its read-back check. No file was created.") from exc
    if after_proposed != expected or after_original != before_original:
        raise RedlineError("The redline did not reproduce the source and edited text exactly. No file was created.")
    return result
