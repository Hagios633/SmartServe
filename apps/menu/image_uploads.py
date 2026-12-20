from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import default_storage


ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def save_menu_image(request, uploaded_image):
    """Save a menu photograph and return its public absolute URL."""
    if not uploaded_image:
        return ""

    extension = Path(uploaded_image.name).suffix.lower()
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Use a JPG, JPEG, PNG or WEBP image.")

    filename = f"menu_items/{uuid4().hex}{extension}"
    saved_name = default_storage.save(filename, uploaded_image)
    image_url = default_storage.url(saved_name)
    public_base_url = getattr(settings, "SMARTSERVE_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base_url:
        return f"{public_base_url}{image_url}"
    return request.build_absolute_uri(image_url)
