"""Build the submission .docx from report/draft_*.md using the Apart template's styles.

Usage: python report/build_docx.py report/apart_template.docx report/track3_report.md "report/PACA Track3 attribution report.docx" [AFFILIATION]
Keeps the template's title block and abstract box, replaces the author table with one centered
author line, and rebuilds the body from the markdown with the template's own heading/body formatting.
"""
import copy, os, re, shutil, struct, sys, tempfile, zipfile
from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"w": W}
q = lambda t: f"{{{W}}}{t}"
XS = "{http://www.w3.org/XML/1998/namespace}space"
HERE = os.path.dirname(os.path.abspath(__file__))


def ptext(el):
    return "".join(t.text or "" for t in el.iter(q("t")))


def main(template, md_path, out, affiliation="Independent Researcher"):
    tmp = tempfile.mkdtemp()
    zipfile.ZipFile(template).extractall(tmp)
    U = os.path.join(tmp, "word")
    doc = etree.parse(os.path.join(U, "document.xml"))
    body = doc.getroot().find("w:body", NS)
    md = open(md_path).read()

    # --- reference formatting taken from the template itself
    paras = list(body.iter(q("p")))
    h2 = next(p for p in paras if p.find(".//w:pStyle[@w:val='Heading2']", NS) is not None and ptext(p).strip().startswith("1."))
    h3 = next((p for p in paras if p.find(".//w:pStyle[@w:val='Heading3']", NS) is not None), h2)
    bodyp = next(p for p in paras if len(ptext(p)) > 200 and p.find(".//w:pStyle", NS) is None
                 and not any(a.tag == q("tbl") for a in p.iterancestors()))
    REF = {k: (copy.deepcopy(p.find("w:pPr", NS)), copy.deepcopy(p.find("w:r/w:rPr", NS))) for k, p in
           (("h2", h2), ("h3", h3), ("body", bodyp))}

    # --- title block: replace template title and author table
    title_tbl = body.find("w:tbl", NS)
    title = md.splitlines()[0].removeprefix("# ").strip()
    title_paragraph = next(p for p in title_tbl.iter(q("p")) if "Who Steered the Swarm?" in ptext(p))
    title_text = title_paragraph.find(".//w:t", NS)
    title_text.text = title
    title_text.set(XS, "preserve")
    for t in title_tbl.iter(q("tbl")):
        if t is not title_tbl and "Pranav" in ptext(t):
            anchor = next(p for p in t.iter(q("p")) if "Pranav" in ptext(p))
            rpr = copy.deepcopy(anchor.find("w:r/w:rPr", NS))
            ppr = copy.deepcopy(anchor.find("w:pPr", NS))
            new = []
            for txt in ("Pranav Dhiran", affiliation, "With", "Apart Research"):  # template author block
                p = etree.Element(q("p")); p.append(copy.deepcopy(ppr))
                r = etree.SubElement(p, q("r")); r.append(copy.deepcopy(rpr))
                e = etree.SubElement(r, q("t")); e.text = txt; e.set(XS, "preserve")
                new.append(p)
            sp = new[0].find("w:pPr/w:spacing", NS)
            if sp is not None: sp.set(q("after"), "0")
            sp = new[2].find("w:pPr/w:spacing", NS)
            if sp is not None: sp.set(q("before"), "160"); sp.set(q("after"), "0")
            for p in reversed(new): t.addnext(p)
            t.getparent().remove(t)
            break

    # --- abstract: the longest paragraph inside the title-block table (the template's abstract cell)
    abstract = re.search(r"## Abstract\s*\n(.*?)\n## ", md, re.S).group(1).strip()
    ap = max(title_tbl.iter(q("p")), key=lambda p: len(ptext(p)))
    rs = ap.findall("w:r", NS); rpr = copy.deepcopy(rs[0].find("w:rPr", NS))
    for r in rs: ap.remove(r)
    r = etree.SubElement(ap, q("r")); r.append(rpr); e = etree.SubElement(r, q("t")); e.text = abstract; e.set(XS, "preserve")

    # --- clear everything after the title block (removes the yellow guidance box), keep sectPr
    started = False
    for el in list(body):
        if el is title_tbl: started = True; continue
        if started and el.tag != q("sectPr"): body.remove(el)
    sect = body.find("w:sectPr", NS)
    for pm in doc.getroot().iter(q("pgMar")):
        if pm.get(q("gutter")) is None: pm.set(q("gutter"), "0")

    def blank():
        p = etree.Element(q("p"))
        if REF["body"][0] is not None: p.append(copy.deepcopy(REF["body"][0]))
        sect.addprevious(p)

    def para(kind, inline):
        p = etree.Element(q("p"))
        ppr, base = REF[kind]
        if ppr is not None: p.append(copy.deepcopy(ppr))
        for tok in re.split(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`)", inline):
            if not tok: continue
            b = i = False
            if tok.startswith("**"): tok, b = tok[2:-2], True
            elif tok.startswith("*"): tok, i = tok[1:-1], True
            elif tok.startswith("`"): tok = tok[1:-1]
            r = etree.SubElement(p, q("r"))
            rp = copy.deepcopy(base) if base is not None else etree.Element(q("rPr"))
            for tag in ("b", "i"):
                x = rp.find(f"w:{tag}", NS)
                if x is not None: rp.remove(x)
            if b: rp.insert(0, etree.Element(q("b")))
            if i: rp.insert(0, etree.Element(q("i")))
            r.append(rp); t = etree.SubElement(r, q("t")); t.text = tok; t.set(XS, "preserve")
        sect.addprevious(p)
        return p

    def table(rows):
        base = REF["body"][1]
        tbl = etree.Element(q("tbl")); tp = etree.SubElement(tbl, q("tblPr"))
        etree.SubElement(tp, q("tblW"), {q("w"): "5000", q("type"): "pct"})
        etree.SubElement(tp, q("jc"), {q("val"): "center"})
        bd = etree.SubElement(tp, q("tblBorders"))
        for side, sz in (("top", "8"), ("bottom", "8"), ("insideH", "2")):
            etree.SubElement(bd, q(side), {q("val"): "single", q("sz"): sz, q("space"): "0", q("color"): "808080"})
        grid = etree.SubElement(tbl, q("tblGrid"))
        lens = [max(len(r[i]) for r in rows) + 4 for i in range(len(rows[0]))]
        widths = [int(9360 * l / sum(lens)) for l in lens]
        for w_ in widths: etree.SubElement(grid, q("gridCol"), {q("w"): str(w_)})
        for ri, row in enumerate(rows):
            tr = etree.SubElement(tbl, q("tr"))
            trpr = etree.SubElement(tr, q("trPr")); etree.SubElement(trpr, q("cantSplit"))
            for ci, cell in enumerate(row):
                tc = etree.SubElement(tr, q("tc"))
                tcpr = etree.SubElement(tc, q("tcPr")); etree.SubElement(tcpr, q("tcW"), {q("w"): str(widths[ci]), q("type"): "dxa"})
                p = etree.SubElement(tc, q("p"))
                ppr = etree.SubElement(p, q("pPr"))
                if ri < len(rows) - 1: etree.SubElement(ppr, q("keepNext"))
                etree.SubElement(ppr, q("spacing"), {q("before"): "30", q("after"): "30", q("line"): "240", q("lineRule"): "auto"})
                r = etree.SubElement(p, q("r"))
                rp = copy.deepcopy(base) if base is not None else etree.Element(q("rPr"))
                for x in rp.findall("w:sz", NS) + rp.findall("w:szCs", NS): rp.remove(x)
                etree.SubElement(rp, q("sz"), {q("val"): "18"})
                if ri == 0: rp.insert(0, etree.Element(q("b")))
                r.append(rp); t = etree.SubElement(r, q("t")); t.text = cell; t.set(XS, "preserve")
        sect.addprevious(tbl)

    rels = etree.parse(os.path.join(U, "_rels/document.xml.rels"))
    os.makedirs(os.path.join(U, "media"), exist_ok=True)

    def image(fname, idx):
        src = os.path.join(HERE, fname); shutil.copy(src, os.path.join(U, "media", fname))
        rid = f"rIdFig{idx}"
        etree.SubElement(rels.getroot(), "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship",
                         Id=rid, Type=f"{R}/image", Target=f"media/{fname}")
        with open(src, "rb") as f:
            f.read(16); w, h = struct.unpack(">II", f.read(8))
        cx = int((6.3 if 'setup' in fname else 5.0) * 914400); cy = int(cx * h / w)  # setup diagram at full text width
        p = etree.Element(q("p")); ppr = etree.SubElement(p, q("pPr")); etree.SubElement(ppr, q("jc"), {q("val"): "center"})
        p.append(etree.fromstring(f'''<w:r xmlns:w="{W}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:r="{R}">
<w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{900+idx}" name="Figure {idx}"/>
<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>
<pic:nvPicPr><pic:cNvPr id="{900+idx}" name="{fname}"/><pic:cNvPicPr/></pic:nvPicPr>
<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'''))
        sect.addprevious(p)

    # --- body from markdown (everything after the abstract)
    rest = md[md.index("## 1. Introduction"):]
    blocks = re.split(r"\n\s*\n", rest)
    for blk in blocks:
        lines = [l for l in blk.strip().splitlines() if l.strip()]
        if not lines: continue
        if lines[0].startswith("|"):
            rows = [[c.strip() for c in l.strip().strip("|").split("|")] for l in lines]
            table([r for r in rows if not all(re.fullmatch(r":?-{3,}:?", c) for c in r)]); blank(); continue
        m = re.match(r"!\[Figure (\d)\]\(([^)]+)\)", lines[0])
        if m: image(m.group(2), int(m.group(1))); continue
        if lines[0].startswith("### "): para("h3", lines[0][4:]); continue
        if lines[0].startswith("## "): para("h2", lines[0][3:]); continue
        if re.match(r"\d+\. ", lines[0]):
            for l in lines: para("body", l)
            blank(); continue
        txt = " ".join(lines)
        pp = para("body", txt)
        if txt.startswith("**Table"):
            ppr = pp.find("w:pPr", NS)
            if ppr is None: ppr = etree.Element(q("pPr")); pp.insert(0, ppr)
            ppr.insert(0, etree.Element(q("keepNext")))
        else:
            blank()

    rels.write(os.path.join(U, "_rels/document.xml.rels"), xml_declaration=True, encoding="UTF-8", standalone=True)
    ctp = os.path.join(tmp, "[Content_Types].xml"); ct = open(ctp).read()
    if 'Extension="png"' not in ct:
        open(ctp, "w").write(ct.replace("<Default ", '<Default Extension="png" ContentType="image/png"/><Default ', 1))
    doc.write(os.path.join(U, "document.xml"), xml_declaration=True, encoding="UTF-8", standalone=True)
    if os.path.exists(out): os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(tmp):
            for f in files:
                full = os.path.join(root, f); z.write(full, os.path.relpath(full, tmp))
    print("wrote", out)



# ---- post-processing (formerly add_template_footer.py and add_hyperlinks.py) ----

from pathlib import Path
import sys

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor


def add_page_field(paragraph):
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instr, separate, text, end])


def add_template_footer(path: str) -> None:
    doc = Document(path)
    for section in doc.sections:
        p = section.footer.paragraphs[0]
        p.clear()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1
        run = p.add_run()
        run.font.name = "Arial"
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(110, 110, 110)
        add_page_field(p)
        run = p.add_run("  Research conducted at the Rogue AI: Early Warning & Attribution Hackathon, December 2026")
        run.font.name = "Arial"
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(110, 110, 110)
    doc.save(path)



from pathlib import Path
import re
import sys

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.run import Run

URL = re.compile(r"https?://[^\s)]+|arXiv:(\d{4}\.\d{4,5})")  # web URLs and arXiv identifiers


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
        target = f"https://arxiv.org/abs/{match.group(1)}" if match.group(1) else url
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
        link_run(paragraph, r, target)
        if after: add_run(after)


def add_hyperlinks(path: str) -> None:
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
    main(*sys.argv[1:])
    add_template_footer(sys.argv[3])
    add_hyperlinks(sys.argv[3])
