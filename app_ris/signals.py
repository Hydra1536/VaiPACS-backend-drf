from django.dispatch import Signal

# sent inside the order-create transaction, with order_id (UUID) and order.
# app_imaging receives it and creates the study (docs/system-design-low-level.md §2.1).
order_created = Signal()
