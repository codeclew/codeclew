"""Keep profile questions within the excerpts shown on the page."""

from collections import Counter


def profile_fragments(variants, ranges, fragments, maximum):
    """Treat separate source ranges independently, even when their line numbers touch."""
    blocked = {line for line, candidates in variants.items() if len(candidates) > 1}
    omitted = Counter()
    if blocked:
        omitted['AMBIGUOUS_SOURCE_LINE'] += len(blocked)
    source_lines = sorted(variants)
    gaps = sum(right > left + 1 for left, right in zip(source_lines, source_lines[1:]))
    if gaps:
        omitted['SOURCE_GAP'] += gaps
    unique = set()
    for _, _, rows in ranges:
        visible = {line: {text} for line, text in rows.items()
                   if line not in blocked and text in variants.get(line, ())}
        chunks, issues = fragments(visible)
        omitted.update(issues)
        unique.update(chunks)
    total, retained = 0, []
    for first, raw in sorted(unique):
        total += len(raw.encode())
        if total > maximum:
            omitted['SOURCE_FILE_BYTE_LIMIT'] += 1
            break
        retained.append((first, raw, False))
    return retained, omitted
