import os
import tempfile
import logging
import secrets

from django.core.management import call_command
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

MAX_UPLOAD_SIZE = 50 * 1024 * 1024
CHUNK_SIZE = 64 * 1024


@csrf_exempt
@require_POST
def import_database_fixture(request):
    expected_token = os.environ.get("SMARTSERVE_MIGRATION_TOKEN", "")
    supplied_token = request.headers.get("X-SmartServe-Migration-Token", "")

    if not expected_token or not secrets.compare_digest(
        supplied_token, expected_token
    ):
        return JsonResponse({"error": "Unauthorized"}, status=401)

    try:
        content_length = int(request.META.get("CONTENT_LENGTH", "0"))
    except (ValueError, TypeError):
        return JsonResponse({"error": "Invalid upload size"}, status=400)

    if content_length > MAX_UPLOAD_SIZE:
        return JsonResponse({"error": "File too large"}, status=413)

    temp_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", suffix=".json", delete=False
        ) as temp_file:
            temp_path = temp_file.name
            total_size = 0

            while True:
                chunk = request.read(CHUNK_SIZE)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > MAX_UPLOAD_SIZE:
                    return JsonResponse(
                        {"error": "File too large"}, status=413
                    )

                temp_file.write(chunk)

        if total_size == 0:
            return JsonResponse({"error": "Empty upload"}, status=400)

        call_command("loaddata", temp_path, verbosity=0)

        return JsonResponse({
            "success": True,
            "message": "SmartServe database import completed."
        })

    except Exception:
        logger.exception("SmartServe database migration failed")
        return JsonResponse(
            {"error": "Import failed. Check Render logs."},
            status=500
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
