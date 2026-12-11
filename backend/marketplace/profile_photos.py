from pathlib import Path
from django.conf import settings
from django.core.exceptions import ValidationError


def validate_provider_photo(upload):
    if not upload.size or upload.size > settings.MAX_PROVIDER_PHOTO_BYTES:
        raise ValidationError("Profile photo must be between 1 byte and 5 MB.")
    suffix = Path(upload.name or "").suffix.lower()
    signatures = {".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".png": b"\x89PNG\r\n\x1a\n"}
    if suffix not in signatures:
        raise ValidationError("Profile photo must be a JPG or PNG image.")
    header = upload.read(16)
    upload.seek(0)
    if not header.startswith(signatures[suffix]):
        raise ValidationError("The uploaded file is not a valid JPG or PNG image.")


def provider_photo_content_type(name):
    return "image/png" if Path(name).suffix.lower() == ".png" else "image/jpeg"
