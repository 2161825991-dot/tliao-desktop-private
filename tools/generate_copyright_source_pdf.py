#!/usr/bin/env python3
"""Generate the source-code identification PDF for software copyright filing."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = (
    PROJECT_ROOT / "server.py",
    PROJECT_ROOT / "agenthub_security.py",
    PROJECT_ROOT / "agenthub_desktop.py",
    PROJECT_ROOT / "agenthub_mcp_server.py",
    PROJECT_ROOT / "openclaw_agent.py",
    PROJECT_ROOT / "public" / "index.html",
)
FONT_PATH = Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")
PAGES = 60
LINES_PER_PAGE = 50
SEGMENT_LINES = 30 * LINES_PER_PAGE
PAGE_DPI = 180


def read_source() -> list[str]:
    lines: list[str] = []
    for source_file in SOURCE_FILES:
        text = source_file.read_text(encoding="utf-8")
        lines.extend(
            line.expandtabs(4).rstrip()
            for line in text.splitlines()
            if line.strip()
        )
    required = SEGMENT_LINES * 2
    if len(lines) < required:
        raise RuntimeError(f"source has {len(lines)} lines; at least {required} required")
    return lines[:SEGMENT_LINES] + lines[-SEGMENT_LINES:]


def draw_fit_text(
    page: Image.Image,
    text: str,
    x: int,
    y: int,
    max_width: int,
    font: ImageFont.FreeTypeFont,
    line_height: int,
) -> None:
    printable = text.replace("\x00", "") or " "
    draw = ImageDraw.Draw(page)
    width = max(1, int(draw.textlength(printable, font=font)))
    if width <= max_width:
        draw.text((x, y), printable, font=font, fill=(0, 0, 0))
        return
    strip = Image.new("RGBA", (width + 4, line_height), (255, 255, 255, 0))
    strip_draw = ImageDraw.Draw(strip)
    strip_draw.text((0, 0), printable, font=font, fill=(0, 0, 0, 255))
    resized = strip.resize((max_width, line_height), Image.Resampling.LANCZOS)
    page.paste(resized, (x, y), resized)


def build_page_image(
    software_name: str,
    version: str,
    page_number: int,
    source_lines: list[str],
) -> Image.Image:
    width = round(A4[0] / 72 * PAGE_DPI)
    height = round(A4[1] / 72 * PAGE_DPI)
    page = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(page)
    header_font = ImageFont.truetype(str(FONT_PATH), 27)
    code_font = ImageFont.truetype(str(FONT_PATH), 18)
    number_font = ImageFont.truetype(str(FONT_PATH), 14)
    margin_x = 60
    header_y = 28
    divider_y = 88
    body_top = 110
    line_height = 38
    number_right = 102
    code_x = 122
    code_width = width - code_x - margin_x

    left_text = f"{software_name} {version}"
    right_text = f"第 {page_number} 页"
    draw.text((margin_x, header_y), left_text, font=header_font, fill=(0, 0, 0))
    right_box = draw.textbbox((0, 0), right_text, font=header_font)
    right_width = right_box[2] - right_box[0]
    draw.text((width - margin_x - right_width, header_y), right_text, font=header_font, fill=(0, 0, 0))
    draw.line((margin_x, divider_y, width - margin_x, divider_y), fill=(0, 0, 0), width=1)

    for line_index, source_line in enumerate(source_lines, start=1):
        y = body_top + (line_index - 1) * line_height
        number = f"{line_index:02d}"
        number_box = draw.textbbox((0, 0), number, font=number_font)
        number_width = number_box[2] - number_box[0]
        draw.text(
            (number_right - number_width, y + 2),
            number,
            font=number_font,
            fill=(80, 80, 80),
        )
        draw_fit_text(page, source_line, code_x, y, code_width, code_font, line_height)
    return page


def generate_pdf(output: Path, software_name: str, version: str) -> dict[str, object]:
    output.parent.mkdir(parents=True, exist_ok=True)
    selected_lines = read_source()
    with tempfile.TemporaryDirectory(prefix="tliao-copyright-") as temp_dir:
        temp_root = Path(temp_dir)
        page_paths: list[Path] = []
        for page_index in range(PAGES):
            page_number = page_index + 1
            page_lines = selected_lines[
                page_index * LINES_PER_PAGE : (page_index + 1) * LINES_PER_PAGE
            ]
            if len(page_lines) != LINES_PER_PAGE:
                raise RuntimeError(f"page {page_number} does not contain 50 source lines")
            page_image = build_page_image(software_name, version, page_number, page_lines)
            page_path = temp_root / f"page-{page_number:03d}.pdf"
            page_image.convert("L").save(
                page_path,
                "PDF",
                resolution=PAGE_DPI,
                quality=60,
            )
            page_paths.append(page_path)

        writer = PdfWriter()
        writer.add_metadata(
            {
                "/Title": f"{software_name} {version} 源程序鉴别材料",
                "/Author": software_name,
                "/Subject": "计算机软件著作权登记源程序鉴别材料",
            }
        )
        for page_path in page_paths:
            writer.add_page(PdfReader(str(page_path)).pages[0])
        with output.open("wb") as output_file:
            writer.write(output_file)

    reader = PdfReader(str(output))
    if len(reader.pages) != PAGES:
        raise RuntimeError(f"generated {len(reader.pages)} pages instead of {PAGES}")
    if selected_lines[-1].strip() != "</html>":
        raise RuntimeError("the final page is not the end of the frontend source")

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return {
        "software_name": software_name,
        "version": version,
        "pages": len(reader.pages),
        "lines_per_page": LINES_PER_PAGE,
        "source_lines": len(selected_lines),
        "source_files": [str(path.relative_to(PROJECT_ROOT)) for path in SOURCE_FILES],
        "first_source": "server.py:1",
        "last_source": f"public/index.html:{len((PROJECT_ROOT / 'public' / 'index.html').read_text(encoding='utf-8').splitlines())}",
        "sha256": digest,
        "output": str(output),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--software-name", default="t聊多智能体协同软件")
    parser.add_argument("--version", default="V2.0")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = generate_pdf(args.output, args.software_name, args.version)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
