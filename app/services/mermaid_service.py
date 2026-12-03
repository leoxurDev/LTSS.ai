import re

_HTML_TAG_SAFE_BREAK = re.compile(r'<(/?br\s*/?)>', re.IGNORECASE)


def clean_label(text: str) -> str:
    """
    Safely formats and quotes a Mermaid label:
    - Strips surrounding quotes if present
    - Converts any inner double quotes to single quotes so Mermaid never breaks mid-label
    - Escapes HTML tags (except <br>/<br/>) so <style>/<p>/<script> inside labels never inject DOM tags
    - Wraps cleanly in double quotes
    """
    if not text:
        return '""'
    t = text.strip()
    if len(t) >= 2 and ((t.startswith('"') and t.endswith('"')) or (t.startswith("'") and t.endswith("'"))):
        t = t[1:-1].strip()
    clean = t.replace('"', "'")
    # Preserve literal <br> linebreaks, escape any other <tag> like <style>, <p>, <link>
    clean = _HTML_TAG_SAFE_BREAK.sub('@@BR@@', clean)
    clean = clean.replace('<', '&lt;').replace('>', '&gt;')
    clean = clean.replace('@@BR@@', '<br/>')
    return f'"{clean}"'


_NODE_DELIMS = [
    ("(((", ")))"),
    ("([", "])"),
    ("[(", ")]"),
    ("[[", "]]"),
    ("((", "))"),
    ("{{", "}}"),
    ("[", "]"),
    ("(", ")"),
    ("{", "}"),
]


def _find_matching_close(line: str, inner_start: int, open_d: str, close_d: str) -> int:
    """Locate the closing node delimiter respecting nested brackets and quoted text."""
    single_open = open_d[-1]
    single_close = close_d[0]
    depth = 1
    in_quotes = False
    i = inner_start
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == '"' and (i == 0 or line[i - 1] != '\\'):
            # Only treat '"' as closing the label quote if close_d immediately follows (with optional whitespace)
            if in_quotes:
                rest = line[i + 1:].lstrip()
                if rest.startswith(close_d):
                    in_quotes = False
            elif line[inner_start:i].strip() == "":
                in_quotes = True
        if not in_quotes:
            if close_d and line.startswith(close_d, i) and depth == 1:
                return i
            if single_open != single_close:
                if ch == single_open:
                    depth += 1
                elif ch == single_close:
                    depth -= 1
                    if depth == 0 and line.startswith(close_d, i):
                        return i
        i += 1
    # Fallback search for close_d directly
    return line.find(close_d, inner_start)


def _sanitize_flowchart_line(line: str) -> str:
    """Token-aware scanner for Mermaid graph/flowchart lines preventing nested paren/quote corruption."""
    trimmed = line.strip()
    if any(
        trimmed.startswith(kw)
        for kw in ("style ", "classDef ", "class ", "linkStyle ", "click ", "direction ", "subgraph ", "end")
    ):
        return line.rstrip(";")

    out: list = []
    i = 0
    n = len(line)
    while i < n:
        # Match whitespace + single arrow ` -> ` outside nodes
        if line[i] == " ":
            m_arr = re.match(r'^(\s+)->(\s+)', line[i:])
            if m_arr:
                out.append(f"{m_arr.group(1)}-->{m_arr.group(2)}")
                i += len(m_arr.group(0))
                continue

        # Edge labels: -->|Label| / -.->|Label| / ==>|Label| / ---|Label|
        m_edge = re.match(r'^(--+>|==+>|-\.+->|---+)\|([^|\n]+)\|', line[i:])
        if m_edge:
            out.append(f"{m_edge.group(1)}|{clean_label(m_edge.group(2))}|")
            i += len(m_edge.group(0))
            continue

        # Node identifier + shape opener (only if preceded by start, whitespace, or edge symbol)
        if i == 0 or line[i - 1] in " \t|>;(":
            m_node = re.match(r'^([A-Za-z0-9_][A-Za-z0-9_ .-]*?)(\(\(\(|\(\[|\[\(|\[\[|\(\(|\{\{|\[|\(|\{)', line[i:])
            if m_node:
                raw_id = m_node.group(1).strip()
                open_d = m_node.group(2)
                # Ensure keywords like 'subgraph' aren't parsed as node IDs
                if raw_id and raw_id.lower() not in ("subgraph", "style", "classdef"):
                    close_d = next(cd for od, cd in _NODE_DELIMS if od == open_d)
                    inner_start = i + len(m_node.group(0))
                    close_idx = _find_matching_close(line, inner_start, open_d, close_d)
                    if close_idx != -1:
                        clean_id = re.sub(r'[\s\-.]+', '_', raw_id).strip('_') or raw_id
                        inner_raw = line[inner_start:close_idx]
                        out.append(f"{clean_id}{open_d}{clean_label(inner_raw)}{close_d}")
                        i = close_idx + len(close_d)
                        continue

        out.append(line[i])
        i += 1

    return "".join(out).rstrip(";")


def sanitize_mermaid_code(code: str) -> str:
    """
    Cleans and repairs common syntax errors in LLM-generated Mermaid diagrams:
    - Handles YAML frontmatter (--- title: ... ---) without inserting headers inside it
    - Bracket-aware scanner auto-quotes node labels without clobbering nested parentheses or quotes
    - Escapes non-<br> HTML tags inside labels so <style>/<p>/<script> never break Mermaid SVG rendering
    - Auto-quotes edge labels (|...|)
    - Fixes spaces in node identifiers (e.g. Amazon EKS[...] -> Amazon_EKS[...])
    - Converts illegal single arrows (A -> B) to valid flowchart arrows (A --> B)
    """
    if not code:
        return ""

    lines = code.strip().splitlines()
    if not lines:
        return ""

    filtered_lines = [l for l in lines if not l.strip().startswith("```")]
    if not filtered_lines:
        return ""

    frontmatter_lines = []
    content_lines = []
    in_fm = False

    for idx, l in enumerate(filtered_lines):
        stripped = l.strip()
        if idx == 0 and stripped == "---":
            in_fm = True
            frontmatter_lines.append(l)
            continue
        if in_fm:
            frontmatter_lines.append(l)
            if stripped == "---":
                in_fm = False
            continue
        content_lines.append(l)

    if in_fm:
        content_lines = frontmatter_lines + content_lines
        frontmatter_lines = []

    first_code_line = ""
    for l in content_lines:
        s = l.strip()
        if s and not s.startswith("%%"):
            first_code_line = s
            break

    known_headers = [
        "graph", "flowchart", "sequenceDiagram", "classDiagram",
        "stateDiagram", "stateDiagram-v2", "erDiagram", "gantt", "pie", "gitGraph"
    ]
    is_sequence = "sequenceDiagram" in first_code_line
    is_graph = any(first_code_line.startswith(prefix) for prefix in ["graph", "flowchart"])

    if not any(first_code_line.startswith(h) for h in known_headers):
        content_lines.insert(0, "flowchart TD")
        is_graph = True

    sanitized = []
    seen_header = False
    subgraph_counter = 0

    for line in content_lines:
        raw_trimmed = line.strip()
        if not raw_trimmed or raw_trimmed.startswith("%%"):
            sanitized.append(line)
            continue

        if any(raw_trimmed.startswith(h) for h in known_headers):
            if seen_header:
                continue
            seen_header = True
            if raw_trimmed.startswith("graph") or raw_trimmed.startswith("flowchart"):
                parts = raw_trimmed.split()
                if len(parts) == 1:
                    sanitized.append(f"{parts[0]} TD")
                    continue
            sanitized.append(line)
            continue

        if is_graph:
            m_sg = re.match(r'^(\s*)subgraph\s+(.+)$', line)
            if m_sg:
                indent = m_sg.group(1)
                sg_title = m_sg.group(2).strip()
                if '[' not in sg_title:
                    subgraph_counter += 1
                    sanitized.append(f'{indent}subgraph SG_{subgraph_counter}[{clean_label(sg_title)}]')
                else:
                    # Also ensure already-bracketed subgraph title has clean quotes
                    m_sg_br = re.match(r'^([A-Za-z0-9_]+)\s*\[(.*)\]\s*$', sg_title)
                    if m_sg_br:
                        sanitized.append(f'{indent}subgraph {m_sg_br.group(1)}[{clean_label(m_sg_br.group(2))}]')
                    else:
                        sanitized.append(line)
                continue

            if raw_trimmed == "end":
                sanitized.append(line)
                continue

            sanitized.append(_sanitize_flowchart_line(line))
        elif is_sequence:
            processed_line = line
            processed_line = re.sub(r'-{3,}>>', '-->>', processed_line)
            processed_line = re.sub(r'-{3,}>', '-->', processed_line)
            m_part = re.match(r'^(\s*participant\s+)([A-Za-z0-9_]+)(\s+as\s+.+)?$', processed_line)
            if not m_part and processed_line.strip().startswith("participant "):
                parts = processed_line.strip().split(" ", 2)
                if len(parts) >= 2 and " as " not in processed_line:
                    alias = re.sub(r'[^A-Za-z0-9_]', '_', parts[1])
                    processed_line = f"    participant {alias} as {clean_label(parts[1])}"

            sanitized.append(processed_line)
        else:
            sanitized.append(line)

    result = []
    if frontmatter_lines:
        result.extend(frontmatter_lines)
    result.extend(sanitized)
    return "\n".join(result)


def sanitize_markdown_mermaid(markdown_text: str) -> str:
    """
    Locates all ```mermaid ... ``` blocks inside a markdown document and sanitizes them.
    """
    if not markdown_text or "```mermaid" not in markdown_text:
        return markdown_text

    pattern = re.compile(r'```mermaid\s*\n([\s\S]*?)```', re.MULTILINE)

    def replacer(match):
        inner_code = match.group(1)
        cleaned = sanitize_mermaid_code(inner_code)
        return f"```mermaid\n{cleaned}\n```"

    return pattern.sub(replacer, markdown_text)
