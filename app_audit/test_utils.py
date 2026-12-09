"""Assertions for audit rows, used by app tests."""

from app_audit.models import AuditLog, AuditStatus

UNSET = object()


def assertAudited(
    action,
    status=AuditStatus.SUCCESS,
    actor=UNSET,
    actor_email=UNSET,
    target=UNSET,
    changes=UNSET,
):
    """Exactly one row for action+status; checks the given fields; returns it."""
    rows = list(AuditLog.objects.filter(action=action, status=status))
    assert len(rows) == 1, (
        f"expected 1 {status} {action} row, got {len(rows)}: "
        f"{list(AuditLog.objects.values_list('action', 'status'))}"
    )
    row = rows[0]
    if actor is not UNSET:
        assert row.actor == actor, (row.actor, actor)
    if actor_email is not UNSET:
        assert row.actor_email == actor_email, row.actor_email
    if target is not UNSET:
        assert (row.target_type, row.target_id) == (
            target._meta.label_lower,
            str(target.pk),
        ), (row.target_type, row.target_id)
    if changes is not UNSET:
        assert row.changes == changes, row.changes
    return row


def assertNotAudited(action):
    assert not AuditLog.objects.filter(action=action).exists(), action


def assertNoSecretInAudit(*secrets):
    """No audit row contains any of these values anywhere."""
    for row in AuditLog.objects.all():
        text = f"{row.changes} {row.actor_email} {row.target_repr} {row.user_agent}"
        for secret in secrets:
            assert str(secret) not in text, (row.action, secret)
