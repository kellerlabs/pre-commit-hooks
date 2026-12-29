"""Pre-commit hook: resize and compress JPEG and PNG images, strip metadata from JPEG, PNG and WebP images."""

import argparse
import shlex
import struct
import sys
from pathlib import Path

from PIL import Image, ImageOps

_EXIF_ORIENTATION = 0x0112
_VP8X_METADATA_FLAGS = 0x0C  # EXIF and XMP


def _webp_chunks(data):
    """Yield (tag, chunk) for each chunk of a WebP file, the chunk includes its header and padding."""
    position = 12
    while position + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, position)
        end = position + 8 + size + size % 2
        yield tag, data[position:end]
        position = end


def _strip_webp(filepath, quality):
    """Remove EXIF and XMP metadata from a WebP file.

    Works on the file's chunks, so the image data stays as it is. Only images that depend on their EXIF orientation are
    rotated and encoded again.

    Args:
        filepath: Path to the WebP file.
        quality: Compression quality for rotated lossy images.

    Returns:
        True if the file was modified, False otherwise.

    Raises:
        ValueError: If an animated image relies on its EXIF orientation.
    """
    path = Path(filepath)
    chunks = list(_webp_chunks(path.read_bytes()))
    if not any(tag in (b"EXIF", b"XMP ") for tag, _ in chunks):
        return False

    with Image.open(path) as img:
        if img.getexif().get(_EXIF_ORIENTATION, 1) != 1:
            if getattr(img, "is_animated", False):
                raise ValueError("animated WebP relies on its EXIF orientation, rotate its frames first")
            rotated = ImageOps.exif_transpose(img)
            lossless = any(tag == b"VP8L" for tag, _ in chunks)
            icc_profile = img.info.get("icc_profile", b"")
            rotated.save(path, "WEBP", quality=quality, lossless=lossless, icc_profile=icc_profile, exif=b"", xmp=b"")
            return True

    body = bytearray(b"WEBP")
    for tag, chunk in chunks:
        if tag == b"VP8X":
            body += chunk[:8] + bytes([chunk[8] & ~_VP8X_METADATA_FLAGS]) + chunk[9:]
        elif tag not in (b"EXIF", b"XMP "):
            body += chunk
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return True


def _optimize_file(filepath, max_width, quality):
    """Resize, compress, and strip metadata from a single image file.

    Supports JPEG, PNG and WebP formats. JPEGs are compressed with the given quality
    and have EXIF data stripped. PNGs are saved with Pillow's optimize flag
    and have text metadata stripped. WebPs only have their metadata stripped.

    Args:
        filepath: Path to the image file.
        max_width: Maximum allowed width in pixels.
        quality: JPEG compression quality (1-95). Ignored for PNG.

    Returns:
        True if the file was modified, False otherwise.
    """
    with Image.open(filepath) as img:
        img_format = img.format  # "JPEG", "PNG" or "WEBP"
        if img_format not in ("JPEG", "PNG", "WEBP"):
            msg = f"Unsupported format '{img_format}' for {filepath}"
            raise ValueError(msg)
    if img_format == "WEBP":
        return _strip_webp(filepath, quality)

    with Image.open(filepath) as img:
        has_png_text = img_format == "PNG" and bool(getattr(img, "text", None))
        img = ImageOps.exif_transpose(img)
        width, height = img.size
        needs_resize = width > max_width
        has_exif = bool(img.info.get("exif"))

        if not needs_resize and not has_exif and not has_png_text:
            return False

        if needs_resize:
            ratio = max_width / width
            new_height = max(1, round(height * ratio))
            new_size = (max_width, new_height)
            img = img.resize(new_size, Image.LANCZOS)

        if img_format == "PNG":
            # Strip metadata by creating a clean image without materializing
            # the pixel stream as a Python list.
            clean = Image.new(img.mode, img.size)
            if img.mode == "P":
                palette = img.getpalette()
                if palette is not None:
                    clean.putpalette(palette)
            clean.frombytes(img.tobytes())
            clean.save(filepath, "PNG", optimize=True)
        else:
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img.save(filepath, "JPEG", quality=quality, optimize=True)

    return True


def main():
    """Entry point for the optimize-images pre-commit hook."""
    parser = argparse.ArgumentParser(description="Resize and compress images, strip metadata.")
    parser.add_argument("filenames", nargs="*", help="Image files to check.")
    parser.add_argument(
        "--max-width",
        type=int,
        default=1920,
        help="Maximum image width in pixels (default: 1920).",
    )
    parser.add_argument(
        "--quality",
        type=int,
        default=85,
        help="JPEG compression quality 1-95 (default: 85).",
    )
    args = parser.parse_args()

    modified = []
    failed = False
    for filepath in args.filenames:
        try:
            if _optimize_file(filepath, args.max_width, args.quality):
                modified.append(filepath)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            print(f"ERROR: Failed to process {filepath}: {exc}")
            failed = True

    if modified:
        quoted = " ".join(shlex.quote(f) for f in modified)
        print("")
        print("Images were resized, compressed or stripped of metadata by this hook:")
        print("")
        for f in modified:
            print(f"  {f}")
        print("")
        print("Run the following to stage the optimized files:")
        print(f"  git add {quoted}")
        return 1

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
