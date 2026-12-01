"""Generate the application icon (src/dronesim/assets/icon.png and icon.ico)."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
OUT = Path(__file__).resolve().parent.parent / "src" / "dronesim" / "assets"


def make() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # rounded square with a vertical gradient
    bg = Image.new("RGBA", (S, S))
    top, bottom = (24, 44, 72), (10, 18, 30)
    for y in range(S):
        t = y / (S - 1)
        bg.paste(tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,), (0, y, S, y + 1))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=200, fill=255)
    img.paste(bg, (0, 0), mask)

    # view cone onto the ground
    cone = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cone)
    cd.polygon([(512, 560), (190, 960), (834, 960)], fill=(0, 220, 255, 90))
    cd.line([(512, 560), (190, 960)], fill=(0, 235, 255, 200), width=10)
    cd.line([(512, 560), (834, 960)], fill=(0, 235, 255, 200), width=10)
    img.alpha_composite(cone)

    d = ImageDraw.Draw(img)
    c = (512, 430)
    arm = 250
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        end = (c[0] + dx * arm, c[1] + dy * arm * 0.72)
        d.line([c, end], fill=(205, 214, 224, 255), width=46)
    # rotors with a soft motion disc
    discs = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    dd = ImageDraw.Draw(discs)
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        x, y = c[0] + dx * arm, c[1] + dy * arm * 0.72
        dd.ellipse((x - 150, y - 150, x + 150, y + 150), fill=(170, 200, 230, 110))
    img.alpha_composite(discs.filter(ImageFilter.GaussianBlur(6)))
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        x, y = c[0] + dx * arm, c[1] + dy * arm * 0.72
        d.ellipse((x - 150, y - 150, x + 150, y + 150), outline=(225, 235, 245, 255), width=14)
        d.ellipse((x - 34, y - 34, x + 34, y + 34), fill=(230, 236, 242, 255))
    # body and camera
    d.rounded_rectangle((c[0] - 120, c[1] - 90, c[0] + 120, c[1] + 90), radius=50, fill=(236, 240, 245, 255))
    d.ellipse((c[0] - 52, c[1] + 40, c[0] + 52, c[1] + 144), fill=(30, 40, 52, 255), outline=(0, 230, 255, 255), width=12)
    d.ellipse((c[0] - 18, c[1] + 74, c[0] + 18, c[1] + 110), fill=(0, 230, 255, 255))
    d.ellipse((c[0] - 22, c[1] - 60, c[0] + 22, c[1] - 16), fill=(255, 70, 70, 255))
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    big = make()
    big.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    big.resize((256, 256), Image.LANCZOS).save(OUT / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("icon written to", OUT)


if __name__ == "__main__":
    main()
