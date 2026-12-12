"""Turn existing literal http(s) URLs in the report into clickable DOCX links."""
from pathlib import Path
import re
import sys

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.run import Run

URL = re.compile(r"https?://[^\s)]+")


def link_run(paragraph, run, url):
    part = paragraph.part
    rid = part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rid)
    r = run._r
    parent = r.getparent()
    parent.remove(r)
    hyperlink.append(r)
    parent.append(hyperlink)


def link_urls(paragraph):
    for run in list(paragraph.runs):
        text = run.text or ""
        match = URL.search(text)
        if not match:
            continue
        before, url, after = text[:match.start()], match.group(0), text[match.end():]
        base = run._r
        parent = base.getparent()
        idx = parent.index(base)
        parent.remove(base)
        def add_run(value):
            r = OxmlElement("w:r")
            rpr = base.find(qn("w:rPr"))
            if rpr is not None: r.append(rpr)
            t = OxmlElement("w:t"); t.text = value; t.set(qn("xml:space"), "preserve")
            r.append(t); parent.insert(idx + len(list(parent)) - len(list(parent)), r)
            return Run(r, paragraph)
        if before: add_run(before)
        r = add_run(url)
        link_run(paragraph, r, url)
        if after: add_run(after)


def main(path: str) -> None:
    doc = Document(path)
    for paragraph in doc.paragraphs:
        link_urls(paragraph)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    link_urls(paragraph)
    doc.save(path)


if __name__ == "__main__":
    main(sys.argv[1])
