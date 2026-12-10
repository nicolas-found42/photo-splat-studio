"""Camera intrinsics estimated from a photo's 35 mm equivalent focal length."""

import math
import struct

from PIL import ExifTags, Image

_FULL_FRAME_DIAGONAL_MM = math.hypot(36, 24)


def exif_focal_length_35mm(photo: Image.Image) -> int | None:
    """Read the equivalent focal length, with zero meaning unknown in EXIF."""
    tag = ExifTags.Base.FocalLengthIn35mmFilm
    try:
        exif = photo.getexif()
        value = exif.get_ifd(ExifTags.IFD.Exif).get(tag, exif.get(tag))
    except (AttributeError, OSError, TypeError, ValueError, struct.error):
        return None
    if type(value) is int and 0 < value <= 65535:
        return value
    return None


def focal_pixels_from_35mm(focal_mm: int, width: int, height: int) -> float:
    """Preserve diagonal field of view for the orientation-corrected raster."""
    return focal_mm * math.hypot(width, height) / _FULL_FRAME_DIAGONAL_MM
