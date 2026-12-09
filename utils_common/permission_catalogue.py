from django.apps import apps

from utils_common.perm_utils import isAdminUser

# Each app lists its admin modules in AppConfig.permission_modules:
#     {"module": "orders", "label": "Orders",
#      "actions": {"view": "app_ris.view_order", "create": "app_ris.add_order"}}
# Actions: view / create / edit / delete (map to Django's view/add/change/delete),
# plus any custom permission. Only catalogued permissions can be granted to roles.


def getPermissionCatalogue() -> list[dict]:
    """Admin modules of all installed apps, in INSTALLED_APPS order."""
    catalogue: list[dict] = []
    for app_config in apps.get_app_configs():
        catalogue.extend(getattr(app_config, "permission_modules", []))
    return catalogue


def getCataloguedPerms() -> set[str]:
    """Every grantable permission, as "app_label.codename"."""
    return {
        perm
        for module in getPermissionCatalogue()
        for perm in module["actions"].values()
    }


def getEffectivePerms(user) -> list[str]:
    """
    Catalogued permissions the user can actually use, mirroring the checks
    (admin gate + HasRequiredPerms): superuser = all, admin = from roles,
    anyone else = none (roles don't open the admin area to normal users).
    """
    if not isAdminUser(user):
        return []
    return sorted(perm for perm in getCataloguedPerms() if user.has_perm(perm))


def getEffectiveModules(user) -> dict[str, list[str]]:
    """getEffectivePerms grouped as {module: [actions]}, for UI menus."""
    perms = set(getEffectivePerms(user))
    modules: dict[str, list[str]] = {}
    for module in getPermissionCatalogue():
        actions = [a for a, perm in module["actions"].items() if perm in perms]
        if actions:
            modules[module["module"]] = actions
    return modules
