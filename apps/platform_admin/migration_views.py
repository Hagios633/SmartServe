import json
import os
import tempfile
import logging
import secrets
import unicodedata
from collections import defaultdict

from django.core import serializers
from django.core.management import call_command
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.menu.models import MenuItem

logger = logging.getLogger(__name__)

MAX_UPLOAD_SIZE = 50 * 1024 * 1024
CHUNK_SIZE = 64 * 1024


def _normalized_menu_name(value):
    value = unicodedata.normalize("NFKC", value or "")
    return " ".join(value.split()).lower()


def _find_menu_fixture_conflicts(fixture_path):
    """Reject active duplicate names before a fixture can alter production data."""
    fixture_items = []
    try:
        with open(fixture_path, "r", encoding="utf-8-sig") as fixture_file:
            for obj in serializers.deserialize("json", fixture_file, ignorenonexistent=True):
                if obj.object._meta.label_lower != "menu.menuitem":
                    continue
                item = obj.object
                if not item.is_active or not item.organization_id:
                    continue
                fixture_items.append({
                    "pk": item.pk,
                    "organization_id": item.organization_id,
                    "name": item.name,
                })
    except Exception as exc:
        raise ValueError("The uploaded file is not a valid Django JSON fixture.") from exc

    seen = {}
    conflicts = []
    for item in fixture_items:
        key = (item["organization_id"], _normalized_menu_name(item["name"]))
        previous = seen.get(key)
        if previous is not None and previous != item["pk"]:
            conflicts.append({
                "organization_id": item["organization_id"],
                "name": item["name"],
                "fixture_ids": [previous, item["pk"]],
            })
        else:
            seen[key] = item["pk"]

    if not fixture_items:
        return conflicts

    organization_ids = {item["organization_id"] for item in fixture_items}
    existing_by_org = defaultdict(dict)
    existing = MenuItem.objects.filter(
        organization_id__in=organization_ids,
        is_active=True,
    ).values_list("id", "organization_id", "name")

    for pk, organization_id, name in existing:
        existing_by_org[organization_id].setdefault(
            _normalized_menu_name(name), []
        ).append(pk)

    fixture_ids = {item["pk"] for item in fixture_items}
    for item in fixture_items:
        key = _normalized_menu_name(item["name"])
        matching_ids = existing_by_org[item["organization_id"]].get(key, [])
        conflicting_ids = [pk for pk in matching_ids if pk != item["pk"]]
        if conflicting_ids:
            conflicts.append({
                "organization_id": item["organization_id"],
                "name": item["name"],
                "existing_ids": conflicting_ids,
                "fixture_id": item["pk"],
            })

    return conflicts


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
                    return JsonResponse({"error": "File too large"}, status=413)
                temp_file.write(chunk)

        if total_size == 0:
            return JsonResponse({"error": "Empty upload"}, status=400)

        conflicts = _find_menu_fixture_conflicts(temp_path)
        if conflicts:
            return JsonResponse({
                "error": "Import blocked: duplicate active menu item names detected.",
                "menu_conflicts": conflicts[:100],
                "conflict_count": len(conflicts),
            }, status=409)

        call_command("loaddata", temp_path, verbosity=0)

        return JsonResponse({
            "success": True,
            "message": "SmartServe database import completed."
        })

    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception:
        logger.exception("SmartServe database migration failed")
        return JsonResponse(
            {"error": "Import failed. Check Render logs."},
            status=500
        )
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
