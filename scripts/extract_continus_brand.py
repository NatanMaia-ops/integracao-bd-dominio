"""Extract original filled vector paths from selected pages of the official PDF.

The page background is omitted; no mark geometry or color is drawn by hand.
Run with the original PDF path and an output directory outside the repository first.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from pypdf import PdfReader
from pypdf.generic import ContentStream


def multiply(left, right):
    a, b, c, d, e, f = left
    u, v, w, x, y, z = right
    return (
        a * u + c * v,
        b * u + d * v,
        a * w + c * x,
        b * w + d * x,
        a * y + c * z + e,
        b * y + d * z + f,
    )


def point(matrix, x, y):
    a, b, c, d, e, f = matrix
    return a * float(x) + c * float(y) + e, b * float(x) + d * float(y) + f


def fmt(value):
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


@dataclass
class Shape:
    path: str
    color: tuple[float, float, float]
    points: list[tuple[float, float]]


def extract_shapes(reader, page_number):
    page = reader.pages[page_number - 1]
    height = float(page.mediabox.height)
    matrix = (1, 0, 0, 1, 0, 0)
    color = (0.0, 0.0, 0.0)
    stack = []
    path = []
    points = []
    shapes = []
    for values, operator in ContentStream(page["/Contents"], reader).operations:
        op = operator.decode("ascii")
        if op == "q":
            stack.append((matrix, color))
        elif op == "Q":
            matrix, color = stack.pop()
        elif op == "cm":
            matrix = multiply(matrix, tuple(map(float, values)))
        elif op == "rg":
            color = tuple(map(float, values))
        elif op in {"m", "l"}:
            x, y = point(matrix, *values)
            points.append((x, y))
            path.append(f"{op.upper()}{fmt(x)} {fmt(height - y)}")
        elif op == "c":
            transformed = [point(matrix, values[i], values[i + 1]) for i in (0, 2, 4)]
            points.extend(transformed)
            path.append(
                "C" + " ".join(f"{fmt(x)} {fmt(height - y)}" for x, y in transformed)
            )
        elif op == "re":
            x, y, width, rectangle_height = map(float, values)
            rectangle = [
                point(matrix, px, py)
                for px, py in (
                    (x, y),
                    (x + width, y),
                    (x + width, y + rectangle_height),
                    (x, y + rectangle_height),
                )
            ]
            points.extend(rectangle)
            path.extend(
                [
                    f"M{fmt(rectangle[0][0])} {fmt(height - rectangle[0][1])}",
                    *(f"L{fmt(px)} {fmt(height - py)}" for px, py in rectangle[1:]),
                    "Z",
                ]
            )
        elif op == "h":
            path.append("Z")
        elif op == "f":
            if path:
                shapes.append(Shape(" ".join(path), color, points))
            path, points = [], []
        elif op in {"BDC", "EMC", "gs", "W", "n"}:
            if op == "n":
                path, points = [], []
        else:
            raise ValueError(f"Unsupported PDF drawing operator: {op}")
    if stack or path:
        raise ValueError("Unbalanced PDF vector content")
    # All chosen source pages start with a filled, full-page background.
    background = shapes.pop(0)
    xs = [x for x, _ in background.points]
    ys = [y for _, y in background.points]
    if (min(xs), min(ys), max(xs), max(ys)) != (0.0, 0.0, 1920.0, 1080.0):
        raise ValueError("Unexpected source page background")
    return shapes, height


def write_svg(reader, page_number, output):
    shapes, height = extract_shapes(reader, page_number)
    all_points = [point for shape in shapes for point in shape.points]
    left = min(x for x, _ in all_points)
    right = max(x for x, _ in all_points)
    top = height - max(y for _, y in all_points)
    bottom = height - min(y for _, y in all_points)
    colors = Counter(shape.color for shape in shapes)
    lines = [
        (
            '<svg xmlns="http://www.w3.org/2000/svg" '
            f'viewBox="{fmt(left)} {fmt(top)} {fmt(right - left)} {fmt(bottom - top)}" '
            'role="img" aria-label="Continus Contabilidade">'
        ),
        f"  <!-- Original vector paths from official PDF, page {page_number}. -->",
    ]
    for shape in shapes:
        rgb = " ".join(fmt(value * 100) + "%" for value in shape.color)
        lines.append(f'  <path fill="rgb({rgb})" d="{escape(shape.path)}"/>')
    lines.append("</svg>")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "page": page_number,
        "shapes": len(shapes),
        "view_box": (left, top, right - left, bottom - top),
        "colors": dict(colors),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    reader = PdfReader(args.pdf)
    args.output_directory.mkdir(parents=True, exist_ok=True)
    for page, name in (
        (2, "continus-horizontal-light.svg"),
        (3, "continus-horizontal-dark.svg"),
        (7, "continus-stacked-light.svg"),
        (8, "continus-stacked-dark.svg"),
        (22, "continus-symbol.svg"),
    ):
        info = write_svg(reader, page, args.output_directory / name)
        print(info)


if __name__ == "__main__":
    main()
