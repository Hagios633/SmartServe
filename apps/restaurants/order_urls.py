
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse


def build_public_order_url(request, branch):
    """
    Build one consistent customer ordering URL for a branch.

    Uses SMARTSERVE_PUBLIC_BASE_URL when it contains a valid
    HTTP or HTTPS address. Otherwise, uses the current request host.
    """

    ordering_path = reverse(
        "orders:qr_menu",
        kwargs={
            "public_order_token": branch.public_order_token,
        },
    )

    public_base_url = (
        getattr(settings, "SMARTSERVE_PUBLIC_BASE_URL", "") or ""
    ).strip().rstrip("/")

    if public_base_url:
        parsed_url = urlsplit(public_base_url)

        valid_scheme = parsed_url.scheme in ("http", "https")
        valid_host = bool(parsed_url.netloc)
        is_placeholder = "YOUR_DOMAIN" in parsed_url.netloc.upper()

        if valid_scheme and valid_host and not is_placeholder:
            return f"{public_base_url}{ordering_path}"

    return request.build_absolute_uri(ordering_path)
