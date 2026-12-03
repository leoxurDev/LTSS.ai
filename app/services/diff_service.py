import difflib

def calculate_diff(old_content: str, new_content: str) -> dict:
    old_lines = old_content.splitlines(keepends=True)
    new_lines = new_content.splitlines(keepends=True)
    
    diff = list(difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile="Previous Version",
        tofile="New Revision",
        n=3
    ))
    
    diff_text = "".join(diff)
    
    # Calculate quick stats
    additions = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
    deletions = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
    
    summary = f"+{additions} lines added, -{deletions} lines removed"
    if additions == 0 and deletions == 0:
        summary = "No textual changes"
        
    return {
        "diff_text": diff_text,
        "additions": additions,
        "deletions": deletions,
        "summary": summary
    }

def format_diff_html(diff_text: str) -> str:
    if not diff_text:
        return "<p class='text-gray-500 italic'>No changes detected.</p>"
    
    html = ['<div class="diff-container font-mono text-xs overflow-x-auto p-4 bg-slate-900 rounded-lg text-slate-200">']
    for line in diff_text.splitlines():
        line_escaped = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if line.startswith("+++") or line.startswith("---"):
            html.append(f'<div class="text-indigo-400 font-semibold">{line_escaped}</div>')
        elif line.startswith("@@"):
            html.append(f'<div class="text-amber-400 bg-amber-950/40 py-0.5">{line_escaped}</div>')
        elif line.startswith("+"):
            html.append(f'<div class="text-emerald-400 bg-emerald-950/40 py-0.5">{line_escaped}</div>')
        elif line.startswith("-"):
            html.append(f'<div class="text-rose-400 bg-rose-950/40 py-0.5">{line_escaped}</div>')
        else:
            html.append(f'<div class="text-slate-400 py-0.5">{line_escaped}</div>')
    html.append('</div>')
    return "\n".join(html)
