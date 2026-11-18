# -*- coding: utf-8 -*-
"""老式 Word .doc（Word 97-2003，OLE2/CFB + 二进制流）正文提取，纯标准库。

为什么单独一个模块：.doc 不是 zip（那是 .docx），而是 OLE2 复合文档，
正文藏在一堆 sector 里，要经 CFB 目录 → FIB → CLX piece table 才能取到。
桌面包用的是 embeddable 纯标准库 Python，装不了 olefile/python-docx，
所以这里手写一个够用的最小实现，只负责「把正文文本读出来」，
章节切分/角色对白仍由 parse_script_docx 同一套逻辑处理，保证各格式口径一致。

算法参考 MS-CFB / MS-DOC 公开规范：
  · CFB：header → FAT → 目录项 →（小流走 miniFAT）→ 流字节
  · Word：WordDocument 流的 FIB 拿 fcClx/lcbClx 与 fcMin/fcMac；
          0Table/1Table 流的 CLX → Pcdt → PlcPcd（piece table）定位正文；
          每片按 fCompressed 决定 cp1252（压缩，fc/2）或 utf-16le。
"""
import os
import struct

_SECTOR = 512
_FREESECT = 0xFFFFFFFF
_ENDOFCHAIN = 0xFFFFFFFE
_FATSECT = 0xFFFFFFFD
_NOSTREAM = 0xFFFFFFFF


def _u16(b, o):
    return struct.unpack_from('<H', b, o)[0]


def _u32(b, o):
    return struct.unpack_from('<I', b, o)[0]


class _CFB(object):
    """最小 OLE2/CFB 读取器：够读 Word 的两个流即可，不追求完整规范。"""

    def __init__(self, data):
        self.data = data
        if len(data) < _SECTOR or data[:8] != bytes.fromhex('d0cf11e0a1b11ae1'):
            raise ValueError("不是 OLE2/.doc 文件（magic 不符）")
        self.sector_shift = _u16(data, 0x1e)
        self.mini_shift = _u16(data, 0x20)
        self.sector_size = 1 << self.sector_shift          # 通常 512
        self.mini_size = 1 << self.mini_shift              # 通常 64
        self.num_fat = _u32(data, 0x2c)
        self.first_dir = _u32(data, 0x30)
        self.mini_cutoff = _u32(data, 0x38)
        self.first_minifat = _u32(data, 0x3c)
        self.num_minifat = _u32(data, 0x40)
        self._build_fat()

    def _sector(self, sid):
        off = (sid + 1) * self.sector_size
        if off + self.sector_size > len(self.data):
            return b''
        return self.data[off:off + self.sector_size]

    def _build_fat(self):
        # DIFAT 前 109 项在 header 偏移 0x4c；更大的文件走 DIFAT 链，小说稿用不到。
        fats = []
        for i in range(109):
            sid = _u32(self.data, 0x4c + i * 4)
            if sid in (_FREESECT,):
                continue
            if sid == _ENDOFCHAIN:
                break
            fats.append(sid)
        fat = []
        for sid in fats[:self.num_fat or len(fats)]:
            sec = self._sector(sid)
            for i in range(0, len(sec), 4):
                fat.append(_u32(sec, i))
        self.fat = fat

    def _chain(self, start, fat=None):
        fat = self.fat if fat is None else fat
        out, seen, sid = [], set(), start
        while sid not in (_FREESECT, _ENDOFCHAIN, _NOSTREAM):
            if sid in seen or sid >= len(fat):
                break
            seen.add(sid)
            out.append(sid)
            sid = fat[sid]
        return out

    def _read_stream(self, start, size, mini=False, mini_fat=None, mini_stream=None):
        if size == 0:
            return b''
        if not mini:
            raw = b''.join(self._sector(s) for s in self._chain(start))
            return raw[:size]
        # 小流：先在 mini stream 里按 miniFAT 串起来，再切片
        out, seen, sid = [], set(), start
        while sid not in (_FREESECT, _ENDOFCHAIN, _NOSTREAM) and sid < len(mini_fat):
            if sid in seen:
                break
            seen.add(sid)
            out.append(sid)
            sid = mini_fat[sid]
        raw = b''
        for s in out:
            off = s * self.mini_size
            raw += mini_stream[off:off + self.mini_size]
        return raw[:size]

    def streams(self):
        """返回 {小写名: bytes}，名取目录项里的 UTF-16 名。"""
        # 目录链
        dirdata = b''.join(self._sector(s) for s in self._chain(self.first_dir))
        entries = []
        root = None
        for i in range(0, len(dirdata), 128):
            e = dirdata[i:i + 128]
            if len(e) < 128:
                break
            typ = e[0x42]
            if typ == 0:  # empty
                continue
            nlen = _u16(e, 0x40)
            name = e[:max(0, nlen - 2)].decode('utf-16le', 'replace') if nlen >= 2 else ''
            start = _u32(e, 0x74)
            size = _u32(e, 0x78)
            entries.append((name, typ, start, size))
            if typ == 5:  # root storage
                root = (name, typ, start, size)
        # miniFAT + mini stream（根项的流就是 mini stream 容器）
        mini_fat = []
        mini_stream = b''
        if self.first_minifat not in (_ENDOFCHAIN, _FREESECT, _NOSTREAM):
            mf = b''.join(self._sector(s) for s in self._chain(self.first_minifat))
            mini_fat = [_u32(mf, i) for i in range(0, len(mf), 4)]
        if root:
            mini_stream = self._read_stream(root[2], root[3], mini=False)
        result = {}
        for name, typ, start, size in entries:
            if typ != 2:  # 只要 stream
                continue
            is_mini = size < self.mini_cutoff
            result[name.lower()] = self._read_stream(
                start, size, mini=is_mini, mini_fat=mini_fat, mini_stream=mini_stream)
        return result


def _extract_from_word(wd, table):
    """从 WordDocument + 0Table/1Table 流提取正文文本。"""
    if len(wd) < 32 or _u16(wd, 0) != 0xA5EC:
        raise ValueError("WordDocument 流头不对（wIdent 非 0xA5EC）")
    flags = _u16(wd, 0x0a)
    nfib = _u16(wd, 2)
    # FIB 可变长：FibRgW97(14 words) + FibRgLw97(22 dwords) + FibRgFcLcb97
    off = 32
    off += 2 + _u16(wd, off) * 2
    off += 2 + _u16(wd, off) * 4
    cb_fc_lcb = _u16(wd, off)
    off += 2
    if cb_fc_lcb == 0 or off + 34 * 8 > len(wd):
        raise ValueError("FIB 的 FibRgFcLcb 不完整")
    # fcClx / lcbClx 是第 33 对（0-based index 33）
    fc_clx = _u32(wd, off + 33 * 8)
    lcb_clx = _u32(wd, off + 33 * 8 + 4)
    if lcb_clx <= 0 or fc_clx + lcb_clx > len(table):
        # 退路：fcMin..fcMac 之间通常是第一段连续正文（简单文档够用）
        fc_min = _u32(wd, 24)
        fc_mac = _u32(wd, 28)
        if fc_mac > fc_min:
            raw = wd[fc_min:fc_mac]
            return raw.decode('utf-16le', 'replace')
        return ""
    clx = table[fc_clx:fc_clx + lcb_clx]
    # CLX = [Prc...] + Pcdt(0x02 + lcb + PlcPcd)
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc: 0x01 + cbGrpprl(2) + data
        i += 3 + _u16(clx, i + 1)
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("CLX 里找不到 Pcdt")
    i += 1
    lcb = _u32(clx, i)
    i += 4
    plc = clx[i:i + lcb]
    if len(plc) < 4:
        return ""
    n = (len(plc) - 4) // 12
    if n <= 0:
        return ""
    cps = [_u32(plc, k * 4) for k in range(n + 1)]
    pcd_base = (n + 1) * 4
    chunks = []
    for k in range(n):
        pcd = plc[pcd_base + k * 8:pcd_base + k * 8 + 8]
        if len(pcd) < 8:
            break
        fc_raw = _u32(pcd, 2)
        compressed = bool(fc_raw & 0x40000000)
        fc = fc_raw & 0x3FFFFFFF
        cch = max(0, cps[k + 1] - cps[k])
        if compressed:
            fc = fc // 2
            chunks.append(wd[fc:fc + cch].decode('cp1252', 'replace'))
        else:
            chunks.append(wd[fc:fc + cch * 2].decode('utf-16le', 'replace'))
    return ''.join(chunks)


def read_doc_text(path):
    """读 .doc 正文，返回按行切好的 list[str]（行尾统一、去掉结尾空行）。

    失败抛 ValueError / OSError，由调用方决定怎么提示用户。
    """
    with open(path, 'rb') as f:
        data = f.read()
    cfb = _CFB(data)
    streams = cfb.streams()
    wd = streams.get('worddocument')
    if wd is None:
        raise ValueError("找不到 WordDocument 流（可能是加密或损坏的 .doc）")
    flags = _u16(wd, 0x0a) if len(wd) >= 12 else 0
    table_name = '1table' if (flags & 0x0200) else '0table'
    table = streams.get(table_name) or streams.get('0table') or streams.get('1table') or b''
    text = _extract_from_word(wd, table)
    # Word 用 \r 分段；\x07 是单元格/行结束，\x0b 软换行，一并当换行
    text = text.replace('\x07', '\n').replace('\x0b', '\n').replace('\r', '\n')
    lines = [ln.replace('\x00', '') for ln in text.split('\n')]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines
