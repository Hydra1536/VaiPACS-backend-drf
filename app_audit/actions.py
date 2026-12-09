"""Audit action names: "<subject>.<verb>". Use these, never raw strings."""

# auth and self-service (category auth unless noted)
USER_LOGIN = "user.login"
USER_LOGIN_OTP_SENT = "user.login_otp_sent"
USER_LOGOUT = "user.logout"
USER_PASSWORD_RESET_REQUESTED = "user.password_reset_requested"
USER_PASSWORD_RESET = "user.password_reset"
USER_PASSWORD_CHANGE = "user.password_change"

# admin writes (category write), recorded from 9c
USER_CREATE = "user.create"
USER_DELETE = "user.delete"
USER_ROLES_CHANGE = "user.roles_change"
ROLE_CREATE = "role.create"
ROLE_UPDATE = "role.update"
ROLE_DELETE = "role.delete"

# app_ris: writes (category write) and PHI reads (category read)
PATIENT_CREATE = "patient.create"
PATIENT_UPDATE = "patient.update"
PATIENT_VIEW = "patient.view"
PATIENT_SEARCH = "patient.search"
ORDER_CREATE = "order.create"
ORDER_CANCEL = "order.cancel"
ORDER_UPDATE = "order.update"  # priority / reading physician (before -> after)
ORDER_VIEW = "order.view"
WORKLIST_VIEW = "worklist.view"

# app_imaging: writes (category write) and PHI reads (category read)
INSTANCE_UPLOAD = "instance.upload"
INSTANCE_DELETE = "instance.delete"
STUDY_COMPLETE = "study.complete"
STUDY_REOPEN = "study.reopen"
STUDY_COMPARISON_SET = "study.comparison_set"
STUDY_VIEW = "study.view"
STUDY_PRIORS_VIEW = "study.priors_view"
SERIES_VIEW = "series.view"
SERIES_DICOM_VIEW = "series.dicom_view"  # raw DICOM read, once per user/series/5 min
SERIES_TAG = "series.tag"
ANNOTATION_VIEW = "annotation.view"
ANNOTATION_CREATE = "annotation.create"
ANNOTATION_UPDATE = "annotation.update"
ANNOTATION_DELETE = "annotation.delete"
# import by accession: a matched file is an INSTANCE_UPLOAD; the rest go to Mismatch
UNMATCHED_RECEIVE = "unmatched.receive"  # write: a file kept for the Mismatch worklist
UNMATCHED_VIEW = "unmatched.view"  # read: the Mismatch list
UNMATCHED_ATTACH = "unmatched.attach"  # write: files moved into an order's study
UNMATCHED_DISCARD = "unmatched.discard"  # write: files and row deleted

# app_report: writes (category write) and PHI reads (category read); never the text
REPORT_VIEW = "report.view"
REPORT_SAVE = "report.save"
REPORT_CREATE_FROM_TEMPLATE = "report.create_from_template"
REPORT_SIGN = "report.sign"
REPORT_ADDEND = "report.addend"

# app_exchange: writes (category write) and PHI reads (category read); never the text
EXPORT_SELECTION_VIEW = "export_selection.view"
EXPORT_SELECTION_UPDATE = "export_selection.update"
DISPATCH_PREVIEW = "dispatch.preview"  # read
DISPATCH_CREATE = "dispatch.create"  # the accounting of disclosures
DISPATCH_RETRY = "dispatch.retry"
HL7_ACKED = "hl7.acked"  # worker, no actor
HL7_FAILED = "hl7.failed"  # worker, no actor
SHARE_TOKEN_FETCH = "share_token.fetch"  # public, read; target_repr = the row's pk

# app_receiver (the demo external system; de-identified data only)
RECEIVER_MESSAGE_RECEIVED = "receiver.message_received"
RECEIVER_MESSAGE_VIEW = "receiver.message_view"

# the audit log itself (category write)
AUDITLOG_PURGE = "auditlog.purge"

# dev only (reset_demo_data, APP_DEBUG=True): every clinical row and file deleted
DEMO_DATA_RESET = "demo_data.reset"


def getAllActions() -> list[str]:
    """Every action name defined above, sorted (for filter dropdowns)."""
    return sorted(
        value
        for name, value in globals().items()
        if name.isupper() and isinstance(value, str)
    )
