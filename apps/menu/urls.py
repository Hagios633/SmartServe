
from django.urls import path

from . import views


app_name = "menu"


urlpatterns = [
    # ---------------------------------------------------------------
    # MENU DASHBOARD
    # ---------------------------------------------------------------

    path(
        "organizations/<str:organization_id>/menu/",
        views.menu_dashboard,
        name="dashboard",
    ),

    # ---------------------------------------------------------------
    # MENU CATEGORIES
    # ---------------------------------------------------------------

    path(
        "organizations/<str:organization_id>/menu/categories/",
        views.category_list,
        name="category_list",
    ),
    path(
        "organizations/<str:organization_id>/menu/categories/create/",
        views.category_create,
        name="category_create",
    ),
    path(
        "organizations/<str:organization_id>/menu/categories/<str:category_id>/edit/",
        views.category_edit,
        name="category_edit",
    ),
    path(
        "organizations/<str:organization_id>/menu/categories/<str:category_id>/toggle/",
        views.category_toggle,
        name="category_toggle",
    ),

    # ---------------------------------------------------------------
    # MENU ITEMS
    # ---------------------------------------------------------------

    path(
        "organizations/<str:organization_id>/menu/items/",
        views.item_list,
        name="item_list",
    ),
    path(
        "organizations/<str:organization_id>/menu/items/import/",
        views.item_import,
        name="item_import",
    ),
    path(
        "organizations/<str:organization_id>/menu/items/create/",
        views.item_create,
        name="item_create",
    ),
    path(
        "organizations/<str:organization_id>/menu/items/<str:item_id>/edit/",
        views.item_edit,
        name="item_edit",
    ),
    path(
        "organizations/<str:organization_id>/menu/items/<str:item_id>/toggle/",
        views.item_toggle,
        name="item_toggle",
    ),

    # ---------------------------------------------------------------
    # MODIFIER GROUPS AND OPTIONS
    # ---------------------------------------------------------------

    path(
        "organizations/<str:organization_id>/menu/modifiers/",
        views.modifier_list,
        name="modifier_list",
    ),
    path(
        "organizations/<str:organization_id>/menu/modifiers/create/",
        views.modifier_create,
        name="modifier_create",
    ),
    path(
        "organizations/<str:organization_id>/menu/modifiers/<str:group_id>/edit/",
        views.modifier_edit,
        name="modifier_edit",
    ),
    path(
        "organizations/<str:organization_id>/menu/modifiers/<str:group_id>/assign/",
        views.modifier_assign_items,
        name="modifier_assign_items",
    ),
    path(
        "organizations/<str:organization_id>/menu/modifiers/<str:group_id>/options/create/",
        views.modifier_option_create,
        name="modifier_option_create",
    ),
    path(
        "organizations/<str:organization_id>/menu/modifiers/<str:group_id>/options/<str:option_id>/toggle/",
        views.modifier_option_toggle,
        name="modifier_option_toggle",
    ),

    # ---------------------------------------------------------------
    # BRANCH-SPECIFIC MENUS
    # ---------------------------------------------------------------

    path(
        "organizations/<str:organization_id>/menu/branches/",
        views.branch_menu_list,
        name="branch_menu_list",
    ),
    path(
        "organizations/<str:organization_id>/menu/branches/<str:branch_id>/",
        views.branch_menu_detail,
        name="branch_menu_detail",
    ),
    path(
        "organizations/<str:organization_id>/menu/branches/<str:branch_id>/items/<str:item_id>/availability/",
        views.branch_menu_availability,
        name="branch_menu_availability",
    ),
    path(
        "organizations/<str:organization_id>/menu/branches/<str:branch_id>/items/<str:item_id>/price/",
        views.branch_menu_price,
        name="branch_menu_price",
    ),
]
