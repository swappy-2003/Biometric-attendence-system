from django import forms

MAX_IMAGE_BYTES = 1024 * 1024


def detect_image_mime(data):
    """Return MIME type for PNG, JPEG, GIF, WebP or ICO bytes, or '' if unsupported."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    return ""


def validate_uploaded_image(uploaded_file, max_bytes=MAX_IMAGE_BYTES, label="Image"):
    """Validate an uploaded image file and return (raw_bytes, mime_type) or None."""
    if not uploaded_file:
        return None
    if uploaded_file.size > max_bytes:
        raise forms.ValidationError(f"{label} file must be 1 MB or smaller.")
    raw = uploaded_file.read()
    mime = detect_image_mime(raw)
    if not mime:
        raise forms.ValidationError("Unsupported image format. Upload a PNG, JPG, WebP, GIF, or ICO file.")
    return (raw, mime)
