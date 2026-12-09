from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.conf import settings
from celery import shared_task


@shared_task
def sendOTPLoginEmail(subject, template_name, context, recipient_list):
    """
    Sends an email with OTP for login with HTML and plain-text fallback.
    """
    # Render the HTML template with the provided context
    html_message = render_to_string(
        template_name, {**context, "project_name": settings.PROJECT_GIVEN_NAME}
    )

    # Plain-text fallback message
    plain_message = (
        f"Dear {context.get('first_name')},\n\n"
        f"Your One-Time Password (OTP) for login is: {context.get('otp')}\n\n"
        f"Please use this OTP within the next {context.get('expire_time')} seconds.\n"
        f"Do not share this OTP with anyone for security reasons.\n\n"
        f"If you did not request this OTP, please secure your account immediately.\n\n"
        f"Thank you for using {settings.PROJECT_GIVEN_NAME}.\n"
        f"Stay Secure, Always.\n\n"
        f"Regards,\n{settings.PROJECT_GIVEN_NAME} Team"
    )

    # Prepare the email
    email = EmailMultiAlternatives(
        subject=subject,
        body=plain_message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipient_list,
    )
    email.attach_alternative(html_message, "text/html")  # Attach the HTML version
    email.send()  # Send the email


@shared_task
def sendPasswordResetTokenEmail(subject, template_name, context, recipient_list):
    """
    Sends an email with OTP for password reset with HTML and plain-text fallback.
    """
    # Render the HTML template with the provided context
    html_message = render_to_string(
        template_name, {**context, "project_name": settings.PROJECT_GIVEN_NAME}
    )

    # Plain-text fallback message
    plain_message = (
        f"Dear {context.get('first_name')},\n\n"
        f"Your One-Time Password (OTP) for Reset Password is: {context.get('otp')}\n\n"
        f"Please use this OTP within the next {context.get('expire_time')} seconds.\n"
        f"Do not share this OTP with anyone for security reasons.\n\n"
        f"If you did not request this OTP, please secure your account immediately.\n\n"
        f"Thank you for using {settings.PROJECT_GIVEN_NAME}.\n"
        f"Stay Secure, Always.\n\n"
        f"Regards,\n{settings.PROJECT_GIVEN_NAME} Team"
    )

    # Prepare the email
    email = EmailMultiAlternatives(
        subject=subject,
        body=plain_message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipient_list,
    )
    email.attach_alternative(html_message, "text/html")  # Attach the HTML version
    email.send()  # Send the email
