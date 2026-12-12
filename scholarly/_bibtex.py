"""Read and write the entry format used by the publication parser."""

import bibtexparser


_USES_BIBTEX_V2 = hasattr(bibtexparser, 'parse_string')

if _USES_BIBTEX_V2:
    from bibtexparser.model import Entry, Field, String
else:
    from bibtexparser.bibdatabase import BibDatabase
    from bibtexparser.bparser import BibTexParser


_STANDARD_TYPES = frozenset((
    'article', 'book', 'booklet', 'conference', 'inbook', 'incollection',
    'inproceedings', 'manual', 'mastersthesis', 'misc', 'phdthesis',
    'proceedings', 'techreport', 'unpublished',
))
_MONTHS = (
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December',
)


def _value_parts(value):
    """Split a field on concatenation operators outside its literals."""
    start = depth = 0
    quoted = escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
        elif depth == 0:
            if char == '"':
                quoted = not quoted
            elif char == '#' and not quoted:
                yield value[start:index].strip()
                start = index + 1
    yield value[start:].strip()


def _resolve_value(value, strings):
    parts = []
    for token in _value_parts(value):
        if token.startswith(('{', '"')):
            first, *continuation = token[1:-1].split('\n')
            parts.append('\n'.join([first, *(line.lstrip() for line in continuation)]))
        elif token.isdecimal():
            parts.append(token)
        else:
            parts.append(strings[token.lower()])
    return ''.join(parts)


def _v2_entries(bibtex):
    # Resolve expressions before removing delimiters so quoted and braced
    # text stays literal. Apply definitions in order as the v1 parser does.
    library = bibtexparser.parse_string(bibtex, parse_stack=[])
    strings = {month[:3].lower(): month for month in _MONTHS}
    for block in library.blocks:
        if isinstance(block, String):
            strings[block.key.lower()] = _resolve_value(block.value, strings)
        elif isinstance(block, Entry) and block.entry_type.lower() in _STANDARD_TYPES:
            # Match v1 by keeping the first value for duplicate fields.
            fields = {
                field.key.lower(): _resolve_value(field.value, strings)
                for field in reversed(block.fields)
            }
            fields.update(ENTRYTYPE=block.entry_type.lower(), ID=block.key)
            yield fields


def parse_entry(bibtex):
    if _USES_BIBTEX_V2:
        entries = list(_v2_entries(bibtex))
    else:
        entries = bibtexparser.loads(bibtex, BibTexParser(common_strings=True)).entries
    if not entries:
        raise ValueError('The BibTeX response contains no entries.')
    return entries[-1]


def format_entry(entry):
    if not _USES_BIBTEX_V2:
        database = BibDatabase()
        database.entries = [entry]
        return bibtexparser.dumps(database)

    fields = [Field(key, entry[key]) for key in sorted(entry) if key not in ('ENTRYTYPE', 'ID')]
    library = bibtexparser.Library([Entry(entry['ENTRYTYPE'], entry['ID'], fields)])
    bibtex_format = bibtexparser.BibtexFormat()
    bibtex_format.indent = ' '
    return bibtexparser.write_string(library, bibtex_format=bibtex_format)
