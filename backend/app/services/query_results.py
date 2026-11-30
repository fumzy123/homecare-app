"""Small response helpers shared by read-only application queries."""


def page(rows, *, limit=100, offset=0, key='items'):
    """Count before slicing; truncation means another page remains."""
    selected = rows[offset:offset + limit]
    return {key: selected, 'total_count': len(rows), 'returned_count': len(selected),
            'offset': offset, 'truncated': offset + len(selected) < len(rows)}


def fields(record, *names):
    """Explicit projections prevent ORM relationships/private fields leaking out."""
    if isinstance(record, dict):
        return {name: record.get(name) for name in names}
    return {name: getattr(record, name) for name in names}
