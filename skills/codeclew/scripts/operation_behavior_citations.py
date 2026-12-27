"""Bind operation components to byte ranges of their admitted source excerpts."""

from collections import defaultdict


class Region:
    def __init__(self, ref, row):
        self.raw = row['text'].encode()
        self.first, self.last = row['startLine'], row['endLine']
        self.identity, self.start = ('region', ref), 0
        self.lines = []
        offset = 0
        for line in self.raw.split(b'\n'):
            clean = line.removesuffix(b'\r')
            self.lines.append((clean, offset, min(len(self.raw), offset + len(line) + 1)))
            offset += len(line) + 1

    def span(self, start, stop, first, last):
        if (type(start) is not int or type(stop) is not int or not 0 <= start < stop <= len(self.raw)
                or any(offset < len(self.raw) and self.raw[offset] & 0xC0 == 0x80 for offset in (start, stop))):
            return None
        low = max(first, self.first) - self.first
        high = min(last, self.last, self.first + len(self.lines) - 1) - self.first
        if low <= high:
            start = max(start, self.lines[low][1])
            stop = min(stop, self.lines[high][2])
            if start < stop:
                return self.start + start, self.start + stop


class CitationIndex:
    def __init__(self, catalog):
        ranges = catalog.get('sourceRanges')
        bindings = catalog.get('citations')
        self.lines, self.spans = defaultdict(dict), defaultdict(lambda: defaultdict(list))
        if not isinstance(ranges, dict) or not isinstance(bindings, dict):
            return
        regions = {}
        for ref, row in ranges.items():
            view = Region(ref, row)
            regions[ref] = view
            file = row['file']
            for line, (raw, offset, following) in enumerate(view.lines, view.first):
                if line > view.last:
                    break
                positions = self.lines[file].setdefault((line, raw), defaultdict(set))
                positions[view.identity, view.start + offset].add(view.start + following)
        for alias, binding in bindings.items():
            if not isinstance(binding, dict):
                continue
            refs = binding.get('regions') or [binding.get('region')]
            for ref in refs:
                if region := regions.get(ref):
                    span = region.span(0, len(region.raw), region.first, region.last)
                    if span:
                        self.spans[region.identity][span].append(alias)

    def cites(self, file, first, lines, start_byte, end_byte):
        """Use visible bytes at the component's retained positions, including intervening line breaks."""
        if not lines or not (0 <= start_byte <= len(lines[0]) and 0 <= end_byte <= len(lines[-1])):
            return ()
        if not (known := self.lines.get(file)):
            return ()
        starts = []
        for line, content in enumerate(lines, first):
            if len(positions := known.get((line, content), ())) != 1:
                return ()
            ((identity, offset), following), = positions.items()
            if starts and (identity != origin or offset not in end_of_line):
                return ()
            origin, end_of_line = identity, following
            starts.append(offset)
        start, end = starts[0] + start_byte, starts[-1] + end_byte
        if (start >= end
                or any(offset < len(line) and line[offset] & 0xC0 == 0x80
                       for line, offset in ((lines[0], start_byte), (lines[-1], end_byte)))):
            return ()
        intervals = self.spans.get(origin, {})
        exact = [(high - low, low, high) for low, high in intervals if low <= start < end <= high]
        if exact:
            _, low, high = min(exact)
            return sorted(set(intervals[low, high]))
        chosen = []
        frontier = start
        while frontier < end:
            covering = [(min(high, end), -(high - low), low, high)
                        for low, high in intervals if low <= frontier < high]
            if not covering:
                return ()
            _, _, low, high = max(covering)
            chosen.extend(sorted(intervals[low, high]))
            frontier = high
        return list(dict.fromkeys(chosen))
