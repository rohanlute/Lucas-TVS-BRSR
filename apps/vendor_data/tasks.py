from celery import shared_task
from django.db import close_old_connections

from .invitations import send_assignment_invitation


@shared_task(ignore_result=True, name="vendor_data.send_assignment_invitation")
def send_vendor_assignment_invitation(link_id, portal_url, assignment_url, is_update=False):
    """Send a vendor assignment invitation asynchronously."""
    close_old_connections()
    try:
        return send_assignment_invitation(link_id, portal_url, assignment_url, is_update)
    finally:
        close_old_connections()
