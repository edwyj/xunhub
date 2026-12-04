"""Conservative line-level comparison of successive local OCR frames.

This is a UI observation cursor, not platform message deduplication. It keeps
repeated lines, does not infer senders/timestamps, and never promotes a changed
or unmatched screen to a confident live increment.
"""


def _lines(text):
    result = [line.rstrip() for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    while result and not result[0].strip():
        result.pop(0)
    while result and not result[-1].strip():
        result.pop()
    return result


def _reliable_overlap(lines):
    nonblank = [line for line in lines if line.strip()]
    return (len(nonblank) >= 3 and len(set(nonblank)) >= 2
            and sum(len(line.strip()) for line in nonblank) >= 24)


class OCRCursor:
    """Compare frames and return ``{'content': str, 'kind': str}``.

    ``baseline`` and ``uncertain`` return the whole normalized frame, allowing
    callers to save it for review without treating it as a new live notice.
    ``increment`` returns only appended lines. ``unchanged`` returns no content.
    Empty frames do not replace the last nonempty reference frame. An uncertain
    nonempty frame becomes the reference so subsequent stable appends recover.
    """

    def __init__(self):
        self._previous = None

    def observe(self, text):
        current = _lines(text)
        whole = '\n'.join(current)
        if self._previous is None:
            if current:
                self._previous = current
            return {'content': whole, 'kind': 'baseline'}
        if not current:
            return {'content': '', 'kind': 'uncertain'}
        previous = self._previous
        self._previous = current
        if current == previous:
            return {'content': '', 'kind': 'unchanged'}

        # Stable full-screen prefix: genuine repeated appended lines survive.
        if len(current) > len(previous) and current[:len(previous)] == previous:
            if _reliable_overlap(previous):
                return {'content': '\n'.join(current[len(previous):]), 'kind': 'increment'}
            return {'content': whole, 'kind': 'uncertain'}

        # Use the longest exact suffix/prefix match, never a weaker shorter
        # match after discovering truncation or an ambiguous repeated block.
        for size in range(min(len(previous), len(current)), 0, -1):
            overlap = current[:size]
            if previous[-size:] != overlap:
                continue
            occurrences = sum(previous[start:start + size] == overlap
                              for start in range(len(previous) - size + 1))
            if (size < len(current) and _reliable_overlap(overlap) and occurrences == 1):
                return {'content': '\n'.join(current[size:]), 'kind': 'increment'}
            break
        return {'content': whole, 'kind': 'uncertain'}
