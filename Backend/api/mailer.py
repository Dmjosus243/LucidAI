import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import config

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, html_body: str, text_body: str = "") -> bool:
    """Envoie un email via SMTP.

    Sans SMTP configuré, le contenu n'est affiché dans le terminal QU'EN
    DÉVELOPPEMENT. En production, rien n'est affiché (un code de réinitialisation
    ne doit jamais finir dans les logs de l'hébergeur).
    """
    if not config.SMTP_HOST or not config.SMTP_USER:
        if config.IS_DEV:
            print(f"\n[MAIL][DEV] À {to} - Sujet: {subject}\n[MAIL][DEV] {text_body or html_body}\n", flush=True)
        else:
            logger.error("[MAIL] SMTP non configuré : email '%s' non envoyé", subject)
        return False

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = config.SMTP_FROM or config.SMTP_USER
        msg["To"] = to
        if text_body:
            msg.attach(MIMEText(text_body, "plain", "utf-8"))
        if html_body:
            msg.attach(MIMEText(html_body, "html", "utf-8"))

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            server.sendmail(msg["From"], [to], msg.as_string())
        return True
    except Exception as e:
        logger.error("[MAIL] Échec de l'envoi : %s", type(e).__name__)
        return False
