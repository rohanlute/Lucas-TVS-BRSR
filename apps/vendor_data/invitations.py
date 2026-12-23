"""Vendor portal account provisioning and assignment invitation email delivery."""
import logging
import secrets
from threading import Thread
from urllib.parse import urlsplit
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import close_old_connections, transaction
from django.urls import reverse
from django.utils import timezone
from apps.email_master.services import EmailService
from .models import VendorAssignmentContact

logger = logging.getLogger(__name__)


def _provision_contact_account(contact):
    """Return the contact's account with a fresh invitation password."""
    User = get_user_model()
    if contact.user_id:
        user = contact.user
        if user.is_staff or user.is_superuser:
            return _create_vendor_account(contact)
        password = secrets.token_urlsafe(24)
        user.set_password(password)
        user.is_active = True
        user.save(update_fields=["password", "is_active"])
        return user, password

    matches = list(User.objects.filter(email__iexact=contact.email).order_by("pk")[:10])
    eligible_matches = [
        user for user in matches
        if not user.is_staff
        and not user.is_superuser
        and not getattr(user, "brsr_vendor_contact", None)
        and user.is_active
        and user.has_usable_password()
    ]
    if len(eligible_matches) == 1:
        user = eligible_matches[0]
        contact.user = user
        contact.save(update_fields=["user", "updated_at"])
        password = secrets.token_urlsafe(24)
        user.set_password(password)
        user.save(update_fields=["password"])
        return user, password

    # A matching email may already belong to another vendor contact or an
    # internal account. Keep that account untouched and issue a distinct
    # vendor username, since email alone would be ambiguous at sign-in.
    return _create_vendor_account(contact)


def _create_vendor_account(contact):
    User = get_user_model()
    username = f"vendor_contact_{contact.pk}"
    suffix = 1
    while User.objects.filter(username__iexact=username).exists():
        username = f"vendor_contact_{contact.pk}_{suffix}"
        suffix += 1
    parts = contact.full_name.strip().split(maxsplit=1)
    password = secrets.token_urlsafe(24)
    user = User(
        username=username,
        email=contact.email,
        first_name=parts[0][:150] if parts else "",
        last_name=parts[1][:150] if len(parts) > 1 else "",
        full_name=contact.full_name,
        is_active=True,
    )
    user.set_password(password)
    user.save()
    contact.user = user
    contact.save(update_fields=["user", "updated_at"])
    return user, password


def send_assignment_invitation(link_id, portal_url, assignment_url, is_update=False):
    """Send one assignment invite via the same EmailService used by BRSR."""
    try:
        with transaction.atomic():
            link = VendorAssignmentContact.objects.select_related(
                "assignment__vendor", "vendor_contact__user", "vendor_contact"
            ).get(pk=link_id, is_active=True, vendor_contact__is_active=True)
            assignment = link.assignment
            contact = link.vendor_contact
            user, generated_password = _provision_contact_account(contact)

            # Retire setup links issued by the previous invitation flow.
            contact.portal_tokens.filter(
                purpose="INVITATION", consumed_at__isnull=True, revoked_at__isnull=True
            ).update(revoked_at=timezone.now())

            parsed_portal_url = urlsplit(portal_url)
            site_url = getattr(settings, "SITE_URL", "").rstrip("/")
            has_absolute_portal_url = bool(
                parsed_portal_url.scheme and parsed_portal_url.netloc
            )
            site_hostname = urlsplit(site_url).hostname
            is_local_site_url = site_hostname in {"localhost", "127.0.0.1", "::1"}
            if site_url and (not is_local_site_url or not has_absolute_portal_url):
                portal_url = f"{site_url}{reverse('vendor_data_collection:portal-login')}"
            elif not has_absolute_portal_url:
                portal_url = reverse("vendor_data_collection:portal-login")

            subject_prefix = "Updated vendor assignment" if is_update else "New vendor assignment"
            assignment_message = "The assignment has been updated" if is_update else "You have been assigned a vendor data assessment"
            credential_message = (
                f"Portal password: {generated_password}\n"
                if generated_password
                else "Use your existing vendor portal password to sign in.\n"
            )
            message = (
                f"Hello {contact.full_name},\n\n"
                f"{assignment_message} for {assignment.vendor.vendor_name}.\n"
                f"Assignment: {assignment.title} ({assignment.assignment_code})\n"
                f"Due: {assignment.due_at:%d %b %Y %H:%M}\n\n"
                f"Portal login email: {contact.email}\n{credential_message}\n"
                f"Vendor portal: {portal_url}\nAssignment: {assignment_url}"
            )
            sent = EmailService.send_email(
                recipient=contact.email,
                subject=f"{subject_prefix}: {assignment.title}",
                message=message,
                html_template="emails/vendor_data/assignment_invitation.html",
                context={
                    "contact": contact,
                    "assignment": assignment,
                    "portal_url": portal_url,
                    "assignment_url": assignment_url,
                    "login_email": contact.email,
                    "portal_username": user.username,
                    "portal_password": generated_password,
                    "is_update": is_update,
                },
            )
            if not sent and generated_password:
                # Do not leave a new active account with a password the vendor
                # never received; retrying the invitation will provision it again.
                raise RuntimeError("Portal password email delivery failed.")

            link.invitation_status = "SENT" if sent else "FAILED"
            link.invited_at = timezone.now() if sent else link.invited_at
            link.save(update_fields=["invitation_status", "invited_at", "updated_at"])
            if sent:
                assignment.invitation_sent_at = timezone.now()
                assignment.save(update_fields=["invitation_sent_at", "updated_at"])
            else:
                logger.error("Could not send vendor assignment notification for link %s", link_id)
            return bool(sent)
    except Exception:
        logger.exception("Failed to prepare vendor assignment invitation for link %s", link_id)
        VendorAssignmentContact.objects.filter(pk=link_id).update(invitation_status="FAILED")
        return False


def queue_assignment_invitations(assignment, request, is_update=False):
    """Dispatch invitations in the background after the assignment commits."""
    from django.db import transaction as db_transaction

    portal_url = request.build_absolute_uri(reverse("vendor_data_collection:portal-login"))
    links = assignment.contacts.filter(
        is_active=True, vendor_contact__is_active=True
    ).values_list("pk", flat=True)
    for link_id in links:
        assignment_url = request.build_absolute_uri(
            reverse("vendor_data_collection:portal-assignment-detail", kwargs={"pk": assignment.pk})
        )
        db_transaction.on_commit(
            lambda current_link_id=link_id, current_portal=portal_url, current_assignment=assignment_url, current_is_update=is_update:
                _dispatch_assignment_invitation(
                    current_link_id,
                    current_portal,
                    current_assignment,
                    current_is_update,
                )
        )


def run_assignment_invitation_in_background(link_id, portal_url, assignment_url, is_update=False):
    """Send one invitation outside the request with a fresh DB connection."""
    close_old_connections()
    try:
        return send_assignment_invitation(link_id, portal_url, assignment_url, is_update)
    finally:
        close_old_connections()


def _dispatch_assignment_invitation(link_id, portal_url, assignment_url, is_update):
    VendorAssignmentContact.objects.filter(pk=link_id).update(invitation_status="QUEUED")
    try:
        from .tasks import send_vendor_assignment_invitation

        send_vendor_assignment_invitation.apply_async(
            args=[link_id, portal_url, assignment_url, is_update],
            retry=False,
        )
        return True
    except Exception:
        logger.exception(
            "Could not queue vendor assignment invitation %s; using background fallback",
            link_id,
        )
        try:
            Thread(
                target=run_assignment_invitation_in_background,
                args=(link_id, portal_url, assignment_url, is_update),
                name=f"vendor-assignment-invite-{link_id}",
                daemon=True,
            ).start()
            return True
        except Exception:
            logger.exception("Could not start vendor invitation fallback for link %s", link_id)
            VendorAssignmentContact.objects.filter(pk=link_id).update(invitation_status="FAILED")
            return False
