from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives, get_connection

from .models import EmailContact, SystemSetting


def parse_recipients(raw):
    """Split comma/semicolon/newline-separated emails or Email Master aliases into unique addresses."""
    text = (raw or "").replace(";", ",").replace("\n", ",")
    tokens = [part.strip() for part in text.split(",") if part.strip()]
    if not tokens:
        return []
    alias_map = {c.alias.lower(): c.email for c in EmailContact.objects.all()}
    out = []
    seen = set()
    for tok in tokens:
        addr = tok if "@" in tok else alias_map.get(tok.lower(), "")
        if addr and addr.lower() not in seen:
            seen.add(addr.lower())
            out.append(addr)
    return out


def is_email_configured():
    """Return True if SMTP is configured in Settings or via .env EMAIL_HOST."""
    s = SystemSetting.get()
    if s.smtp_host and s.smtp_username and s.smtp_password:
        return True
    if getattr(settings, "EMAIL_HOST", ""):
        return True
    if "locmem" in getattr(settings, "EMAIL_BACKEND", "").lower():
        return True
    return False


def get_portal_connection():
    """Return a Django mail connection using Settings SMTP (e.g. Hostinger) or .env fallback."""
    if "locmem" in getattr(settings, "EMAIL_BACKEND", "").lower():
        return get_connection()
    s = SystemSetting.get()
    if s.smtp_host and s.smtp_username:
        return get_connection(
            backend="django.core.mail.backends.smtp.EmailBackend",
            host=s.smtp_host.strip(),
            port=s.smtp_port or (465 if s.smtp_security == SystemSetting.SMTP_SSL else 587),
            username=s.smtp_username.strip(),
            password=s.smtp_password or "",
            use_ssl=(s.smtp_security == SystemSetting.SMTP_SSL),
            use_tls=(s.smtp_security == SystemSetting.SMTP_TLS),
            timeout=20,
        )
    return get_connection()


def get_from_email():
    s = SystemSetting.get()
    return (s.smtp_from_email or s.smtp_username or getattr(settings, "DEFAULT_FROM_EMAIL", "") or "bioattend@localhost").strip()


def send_portal_email(subject, body, to, attachments=None, cc=None, bcc=None, include_defaults=True, html_body=None):
    """Send an email using Settings SMTP, resolving Email Master aliases and applying default CC/BCC."""
    recipients = parse_recipients(to) if isinstance(to, str) else parse_recipients(",".join(to or []))
    if not recipients:
        raise ValueError("No valid recipient email address or Email Master alias provided.")

    cc_list = parse_recipients(cc) if isinstance(cc, str) else parse_recipients(",".join(cc or []))
    bcc_list = parse_recipients(bcc) if isinstance(bcc, str) else parse_recipients(",".join(bcc or []))
    if include_defaults:
        s = SystemSetting.get()
        for addr in parse_recipients(s.default_email_cc):
            if addr.lower() not in {x.lower() for x in cc_list}:
                cc_list.append(addr)
        for addr in parse_recipients(s.default_email_bcc):
            if addr.lower() not in {x.lower() for x in bcc_list}:
                bcc_list.append(addr)

    conn = get_portal_connection()
    msg_cls = EmailMultiAlternatives if html_body else EmailMessage
    msg = msg_cls(
        subject=subject,
        body=body,
        from_email=get_from_email(),
        to=recipients,
        cc=cc_list or None,
        bcc=bcc_list or None,
        connection=conn,
    )
    if html_body:
        msg.attach_alternative(html_body, "text/html")
    for fname, content, mimetype in (attachments or []):
        msg.attach(fname, content, mimetype)
    return msg.send(fail_silently=False)
