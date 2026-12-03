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
    if cleaned.startswith('/static/'):
        local_path = os.path.join(BASE_DIR, cleaned.lstrip('/'))
        if os.path.exists(local_path):
            return local_path
    elif os.path.exists(cleaned):
        return cleaned
    return None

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
    
    # Parse Markdown lines
    lines = content_md.splitlines()
    i = 0
    in_code_block = False
    code_lines = []
    
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        
        # Code block handler
        if stripped.startswith("```"):
            if in_code_block:
                # End of code block
                code_text = "\n".join(code_lines)
                code_p = doc.add_paragraph()
                code_p.paragraph_format.space_before = Pt(6)
                code_p.paragraph_format.space_after = Pt(10)
                code_p.paragraph_format.left_indent = Inches(0.2)
                code_run = code_p.add_run(code_text)
                code_run.font.name = 'Consolas'
                code_run.font.size = Pt(8.5)
                code_run.font.color.rgb = RGBColor(241, 245, 249)
                
                # Dark background for code block
                table = doc.add_table(rows=1, cols=1)
                table.alignment = WD_TABLE_ALIGNMENT.CENTER
                cell = table.cell(0, 0)
                set_cell_background(cell, "0F172A")
                cell.paragraphs[0].text = code_text
                cell.paragraphs[0].runs[0].font.name = 'Consolas'
                cell.paragraphs[0].runs[0].font.size = Pt(8.5)
                cell.paragraphs[0].runs[0].font.color.rgb = RGBColor(241, 245, 249)
                code_p._element.getparent().remove(code_p._element) # replace
                
                doc.add_paragraph().paragraph_format.space_after = Pt(4)
                code_lines = []
                in_code_block = False
            else:
                in_code_block = True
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
                parsed_rows = [[c.strip() for c in r.strip('|').split('|')] for r in data_rows]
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
                                set_cell_background(cell, "F1F5F9")
                                cell.paragraphs[0].runs[0].font.bold = True
                                cell.paragraphs[0].runs[0].font.size = Pt(9)
                            else:
                                if cell.paragraphs[0].runs:
                                    cell.paragraphs[0].runs[0].font.size = Pt(8.5)
                doc.add_paragraph().paragraph_format.space_after = Pt(8)
            continue
            
        # Image handler: ![alt](path)
        img_match = re.match(r'^!\[(.*?)\]\((.*?)\)$', stripped)
        if img_match:
            alt_text = img_match.group(1).strip()
            img_url = img_match.group(2).strip()
            local_path = resolve_image_path(img_url)
            if local_path and os.path.exists(local_path):
                try:
                    p = doc.add_paragraph()
                    p.paragraph_format.space_before = Pt(8)
                    p.paragraph_format.space_after = Pt(2)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    run = p.add_run()
                    run.add_picture(local_path, width=Inches(5.2))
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
            i += 1
            continue

        # Heading 1
        if stripped.startswith("# "):
            h = doc.add_heading(stripped[2:], level=1)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(16)
            h.style.font.color.rgb = RGBColor(30, 41, 59)
            h.paragraph_format.space_before = Pt(14)
            h.paragraph_format.space_after = Pt(6)
        # Heading 2
        elif stripped.startswith("## "):
            h = doc.add_heading(stripped[3:], level=2)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(13)
            h.style.font.color.rgb = RGBColor(71, 85, 105)
            h.paragraph_format.space_before = Pt(12)
            h.paragraph_format.space_after = Pt(4)
        # Heading 3
        elif stripped.startswith("### "):
            h = doc.add_heading(stripped[4:], level=3)
            h.style.font.name = 'Arial'
            h.style.font.size = Pt(11)
            h.style.font.color.rgb = RGBColor(99, 102, 241)
            h.paragraph_format.space_before = Pt(10)
            h.paragraph_format.space_after = Pt(3)
        # Bullet list
        elif stripped.startswith("- ") or stripped.startswith("* "):
            p = doc.add_paragraph(stripped[2:], style='List Bullet')
            p.paragraph_format.space_after = Pt(3)
            if p.runs:
                p.runs[0].font.size = Pt(9.5)
        # Numbered list
        elif re.match(r'^\d+\.\s', stripped):
            item_text = re.sub(r'^\d+\.\s', '', stripped)
            p = doc.add_paragraph(item_text, style='List Number')
            p.paragraph_format.space_after = Pt(3)
            if p.runs:
                p.runs[0].font.size = Pt(9.5)
        # Empty line
        elif not stripped:
            pass
        # Normal paragraph
        else:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(6)
            # Remove bold backticks or formatting
            clean_text = stripped.replace("**", "").replace("__", "")
            run = p.add_run(clean_text)
            run.font.name = 'Calibri'
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor(51, 65, 85)
            
        i += 1
        
    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer

class LTSSPDF(FPDF):
    def __init__(self, doc_title: str, app_name: str, doc_type: str, version: int):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.doc_title = doc_title
        self.app_name = app_name
        self.doc_type = doc_type
        self.version = version
        self.set_auto_page_break(auto=True, margin=15)
        
    def header(self):
        self.set_font("helvetica", "B", 8)
        self.set_text_color(99, 102, 241)
        self.cell(0, 8, f"LTSS KNOWLEDGE SYSTEM | {self.app_name.upper()} | {self.doc_type} (v{self.version}.0)", border=0, align="L")
        self.ln(6)
        self.set_draw_color(226, 232, 240)
        self.line(10, 16, 200, 16)
        self.ln(4)
        
    def footer(self):
        self.set_y(-12)
        self.set_font("helvetica", "", 8)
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
    pdf = LTSSPDF(title, app_name, doc_type, version)
    pdf.alias_nb_pages()
    pdf.add_page()
    
    # Title
    pdf.set_font("helvetica", "B", 18)
    pdf.set_text_color(30, 41, 59)
    pdf.multi_cell(0, 9, sanitize_pdf_text(title), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(2)
    
    # Metadata bar
    pdf.set_font("helvetica", "", 9)
    pdf.set_text_color(100, 116, 139)
    meta_str = f"Application: {app_name}  |  Type: {doc_type}  |  Version: v{version}.0  |  Exported: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}"
    pdf.cell(0, 6, sanitize_pdf_text(meta_str), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(4)
    
    lines = content_md.splitlines()
    i = 0
    in_code_block = False
    
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            pdf.ln(1)
            i += 1
            continue
            
        if in_code_block:
            pdf.set_font("courier", "", 8)
            pdf.set_text_color(226, 232, 240)
            pdf.set_fill_color(15, 23, 42)
            safe_code = sanitize_pdf_text(line)
            pdf.cell(0, 4.5, f"  {safe_code}", fill=True, new_x='LMARGIN', new_y='NEXT')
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
                parsed_rows = [[c.strip() for c in r.strip('|').split('|')] for r in data_rows]
                num_cols = max(len(r) for r in parsed_rows)
                
                pdf.ln(2)
                pdf.set_font("helvetica", "", 8)
                pdf.set_text_color(30, 41, 59)
                try:
                    with pdf.table(col_widths=None) as table:
                        for row_idx, r_cells in enumerate(parsed_rows):
                            row = table.row()
                            for c_idx in range(num_cols):
                                val = r_cells[c_idx] if c_idx < len(r_cells) else ""
                                row.cell(sanitize_pdf_text(val))
                except Exception as te:
                    print(f"Table render error in PDF export: {te}")
                pdf.ln(2)
            continue
            
        # Image handler: ![alt](path)
        img_match = re.match(r'^!\[(.*?)\]\((.*?)\)$', stripped)
        if img_match:
            alt_text = img_match.group(1).strip()
            img_url = img_match.group(2).strip()
            local_path = resolve_image_path(img_url)
            if local_path and os.path.exists(local_path):
                try:
                    pdf.ln(3)
                    img_w = min(155, pdf.epw)
                    pdf.image(local_path, w=img_w)
                    pdf.ln(1)
                    if alt_text:
                        pdf.set_font("helvetica", "I", 8)
                        pdf.set_text_color(100, 116, 139)
                        pdf.multi_cell(0, 4, sanitize_pdf_text(f"Figure: {alt_text}"), align="C", new_x='LMARGIN', new_y='NEXT')
                    pdf.ln(2)
                except Exception as ie:
                    print(f"Error adding image to pdf: {ie}")
            i += 1
            continue

        # Heading 1
        if stripped.startswith("# "):
            pdf.ln(3)
            pdf.set_font("helvetica", "B", 14)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(0, 7, sanitize_pdf_text(stripped[2:]), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Heading 2
        elif stripped.startswith("## "):
            pdf.ln(2.5)
            pdf.set_font("helvetica", "B", 12)
            pdf.set_text_color(71, 85, 105)
            pdf.multi_cell(0, 6, sanitize_pdf_text(stripped[3:]), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Heading 3
        elif stripped.startswith("### "):
            pdf.ln(2)
            pdf.set_font("helvetica", "B", 10)
            pdf.set_text_color(99, 102, 241)
            pdf.multi_cell(0, 5, sanitize_pdf_text(stripped[4:]), new_x='LMARGIN', new_y='NEXT')
            pdf.ln(1)
        # Bullet
        elif stripped.startswith("- ") or stripped.startswith("* "):
            pdf.set_font("helvetica", "", 9)
            pdf.set_text_color(51, 65, 85)
            clean = sanitize_pdf_text(stripped[2:].replace("**", ""))
            pdf.multi_cell(0, 4.5, f"  *  {clean}", new_x='LMARGIN', new_y='NEXT')
        # Numbered list
        elif re.match(r'^\d+\.\s', stripped):
            pdf.set_font("helvetica", "", 9)
            pdf.set_text_color(51, 65, 85)
            clean = sanitize_pdf_text(stripped.replace("**", ""))
            pdf.multi_cell(0, 4.5, f"   {clean}", new_x='LMARGIN', new_y='NEXT')
        elif not stripped:
            pdf.ln(1.5)
        else:
            pdf.set_font("helvetica", "", 9.5)
            pdf.set_text_color(51, 65, 85)
            clean = sanitize_pdf_text(stripped.replace("**", ""))
            pdf.multi_cell(0, 5, clean, new_x='LMARGIN', new_y='NEXT')
            
        i += 1
            
    buffer = io.BytesIO()
    pdf.output(buffer)
    buffer.seek(0)
    return buffer
