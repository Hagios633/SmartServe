from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import default_storage
from imagekitio import ImageKit


ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def save_menu_image(request, uploaded_image):
    """Upload menu photographs to permanent ImageKit storage in production."""
    if not uploaded_image:
        return ""

    extension = Path(uploaded_image.name).suffix.lower()
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Use a JPG, JPEG, PNG or WEBP image.")

    filename = f"{uuid4().hex}{extension}"
    private_key = getattr(settings, "IMAGEKIT_PRIVATE_KEY", "").strip()

    if private_key:
        uploaded_image.seek(0)
        imagekit = ImageKit(private_key=private_key)

        response = imagekit.files.upload(
            file=uploaded_image,
            file_name=filename,
            folder="/menu_items",
        )

        if not response.url:
            raise RuntimeError("ImageKit did not return an image URL.")

        return response.url

    if not settings.DEBUG:
        raise RuntimeError(
            "Permanent image storage is not configured. "
            "Set IMAGEKIT_PRIVATE_KEY before uploading menu photographs."
        )

    local_filename = f"menu_items/{filename}"
    saved_name = default_storage.save(local_filename, uploaded_image)
    image_url = default_storage.url(saved_name)

    public_base_url = getattr(
        settings, "SMARTSERVE_PUBLIC_BASE_URL", ""
    ).strip().rstrip("/")

    if public_base_url:
        return f"{public_base_url}{image_url}"

    return request.build_absolute_uri(image_url)
