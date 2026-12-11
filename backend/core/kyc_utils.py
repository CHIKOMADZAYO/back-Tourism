from pathlib import Path
import uuid
from django.conf import settings
from django.core.exceptions import ValidationError

from .models import KYCDocument, User

ALLOWED_KYC_EXTENSIONS = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".pdf": "application/pdf",
}


def required_docs_for_role(role: str) -> list[str]:
    if role == User.Role.BOAT_CAPTAIN:
        return [
            KYCDocument.DocType.NATIONAL_ID_PASSPORT,
            KYCDocument.DocType.KMA_CAPTAIN_CERT,
            KYCDocument.DocType.BMU_ENDORSEMENT,
        ]
    if role == User.Role.TOUR_GUIDE:
        return [
            KYCDocument.DocType.NATIONAL_ID_PASSPORT,
            KYCDocument.DocType.TRA_GUIDE_LICENSE,
            KYCDocument.DocType.BMU_ENDORSEMENT,
        ]
    return []


def _matches_magic_bytes(ext: str, header: bytes) -> bool:
    if ext == ".pdf":
        return header.startswith(b"%PDF-")
    if ext == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    return False


def get_private_kyc_root() -> Path:
    root = Path(getattr(settings, "PRIVATE_KYC_ROOT", settings.BASE_DIR / "private_kyc")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_confined_kyc_path(relative_path: str) -> Path:
    root = get_private_kyc_root()
    candidate = (root / relative_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValidationError("Invalid KYC document storage path.")
    return candidate


def validate_and_store_kyc_file(user: User, doc_type: str, uploaded_file, document_number: str = "") -> KYCDocument:
    max_bytes = getattr(settings, "MAX_KYC_UPLOAD_BYTES", 5 * 1024 * 1024)
    if uploaded_file.size <= 0:
        raise ValidationError("Uploaded KYC file is empty.")
    if uploaded_file.size > max_bytes:
        raise ValidationError(f"KYC file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.")

    original_name = Path(uploaded_file.name or "document").name
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_KYC_EXTENSIONS:
        raise ValidationError("Unsupported file type. Allowed formats: .jpg, .jpeg, .png, .pdf.")

    header = uploaded_file.read(16)
    uploaded_file.seek(0)
    if not _matches_magic_bytes(ext, header):
        raise ValidationError(f"File signature does not match {ext} format.")

    rel_path = f"{user.id}/{uuid.uuid4().hex}{ext}"
    target_path = resolve_confined_kyc_path(rel_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    with open(target_path, "wb") as dest:
        for chunk in uploaded_file.chunks():
            dest.write(chunk)

    existing = KYCDocument.objects.filter(user=user, doc_type=doc_type).first()
    old_rel_path = existing.file_path if existing else None

    doc, _ = KYCDocument.objects.update_or_create(
        user=user,
        doc_type=doc_type,
        defaults={
            "document_number": (document_number or "").strip(),
            "file_path": rel_path,
            "original_filename": original_name[:255],
            "content_type": ALLOWED_KYC_EXTENSIONS[ext],
            "file_size": uploaded_file.size,
        },
    )

    if old_rel_path and old_rel_path != rel_path:
        try:
            old_path = resolve_confined_kyc_path(old_rel_path)
            if old_path.exists() and old_path.is_file():
                old_path.unlink()
        except ValidationError:
            pass

    return doc
