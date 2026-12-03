import re

def clean_label(text: str) -> str:
    """
    Safely formats and quotes a Mermaid label:
    - Strips surrounding quotes if present
    - Escapes any unescaped double quotes to single quotes
    - Wraps in double quotes
    """
    if not text:
        return '""'
    t = text.strip()
    if (t.startswith('"') and t.endswith('"')) or (t.startswith("'") and t.endswith("'")):
        t = t[1:-1].strip()
    clean = t.replace('"', "'")
    return f'"{clean}"'

def sanitize_mermaid_code(code: str) -> str:
    """
    Cleans and repairs common syntax errors in LLM-generated Mermaid diagrams:
    - Handles YAML frontmatter (--- title: ... ---) without inserting headers inside it
    - Auto-quotes unquoted node labels with special characters (slashes, parentheses, colons, dots)
    - Prevents regex clobbering where parentheses inside brackets get corrupted
    - Auto-quotes edge labels (|...|)
    - Fixes spaces in node identifiers (e.g. Amazon EKS[...] -> Amazon_EKS[...])
    - Converts illegal single arrows (A -> B) to valid flowchart arrows (A --> B)
    - Standardizes headers (graph TD, sequenceDiagram)
    - Replaces invalid characters that crash Mermaid parser
    """
    if not code:
        return ""

    lines = code.strip().splitlines()
    if not lines:
        return ""

    # Strip out any backtick markdown wrapper if accidentally passed in
    filtered_lines = [l for l in lines if not l.strip().startswith("```")]
    if not filtered_lines:
        return ""

    # Separate YAML frontmatter if present (--- ... ---)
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

    if in_fm:  # If unterminated frontmatter, restore lines
        content_lines = frontmatter_lines + content_lines
        frontmatter_lines = []

    # Determine diagram type from the first non-empty content line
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
    
    # If no recognized header, default to 'flowchart TD'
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
                # Discard duplicate headers inside the same block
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
            # Normalize subgraph headers with spaces: `subgraph My Title` -> `subgraph SG_1["My Title"]`
            m_sg = re.match(r'^(\s*)subgraph\s+(.+)$', line)
            if m_sg:
                indent = m_sg.group(1)
                sg_title = m_sg.group(2).strip()
                if '[' not in sg_title:
                    subgraph_counter += 1
                    sanitized.append(f'{indent}subgraph SG_{subgraph_counter}[{clean_label(sg_title)}]')
                else:
                    sanitized.append(line)
                continue

            if raw_trimmed == "end":
                sanitized.append(line)
                continue

            processed_line = line

            # Fix node IDs with spaces before brackets: "Amazon EKS[Label]" -> "Amazon_EKS[Label]"
            def fix_spaced_id(m):
                indent = m.group(1)
                node_id = m.group(2).strip().replace(" ", "_").replace("-", "_").replace(".", "_")
                bracket_type = m.group(3)
                rest = m.group(4)
                return f"{indent}{node_id}{bracket_type}{rest}"

            processed_line = re.sub(r'^(\s*)([A-Za-z0-9_ -]+)(\[|\(|\{\{)(.+)$', fix_spaced_id, processed_line)

            # Fix illegal single arrow in graph/flowchart: A -> B => A --> B
            processed_line = re.sub(r'(\s+)->(\s+)', r'\1-->\2', processed_line)

            # Node shapes: Match and quote properly from most specific (multi-char) to single char
            # 1. Double circle: NodeId(((Text)))
            processed_line = re.sub(r'([A-Za-z0-9_]+)\(\(\((.*?)\)\)\)', lambda m: f"{m.group(1)}((({clean_label(m.group(2))})))", processed_line)
            # 2. Circle: NodeId((Text))
            processed_line = re.sub(r'([A-Za-z0-9_]+)\(\((.*?)\)\)', lambda m: f"{m.group(1)}(({clean_label(m.group(2))}))", processed_line)
            # 3. Stadium: NodeId([Text])
            processed_line = re.sub(r'([A-Za-z0-9_]+)\(\[(.*?)\)\]', lambda m: f"{m.group(1)}([{clean_label(m.group(2))}])", processed_line)
            # 4. Cylinder: NodeId[(Text)]
            processed_line = re.sub(r'([A-Za-z0-9_]+)\[\((.*?)\)\]', lambda m: f"{m.group(1)}[({clean_label(m.group(2))})]", processed_line)
            # 5. Subroutine: NodeId[[Text]]
            processed_line = re.sub(r'([A-Za-z0-9_]+)\[\[(.*?)\]\]', lambda m: f"{m.group(1)}[[{clean_label(m.group(2))}]]", processed_line)
            # 6. Hexagon: NodeId{{Text}}
            processed_line = re.sub(r'([A-Za-z0-9_]+)\{\{(.*?)\}\}', lambda m: f"{m.group(1)}{{{{ {clean_label(m.group(2))} }}}}", processed_line)
            # 7. Square/Rectangle: NodeId[Text] (not [( or [[ )
            processed_line = re.sub(r'([A-Za-z0-9_]+)\[(?!\(|\[)([^\]\n]+)\]', lambda m: f"{m.group(1)}[{clean_label(m.group(2))}]", processed_line)
            # 8. Round: NodeId(Text) - only match if not inside brackets or preceded by ( or [
            processed_line = re.sub(r'(?<![\(\[])([A-Za-z0-9_]+)\((?!\(|\[)([^\(\)\[\]\n]+)\)', lambda m: f"{m.group(1)}({clean_label(m.group(2))})", processed_line)

            # 9. Edge labels: -->|Label| or ---|Label| or -.->|Label| or ==>|Label|
            processed_line = re.sub(r'(--+>|==+>|-\.+->|---+)\|([^|\n]+)\|', lambda m: f"{m.group(1)}|{clean_label(m.group(2))}|", processed_line)

            # Remove trailing semicolons which often cause syntax errors in Mermaid
            processed_line = processed_line.rstrip(';')

            sanitized.append(processed_line)
        elif is_sequence:
            processed_line = line
            # Normalize invalid 3+ dash arrows (--->, --->>) to valid Mermaid sequence arrows
            processed_line = re.sub(r'-{3,}>>', '-->>', processed_line)
            processed_line = re.sub(r'-{3,}>', '-->', processed_line)
            # Ensure participant names don't have spaces unless aliased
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
