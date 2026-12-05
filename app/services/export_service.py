import io
import os
import re
import datetime
from typing import Optional
import docx
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fpdf import FPDF

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def resolve_image_path(img_src: str) -> Optional[str]:
    if not img_src:
        return None
    cleaned = img_src.split('?')[0].strip()
    m = re.match(r'^/media/db/(\d+)/?$', cleaned)
    if m:
        try:
            import tempfile
            from PIL import Image
            from core.models import CompressedMedia
            from core.services.media_compression import decompress_media_bytes

            media = CompressedMedia.objects.filter(id=int(m.group(1))).first()
            if media:
                ext = os.path.splitext(media.filename)[1].lower() or ".webp"
                raw_bytes = decompress_media_bytes(media)
                if ext == ".webp":
                    png_path = os.path.join(tempfile.gettempdir(), f"ltss_export_media_{media.id}.png")
                    with Image.open(io.BytesIO(raw_bytes)) as img:
                        img.convert("RGB").save(png_path, "PNG")
                    return png_path
                cache_path = os.path.join(tempfile.gettempdir(), f"ltss_export_media_{media.id}{ext}")
                with open(cache_path, "wb") as f:
                    f.write(raw_bytes)
                return cache_path
        except Exception:
            pass
    if cleaned.startswith('/static/'):
        local_path = os.path.join(BASE_DIR, cleaned.lstrip('/'))
        if os.path.exists(local_path):
            return local_path
    elif os.path.exists(cleaned):
        return cleaned
    return None

def _extract_inline_images(text: str):
    """Extract all ![alt](url) tags anywhere in a line and return (cleaned_text, [(alt, url), ...])."""
    matches = list(re.finditer(r'!\[(.*?)\]\(([^)]+)\)', text or ''))
    if not matches:
        return text, []
    images = [(m.group(1).strip(), m.group(2).strip()) for m in matches]
    cleaned = re.sub(r'!\[(.*?)\]\(([^)]+)\)', '', text).strip()
    cleaned = re.sub(
        r'^(?:[-*>]\s*)*(?:Visual Reference|Screenshot|Figure|Diagram|Frame)\s*:\s*$',
        '',
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned, images


def _clean_inline_markdown(text: str) -> str:
    """Normalize inline markdown links, bold markers, and code spans for document export."""
    cleaned = text or ""
    cleaned = re.sub(r'\[([^\]]+)\]\(#[^)]+\)', r'\1', cleaned)
    cleaned = re.sub(r'\[([^\]]+)\]\((https?://[^)]+)\)', r'\1 (\2)', cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r'`([^`]+)`', r'\1', cleaned)
    return cleaned.strip()


def _infer_mermaid_caption(code_text: str, last_heading: str = "") -> str:
    """Derive a descriptive caption from the Mermaid diagram type and nearest section heading."""
    lines = [ln.strip() for ln in (code_text or "").splitlines() if ln.strip()]
    first_line = lines[0].lower() if lines else ""
    kind = "Diagram"
    if first_line.startswith("sequencediagram"):
        kind = "Sequence Flow"
    elif first_line.startswith("statediagram"):
        kind = "State Transition Diagram"
    elif first_line.startswith("erdiagram"):
        kind = "Data & Entity Diagram"
    elif first_line.startswith("classdiagram"):
        kind = "Structure Diagram"
    elif first_line.startswith("mindmap"):
        kind = "Concept Map"
    elif first_line.startswith("flowchart") or first_line.startswith("graph"):
        kind = "Concept & Process Flowchart"

    clean_heading = re.sub(r'^#+\s*', '', last_heading or '').strip()
    clean_heading = re.sub(r'^(?:Chapter|Section|Step|Part)\s+\d+[.:]?\s*', '', clean_heading, flags=re.IGNORECASE).strip()
    clean_heading = re.sub(r'^\d+(?:\.\d+)*[.):]?\s*', '', clean_heading).strip()
    clean_heading = _clean_inline_markdown(clean_heading)
    if clean_heading and len(clean_heading) <= 68:
        return f"Figure: {clean_heading} ({kind})"
    return f"Figure: {kind}"


def _add_docx_image(doc, alt_text: str, img_url: str, width_inches: float = 5.2):
    local_path = resolve_image_path(img_url)
    if not (local_path and os.path.exists(local_path)):
        return
    try:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(2)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(local_path, width=Inches(width_inches))
        if alt_text:
            caption_p = doc.add_paragraph()
            caption_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            caption_p.paragraph_format.space_after = Pt(8)
            cap_run = caption_p.add_run(f"Figure: {alt_text}")
            cap_run.font.name = 'Arial'
            cap_run.font.size = Pt(8.5)
            cap_run.font.italic = True
            cap_run.font.color.rgb = RGBColor(100, 116, 139)
    except Exception as ie:
        print(f"Error adding image to docx: {ie}")


def _add_pdf_image(pdf, alt_text: str, img_url: str, max_width: float = 155.0):
    local_path = resolve_image_path(img_url)
    if not (local_path and os.path.exists(local_path)):
        return
    try:
        from PIL import Image
        with Image.open(local_path) as im:
            iw, ih = im.size
        disp_w = min(max_width, pdf.epw)
        disp_h = disp_w * (ih / max(iw, 1))
        if disp_h > 190:
            disp_w = 190 * (iw / max(ih, 1))
            disp_h = 190
        if pdf.get_y() + disp_h + 14 > pdf.h - 15:
            pdf.add_page()
        pdf.ln(3)
        pdf.image(local_path, w=disp_w)
        pdf.ln(1)
        if alt_text:
            pdf.set_font("helvetica", "I", 8)
            pdf.set_text_color(100, 116, 139)
            pdf.multi_cell(0, 4, sanitize_pdf_text(f"Figure: {alt_text}"), align="C", new_x='LMARGIN', new_y='NEXT')
        pdf.ln(2)
    except Exception as ie:
        print(f"Error adding image to pdf: {ie}")


def set_cell_background(cell, fill_hex):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:color'), 'auto')
    shd.set(qn('w:fill'), fill_hex)
    tcPr.append(shd)

def markdown_to_docx(title: str, content_md: str, app_name: str, doc_type: str, version: int) -> io.BytesIO:
    doc = docx.Document()
    
    # Page Margins
    for section in doc.sections:
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)
        
    # Document Header / Brand Banner
    header = doc.add_paragraph()
    header_run = header.add_run(f"LTSS KNOWLEDGE SYSTEM | {app_name.upper()} | {doc_type} (v{version}.0)")
    header_run.font.name = 'Arial'
    header_run.font.size = Pt(8.5)
    header_run.font.color.rgb = RGBColor(99, 102, 241)
    header.paragraph_format.space_after = Pt(12)
    
    # Title
    main_title = doc.add_heading(title, level=0)
    main_title.style.font.name = 'Arial'
    main_title.style.font.size = Pt(22)
    main_title.style.font.color.rgb = RGBColor(30, 41, 59)
    main_title.paragraph_format.space_after = Pt(14)
    
    # Metadata Block
    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_after = Pt(18)
    meta_run = meta_p.add_run(
        f"Application: {app_name}  |  Document: {doc_type}  |  Version: v{version}.0  |  Exported: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )
    meta_run.font.name = 'Arial'
    meta_run.font.size = Pt(9)
    meta_run.font.color.rgb = RGBColor(100, 116, 139)
    
    # Divider
    doc.add_paragraph().paragraph_format.space_after = Pt(6)
    
    # Pre-render all Mermaid chart blocks to permanent PNGs
    mermaid_blocks_raw = [
        m.group(1).strip()
        for m in re.finditer(r"```mermaid\s*\n(.*?)```", content_md, re.DOTALL)
    ]
    chart_pngs = {}
    if mermaid_blocks_raw:
        try:
            from core.services.chart_renderer import render_mermaid_blocks_batch
            chart_pngs = render_mermaid_blocks_batch(mermaid_blocks_raw)
        except Exception as ce:
            print(f"Chart batch render error (docx): {ce}")

    # Parse Markdown lines
    lines = content_md.splitlines()
    i = 0
    in_code_block = False
    code_lang = ""
    code_lines = []
    last_heading = ""
    
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        
        # Code block handler
        if stripped.startswith("```"):
            if in_code_block:
                # End of code block
                code_text = "\n".join(code_lines)
                if code_lang == "mermaid":
                    png_path = chart_pngs.get(code_text.strip())
                    if png_path and os.path.exists(png_path):
                        try:
                            p_pic = doc.add_paragraph()
                            p_pic.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            p_pic.paragraph_format.space_before = Pt(6)
                            p_pic.paragraph_format.space_after = Pt(4)
                            p_pic.add_run().add_picture(png_path, width=Inches(6.2))
                            cap = doc.add_paragraph()
                            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            cap.paragraph_format.space_after = Pt(10)
                            cr = cap.add_run(_infer_mermaid_caption(code_text, last_heading))
                            cr.font.italic = True
                            cr.font.size = Pt(8.5)
                            cr.font.color.rgb = RGBColor(100, 116, 139)
                            code_lines = []
                            code_lang = ""
                            in_code_block = False
                            i += 1
                            continue
                        except Exception as me:
                            print(f"Error embedding chart png in docx: {me}")

                # Dark background for non-mermaid code block
                table = doc.add_table(rows=1, cols=1)
                table.alignment = WD_TABLE_ALIGNMENT.CENTER
                cell = table.cell(0, 0)
                set_cell_background(cell, "0F172A")
                cell.paragraphs[0].text = code_text
                cell.paragraphs[0].runs[0].font.name = 'Consolas'
                cell.paragraphs[0].runs[0].font.size = Pt(8.5)
                cell.paragraphs[0].runs[0].font.color.rgb = RGBColor(241, 245, 249)
                
                doc.add_paragraph().paragraph_format.space_after = Pt(4)
                code_lines = []
                code_lang = ""
                in_code_block = False
            else:
                in_code_block = True
                code_lang = stripped[3:].strip().lower()
                code_lines = []
            i += 1
            continue
            
        if in_code_block:
            code_lines.append(line)
            i += 1
            continue
            
        # Table handler
        if stripped.startswith("|") and stripped.endswith("|"):
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            
            # Filter out separator line like |---|---|
            data_rows = [r for r in table_lines if not re.match(r'^\|[\s\-:]+\|$', r) and not all(c in '|-: \t' for c in r)]
            
            if data_rows:
                parsed_rows = [[_clean_inline_markdown(c.strip()) for c in r.strip('|').split('|')] for r in data_rows]
                num_cols = max(len(r) for r in parsed_rows)
                
                table = doc.add_table(rows=len(parsed_rows), cols=num_cols)
                table.style = 'Table Grid'
                table.alignment = WD_TABLE_ALIGNMENT.CENTER
                
                for row_idx, row_data in enumerate(parsed_rows):
                    for col_idx, cell_value in enumerate(row_data):
                        if col_idx < num_cols:
                            cell = table.cell(row_idx, col_idx)
                            cell.text = cell_value
                            if row_idx == 0:
                                set_cell_background(cell, "EEF2FF")
                                if cell.paragraphs[0].runs:
                                    cell.paragraphs[0].runs[0].font.bold = True
                                    cell.paragraphs[0].runs[0].font.size = Pt(9)
                            else:
                                if cell.paragraphs[0].runs:
                                    cell.paragraphs[0].runs[0].font.size = Pt(8.5)
                doc.add_paragraph().paragraph_format.space_after = Pt(8)
            continue

        # Extract standalone OR inline images anywhere on this line
        line_text, inline_imgs = _extract_inline_images(stripped)

        # Horizontal rules
        if line_text in ("---", "***", "___"):
            if line_text:
                doc.add_paragraph().paragraph_format.space_after = Pt(4)
            i += 1
            continue

        # Heading 1
        if line_text.startswith("# "):
            last_heading = line_text[2:]
            h = doc.add_heading(_clean_inline_markdown(line_text[2:]), level=1)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(16)
            h.style.font.color.rgb = RGBColor(30, 41, 59)
            h.paragraph_format.space_before = Pt(14)
            h.paragraph_format.space_after = Pt(6)
        # Heading 2
        elif line_text.startswith("## "):
            last_heading = line_text[3:]
            h = doc.add_heading(_clean_inline_markdown(line_text[3:]), level=2)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(13)
            h.style.font.color.rgb = RGBColor(71, 85, 105)
            h.paragraph_format.space_before = Pt(12)
            h.paragraph_format.space_after = Pt(4)
        # Heading 3
        elif line_text.startswith("### "):
            last_heading = line_text[4:]
            h = doc.add_heading(_clean_inline_markdown(line_text[4:]), level=3)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(11)
            h.style.font.color.rgb = RGBColor(99, 102, 241)
            h.paragraph_format.space_before = Pt(10)
            h.paragraph_format.space_after = Pt(3)
        # Heading 4
        elif line_text.startswith("#### "):
            last_heading = line_text[5:]
            h = doc.add_heading(_clean_inline_markdown(line_text[5:]), level=4)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(10.5)
            h.style.font.color.rgb = RGBColor(51, 65, 85)
            h.paragraph_format.space_before = Pt(8)
            h.paragraph_format.space_after = Pt(2)
        # Blockquote / Callout
        elif line_text.startswith(">"):
            q_text = _clean_inline_markdown(re.sub(r'^(>\s*)+', '', line_text))
            if q_text:
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Inches(0.25)
                p.paragraph_format.space_after = Pt(4)
                run = p.add_run(q_text)
                run.font.italic = True
                run.font.size = Pt(9.5)
                run.font.color.rgb = RGBColor(71, 85, 105)
        # Bullet list
        elif line_text.startswith("- ") or line_text.startswith("* "):
            b_text = _clean_inline_markdown(line_text[2:])
            if b_text:
                p = doc.add_paragraph(b_text, style='List Bullet')
                p.paragraph_format.space_after = Pt(3)
                if p.runs:
                    p.runs[0].font.size = Pt(9.5)
        # Numbered list
        elif re.match(r'^\d+\.\s', line_text):
            item_text = _clean_inline_markdown(re.sub(r'^\d+\.\s', '', line_text))
            if item_text:
                p = doc.add_paragraph(item_text, style='List Number')
                p.paragraph_format.space_after = Pt(3)
                if p.runs:
                    p.runs[0].font.size = Pt(9.5)
        # Normal paragraph
        elif line_text:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run(_clean_inline_markdown(line_text))
            run.font.name = 'Calibri'
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor(51, 65, 85)

        for alt_text, img_url in inline_imgs:
            _add_docx_image(doc, alt_text, img_url)
            
        i += 1
        
    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer

def _find_unicode_ttf_path() -> Optional[str]:
    candidates = [
        os.environ.get("LTSS_PDF_UNICODE_FONT", "").strip(),
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def _needs_unicode_pdf(*texts: str) -> bool:
    for txt in texts:
        if txt and any(ord(ch) > 255 for ch in str(txt)):
            return True
    return False


class LTSSPDF(FPDF):
    def __init__(self, doc_title: str, app_name: str, doc_type: str, version: int, unicode_mode: bool = False):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.doc_title = doc_title
        self.app_name = app_name
        self.doc_type = doc_type
        self.version = version
        self.unicode_font = None
        if unicode_mode:
            ttf = _find_unicode_ttf_path()
            if ttf:
                try:
                    for style in ("", "B", "I", "BI"):
                        self.add_font("LTSSUni", style, ttf)
                    self.unicode_font = "LTSSUni"
                except Exception:
                    self.unicode_font = None
        self.set_auto_page_break(auto=True, margin=15)

    def pdf_font(self, family: str, style: str = "", size: float = 10):
        target_fam = self.unicode_font if self.unicode_font else family
        self.set_font(target_fam, style, size)

    def pdf_text(self, text: str) -> str:
        if self.unicode_font:
            return str(text or "")
        return sanitize_pdf_text(str(text or ""))

    def header(self):
        self.pdf_font("helvetica", "B", 8)
        self.set_text_color(99, 102, 241)
        hdr = f"LTSS KNOWLEDGE SYSTEM | {self.app_name.upper()} | {self.doc_type} (v{self.version}.0)"
        self.cell(0, 8, self.pdf_text(hdr), border=0, align="L")
        self.ln(6)
        self.set_draw_color(226, 232, 240)
        self.line(10, 16, 200, 16)
        self.ln(4)

    def footer(self):
        self.set_y(-12)
        self.pdf_font("helvetica", "", 8)
        self.set_text_color(148, 163, 184)
        self.cell(0, 8, f"Page {self.page_no()}/{{nb}}", border=0, align="C")

def sanitize_pdf_text(text: str) -> str:
    """Removes or replaces characters not representable in standard latin-1 / PDF fonts."""
    # Replace smart quotes, apostrophes, dashes
    replacements = {
        '\u2018': "'", '\u2019': "'",
        '\u201c': '"', '\u201d': '"',
        '\u2013': '-', '\u2014': '--',
        '\u2026': '...', '\u2022': '*',
        '\u00a0': ' ', '\u2192': '->',
        '\u2713': '[v]', '\u2717': '[x]'
    }
    for orig, rep in replacements.items():
        text = text.replace(orig, rep)
    # Filter remaining non-latin1 characters
    return text.encode('latin-1', 'replace').decode('latin-1')

def markdown_to_pdf(title: str, content_md: str, app_name: str, doc_type: str, version: int) -> io.BytesIO:
    uni = _needs_unicode_pdf(title, content_md, app_name)
    pdf = LTSSPDF(title, app_name, doc_type, version, unicode_mode=uni)
    pdf.alias_nb_pages()
    pdf.add_page()
    
    # Title
    pdf.pdf_font("helvetica", "B", 18)
    pdf.set_text_color(30, 41, 59)
    pdf.multi_cell(0, 9, pdf.pdf_text(title), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)
    
    # Metadata bar
    pdf.pdf_font("helvetica", "", 9)
    pdf.set_text_color(100, 116, 139)
    meta_str = f"Application: {app_name}  |  Type: {doc_type}  |  Version: v{version}.0  |  Exported: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}"
    pdf.cell(0, 6, pdf.pdf_text(meta_str), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)
    
    mermaid_blocks_raw = [
        m.group(1).strip()
        for m in re.finditer(r"```mermaid\s*\n(.*?)```", content_md, re.DOTALL)
    ]
    chart_pngs = {}
    if mermaid_blocks_raw:
        try:
            from core.services.chart_renderer import render_mermaid_blocks_batch
            chart_pngs = render_mermaid_blocks_batch(mermaid_blocks_raw)
        except Exception as ce:
            print(f"Chart batch render error (pdf): {ce}")

    from fpdf.fonts import FontFace

    lines = content_md.splitlines()
    i = 0
    in_code_block = False
    code_lang = ""
    code_lines = []
    last_heading = ""
    
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        
        if stripped.startswith("```"):
            if in_code_block:
                if code_lang == "mermaid":
                    code_text = "\n".join(code_lines).strip()
                    png_path = chart_pngs.get(code_text)
                    if png_path and os.path.exists(png_path):
                        try:
                            from PIL import Image
                            with Image.open(png_path) as cim:
                                cw, ch = cim.size
                            max_w = min(175, pdf.epw)
                            disp_h = max_w * (ch / max(cw, 1))
                            if disp_h > 205:
                                max_w = 205 * (cw / max(ch, 1))
                                disp_h = 205
                            if pdf.get_y() + disp_h + 14 > pdf.h - 15:
                                pdf.add_page()
                            pdf.ln(3)
                            pdf.image(png_path, w=max_w)
                            pdf.ln(1)
                            pdf.pdf_font("helvetica", "I", 8)
                            pdf.set_text_color(100, 116, 139)
                            pdf.multi_cell(
                                0,
                                4,
                                pdf.pdf_text(_infer_mermaid_caption(code_text, last_heading)),
                                align="C",
                                new_x='LMARGIN',
                                new_y='NEXT',
                            )
                            pdf.ln(3)
                        except Exception as me:
                            print(f"Error embedding chart png in pdf: {me}")
                    else:
                        pdf.pdf_font("courier", "", 8)
                        pdf.set_text_color(51, 65, 85)
                        for cl in code_lines:
                            pdf.multi_cell(0, 4.5, pdf.pdf_text(cl) if cl else " ", new_x='LMARGIN', new_y='NEXT')
                else:
                    pdf.pdf_font("courier", "", 8)
                    pdf.set_text_color(226, 232, 240)
                    pdf.set_fill_color(15, 23, 42)
                    for cl in code_lines:
                        safe_cl = pdf.pdf_text(cl)
                        pdf.multi_cell(0, 4.5, f"  {safe_cl}" if safe_cl else " ", fill=True, new_x='LMARGIN', new_y='NEXT')
                    pdf.ln(2)
                # Always restore clean light background & dark slate text after any code block
                pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(30, 41, 59)
                pdf.set_draw_color(226, 232, 240)
                code_lines = []
                code_lang = ""
                in_code_block = False
            else:
                in_code_block = True
                code_lang = stripped[3:].strip().lower()
                code_lines = []
            i += 1
            continue
            
        if in_code_block:
            code_lines.append(line)
            i += 1
            continue
            
        # Table handler
        if stripped.startswith("|") and stripped.endswith("|"):
            table_lines = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                table_lines.append(lines[i].strip())
                i += 1
            
            data_rows = [r for r in table_lines if not re.match(r'^\|[\s\-:]+\|$', r) and not all(c in '|-: \t' for c in r)]
            if data_rows:
                parsed_rows = [[_clean_inline_markdown(c.strip()) for c in r.strip('|').split('|')] for r in data_rows]
                num_cols = max(len(r) for r in parsed_rows)
                
                pdf.ln(2)
                pdf.pdf_font("helvetica", "", 8)
                pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(30, 41, 59)
                pdf.set_draw_color(203, 213, 225)
                try:
                    headings_style = FontFace(
                        family=pdf.unicode_font or "helvetica",
                        emphasis="B",
                        size_pt=8.5,
                        color=(30, 41, 59),
                        fill_color=(238, 242, 255),
                    )
                    with pdf.table(
                        col_widths=None,
                        width=pdf.epw,
                        text_align="LEFT",
                        padding=2,
                        headings_style=headings_style,
                        cell_fill_color=(248, 250, 252),
                        cell_fill_mode="EVEN_ROWS",
                    ) as table:
                        for row_idx, r_cells in enumerate(parsed_rows):
                            row = table.row()
                            for c_idx in range(num_cols):
                                val = r_cells[c_idx] if c_idx < len(r_cells) else ""
                                row.cell(pdf.pdf_text(val))
                except Exception as te:
                    print(f"Table render error in PDF export: {te}")
                pdf.set_fill_color(255, 255, 255)
                pdf.set_text_color(30, 41, 59)
                pdf.ln(2)
            continue

        # Extract standalone OR inline images anywhere on this line
        line_text, inline_imgs = _extract_inline_images(stripped)

        # Horizontal rules
        if line_text in ("---", "***", "___"):
            pdf.ln(1.5)
            pdf.set_draw_color(226, 232, 240)
            y_pos = pdf.get_y()
            pdf.line(10, y_pos, 200, y_pos)
            pdf.ln(3)
            i += 1
            continue

        # Heading 1
        if line_text.startswith("# "):
            last_heading = line_text[2:]
            pdf.ln(3)
            pdf.pdf_font("helvetica", "B", 14)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(0, 7, pdf.pdf_text(_clean_inline_markdown(line_text[2:])), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Heading 2
        elif line_text.startswith("## "):
            last_heading = line_text[3:]
            pdf.ln(2.5)
            pdf.pdf_font("helvetica", "B", 12)
            pdf.set_text_color(71, 85, 105)
            pdf.multi_cell(0, 6, pdf.pdf_text(_clean_inline_markdown(line_text[3:])), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Heading 3
        elif line_text.startswith("### "):
            last_heading = line_text[4:]
            pdf.ln(2)
            pdf.pdf_font("helvetica", "B", 10)
            pdf.set_text_color(99, 102, 241)
            pdf.multi_cell(0, 5, pdf.pdf_text(_clean_inline_markdown(line_text[4:])), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Heading 4
        elif line_text.startswith("#### "):
            last_heading = line_text[5:]
            pdf.ln(1.5)
            pdf.pdf_font("helvetica", "B", 9.5)
            pdf.set_text_color(51, 65, 85)
            pdf.multi_cell(0, 4.5, pdf.pdf_text(_clean_inline_markdown(line_text[5:])), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(0.5)
        # Blockquote / Callout
        elif line_text.startswith(">"):
            q_text = _clean_inline_markdown(re.sub(r'^(>\s*)+', '', line_text))
            if q_text:
                pdf.pdf_font("helvetica", "I", 9)
                pdf.set_text_color(71, 85, 105)
                pdf.multi_cell(0, 4.5, f"   | {pdf.pdf_text(q_text)}", new_x='LMARGIN', new_y='NEXT')
        # Bullet
        elif line_text.startswith("- ") or line_text.startswith("* "):
            b_text = _clean_inline_markdown(line_text[2:])
            if b_text:
                pdf.pdf_font("helvetica", "", 9)
                pdf.set_text_color(51, 65, 85)
                pdf.multi_cell(0, 4.5, f"  *  {pdf.pdf_text(b_text)}", new_x='LMARGIN', new_y='NEXT')
        # Numbered list
        elif re.match(r'^\d+\.\s', line_text):
            n_text = _clean_inline_markdown(line_text)
            if n_text:
                pdf.pdf_font("helvetica", "", 9)
                pdf.set_text_color(51, 65, 85)
                pdf.multi_cell(0, 4.5, f"   {pdf.pdf_text(n_text)}", new_x='LMARGIN', new_y='NEXT')
        elif not line_text:
            if not inline_imgs:
                pdf.ln(1.5)
        else:
            pdf.pdf_font("helvetica", "", 9.5)
            pdf.set_text_color(51, 65, 85)
            pdf.multi_cell(0, 5, pdf.pdf_text(_clean_inline_markdown(line_text)), new_x='LMARGIN', new_y='NEXT')

        for alt_text, img_url in inline_imgs:
            _add_pdf_image(pdf, alt_text, img_url)
            
        i += 1
            
    buffer = io.BytesIO()
    pdf.output(buffer)
    buffer.seek(0)
    return buffer


def generate_certificate_pdf(
    learner_name: str,
    course_title: str,
    domain: str,
    certificate_code: str,
    score_percent: float,
    pass_percentage: int,
    issued_date_str: str,
    modules_summary: str = "",
    cert_heading: str = "Certificate of Completion",
    cert_intro: str = "This certifies that",
    cert_body: str = "has successfully completed all instructional video sessions, transcripts, Technical SOPs, TUD architecture guides, and passed the certification assessment for",
) -> io.BytesIO:
    """Render an executive A4 landscape completion certificate PDF for verified LTSS course graduates."""
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    uni_font = None
    if _needs_unicode_pdf(learner_name, course_title, domain, modules_summary, cert_heading, cert_intro, cert_body):
        ttf = _find_unicode_ttf_path()
        if ttf:
            try:
                for st in ("", "B", "I", "BI"):
                    pdf.add_font("LTSSUni", st, ttf)
                uni_font = "LTSSUni"
            except Exception:
                uni_font = None

    def _cf(style: str = "", size: float = 10):
        pdf.set_font(uni_font or "helvetica", style, size)

    def _ct(val: str) -> str:
        return str(val or "") if uni_font else sanitize_pdf_text(str(val or ""))

    pdf.set_auto_page_break(auto=False)
    pdf.add_page()

    # Soft gallery backdrop + outer indigo frame + inner gold accent border
    pdf.set_fill_color(248, 250, 252)
    pdf.rect(0, 0, 297, 210, "F")

    pdf.set_draw_color(55, 48, 163)
    pdf.set_line_width(1.2)
    pdf.rect(10, 10, 277, 190)

    pdf.set_draw_color(217, 119, 6)
    pdf.set_line_width(0.45)
    pdf.rect(14, 14, 269, 182)

    # Top verification pill
    pdf.set_xy(14, 24)
    _cf("B", 10)
    pdf.set_text_color(79, 70, 229)
    pdf.cell(
        269,
        7,
        _ct("LTSS.AI  |  TECHNICAL KNOWLEDGE & CERTIFICATION ACADEMY"),
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )

    # Certificate headline
    pdf.set_xy(14, 36)
    _cf("B", 26)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(269, 14, _ct(cert_heading), align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(24, 53)
    _cf("", 11.5)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(
        249,
        7,
        _ct(cert_intro),
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )

    # Recipient Name
    pdf.set_xy(24, 65)
    _cf("B", 24)
    pdf.set_text_color(30, 58, 138)
    pdf.cell(
        249,
        13,
        _ct(learner_name or "Verified Learner"),
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )

    # Subtle underline under learner name
    pdf.set_draw_color(203, 213, 225)
    pdf.set_line_width(0.4)
    pdf.line(74, 81, 223, 81)

    pdf.set_xy(24, 88)
    _cf("", 11)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(
        249,
        7,
        _ct(cert_body)[:105],
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )

    # Course Title Box
    pdf.set_fill_color(238, 242, 255)
    pdf.set_draw_color(199, 210, 254)
    pdf.rect(34, 100, 229, 30, "DF")

    pdf.set_xy(38, 104)
    _cf("B", 16)
    pdf.set_text_color(30, 41, 59)
    pdf.cell(221, 9, _ct(course_title), align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(38, 115)
    _cf("", 10.5)
    pdf.set_text_color(79, 70, 229)
    subline = f"Domain: {domain or 'Enterprise Systems'}   |   Score: {score_percent:.1f}% (Pass Threshold: {pass_percentage}%)"
    pdf.cell(221, 7, _ct(subline), align="C", new_x="LMARGIN", new_y="NEXT")

    if modules_summary:
        pdf.set_xy(30, 136)
        _cf("I", 9.5)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(237, 6, _ct(modules_summary), align="C", new_x="LMARGIN", new_y="NEXT")

    # Footer metadata: Date left, Seal center, Credential ID right
    pdf.set_draw_color(148, 163, 184)
    pdf.line(36, 168, 102, 168)
    pdf.line(195, 168, 261, 168)

    pdf.set_xy(36, 170)
    _cf("B", 9.5)
    pdf.set_text_color(30, 41, 59)
    pdf.cell(66, 5, _ct(issued_date_str), align="C")
    pdf.set_xy(36, 176)
    _cf("", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(66, 5, "DATE OF ISSUE", align="C")

    # Center verified seal badge
    pdf.set_fill_color(55, 48, 163)
    pdf.ellipse(134, 152, 29, 29, "F")
    pdf.set_xy(134, 161)
    _cf("B", 8.5)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(29, 5, "VERIFIED", align="C")
    pdf.set_xy(134, 167)
    _cf("", 7)
    pdf.cell(29, 4, f"{score_percent:.0f}% PASS", align="C")

    pdf.set_xy(195, 170)
    _cf("B", 9.5)
    pdf.set_text_color(30, 41, 59)
    pdf.cell(66, 5, _ct(certificate_code), align="C")
    pdf.set_xy(195, 176)
    _cf("", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(66, 5, "VERIFICATION ID", align="C")

    buffer = io.BytesIO()
    pdf.output(buffer)
    buffer.seek(0)
    return buffer
