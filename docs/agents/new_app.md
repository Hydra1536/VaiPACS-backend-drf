# Creating an app
1. `poetry run python manage.py startapp <app_name>` (the boilerplate `templates_app/my_app` template was removed, 2026-12-03), then add `v1_api/` with `urls.py`, `views/` and `tests/` like the existing apps.
2. Add it to `INSTALLED_APPS` and mount it in `app_core/urls.py`:
   `path('<app-prefix>/', include(('<app_name>.urls', '<app_name>'), namespace='<app_name>'))`.
3. Put views in `<app_name>/v1_api/views/<area>_views.py` and tests in `<app_name>/v1_api/tests/<area>_views_tests.py`.
4. Put enums in `<app_name>/enums.py`, extending `AppBaseEnum`.
5. Pick the right base view (see api.md), then add API docs (`extendSchema`, see api.md) and tests in the same change.
6. Admin views: set `required_perms` per method and list the permissions in `permission_modules` in `apps.py` (see api.md). `admin_permissions_tests.py` fails until both are done.
7. Write views (admin or user) call `recordAudit` after a successful change (see security.md).
