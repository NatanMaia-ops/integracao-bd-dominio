"""Synthetic ZIP preflight; read central metadata only, no member contents."""

import json
import struct
import sys
import zipfile
from pathlib import Path

MAX_FILE = 2 * 1024 * 1024 * 1024
MAX_DIRECTORY = 1024 * 1024
MAX_ENTRIES = 1000


class InvalidZip(Exception):
    pass


class LimitExceeded(Exception):
    pass


def exact(source, offset, length, size):
    if offset < 0 or length < 0 or offset + length > size:
        raise InvalidZip
    source.seek(offset)
    data = source.read(length)
    if len(data) != length:
        raise InvalidZip
    return data


def inspect(path):
    result = {'signature_hex': None, 'classification': 'invalid_input'}
    try:
        with Path(path).open('rb') as source:
            prefix = source.read(4)
            if len(prefix) != 4:
                return result
            result['signature_hex'] = prefix.hex()
            source.seek(0, 2)
            size = source.tell()
            if size > MAX_FILE:
                raise LimitExceeded
            if size < 22:
                raise InvalidZip
            end_pos = size - 22
            tail = exact(source, end_pos, 22, size)
            if tail[:4] != b'PK\x05\x06':
                raise InvalidZip
            fields = struct.unpack('<4s4H2LH', tail)
            _, disk, central_disk, disk_count, count, central_size, central_offset, comment = fields
            if end_pos + 22 + comment != size or disk or central_disk:
                raise InvalidZip
            if count == 0xffff or disk_count == 0xffff or central_size == 0xffffffff or central_offset == 0xffffffff:
                locator = exact(source, end_pos - 20, 20, size)
                sig, zip_disk, record_offset, disk_total = struct.unpack('<4sLQL', locator)
                if sig != b'PK\x06\x07' or zip_disk != 0 or disk_total != 1:
                    raise InvalidZip
                record = exact(source, record_offset, 56, size)
                sig, record_size, _, _, disk, central_disk, disk_count, count, central_size, central_offset = struct.unpack('<4sQ2H2L4Q', record)
                if sig != b'PK\x06\x06' or record_size < 44 or record_offset + 12 + record_size != end_pos - 20 or disk or central_disk:
                    raise InvalidZip
                central_end = record_offset
            else:
                central_end = end_pos
            if count != disk_count or central_offset + central_size != central_end:
                raise InvalidZip
            if count > MAX_ENTRIES or central_size > MAX_DIRECTORY:
                raise LimitExceeded
            directory = exact(source, central_offset, central_size, size)
            position = 0
            local_ranges = []
            for _ in range(count):
                if position + 46 > len(directory) or directory[position:position + 4] != b'PK\x01\x02':
                    raise InvalidZip
                compressed_size = struct.unpack_from('<L', directory, position + 20)[0]
                local_offset = struct.unpack_from('<L', directory, position + 42)[0]
                if (compressed_size == 0xffffffff or local_offset == 0xffffffff
                    or local_offset + 30 + compressed_size > central_offset):
                    raise InvalidZip
                local_ranges.append((local_offset, local_offset + 30 + compressed_size))
                name_len, extra_len, comment_len = struct.unpack_from('<3H', directory, position + 28)
                position += 46 + name_len + extra_len + comment_len
                if position > len(directory):
                    raise InvalidZip
            if position != len(directory):
                raise InvalidZip
            local_ranges.sort()
            if any(left[1] > right[0] for left, right in zip(local_ranges, local_ranges[1:])):
                raise InvalidZip
            with zipfile.ZipFile(source, 'r') as archive:
                entries = archive.infolist()
                if len(entries) != count:
                    raise InvalidZip
                result.update(classification='zip_recognized',
                              compression_methods=sorted({item.compress_type for item in entries}),
                              encryption_flag_present=any(item.flag_bits & 1 for item in entries),
                              strong_encryption_flag_present=any(item.flag_bits & 0x40 for item in entries))
    except LimitExceeded:
        result['classification'] = 'limit_exceeded'
    except (InvalidZip, zipfile.BadZipFile, struct.error, ValueError, OverflowError):
        result['classification'] = 'invalid_input'
    except OSError:
        result['classification'] = 'read_error'
    return result


if __name__ == '__main__':
    try:
        result = inspect(sys.argv[1]) if len(sys.argv) == 2 else {'signature_hex': None, 'classification': 'invalid_input'}
    except Exception:
        result = {'signature_hex': None, 'classification': 'technical_error'}
    print(json.dumps(result, sort_keys=True))
    sys.exit(0 if result['classification'] == 'zip_recognized' else 1)
