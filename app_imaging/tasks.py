import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from app_imaging.enums import InstanceStatusEnum
from app_imaging.models import Instance

# Celery autodiscovery imports <app>/tasks.py; the task itself lives in services/.
from services.imaging_services import processInstance

logger = logging.getLogger(__name__)

STUCK_PROCESSING_MINUTES = 5  # an image this long in "processing" lost its Celery task
REQUEUE_BATCH = 200


@shared_task(time_limit=60, ignore_result=True)
def requeueStuckInstances():
    """
    Every 5 minutes (CELERY_BEAT_SCHEDULE "requeue-stuck-instances"): an instance still
    "processing" after STUCK_PROCESSING_MINUTES (no worker when it was queued, or the
    worker restarted and lost the task) is queued again. updated_at moves to now so it
    isn't queued again before the next cutoff; processInstanceNow only acts on a
    "processing" row, so a double run is harmless.
    """
    now = timezone.now()
    ids = list(
        Instance.objects.filter(
            status=InstanceStatusEnum.PROCESSING.value,
            deleted_at__isnull=True,
            updated_at__lte=now - timedelta(minutes=STUCK_PROCESSING_MINUTES),
        )
        .order_by("updated_at")
        .values_list("pk", flat=True)[:REQUEUE_BATCH]
    )
    if not ids:
        return 0
    Instance.objects.filter(
        pk__in=ids, status=InstanceStatusEnum.PROCESSING.value
    ).update(updated_at=now)
    for instance_id in ids:
        processInstance.delay(str(instance_id))
    logger.info("requeueStuckInstances re-queued %s images", len(ids))
    return len(ids)
