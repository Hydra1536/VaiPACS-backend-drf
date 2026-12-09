"""Guard: every state-changing endpoint records an audit row, or says why not."""

import inspect
import re

from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.views import APIView

from app_audit.models import AuditCategory
from app_audit.utils import recordAudit

WRITE_METHODS = ("post", "put", "patch", "delete")
# GETs with side effects
SIDE_EFFECT_GETS = {
    # may create the pseudonym and export accession; reads PHI to de-identify it
    ("GET", "app_exchange:v1:admin-study-dispatch-preview"),
    # the public share link: every fetch is a disclosure
    ("GET", "app_exchange:v1:shared-manifest"),
    ("GET", "app_exchange:v1:shared-instance"),
}
# (METHOD, url name): reason
AUDIT_EXEMPT = {
    ("POST", "app_auth:v1:refresh-tokens"): "every few minutes per session: noise",
}
# recordAudit(...) or an audit helper like auditLogin(...) / auditLoginFailed(...)
AUDIT_CALL = re.compile(r"\b(recordAudit|audit[A-Z]\w*)\(")
# self.helper(...): a method of the view's own class hierarchy, e.g. recordFetch
SELF_CALL = re.compile(r"\bself\.(\w+)\(")


def callsAudit(view_class, function, seen=None):
    """The function calls an audit function, itself or through self.<method>()."""
    seen = set() if seen is None else seen
    source = inspect.getsource(function)
    if AUDIT_CALL.search(source):
        return True
    for name in SELF_CALL.findall(source):
        helper = getattr(view_class, name, None)
        if inspect.isfunction(helper) and helper not in seen:
            seen.add(helper)
            if callsAudit(view_class, helper, seen):
                return True
    return False


def apiRoutes(patterns=None, namespace=""):
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver):
            prefix = (
                f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
            )
            yield from apiRoutes(pattern.url_patterns, prefix)
        elif isinstance(pattern, URLPattern):
            view_class = getattr(pattern.callback, "view_class", None)
            if view_class and issubclass(view_class, APIView):
                yield f"{namespace}{pattern.name}", view_class


def auditedEndpoints():
    """(METHOD, url name) -> does the handler call an audit function."""
    found = {}
    for name, view_class in apiRoutes():
        for method in WRITE_METHODS + ("get",):
            key = (method.upper(), name)
            if not hasattr(view_class, method):
                continue
            if method == "get" and key not in SIDE_EFFECT_GETS:
                continue
            found[key] = callsAudit(view_class, getattr(view_class, method))
    return found


def test_every_state_changing_endpoint_is_audited_or_exempt():
    missing = [
        f"{method} {name}"
        for (method, name), audited in auditedEndpoints().items()
        if not audited and (method, name) not in AUDIT_EXEMPT
    ]
    assert missing == [], "call recordAudit or add to AUDIT_EXEMPT:\n" + "\n".join(
        missing
    )


def test_exempt_list_has_no_audited_endpoints():
    # keeps AUDIT_EXEMPT honest once an endpoint gets instrumented
    found = auditedEndpoints()
    stale = [f"{m} {n}" for (m, n) in AUDIT_EXEMPT if found.get((m, n))]
    assert stale == [], "remove from AUDIT_EXEMPT:\n" + "\n".join(stale)


def test_side_effect_gets_exist():
    names = {name for name, _ in apiRoutes()}
    assert {name for _, name in SIDE_EFFECT_GETS} <= names


class AuditingBaseView(APIView):
    def recordWrite(self, request):
        # only inspected, never run
        recordAudit(request, "test.write", category=AuditCategory.WRITE)

    def noAudit(self, request):
        return request


class AuditedView(AuditingBaseView):
    def post(self, request):
        self.recordWrite(request)


class UnauditedView(AuditingBaseView):
    def post(self, request):
        self.noAudit(request)
        self.post(request)  # recursion must not loop


def test_guard_follows_self_helpers_and_still_flags_unaudited():
    assert callsAudit(AuditedView, AuditedView.post)
    assert not callsAudit(UnauditedView, UnauditedView.post)
