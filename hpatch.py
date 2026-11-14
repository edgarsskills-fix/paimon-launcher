"""Применение патчей HDiffPatch формата HDIFF13 (так HoYo раздаёт ldiff-обновления).

Реализовано по libHDiffPatch/HPatch/patch.c (sisong/HDiffPatch, MIT).
Поддерживаются несжатые патчи и патчи со сжатием zstd.
"""

from compression import zstd

import numpy as np


class PatchError(Exception):
    pass


def _uint(buf, pos, tag_bits=0):
    """hpatch_unpackUIntWithTag: старшие биты первым байтом, 7 бит на байт."""
    code = buf[pos]
    pos += 1
    value = code & ((1 << (7 - tag_bits)) - 1)
    if code & (1 << (7 - tag_bits)):
        while True:
            code = buf[pos]
            pos += 1
            value = (value << 7) | (code & 0x7F)
            if not code & 0x80:
                break
    return value, pos


def _section(diff, pos, size, compressed_size, compress_type):
    if compressed_size:
        if compress_type != b"zstd":
            raise PatchError(f"неподдерживаемое сжатие: {compress_type.decode(errors='replace')}")
        data = zstd.decompress(diff[pos:pos + compressed_size])
        if len(data) != size:
            raise PatchError("повреждённая секция патча")
        return data, pos + compressed_size
    return diff[pos:pos + size], pos + size


def apply(old, diff, out_path):
    """Применяет патч `diff` к данным `old` (bytes/mmap) и пишет результат в `out_path`."""
    diff = memoryview(diff)
    if bytes(diff[:8]) != b"HDIFF13&":
        raise PatchError("неизвестный формат патча")
    end = bytes(diff[8:72]).index(b"\0") + 8
    compress_type = bytes(diff[8:end])
    pos = end + 1

    head = []
    for _ in range(11):
        v, pos = _uint(diff, pos)
        head.append(v)
    (new_size, old_size, cover_count,
     cover_size, cover_csize, ctrl_size, ctrl_csize,
     code_size, code_csize, newdata_size, newdata_csize) = head
    if old_size != len(old):
        raise PatchError("размер исходного файла не совпадает с патчем")

    covers, pos = _section(diff, pos, cover_size, cover_csize, compress_type)
    ctrl, pos = _section(diff, pos, ctrl_size, ctrl_csize, compress_type)
    rle_code, pos = _section(diff, pos, code_size, code_csize, compress_type)
    new_data, pos = _section(diff, pos, newdata_size, newdata_csize, compress_type)
    if pos != len(diff):
        raise PatchError("лишние данные в конце патча")

    # RLE-поток «добавок» длиной в весь новый файл; к покрытым участкам прибавляется побайтно.
    delta = np.zeros(new_size, dtype=np.uint8)
    rle = np.frombuffer(rle_code, dtype=np.uint8)
    dpos = cpos = rpos = 0
    while cpos < len(ctrl):
        kind = ctrl[cpos] >> 6
        length, cpos = _uint(ctrl, cpos, 2)
        length += 1
        if kind == 1:
            delta[dpos:dpos + length] = 255
        elif kind == 2:
            delta[dpos:dpos + length] = rle[rpos]
            rpos += 1
        elif kind == 3:
            delta[dpos:dpos + length] = rle[rpos:rpos + length]
            rpos += length
        dpos += length

    old_arr = np.frombuffer(old, dtype=np.uint8)
    new_src = np.frombuffer(new_data, dtype=np.uint8)
    out = np.memmap(out_path, dtype=np.uint8, mode="w+", shape=(new_size,)) if new_size else None

    old_back = new_back = written = npos = 0
    cp = 0
    for _ in range(cover_count):
        neg = covers[cp] >> 7
        inc, cp = _uint(covers, cp, 1)
        old_back = old_back - inc if neg else old_back + inc
        copy_len, cp = _uint(covers, cp)
        length, cp = _uint(covers, cp)
        new_back += copy_len
        if new_back < written or new_back + length > new_size or old_back + length > old_size:
            raise PatchError("повреждённый список покрытий")
        if written < new_back:
            gap = new_back - written
            out[written:new_back] = new_src[npos:npos + gap]
            npos += gap
        out[new_back:new_back + length] = old_arr[old_back:old_back + length] + delta[new_back:new_back + length]
        written = new_back + length
        old_back += length
        new_back += length
    if written < new_size:
        gap = new_size - written
        out[written:] = new_src[npos:npos + gap]
        npos += gap
    if npos != len(new_src) or dpos > new_size:
        raise PatchError("патч не сошёлся с данными")
    if out is not None:
        out.flush()
        del out
    else:
        open(out_path, "wb").close()
