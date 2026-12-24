"""Content-sniffed extraction. Original bytes are never rewritten."""
from io import BytesIO
from zipfile import ZipFile, BadZipFile
from defusedxml.ElementTree import fromstring
import hashlib
import json
import math
import pymupdf
from docx import Document
from .safety import EXTRACTION_REVISION

MAX_TEXT = 300_000
MAX_BLOCKS = 5000

class ParseError(ValueError):
    pass


def _inspect_pdf_layout(page_blocks, pair_budget):
    """Return side-by-side detection, comparisons used, and budget exhaustion."""
    comparisons = 0
    for index, block in enumerate(page_blocks):
        for other_index in range(index + 1, len(page_blocks)):
            if comparisons >= pair_budget:
                return False, comparisons, True
            other = page_blocks[other_index]
            comparisons += 1
            horizontal_gap = max(block[0], other[0]) - min(block[2], other[2])
            vertical_overlap = min(block[3], other[3]) - max(block[1], other[1])
            smaller_height = min(block[3] - block[1], other[3] - other[1])
            if horizontal_gap > 24 and vertical_overlap >= min(12, smaller_height * 0.15):
                return True, comparisons, False
    return False, comparisons, False


def extract(data: bytes):
    rows = []
    warnings = []
    visual_check = {"status": "NOT_REQUIRED", "manifest_sha256": None}
    image_manifest = []
    block_metadata = []
    tracked = False
    if data.startswith(b"%PDF-"):
        fmt = "pdf"
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ParseError("Encrypted PDF is unsupported. Supply an unlocked copy.")
                if len(pdf) > 200:
                    raise ParseError("PDF exceeds the 200-page limit.")
                empty_pages = []
                has_annotations = False
                has_side_by_side_blocks = False
                layout_check_limited = False
                layout_pair_budget = 100_000
                total_image_pixels = 0
                has_page_scale_image = False
                has_clipped_image = False
                for page in pdf:
                    image_info = page.get_image_info()
                    if len(image_manifest) + len(image_info) > 500:
                        raise ParseError("PDF contains too many raster images to verify safely (limit 500).")
                    page_rect = page.rect
                    if image_info and (page_rect.width <= 0 or page_rect.height <= 0):
                        raise ParseError("PDF page has an unsupported size for image verification.")
                    for image in image_info:
                        bbox = image.get("bbox")
                        if not bbox or len(bbox) != 4 or not all(math.isfinite(float(v)) for v in bbox):
                            raise ParseError("PDF contains a raster image with an unsupported or uncertain position. Simplify the PDF and try again.")
                        x0, y0, x1, y1 = map(float, bbox)
                        if x1 <= x0 or y1 <= y0:
                            raise ParseError("PDF contains an invisible or uncertain raster image. Simplify the PDF and try again.")
                        ix0, iy0 = max(x0, page_rect.x0), max(y0, page_rect.y0)
                        ix1, iy1 = min(x1, page_rect.x1), min(y1, page_rect.y1)
                        if ix1 <= ix0 or iy1 <= iy0:
                            raise ParseError("PDF contains a raster image fully outside the page crop. Simplify the PDF and try again.")
                        visible_fraction = ((ix1 - ix0) * (iy1 - iy0)) / ((x1 - x0) * (y1 - y0))
                        if visible_fraction < 0.5:
                            raise ParseError("PDF contains a raster image mostly outside the page crop. Simplify the PDF and try again.")
                        clipped = x0 < page_rect.x0 - 0.01 or y0 < page_rect.y0 - 0.01 or x1 > page_rect.x1 + 0.01 or y1 > page_rect.y1 + 0.01
                        has_clipped_image = has_clipped_image or clipped
                        width, height = int(image.get("width") or 0), int(image.get("height") or 0)
                        if width < 1 or height < 1 or width > 100_000 or height > 100_000 or width * height > 50_000_000:
                            raise ParseError("PDF raster dimensions exceed safe verification limits. Simplify the PDF and try again.")
                        total_image_pixels += width * height
                        if total_image_pixels > 100_000_000:
                            raise ParseError("PDF raster dimensions exceed safe verification limits. Simplify the PDF and try again.")
                        if ((x1 - x0) * (y1 - y0)) / max(1.0, page_rect.width * page_rect.height) >= 0.85:
                            has_page_scale_image = True
                        image_manifest.append({
                            "page": page.number + 1,
                            "bbox": [round((ix0 - page_rect.x0) / page_rect.width, 6), round((iy0 - page_rect.y0) / page_rect.height, 6), round((ix1 - page_rect.x0) / page_rect.width, 6), round((iy1 - page_rect.y0) / page_rect.height, 6)],
                            "raw_bbox_points": [round(v, 3) for v in (x0, y0, x1, y1)],
                            "clipped": clipped,
                            "width": width, "height": height,
                        })
                    page_rows = []
                    page_blocks = [block for block in page.get_text("blocks", sort=True) if block[6] == 0 and block[4].strip()]
                    has_annotations = has_annotations or bool(list(page.annots() or [])) or bool(list(page.widgets() or []))
                    if not has_side_by_side_blocks and not layout_check_limited:
                        # MuPDF can combine separate columns into one block.
                        # Check line geometry as well, without decoding images.
                        layout = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
                        lines = [line["bbox"] for item in layout["blocks"] if item["type"] == 0 for line in item["lines"]]
                        found, comparisons, limited = _inspect_pdf_layout(lines, layout_pair_budget)
                        has_side_by_side_blocks = has_side_by_side_blocks or found
                        layout_pair_budget -= comparisons
                        layout_check_limited = limited
                    for block in page_blocks:
                        if block[6] == 0 and block[4].strip():
                            page_rows.append((block[4].rstrip("\n"), page.number + 1, "paragraph", f"Page {page.number + 1}, block {len(page_rows) + 1}"))
                            block_metadata.append({"bbox_points": [round(float(v), 3) for v in block[:4]]})
                    rows.extend(page_rows)
                    if not page_rows:
                        empty_pages.append(page.number + 1)
                if empty_pages:
                    # Partial extraction is not silently treated as a complete document.
                    raise ParseError("PDF contains pages without extractable text. OCR is unsupported; provide a complete text-based copy.")
                if has_page_scale_image:
                    raise ParseError("PDF contains a page-scale image, which may be a scan with an OCR text layer. OCR completeness cannot be checked; provide a non-scanned text-based copy.")
                if image_manifest:
                    # Images can contain contract terms. A human must compare the
                    # original against extracted text before this upload is usable.
                    canonical = json.dumps(image_manifest, sort_keys=True, separators=(",", ":")).encode()
                    visual_check = {"status": "NEEDS_VISUAL_CHECK", "manifest_sha256": hashlib.sha256(canonical).hexdigest()}
                    warnings.append("PDF contains raster images. OCR and image text checks are unsupported. Image placement does not establish whether a PDF layer or transparency makes an image invisible. Compare the original with all extracted text and verify every listed region; missing terms may change review results.")
                if has_clipped_image:
                    warnings.append("A raster image extends beyond a page crop. Only its visible cropped region is listed; content outside the crop is not analyzed. Compare the original rendered page and extracted text before confirming.")
                if has_annotations:
                    warnings.append("PDF annotations, comments, and form fields are not analyzed. Verify the original for additional terms or review context.")
                if has_side_by_side_blocks:
                    warnings.append("PDF contains side-by-side text blocks. Extracted order may differ from visual reading order; verify sections and clauses in the original.")
                if layout_check_limited:
                    warnings.append("PDF layout checks reached their processing limit. Verify visual reading order in the original.")
                if has_annotations or has_side_by_side_blocks or layout_check_limited:
                    manifest = {"images": image_manifest, "annotations_or_forms": has_annotations,
                                "side_by_side": has_side_by_side_blocks, "layout_check_limited": layout_check_limited,
                                "text_layout": block_metadata}
                    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
                    visual_check = {"status": "NEEDS_VISUAL_CHECK", "manifest_sha256": hashlib.sha256(canonical).hexdigest()}
        except ParseError:
            raise
        except Exception as exc:
            raise ParseError("Malformed or unsupported PDF.") from exc
    elif data.startswith(b"PK"):
        fmt = "docx"
        try:
            with ZipFile(BytesIO(data)) as z:
                entries = z.infolist()
                if len(entries) > 2000 or sum(x.file_size for x in entries) > 30_000_000:
                    raise ParseError("DOCX expanded size exceeds the processing limit.")
                names = set(z.namelist())
                if not {"[Content_Types].xml", "word/document.xml"}.issubset(names):
                    raise ParseError("ZIP file is not a DOCX document.")
                if any("vbaProject" in n for n in names):
                    raise ParseError("Macro-enabled documents are unsupported.")
                for name in names:
                    if name.endswith((".xml", ".rels")):
                        fromstring(z.read(name))  # reject DTD/entity attacks before python-docx
                xml = fromstring(z.read("word/document.xml"))
                ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                # Body-only extraction must not silently omit operative text.
                for name in names:
                    if name.startswith(("word/header", "word/footer")) and name.endswith(".xml"):
                        part = fromstring(z.read(name))
                        if any((e.text or "").strip() for e in part.iter(ns + "t")) or any(
                            e.tag in {ns + t for t in ("drawing", "pict", "object", "fldChar", "fldSimple", "altChunk", "sym")}
                            for e in part.iter()
                        ):
                            raise ParseError("DOCX headers or footers contain content that body extraction would omit. Supply a text-based PDF with all terms visible.")
                if any(e.tag in {ns + "sym", ns + "subDoc"} for e in xml.iter()):
                    raise ParseError("DOCX symbols or linked subdocuments cannot be extracted faithfully. Supply a text-based PDF.")
                tracked = any(e.tag in {ns + x for x in ("ins", "del", "moveFrom", "moveTo", "cellIns", "cellDel", "cellMerge")} for e in xml.iter())
                if any(e.tag == ns + "delInstrText" for e in xml.iter()):
                    raise ParseError("DOCX fields, drawings, or embedded objects are unsupported; their visible content may not match extracted text.")
                cell_revisions = {name: sum(e.tag == ns + name for e in xml.iter()) for name in ("cellIns", "cellDel", "cellMerge")}
                formatting_revisions = any(e.tag in {ns + x for x in ("rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblGridChange", "tblPrExChange", "trPrChange", "tcPrChange", "numberingChange")} for e in xml.iter())
                if any(e.tag in {ns + "txbxContent", ns + "altChunk"} for e in xml.iter()):
                    raise ParseError("DOCX text boxes or embedded text imports are unsupported. Supply a text-based PDF.")
                if any(e.tag == ns + "sdt" for e in xml.iter()):
                    raise ParseError("DOCX content controls are unsupported. Supply a flattened text-only copy.")
                if any(e.tag in {ns + "vanish", ns + "webHidden"} and e.get(ns + "val", "true") not in {"0", "false", "off"} for e in xml.iter()):
                    raise ParseError("DOCX hidden text is unsupported. Supply a visible-text-only copy.")
                # Hidden formatting can be inherited from paragraph or run
                # styles. python-docx's paragraph text still returns those
                # characters, so direct-document checks alone can silently
                # present invisible terms as ordinary visible text.
                if "word/styles.xml" in names:
                    styles_xml = fromstring(z.read("word/styles.xml"))
                    defaults = styles_xml.find(ns + "docDefaults")
                    default_run_properties = defaults.find(ns + "rPrDefault/" + ns + "rPr") if defaults is not None else None
                    if default_run_properties is not None and any(
                        element.tag in {ns + "vanish", ns + "webHidden"}
                        and element.get(ns + "val", "true") not in {"0", "false", "off"}
                        for element in default_run_properties
                    ):
                        raise ParseError("DOCX hidden text defaults are unsupported. Supply a visible-text-only copy.")
                    styles = {
                        style.get(ns + "styleId"): style
                        for style in styles_xml.iter(ns + "style")
                        if style.get(ns + "styleId")
                    }
                    default_style_ids = {
                        style.get(ns + "type"): style.get(ns + "styleId")
                        for style in styles.values()
                        if style.get(ns + "default", "false").lower() in {"1", "true"}
                    }

                    def hidden_style(style_id, visited=None):
                        if visited is None:
                            visited = set()
                        if not style_id or style_id in visited:
                            return False
                        visited.add(style_id)
                        style = styles.get(style_id)
                        if style is None:
                            return False
                        run_properties = [style.find(ns + "rPr")]
                        paragraph_properties = style.find(ns + "pPr")
                        if paragraph_properties is not None:
                            run_properties.append(paragraph_properties.find(ns + "rPr"))
                        for properties in run_properties:
                            if properties is not None and any(
                                element.tag in {ns + "vanish", ns + "webHidden"}
                                and element.get(ns + "val", "true") not in {"0", "false", "off"}
                                for element in properties
                            ):
                                return True
                        parent = style.find(ns + "basedOn")
                        return hidden_style(parent.get(ns + "val") if parent is not None else None, visited)

                    style_refs = {
                        element.get(ns + "val")
                        for element in xml.iter()
                        if element.tag in {ns + "pStyle", ns + "rStyle"}
                    }
                    if any(paragraph.find(ns + "pPr/" + ns + "pStyle") is None for paragraph in xml.iter(ns + "p")):
                        default_paragraph_style = default_style_ids.get("paragraph")
                        if default_paragraph_style:
                            style_refs.add(default_paragraph_style)
                    if any(run.find(ns + "rPr/" + ns + "rStyle") is None for run in xml.iter(ns + "r")):
                        default_character_style = default_style_ids.get("character")
                        if default_character_style:
                            style_refs.add(default_character_style)
                    if any(hidden_style(style_id) for style_id in style_refs):
                        raise ParseError("DOCX hidden text styles are unsupported. Supply a visible-text-only copy.")
                if any(e.tag in {ns + "fldSimple", ns + "fldChar", ns + "instrText", ns + "object", ns + "drawing", ns + "pict"} for e in xml.iter()):
                    raise ParseError("DOCX fields, drawings, or embedded objects are unsupported; their visible content may not match extracted text.")
                if any(n.startswith(("word/footnotes", "word/endnotes")) for n in names):
                    raise ParseError("DOCX notes are unsupported. Supply a text-based PDF including all notes.")
                has_comments = "word/comments.xml" in names or any(
                    e.tag in {ns + "commentRangeStart", ns + "commentRangeEnd", ns + "commentReference"}
                    for e in xml.iter()
                )
            doc = Document(BytesIO(data))
            tracked_paragraphs = []
            # Preserve XML document order, including paragraphs inside table cells.
            from docx.text.paragraph import Paragraph
            position = _cell_positions(doc.element.body, ns)
            # python-docx scans every style for each paragraph without its own style.
            paragraph_styles = {}
            for i, elem in enumerate(doc.element.body.iter(ns + "p"), 1):
                p = Paragraph(elem, doc)
                if elem.style not in paragraph_styles:
                    paragraph_styles[elem.style] = p.style
                paragraph_style = paragraph_styles[elem.style]
                # Automatic numbering is not present in Paragraph.text. Do not
                # invent section labels or silently lose cross-reference targets.
                num = elem.find(ns + "pPr/" + ns + "numPr")
                style = paragraph_style
                visited = set()
                while num is None and style is not None and style.style_id not in visited:
                    visited.add(style.style_id)
                    num = style.element.find(ns + "pPr/" + ns + "numPr")
                    style = style.base_style
                if num is not None:
                    num_id = num.find(ns + "numId")
                    if num_id is None or num_id.get(ns + "val") != "0":
                        raise ParseError("DOCX automatic numbering is unsupported because section labels would be lost. Supply a text-based PDF or convert numbering to literal text.")
                if tracked:
                    kind = "heading" if paragraph_style and paragraph_style.name.startswith(("Heading", "Title")) else "paragraph"
                    location, metadata = f"Paragraph {i}", {}
                    cell = next((a for a in elem.iterancestors() if a.tag == ns + "tc"), None)
                    if cell is not None:
                        table_number, row_number, cell_number = position(cell)
                        metadata = {"table": table_number, "row": row_number, "cell": cell_number}
                        location += f" · Table {table_number}, row {row_number}, cell {cell_number}"
                    tracked_paragraphs.append(_tracked_paragraph(elem, ns, kind, location, metadata))
                    continue
                if p.text.strip():
                    kind = "heading" if paragraph_style and paragraph_style.name.startswith(("Heading", "Title")) else "paragraph"
                    location = f"Paragraph {i}"
                    metadata = {}
                    cell = next((a for a in elem.iterancestors() if a.tag == ns + "tc"), None)
                    if cell is not None:
                        table_number, row_number, cell_number = position(cell)
                        metadata = {"table": table_number, "row": row_number, "cell": cell_number}
                        location += f" · Table {table_number}, row {row_number}, cell {cell_number}"
                    rows.append((p.text, None, kind, location))
                    block_metadata.append(metadata)
            if tracked:
                rows, block_metadata, tracked_changes = _tracked_views(tracked_paragraphs, formatting_revisions, cell_revisions)
                warnings.append(tracked_changes["summary"])
            warnings.append("DOCX anchors use body paragraph order, including table cells. Cell order does not establish how headings or merged cells qualify terms; compare the original table.")
            if has_comments:
                warnings.append("DOCX comments are not analyzed. Verify the original for additional terms or review context.")
        except ParseError:
            raise
        except (BadZipFile, Exception) as exc:
            raise ParseError("Malformed or unsupported DOCX.") from exc
    else:
        fmt = "txt"
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ParseError("Unsupported content. Use DOCX, text-based PDF, or UTF-8 plain text.") from exc
        if any(ord(c) < 32 and c not in "\n\r\t" for c in text):
            raise ParseError("Binary content is not a plain-text contract.")
        if text.lstrip().lower().startswith(("<!doctype", "<html", "<?xml", "{\\rtf", "%!ps")):
            raise ParseError("Unsupported markup format. Use UTF-8 plain text.")
        for i, line in enumerate(text.splitlines(), 1):
            if line.strip():
                rows.append((line, None, "heading" if len(line) < 80 and line.isupper() else "paragraph", f"Line {i}"))
    if not rows:
        raise ParseError("Document is empty or contains no extractable text. OCR is unsupported.")
    text, blocks = _build_blocks(rows, block_metadata, "b")
    result = dict(extraction_revision=EXTRACTION_REVISION, format=fmt, text=text, blocks=blocks, warnings=warnings, visual_check=visual_check, image_manifest=image_manifest)
    if fmt == "docx" and tracked:
        original_rows, original_metadata = tracked_changes.pop("original_rows")
        # Everything may be a proposed insertion; the original version is then empty.
        original_text, original_blocks = _build_blocks(original_rows, original_metadata, "o") if original_rows else ("", [])
        tracked_changes["views"] = {"original": {"text": original_text, "blocks": original_blocks}}
        result["tracked_changes"] = tracked_changes
    return result


def _cell_positions(body, ns):
    """Return a lookup of one-based (table, row, cell) numbers, counting each table and row once."""
    tables = {table: number for number, table in enumerate(body.iter(ns + "tbl"), 1)}
    rows, cells = {}, {}

    def position(cell):
        row = cell.getparent()
        table = row.getparent()
        if row not in rows:
            rows.update((item, number) for number, item in enumerate(table.iterchildren(ns + "tr"), 1))
        if cell not in cells:
            cells.update((item, number) for number, item in enumerate(row.iterchildren(ns + "tc"), 1))
        return tables[table], rows[row], cells[cell]
    return position


def _build_blocks(rows, block_metadata, prefix):
    if len(rows) > MAX_BLOCKS or sum(len(x[0]) for x in rows) > MAX_TEXT:
        raise ParseError("Extracted text exceeds the processing limit (300,000 characters / 5,000 blocks).")
    blocks = []
    offset = 0
    for i, (text, page, kind, location) in enumerate(rows, 1):
        blocks.append(dict(id=f"{prefix}{i}", text=text, start=offset, end=offset + len(text), page=page, kind=kind, location=location))
        if block_metadata:
            blocks[-1].update(block_metadata[i - 1])
        offset += len(text) + 2
    return "\n\n".join(x[0] for x in rows), blocks


# Tracked changes. Text follows python-docx run semantics (w:t, w:tab, w:br,
# w:cr, w:noBreakHyphen, w:ptab), plus w:delText for deleted runs. A run inside
# w:ins/w:moveTo is inserted; inside w:del/w:moveFrom it is deleted; a run inside
# both was inserted and then deleted and belongs to neither version. Row marks
# (w:trPr/w:ins|w:del) and cell marks (w:tcPr/w:cellIns|w:cellDel) apply to every
# run inside, including nested tables. w:cellMerge changes which cells are joined,
# not their words; see _merge_change. A deleted paragraph mark joins
# the paragraph with the next one in the proposed version; an inserted mark joins
# them in the original version.
TEXT_TAGS = ("br", "cr", "noBreakHyphen", "ptab", "t", "tab")


def _table_marks(elem, ns, row_tag, cell_tag):
    """Row and cell marks of one kind around a paragraph, innermost first."""
    found = []
    for ancestor in elem.iterancestors():
        path = {ns + "tr": "trPr/" + ns + row_tag, ns + "tc": "tcPr/" + ns + cell_tag}.get(ancestor.tag)
        mark = ancestor.find(ns + path) if path else None
        if mark is not None:
            found.append(mark)
    return found


def _merge_change(elem, ns, segments):
    """Describe a tracked vertical merge on the paragraph's cell.

    A merge or split moves no words, so each version keeps the cell's own text. Word
    leaves a continuation cell empty. Text inside one would be hidden in that version,
    and nothing in the file says where it belongs, so the document is refused.
    """
    cell = next((a for a in elem.iterancestors() if a.tag == ns + "tc"), None)
    mark = cell.find(ns + "tcPr/" + ns + "cellMerge") if cell is not None else None
    if mark is None:
        return None
    now, before = mark.get(ns + "vMerge"), mark.get(ns + "vMergeOrig")
    for state, keep in ((now, {"equal", "insert"}), (before, {"equal", "delete"})):
        if state == "cont" and any(s["text"].strip() for s in segments if s["kind"] in keep):
            raise ParseError("A tracked cell merge hides text in a merged table cell. Resolve that merge before upload.")
    return "merged" if now and not before else "split" if before and not now else "merge changed"


def _tracked_paragraph(elem, ns, kind, location, metadata):
    table_insert = _table_marks(elem, ns, "ins", "cellIns")
    table_delete = _table_marks(elem, ns, "del", "cellDel")
    segments = []
    for run in elem.iter(ns + "r"):
        inserted, deleted, moved, info = bool(table_insert), bool(table_delete), False, {}
        for ancestor in run.iterancestors():
            if ancestor is elem:
                break
            name = ancestor.tag[len(ns):] if ancestor.tag.startswith(ns) else ""
            if name in {"ins", "moveTo"}:
                inserted = True
            elif name in {"del", "moveFrom"}:
                deleted = True
            else:
                continue
            moved = moved or name.startswith("move")
            info.setdefault("author", ancestor.get(ns + "author"))
            info.setdefault("date", ancestor.get(ns + "date"))
        # The run's own mark names its author; otherwise the cell or row mark does.
        for mark in table_insert + table_delete:
            info.setdefault("author", mark.get(ns + "author"))
            info.setdefault("date", mark.get(ns + "date"))
        text = "".join(
            (child.text or "") if child.tag == ns + "delText" else str(child)
            for child in run if child.tag in {ns + t for t in TEXT_TAGS} | {ns + "delText"}
        )
        if not text:
            continue
        status = ("inserted_then_deleted" if inserted and deleted else "insert" if inserted
                  else "delete" if deleted else "equal")
        segment = {"kind": status, "text": text}
        if moved:
            segment["moved"] = True
        segment.update({k: v for k, v in info.items() if v})
        if segments and {k: v for k, v in segments[-1].items() if k != "text"} == {k: v for k, v in segment.items() if k != "text"}:
            segments[-1]["text"] += text
        else:
            segments.append(segment)
    mark = elem.find(ns + "pPr/" + ns + "rPr")
    merge = _merge_change(elem, ns, segments)
    cell_change = ("inserted" if any(m.tag == ns + "cellIns" for m in table_insert)
                   else "deleted" if any(m.tag == ns + "cellDel" for m in table_delete) else merge)
    return {"cell_change": cell_change, "kind": kind, "location": location, "metadata": metadata, "segments": segments,
            "parent": elem.getparent(),
            "mark_inserted": bool(table_insert) or (mark is not None and mark.find(ns + "ins") is not None),
            "mark_deleted": bool(table_delete) or (mark is not None and mark.find(ns + "del") is not None)}


def _tracked_view(paragraphs, version, prefix):
    keep = {"proposed": {"equal", "insert"}, "original": {"equal", "delete"}}[version]
    joins = "mark_deleted" if version == "proposed" else "mark_inserted"
    rows, metadata, block_for = [], [], [None] * len(paragraphs)
    unit = []
    for index, paragraph in enumerate(paragraphs):
        unit.append(index)
        following = paragraphs[index + 1] if index + 1 < len(paragraphs) else None
        if paragraph[joins] and following is not None and following["parent"] is paragraph["parent"]:
            continue
        text = "".join(s["text"] for i in unit for s in paragraphs[i]["segments"] if s["kind"] in keep)
        if text.strip():
            first = paragraphs[unit[0]]
            rows.append((text, None, first["kind"], first["location"]))
            metadata.append(first["metadata"])
            for i in unit:
                block_for[i] = f"{prefix}{len(rows)}"
        unit = []
    return rows, metadata, block_for


def _tracked_views(paragraphs, formatting_revisions, cell_revisions):
    rows, metadata, proposed_ids = _tracked_view(paragraphs, "proposed", "b")
    original_rows, original_metadata, original_ids = _tracked_view(paragraphs, "original", "o")
    counts = {"insertions": 0, "deletions": 0, "moves": 0}
    redline = []
    for paragraph, proposed_id, original_id in zip(paragraphs, proposed_ids, original_ids):
        if not paragraph["segments"]:
            continue
        for segment in paragraph["segments"]:
            if segment.get("moved"):
                counts["moves"] += segment["kind"] == "insert"
            elif segment["kind"] == "insert":
                counts["insertions"] += 1
            elif segment["kind"] in {"delete", "inserted_then_deleted"}:
                counts["deletions"] += 1
        redline.append({"location": paragraph["location"], "kind": paragraph["kind"], **paragraph["metadata"],
                        "segments": paragraph["segments"], "proposed_block": proposed_id, "original_block": original_id,
                        "cell_change": paragraph["cell_change"],
                        "paragraph_mark": "inserted" if paragraph["mark_inserted"] else "deleted" if paragraph["mark_deleted"] else None})
    summary = (f"This DOCX contains tracked changes ({counts['insertions']} insertions, {counts['deletions']} deletions, "
               f"{counts['moves']} moves). Each review analyzes one version: proposed (all changes accepted) or "
               "original (all changes rejected). Citations point to that version's text. The original file is unchanged.")
    if any(cell_revisions.values()):
        summary += (f" Table cells: {cell_revisions['cellIns']} inserted, {cell_revisions['cellDel']} deleted, "
                    f"{cell_revisions['cellMerge']} with a merge or split. Row and cell numbers count every cell in the marked-up file.")
    if formatting_revisions:
        summary += " Formatting-only revisions are not shown."
    return rows, metadata, {**counts, "cell_revisions": cell_revisions, "summary": summary, "formatting_revisions": formatting_revisions,
                            "paragraphs": redline, "original_rows": (original_rows, original_metadata)}


def document_view(document, version=None):
    """Return the document as analyzed for one text version.

    Documents without tracked changes have one version (None). Tracked DOCX
    documents must name "proposed" or "original"; the top-level text is the
    proposed version and the original version is stored separately.
    """
    tracked = document.get("tracked_changes")
    if not tracked:
        if version is not None:
            raise ValueError("This document has no tracked changes; it has one text version.")
        return document
    if version == "proposed":
        return document
    if version == "original":
        view = tracked["views"]["original"]
        if not view["blocks"]:
            raise ValueError("The original version (all tracked changes rejected) has no text to analyze.")
        return {**document, "text": view["text"], "blocks": view["blocks"]}
    raise ValueError("Choose the proposed or original version of this tracked-change document.")
