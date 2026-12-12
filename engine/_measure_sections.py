# -*- coding: utf-8 -*-
"""临时测量：多章模式下 prompt 各段占比。不发网络。"""
import sys
sys.path.insert(0, ".")


class Dry(object):
    def __init__(self):
        self.calls = []

    def complete(self, a, b, grammar=None):
        self.calls.append((a, b))
        return "{}"


def main():
    import parse_script_docx as PSD
    import role_assign as RA
    d = PSD.load_script(r"D:/喜马拉雅/我就是大灾变！/文稿/我就是大灾变！.txt")
    be = Dry()
    RA.assign(d, chapters=list(range(12)), backend=be)
    a, b = be.calls[0]
    i0 = b.find("【全书名册】")
    j0 = b.find("【原文片段】")
    i1 = b.find("【在场角色】")
    print("批1 总长 %d" % len(b))
    print("  在场角色 %d" % (i0 - i1))
    print("  全书名册 %d" % (j0 - i0))
    print("  原文片段 %d" % (b.find("请判断每个编号") - j0))
    print("  规则说明 %d" % (len(b) - b.find("请判断每个编号")))
    print()
    print(b[i0:j0][:2000])


if __name__ == "__main__":
    main()
