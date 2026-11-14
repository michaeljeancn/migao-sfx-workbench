# -*- coding: utf-8 -*-
"""从官方 Logo 文件派生应用内要用的透明底标识（不改配色，只把纯色底换成透明）。

来源：`D:\\公司事务\\后期制作工作文档\\Logo\\`
- logo-dark.png  （深蓝底 + 浅色元素）→ mark-light.png  用于深色顶栏
- logo-light.png （米白底 + 深蓝元素）→ mark-dark.png   用于浅色「关于」面板

依据《米糕声音坊-品牌Logo使用规范》：
- 只做等比缩放，不拉伸、不加描边阴影、不改橙色占比；
- 带文字主标识使用高度不小于 24px（CSS 里控制）。
"""
import io
import os

from PIL import Image

SRC_DIR = r"D:\公司事务\后期制作工作文档\Logo"
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "branding")
TARGET_W = 640

JOBS = [
    ("logo-dark.png", (27, 58, 91), "mark-light.png"),     # 深色底图 → 浅色元素版
    ("logo-light.png", (243, 240, 233), "mark-dark.png"),  # 浅色底图 → 深色元素版
]


def key_out(img, bg, tol=6, soft=18):
    """把接近背景色的像素变透明，边缘按距离给半透明，避免硬锯齿。"""
    img = img.convert("RGBA")
    px = img.load()
    w, h = img.size
    for y in range(h):
        for x in range(w):
            r, g, b, _ = px[x, y]
            d = max(abs(r - bg[0]), abs(g - bg[1]), abs(b - bg[2]))
            if d <= tol:
                px[x, y] = (r, g, b, 0)
            elif d < tol + soft:
                px[x, y] = (r, g, b, int((d - tol) * 255 / soft))
    return img


def trim(img, pad_ratio=0.06):
    """裁掉空白，再按内容高度的 6% 四周留白（规范要求安全边距不小于标记高度 1/4，
    CSS 里再补；这里先给一点，避免图片自身贴边被裁切）。"""
    box = img.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if not box:
        return img
    x0, y0, x1, y1 = box
    pad = round((y1 - y0) * pad_ratio)
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
    return img.crop((x0, y0, x1, y1))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for src, bg, out in JOBS:
        path = os.path.join(SRC_DIR, src)
        im = Image.open(path)
        im = key_out(im, bg)
        im = trim(im)
        ratio = TARGET_W / im.width
        im = im.resize((TARGET_W, max(1, round(im.height * ratio))), Image.LANCZOS)
        dst = os.path.join(OUT_DIR, out)
        im.save(dst, optimize=True)
        print("%-16s -> %-16s %dx%d  %d bytes" % (src, out, im.width, im.height,
                                                  os.path.getsize(dst)))


if __name__ == "__main__":
    main()
