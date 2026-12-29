"""Basic checks before upload. The executor validates the actual document."""
import re
from pathlib import PurePath

MAX_FILE_BYTES = 15 * 1024 * 1024
MIME = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".xls": "application/vnd.ms-excel",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def validate_file(filename, data):
    if (
        not isinstance(filename, str)
        or len(filename) > 200
        or filename.startswith(".")
        or filename.strip() != filename
        or re.search(r"[\x00-\x1f\x7f/\\:\u202a-\u202e\u2066-\u2069]", filename)
    ):
        raise ValueError("invalid_filename")
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError("invalid_file_size")
    suffix = PurePath(filename).suffix.lower()
    if suffix not in MIME:
        raise ValueError("unsupported_file")
    signature = {
        ".pdf": b"%PDF-",
        ".jpg": b"\xff\xd8\xff",
        ".jpeg": b"\xff\xd8\xff",
        ".png": b"\x89PNG\r\n\x1a\n",
        ".docx": b"PK\x03\x04",
        ".xlsx": b"PK\x03\x04",
        ".doc": bytes.fromhex("D0CF11E0A1B11AE1"),
        ".xls": bytes.fromhex("D0CF11E0A1B11AE1"),
    }
    if not data.startswith(signature[suffix]):
        raise ValueError("invalid_file")
    return MIME[suffix]
