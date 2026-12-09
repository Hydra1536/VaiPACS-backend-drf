# Data, migrations, settings

## Models and migrations
- One focused migration per change with `--name`. Read it before applying.
- Never edit an applied migration. Data migrations must be reversible.
- Enums extend `AppBaseEnum`. Store `.value` in a CharField and validate with `valExists`.
- Defaults are least-privilege. A default never grants access (for example `user_type` never defaults to admin).
- Prefer `on_delete=PROTECT` or `SET_NULL` for user-generated content. Use `CASCADE` only when the child has no meaning without its parent.

## Settings
- All config comes from env in `app_core/settings.py`. A new variable either gets a safe default or fails on startup with a clear message, and is added to `.env.example` with a comment.
- Read config through `django.conf.settings`, never `from app_core.settings import ...` (that bypasses `override_settings` in tests).
- Test overrides go in `app_core/settings_test.py`.
