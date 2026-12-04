"""Read a single bounded protobuf field without platform assumptions."""

class WireError(ValueError):
    """An intentionally content-free protobuf failure reason."""


def _varint(data, offset):
    value = 0
    for index in range(10):
        if offset >= len(data):
            raise WireError('truncated_varint')
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise WireError('varint_overflow')
        value |= (byte & 127) << (7 * index)
        if not byte & 128:
            if index and byte == 0:
                raise WireError('noncanonical_varint')
            return value, offset
    raise WireError('varint_overflow')


def read_field(data, offset):
    tag, offset = _varint(data, offset)
    number, wire = tag >> 3, tag & 7
    if not 1 <= number <= (1 << 29) - 1:
        raise WireError('invalid_field_number')
    if wire == 0:
        value, offset = _varint(data, offset)
        return number, wire, value, offset
    if wire in (1, 5):
        size = 8 if wire == 1 else 4
        if size > len(data) - offset:
            raise WireError('truncated_fixed')
    elif wire == 2:
        size, offset = _varint(data, offset)
        if size > len(data) - offset:
            raise WireError('truncated_bytes')
    else:
        raise WireError('unsupported_wire')
    end = offset + size
    return number, wire, data[offset:end], end
