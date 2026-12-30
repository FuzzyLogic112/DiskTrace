"""生成盘迹 DiskTrace 专属苹果蓝桌面图标 (assets/disktrace.ico) 及带右下角编程语言标注的 GitHub README 展示封面图"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
SHOTS_DIR = PROJECT_ROOT / "docs" / "screenshots"


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeuib.ttf"]
        if bold
        else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf"]
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except OSError:
                pass
    return ImageFont.load_default()


def generate_app_icon() -> Path:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 苹果风格圆角方形蓝底图标
    margin = 16
    radius = 58
    for y in range(margin, size - margin):
        t = (y - margin) / (size - 2 * margin)
        r = int(47 * (1 - t) + 0 * t)
        g = int(149 * (1 - t) + 113 * t)
        b = int(255 * (1 - t) + 227 * t)
        draw.line([(margin, y), (size - margin, y)], fill=(r, g, b, 255))

    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([margin, margin, size - margin, size - margin], radius=radius, fill=255)
    icon_rgba = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    icon_rgba.paste(img, (0, 0), mask)

    # 中央绘制简洁白色磁盘环 + 迹字印记
    d = ImageDraw.Draw(icon_rgba)
    d.arc([58, 52, 198, 192], start=210, end=510, fill=(255, 255, 255, 235), width=14)
    d.ellipse([110, 104, 146, 140], fill=(255, 255, 255, 245))
    d.rounded_rectangle([84, 178, 172, 194], radius=8, fill=(255, 255, 255, 220))

    ico_path = ASSETS_DIR / "disktrace.ico"
    icon_rgba.save(ico_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    icon_rgba.save(ASSETS_DIR / "disktrace_icon.png", format="PNG")
    return ico_path


def generate_readme_cover() -> Path:
    """基于实机苹果风格总览截图合成 GitHub 仓库主展示封面图，并在右下角固定标注项目主力编程语言"""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    src_shot = SHOTS_DIR / "01_overview_volumes.png"
    base = Image.open(src_shot).convert("RGBA")

    # 1600x960 苹果风浅色冰雾画布
    W, H = 1600, 980
    canvas = Image.new("RGBA", (W, H), (239, 244, 250, 255))
    cd = ImageDraw.Draw(canvas)

    # 顶部标题与卖点横幅
    f_title = _load_font(42, bold=True)
    f_sub = _load_font(22, bold=False)
    f_badge = _load_font(19, bold=True)

    icon_img = Image.open(ASSETS_DIR / "disktrace_icon.png").convert("RGBA").resize((66, 66), Image.Resampling.LANCZOS)
    canvas.paste(icon_img, (54, 34), icon_img)
    cd.text((138, 30), "盘迹 DiskTrace V1.0", fill=(29, 29, 31, 255), font=f_title)
    cd.text(
        (140, 82),
        "Windows 中文离线桌面磁盘管家 · 多卷身份防漂移 · SHA-256 跨盘查重 · ZIP/7z 验证备份与离线还原",
        fill=(81, 88, 100, 255),
        font=f_sub,
    )

    # 居中放入带阴影的苹果风实机窗口截图
    target_w = 1480
    scale = target_w / base.width
    target_h = int(base.height * scale)
    if target_h > 780:
        target_h = 780
        target_w = int(base.width * (target_h / base.height))
    shot_resized = base.resize((target_w, target_h), Image.Resampling.LANCZOS)

    sx = (W - target_w) // 2
    sy = 132

    # 柔和卡片外框阴影
    cd.rounded_rectangle([sx - 4, sy - 4, sx + target_w + 4, sy + target_h + 4], radius=18, fill=(215, 224, 236, 255))
    mask = Image.new("L", (target_w, target_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, target_w, target_h], radius=14, fill=255)
    canvas.paste(shot_resized, (sx, sy), mask)

    # 右下角固定标注主力编程语言（严格遵循 GitHub 开源规范）
    lang_text = "编程语言 · Python · TypeScript"
    bbox = cd.textbbox((0, 0), lang_text, font=f_badge)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 22, 11
    bx2 = W - 44
    by2 = H - 24
    bx1 = bx2 - tw - pad_x * 2
    by1 = by2 - th - pad_y * 2
    cd.rounded_rectangle([bx1, by1, bx2, by2], radius=12, fill=(29, 29, 31, 238), outline=(0, 113, 227, 255), width=2)
    cd.text((bx1 + pad_x, by1 + pad_y - 2), lang_text, fill=(255, 255, 255, 255), font=f_badge)

    out_path = ASSETS_DIR / "disktrace-preview-cover.png"
    canvas.convert("RGB").save(out_path, format="PNG", optimize=True)
    return out_path


if __name__ == "__main__":
    ico = generate_app_icon()
    cov = generate_readme_cover()
    print("Generated:", ico, cov)
