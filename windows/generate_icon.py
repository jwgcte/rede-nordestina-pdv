"""Gera assets/app.ico multi-tamanho com a identidade visual Rede Nordestina."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def generate_icon(out_path: Path | None = None) -> Path:
    root = Path(__file__).resolve().parent.parent
    target = out_path or (root / "assets" / "app.ico")
    target.parent.mkdir(parents=True, exist_ok=True)

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Fundo arredondado escuro (#141215) com borda cobre (#C87D4B)
    d.rounded_rectangle([8, 8, 248, 248], radius=52, fill="#141215", outline="#C87D4B", width=6)
    # 3 estrelas nordestinas
    d.ellipse([121, 38, 135, 52], fill="#E0C39E")
    d.ellipse([88, 49, 98, 59], fill="#E0C39E")
    d.ellipse([158, 49, 168, 59], fill="#E0C39E")
    # Chapéu estilizado terracota (#A64B41) e cobre (#C87D4B)
    d.chord([44, 102, 212, 162], start=180, end=360, fill="#A64B41")
    d.ellipse([44, 120, 212, 162], fill="#A64B41")
    d.chord([78, 72, 178, 146], start=180, end=360, fill="#C87D4B")
    d.arc([68, 124, 188, 150], start=190, end=350, fill="#E0C39E", width=5)

    # Monograma RN
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 48)
    except OSError:
        font = ImageFont.load_default()
    bbox = d.textbbox((0, 0), "RN", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((size - tw) / 2, 170), "RN", fill="#E0C39E", font=font)

    img.save(target, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return target


if __name__ == "__main__":
    p = generate_icon()
    print(f"Ícone gerado: {p}")
