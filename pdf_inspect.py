"""Inspect a PDF: page count, page size, full extracted text per page.

Usage: python inspect.py <pdf_path>
"""
import sys
from pathlib import Path
import fitz  # pymupdf


def inspect(pdf_path: Path) -> None:
    doc = fitz.open(pdf_path)
    print(f"=== {pdf_path.name} ===")
    print(f"Pages: {doc.page_count}")
    for i, page in enumerate(doc):
        print(f"\n--- Page {i + 1}  size={page.rect} ---")
        print(page.get_text())
    doc.close()


if __name__ == "__main__":
    inspect(Path(sys.argv[1]))
